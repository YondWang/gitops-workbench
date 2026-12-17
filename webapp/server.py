#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import shlex
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from functools import wraps
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlparse, urlunparse
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from cloud_paths import PUBLIC_ROOT, path_template, relative_path, resolve_path
from auth import AuthManager, login_cookie, logout_cookie, parse_cookie
from branch_policy import (
    bugfix_branch,
    classify_branch,
    default_tag_name,
    feature_branch,
    require_ref_name,
    safe_ref_name,
    require_version,
    tag_source_name,
)
from gitlab_client import GitLabClient, GitLabConfig, GitLabError
from repository_store import RepositoryConfig, RepositoryStore
from simulated_gitlab import SimulatedGitLabClient


ROOT = Path(__file__).resolve().parent
STATIC_ROOT = ROOT / "static"
DATA_ROOT = Path(os.environ.get("GITOPS_DATA_DIR", str(ROOT / "data")))
REPOSITORIES_PATH = DATA_ROOT / "repositories.json"
VERSION_SETTINGS_PATH = DATA_ROOT / "version-settings.json"
CLOUD_PRESETS_PATH = DATA_ROOT / "cloud-presets.json"
SCHEDULES_PATH = DATA_ROOT / "schedules.json"
SCHEDULE_RUNS_PATH = DATA_ROOT / "schedule-runs.json"
RELEASE_TASKS_PATH = Path(os.environ.get("GITOPS_RELEASE_TASKS_PATH", str(DATA_ROOT / "release_tasks.json")))
RELEASE_RUNS_PATH = Path(os.environ.get("GITOPS_RELEASE_RUNS_PATH", str(DATA_ROOT / "release_runs.json")))
FEATURE_PACKAGE_RUNS_PATH = Path(os.environ.get("GITOPS_FEATURE_PACKAGE_RUNS_PATH", str(DATA_ROOT / "feature_package_runs.json")))
ACCOUNTS_PATH = Path(os.environ.get("GITOPS_ACCOUNTS_PATH", str(DATA_ROOT / "users.json")))
SIM_TEST_TASKS_PATH = Path(os.environ.get("GITOPS_SIM_TEST_TASKS_PATH", str(DATA_ROOT / "sim_test_tasks.json")))
SIM_TEST_REPORT_ROOT = Path(os.environ.get("GITOPS_SIM_TEST_REPORT_ROOT", "/data/simos-ci/sim-test-reports"))
DEFAULT_SIM_TEST_TIMEOUT_HOURS = 24.0
SIM_TEST_TARGETS = ("sim", "vehicle", "both")
SIM_TEST_STATUSES = frozenset({"queued", "building", "packaged", "notified", "running", "passed", "failed", "timeout", "notify_failed"})

DEFAULT_CONFIG: dict[str, Any] = {
    "gitlab": {
        "base_url": "https://www.chancee-shanghai.cn:9900",
        "project": "software_hmi_app/business",
        "ssl_verify": True,
    },
    "repositories": [
        {
            "id": "business",
            "name": "business",
            "base_url": "https://www.chancee-shanghai.cn:9900",
            "project": "software_hmi_app/business",
            "enabled": True,
            "default_ref": "main",
            "token_env": "GITLAB_TOKEN",
            "ssl_verify": True,
        },
        {
            "id": "config",
            "name": "config",
            "base_url": "https://www.chancee-shanghai.cn:9900",
            "project": "OS/config",
            "enabled": False,
            "default_ref": "main",
            "token_env": "GITLAB_TOKEN",
            "ssl_verify": True,
        },
        {
            # This is the protected CI control repository. It is intentionally
            # disabled: it must never appear as a product repository or a
            # user-selectable write target.
            "id": "gitops-workbench",
            "name": "gitops-workbench CI",
            "base_url": "https://www.chancee-shanghai.cn:9900",
            "project": "software_hmi_app/gitops-control",
            "enabled": False,
            "default_ref": "main",
            "token_env": "GITLAB_TOKEN",
            "ssl_verify": True,
        },
    ],
    "server": {
        "host": "127.0.0.1",
        "port": 8765,
    },
    "package_cloud_categories": ["车机/CI自动构建", "车机/Feature测试包"],
    "default_package_cloud_category": "车机/CI自动构建",
    "feature_package_ci": {
        "repository_id": "gitops-workbench",
        "ref": "ci/feature-package",
        "registry_repository_id": "gitops-workbench",
    },
}

NO_ONE = 0
MAINTAINER = 40

BRANCH_PROTECTION = {
    "release": {"push_access_level": NO_ONE, "merge_access_level": MAINTAINER},
    "bugfix": {"push_access_level": NO_ONE, "merge_access_level": MAINTAINER},
    "hotfix": {"push_access_level": NO_ONE, "merge_access_level": MAINTAINER},
}

VERSION_INFO_PATH = "version.info"
PKG_INFO_PATH = "pkg.info"
SOFTWARE_YAML_PATH = "software.yaml"
RESIDENT_ARTIFACT_ROOT = Path(os.environ.get("SIMOS_CI_ARTIFACT_ROOT", "/data/simos-ci/artifacts"))
RESIDENT_ARTIFACT_FILE = os.environ.get("SIMOS_CI_ARTIFACT_FILE", "resident.tar.gz")
RESIDENT_BUILD_INFO_FILE = os.environ.get("SIMOS_CI_BUILD_INFO_FILE", "build-info.json")
RESIDENT_ARTIFACT_JOB_NAMES = tuple(
    name.strip().lower()
    for name in os.environ.get("SIMOS_CI_ARTIFACT_JOB_NAMES", "resident,resident-package,package,build").split(",")
    if name.strip()
)
RESIDENT_TAG_PATTERN = re.compile(
    r"^(?:release(?:-[A-Za-z0-9._-]+)?|fix(?:-[A-Za-z0-9._-]+)?|bugfix-[A-Za-z0-9._-]+|[A-Za-z0-9._-]+)_[VvFfTt]?\d+(?:\.\d+)+_\d{12}$"
)
TAG_VERSION_HINT_RE = re.compile(r"[VvFfTt]?\d+(?:\.\d+)+")
HOTFIX_BRANCH_RE = re.compile(r"^hotfix/([VvFfTt]?\d+(?:\.\d+)+)_([A-Za-z0-9.-]+)$")
RELEASE_TAG_PARSE_RE = re.compile(r"^(?P<slug>.+)_(?P<version>[VvFfTt]?\d+(?:\.\d+)+)_(?P<stamp>\d{12})$")
VERSION_COMPONENTS = ("simos", "business", "localization", "perception", "mapengine", "pnc")
SUBMODULE_COMPONENTS = ("business", "localization", "mapengine", "perception", "pnc")
VERSION_COMPONENT_REVISIONS = {
    "simos": 1,
    "business": 2,
    "localization": 4,
    "mapengine": 8,
    "perception": 16,
    "pnc": 32,
}
VERSION_MERGE_RETRY_SECONDS = 10
VERSION_MERGE_MAX_ATTEMPTS = 6
RELEASE_RUNS_LOCK = threading.RLock()
FEATURE_PACKAGE_LOCK = threading.RLock()
FEATURE_PACKAGE_RUNS_LOCK = threading.RLock()
SIM_TEST_TASKS_LOCK = threading.RLock()


def release_runs_locked(method: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(method)
    def locked(*args: Any, **kwargs: Any) -> Any:
        with RELEASE_RUNS_LOCK:
            return method(*args, **kwargs)

    return locked


def release_run_poll_seconds() -> int:
    try:
        return max(1, int(os.environ.get("GITOPS_RELEASE_RUN_POLL_SECONDS", "10")))
    except ValueError:
        return 10

DEFAULT_SCHEDULE: dict[str, Any] = {
    "id": "daily-simos-resident-release",
    "enabled": True,
    "name": "SimOS 每日 resident 自动构建",
    "timezone": "Asia/Shanghai",
    "cron": "0 16 * * *",
    "daily_time": "16:00",
    "source_ref_strategy": "fixed_ref",
    "default_ref": "fix",
    "feature_fallback_ref": "release",
    "config_ref": "",
    "config_matrix_enabled": False,
    "config_matrix": [
        {"config_ref": "SIMBOT_R6_A", "label": "360", "enabled": True},
        {"config_ref": "SIMBOT_R6_B", "label": "360s", "enabled": True},
    ],
    "version_source": "simos_version_info",
    "manual_version_number": "",
    "version_prefix_mode": "auto",
    "manual_version_prefix": "V",
    "cloud_category": "车机/CI自动构建",
    # OTA registration is opt-in. An empty list still builds and publishes the
    # package, but omits every OTA upload job from the SimOS pipeline.
    "ota_target_envs": [],
    "execution_type": "full_release",
    # x86 仿真包只跟随单配置发版；双配置任务保存时会被拒绝。
    "build_sim_package": False,
    "sim_test_target": "both",
    "sim_test_note": "",
}

OTA_TARGET_ENVIRONMENTS = frozenset({"dev", "test", "prod"})


class SimTestNotFound(ValueError):
    """自动化测试任务不存在，HTTP 层映射为 404。"""


@dataclass(frozen=True)
class OperationTarget:
    repo: RepositoryConfig
    client: GitLabClient


class GitOpsApp:
    def __init__(self, store: RepositoryStore, auth: AuthManager, config: dict[str, Any] | None = None) -> None:
        self.store = store
        self.auth = auth
        self.config = config or DEFAULT_CONFIG

    def public_config(self) -> dict[str, Any]:
        repos = self.repositories()["repositories"]
        default_repo = repos[0]["id"] if repos else ""
        return {
            "default_repository_id": default_repo,
            "repositories": repos,
            "version_update": load_version_settings(),
            "cloud_path_presets": self.cloud_path_presets(),
            "package_cloud_categories": self.package_cloud_categories(),
            "default_package_cloud_category": self.default_package_cloud_category(),
            "sim_package_enabled": sim_package_enabled(),
            "sim_test_timeout_hours": sim_test_default_timeout_hours(),
            "sim_test_targets": list(SIM_TEST_TARGETS),
            "roles": {
                "user": ["view", "create_feature", "create_feature_package"],
                "admin": ["view", "create_feature", "create_feature_package", "create_release", "create_bugfix", "create_tag", "admin"],
            },
        }

    def repositories(self) -> dict[str, Any]:
        return {
            "ok": True,
            "repositories": [repo.public_dict(token_loaded=self.token_loaded(repo)) for repo in self.store.list()],
        }

    def package_cloud_categories(self) -> list[str]:
        raw = self.config.get("package_cloud_categories", DEFAULT_CONFIG["package_cloud_categories"])
        if not isinstance(raw, list):
            raise ValueError("package_cloud_categories 必须是数组")
        categories = [normalize_cloud_category(item) for item in raw]
        if not categories:
            raise ValueError("至少配置一个云盘分类")
        return list(dict.fromkeys(categories))

    def default_package_cloud_category(self) -> str:
        value = normalize_cloud_category(
            self.config.get("default_package_cloud_category", DEFAULT_CONFIG["default_package_cloud_category"])
        )
        if value not in self.package_cloud_categories():
            raise ValueError("default_package_cloud_category 必须在 package_cloud_categories 中")
        return value

    def require_package_cloud_category(self, value: Any) -> str:
        category = relative_path(str(value or self.default_package_cloud_category()))
        if category not in self.package_cloud_categories():
            raise ValueError("云盘分类不在 Workbench 白名单中；请使用目录规则指定自定义位置")
        return category

    def cloud_path_presets(self) -> list[dict[str, Any]]:
        try:
            raw = json.loads(CLOUD_PRESETS_PATH.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = [{"name": category, "template": "{date}_{version}/" + category,
                    "is_default": category == self.default_package_cloud_category()}
                   for category in self.package_cloud_categories()]
        if not isinstance(raw, list):
            raise ValueError("常用位置配置格式错误")
        presets = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            presets.append({"name": str(item.get("name") or ""),
                            "template": path_template(item.get("template")),
                            "is_default": bool(item.get("is_default", item.get("default", False)))})
        if presets and sum(item["is_default"] for item in presets) != 1:
            default_category = self.default_package_cloud_category()
            selected = next((item for item in presets if item["name"] == default_category), presets[0])
            for item in presets:
                item["is_default"] = item is selected
        return presets

    def save_cloud_path_presets(self, payload: dict[str, Any]) -> dict[str, Any]:
        items = payload.get("presets")
        if not isinstance(items, list) or not 1 <= len(items) <= 50:
            raise ValueError("至少配置一条目录规则，最多 50 条")
        presets = []
        for item in items:
            if not isinstance(item, dict) or not str(item.get("name") or "").strip():
                raise ValueError("目录规则需要名称和路径模板")
            name = str(item["name"]).strip()
            if len(name) > 80 or any(p["name"] == name for p in presets):
                raise ValueError("目录规则名称不能重复，最长 80 个字符")
            presets.append({"name": name, "template": path_template(item.get("template")),
                            "is_default": bool(item.get("is_default", item.get("default", False)))})
        if sum(item["is_default"] for item in presets) != 1:
            raise ValueError("请将且仅将一条目录规则设为默认")
        CLOUD_PRESETS_PATH.parent.mkdir(parents=True, exist_ok=True)
        temporary = CLOUD_PRESETS_PATH.with_suffix(".tmp")
        temporary.write_text(json.dumps(presets, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(CLOUD_PRESETS_PATH)
        return {"ok": True, "presets": presets}

    def cloud_path_preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("tag_name") and not payload.get("cloud_path_template"):
            tag = require_resident_tag(str(payload["tag_name"]))
            original = next((run for run in reversed(load_release_runs()) if run.get("tag_name") == tag and run.get("cloud_relative")), {})
            metadata = {} if original else cloud_metadata(str(self.simos_tag_item(tag).get("message") or ""))
            relative = str(original.get("cloud_relative") or metadata.get("SIMOS_CLOUD_RELATIVE") or "")
            if relative:
                return {"ok": True, "cloud_relative": relative, "cloud_dir": PUBLIC_ROOT + relative, "provisional": False}
            payload = {**payload, "version": version_hint_from_ref(tag)}
        template = path_template(payload.get("cloud_path_template") or "{date}_{version}/车机/CI自动构建")
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        version = str(payload.get("version") or "待生成版本")
        run_id = str(payload.get("run_id") or "待生成运行编号")
        relative = resolve_path(template, version=version, branch=str(payload.get("branch") or "待选择分支"), run_id=run_id, now=now)
        return {"ok": True, "cloud_relative": relative, "cloud_dir": PUBLIC_ROOT + relative,
                "provisional": ("{version}" in template and not payload.get("version")) or "{run_id}" in template or ("{branch}" in template and not payload.get("branch"))}

    def add_repository(self, payload: dict[str, Any]) -> dict[str, Any]:
        repo = RepositoryStore._from_dict(payload)
        self.client_for(repo).project()
        repo = self.store.add(payload)
        return {"ok": True, "repository": repo.public_dict(token_loaded=self.token_loaded(repo))}

    def update_repository(self, repo_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        current = self.store.get(repo_id)
        candidate = RepositoryStore._from_dict({**current.__dict__, **payload, "id": repo_id})
        self.client_for(candidate).project()
        updated = self.store.update(repo_id, payload)
        return {"ok": True, "repository": updated.public_dict(token_loaded=self.token_loaded(updated))}

    def delete_repository(self, repo_id: str) -> dict[str, Any]:
        self.store.delete(repo_id)
        return {"ok": True}

    def project(self, repo_id: str) -> dict[str, Any]:
        target = self.target(repo_id)
        return {"ok": True, "repository": target.repo.public_dict(self.token_loaded(target.repo)), "project": target.client.project()}

    def branches(self, repo_id: str, search: str = "") -> dict[str, Any]:
        targets = [self.target(repo_id)] if repo_id else [self.target(item) for item in self.release_repository_ids()]
        if not targets:
            raise ValueError("没有启用的业务仓库")
        branches = [
            {
                **summarize_branch(item),
                "repository_id": target.repo.id,
                "repository_name": target.repo.name,
            }
            for target in targets
            for item in target.client.branches(search)
        ]
        return {
            "ok": True,
            "repository": targets[0].repo.public_dict(self.token_loaded(targets[0].repo)) if len(targets) == 1 else None,
            "repositories": [target.repo.public_dict(self.token_loaded(target.repo)) for target in targets],
            "branches": branches,
            "groups": group_branches(branches),
        }

    def tags(self, repo_id: str, search: str = "") -> dict[str, Any]:
        targets = [self.target(repo_id)] if repo_id else [self.target(item) for item in self.release_repository_ids()]
        if not targets:
            raise ValueError("没有启用的业务仓库")
        tags = [
            {
                **summarize_tag(item),
                "repository_id": target.repo.id,
                "repository_name": target.repo.name,
            }
            for target in targets
            for item in target.client.tags(search)
        ]
        return {
            "ok": True,
            "repository": targets[0].repo.public_dict(self.token_loaded(targets[0].repo)) if len(targets) == 1 else None,
            "repositories": [target.repo.public_dict(self.token_loaded(target.repo)) for target in targets],
            "tags": tags,
        }

    def common_refs(self, repository_ids: list[str] | None = None) -> dict[str, Any]:
        if repository_ids is None:
            # The Workbench CI repository is an orchestration target, never part of
            # a product's common source branch calculation.
            targets = [self.target(repo_id) for repo_id in self.release_repository_ids()]
        else:
            # Feature creation and packaging may include the config repository
            # when calculating refs shared by the selected repositories.
            targets = []
            ci_repo_id = str(self.config.get("feature_package_ci", {}).get("repository_id") or "")
            for repo_id in repository_ids:
                repo = self.store.get(str(repo_id))
                if not repo.enabled or repo.id == ci_repo_id:
                    raise ValueError(f"仓库未启用：{repo_id}")
                targets.append(OperationTarget(repo=repo, client=self.client_for(repo)))
        if not targets:
            raise ValueError("没有启用的仓库")

        repositories = [target.repo.public_dict(self.token_loaded(target.repo)) for target in targets]
        branch_maps: list[dict[str, dict[str, Any]]] = []
        tag_maps: list[dict[str, dict[str, Any]]] = []
        for target in targets:
            target.client.project()
            branch_maps.append({item["name"]: item for item in (summarize_branch(branch) for branch in target.client.branches())})
            tag_maps.append({item["name"]: item for item in (summarize_tag(tag) for tag in target.client.tags())})

        branch_names = sorted(set.intersection(*(set(items) for items in branch_maps))) if branch_maps else []
        tag_names = sorted(set.intersection(*(set(items) for items in tag_maps))) if tag_maps else []
        branches = [branch_maps[0][name] for name in branch_names]
        tags = [tag_maps[0][name] for name in tag_names]
        feature_sources = [branch for branch in branches if branch["kind"] in {"release", "bugfix", "feature"}]
        feature_branches = [branch for branch in branches if branch["kind"] == "feature"]
        return {
            "ok": True,
            "repositories": repositories,
            "branches": branches,
            "tags": tags,
            "refs": branches + tags,
            "feature_sources": feature_sources,
            "feature_branches": feature_branches,
        }

    def resident_package(self, tag: str) -> dict[str, Any]:
        tag = require_resident_tag(tag)
        local_package = self.local_resident_package(tag)
        if local_package.get("status") != "pending_or_missing":
            return local_package
        gitlab_package = self.gitlab_resident_package(tag)
        return gitlab_package or local_package

    def local_resident_package(self, tag: str) -> dict[str, Any]:
        artifact_dir = RESIDENT_ARTIFACT_ROOT / tag
        build_info_path = artifact_dir / RESIDENT_BUILD_INFO_FILE
        artifact_path = artifact_dir / RESIDENT_ARTIFACT_FILE
        manifest_path = artifact_dir / "manifest.json"
        if not build_info_path.exists():
            return {
                "ok": True,
                "status": "pending_or_missing",
                "tag": tag,
                "artifact_dir": str(artifact_dir),
                "artifact_path": str(artifact_path),
            }
        build_info = json.loads(build_info_path.read_text(encoding="utf-8"))
        package = dict(build_info)
        package.setdefault("tag", tag)
        package.setdefault("artifact_dir", str(artifact_dir))
        package.setdefault("artifact_path", str(artifact_path))
        package.setdefault("status", "ready")
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(manifest, dict):
                package.update({key: value for key, value in manifest.items() if key not in {"status"}})
                if package.get("cloud_dir"):
                    package["artifact_path"] = package["cloud_dir"]
                package.setdefault("artifact_source", "cloud")
                package.setdefault("message", "resident 包已发布到云盘")
        return {"ok": True, **package}

    def schedules(self) -> dict[str, Any]:
        data = self.release_tasks()
        return {"ok": True, "schedules": data["tasks"], "runs": data["runs"], "tasks": data["tasks"]}

    def release_tasks(self) -> dict[str, Any]:
        self.refresh_building_release_runs()
        return {"ok": True, "tasks": load_release_tasks(), "runs": load_release_runs()}

    def simos_repository(self) -> RepositoryConfig | None:
        for repo in self.store.enabled():
            if is_simos_repo(repo):
                return repo
        return None

    def sim_test_tasks(self) -> dict[str, Any]:
        self.refresh_sim_test_tasks()
        tasks = sorted(load_sim_test_tasks(), key=lambda item: str(item.get("created_at") or ""), reverse=True)
        return {"ok": True, "tasks": tasks}

    def sim_test_task(self, task_id: str) -> dict[str, Any]:
        task_id = require_sim_test_id(task_id)
        self.refresh_sim_test_tasks()
        task = next((item for item in load_sim_test_tasks() if item.get("id") == task_id), None)
        if task is None:
            raise SimTestNotFound(f"自动化测试任务不存在：{task_id}")
        return {"ok": True, "task": task}

    def delete_sim_test_task(self, task_id: str) -> dict[str, Any]:
        task_id = require_sim_test_id(task_id)
        with SIM_TEST_TASKS_LOCK:
            tasks = load_sim_test_tasks()
            if not any(item.get("id") == task_id for item in tasks):
                raise SimTestNotFound(f"自动化测试任务不存在：{task_id}")
            save_sim_test_tasks([item for item in tasks if item.get("id") != task_id])
        # 只清理 webapp 本地报告目录；GitLab pipeline、Tag、registry/云盘产物均保留。
        report_dir = SIM_TEST_REPORT_ROOT / task_id
        if report_dir.is_dir():
            shutil.rmtree(report_dir, ignore_errors=True)
        return {"ok": True, "deleted": task_id}

    def create_sim_test_task(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not sim_package_enabled():
            raise ValueError("x86 仿真包功能未启用")
        tag = require_resident_tag(str(payload.get("tag") or ""))
        test_target = normalize_sim_test_target(payload.get("test_target"))
        note = normalize_sim_test_note(payload.get("note"))
        tag_item = self.simos_tag_item(tag)
        message = str(tag_item.get("message") or "")
        if not sim_tag_supports_package(message):
            raise ValueError("该 Tag 是双配置发版，不支持 x86 仿真包；请选择单配置 Tag")
        if not self.simos_tag_supports_x86_package(tag, tag_item):
            raise ValueError(
                "该 Tag 的 CI 不支持 x86 仿真包（缺少 sim_package_x86）；"
                "请将 simos x86 CI 合入 Tag 来源分支后重新创建 Tag，或改选支持 x86 的 Tag"
            )
        task_id = new_sim_test_id()
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        task = new_sim_test_task_record(
            task_id=task_id,
            tag=tag,
            version=version_hint_from_ref(tag),
            test_target=test_target,
            note=note,
            trigger="panel",
            release_run_id="",
            now=now,
        )
        metadata = cloud_metadata(message)
        original = next((run for run in reversed(load_release_runs()) if run.get("tag_name") == tag and run.get("cloud_relative")), {})
        destination = str(original.get("cloud_relative") or metadata.get("SIMOS_CLOUD_RELATIVE") or "")
        publication_id = str(original.get("publication_id") or metadata.get("SIMOS_PUBLICATION_ID") or tag)
        if payload.get("cloud_path_template") or not destination:
            destination = cloud_destination(payload, version_hint_from_ref(tag), tag, task_id, now)["cloud_relative"]
            publication_id = task_id
        task.update({"cloud_relative": destination, "publication_id": publication_id})
        save_sim_test_task(task)
        sim_task = {
            "task_id": task_id,
            "mode": "only",
            "test_target": test_target,
            "note": note,
            "trigger": "panel",
            "release_run_id": "",
        }
        try:
            pipeline = self.start_simos_pipeline(
                tag,
                None,
                None,
                sim_task,
                config_matrix_from_tag_message(message),
                destination,
                publication_id,
            )
        except (ValueError, GitLabError) as exc:
            task = {
                **task,
                "test_status": "failed",
                "error": f"启动仿真包 Pipeline 失败：{exc}",
                "updated_at": now.isoformat(),
                "finished_at": now.isoformat(),
                "events": list(task.get("events") or []) + [{"status": "failed", "at": now.isoformat(), "source": "webapp"}],
            }
            save_sim_test_task(task)
            return {"ok": False, "error": str(exc), "task": task, "pipeline": {}}
        task = update_sim_task_pipeline(task, pipeline, now)
        save_sim_test_task(task)
        return {"ok": True, "task": task, "pipeline": pipeline}

    def simos_tag_item(self, tag: str) -> dict[str, Any]:
        target = self.optional_simos_target()
        if target is None:
            raise ValueError("自动化测试需要启用 simos 仓库")
        for item in target.client.tags(tag):
            if str(item.get("name") or "") == tag:
                return item
        raise ValueError(f"simos Tag 不存在：{tag}")

    def simos_tag_supports_x86_package(self, tag: str, tag_item: dict[str, Any] | None = None) -> bool:
        """Tag pipeline uses the CI file frozen in that tag; old tags cannot build x86."""
        target = self.optional_simos_target()
        if target is None:
            raise ValueError("自动化测试需要启用 simos 仓库")
        get_file_text = getattr(target.client, "get_file_text", None)
        if not callable(get_file_text):
            return True
        item = tag_item if tag_item is not None else self.simos_tag_item(tag)
        refs = [tag]
        commit_id = str((item.get("commit") or {}).get("id") or item.get("target") or "")
        if commit_id and commit_id != tag:
            refs.append(commit_id)
        for ref in refs:
            try:
                text = str(get_file_text(".gitlab-ci.yml", ref) or "")
            except GitLabError as exc:
                if exc.status == 404:
                    continue
                raise
            return "sim_package_x86" in text and "SIMOS_X86_PACKAGE" in text
        return False

    def apply_sim_test_result(
        self,
        payload: dict[str, Any],
        report_file: tuple[str, bytes] | None = None,
    ) -> dict[str, Any]:
        task_id = require_sim_test_id(str(payload.get("task_id") or ""))
        status = str(payload.get("status") or "").lower()
        if status not in {"running", "passed", "failed"}:
            raise ValueError("status 只能是 running、passed 或 failed")
        summary = str(payload.get("summary") or "")
        report_url = str(payload.get("report_url") or "")
        finished_at = str(payload.get("finished_at") or "")
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        with SIM_TEST_TASKS_LOCK:
            tasks = load_sim_test_tasks()
            task = next((item for item in tasks if item.get("id") == task_id), None)
            if task is None:
                raise SimTestNotFound(f"自动化测试任务不存在：{task_id}")
            report = dict(task.get("report") or {})
            if report_url:
                report["url"] = report_url
            if summary:
                report["summary"] = summary
            if report_file is not None:
                local_path = write_sim_report_file(task_id, report_file[0], report_file[1])
                report["local_path"] = str(local_path)
            elif report_url and not report.get("local_path"):
                try:
                    local_path = download_sim_report(task_id, report_url)
                    if local_path:
                        report["local_path"] = str(local_path)
                except Exception as exc:
                    task["error"] = f"报告下载失败：{exc}"
            updated = {
                **task,
                "test_status": status,
                "report": report,
                "updated_at": now.isoformat(),
            }
            if status in {"passed", "failed"}:
                updated["finished_at"] = finished_at or now.isoformat()
            if status == "running":
                # 平台定时回调 running 表示任务仍在推进，重置等待截止时间。
                updated["deadline_at"] = (now + timedelta(hours=normalize_sim_timeout_hours(updated.get("timeout_hours")))).isoformat()
            if report.get("local_path") and os.environ.get("GITOPS_CLOUD_UPLOAD_SSH_KEY", "").strip():
                try:
                    report["cloud_dir"] = upload_sim_report_to_cloud(updated, Path(str(report["local_path"])))
                except Exception as exc:
                    updated["error"] = f"报告云盘上传失败：{exc}"
            updated["report"] = report
            updated["events"] = append_sim_task_event(updated, status, now.isoformat(), "callback")
            save_sim_test_tasks([updated if item.get("id") == task_id else item for item in tasks])
            return {"ok": True, "task": updated}

    def adjust_sim_test_timeout(self, task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        task_id = require_sim_test_id(task_id)
        timeout_hours = normalize_sim_timeout_hours(payload.get("timeout_hours"))
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        with SIM_TEST_TASKS_LOCK:
            tasks = load_sim_test_tasks()
            task = next((item for item in tasks if item.get("id") == task_id), None)
            if task is None:
                raise SimTestNotFound(f"自动化测试任务不存在：{task_id}")
            updated = {
                **task,
                "timeout_hours": timeout_hours,
                "deadline_at": (now + timedelta(hours=timeout_hours)).isoformat(),
                "updated_at": now.isoformat(),
            }
            updated["events"] = append_sim_task_event(updated, "timeout_adjusted", now.isoformat(), "webapp")
            save_sim_test_tasks([updated if item.get("id") == task_id else item for item in tasks])
            return {"ok": True, "task": updated}

    def renotify_sim_test_task(self, task_id: str) -> dict[str, Any]:
        task_id = require_sim_test_id(task_id)
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        with SIM_TEST_TASKS_LOCK:
            tasks = load_sim_test_tasks()
            task = next((item for item in tasks if item.get("id") == task_id), None)
            if task is None:
                raise SimTestNotFound(f"自动化测试任务不存在：{task_id}")
            targets = self.sim_notify_targets()
            payload = self.build_sim_notify_payload(task)
            results = post_sim_notify_targets(payload, targets)
            any_success = any(item.get("status") == "success" for item in results)
            notify_status = "success" if all(item.get("status") == "success" for item in results) else "partial" if any_success else "failed"
            timeout_hours = normalize_sim_timeout_hours(task.get("timeout_hours"))
            stored_payload = copy_json_value(payload)
            if isinstance(stored_payload.get("callback"), dict):
                stored_payload["callback"]["token"] = "***"
            updated = {
                **task,
                "notify": {"status": notify_status, "targets": results},
                "payload": stored_payload,
                "test_status": "notified" if any_success else "notify_failed",
                "updated_at": now.isoformat(),
                "deadline_at": (now + timedelta(hours=timeout_hours)).isoformat() if any_success else task.get("deadline_at", ""),
                "error": "" if any_success else "通知目标全部失败",
            }
            updated["events"] = append_sim_task_event(updated, "renotify", now.isoformat(), "webapp")
            save_sim_test_tasks([updated if item.get("id") == task_id else item for item in tasks])
            return {"ok": any_success, "task": updated, "targets": results}

    def reupload_sim_test_report(self, task_id: str) -> dict[str, Any]:
        task_id = require_sim_test_id(task_id)
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        with SIM_TEST_TASKS_LOCK:
            tasks = load_sim_test_tasks()
            task = next((item for item in tasks if item.get("id") == task_id), None)
            if task is None:
                raise SimTestNotFound(f"自动化测试任务不存在：{task_id}")
            report = dict(task.get("report") or {})
            local_path = Path(str(report.get("local_path") or ""))
            if not local_path.is_file() and report.get("url"):
                local_path = download_sim_report(task_id, str(report["url"])) or local_path
                if local_path.is_file():
                    report["local_path"] = str(local_path)
            if not local_path.is_file():
                raise ValueError("报告文件不存在，且没有可下载的 report_url")
            cloud_dir = upload_sim_report_to_cloud(task, local_path)
            report["cloud_dir"] = cloud_dir
            updated = {
                **task,
                "report": report,
                "updated_at": now.isoformat(),
                "events": append_sim_task_event(task, "report_reuploaded", now.isoformat(), "webapp"),
            }
            save_sim_test_tasks([updated if item.get("id") == task_id else item for item in tasks])
            return {"ok": True, "task": updated, "cloud_dir": cloud_dir}

    def sim_notify_targets(self) -> list[dict[str, str]]:
        targets = self.sim_notify_targets_optional()
        if targets:
            return targets
        raise ValueError(
            "未配置通知目标：请在 Workbench .env 配置 GITOPS_SIM_NOTIFY_TARGETS，"
            "或在 simos 项目 GitLab CI/CD Variables 配置 SIMOS_SIM_NOTIFY_TARGETS"
            "（Workbench 使用的 GitLab Token 需要 Maintainer 权限）"
        )

    def sim_notify_targets_optional(self) -> list[dict[str, str]]:
        """Prefer Workbench env config; fall back to the simos project CI variable."""
        targets = load_sim_notify_targets()
        if targets:
            return targets
        raw = self.sim_ci_variable("SIMOS_SIM_NOTIFY_TARGETS")
        if not raw:
            return []
        try:
            return parse_sim_notify_targets(raw)
        except ValueError:
            return []

    def sim_ci_variable(self, key: str) -> str:
        target = self.optional_simos_target()
        if target is None:
            return ""
        get_variable = getattr(target.client, "ci_variable_value", None)
        if not callable(get_variable):
            return ""
        try:
            return str(get_variable(key) or "").strip()
        except GitLabError:
            return ""

    def sim_callback_token_value(self) -> str:
        return sim_callback_token() or self.sim_ci_variable("SIMOS_SIM_NOTIFY_CALLBACK_TOKEN")

    def sim_callback_url_value(self) -> str:
        return sim_callback_url() or self.sim_ci_variable("SIMOS_SIM_NOTIFY_CALLBACK_URL")

    def retry_sim_test_task(self, task_id: str) -> dict[str, Any]:
        """Create a new task ID, reuse the packages of the source task, and notify again."""
        task_id = require_sim_test_id(task_id)
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        source = next((item for item in load_sim_test_tasks() if item.get("id") == task_id), None)
        if source is None:
            raise SimTestNotFound(f"自动化测试任务不存在：{task_id}")
        source = merge_sim_test_artifacts(source, self.simos_repository())
        packages = copy_json_value(source.get("packages") or {})
        if not packages.get("x86") and not packages.get("arm"):
            raise ValueError("源任务还没有可复用的包，请等待构建完成后再重试")
        targets = self.sim_notify_targets()
        task = new_sim_test_task_record(
            task_id=new_sim_test_id(),
            tag=str(source.get("tag") or ""),
            version=str(source.get("version") or ""),
            test_target=source.get("test_target"),
            note=source.get("note"),
            trigger="retry",
            release_run_id="",
            now=now,
        )
        task["retried_from"] = str(source.get("id") or "")
        task["packages"] = packages
        task["pipeline_id"] = str(source.get("pipeline_id") or "")
        task["pipeline_url"] = str(source.get("pipeline_url") or "")
        task["timeout_hours"] = normalize_sim_timeout_hours(source.get("timeout_hours"))
        payload = self.build_sim_notify_payload({**task, "payload": copy_json_value(source.get("payload"))})
        payload["task_id"] = task["id"]
        results = post_sim_notify_targets(payload, targets)
        any_success = any(item.get("status") == "success" for item in results)
        notify_status = "success" if all(item.get("status") == "success" for item in results) else "partial" if any_success else "failed"
        stored_payload = copy_json_value(payload)
        if isinstance(stored_payload.get("callback"), dict):
            stored_payload["callback"]["token"] = "***"
        timeout_hours = normalize_sim_timeout_hours(task.get("timeout_hours"))
        updated = {
            **task,
            "notify": {"status": notify_status, "targets": results},
            "payload": stored_payload,
            "test_status": "notified" if any_success else "notify_failed",
            "updated_at": now.isoformat(),
            "deadline_at": (now + timedelta(hours=timeout_hours)).isoformat() if any_success else "",
            "error": "" if any_success else "通知目标全部失败",
        }
        updated["events"] = append_sim_task_event(updated, "retry", now.isoformat(), "webapp")
        updated["events"] = append_sim_task_event(updated, updated["test_status"], now.isoformat(), "webapp")
        save_sim_test_task(updated)
        return {"ok": any_success, "task": updated, "targets": results, "retried_from": task["retried_from"]}

    def query_sim_test_status(self, task_id: str) -> dict[str, Any]:
        task_id = require_sim_test_id(task_id)
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        task = next((item for item in load_sim_test_tasks() if item.get("id") == task_id), None)
        if task is None:
            raise SimTestNotFound(f"自动化测试任务不存在：{task_id}")
        url, headers = self.resolve_sim_status_query(task_id)
        try:
            request = Request(url, headers=headers, method="GET")
            context = None if sim_status_ssl_verify() else ssl._create_unverified_context()
            with urlopen(request, timeout=15, context=context) as response:
                body = response.read().decode("utf-8", errors="replace")
                http_code = str(getattr(response, "status", "") or response.getcode())
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:400]
            raise ValueError(f"状态查询失败：HTTP {exc.code}{(' ' + detail) if detail else ''}") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ValueError(f"状态查询失败：{exc}") from exc
        try:
            data = json.loads(body or "{}")
        except json.JSONDecodeError as exc:
            raise ValueError(f"状态查询返回非 JSON：{body[:200]}") from exc
        detail_item = extract_sim_platform_detail(data)
        raw_status = sim_platform_field(detail_item, "status", "task_status", "test_status", "testStatus", "state", "testState", "taskStatus")
        mapped = map_sim_platform_status(raw_status)
        summary = sim_platform_field(detail_item, "summary", "result_summary", "conclusion", "message", "remark")
        report_url = sim_platform_field(detail_item, "report_url", "reportUrl", "report_link", "reportLink")
        report = detail_item.get("report") if isinstance(detail_item.get("report"), dict) else {}
        if not report_url and isinstance(report, dict):
            report_url = str(report.get("url") or report.get("report_url") or report.get("html_url") or "")
        finished_at = sim_platform_field(detail_item, "finished_at", "finishedAt", "end_time", "endTime", "update_time", "updateTime")
        updated = task
        if mapped:
            updated = set_sim_task_status(updated, mapped, now, "platform-query")
            report_data = dict(updated.get("report") or {})
            if report_url:
                report_data["url"] = report_url
            if summary:
                report_data["summary"] = summary
            updated = {**updated, "report": report_data}
            if mapped in {"passed", "failed", "timeout"}:
                updated["finished_at"] = str(finished_at or updated.get("finished_at") or now.isoformat())
        platform_detail = {
            "queried_at": now.isoformat(),
            "url": url,
            "http_code": http_code,
            "status": raw_status,
            "mapped_status": mapped,
            "summary": summary,
            "report_url": report_url,
            "finished_at": finished_at,
            "response": data,
        }
        updated = {**updated, "status_queried_at": now.isoformat(), "platform_detail": platform_detail}
        with SIM_TEST_TASKS_LOCK:
            tasks = load_sim_test_tasks()
            save_sim_test_tasks([updated if item.get("id") == task_id else item for item in tasks])
        return {
            "ok": True,
            "task": updated,
            "detail": platform_detail,
            "status": raw_status,
            "mapped_status": mapped,
            "message": summary,
        }

    def resolve_sim_status_query(self, task_id: str) -> tuple[str, dict[str, str]]:
        template = os.environ.get("SIMOS_TEST_PLATFORM_STATUS_URL", "").strip()
        try:
            targets = self.sim_notify_targets_optional()
        except ValueError:
            # A malformed notify-target config must not block an explicitly configured query URL.
            targets = []
        if template:
            if "{task_id}" in template:
                url = template.replace("{task_id}", quote(task_id, safe=""))
            elif template.rstrip("/").endswith("/sim-test-tasks"):
                url = f"{template.rstrip('/')}/{quote(task_id, safe='')}/detail"
            else:
                url = f"{template.rstrip('/')}/{quote(task_id, safe='')}"
        else:
            base = next((item["url"] for item in targets if item["url"].rstrip("/").endswith("/sim-test-tasks")), "")
            if not base:
                raise ValueError(
                    "未配置状态查询地址：请在 Workbench .env 设置 "
                    "SIMOS_TEST_PLATFORM_STATUS_URL=https://<平台>/api/v1/cicd/sim-test-tasks/{task_id}/detail"
                )
            url = f"{base.rstrip('/')}/{quote(task_id, safe='')}/detail"
        headers = {"Accept": "application/json"}
        platform_token = os.environ.get(
            "SIMOS_TEST_PLATFORM_TOKEN",
            os.environ.get("GITOPS_SIM_PLATFORM_TOKEN", ""),
        ).strip()
        if not platform_token:
            platform_token = next((item.get("token") or "" for item in targets if item.get("token")), "")
        if platform_token:
            headers["Authorization"] = f"Bearer {platform_token}"
        callback_token = self.sim_callback_token_value()
        if callback_token:
            headers["X-Sim-Test-Token"] = callback_token
        return url, headers

    def build_sim_notify_payload(self, task: dict[str, Any]) -> dict[str, Any]:
        payload = copy_json_value(task.get("payload"))
        if not isinstance(payload, dict) or not payload:
            payload = {
                "event": "sim_test_task_created",
                "task_id": task.get("id", ""),
                "tag": task.get("tag", ""),
                "version": task.get("version", ""),
                "commit": "",
                "test_target": task.get("test_target", "both"),
                "note": task.get("note", ""),
                "packages": {"x86": None, "arm": None},
                "pipeline": {"id": task.get("pipeline_id", ""), "url": task.get("pipeline_url", "")},
                "callback": {},
            }
        packages = payload.get("packages") if isinstance(payload.get("packages"), dict) else {}
        if not packages.get("x86"):
            packages["x86"] = copy_json_value((task.get("packages") or {}).get("x86"))
        if not packages.get("arm"):
            packages["arm"] = copy_json_value((task.get("packages") or {}).get("arm"))
        payload["packages"] = packages
        payload["task_id"] = payload.get("task_id") or task.get("id", "")
        payload["tag"] = payload.get("tag") or task.get("tag", "")
        payload["version"] = payload.get("version") or task.get("version", "")
        payload["test_target"] = payload.get("test_target") or task.get("test_target", "both")
        payload["note"] = payload.get("note") or task.get("note", "")
        payload.setdefault("pipeline", {"id": task.get("pipeline_id", ""), "url": task.get("pipeline_url", "")})
        callback = payload.get("callback") if isinstance(payload.get("callback"), dict) else {}
        callback["result_url"] = callback.get("result_url") or self.sim_callback_url_value()
        if not callback.get("result_url"):
            raise ValueError("GITOPS_SIM_RESULT_URL 未配置，无法重发通知")
        token = self.sim_callback_token_value()
        if token and callback.get("token") in {"", "***", None}:
            callback["token"] = token
        if callback.get("token") in {"", "***", None}:
            raise ValueError("SIMOS_SIM_NOTIFY_CALLBACK_TOKEN 未配置，无法重发通知")
        callback.setdefault("instruction", "测试结束后 POST {task_id, status, report_url|report 文件} 至 result_url")
        payload["callback"] = callback
        return payload

    def refresh_sim_test_tasks(self, now: datetime | None = None) -> list[dict[str, Any]]:
        current = now or datetime.now(ZoneInfo("Asia/Shanghai"))
        tasks = load_sim_test_tasks()
        refreshed: dict[str, dict[str, Any]] = {}
        originals: dict[str, str] = {}
        for task in tasks:
            task_id = str(task.get("id") or "")
            if not task_id:
                continue
            originals[task_id] = str(task.get("updated_at") or "")
            refreshed[task_id] = self.refresh_sim_test_task(task, current)
        with SIM_TEST_TASKS_LOCK:
            latest = load_sim_test_tasks()
            merged: list[dict[str, Any]] = []
            changed = False
            for task in latest:
                task_id = str(task.get("id") or "")
                updated = refreshed.get(task_id)
                # 回调可能在本轮刷新期间写入；只有快照未变化时才覆盖。
                if updated is not None and originals.get(task_id) == str(task.get("updated_at") or ""):
                    if updated != task:
                        changed = True
                    merged.append(updated)
                else:
                    merged.append(task)
            if changed:
                save_sim_test_tasks(merged)
            return merged

    def refresh_sim_test_task(self, task: dict[str, Any], now: datetime) -> dict[str, Any]:
        updated = merge_sim_test_artifacts(task, self.simos_repository())
        status = str(updated.get("test_status") or "queued")
        if status in {"queued", "building", "packaged"}:
            updated = self.refresh_sim_pipeline_state(updated, now)
            status = str(updated.get("test_status") or status)
        if status in {"notified", "running"}:
            updated = self.poll_sim_test_platform(updated, now)
            deadline_at = str(updated.get("deadline_at") or "")
            if not deadline_at:
                base = str(updated.get("updated_at") or updated.get("created_at") or now.isoformat())
                try:
                    base_time = datetime.fromisoformat(base)
                except ValueError:
                    base_time = now
                deadline_at = (base_time + timedelta(hours=normalize_sim_timeout_hours(updated.get("timeout_hours")))).isoformat()
                updated = {**updated, "deadline_at": deadline_at}
            if deadline_at:
                try:
                    deadline = datetime.fromisoformat(deadline_at)
                    if now >= deadline:
                        updated = set_sim_task_status(updated, "timeout", now, "timeout")
                except ValueError:
                    pass
        return updated

    def refresh_sim_pipeline_state(self, task: dict[str, Any], now: datetime) -> dict[str, Any]:
        pipeline_id = str(task.get("pipeline_id") or "")
        tag = str(task.get("tag") or "")
        if not pipeline_id or not tag:
            return task
        target = self.optional_simos_target()
        if target is None:
            return task
        pipelines = getattr(target.client, "pipelines", None)
        jobs_api = getattr(target.client, "pipeline_jobs", None)
        if not callable(pipelines):
            return task
        try:
            pipeline = next((item for item in pipelines(ref=tag) if str(item.get("id") or item.get("pipeline_id") or "") == pipeline_id), None)
        except Exception:
            return task
        if not pipeline:
            return task
        pipeline_status = str(pipeline.get("status") or "").lower()
        if pipeline_status in {"pending", "created", "waiting_for_resource", "preparing"}:
            return set_sim_task_status(task, "building", now, "pipeline")
        if pipeline_status in {"failed", "canceled", "cancelled"}:
            return set_sim_task_status(task, "failed", now, "pipeline", error=f"Pipeline 状态：{pipeline_status}")
        jobs: list[dict[str, Any]] = []
        if callable(jobs_api):
            try:
                jobs = list(jobs_api(pipeline_id))
            except Exception:
                jobs = []
        job_map = {str(item.get("name") or ""): item for item in jobs}
        sim_job = job_map.get("sim_package_x86") or {}
        notify_job = job_map.get("notify_sim_test") or {}
        sim_status = str(sim_job.get("status") or "").lower()
        notify_status = str(notify_job.get("status") or "").lower()
        if sim_status == "failed":
            return set_sim_task_status(task, "failed", now, "pipeline", error="sim_package_x86 失败")
        if notify_status == "failed":
            return set_sim_task_status(task, "notify_failed", now, "pipeline", error="notify_sim_test 失败，可重发通知")
        if notify_status == "success":
            notified = set_sim_task_status(task, "notified", now, "pipeline")
            if not notified.get("deadline_at"):
                notified["deadline_at"] = (now + timedelta(hours=normalize_sim_timeout_hours(notified.get("timeout_hours")))).isoformat()
            return notified
        if pipeline_status == "running" and sim_status in {"running", "pending", "created"}:
            return set_sim_task_status(task, "building", now, "pipeline")
        if sim_status == "success":
            return set_sim_task_status(task, "packaged", now, "pipeline")
        if pipeline_status == "success":
            return set_sim_task_status(task, "packaged", now, "pipeline")
        return task

    def poll_sim_test_platform(self, task: dict[str, Any], now: datetime) -> dict[str, Any]:
        url_template = os.environ.get("SIMOS_TEST_PLATFORM_STATUS_URL", "").strip()
        if not url_template:
            return task
        interval = sim_status_poll_seconds()
        last = str(task.get("status_polled_at") or "")
        if last:
            try:
                if (now - datetime.fromisoformat(last)).total_seconds() < interval:
                    return task
            except ValueError:
                pass
        task = {**task, "status_polled_at": now.isoformat()}
        url = url_template.replace("{task_id}", quote(str(task.get("id") or ""), safe=""))
        token = self.sim_callback_token_value()
        headers = {"Accept": "application/json"}
        if token:
            headers["X-Sim-Test-Token"] = token
        try:
            request = Request(url, headers=headers, method="GET")
            context = None if sim_status_ssl_verify() else ssl._create_unverified_context()
            with urlopen(request, timeout=10, context=context) as response:
                data = json.loads(response.read().decode("utf-8") or "{}")
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError, OSError):
            return task
        if not isinstance(data, dict):
            return task
        status = str(data.get("status") or "").lower()
        if status not in {"running", "passed", "failed"}:
            return task
        updated = apply_sim_status_payload(task, data, now, "poll")
        return updated

    def feature_package_runs(self) -> dict[str, Any]:
        self.refresh_feature_package_runs()
        runs = sorted(load_feature_package_runs(), key=lambda item: str(item.get("started_at") or ""), reverse=True)
        return {"ok": True, "runs": runs}

    def feature_package_run(self, run_id: str) -> dict[str, Any]:
        self.refresh_feature_package_runs()
        run = next((item for item in load_feature_package_runs() if item.get("id") == run_id), None)
        if run is None:
            raise ValueError("Feature 构建记录不存在")
        return {"ok": True, "run": run}

    def delete_feature_package_run(self, run_id: str) -> dict[str, Any]:
        run_id = str(run_id or "").strip()
        if not run_id:
            raise ValueError("Feature 构建记录 ID 不能为空")
        runs = load_feature_package_runs()
        if not any(item.get("id") == run_id for item in runs):
            raise ValueError("Feature 构建记录不存在")
        remaining = [item for item in runs if item.get("id") != run_id]
        save_feature_package_runs(remaining)
        return {"ok": True, "deleted": run_id, "runs": sorted(remaining, key=lambda item: str(item.get("started_at") or ""), reverse=True)}

    def save_schedule(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.save_release_task(payload)

    def save_release_task(self, payload: dict[str, Any]) -> dict[str, Any]:
        task = normalize_release_task(payload)
        validate_release_task_sim(task)
        tasks = load_release_tasks()
        next_tasks = [item for item in tasks if item["id"] != task["id"]]
        next_tasks.append(task)
        save_release_tasks(sorted(next_tasks, key=lambda item: item["id"]))
        return {"ok": True, "task": task, "schedule": task, "tasks": load_release_tasks(), "runs": load_release_runs()}

    def delete_schedule(self, schedule_id: str) -> dict[str, Any]:
        return self.delete_release_task(schedule_id)

    def delete_release_task(self, task_id: str) -> dict[str, Any]:
        task_id = require_schedule_id(task_id)
        tasks = load_release_tasks()
        next_tasks = [item for item in tasks if item["id"] != task_id]
        if len(next_tasks) == len(tasks):
            raise ValueError(f"自动任务不存在：{task_id}")
        save_release_tasks(next_tasks)
        runs = [item for item in load_release_runs() if item.get("task_id") != task_id and item.get("schedule_id") != task_id]
        save_release_runs(runs)
        return {"ok": True, "deleted": task_id, "tasks": load_release_tasks(), "runs": load_release_runs()}

    @release_runs_locked
    def delete_release_run(self, run_id: str) -> dict[str, Any]:
        run_id = str(run_id or "").strip()
        if not run_id:
            raise ValueError("发版运行 ID 不能为空")
        runs = load_release_runs()
        next_runs = [item for item in runs if item.get("id") != run_id]
        if len(next_runs) == len(runs):
            raise ValueError(f"发版运行不存在：{run_id}")
        save_release_runs(next_runs)
        return {"ok": True, "deleted": run_id, "runs": load_release_runs()}

    @release_runs_locked
    def clear_release_runs(self) -> dict[str, Any]:
        deleted_count = len(load_release_runs())
        save_release_runs([])
        return {"ok": True, "deleted_count": deleted_count, "runs": []}

    def schedule_runs(self, schedule_id: str) -> dict[str, Any]:
        schedule_id = require_schedule_id(schedule_id)
        runs = [item for item in load_release_runs() if item.get("task_id") == schedule_id or item.get("schedule_id") == schedule_id]
        return {"ok": True, "schedule_id": schedule_id, "runs": sorted(runs, key=lambda item: item.get("started_at", ""), reverse=True)}

    def schedule_dry_run(self, schedule_id: str, now: str | None = None) -> dict[str, Any]:
        task = self.get_release_task(schedule_id)
        return {"ok": True, "schedule": task, "task": task, "plan": self.resolve_release_plan(task, now)}

    def release_task_previews(self, now: str | None = None) -> dict[str, Any]:
        previews: list[dict[str, Any]] = []
        for task in load_release_tasks():
            try:
                plan = self.resolve_release_plan(task, now)
                previews.append(
                    {
                        "task_id": task["id"],
                        "task": task,
                        "ok": True,
                        "version": plan.get("version", ""),
                        "tag_name": plan.get("tag_name", ""),
                        "source_ref": plan.get("source_ref", ""),
                        "component_resolutions": plan.get("component_resolutions", []),
                        "config_matrix": plan.get("config_matrix", []),
                        "calculated_at": plan.get("planned_at", ""),
                        "plan": plan,
                    }
                )
            except Exception as exc:
                previews.append({"task_id": task["id"], "task": task, "ok": False, "error": str(exc)})
        return {"ok": True, "previews": previews}

    def schedule_run_now(self, schedule_id: str, now: str | None = None) -> dict[str, Any]:
        task = self.get_release_task(schedule_id)
        plan = self.resolve_release_plan(task, now)
        run = self.start_full_release_run(task, plan, trigger="manual")
        return {"ok": True, "schedule": task, "task": task, "plan": run.get("plan", plan), "run": run}

    def manual_release_run(self, payload: dict[str, Any]) -> dict[str, Any]:
        task = normalize_release_task(
            {
                **DEFAULT_SCHEDULE,
                "id": str(payload.get("task_id") or "manual-release"),
                "enabled": False,
                "name": str(payload.get("name") or "手动完整发版构建"),
                "default_ref": str(payload.get("source_ref") or payload.get("default_ref") or "fix"),
                "feature_fallback_ref": str(payload.get("feature_fallback_ref") or "release"),
                "config_ref": str(payload.get("config_ref") or ""),
                "config_matrix_enabled": payload.get("config_matrix_enabled", DEFAULT_SCHEDULE["config_matrix_enabled"]),
                "config_matrix": payload.get("config_matrix", DEFAULT_SCHEDULE["config_matrix"]),
                "source_ref_strategy": "fixed_ref",
                "version_source": str(payload.get("version_source") or "simos_version_info"),
                "manual_version_number": str(payload.get("manual_version_number") or payload.get("manual_version") or ""),
                "version_prefix_mode": str(payload.get("version_prefix_mode") or "auto"),
                "manual_version_prefix": str(payload.get("manual_version_prefix") or payload.get("version_prefix") or "V"),
                "force_week_bump": truthy(payload.get("force_week_bump", False)),
                "cloud_category": str(payload.get("cloud_category") or DEFAULT_SCHEDULE["cloud_category"]),
                "cloud_path_template": str(payload.get("cloud_path_template") or ""),
                "ota_target_envs": payload.get("ota_target_envs", payload.get("ota_target_env", DEFAULT_SCHEDULE["ota_target_envs"])),
                "build_sim_package": payload.get("build_sim_package", False),
                "sim_test_target": payload.get("sim_test_target", DEFAULT_SCHEDULE["sim_test_target"]),
                "sim_test_note": payload.get("sim_test_note", DEFAULT_SCHEDULE["sim_test_note"]),
            }
        )
        validate_release_task_sim(task)
        plan = self.resolve_release_plan(task, str(payload.get("now") or "") or None)
        run = self.start_full_release_run(task, plan, trigger="manual")
        return {"ok": True, "task": task, "plan": run.get("plan", plan), "run": run}

    def manual_release_preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        task = normalize_release_task(
            {
                **DEFAULT_SCHEDULE,
                **payload,
                "id": "manual-release-preview",
                "enabled": False,
                "default_ref": str(payload.get("source_ref") or payload.get("default_ref") or "fix"),
                "feature_fallback_ref": str(payload.get("feature_fallback_ref") or "release"),
                "source_ref_strategy": "fixed_ref",
                "version_source": str(payload.get("version_source") or "simos_version_info"),
                "version_prefix_mode": str(payload.get("version_prefix_mode") or "auto"),
                "manual_version_prefix": str(payload.get("manual_version_prefix") or "V"),
                "force_week_bump": truthy(payload.get("force_week_bump", False)),
            }
        )
        plan = self.resolve_release_plan(task, str(payload.get("now") or "") or None)
        simos_target = self.optional_simos_target()
        if simos_target is None:
            raise ValueError("发版任务需要启用 simos 仓库")
        software_yaml = software_yaml_text(simos_target.client, plan["source_ref"])
        version_info = simos_target.client.get_file_text(VERSION_INFO_PATH, plan["source_ref"])
        return {
            "ok": True,
            "current_version": normalize_version_number(require_existing_version(parse_version_info(version_info))),
            "version": plan["release_version"],
            "version_number": plan["version_number"],
            "tag_name": plan["tag_name"],
            "cloud_dir": plan["cloud_dir"],
            "changed_components": changed_components_from_software_baseline(
                plan["component_resolutions"], software_yaml_component_commits(software_yaml)
            ),
            "component_resolutions": plan["component_resolutions"],
        }

    def hotfix_refs(self) -> dict[str, Any]:
        """Collect common release tags and hotfix branches across release repositories."""
        repositories = self.release_repositories()
        if not repositories:
            raise ValueError("没有启用的业务仓库")
        targets = [self.target(repository.id) for repository in repositories]
        branch_maps: list[dict[str, dict[str, Any]]] = []
        tag_maps: list[dict[str, dict[str, Any]]] = []
        for target in targets:
            target.client.project()
            branch_maps.append({str(item.get("name") or ""): item for item in target.client.branches()})
            tag_maps.append({str(item.get("name") or ""): item for item in target.client.tags()})

        common_tags = set.intersection(*(set(item) for item in tag_maps)) if tag_maps else set()
        base_tags: list[dict[str, Any]] = []
        for name in common_tags:
            if not RESIDENT_TAG_PATTERN.fullmatch(name):
                continue
            meta = parse_release_tag(name)
            if meta:
                base_tags.append(meta)
        base_tags.sort(key=lambda item: (item["stamp"], item["name"]), reverse=True)

        common_branches = set.intersection(*(set(item) for item in branch_maps)) if branch_maps else set()
        hotfix_branches: list[dict[str, Any]] = []
        for name in common_branches:
            match = HOTFIX_BRANCH_RE.fullmatch(name)
            if not match:
                continue
            hotfix_branches.append(
                {
                    "name": name,
                    "base_version": normalize_optional_version(match.group(1)),
                    "description": match.group(2),
                }
            )
        hotfix_branches.sort(key=lambda item: item["name"], reverse=True)
        return {
            "targets": targets,
            "branch_maps": branch_maps,
            "tag_maps": tag_maps,
            "base_tags": base_tags,
            "branches": hotfix_branches,
        }

    def hotfix_overview(self) -> dict[str, Any]:
        self.refresh_building_release_runs()
        if self.optional_simos_target() is None:
            return {"ok": True, "base_tags": [], "branches": [], "runs": []}
        refs = self.hotfix_refs()
        runs = sorted(
            (run for run in load_release_runs() if run.get("hotfix")),
            key=lambda item: str(item.get("started_at") or ""),
            reverse=True,
        )
        return {
            "ok": True,
            "base_tags": refs["base_tags"][:50],
            "branches": refs["branches"],
            "runs": runs,
        }

    def create_hotfix_branch(self, payload: dict[str, Any]) -> dict[str, Any]:
        base_tag = require_resident_tag(str(payload.get("base_tag") or ""))
        description = require_hotfix_description(payload.get("description"))
        meta = parse_release_tag(base_tag)
        if meta is None:
            raise ValueError(f"无法从基线 Tag 解析版本号：{base_tag}")
        branch = hotfix_branch_name(meta["version"], description)
        repositories = self.release_repositories()
        if not repositories:
            raise ValueError("没有启用的业务仓库")
        targets = [self.target(repository.id) for repository in repositories]

        precheck: list[dict[str, Any]] = []
        pending: list[dict[str, Any]] = []
        for target in targets:
            item: dict[str, Any] = {
                "repository": target.repo.public_dict(self.token_loaded(target.repo)),
                "ok": True,
                "action": "create",
            }
            try:
                target.client.project()
                tag_item = next((tag for tag in target.client.tags() if str(tag.get("name") or "") == base_tag), None)
                if tag_item is None:
                    raise ValueError(f"仓库 {target.repo.id} 不存在基线 Tag {base_tag}")
                tag_commit = str((tag_item.get("commit") or {}).get("id") or "")
                if not tag_commit:
                    raise ValueError(f"仓库 {target.repo.id} 未读取到基线 Tag {base_tag} 的 commit")
                branch_names = set(target.client.branch_names())
                if branch in branch_names:
                    existing = target.client.branch(branch)
                    existing_commit = str((existing.get("commit") or {}).get("id") or "")
                    if existing_commit != tag_commit:
                        raise ValueError(f"分支 {branch} 已存在且不在基线 Tag 上，请更换描述或先处理现有分支")
                    item["action"] = "skip"
                else:
                    conflicts = ref_namespace_conflicts(branch, branch_names)
                    if conflicts:
                        raise ValueError(
                            f"仓库 {target.repo.id} 已存在分支 {conflicts[0]}，"
                            f"Git 不允许 {conflicts[0]} 与 {branch} 同时存在；"
                            f"来源 Tag {base_tag} 本身有效，请先重命名或删除该分支后再创建"
                        )
                pending.append({"target": target, "precheck": item})
            except Exception as exc:
                item.update({"ok": False, "error": str(exc)})
            precheck.append(item)

        if any(not item["ok"] for item in precheck):
            return {
                "ok": False,
                "operation": "create_hotfix_branch",
                "phase": "precheck",
                "base_tag": base_tag,
                "branch": branch,
                "results": precheck,
            }

        results: list[dict[str, Any]] = []
        overall_ok = True
        for entry in pending:
            target = entry["target"]
            item = entry["precheck"]
            try:
                if item.get("action") == "skip":
                    results.append({**item, "created": False, "existed": True, "protected": False})
                    continue
                target.client.create_branch(branch, base_tag)
                protection = BRANCH_PROTECTION["hotfix"]
                target.client.protect_branch(branch, **protection)
                results.append({**item, "created": True, "existed": False, "protected": True, "protection": protection})
            except Exception as exc:
                overall_ok = False
                error = str(exc)
                if "invalid reference name" in error.lower():
                    try:
                        conflicts = ref_namespace_conflicts(branch, set(target.client.branch_names()))
                    except Exception:
                        conflicts = []
                    if conflicts:
                        error = (
                            f"{error}；目标仓库已存在分支 {conflicts[0]}，"
                            f"Git 不允许 {conflicts[0]} 与 {branch} 同时存在，请先重命名或删除该分支"
                        )
                    else:
                        error = f"{error}；来源 Tag {base_tag} 已通过预检，请检查目标分支名是否与仓库已有分支命名冲突"
                results.append({**item, "ok": False, "created": False, "protected": False, "error": error})
        return {
            "ok": overall_ok,
            "operation": "create_hotfix_branch",
            "phase": "execute",
            "base_tag": base_tag,
            "base_version": meta["version"],
            "branch": branch,
            "results": results,
        }

    @staticmethod
    def validate_hotfix_release_payload(payload: dict[str, Any]) -> None:
        forbidden = {
            "tag_name",
            "version",
            "version_number",
            "release_version",
            "base_version",
            "component_resolutions",
            "repository_ids",
            "now",
            "force_week_bump",
            "version_prefix",
        }
        supplied = sorted(key for key in forbidden if key in payload)
        if supplied:
            raise ValueError(f"Hotfix 出包不接受客户端参数：{', '.join(supplied)}")

    def resolve_hotfix_plan(self, payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        self.validate_hotfix_release_payload(payload)
        branch = require_hotfix_branch(str(payload.get("branch") or ""))
        refs = self.hotfix_refs()
        targets: list[OperationTarget] = refs["targets"]
        branch_maps: list[dict[str, dict[str, Any]]] = refs["branch_maps"]
        tag_maps: list[dict[str, dict[str, Any]]] = refs["tag_maps"]
        base_tags: list[dict[str, Any]] = refs["base_tags"]

        for target, branch_map in zip(targets, branch_maps):
            if branch not in branch_map:
                raise ValueError(f"仓库 {target.repo.id} 不存在 Hotfix 分支 {branch}，请先创建分支或在全部仓库补齐")

        base_version = hotfix_branch_base_version(branch)
        provided_base_tag = str(payload.get("base_tag") or "").strip()
        base_tag_by_name = {item["name"]: item for item in base_tags}
        if provided_base_tag:
            base_tag_name = require_resident_tag(provided_base_tag)
            if base_tag_name not in base_tag_by_name:
                raise ValueError(f"基线 Tag 不在全部启用仓库中：{base_tag_name}")
        else:
            candidates = [
                item
                for item in base_tags
                if normalize_version_number(item["version"]) == normalize_version_number(base_version)
            ]
            if not candidates:
                raise ValueError(f"未找到 Hotfix 分支对应的基线 Tag：{base_version}")
            base_tag_name = candidates[0]["name"]
        base_tag_meta = base_tag_by_name.get(base_tag_name)
        if base_tag_meta is None or normalize_version_number(base_tag_meta["version"]) != normalize_version_number(base_version):
            raise ValueError(f"基线 Tag 版本与 Hotfix 分支基线版本 {base_version} 不一致")

        has_fix_commits = False
        for target, branch_map, tag_map in zip(targets, branch_maps, tag_maps):
            tag_item = tag_map.get(base_tag_name)
            if tag_item is None:
                raise ValueError(f"仓库 {target.repo.id} 不存在基线 Tag {base_tag_name}")
            tag_commit = str((tag_item.get("commit") or {}).get("id") or "")
            branch_item = branch_map.get(branch) or {}
            branch_commit = str((branch_item.get("commit") or {}).get("id") or "")
            if not branch_commit:
                branch_item = target.client.branch(branch)
                branch_commit = str((branch_item.get("commit") or {}).get("id") or "")
            if not branch_commit:
                raise ValueError(f"仓库 {target.repo.id} 未读取到 Hotfix 分支 {branch} 的 commit")
            if tag_commit and branch_commit != tag_commit:
                has_fix_commits = True
        if not has_fix_commits:
            raise ValueError("该分支相对基线 Tag 没有新提交，无需 Hotfix 出包；如需重打包请使用「重跑已有 Tag」")

        simos_target = next((target for target in targets if is_simos_repo(target.repo)), None)
        if simos_target is None:
            raise ValueError("Hotfix 出包需要启用 simos 仓库")
        current_version = self.version_from_version_info(simos_target, branch)
        if not current_version:
            raise ValueError(f"Hotfix 分支 {branch} 缺少 {VERSION_INFO_PATH} 版本号")

        used_versions: set[str] = set()
        for tag_map in tag_maps:
            for name in tag_map:
                tag_meta = parse_release_tag(name)
                if tag_meta:
                    used_versions.add(normalize_version_number(tag_meta["version"]))
        next_version = hotfix_next_version(current_version, used_versions)

        task = normalize_release_task(
            {
                **DEFAULT_SCHEDULE,
                "id": "hotfix-release",
                "enabled": False,
                "name": "Hotfix 出包",
                "default_ref": branch,
                "feature_fallback_ref": "release",
                "config_ref": str(payload.get("config_ref") or ""),
                "config_matrix_enabled": payload.get("config_matrix_enabled", DEFAULT_SCHEDULE["config_matrix_enabled"]),
                "config_matrix": payload.get("config_matrix", DEFAULT_SCHEDULE["config_matrix"]),
                "source_ref_strategy": "fixed_ref",
                "version_source": "simos_version_info",
                "version_prefix_mode": "auto",
                "manual_version_prefix": version_prefix(next_version) or "V",
                "force_week_bump": False,
                "cloud_category": str(payload.get("cloud_category") or DEFAULT_SCHEDULE["cloud_category"]),
                "cloud_path_template": str(payload.get("cloud_path_template") or ""),
                "ota_target_envs": payload.get("ota_target_envs", payload.get("ota_target_env", DEFAULT_SCHEDULE["ota_target_envs"])),
                "build_sim_package": payload.get("build_sim_package", False),
                "sim_test_target": payload.get("sim_test_target", DEFAULT_SCHEDULE["sim_test_target"]),
                "sim_test_note": payload.get("sim_test_note", DEFAULT_SCHEDULE["sim_test_note"]),
            }
        )
        validate_release_task_sim(task)
        config_matrix = resolve_config_matrix(task)
        if not config_matrix:
            raise ValueError("请选择 config 构建配置；关闭双配置矩阵时必须填写单配置分支")
        config_ref = config_matrix[0]["config_ref"] if config_matrix else str(task.get("config_ref") or "")
        cloud_category = self.require_package_cloud_category(task.get("cloud_category"))
        resolutions = self.resolve_full_release_components(branch, "release")
        local_now = datetime.now(ZoneInfo("Asia/Shanghai"))
        stamp = local_now.strftime("%Y%m%d%H%M")
        tag_name = default_tag_name(branch, next_version, stamp)
        plan = {
            "schedule_id": task["id"],
            "task_id": task["id"],
            "repository_id": simos_target.repo.id,
            "project": simos_target.repo.project,
            "ref": branch,
            "source_ref": branch,
            "feature_fallback_ref": "release",
            "component_resolutions": resolutions,
            "ota_target_envs": list(task.get("ota_target_envs") or []),
            "config_ref": config_ref,
            "config_matrix_enabled": bool(task.get("config_matrix_enabled", DEFAULT_SCHEDULE["config_matrix_enabled"])),
            "config_matrix": config_matrix,
            "config_refs": [item["config_ref"] for item in config_matrix],
            "config_matrix_value": config_matrix_value(config_matrix),
            "source_ref_slug": tag_source_name(branch),
            "version": next_version,
            "version_number": normalize_version_number(next_version),
            "version_prefix": version_prefix(next_version) or "V",
            "release_version": next_version,
            "tag_name": tag_name,
            "message": release_tag_message("hotfix release build", cloud_category, config_matrix, config_ref),
            "cloud_category": cloud_category,
            **cloud_destination(task, next_version, branch, tag_name, local_now),
            "planned_at": local_now.isoformat(),
            "repositories": [repo.public_dict(self.token_loaded(repo)) for repo in self.release_repositories()],
            "weekly_version": {
                "version_number": normalize_version_number(next_version),
                "requires_confirmation": False,
                "reason": "hotfix_bump",
                "week": week_key(local_now),
            },
            "force_week_bump": False,
            "build_sim_package": bool(task.get("build_sim_package", False)),
            "sim_test_target": normalize_sim_test_target(task.get("sim_test_target")),
            "sim_test_note": normalize_sim_test_note(task.get("sim_test_note")),
            "execution_type": "full_release",
            "hotfix": True,
            "force_version_update": True,
            "base_tag": base_tag_name,
            "hotfix_base_version": base_version,
            "hotfix_current_version": current_version,
        }
        return task, plan

    def hotfix_preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        _, plan = self.resolve_hotfix_plan(payload)
        return {
            "ok": True,
            "branch": plan["source_ref"],
            "base_tag": plan["base_tag"],
            "current_version": plan["hotfix_current_version"],
            "version": plan["version"],
            "version_number": plan["version_number"],
            "tag_name": plan["tag_name"],
            "cloud_dir": plan["cloud_dir"],
            "config_matrix": plan["config_matrix"],
            "component_resolutions": plan["component_resolutions"],
        }

    @release_runs_locked
    def hotfix_release(self, payload: dict[str, Any]) -> dict[str, Any]:
        task, plan = self.resolve_hotfix_plan(payload)
        run = self.start_full_release_run(task, plan, trigger="hotfix")
        return {"ok": True, "operation": "hotfix_release", "task": task, "plan": run.get("plan", plan), "run": run}

    def rerun_tag_release(self, payload: dict[str, Any]) -> dict[str, Any]:
        tag = require_resident_tag(str(payload.get("tag_name") or payload.get("tag") or ""))
        ota_target_envs = normalize_ota_target_envs(payload.get("ota_target_envs", payload.get("ota_target_env")))
        now = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
        run_id = new_release_run_id("rerun")
        original = next((run for run in reversed(load_release_runs()) if run.get("tag_name") == tag and run.get("cloud_relative")), {})
        tag_item = next((item for item in self.optional_simos_target().client.tags(tag) if item.get("name") == tag), {})
        metadata = cloud_metadata(str(tag_item.get("message") or ""))
        relative = str(original.get("cloud_relative") or metadata.get("SIMOS_CLOUD_RELATIVE") or "")
        publication_id = str(original.get("publication_id") or metadata.get("SIMOS_PUBLICATION_ID") or tag)
        if payload.get("cloud_path_template"):
            relative = cloud_destination(payload, version_hint_from_ref(tag), tag, run_id, datetime.fromisoformat(now))["cloud_relative"]
            publication_id = run_id
        try:
            pipeline = self.start_simos_pipeline(tag, ota_target_envs, cloud_relative=relative, publication_id=publication_id)
        except (ValueError, GitLabError) as exc:
            run = {
                "id": run_id,
                "cloud_relative": relative,
                "cloud_path_template": str(payload.get("cloud_path_template") or original.get("cloud_path_template") or ""),
                "publication_id": publication_id,
                "task_id": "",
                "schedule_id": "",
                "trigger": "rerun_tag",
                "execution_type": "rerun_existing_tag",
                "status": "failed",
                "tag_name": tag,
                "source_ref": tag,
                "ota_target_envs": ota_target_envs,
                "started_at": now,
                "updated_at": now,
                "finished_at": now,
                "error": f"Tag 已存在，但启动 API Pipeline 失败；可在修复后再次重跑：{exc}",
            }
            append_release_run(run)
            return {"ok": False, "run": run}
        package = self.resident_package(tag)
        status = "published" if package.get("status") in {"ready", "success"} else "building"
        run = {
            "id": run_id,
            "cloud_relative": relative,
            "cloud_path_template": str(payload.get("cloud_path_template") or original.get("cloud_path_template") or ""),
            "publication_id": publication_id,
            "task_id": "",
            "schedule_id": "",
            "trigger": "rerun_tag",
            "execution_type": "rerun_existing_tag",
            "status": status,
            "tag_name": tag,
            "source_ref": tag,
            "ota_target_envs": ota_target_envs,
            "started_at": now,
            "updated_at": now,
            "finished_at": now if status == "published" else "",
            "package": package,
            "cloud_dir": PUBLIC_ROOT + relative if relative else package.get("cloud_dir") or package.get("artifact_path") or "",
            "pipeline_id": pipeline.get("id") or pipeline.get("pipeline_id") or "",
            "pipeline_url": pipeline.get("web_url") or package.get("pipeline_url") or package.get("job_url") or "",
        }
        append_release_run(run)
        return {"ok": True, "run": run}

    @release_runs_locked
    def continue_release_run(self, run_id: str) -> dict[str, Any]:
        runs = load_release_runs()
        run = next((item for item in runs if item.get("id") == run_id), None)
        if run is None:
            raise ValueError(f"发版运行不存在：{run_id}")
        if run.get("execution_type") != "full_release":
            raise ValueError("只有完整发版运行可以继续")
        if run.get("status") not in {
            "waiting_weekly_version_confirmation",
            "waiting_version_mr",
            "merging_version_mr",
            "waiting_version_mr_retry",
        }:
            raise ValueError("该发版运行当前状态不可继续")
        if isinstance(run.get("version_merge"), dict):
            updated = self.resume_version_merge(run, self.release_run_now(run), retry_due_only=False)
            self.save_replaced_release_run(updated)
            return {"ok": True, "run": updated, "result": updated.get("result", {})}
        payload = dict(run.get("create_tag_payload") or {})
        if not payload:
            raise ValueError("运行记录缺少继续发版所需参数")
        result = self.create_tag(payload)
        updated = self.release_run_from_result(run.get("task") or {}, run.get("plan") or {}, result, str(run.get("trigger") or "manual"), run_id=run_id)
        if isinstance(updated.get("version_merge"), dict):
            self.save_replaced_release_run(updated)
            updated = self.request_version_merge(updated, self.release_run_now(updated))
        save_release_runs([updated if item.get("id") == run_id else item for item in runs])
        return {"ok": True, "run": updated, "result": result}

    @release_runs_locked
    def resume_pending_release_runs(self, now: datetime | None = None) -> list[dict[str, Any]]:
        updated_runs: list[dict[str, Any]] = []
        for run in load_release_runs():
            if run.get("execution_type") != "full_release" or not isinstance(run.get("version_merge"), dict):
                continue
            if run.get("status") not in {"merging_version_mr", "waiting_version_mr_retry"}:
                continue
            updated = self.resume_version_merge(run, self.release_run_now(run, now), retry_due_only=True)
            self.save_replaced_release_run(updated)
            updated_runs.append(updated)
        return updated_runs

    @release_runs_locked
    def refresh_building_release_runs(self, now: datetime | None = None) -> list[dict[str, Any]]:
        refreshed_runs: list[dict[str, Any]] = []
        runs = load_release_runs()
        for run in runs:
            if run.get("execution_type") != "full_release" or run.get("status") != "building":
                continue
            tag_name = str(run.get("tag_name") or "").strip()
            if not tag_name:
                continue

            current = self.release_run_now(run, now)
            try:
                package = self.resident_package(tag_name)
            except Exception as exc:
                package = {"ok": False, "status": "pending_or_missing", "tag": tag_name, "message": f"查询 resident 构建状态失败：{exc}"}

            pipeline = package.get("pipeline") if isinstance(package.get("pipeline"), dict) else {}
            pipeline_status = str(pipeline.get("status") or "").lower()
            package_status = str(package.get("status") or "").lower()
            updated = {
                **run,
                "package": package,
                "updated_at": current.isoformat(),
                "pipeline_url": str(package.get("pipeline_url") or package.get("job_url") or run.get("pipeline_url") or ""),
                "cloud_dir": str(package.get("cloud_dir") or run.get("cloud_dir") or ""),
            }

            if package_status in {"ready", "success"} and pipeline_status in {"", "success"}:
                updated.update({"status": "published", "finished_at": current.isoformat(), "error": ""})
            elif pipeline_status in {"failed", "canceled", "cancelled", "skipped", "manual"} or (
                package_status == "failed" and pipeline_status == "success"
            ):
                status = "canceled" if pipeline_status in {"canceled", "cancelled"} else "failed"
                updated.update(
                    {
                        "status": status,
                        "finished_at": current.isoformat(),
                        "error": str(package.get("message") or f"Tag Pipeline 状态：{pipeline_status or package_status}"),
                    }
                )

            refreshed_runs.append(updated)

        if refreshed_runs:
            refreshed_by_id = {str(item.get("id")): item for item in refreshed_runs}
            save_release_runs([refreshed_by_id.get(str(item.get("id")), item) for item in runs])
        return refreshed_runs

    @release_runs_locked
    def retry_version_merge(self, run_id: str) -> dict[str, Any]:
        runs = load_release_runs()
        run = next((item for item in runs if item.get("id") == run_id), None)
        if run is None:
            raise ValueError(f"发版运行不存在：{run_id}")
        if run.get("status") != "auto_merge_failed":
            raise ValueError("只有自动合并失败的完整发版运行可以重试")
        version_merge = dict(run.get("version_merge") or {})
        if not version_merge.get("iid"):
            raise ValueError("运行记录缺少版本号 MR 编号")
        current = self.release_run_now(run)
        version_merge.update(
            {
                "attempt_count": 0,
                "requested_at": "",
                "last_checked_at": current.isoformat(),
                "next_retry_at": "",
                "last_error": "",
            }
        )
        retrying = {**run, "status": "merging_version_mr", "finished_at": "", "updated_at": current.isoformat(), "version_merge": version_merge}
        self.save_replaced_release_run(retrying)
        updated = self.request_version_merge(retrying, current)
        self.save_replaced_release_run(updated)
        return {"ok": True, "run": updated}

    def run_due_schedules(self, now: datetime | None = None) -> list[dict[str, Any]]:
        runs: list[dict[str, Any]] = []
        for task in load_release_tasks():
            if not task.get("enabled", False):
                continue
            local_now = coerce_schedule_now(task, now)
            due_key = schedule_due_key(task, local_now)
            if not due_key or schedule_already_ran(task["id"], due_key):
                continue
            try:
                result = self.schedule_run_now(task["id"], local_now.isoformat())
                result["run"]["due_key"] = due_key
                result["run"]["trigger"] = "schedule"
                append_release_run(result["run"])
                runs.append(result["run"])
            except Exception as exc:
                run = {
                    "id": new_release_run_id("failed"),
                    "task_id": task["id"],
                    "schedule_id": task["id"],
                    "trigger": "schedule",
                    "execution_type": "full_release",
                    "status": "failed",
                    "error": str(exc),
                    "due_key": due_key,
                    "started_at": local_now.isoformat(),
                    "finished_at": datetime.now(ZoneInfo(task.get("timezone", "Asia/Shanghai"))).isoformat(),
                }
                append_release_run(run)
                runs.append(run)
        return runs

    def get_schedule(self, schedule_id: str) -> dict[str, Any]:
        return self.get_release_task(schedule_id)

    def get_release_task(self, schedule_id: str) -> dict[str, Any]:
        schedule_id = require_schedule_id(schedule_id)
        for schedule in load_release_tasks():
            if schedule["id"] == schedule_id:
                return schedule
        raise ValueError(f"自动任务不存在：{schedule_id}")

    def resolve_schedule_plan(self, schedule: dict[str, Any], now: str | None = None) -> dict[str, Any]:
        return self.resolve_release_plan(schedule, now)

    @staticmethod
    def is_feature_release_ref(ref: str) -> bool:
        return ref.startswith("feature/") and len(ref) > len("feature/")

    def resolve_full_release_components(
        self,
        requested_ref: str,
        feature_fallback_ref: str = "release",
        repositories: list[RepositoryConfig] | None = None,
    ) -> list[dict[str, str]]:
        requested_ref = require_ref_name(requested_ref, "完整发版来源分支")
        fallback_ref = require_ref_name(feature_fallback_ref, "Feature 缺失时回退分支")
        repositories = repositories or self.release_repositories()
        if not repositories:
            raise ValueError("没有启用的业务仓库")
        validate_submodule_configs(repositories)

        resolutions: list[dict[str, str]] = []
        for repository in repositories:
            target = self.target(repository.id)
            target.client.project()
            branches = set(target.client.branch_names())

            if is_simos_repo(repository):
                if requested_ref not in branches:
                    raise ValueError(f"{repository.id} 不存在来源分支：{requested_ref}")
                resolved_ref = requested_ref
                resolution = "simos_source"
            elif requested_ref not in branches:
                if fallback_ref not in branches:
                    if self.is_feature_release_ref(requested_ref) and fallback_ref == "release":
                        raise ValueError(f"{repository.id} 不存在 Feature 分支 {requested_ref}，且 release 分支不存在")
                    if self.is_feature_release_ref(requested_ref):
                        raise ValueError(f"{repository.id} 不存在 Feature 分支 {requested_ref}，且回退分支不存在：{fallback_ref}")
                    raise ValueError(f"{repository.id} 不存在来源分支：{requested_ref}，且回退分支不存在：{fallback_ref}")
                resolved_ref = fallback_ref
                resolution = "fallback_release" if fallback_ref == "release" else "fallback_ref"
            else:
                resolved_ref = requested_ref
                resolution = "requested_ref"

            commit = target.client.branch(resolved_ref).get("commit") or {}
            commit_id = str(commit.get("id") or commit.get("short_id") or "")
            if not commit_id:
                raise ValueError(f"{repository.id} 未读取到 {resolved_ref} 的 commit")
            resolutions.append(
                {
                    "repository_id": repository.id,
                    "repository_name": repository.name,
                    "component": version_component(repository),
                    "submodule_path": configured_submodule_path(repository),
                    "requested_ref": requested_ref,
                    "resolved_ref": resolved_ref,
                    "resolution": resolution,
                    "commit_id": commit_id,
                }
            )
        return resolutions

    def resolve_release_plan(self, schedule: dict[str, Any], now: str | None = None) -> dict[str, Any]:
        target = self.optional_simos_target()
        if target is None:
            raise ValueError("发版任务需要启用 simos 仓库")
        local_now = coerce_schedule_now(schedule, parse_schedule_now(now) if now else None)
        ref = self.resolve_schedule_ref(schedule, target)
        feature_fallback_ref = str(schedule.get("feature_fallback_ref") or "release")
        component_resolutions = self.resolve_full_release_components(ref, feature_fallback_ref)
        version_prefix = resolve_version_prefix(ref, schedule)
        version_number = self.resolve_release_version_number(schedule, ref, version_prefix, component_resolutions)
        # 版本号只以目标分支的 version.info/software.yaml 为基准，
        # 不再读取本周历史 Tag 或网页侧保存的基线，避免被遗留版本号带偏。
        if str(schedule.get("version_source") or "simos_version_info") == "manual":
            version_reason = "manual_version"
        elif truthy(schedule.get("force_week_bump", False)):
            version_reason = "manual_weekly_third_bump"
        else:
            version_reason = "branch_version_only"
        weekly_version = {
            "version_number": version_number,
            "requires_confirmation": False,
            "reason": version_reason,
            "week": week_key(local_now),
        }
        release_version = apply_version_prefix(version_number, version_prefix)
        stamp = local_now.strftime("%Y%m%d%H%M")
        source_ref_slug = tag_source_name(ref)
        tag_name = default_tag_name(ref, release_version, stamp)
        cloud_category = self.require_package_cloud_category(schedule.get("cloud_category"))
        config_matrix = resolve_config_matrix(schedule)
        config_ref = config_matrix[0]["config_ref"] if config_matrix else self.resolve_config_ref(schedule)
        plan = {
            "schedule_id": schedule["id"],
            "task_id": schedule["id"],
            "repository_id": target.repo.id,
            "project": target.repo.project,
            "ref": ref,
            "source_ref": ref,
            "feature_fallback_ref": feature_fallback_ref,
            "component_resolutions": component_resolutions,
            "ota_target_envs": normalize_ota_target_envs(schedule.get("ota_target_envs", schedule.get("ota_target_env"))),
            "config_ref": config_ref,
            "source_ref_slug": source_ref_slug,
            "version": release_version,
            "version_number": version_number,
            "version_prefix": version_prefix,
            "release_version": release_version,
            "tag_name": tag_name,
            "message": release_tag_message("resident release build", cloud_category, config_matrix, config_ref),
            "cloud_category": cloud_category,
            "config_ref": config_ref,
            "config_matrix_enabled": bool(schedule.get("config_matrix_enabled", DEFAULT_SCHEDULE["config_matrix_enabled"])),
            "config_matrix": config_matrix,
            "config_refs": [item["config_ref"] for item in config_matrix],
            "config_matrix_value": config_matrix_value(config_matrix),
            **cloud_destination(schedule, release_version, ref, tag_name, local_now),
            "planned_at": local_now.isoformat(),
            "repositories": [repo.public_dict(self.token_loaded(repo)) for repo in self.release_repositories()],
            "weekly_version": weekly_version,
            "force_week_bump": bool(schedule.get("force_week_bump", False)),
            "build_sim_package": bool(schedule.get("build_sim_package", False)),
            "sim_test_target": normalize_sim_test_target(schedule.get("sim_test_target")),
            "sim_test_note": normalize_sim_test_note(schedule.get("sim_test_note")),
        }
        if plan["build_sim_package"] and len(config_matrix) > 1:
            raise ValueError("双配置发版不支持 x86 仿真包；请关闭双配置矩阵并选择单配置分支")
        return plan

    def resolve_schedule_ref(self, schedule: dict[str, Any], target: OperationTarget) -> str:
        strategy = str(schedule.get("source_ref_strategy") or schedule.get("ref_strategy") or "fixed_ref")
        if strategy == "latest_fix_rc":
            version = str(schedule.get("manual_version_number") or schedule.get("manual_version") or "").strip()
            branches = target.client.branch_names()
            prefix = f"fix/{version}-rc" if version else "fix/"
            candidates = [name for name in branches if name.startswith(prefix)]
            if not candidates:
                raise ValueError(f"未找到匹配的 fix RC 分支：{prefix}")
            return sorted(candidates, key=natural_ref_key)[-1]
        ref = str(schedule.get("default_ref") or "fix").strip()
        require_ref_name(ref, "自动任务来源 ref")
        if ref not in set(target.client.branch_names()) | set(target.client.tag_names()):
            raise ValueError(f"自动任务来源 ref 不存在：{ref}")
        return ref

    @staticmethod
    def resolve_config_ref(schedule: dict[str, Any]) -> str:
        config_ref = str(schedule.get("config_ref") or "").strip()
        return require_ref_name(config_ref, "config 分支") if config_ref else ""

    def resolve_schedule_version(self, schedule: dict[str, Any], target: OperationTarget, ref: str) -> str:
        source = str(schedule.get("version_source") or "simos_version_info")
        if source == "manual":
            version = normalize_version_number(str(schedule.get("manual_version_number") or schedule.get("manual_version") or ""))
            if not version:
                raise ValueError("自动任务使用手动版本时必须填写版本号")
            return version
        return normalize_version_number(require_existing_version(parse_version_info(target.client.get_file_text(VERSION_INFO_PATH, ref))))

    def resolve_release_version_number(
        self,
        schedule: dict[str, Any],
        ref: str,
        version_prefix: str,
        component_resolutions: list[dict[str, str]] | None = None,
    ) -> str:
        if str(schedule.get("version_source") or "simos_version_info") == "manual":
            return self.resolve_schedule_version(schedule, self.optional_simos_target() or self.target("simos"), ref)
        simos_target = self.optional_simos_target()
        if simos_target is None:
            raise ValueError("发版任务需要启用 simos 仓库")
        software_yaml = software_yaml_text(simos_target.client, ref)
        current_version = normalize_version_number(
            require_existing_version(parse_version_info(simos_target.client.get_file_text(VERSION_INFO_PATH, ref)))
        )
        if not truthy(schedule.get("force_week_bump", False)):
            # 普通发版：直接在目标分支当前版本上第四位 +1，保证版本号只增不减。
            return normalize_version_number(bump_version(current_version))
        # 新一周首次发版：第三位 +1，第四位使用本版本变更组件的修订位组合作为周基线。
        changed = changed_components_from_software_baseline(
            component_resolutions or [], software_yaml_component_commits(software_yaml)
        )
        version = dynamic_version_from_changed_components(
            current_version, changed, repository_revision_bits(self.release_repositories())
        )
        return normalize_version_number(bump_week_version(version))

    def create_schedule_tag(self, schedule: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
        return self.start_full_release_run(schedule, plan, trigger="manual")

    @release_runs_locked
    def start_full_release_run(self, task: dict[str, Any], plan: dict[str, Any], trigger: str) -> dict[str, Any]:
        run_id = new_release_run_id("release")
        plan = {**plan, **cloud_destination(task, plan["version"], plan["source_ref"], run_id, datetime.fromisoformat(plan["planned_at"]))}
        plan["message"] = cloud_tag_message(plan["message"], plan["cloud_relative"], run_id)
        sim_task = None
        if bool(plan.get("build_sim_package", False)):
            sim_task = {
                "task_id": new_sim_test_id(),
                "mode": "with_release",
                "test_target": normalize_sim_test_target(plan.get("sim_test_target")),
                "note": normalize_sim_test_note(plan.get("sim_test_note")),
                "trigger": trigger,
                "release_run_id": run_id,
            }
            plan = {**plan, "sim_task": sim_task}
        payload = {
            "repository_ids": self.release_repository_ids(),
            "ref": plan["source_ref"],
            "tag_name": plan["tag_name"],
            "message": plan["message"],
            "update_version": True,
            "base_version": plan["version_number"],
            "base_version_is_final": True,
            "version_prefix": plan["version_prefix"],
            "force_version_update": bool(plan.get("force_version_update", False)),
            "auto_merge_version_mr": True,
            "component_resolutions": list(plan.get("component_resolutions") or []),
            "ota_target_envs": plan.get("ota_target_envs"),
            "cloud_category": plan.get("cloud_category"),
            "cloud_relative": plan["cloud_relative"],
            "cloud_path_template": plan["cloud_path_template"],
            "publication_id": run_id,
            "config_matrix": list(plan.get("config_matrix") or []),
            "config_matrix_enabled": bool(plan.get("config_matrix_enabled", False)),
            "config_ref": str(plan.get("config_ref") or ""),
            "sim_task": sim_task,
        }
        if not plan.get("config_matrix"):
            result = {
                "ok": False,
                "operation": "create_tag",
                "phase": "precheck",
                "message": "请选择 config 构建配置；关闭双配置矩阵时必须填写单配置分支",
                "tag_name": plan.get("tag_name", ""),
                "results": [],
            }
            run = self.release_run_from_result(task, plan, result, trigger, run_id=run_id)
            append_release_run(run)
            return run
        result = self.create_tag(payload)
        run = self.release_run_from_result(task, plan, result, trigger, run_id=run_id)
        if isinstance(run.get("version_merge"), dict):
            append_release_run(run)
            run = self.request_version_merge(run, self.release_run_now(run))
            self.save_replaced_release_run(run)
            return run
        append_release_run(run)
        return run

    def release_run_from_result(
        self,
        task: dict[str, Any],
        plan: dict[str, Any],
        result: dict[str, Any],
        trigger: str,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        now = datetime.now(ZoneInfo(str(task.get("timezone") or "Asia/Shanghai"))).isoformat()
        phase = str(result.get("phase") or "")
        if result.get("ok"):
            status = "building"
        elif phase == "waiting_weekly_version_confirmation":
            status = "waiting_weekly_version_confirmation"
        elif phase == "waiting_version_mr":
            status = "waiting_version_mr"
        elif phase == "precheck":
            status = "precheck_failed"
        else:
            status = "failed"
        run = {
            "id": run_id or new_release_run_id("release"),
            "task_id": task.get("id", ""),
            "schedule_id": task.get("id", ""),
            "trigger": trigger,
            "execution_type": plan.get("execution_type") or "full_release",
            "hotfix": bool(plan.get("hotfix", False)),
            "hotfix_base_tag": str(plan.get("base_tag") or ""),
            "status": status,
            "source_ref": plan.get("source_ref") or plan.get("ref"),
            "feature_fallback_ref": plan.get("feature_fallback_ref", "release"),
            "component_resolutions": list(plan.get("component_resolutions") or []),
            "config_ref": plan.get("config_ref", ""),
            "config_matrix": plan.get("config_matrix", []),
            "config_matrix_value": plan.get("config_matrix_value", ""),
            "source_ref_slug": plan.get("source_ref_slug", ""),
            "version_number": plan.get("version_number", ""),
            "version_prefix": plan.get("version_prefix", ""),
            "release_version": plan.get("release_version") or plan.get("version", ""),
            "version": plan.get("release_version") or plan.get("version", ""),
            "tag_name": plan.get("tag_name", ""),
            "cloud_dir": plan.get("cloud_dir", ""),
            "cloud_relative": plan.get("cloud_relative", ""),
            "cloud_path_template": plan.get("cloud_path_template", ""),
            "publication_id": run_id or "",
            "ota_target_envs": list(plan.get("ota_target_envs") or []),
            "build_sim_package": bool(plan.get("build_sim_package", False)),
            "sim_test_target": normalize_sim_test_target(plan.get("sim_test_target")),
            "sim_test_note": normalize_sim_test_note(plan.get("sim_test_note")),
            "sim_task_id": str(result.get("sim_task_id") or (result.get("sim_task") or {}).get("id") or ""),
            "started_at": plan.get("planned_at", now),
            "updated_at": now,
            "finished_at": now if status in {"failed", "precheck_failed"} else "",
            "phase": phase,
            "result": result,
            "task": task,
            "plan": plan,
            "create_tag_payload": {
                "repository_ids": self.release_repository_ids(),
                "ref": plan.get("source_ref") or plan.get("ref"),
                "tag_name": plan.get("tag_name"),
                "message": plan.get("message"),
                "update_version": True,
                "base_version": plan.get("version_number"),
                "base_version_is_final": True,
                "version_prefix": plan.get("version_prefix"),
                "force_version_update": bool(plan.get("force_version_update", False)),
                "auto_merge_version_mr": True,
                "component_resolutions": list(plan.get("component_resolutions") or []),
                "ota_target_envs": list(plan.get("ota_target_envs") or []),
                "cloud_category": plan.get("cloud_category", ""),
                "cloud_relative": plan.get("cloud_relative", ""),
                "cloud_path_template": plan.get("cloud_path_template", ""),
                "publication_id": run_id or "",
                "config_matrix": list(plan.get("config_matrix") or []),
                "config_matrix_enabled": bool(plan.get("config_matrix_enabled", False)),
                "config_ref": str(plan.get("config_ref") or ""),
                "sim_task": copy_json_value(plan.get("sim_task")),
            },
        }
        pipeline = result.get("pipeline") if isinstance(result.get("pipeline"), dict) else {}
        if pipeline:
            run["pipeline_id"] = pipeline.get("id") or pipeline.get("pipeline_id") or ""
            run["pipeline_url"] = pipeline.get("web_url") or ""
        version_update = result.get("version_update") or {}
        if isinstance(version_update, dict):
            run["version_update_branch"] = version_update.get("branch", "")
        merge_request = result.get("merge_request") or version_update.get("merge_request") if isinstance(version_update, dict) else None
        if merge_request:
            run["merge_request"] = merge_request
        if phase == "waiting_version_mr" and truthy(result.get("auto_merge_version_mr", False)) and isinstance(merge_request, dict):
            run["version_merge"] = self.version_merge_metadata(merge_request, now)
        if not result.get("ok") and result.get("message"):
            run["error"] = result.get("message")
        return run

    @staticmethod
    def version_merge_metadata(merge_request: dict[str, Any], now: str) -> dict[str, Any]:
        return {
            "iid": merge_request.get("iid"),
            "web_url": str(merge_request.get("web_url") or ""),
            "state": str(merge_request.get("state") or ""),
            "attempt_count": 0,
            "requested_at": "",
            "last_checked_at": now,
            "next_retry_at": "",
            "last_error": "",
        }

    def release_run_now(self, run: dict[str, Any], now: datetime | None = None) -> datetime:
        timezone = ZoneInfo(str((run.get("task") or {}).get("timezone") or "Asia/Shanghai"))
        if now is None:
            return datetime.now(timezone)
        if now.tzinfo is None:
            return now.replace(tzinfo=timezone)
        return now.astimezone(timezone)

    def save_replaced_release_run(self, updated: dict[str, Any]) -> None:
        save_release_runs([updated if item.get("id") == updated.get("id") else item for item in load_release_runs()])

    @staticmethod
    def version_merge_retry_due(version_merge: dict[str, Any], now: datetime) -> bool:
        retry_at = str(version_merge.get("next_retry_at") or "")
        if not retry_at:
            return True
        try:
            return now >= datetime.fromisoformat(retry_at)
        except ValueError:
            return True

    def update_version_merge_from_mr(self, run: dict[str, Any], merge_request: dict[str, Any], now: datetime) -> dict[str, Any]:
        version_merge = dict(run["version_merge"])
        version_merge.update(
            {
                "web_url": str(merge_request.get("web_url") or version_merge.get("web_url") or ""),
                "state": str(merge_request.get("state") or ""),
                "last_checked_at": now.isoformat(),
            }
        )
        return {**run, "updated_at": now.isoformat(), "version_merge": version_merge}

    def request_version_merge(self, run: dict[str, Any], now: datetime) -> dict[str, Any]:
        version_merge = dict(run.get("version_merge") or {})
        iid = version_merge.get("iid")
        if not iid:
            return {**run, "status": "auto_merge_failed", "finished_at": now.isoformat(), "updated_at": now.isoformat(), "error": "运行记录缺少版本号 MR 编号"}
        attempts = int(version_merge.get("attempt_count") or 0)
        version_merge.update({"requested_at": now.isoformat(), "last_checked_at": now.isoformat(), "last_error": ""})
        try:
            merge_request = self.optional_simos_target().client.accept_merge_request(int(iid))  # type: ignore[union-attr]
            if isinstance(merge_request, dict):
                version_merge["web_url"] = str(merge_request.get("web_url") or version_merge.get("web_url") or "")
                version_merge["state"] = str(merge_request.get("state") or version_merge.get("state") or "")
            version_merge["attempt_count"] = attempts + 1
            version_merge["next_retry_at"] = (now + timedelta(seconds=VERSION_MERGE_RETRY_SECONDS)).isoformat()
            return {**run, "status": "merging_version_mr", "updated_at": now.isoformat(), "version_merge": version_merge}
        except GitLabError as exc:
            if self.version_merge_waiting_error(exc):
                version_merge["last_error"] = str(exc)
                version_merge["next_retry_at"] = (now + timedelta(seconds=VERSION_MERGE_RETRY_SECONDS)).isoformat()
                return {**run, "status": "waiting_version_mr_retry", "updated_at": now.isoformat(), "error": str(exc), "version_merge": version_merge}
            attempts += 1
            version_merge["attempt_count"] = attempts
            version_merge["last_error"] = str(exc)
            version_merge["next_retry_at"] = "" if attempts >= VERSION_MERGE_MAX_ATTEMPTS else (now + timedelta(seconds=VERSION_MERGE_RETRY_SECONDS)).isoformat()
            status = "auto_merge_failed" if attempts >= VERSION_MERGE_MAX_ATTEMPTS else "waiting_version_mr_retry"
            return {
                **run,
                "status": status,
                "updated_at": now.isoformat(),
                "finished_at": now.isoformat() if status == "auto_merge_failed" else "",
                "error": str(exc),
                "version_merge": version_merge,
            }
        except Exception as exc:
            attempts += 1
            version_merge["attempt_count"] = attempts
            version_merge["last_error"] = str(exc)
            version_merge["next_retry_at"] = "" if attempts >= VERSION_MERGE_MAX_ATTEMPTS else (now + timedelta(seconds=VERSION_MERGE_RETRY_SECONDS)).isoformat()
            status = "auto_merge_failed" if attempts >= VERSION_MERGE_MAX_ATTEMPTS else "waiting_version_mr_retry"
            return {
                **run,
                "status": status,
                "updated_at": now.isoformat(),
                "finished_at": now.isoformat() if status == "auto_merge_failed" else "",
                "error": str(exc),
                "version_merge": version_merge,
            }

    @staticmethod
    def version_merge_waiting_error(error: GitLabError) -> bool:
        if error.status == 405:
            return True
        payload = error.payload if error.payload is not None else str(error)
        text = str(payload).lower()
        return any(phrase in text for phrase in ("not mergeable", "cannot be merged", "pipeline is still", "pipeline must succeed"))

    def resume_version_merge(self, run: dict[str, Any], now: datetime, retry_due_only: bool) -> dict[str, Any]:
        version_merge = dict(run.get("version_merge") or {})
        iid = version_merge.get("iid")
        if not iid:
            return {**run, "status": "auto_merge_failed", "updated_at": now.isoformat(), "finished_at": now.isoformat(), "error": "运行记录缺少版本号 MR 编号"}
        target = self.optional_simos_target()
        if target is None:
            return {**run, "status": "failed", "updated_at": now.isoformat(), "finished_at": now.isoformat(), "error": "发版任务需要启用 simos 仓库"}
        try:
            merge_request = target.client.merge_request(int(iid))
        except Exception as exc:
            version_merge.update({"last_checked_at": now.isoformat(), "last_error": str(exc)})
            return {**run, "status": "waiting_version_mr_retry", "updated_at": now.isoformat(), "error": str(exc), "version_merge": version_merge}
        updated = self.update_version_merge_from_mr(run, merge_request, now)
        state = str(merge_request.get("state") or "").lower()
        if state == "merged":
            payload = dict(updated.get("create_tag_payload") or {})
            if not payload:
                return {**updated, "status": "failed", "finished_at": now.isoformat(), "error": "运行记录缺少继续发版所需参数"}
            result = self.create_tag(payload)
            completed = self.release_run_from_result(updated.get("task") or {}, updated.get("plan") or {}, result, str(updated.get("trigger") or "manual"), run_id=str(updated["id"]))
            completed["version_merge"] = dict(updated["version_merge"])
            if updated.get("due_key"):
                completed["due_key"] = updated["due_key"]
            return completed
        if state in {"closed", "canceled", "cancelled"}:
            version_merge = dict(updated["version_merge"])
            version_merge["last_error"] = "版本号更新 MR 已关闭或取消"
            return {**updated, "status": "closed", "finished_at": now.isoformat(), "error": version_merge["last_error"], "version_merge": version_merge}
        if retry_due_only and not self.version_merge_retry_due(dict(updated["version_merge"]), now):
            return updated
        return self.request_version_merge(updated, now)

    def gitlab_resident_package(self, tag: str) -> dict[str, Any] | None:
        target = self.optional_simos_target()
        if target is None or not self.token_loaded(target.repo):
            return None
        pipelines = getattr(target.client, "pipelines", None)
        pipeline_jobs = getattr(target.client, "pipeline_jobs", None)
        artifact_url = getattr(target.client, "job_artifact_file_url", None)
        if not callable(pipelines) or not callable(pipeline_jobs) or not callable(artifact_url):
            return None
        try:
            pipeline = self.select_tag_pipeline(target.client.pipelines(ref=tag), tag)
        except GitLabError as exc:
            return self.resident_gitlab_error(tag, str(exc))
        if pipeline is None:
            return None

        pipeline_status = str(pipeline.get("status", ""))
        pipeline_state = pipeline_status.lower()
        pipeline_url = str(pipeline.get("web_url", ""))
        pipeline_id = pipeline.get("id")
        if not pipeline_id:
            return self.resident_gitlab_status(tag, pipeline_status or "pending_or_missing", pipeline_url, message="未读取到 Tag Pipeline 编号")
        try:
            jobs = target.client.pipeline_jobs(pipeline_id)
        except GitLabError as exc:
            return self.resident_gitlab_error(tag, str(exc), pipeline_url=pipeline_url)
        pipeline_context = {
            "pipeline": pipeline,
            "jobs": [self.resident_job_summary(job) for job in jobs],
            "progress": self.resident_job_progress(jobs),
        }
        resident_job = self.select_resident_job(jobs)
        resident_job_status = str((resident_job or {}).get("status") or "").lower()
        if resident_job_status in {"manual", "skipped"}:
            status = "manual_action_required" if resident_job_status == "manual" else "skipped"
            message = "resident Job 等待人工执行" if resident_job_status == "manual" else "resident Job 已跳过"
            return {
                **self.resident_gitlab_status(tag, status, pipeline_url, message=message),
                **pipeline_context,
                "job": resident_job,
                "job_url": str((resident_job or {}).get("web_url") or ""),
                "terminal": True,
                "operator_action_required": resident_job_status == "manual",
            }

        job = self.select_resident_artifact_job(jobs)
        if job is not None:
            job_status = str(job.get("status", ""))
            job_url = str(job.get("web_url", ""))
            job_id = job.get("id")
            package = {
                "ok": True,
                "tag": tag,
                "pipeline": pipeline,
                **pipeline_context,
                "pipeline_url": pipeline_url,
                "job": job,
                "job_url": job_url,
                "artifact_source": "gitlab",
                "artifact_name": RESIDENT_ARTIFACT_FILE,
                "artifact_path": target.client.job_artifact_file_url(job_id, RESIDENT_ARTIFACT_FILE) if job_id else "",
                "artifact_url": target.client.job_artifact_file_url(job_id, RESIDENT_ARTIFACT_FILE) if job_id else "",
                "built_at": job.get("finished_at") or pipeline.get("updated_at") or pipeline.get("created_at") or "",
            }
            package.update(self.load_gitlab_build_info(target.client, job_id))
            if job_status == "success" and pipeline_state == "success":
                package.setdefault("status", "success")
                package.setdefault("message", "resident 包已上传到 GitLab job artifacts")
                return package
            if pipeline_state not in {"success", "failed", "canceled", "cancelled", "manual", "skipped"}:
                package["status"] = "pending_or_missing"
                package["message"] = "resident 产物 Job 已完成，等待 Tag Pipeline 全部完成"
                return package
            if job_status in {"failed", "canceled", "cancelled"}:
                package["status"] = "failed"
                package.setdefault("message", f"resident 产物 Job 状态：{job_status}")
                return package

        if pipeline_status in {"manual", "skipped"}:
            status = "manual_action_required" if pipeline_status == "manual" else "skipped"
            message = "Tag Pipeline 等待人工执行" if pipeline_status == "manual" else "Tag Pipeline 已跳过"
            return {
                **self.resident_gitlab_status(tag, status, pipeline_url, message=message),
                **pipeline_context,
                "terminal": True,
                "operator_action_required": pipeline_status == "manual",
            }
        if pipeline_status == "success":
            return self.resident_gitlab_status(
                tag,
                "failed",
                pipeline_url,
                message=f"Tag Pipeline 已成功，但未找到 GitLab artifact：{RESIDENT_ARTIFACT_FILE}。请在目标仓库对应 job 的 artifacts.paths 中上传该文件",
            ) | pipeline_context
        if pipeline_status in {"failed", "canceled"}:
            return self.resident_gitlab_status(tag, "failed", pipeline_url, message=f"Tag Pipeline 状态：{pipeline_status}") | pipeline_context
        return self.resident_gitlab_status(tag, "pending_or_missing", pipeline_url, message="正在等待云端 Runner 生成并上传 resident artifact") | pipeline_context

    @staticmethod
    def select_tag_pipeline(pipelines: list[dict[str, Any]], tag: str) -> dict[str, Any] | None:
        items = [item for item in pipelines if str(item.get("ref", "")) == tag] or list(pipelines)
        if not items:
            return None
        def pipeline_score(item: dict[str, Any]) -> tuple[int, int]:
            source = str(item.get("source", ""))
            return (1 if source == "push" else 0, int(item.get("id") or 0))
        return max(items, key=pipeline_score)

    @staticmethod
    def select_resident_artifact_job(jobs: list[dict[str, Any]]) -> dict[str, Any] | None:
        candidates: list[tuple[int, int, dict[str, Any]]] = []
        for job in jobs:
            artifacts_file = job.get("artifacts_file") or {}
            filename = str(artifacts_file.get("filename", "")).strip()
            artifacts = job.get("artifacts") or []
            if not filename and not artifacts:
                continue
            name = str(job.get("name", "")).strip().lower()
            score = 0
            if name in RESIDENT_ARTIFACT_JOB_NAMES:
                score += 100
            elif any(pref in name for pref in RESIDENT_ARTIFACT_JOB_NAMES):
                score += 60
            if str(job.get("status", "")) == "success":
                score += 20
            if filename:
                score += 10
            candidates.append((score, int(job.get("id") or 0), job))
        if not candidates:
            return None
        return max(candidates, key=lambda item: (item[0], item[1]))[2]

    @staticmethod
    def select_resident_job(jobs: list[dict[str, Any]]) -> dict[str, Any] | None:
        candidates: list[tuple[int, int, dict[str, Any]]] = []
        for job in jobs:
            name = str(job.get("name", "")).strip().lower()
            score = 0
            if name in RESIDENT_ARTIFACT_JOB_NAMES:
                score += 100
            elif any(pref in name for pref in RESIDENT_ARTIFACT_JOB_NAMES):
                score += 60
            if score:
                candidates.append((score, int(job.get("id") or 0), job))
        return max(candidates, key=lambda item: (item[0], item[1]))[2] if candidates else None

    @staticmethod
    def resident_job_summary(job: dict[str, Any]) -> dict[str, Any]:
        artifacts_file = job.get("artifacts_file") or {}
        artifacts = job.get("artifacts") or []
        raw_duration = job.get("duration")
        try:
            duration_seconds = float(raw_duration) if raw_duration not in (None, "") else None
        except (TypeError, ValueError):
            duration_seconds = None
        return {
            "id": job.get("id"),
            "name": str(job.get("name") or ""),
            "stage": str(job.get("stage") or ""),
            "status": str(job.get("status") or ""),
            "web_url": str(job.get("web_url") or ""),
            "started_at": job.get("started_at") or "",
            "finished_at": job.get("finished_at") or "",
            "duration": job.get("duration"),
            "duration_seconds": duration_seconds,
            "artifacts_available": bool(artifacts_file.get("filename") or artifacts),
        }

    @staticmethod
    def resident_job_progress(jobs: list[dict[str, Any]]) -> dict[str, Any]:
        statuses = [str(job.get("status") or "").lower() for job in jobs]
        completed = sum(status in {"success", "skipped", "manual"} for status in statuses)
        running = sum(status == "running" for status in statuses)
        pending = sum(status in {"created", "pending", "waiting", "scheduled"} for status in statuses)
        failed = sum(status in {"failed", "canceled", "cancelled"} for status in statuses)
        return {
            "total": len(jobs),
            "completed": completed,
            "running": running,
            "pending": pending,
            "failed": failed,
            "active": bool(running or pending),
        }

    @staticmethod
    def load_gitlab_build_info(client: GitLabClient, job_id: Any) -> dict[str, Any]:
        if not job_id:
            return {}
        loader = getattr(client, "job_artifact_file_text", None)
        if not callable(loader):
            return {}
        try:
            payload = client.job_artifact_file_text(job_id, RESIDENT_BUILD_INFO_FILE)
        except GitLabError as exc:
            if exc.status == 404:
                return {}
            return {"error": str(exc)}
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            return {"build_info_error": f"{RESIDENT_BUILD_INFO_FILE} 不是合法 JSON"}
        return dict(data) if isinstance(data, dict) else {}

    @staticmethod
    def resident_gitlab_status(tag: str, status: str, pipeline_url: str = "", message: str = "") -> dict[str, Any]:
        return {
            "ok": True,
            "tag": tag,
            "status": status,
            "pipeline_url": pipeline_url,
            "message": message,
        }

    @staticmethod
    def resident_gitlab_error(tag: str, error: str, pipeline_url: str = "") -> dict[str, Any]:
        return {
            "ok": True,
            "tag": tag,
            "status": "error",
            "pipeline_url": pipeline_url,
            "error": error,
        }

    def create_release(self, payload: dict[str, Any]) -> dict[str, Any]:
        ref = require_ref_name(str(payload.get("ref", "")), "来源分支或Tag")
        branch = "release"

        def precheck(target: OperationTarget) -> dict[str, Any]:
            branch_names = target.client.branch_names()
            refs = set(branch_names) | set(target.client.tag_names())
            if ref not in refs:
                raise ValueError(f"来源不存在：{ref}")
            if branch in branch_names:
                raise ValueError("release 分支已存在")
            return {"branch": branch, "ref": ref}

        def execute(target: OperationTarget, context: dict[str, Any]) -> dict[str, Any]:
            return {**context, **self.create_protected_branch(target, branch, ref, "release")}

        return self.run_operation(payload, "create_release", precheck, execute)

    def create_feature(self, payload: dict[str, Any]) -> dict[str, Any]:
        ticket = str(payload.get("ticket", ""))
        desc = str(payload.get("desc", ""))
        ref = require_ref_name(str(payload.get("ref", "release") or "release"), "来源分支")
        if classify_branch(ref) not in {"release", "bugfix", "feature"}:
            raise ValueError("Feature 分支只能从 release、bugfix/<版本号>、迁移期 fix 或 feature/* 拉出")
        branch = feature_branch(ticket, desc, ref)

        def precheck(target: OperationTarget) -> dict[str, Any]:
            branch_names = target.client.branch_names()
            if ref not in branch_names:
                raise ValueError(f"来源分支不存在：{ref}")
            if branch in branch_names:
                raise ValueError(f"目标 feature 已存在：{branch}")
            return {"branch": branch, "ref": ref}

        def execute(target: OperationTarget, context: dict[str, Any]) -> dict[str, Any]:
            return {**context, "created": target.client.create_branch(branch, ref)}

        return self.run_operation(payload, "create_feature", precheck, execute)

    def create_bugfix(self, payload: dict[str, Any]) -> dict[str, Any]:
        version = require_version(str(payload.get("version", "")))
        ref = require_ref_name(str(payload.get("ref", "release") or "release"), "来源分支或Tag")
        branch = bugfix_branch(version)

        def precheck(target: OperationTarget) -> dict[str, Any]:
            branch_names = target.client.branch_names()
            refs = set(branch_names) | set(target.client.tag_names())
            if ref not in refs:
                raise ValueError(f"来源不存在：{ref}")
            if branch in branch_names:
                raise ValueError(f"目标 bugfix 分支已存在：{branch}")
            return {"branch": branch, "ref": ref, "version": version}

        def execute(target: OperationTarget, context: dict[str, Any]) -> dict[str, Any]:
            return {**context, **self.create_protected_branch(target, context["branch"], context["ref"], "bugfix")}

        return self.run_operation(payload, "create_bugfix", precheck, execute)

    def create_tag(self, payload: dict[str, Any]) -> dict[str, Any]:
        if "config_matrix_enabled" in payload:
            payload = {**payload, "config_matrix": resolve_config_matrix(payload)}
            if not payload["config_matrix"]:
                raise ValueError("请选择 config 构建配置；关闭双配置矩阵时必须填写单配置分支")
        ref = require_ref_name(str(payload.get("ref", "")), "Tag 来源")
        sim_task_payload = payload.get("sim_task") if isinstance(payload.get("sim_task"), dict) else None
        if truthy(payload.get("build_sim_package", False)) and not sim_task_payload:
            raise ValueError("直接创建 Tag 不支持 x86 仿真包；请使用发版任务或自动化测试页面")
        update_version = truthy(payload.get("update_version", False))
        base_version = normalize_optional_version(str(payload.get("base_version", ""))) if update_version else ""
        base_version_is_final = truthy(payload.get("base_version_is_final", payload.get("version_number_is_final", False))) if update_version else False
        requested_version_prefix = normalize_version_prefix(str(payload.get("version_prefix") or resolve_version_prefix(ref))) if update_version else ""
        selected_ids = payload.get("repository_ids")
        if update_version and set(selected_ids if isinstance(selected_ids, list) else []) != set(self.release_repository_ids()):
            raise ValueError("打 Tag 前更新版本号只能在全部启用仓库范围使用")
        raw_tag_name = str(payload.get("tag_name", "")).strip()
        tag_name = require_ref_name(raw_tag_name or self.default_tag_name_for_request(payload, ref, update_version, base_version), "Tag 名称")
        message = str(payload.get("message", "")).strip() or f"Tag {tag_name} from {ref}"
        targets = self.targets(payload)
        payload = dict(payload)
        destination = ""
        if any(is_simos_repo(target.repo) for target in targets):
            if payload.get("cloud_relative"):
                destination = relative_path(payload["cloud_relative"])
            elif payload.get("cloud_path_template"):
                payload["publication_id"] = str(payload.get("publication_id") or new_release_run_id("tag"))
                version = version_hint_from_ref(tag_name)
                if not version:
                    version = self.version_from_version_info(self.optional_simos_target(), ref)
                destination = cloud_destination(payload, version, ref, payload["publication_id"], datetime.now(ZoneInfo("Asia/Shanghai")))["cloud_relative"]
        if destination:
            self.require_cloud_path_support(ref, with_sim=bool(sim_task_payload))
            payload["cloud_relative"] = destination
            payload["publication_id"] = str(payload.get("publication_id") or new_release_run_id("tag"))
            message = cloud_tag_message(message, destination, payload["publication_id"])
            payload["message"] = message
        resolutions = component_resolution_by_repository(payload.get("component_resolutions"))

        def precheck(target: OperationTarget) -> dict[str, Any]:
            branch_names = target.client.branch_names()
            tag_names = target.client.tag_names()
            refs = set(branch_names) | set(tag_names)
            context: dict[str, Any] = {"source_ref": ref, "tag_name": tag_name, "message": message, "update_version": update_version}
            resolution = resolutions.get(target.repo.id)
            if resolution:
                if resolution["requested_ref"] != ref:
                    raise ValueError(f"{target.repo.id} 的组件来源与请求分支不一致")
                target_ref = resolution["resolved_ref"]
                if is_simos_repo(target.repo) and ref not in branch_names:
                    raise ValueError("更新版本号时 Tag 来源必须是分支")
                context["ref_commit_id"] = resolution["commit_id"]
                context["component_resolution"] = resolution
            else:
                target_ref = ref
                if target_ref not in refs:
                    raise ValueError(f"Tag 来源不存在：{target_ref}")
            if tag_name in tag_names:
                raise ValueError(f"Tag 已存在：{tag_name}")
            context["ref"] = target_ref
            if update_version and is_simos_repo(target.repo):
                if ref not in branch_names:
                    raise ValueError("更新版本号时 Tag 来源必须是分支")
                version_plan = self.plan_version_update(
                    target,
                    ref,
                    tag_name,
                    base_version,
                    requested_version_prefix,
                    base_version_is_final,
                    force_update=truthy(payload.get("force_version_update", False)),
                )
                context["_version_plan"] = version_plan
                context["version_update"] = version_plan["summary"]
            return context

        def execute(target: OperationTarget, context: dict[str, Any]) -> dict[str, Any]:
            result: dict[str, Any] = {
                "ref": context["ref"],
                "tag_name": context["tag_name"],
                "message": context["message"],
                "update_version": context["update_version"],
            }
            tag_ref = context.get("ref_commit_id") or context["ref"]
            result["tag"] = target.client.create_tag(context["tag_name"], tag_ref, context["message"])
            if context.get("component_resolution"):
                result["component_resolution"] = context["component_resolution"]
            return result

        result = self.run_tag_with_simos_version_update(payload, precheck) if update_version else self.run_operation(payload, "create_tag", precheck, execute)
        if destination:
            result.update({"cloud_relative": destination, "cloud_dir": PUBLIC_ROOT + destination,
                           "publication_id": payload["publication_id"]})
        if not result.get("ok"):
            return result
        if not any(is_simos_repo(target.repo) for target in self.targets(payload)):
            return result
        ota_target_envs = normalize_optional_ota_target_envs(payload.get("ota_target_envs", payload.get("ota_target_env")))
        sim_task = None
        if sim_task_payload:
            sim_task = {
                "task_id": require_sim_test_id(str(sim_task_payload.get("task_id") or "")),
                "mode": str(sim_task_payload.get("mode") or "with_release"),
                "test_target": normalize_sim_test_target(sim_task_payload.get("test_target")),
                "note": normalize_sim_test_note(sim_task_payload.get("note")),
                "trigger": str(sim_task_payload.get("trigger") or "release"),
                "release_run_id": str(sim_task_payload.get("release_run_id") or ""),
            }
            if sim_task["mode"] not in {"with_release", "only"}:
                raise ValueError("仿真包模式只能是 with_release 或 only")
            now = datetime.now(ZoneInfo("Asia/Shanghai"))
            task = next((item for item in load_sim_test_tasks() if item.get("id") == sim_task["task_id"]), None)
            if task is None:
                task = new_sim_test_task_record(
                    task_id=sim_task["task_id"],
                    tag=tag_name,
                    version=version_hint_from_ref(tag_name),
                    test_target=sim_task["test_target"],
                    note=sim_task["note"],
                    trigger=sim_task["trigger"],
                    release_run_id=sim_task["release_run_id"],
                    now=now,
                )
            else:
                task = {
                    **task,
                    "tag": tag_name,
                    "version": task.get("version") or version_hint_from_ref(tag_name),
                    "test_target": sim_task["test_target"],
                    "note": sim_task["note"],
                    "release_run_id": sim_task["release_run_id"] or task.get("release_run_id", ""),
                    "updated_at": now.isoformat(),
                }
            task.update({"cloud_relative": destination, "publication_id": str(payload.get("publication_id") or tag_name)})
            save_sim_test_task(task)
        try:
            result["pipeline"] = self.start_simos_pipeline(
                tag_name,
                ota_target_envs,
                self.require_package_cloud_category(payload.get("cloud_category")),
                sim_task,
                normalize_config_matrix_items(payload.get("config_matrix") or []) or config_matrix_from_tag_message(message),
                destination,
                str(payload.get("publication_id") or ""),
            )
            if destination:
                result["cloud_dir"] = PUBLIC_ROOT + destination
            if sim_task:
                now = datetime.now(ZoneInfo("Asia/Shanghai"))
                task = update_sim_task_pipeline(task, result["pipeline"], now)
                save_sim_test_task(task)
                result["sim_task_id"] = task["id"]
                result["sim_task"] = task
        except (ValueError, GitLabError) as exc:
            result.update(
                {
                    "ok": False,
                    "phase": "pipeline",
                    "message": f"Tag 已创建，但启动 API Pipeline 失败；可使用已有 Tag 重跑恢复：{exc}",
                    "pipeline_start_error": str(exc),
                }
            )
            if sim_task:
                now = datetime.now(ZoneInfo("Asia/Shanghai"))
                task = {
                    **task,
                    "test_status": "failed",
                    "error": f"启动 API Pipeline 失败：{exc}",
                    "updated_at": now.isoformat(),
                    "finished_at": now.isoformat(),
                    "events": append_sim_task_event(task, "failed", now.isoformat(), "webapp"),
                }
                save_sim_test_task(task)
                result["sim_task_id"] = task["id"]
                result["sim_task"] = task
        return result

    def require_cloud_path_support(self, ref: str, *, sim_only: bool = False, with_sim: bool = False) -> None:
        target = self.optional_simos_target()
        if target is None or isinstance(target.client, SimulatedGitLabClient):
            return
        paths = [] if sim_only else ["ci/resident/publish-resident-from-gitlab-package.sh", "ci/deb/publish-debs-from-gitlab-package.sh"]
        if sim_only or with_sim:
            paths.append("ci/sim/publish-sim-to-cloud.sh")
        for path in paths:
            try:
                text = target.client.get_file_text(path, ref)
            except GitLabError as exc:
                if exc.status != 404:
                    raise
                text = ""
            if "SIMOS_CLOUD_RELATIVE" not in text or "--cloud-relative" not in text:
                raise ValueError(f"来源 {ref} 的 CI 尚不支持自定义 Nextcloud 路径（{path}）；请先将路径支持合入来源分支并创建新 Tag")

    def start_simos_pipeline(
        self,
        tag_name: str,
        ota_target_envs: list[str] | None = None,
        cloud_category: str | None = None,
        sim_task: dict[str, Any] | None = None,
        config_matrix: list[dict[str, Any]] | None = None,
        cloud_relative: str = "",
        publication_id: str = "",
    ) -> dict[str, Any]:
        simos_target = self.optional_simos_target()
        if simos_target is None:
            raise ValueError("启动构建 Pipeline 需要启用 simos 仓库")
        create_pipeline = getattr(simos_target.client, "create_pipeline", None)
        if not callable(create_pipeline):
            # Older test doubles do not implement the GitLab Pipeline API.
            return {"status": "not_started", "message": "GitLab client does not support Pipeline API"}
        if config_matrix is None:
            # Existing-Tag reruns must select the same CI job layout as the original release.
            tag_item = next((item for item in simos_target.client.tags(tag_name)
                             if str(item.get("name") or "") == tag_name), {})
            config_matrix = config_matrix_from_tag_message(str(tag_item.get("message") or ""))
        variables: dict[str, str] = {}
        if not cloud_relative:
            tag_item = next((item for item in simos_target.client.tags(tag_name) if str(item.get("name") or "") == tag_name), {})
            metadata = cloud_metadata(str(tag_item.get("message") or ""))
            cloud_relative = metadata.get("SIMOS_CLOUD_RELATIVE", "")
            publication_id = metadata.get("SIMOS_PUBLICATION_ID", "")
        if cloud_relative:
            self.require_cloud_path_support(tag_name, sim_only=bool(sim_task and sim_task.get("mode") == "only"), with_sim=bool(sim_task))
            variables["SIMOS_CLOUD_RELATIVE"] = relative_path(cloud_relative)
            variables["SIMOS_PUBLICATION_ID"] = publication_id or tag_name
        if ota_target_envs:
            variables["SIMOS_OTA_TARGET_ENVS"] = ",".join(ota_target_envs)
        if cloud_category:
            variables["SIMOS_CLOUD_CATEGORY"] = cloud_category
        if config_matrix:
            # Select the job layout before GitLab creates jobs, then pass the exact config selection.
            variables["SIMOS_CONFIG_MODE"] = "single" if len(config_matrix) == 1 else "matrix"
            variables["SIMOS_CONFIG_MATRIX"] = config_matrix_value(config_matrix)
            variables["SIMOS_CONFIG_REFS"] = config_refs_value(config_matrix)
            variables["SIMOS_CONFIG_REF"] = str(config_matrix[0].get("config_ref") or "")
        if sim_task:
            variables["SIMOS_X86_PACKAGE"] = str(sim_task.get("mode") or "with_release")
            variables["SIMOS_SIM_TASK_ID"] = str(sim_task.get("task_id") or "")
            variables["SIMOS_SIM_TEST_TARGET"] = normalize_sim_test_target(sim_task.get("test_target"))
            note = normalize_sim_test_note(sim_task.get("note"))
            if note:
                variables["SIMOS_SIM_TEST_NOTE"] = note
        return create_pipeline(tag_name, variables or None)

    @release_runs_locked
    def create_feature_package(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            self.validate_feature_package_payload(payload)
            ref = require_feature_package_ref(str(payload.get("ref") or ""))
            with FEATURE_PACKAGE_LOCK:
                return self._start_feature_package(ref, payload)
        except (ValueError, GitLabError) as exc:
            return self.feature_package_precheck_error(str(exc))

    @staticmethod
    def feature_package_precheck_error(error: str) -> dict[str, Any]:
        return {
            "ok": False,
            "operation": "create_feature_package",
            "phase": "precheck",
            "error": error,
            "precheck": [],
            "results": [],
        }

    def feature_package_preview(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            self.validate_feature_package_payload(payload)
            ref = require_feature_package_ref(str(payload.get("ref") or ""))
            local_now = datetime.now(ZoneInfo("Asia/Shanghai"))
            targets = self.feature_package_targets(payload)
            simos_target = next((target for target in targets if is_simos_repo(target.repo)), None)
            if simos_target is None:
                raise ValueError("Feature 包需要启用 simos 仓库")
            baseline_ref = normalize_optional_baseline_ref(payload.get("baseline_ref"))
            ci_repo_id = str(self.config.get("feature_package_ci", {}).get("repository_id") or "")
            enabled_repos = [repo for repo in self.store.enabled() if repo.id != ci_repo_id]
            resolutions = self.resolve_feature_package_components(
                ref, baseline_ref, enabled_repos, {target.repo.id for target in targets}
            )
            source_version = require_existing_version(
                parse_version_info(simos_target.client.get_file_text(VERSION_INFO_PATH, ref))
            )
            package_version = feature_package_build_id(ref, local_now)
            return {
                "ok": True,
                "operation": "create_feature_package_preview",
                "phase": "precheck",
                "source_ref": ref,
                "source_version": source_version,
                "version": package_version,
                "baseline_ref": baseline_ref,
                "cloud_category": self.require_package_cloud_category(payload.get("cloud_category")),
                **cloud_destination(payload, package_version, ref, "待生成运行编号", local_now, feature=True),
                "component_resolutions": resolutions,
            }
        except (ValueError, GitLabError) as exc:
            return self.feature_package_precheck_error(str(exc))

    def validate_feature_package_payload(self, payload: dict[str, Any]) -> None:
        forbidden = {"tag_name", "now", "force_week_bump", "scope", "repository_id", "repo_id", "component_resolutions", "version", "version_number", "config_source", "config_ref", "config_sha", "SIMOS_CONFIG_REF", "pipeline_variables"}
        supplied = sorted(key for key in forbidden if key in payload)
        if supplied:
            raise ValueError(f"Feature 包不接受客户端参数：{', '.join(supplied)}")

    def resolve_feature_package_components(
        self,
        ref: str,
        baseline_ref: str,
        repositories: list[RepositoryConfig],
        selected_repository_ids: set[str],
    ) -> list[dict[str, str]]:
        simos_repository = next((repository for repository in repositories if is_simos_repo(repository)), None)
        if simos_repository is None:
            raise ValueError("Feature 包需要启用 simos 仓库")
        if not baseline_ref:
            raise ValueError("Feature 包必须填写基线分支")
        # Resolve the SimOS commit first, then read .gitmodules from that exact
        # commit. Reading .gitmodules from a moving branch can race with a
        # branch update and produce a context whose component paths do not
        # belong to the frozen source SHA (the CI prepare job would then fail
        # much later with a vague "missing initialized submodule" error).
        simos_client = self.target(simos_repository.id).client
        simos_client.project()
        simos_branches = set(simos_client.branch_names())
        if ref not in simos_branches:
            raise ValueError(f"simos 不存在 Feature 分支 {ref}")
        simos_commit = simos_client.branch(ref).get("commit") or {}
        simos_sha = str(simos_commit.get("id") or simos_commit.get("short_id") or "")
        if not simos_sha:
            raise ValueError(f"simos 未读取到 {ref} 的 commit")
        # The selected SimOS commit is the source of truth for submodule
        # directory names. Repository IDs are not paths: mapengine, PnC and
        # localization demonstrate why deriving src/<repository-id> is wrong.
        subscribed_project_paths = set(simos_submodule_paths(simos_client.get_file_text(".gitmodules", simos_sha)))
        candidate_repositories = [
            repository for repository in repositories
            if is_config_repo(repository)
            or repository.id in selected_repository_ids
            or (repository.project or "").strip("/") in subscribed_project_paths
        ]
        feature_paths = feature_submodule_paths(simos_client, simos_sha, candidate_repositories)
        resolutions: list[dict[str, str]] = []
        for repository in candidate_repositories:
            target = self.target(repository.id)
            target.client.project()
            if is_simos_repo(repository):
                resolved_ref = ref
                resolution = "simos_source"
            elif repository.id in selected_repository_ids:
                resolved_ref = ref
                resolution = "requested_ref"
            else:
                resolved_ref = baseline_ref
                resolution = "baseline_ref"
            if resolved_ref not in set(target.client.branch_names()):
                raise ValueError(f"{repository.id} 不存在分支 {resolved_ref}")
            commit = target.client.branch(resolved_ref).get("commit") or {}
            commit_id = str(commit.get("id") or commit.get("short_id") or "")
            if not commit_id:
                raise ValueError(f"{repository.id} 未读取到 {resolved_ref} 的 commit")
            resolutions.append({
                "repository_id": repository.id,
                "repository_name": repository.name,
                "component": version_component(repository),
                "submodule_path": "" if is_simos_repo(repository) else feature_paths.get(repository.id, ""),
                "requested_ref": ref,
                "resolved_ref": resolved_ref,
                "resolution": resolution,
                "commit_id": commit_id,
            })
        return resolutions

    def feature_pipeline_target(self) -> tuple[OperationTarget, str]:
        feature_config = self.config.get("feature_package_ci") or {}
        if not isinstance(feature_config, dict):
            raise ValueError("feature_package_ci 配置非法")
        repo_id = str(feature_config.get("repository_id") or "").strip()
        ref = require_ref_name(str(feature_config.get("ref") or "ci/feature-package"), "Feature CI 分支")
        if not repo_id:
            raise ValueError("缺少 feature_package_ci.repository_id 配置")
        target = self.target(repo_id)
        # This makes a missing/deleted protected CI ref a precheck failure instead
        # of silently falling back to a default branch on a GitLab API call.
        target.client.branch(ref)
        return target, ref

    def feature_context_key(self) -> bytes:
        key = os.environ.get("GITOPS_FEATURE_CONTEXT_HMAC_KEY", "").strip()
        if not key and os.environ.get("GITOPS_MODE", "gitlab").strip().lower() == "simulation":
            key = "simulation-feature-package-key"
        if not key:
            raise ValueError("缺少 GITOPS_FEATURE_CONTEXT_HMAC_KEY，无法启动可信 Feature 包")
        return key.encode("utf-8")

    def _start_feature_package(self, ref: str, payload: dict[str, Any]) -> dict[str, Any]:
        targets = self.feature_package_targets(payload)
        simos_target = next((target for target in targets if is_simos_repo(target.repo)), None)
        if simos_target is None:
            raise ValueError("Feature 包需要启用 simos 仓库")
        baseline_ref = normalize_optional_baseline_ref(payload.get("baseline_ref"))
        cloud_category = self.require_package_cloud_category(payload.get("cloud_category"))
        ci_repo_id = str(self.config.get("feature_package_ci", {}).get("repository_id") or "")
        enabled_repos = [repo for repo in self.store.enabled() if repo.id != ci_repo_id]
        resolutions = self.resolve_feature_package_components(
            ref, baseline_ref, enabled_repos, {target.repo.id for target in targets}
        )
        resolution_by_repo = {item["repository_id"]: item for item in resolutions}
        simos_resolution = resolution_by_repo.get(simos_target.repo.id)
        if simos_resolution is None:
            raise ValueError("未解析到 simos Feature 来源")
        local_now = datetime.now(ZoneInfo("Asia/Shanghai"))
        package_version = allocate_feature_package_build_id(ref, local_now, load_feature_package_runs())
        version_text = simos_target.client.get_file_text(VERSION_INFO_PATH, ref)
        fields = parse_version_info(version_text)
        source_version = require_existing_version(fields)
        component_refs = {
            item["component"]: {
                "ref": item["resolved_ref"],
                "commit_id": item["commit_id"],
                "submodule_path": item["submodule_path"],
            }
            for item in resolutions
        }
        _, generated_version_info = render_version_info_full(
            fields,
            component_refs,
            local_now.strftime("%Y-%m-%d %H:%M:%S"),
        )
        next_version = package_version
        next_version_info = re.sub(r"^Version:.*$", f"Version:{package_version}", generated_version_info, count=1, flags=re.MULTILINE)
        run_id = new_feature_package_run_id()
        ci_target, ci_ref = self.feature_pipeline_target()
        feature_config = self.config.get("feature_package_ci") or {}
        registry_repo_id = str(feature_config.get("registry_repository_id") or "").strip()
        registry_target = self.target(registry_repo_id)
        if registry_target.repo.id != str(feature_config.get("repository_id") or ""):
            raise ValueError("feature_package_ci.registry_repository_id 必须指向 Workbench 仓库")
        signed_components = [
            {
                "repo": item["repository_id"],
                "repository_id": item["repository_id"],
                "project": self.store.get(item["repository_id"]).project,
                "submodule_path": item["submodule_path"],
                "requested_ref": item["requested_ref"],
                "resolved_ref": item["resolved_ref"],
                "commit_id": item["commit_id"],
                "resolution": item["resolution"],
                "component": item["component"],
            }
            for item in resolutions
        ]
        context = {
            "schema": 3,
            "run_id": run_id,
            "expires_at": (local_now + timedelta(minutes=15)).isoformat(),
            "build_id": package_version,
            "operator": str(payload.get("_actor") or ""),
            "source": {"repository_id": simos_target.repo.id, "project": simos_target.repo.project, "ref": ref, "sha": simos_resolution["commit_id"]},
            "baseline_ref": baseline_ref,
            "cloud_category": cloud_category,
            **cloud_destination(payload, package_version, ref, run_id, local_now, feature=True),
            "publication_id": run_id,
            "components": signed_components,
            "registry": {"repository_id": registry_target.repo.id, "project": registry_target.repo.project},
            "metadata": {
                "version_info": next_version_info,
                "software_yaml": render_software_yaml(next_version, component_refs, local_now.strftime("%Y-%m-%d %H:%M:%S")),
            },
        }
        context_text = json.dumps(context, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        context_b64 = base64.urlsafe_b64encode(context_text.encode("utf-8")).decode("ascii")
        signature = hmac.new(self.feature_context_key(), context_b64.encode("ascii"), hashlib.sha256).hexdigest()
        run = {
            "id": run_id,
            "status": "queued",
            "operation": "create_feature_package",
            "operator": str(payload.get("_actor") or ""),
            "version": package_version,
            "source_version": source_version,
            "source_ref": ref,
            "source_sha": simos_resolution["commit_id"],
            "repository_ids": [target.repo.id for target in targets],
            "baseline_ref": baseline_ref,
            "cloud_category": cloud_category,
            **cloud_destination(payload, package_version, ref, run_id, local_now, feature=True),
            "publication_id": run_id,
            "component_resolutions": resolutions,
            "registry_project": registry_target.repo.project,
            "ci_project": ci_target.repo.project,
            "ci_ref": ci_ref,
            "started_at": local_now.isoformat(),
            "updated_at": local_now.isoformat(),
            "finished_at": "",
        }
        append_feature_package_run(run)
        try:
            pipeline = ci_target.client.create_pipeline(ci_ref, {
                "GITOPS_FEATURE_PACKAGE": "1",
                "GITOPS_FEATURE_CONTEXT_B64": context_b64,
                "GITOPS_FEATURE_CONTEXT_HMAC": signature,
            })
        except Exception as exc:
            failed = {**run, "status": "failed", "updated_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(), "finished_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(), "error": str(exc)}
            replace_feature_package_run(failed)
            return {"ok": False, "operation": "create_feature_package", "phase": "pipeline", "error": str(exc), "run": failed}
        run.update({"pipeline_id": pipeline.get("id") or "", "pipeline_url": pipeline.get("web_url") or "", "pipeline": pipeline})
        replace_feature_package_run(run)
        return {
            "ok": True,
            "operation": "create_feature_package",
            "phase": "pipeline",
            "run": run,
            "source_ref": ref,
            "version": package_version,
            "component_resolutions": resolutions,
            "pipeline": pipeline,
        }

    def refresh_feature_package_runs(self) -> None:
        """Pull final trusted-pipeline status and its small signed result artifact.

        The Workbench never guesses publication success from a build artifact. A
        successful pipeline without `feature-package-result.json` remains visible
        as a failed publication record, which prevents false success in the UI.
        """
        terminal = {"success", "failed", "canceled", "cancelled"}
        now = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
        for run in load_feature_package_runs():
            if str(run.get("status") or "") in terminal or not run.get("pipeline_id"):
                continue
            try:
                target = self.target(str(self.config.get("feature_package_ci", {}).get("repository_id") or ""))
                pipelines = getattr(target.client, "pipelines", None)
                if not callable(pipelines):
                    continue
                pipeline = next((item for item in pipelines(ref=str(run.get("ci_ref") or "")) if str(item.get("id")) == str(run["pipeline_id"])), None)
                if not pipeline:
                    continue
                pipeline_status = str(pipeline.get("status") or "").lower()
                updated = {**run, "pipeline": pipeline, "updated_at": now}
                if pipeline_status in {"created", "pending", "running", "preparing", "waiting_for_resource"}:
                    updated["status"] = pipeline_status
                elif pipeline_status in {"failed", "canceled", "cancelled", "skipped"}:
                    updated.update({"status": "failed", "finished_at": now, "error": f"可信 Feature Pipeline 状态：{pipeline_status}"})
                elif pipeline_status == "success":
                    result = self.feature_pipeline_result(target, run["pipeline_id"])
                    if result is None:
                        updated.update({"status": "failed", "finished_at": now, "error": "可信 Feature Pipeline 未生成 feature-package-result.json"})
                    else:
                        updated.update({
                            "status": "success" if result.get("status") == "success" else "failed",
                            "finished_at": now,
                            "registry": result.get("registry") or {},
                            "nextcloud": result.get("nextcloud") or {},
                            "result": result,
                            "error": str(result.get("error") or result.get("message") or "") if result.get("status") != "success" else "",
                        })
                else:
                    updated["status"] = pipeline_status or "queued"
                replace_feature_package_run(updated)
            except Exception as exc:
                # Transient GitLab reads must not convert a queued build to failed.
                replace_feature_package_run({**run, "updated_at": now, "last_poll_error": str(exc)})

    @staticmethod
    def feature_pipeline_result(target: OperationTarget, pipeline_id: int | str) -> dict[str, Any] | None:
        jobs = getattr(target.client, "pipeline_jobs", None)
        artifact = getattr(target.client, "job_artifact_file_text", None)
        if not callable(jobs) or not callable(artifact):
            return None
        results: dict[str, dict[str, Any]] = {}
        for job in jobs(pipeline_id):
            name = str(job.get("name") or "")
            if name not in {"feature_publish_nextcloud_resident", "feature_publish_nextcloud_deb"}:
                continue
            kind = "resident" if name.endswith("resident") else "deb"
            try:
                text = artifact(job.get("id"), "feature-package-result.json")
                value = json.loads(text)
            except Exception:
                continue
            if isinstance(value, dict):
                results[kind] = value
        if len(results) != 2:
            return None
        resident, deb = results["resident"], results["deb"]
        if resident.get("build_id") != deb.get("build_id"):
            return None
        return {
            "status": "success" if resident.get("status") == "success" and deb.get("status") == "success" else "failed",
            "build_id": resident.get("build_id"),
            "components": resident.get("components") or deb.get("components") or [],
            "registry": {"resident": resident.get("registry") or {}, "deb": deb.get("registry") or {}},
            "nextcloud": {"resident": resident.get("nextcloud") or {}, "deb": deb.get("nextcloud") or {}},
            "results": {"resident": resident, "deb": deb},
        }

    def delete_tags(self, payload: dict[str, Any]) -> dict[str, Any]:
        tag_names = parse_tag_names(payload.get("tags", ""))

        def precheck(target: OperationTarget) -> dict[str, Any]:
            return {"tags": tag_names}

        def execute(target: OperationTarget, context: dict[str, Any]) -> dict[str, Any]:
            existing_tags = set(target.client.tag_names())
            deleted_tags: list[dict[str, Any]] = []
            missing_tags: list[str] = []
            for tag_name in context["tags"]:
                if tag_name not in existing_tags:
                    missing_tags.append(tag_name)
                    continue
                deleted_tags.append(target.client.delete_tag(tag_name))
                existing_tags.discard(tag_name)
            return {
                "ok": not missing_tags,
                "requested_tags": context["tags"],
                "deleted_tags": deleted_tags,
                "missing_tags": missing_tags,
                "deleted_count": len(deleted_tags),
            }

        return self.run_operation(payload, "delete_tags", precheck, execute)

    def run_tag_with_simos_version_update(
        self,
        payload: dict[str, Any],
        precheck: Callable[[OperationTarget], dict[str, Any]],
    ) -> dict[str, Any]:
        targets = self.targets(payload)
        precheck_results: list[dict[str, Any]] = []
        contexts: dict[str, dict[str, Any]] = {}
        simos_target: OperationTarget | None = None
        for target in targets:
            if is_simos_repo(target.repo):
                simos_target = target
            try:
                target.client.project()
                context = precheck(target)
                contexts[target.repo.id] = context
                precheck_results.append({"repository": target.repo.public_dict(self.token_loaded(target.repo)), "ok": True, "context": public_context(context)})
            except Exception as exc:
                precheck_results.append({"repository": target.repo.public_dict(self.token_loaded(target.repo)), "ok": False, "error": str(exc)})

        if simos_target is None:
            precheck_results.append({"repository": {"id": "simos", "name": "simos"}, "ok": False, "error": "打 Tag 前更新版本号需要启用 simos 仓库"})

        if any(not item["ok"] for item in precheck_results):
            return {"ok": False, "operation": "create_tag", "phase": "precheck", "precheck": precheck_results, "results": []}

        assert simos_target is not None
        simos_context = contexts[simos_target.repo.id]
        version_plan = self.complete_version_update_plan(
            simos_context["_version_plan"],
            targets,
            contexts,
            force_update=truthy(payload.get("force_version_update", False)),
        )
        simos_context["_version_plan"] = version_plan
        simos_context["version_update"] = version_plan["summary"]
        existing_mr = self.find_version_update_mr(simos_target, version_plan)
        if version_plan["changed"] and is_merge_request_closed(existing_mr):
            version_update = self.version_update_wait_result(version_plan, existing_mr)
            return {
                "ok": False,
                "operation": "create_tag",
                "phase": "version_update_aborted",
                "terminated": True,
                "tag_name": version_plan["tag_name"],
                "message": "版本号更新 MR 已关闭，已终止发版或打 Tag 流程",
                "precheck": precheck_results,
                "version_update": version_update,
                "merge_request": version_update.get("merge_request"),
                "results": [],
            }
        if version_plan["changed"] and not is_merge_request_merged(existing_mr):
            if existing_mr is None:
                version_update = self.create_version_update_merge_request(simos_target, version_plan)
            else:
                version_update = self.version_update_wait_result(version_plan, existing_mr)
            self.save_version_update_default(version_update)
            return {
                "ok": False,
                "operation": "create_tag",
                "phase": "waiting_version_mr",
                "blocked": True,
                "tag_name": version_plan["tag_name"],
                "message": "已创建 simos 版本号更新 MR，请合并后再次创建 Tag",
                "precheck": precheck_results,
                "version_update": version_update,
                "merge_request": version_update.get("merge_request"),
                "auto_merge_version_mr": truthy(payload.get("auto_merge_version_mr", False)),
                "results": [],
            }
        results: list[dict[str, Any]] = []
        try:
            version_update = self.commit_version_update(simos_target, version_plan)
        except Exception as exc:
            return {
                "ok": False,
                "operation": "create_tag",
                "phase": "execute",
                "precheck": precheck_results,
                "results": [{"repository": simos_target.repo.public_dict(self.token_loaded(simos_target.repo)), "ok": False, "error": str(exc)}],
            }

        overall_ok = True
        for target in targets:
            context = contexts[target.repo.id]
            tag_ref = version_update.get("tag_ref") if is_simos_repo(target.repo) else context.get("ref_commit_id") or context["ref"]
            try:
                result = {
                    "ref": context["ref"],
                    "tag_name": context["tag_name"],
                    "message": context["message"],
                    "update_version": context["update_version"],
                    "tag": target.client.create_tag(context["tag_name"], tag_ref or context["ref"], context["message"]),
                }
                if context.get("component_resolution"):
                    result["component_resolution"] = context["component_resolution"]
                if is_simos_repo(target.repo):
                    self.save_version_update_default(version_update)
                    result["version_update"] = version_update
                results.append({"repository": target.repo.public_dict(self.token_loaded(target.repo)), "ok": True, "result": result})
            except Exception as exc:
                overall_ok = False
                results.append({"repository": target.repo.public_dict(self.token_loaded(target.repo)), "ok": False, "error": str(exc)})
        return {"ok": overall_ok, "operation": "create_tag", "phase": "execute", "precheck": precheck_results, "results": results}

    def plan_version_update(
        self,
        target: OperationTarget,
        ref: str,
        tag_name: str,
        base_version: str = "",
        requested_version_prefix: str = "",
        base_version_is_final: bool = False,
        force_update: bool = False,
    ) -> dict[str, Any]:
        branch = target.client.branch(ref)
        commit = branch.get("commit") or {}
        source_commit_id = str(commit.get("id") or commit.get("short_id") or "")
        if not source_commit_id:
            raise ValueError(f"无法读取分支 {ref} 的提交信息")
        parent_ids = [str(parent_id) for parent_id in commit.get("parent_ids", [])]

        try:
            previous_version_info = target.client.get_file_text(VERSION_INFO_PATH, ref)
        except GitLabError as exc:
            if exc.status == 404:
                raise ValueError(f"{VERSION_INFO_PATH} 不存在，无法更新版本号") from exc
            raise

        fields = parse_version_info(previous_version_info)
        component = version_component(target.repo)
        previous_version = require_existing_version(fields)
        previous_component_commit = fields.get(f"{component}_commitid", "")
        prefix = normalize_version_prefix(requested_version_prefix or version_prefix(previous_version) or resolve_version_prefix(ref))
        # 请求版本取自 Tag 名：CI 会校验 Tag 版本与 version.info 一致。
        # base_version_is_final 只是更新时需要写入的目标版本，不构成更新请求。
        parsed_tag = parse_release_tag(tag_name)
        requested_version = str((parsed_tag or {}).get("version") or "")
        # Tag 请求的版本与 version.info 不一致时不能跳过版本更新，
        # 否则 Tag 会指向旧版本提交，CI check-release-version.sh 会失败。
        version_must_update = bool(requested_version and requested_version != previous_version)
        if version_must_update and version_prefix(requested_version):
            prefix = version_prefix(requested_version)
        # Hotfix releases must advance version.info even when the only fix
        # commit is a direct child of the baseline tag commit. The normal
        # release flow intentionally skips that case to avoid double bumps.
        version_already_current = (
            previous_component_commit == source_commit_id or previous_component_commit in parent_ids
        ) and not force_update and not version_must_update
        if version_must_update:
            new_version = apply_version_prefix(requested_version, prefix)
        elif base_version and base_version_is_final:
            new_version = apply_version_prefix(base_version, prefix)
        else:
            new_version = apply_version_prefix(bump_version(previous_version), prefix)
        summary = {
            "updated": not version_already_current,
            "ref": ref,
            "component": component,
            "previous_version": previous_version,
            "version": new_version,
            "version_number": normalize_version_number(new_version),
            "version_prefix": prefix,
            "previous_commit": previous_component_commit,
            "source_commit": source_commit_id,
            "files": [],
        }
        if base_version:
            summary["base_version"] = base_version
        if base_version_is_final:
            summary["base_version_is_final"] = True
        return {
            "changed": not version_already_current,
            "ref": ref,
            "tag_name": tag_name,
            "version_info_fields": fields,
            "source_parent_ids": parent_ids,
            "base_version": base_version,
            "base_version_is_final": base_version_is_final,
            "version_prefix": prefix,
            "requested_version": requested_version,
            "version_must_update": version_must_update,
            "summary": summary,
        }

    def complete_version_update_plan(
        self,
        version_plan: dict[str, Any],
        targets: list[OperationTarget],
        contexts: dict[str, dict[str, Any]],
        force_update: bool = False,
    ) -> dict[str, Any]:
        current_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        tag_name = version_plan["tag_name"]
        component_refs = {
            component: {
                "ref": self.version_file_component_ref(target, contexts[target.repo.id], tag_name),
                "commit_id": self.context_commit_id(target, contexts[target.repo.id]),
                "submodule_path": target.repo.submodule_path,
            }
            for target in targets
            for component in [version_component(target.repo)]
            if component
        }
        changed_components = [
            component
            for component, item in component_refs.items()
            if component_commit_changed(component, item["commit_id"], version_plan)
        ]
        version_must_update = bool(version_plan.get("version_must_update"))
        if not changed_components and not (force_update or version_must_update):
            summary = dict(version_plan["summary"])
            summary["updated"] = False
            summary["reason"] = "all component commit ids already recorded"
            summary["tag_ref"] = summary["source_commit"]
            return {**version_plan, "changed": False, "summary": summary, "component_refs": component_refs}
        if force_update and not changed_components:
            changed_components = [component for component in component_refs if component]
        forced_version = ""
        if version_must_update:
            forced_version = str(version_plan.get("requested_version") or "")
            package_version = ""
        elif version_plan.get("base_version_is_final") and version_plan.get("base_version"):
            forced_version = apply_version_prefix(str(version_plan["base_version"]), str(version_plan.get("version_prefix") or "V"))
            package_version = ""
        else:
            previous_pkg_info = self.optional_file_text(targets, PKG_INFO_PATH, version_plan["ref"])
            package_version = version_plan.get("base_version") or parse_pkg_info_version(previous_pkg_info)
        new_version, next_version_info = render_version_info_full(
            version_plan["version_info_fields"],
            component_refs,
            current_time,
            changed_components,
            package_version,
            str(version_plan.get("version_prefix") or "V"),
            forced_version,
        )
        actions = [
            {"action": "update", "file_path": VERSION_INFO_PATH, "content": next_version_info},
            {"action": "update", "file_path": SOFTWARE_YAML_PATH, "content": render_software_yaml(new_version, component_refs, current_time)},
        ]
        summary = dict(version_plan["summary"])
        summary["updated"] = True
        summary["version"] = new_version
        summary["version_number"] = normalize_version_number(new_version)
        summary["version_prefix"] = version_prefix(new_version)
        summary["files"] = [action["file_path"] for action in actions]
        summary["changed_components"] = changed_components
        if package_version:
            summary["base_version"] = package_version
        return {**version_plan, "changed": True, "actions": actions, "summary": summary, "component_refs": component_refs}

    def latest_tag_for_source_ref(self, target: OperationTarget, source_ref: str) -> dict[str, Any]:
        source_slug = tag_source_name(source_ref)
        pattern = re.compile(rf"^{re.escape(source_slug)}_[VvFfTt]?\d+(?:\.\d+)+_\d{{12}}$")
        tag_reader = getattr(target.client, "tags", None)
        if callable(tag_reader):
            candidates = [item for item in tag_reader(f"{source_slug}_") if pattern.fullmatch(str(item.get("name") or ""))]
        else:
            candidates = [
                {"name": name}
                for name in target.client.tag_names()
                if pattern.fullmatch(str(name))
            ]
        if not candidates:
            raise ValueError(f"{target.repo.id} 没有找到来源 {source_ref} 对应的发版 Tag")
        return sorted(candidates, key=lambda item: latest_release_tag_key(str(item.get("name") or "")))[-1]

    @staticmethod
    def version_file_component_ref(target: OperationTarget, context: dict[str, Any], tag_name: str) -> str:
        return tag_name

    @staticmethod
    def context_commit_id(target: OperationTarget, context: dict[str, Any]) -> str:
        if context.get("ref_commit_id"):
            return str(context["ref_commit_id"])
        if "_version_plan" in context:
            return str(context["_version_plan"]["summary"]["source_commit"])
        branch = target.client.branch(context["ref"])
        commit = branch.get("commit") or {}
        commit_id = str(commit.get("id") or commit.get("short_id") or "")
        if not commit_id:
            raise ValueError(f"无法读取 {target.repo.id} 分支 {context['ref']} 的提交信息")
        return commit_id

    @staticmethod
    def optional_file_text(targets: list[OperationTarget], file_path: str, ref: str) -> str:
        for target in targets:
            if not is_simos_repo(target.repo):
                continue
            try:
                return target.client.get_file_text(file_path, ref)
            except GitLabError as exc:
                if exc.status == 404:
                    return ""
                raise
        return ""

    @staticmethod
    def version_update_branch(tag_name: str) -> str:
        safe = []
        for ch in tag_name:
            if "A" <= ch <= "Z" or "a" <= ch <= "z" or "0" <= ch <= "9" or ch in {".", "_", "-"}:
                safe.append(ch)
            else:
                safe.append("-")
        name = "".join(safe).strip(".-_") or datetime.now().strftime("%Y%m%d%H%M%S")
        return f"automation/version-info/{name}"

    def find_version_update_mr(self, target: OperationTarget, version_plan: dict[str, Any]) -> dict[str, Any] | None:
        branch = self.version_update_branch(version_plan["tag_name"])
        merge_requests = getattr(target.client, "merge_requests", None)
        if callable(merge_requests):
            mrs = merge_requests(branch, version_plan["ref"], state="all")
        else:
            mrs = target.client.opened_merge_requests(branch, version_plan["ref"])
        if mrs:
            return mrs[0]
        return None

    def create_version_update_merge_request(self, target: OperationTarget, version_plan: dict[str, Any]) -> dict[str, Any]:
        branch = self.version_update_branch(version_plan["tag_name"])
        commit_message = f"Update version info before tag {version_plan['tag_name']}"
        if isinstance(target.client, GitLabClient) and shutil.which("git"):
            commit = self.commit_version_update_with_git(target, version_plan, branch, commit_message)
        else:
            target.client.create_branch(branch, version_plan["ref"])
            commit = target.client.create_commit(branch, commit_message, version_plan["actions"])
        merge_request = target.client.create_merge_request(branch, version_plan["ref"], commit_message)
        return {
            **dict(version_plan["summary"]),
            "branch": branch,
            "commit": commit,
            "merge_request": merge_request,
        }

    def commit_version_update_with_git(
        self,
        target: OperationTarget,
        version_plan: dict[str, Any],
        branch: str,
        commit_message: str,
    ) -> dict[str, Any]:
        repo_url = self.project_git_url(target.client)
        component_refs = version_plan.get("component_refs") or {}
        with tempfile.TemporaryDirectory(prefix="gitops-version-") as tmp:
            tmp_path = Path(tmp)
            repo_dir = tmp_path / "repo"
            askpass = tmp_path / "git-askpass.sh"
            askpass.write_text("#!/bin/sh\nprintf '%s\\n' \"$GITOPS_GIT_PASSWORD\"\n", encoding="utf-8")
            askpass.chmod(0o700)
            git_env = {
                "GIT_ASKPASS": str(askpass),
                "GIT_TERMINAL_PROMPT": "0",
                "GITOPS_GIT_PASSWORD": target.client.config.token,
            }
            self.run_git(["clone", "--depth", "1", "--branch", version_plan["ref"], repo_url, str(repo_dir)], cwd=None, env=git_env)
            self.run_git(["checkout", "-B", branch], cwd=str(repo_dir), env=git_env)
            for action in version_plan["actions"]:
                path = repo_dir / action["file_path"]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(action["content"], encoding="utf-8")
            for component, path in submodule_update_paths(component_refs).items():
                commit_id = component_refs[component]["commit_id"]
                self.run_git(["update-index", "--add", "--cacheinfo", "160000", commit_id, path], cwd=str(repo_dir), env=git_env)
            self.run_git(["config", "user.name", "GitOps Workbench"], cwd=str(repo_dir), env=git_env)
            self.run_git(["config", "user.email", "gitops-workbench@local"], cwd=str(repo_dir), env=git_env)
            self.run_git(["add", VERSION_INFO_PATH, SOFTWARE_YAML_PATH], cwd=str(repo_dir), env=git_env)
            self.run_git(["commit", "-m", commit_message], cwd=str(repo_dir), env=git_env)
            commit_id = self.run_git(["rev-parse", "HEAD"], cwd=str(repo_dir), env=git_env).strip()
            self.run_git(["push", "origin", f"HEAD:{branch}"], cwd=str(repo_dir), env=git_env)
        return {"id": commit_id, "short_id": commit_id[:12], "branch": branch}

    @staticmethod
    def run_git(args: list[str], cwd: str | None, env: dict[str, str] | None = None) -> str:
        run_env = os.environ.copy()
        if env:
            run_env.update(env)
        try:
            completed = subprocess.run(
                ["git", *args],
                cwd=cwd,
                env=run_env,
                check=True,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            return completed.stdout
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or "").strip().splitlines()[-3:]
            raise RuntimeError(f"Git 命令失败：git {args[0]}；{'; '.join(stderr)}") from exc

    @staticmethod
    def project_git_url(client: GitLabClient) -> str:
        base = client.config.base_url.rstrip("/")
        project = client.config.project.strip("/")
        token = client.config.token
        if not token:
            raise ValueError("缺少 GitLab Token，无法推送版本号 MR 分支")
        parsed = urlparse(base)
        netloc = f"oauth2@{parsed.netloc}"
        return urlunparse((parsed.scheme, netloc, f"/{project}.git", "", "", ""))

    def version_update_wait_result(self, version_plan: dict[str, Any], merge_request: dict[str, Any]) -> dict[str, Any]:
        return {
            **dict(version_plan["summary"]),
            "branch": self.version_update_branch(version_plan["tag_name"]),
            "merge_request": merge_request,
        }

    def save_version_update_default(self, version_update: dict[str, Any]) -> None:
        base_version = normalize_optional_version(str(version_update.get("base_version", "")))
        if base_version:
            ref = str(version_update.get("ref") or "").strip()
            settings: dict[str, Any] = {"base_version": base_version}
            if ref:
                settings["base_versions"] = {ref: base_version}
            save_version_settings(settings)

    def commit_version_update(self, target: OperationTarget, version_plan: dict[str, Any]) -> dict[str, Any]:
        summary = dict(version_plan["summary"])
        if not version_plan["changed"]:
            summary["commit_id"] = summary["source_commit"]
            summary["tag_ref"] = summary["source_commit"]
            return summary
        existing_mr = self.find_version_update_mr(target, version_plan)
        if is_merge_request_merged(existing_mr):
            branch = target.client.branch(version_plan["ref"])
            commit = branch.get("commit") or {}
            commit_id = str(commit.get("id") or commit.get("short_id") or "")
            if not commit_id:
                raise ValueError("版本信息 MR 已合并但未读取到 release 分支 commit id，无法继续打 Tag")
            summary["commit"] = commit
            summary["commit_id"] = commit_id
            summary["tag_ref"] = commit_id
            summary["merge_request"] = existing_mr
            return summary

        commit_message = f"Update version info before tag {version_plan['tag_name']}"
        try:
            commit = target.client.create_commit(version_plan["ref"], commit_message, version_plan["actions"])
        except GitLabError as exc:
            if not self.should_fallback_to_file_update(exc, version_plan):
                raise
            return self.commit_version_update_with_file_api(target, version_plan, summary, commit_message)

        commit_id = str(commit.get("id") or commit.get("short_id") or "")
        if not commit_id:
            raise ValueError("版本信息提交成功但未返回 commit id，无法继续打 Tag")
        summary["commit"] = commit
        summary["commit_id"] = commit_id
        summary["tag_ref"] = commit_id
        return summary

    @staticmethod
    def should_fallback_to_file_update(exc: GitLabError, version_plan: dict[str, Any]) -> bool:
        actions = version_plan.get("actions") or []
        return (
            exc.status is not None
            and exc.status >= 500
            and len(actions) == 1
            and actions[0].get("action") == "update"
            and actions[0].get("file_path") == VERSION_INFO_PATH
        )

    def commit_version_update_with_file_api(
        self,
        target: OperationTarget,
        version_plan: dict[str, Any],
        summary: dict[str, Any],
        commit_message: str,
    ) -> dict[str, Any]:
        action = version_plan["actions"][0]
        file_update = target.client.update_file(VERSION_INFO_PATH, version_plan["ref"], action["content"], commit_message)
        branch = target.client.branch(version_plan["ref"])
        commit = branch.get("commit") or {}
        commit_id = str(commit.get("id") or commit.get("short_id") or "")
        if not commit_id:
            raise ValueError("版本信息 fallback 更新成功但未读取到分支 commit id，无法继续打 Tag")
        summary["commit"] = commit
        summary["commit_id"] = commit_id
        summary["tag_ref"] = commit_id
        summary["fallback"] = {
            "method": "repository_file_update",
            "file_update": file_update,
        }
        return summary

    def default_tag_name_for_request(self, payload: dict[str, Any], ref: str, update_version: bool, base_version: str) -> str:
        version = self.default_tag_version_for_request(payload, ref, update_version, base_version)
        return default_tag_name(ref, version)

    def default_tag_version_for_request(self, payload: dict[str, Any], ref: str, update_version: bool, base_version: str) -> str:
        targets = self.targets(payload)
        simos_target = next((target for target in targets if is_simos_repo(target.repo)), None) or self.optional_simos_target()
        resolutions = component_resolution_by_repository(payload.get("component_resolutions"))
        requested_prefix = normalize_version_prefix(str(payload.get("version_prefix") or resolve_version_prefix(ref))) if update_version else ""
        if update_version:
            if simos_target is None:
                raise ValueError("打 Tag 前更新版本号需要启用 simos 仓库")
            version_plan = self.plan_version_update(
                simos_target,
                ref,
                "<auto>",
                base_version,
                requested_prefix,
                force_update=truthy(payload.get("force_version_update", False)),
            )
            contexts: dict[str, dict[str, Any]] = {}
            for target in targets:
                context: dict[str, Any] = {"ref": ref}
                resolution = resolutions.get(target.repo.id)
                if resolution and resolution["requested_ref"] == ref:
                    context["ref_commit_id"] = resolution["commit_id"]
                if target.repo.id == simos_target.repo.id:
                    context["_version_plan"] = version_plan
                contexts[target.repo.id] = context
            completed_plan = self.complete_version_update_plan(version_plan, targets, contexts)
            version = normalize_optional_version(str(completed_plan["summary"].get("version") or completed_plan["summary"].get("previous_version") or ""))
            if version:
                return version

        primary_target = self.target_for_tag_version(targets, payload)
        if primary_target is not None:
            version = self.version_from_version_info(primary_target, ref)
            if version:
                return version
        if simos_target is not None and (primary_target is None or primary_target.repo.id != simos_target.repo.id):
            version = self.version_from_version_info(simos_target, ref)
            if version:
                return version

        settings = load_version_settings()
        saved_version = str(settings.get("base_versions", {}).get(ref, ""))
        if not saved_version and not update_version:
            saved_version = str(settings.get("base_version", ""))
        if saved_version:
            return saved_version

        hinted_version = version_hint_from_ref(ref)
        if hinted_version:
            return hinted_version

        raise ValueError("无法自动生成 Tag 名称：未识别到版本号，请手动填写 Tag 名称或先设置本周基线版本")

    @staticmethod
    def target_for_tag_version(targets: list[OperationTarget], payload: dict[str, Any]) -> OperationTarget | None:
        simos_target = next((target for target in targets if is_simos_repo(target.repo)), None)
        return simos_target or (targets[0] if targets else None)

    def optional_simos_target(self) -> OperationTarget | None:
        for repo in self.store.enabled():
            if is_simos_repo(repo):
                return OperationTarget(repo, self.client_for(repo))
        return None

    @staticmethod
    def version_from_version_info(target: OperationTarget, ref: str) -> str:
        try:
            version_info_text = target.client.get_file_text(VERSION_INFO_PATH, ref)
        except GitLabError as exc:
            if exc.status == 404:
                return ""
            raise
        return normalize_optional_version(require_existing_version(parse_version_info(version_info_text)))

    def create_protected_branch(self, target: OperationTarget, branch: str, ref: str, kind: str) -> dict[str, Any]:
        created = target.client.create_branch(branch, ref)
        protection = BRANCH_PROTECTION[kind]
        protected = target.client.protect_branch(branch, **protection)
        return {"created": created, "protected": protected, "protection": protection}

    def run_operation(
        self,
        payload: dict[str, Any],
        operation: str,
        precheck: Callable[[OperationTarget], dict[str, Any]],
        execute: Callable[[OperationTarget, dict[str, Any]], dict[str, Any]],
    ) -> dict[str, Any]:
        targets = self.targets(payload, allow_config=operation == "create_feature")
        precheck_results: list[dict[str, Any]] = []
        contexts: dict[str, dict[str, Any]] = {}
        for target in targets:
            try:
                target.client.project()
                context = precheck(target)
                contexts[target.repo.id] = context
                precheck_results.append({"repository": target.repo.public_dict(self.token_loaded(target.repo)), "ok": True, "context": public_context(context)})
            except Exception as exc:
                precheck_results.append({"repository": target.repo.public_dict(self.token_loaded(target.repo)), "ok": False, "error": str(exc)})

        if any(not item["ok"] for item in precheck_results):
            return {"ok": False, "operation": operation, "phase": "precheck", "precheck": precheck_results, "results": []}

        results: list[dict[str, Any]] = []
        overall_ok = True
        for target in targets:
            try:
                result = execute(target, contexts[target.repo.id])
                result_ok = bool(result.get("ok", True))
                overall_ok = overall_ok and result_ok
                results.append({"repository": target.repo.public_dict(self.token_loaded(target.repo)), "ok": result_ok, "result": result})
            except Exception as exc:
                overall_ok = False
                results.append({"repository": target.repo.public_dict(self.token_loaded(target.repo)), "ok": False, "error": str(exc)})
        return {"ok": overall_ok, "operation": operation, "phase": "execute", "precheck": precheck_results, "results": results}

    def release_repositories(self) -> list[RepositoryConfig]:
        ci_repo_id = str(self.config.get("feature_package_ci", {}).get("repository_id") or "")
        return [repo for repo in self.store.enabled() if not is_config_repo(repo) and repo.id != ci_repo_id]

    def release_repository_ids(self) -> list[str]:
        return [repo.id for repo in self.release_repositories()]

    def targets(self, payload: dict[str, Any], *, allow_config: bool = False) -> list[OperationTarget]:
        if any(key in payload for key in ("scope", "repository_id", "repo_id")):
            raise ValueError("写操作必须显式提交 repository_ids，旧 scope/repository_id 参数已废弃")
        raw_ids = payload.get("repository_ids")
        if not isinstance(raw_ids, list):
            raise ValueError("repository_ids 必须是非空数组")
        repo_ids = [str(item).strip() for item in raw_ids]
        if not repo_ids or any(not item for item in repo_ids):
            raise ValueError("至少选择一个仓库")
        if len(repo_ids) != len(set(repo_ids)):
            raise ValueError("repository_ids 不能重复")
        targets: list[OperationTarget] = []
        for repo_id in repo_ids:
            repo = self.store.get(repo_id)
            if not repo.enabled:
                raise ValueError(f"仓库未启用：{repo_id}")
            if (is_config_repo(repo) and not allow_config) or repo.id == str(self.config.get("feature_package_ci", {}).get("repository_id") or ""):
                raise ValueError(f"不能作为业务写入目标：{repo_id}")
            targets.append(OperationTarget(repo=repo, client=self.client_for(repo)))
        return targets

    def feature_package_targets(self, payload: dict[str, Any]) -> list[OperationTarget]:
        # Feature packaging may select config as a read-only component snapshot.
        # It also requires SimOS and validates component submodule paths.
        raw_ids = payload.get("repository_ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            raise ValueError("repository_ids 必须是非空数组")
        repo_ids = [str(item).strip() for item in raw_ids]
        if len(repo_ids) != len(set(repo_ids)) or any(not item for item in repo_ids):
            raise ValueError("repository_ids 不能重复且不能为空")
        targets: list[OperationTarget] = []
        ci_repo_id = str(self.config.get("feature_package_ci", {}).get("repository_id") or "")
        for repo_id in repo_ids:
            repo = self.store.get(repo_id)
            if not repo.enabled:
                raise ValueError(f"仓库未启用：{repo_id}")
            if repo.id == ci_repo_id:
                raise ValueError(f"不能作为业务写入目标：{repo_id}")
            targets.append(OperationTarget(repo=repo, client=self.client_for(repo)))
        if not any(is_simos_repo(target.repo) for target in targets):
            raise ValueError("Feature 包必须选择 simos 仓库")
        validate_submodule_configs([target.repo for target in targets])
        return targets

    def target(self, repo_id: str) -> OperationTarget:
        if not repo_id:
            repos = self.store.list()
            if not repos:
                raise ValueError("没有配置仓库")
            repo = repos[0]
        else:
            repo = self.store.get(repo_id)
        return OperationTarget(repo=repo, client=self.client_for(repo))

    def client_for(self, repo: RepositoryConfig) -> GitLabClient:
        if os.environ.get("GITOPS_MODE", "gitlab").strip().lower() == "simulation":
            state_path = Path(os.environ.get("GITOPS_SIMULATION_STATE", str(DATA_ROOT / "simulation-state.json")))
            return SimulatedGitLabClient(state_path, repo_id=repo.id, project=repo.project)  # type: ignore[return-value]
        token = os.environ.get(repo.token_env, "")
        return GitLabClient(
            GitLabConfig(
                base_url=repo.base_url,
                project=repo.project,
                token=token,
                ssl_verify=repo.ssl_verify,
                token_env=repo.token_env,
            )
        )

    @staticmethod
    def token_loaded(repo: RepositoryConfig) -> bool:
        token = os.environ.get(repo.token_env, "")
        return bool(token and token != "replace-with-a-gitlab-token")


def summarize_branch(item: dict[str, Any]) -> dict[str, Any]:
    commit = item.get("commit") or {}
    return {
        "name": item.get("name", ""),
        "kind": classify_branch(str(item.get("name", ""))),
        "protected": bool(item.get("protected")),
        "default": bool(item.get("default")),
        "merged": bool(item.get("merged")),
        "web_url": item.get("web_url", ""),
        "commit_id": commit.get("short_id") or commit.get("id", "")[:12],
        "commit_title": commit.get("title", ""),
        "committed_date": commit.get("committed_date", ""),
    }


def summarize_tag(item: dict[str, Any]) -> dict[str, Any]:
    commit = item.get("commit") or {}
    return {
        "name": item.get("name", ""),
        "message": item.get("message") or "",
        "target": item.get("target") or "",
        "commit_id": commit.get("short_id") or commit.get("id", "")[:12],
        "commit_title": commit.get("title", ""),
        "created_at": item.get("created_at") or commit.get("created_at") or "",
    }


def group_branches(branches: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    groups = {key: [] for key in ("release", "feature", "bugfix", "other")}
    for branch in branches:
        groups.setdefault(branch["kind"], []).append(branch)
    return groups


def parse_tag_names(value: Any) -> list[str]:
    tags: list[str] = []
    values = value if isinstance(value, list) else [value]
    for item in values:
        normalized = str(item or "").replace(",", chr(10))
        for raw in normalized.splitlines():
            tag = raw.strip()
            if tag and tag not in tags:
                tags.append(require_ref_name(tag, "Tag 名称"))
    if not tags:
        raise ValueError("请至少输入一个 Tag")
    return tags


def component_resolution_by_repository(value: Any) -> dict[str, dict[str, str]]:
    if not isinstance(value, list):
        return {}

    required_fields = ("repository_id", "requested_ref", "resolved_ref", "commit_id")
    result: dict[str, dict[str, str]] = {}
    for item in value:
        if not isinstance(item, dict):
            continue
        normalized = {key: str(item.get(key) or "").strip() for key in required_fields}
        if not all(normalized.values()):
            continue
        normalized.update(
            {
                "repository_name": str(item.get("repository_name") or "").strip(),
                "component": str(item.get("component") or "").strip(),
                "resolution": str(item.get("resolution") or "").strip(),
            }
        )
        result[normalized["repository_id"]] = normalized
    return result


def require_resident_tag(value: str) -> str:
    tag = value.strip()
    if not tag:
        raise ValueError("缺少 Tag 名称")
    if not RESIDENT_TAG_PATTERN.fullmatch(tag):
        raise ValueError("Tag 不属于 resident 自动构建范围")
    return tag


def truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "on"}
    return bool(value)


def public_context(context: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in context.items() if not key.startswith("_")}


def parse_version_info(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or ":" not in line:
            continue
        key, value = line.split(":", 1)
        fields[key.strip()] = value.strip()
    return fields


def require_existing_version(fields: dict[str, str]) -> str:
    version = fields.get("Version") or fields.get("version") or ""
    version = version.strip().strip('"')
    if not version:
        raise ValueError(f"{VERSION_INFO_PATH} 缺少 Version 字段，无法更新版本号")
    return version


def normalize_optional_version(value: str) -> str:
    version = value.strip().strip('"')
    if not version:
        return ""
    raw = strip_version_prefix(version)
    parts = raw.split(".")
    if not parts or not all(part.isdigit() for part in parts):
        raise ValueError(f"版本基线格式无法识别：{value}")
    return f"{version_prefix(version)}{raw}" if version_prefix(version) else raw


def version_prefix(value: str) -> str:
    first = value.strip().strip('"')[:1].upper()
    return first if first in {"V", "F", "T"} else ""


def strip_version_prefix(value: str) -> str:
    version = value.strip().strip('"')
    return version[1:] if version[:1].upper() in {"V", "F", "T"} else version


def normalize_version_number(value: str) -> str:
    version = strip_version_prefix(value)
    if not version:
        return ""
    parts = version.split(".")
    if not parts or not all(part.isdigit() for part in parts):
        raise ValueError(f"版本号格式无法识别：{value}")
    return version


def apply_version_prefix(value: str, prefix: str) -> str:
    normalized_prefix = normalize_version_prefix(prefix)
    return f"{normalized_prefix}{normalize_version_number(value)}"


def normalize_version_prefix(value: str) -> str:
    prefix = str(value or "").strip().upper()
    if prefix not in {"V", "F", "T"}:
        raise ValueError("版本类型只能是 V、F 或 T")
    return prefix


def require_feature_package_ref(value: str) -> str:
    ref = require_ref_name(value, "Feature 包来源")
    if not ref.startswith("feature/") or len(ref) <= len("feature/"):
        raise ValueError("Feature 包来源必须是 feature/* 分支")
    feature_description(ref)
    return ref


def feature_description(ref: str) -> str:
    tail = ref.split("/", 1)[1] if "/" in ref else ""
    description = tail.rsplit("_", 1)[-1].strip()
    if not description or description == tail:
        raise ValueError("Feature 分支必须包含最后一个 _ 后的功能描述")
    if not re.fullmatch(r"[A-Za-z0-9.-]+", description):
        raise ValueError("Feature 功能描述只能包含字母、数字、点和横线")
    return description


def feature_package_build_id(ref: str, now: datetime) -> str:
    return f"T{now.astimezone(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d%H%M%S')}_{feature_description(ref)}"


def allocate_feature_package_build_id(ref: str, now: datetime, runs: list[dict[str, Any]]) -> str:
    candidate = now.astimezone(ZoneInfo("Asia/Shanghai"))
    used = {str(item.get("version") or "") for item in runs}
    while feature_package_build_id(ref, candidate) in used:
        candidate += timedelta(seconds=1)
    return feature_package_build_id(ref, candidate)


def normalize_optional_baseline_ref(value: Any) -> str:
    raw = str(value or "").strip()
    return require_ref_name(raw, "基线分支") if raw else ""


def feature_package_version(
    source_version: str,
    tag_names: list[str],
    now: str,
    force_week_bump: bool = False,
) -> str:
    """Calculate a Feature package number without changing formal release policy.

    Feature packages use the existing four-part numbering convention. The normal
    path advances the build part; a forced weekly bump advances the week part but
    deliberately keeps the already-calculated build part. No special ``001``
    reset is introduced here.
    """
    version_number = normalize_version_number(source_version)
    parts = version_number.split(".")
    if len(parts) != 4:
        raise ValueError("Feature 包版本号必须是四段，例如 3.1.24.020")
    local_now = datetime.fromisoformat(now)
    current = [int(part) for part in parts]
    width = max(len(parts[3]), 3)
    week_versions = versions_from_tags_in_week(tag_names, local_now)
    if week_versions:
        current[2] = max(item[2] for item in week_versions)
        current[3] = max(item[3] for item in week_versions if item[2] == current[2]) + 1
    else:
        current[3] += 1
    if force_week_bump:
        current[2] += 1
    return format_four_part_version(current, width)


def versions_from_tags_in_week(tag_names: list[str], local_now: datetime) -> list[tuple[int, int, int, int]]:
    values: list[tuple[int, int, int, int]] = []
    target_week = week_key(local_now)
    for tag in tag_names:
        match = re.search(r"_([VvFfTt]?\d+(?:\.\d+)+)_(\d{12})$", tag)
        if not match:
            continue
        try:
            stamp = datetime.strptime(match.group(2), "%Y%m%d%H%M").replace(tzinfo=local_now.tzinfo)
        except ValueError:
            continue
        if week_key(stamp) != target_week:
            continue
        parts = normalize_version_number(match.group(1)).split(".")
        if len(parts) < 4 or not all(part.isdigit() for part in parts[:4]):
            continue
        values.append(tuple(int(part) for part in parts[:4]))
    return values


def week_key(value: datetime) -> str:
    iso = value.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def format_four_part_version(parts: list[int], fourth_width: int) -> str:
    return ".".join([str(parts[0]), str(parts[1]), str(parts[2]), str(parts[3]).zfill(fourth_width)])


def resolve_version_prefix(ref: str, task: dict[str, Any] | None = None) -> str:
    task = task or {}
    mode = str(task.get("version_prefix_mode") or "auto")
    if mode == "manual":
        return normalize_version_prefix(str(task.get("manual_version_prefix") or "V"))
    if ref == "release" or ref == "fix" or ref.startswith("bugfix/"):
        return "V"
    return "V"


def default_config_label_for_ref(ref: str) -> str:
    config_ref = str(ref or "").strip()
    if config_ref == "SIMBOT_R6_A":
        return "360"
    if config_ref == "SIMBOT_R6_B":
        return "360s"
    # config 分支可以包含 /，但 label 会用于残留路径和 package 文件名，
    # 因此派生 label 时统一转成文件系统安全的形式。
    return re.sub(r"[^A-Za-z0-9._-]+", "-", config_ref).strip("-._") or "config"


def safe_config_label(value: Any) -> str:
    label = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value or "").strip())
    return label.strip("-._") or "config"


def config_matrix_value(config_matrix: list[dict[str, Any]]) -> str:
    return ",".join(f"{item['config_ref']}:{safe_config_label(item['label'])}" for item in config_matrix)


def config_refs_value(config_matrix: list[dict[str, Any]]) -> str:
    return ",".join(item["config_ref"] for item in config_matrix)


def release_tag_message(
    message: str,
    cloud_category: str,
    config_matrix: list[dict[str, Any]] | None = None,
    config_ref: str = "",
) -> str:
    base = str(message or "resident release build").strip() or "resident release build"
    category = str(cloud_category or DEFAULT_SCHEDULE["cloud_category"]).strip("/")
    lines = [base, "", f"SIMOS_CLOUD_CATEGORY={category}"]
    matrix = config_matrix or []
    if matrix:
        lines.append(f"SIMOS_CONFIG_MATRIX={config_matrix_value(matrix)}")
        lines.append(f"SIMOS_CONFIG_REFS={config_refs_value(matrix)}")
        lines.append(f"SIMOS_CONFIG_REF={matrix[0]['config_ref']}")
    else:
        config_value = str(config_ref or "").strip()
        if config_value:
            lines.append(f"SIMOS_CONFIG_REF={config_value}")
    return "\n".join(lines)


def version_hint_from_ref(value: str) -> str:
    match = TAG_VERSION_HINT_RE.search(value.strip())
    if not match:
        return ""
    return normalize_optional_version(match.group(0))


def load_version_settings() -> dict[str, Any]:
    try:
        data = json.loads(VERSION_SETTINGS_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    raw_base_versions = data.get("base_versions")
    base_versions = {
        str(ref): version
        for ref, value in (raw_base_versions.items() if isinstance(raw_base_versions, dict) else [])
        if (version := normalize_optional_version(str(value)))
    }
    return {
        "base_version": normalize_optional_version(str(data.get("base_version", ""))),
        "base_versions": base_versions,
    }


def save_version_settings(settings: dict[str, Any]) -> None:
    current = load_version_settings()
    base_version = normalize_optional_version(str(settings.get("base_version", "")))
    if base_version:
        current["base_version"] = base_version
    supplied_base_versions = settings.get("base_versions")
    if isinstance(supplied_base_versions, dict):
        current_base_versions = dict(current.get("base_versions") or {})
        for ref, value in supplied_base_versions.items():
            version = normalize_optional_version(str(value))
            if version:
                current_base_versions[str(ref)] = version
        current["base_versions"] = current_base_versions
    VERSION_SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(current, ensure_ascii=False, indent=2)
    VERSION_SETTINGS_PATH.write_text(payload + chr(10), encoding="utf-8")


def bump_version(value: str) -> str:
    version = value.strip().strip('"')
    prefix = version_prefix(version)
    version = strip_version_prefix(version)
    parts = version.split(".")
    if not parts or not all(part.isdigit() for part in parts):
        raise ValueError(f"版本号格式无法自动递增：{value}")
    last_part_width = len(parts[-1])
    parts[-1] = str(int(parts[-1]) + 1).zfill(last_part_width)
    return f"{prefix}{'.'.join(parts)}"


def parse_release_tag(name: str) -> dict[str, str] | None:
    match = RELEASE_TAG_PARSE_RE.fullmatch(str(name or "").strip())
    if not match:
        return None
    version = normalize_optional_version(match.group("version"))
    stamp = match.group("stamp")
    try:
        created = datetime.strptime(stamp, "%Y%m%d%H%M").replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    except ValueError:
        return None
    return {
        "name": str(name).strip(),
        "version": version,
        "version_number": normalize_version_number(version),
        "stamp": stamp,
        "created_at": created.isoformat(),
        "source_slug": match.group("slug"),
    }


def require_hotfix_description(value: Any) -> str:
    description = str(value or "").strip()
    if not description:
        raise ValueError("Hotfix 描述不能为空")
    if not re.fullmatch(r"[A-Za-z0-9.-]+", description):
        raise ValueError("Hotfix 描述只能包含字母、数字、点和横线")
    return description


def hotfix_branch_name(base_version: str, description: str) -> str:
    version = normalize_optional_version(str(base_version or ""))
    if not version:
        raise ValueError("缺少 Hotfix 基线版本")
    return f"hotfix/{version}_{require_hotfix_description(description)}"


def require_hotfix_branch(value: Any) -> str:
    branch = require_ref_name(str(value or ""), "Hotfix 分支")
    match = HOTFIX_BRANCH_RE.fullmatch(branch)
    if not match:
        raise ValueError("Hotfix 分支必须形如 hotfix/<基线版本>_<描述>")
    normalize_optional_version(match.group(1))
    return branch


def hotfix_branch_base_version(branch: str) -> str:
    match = HOTFIX_BRANCH_RE.fullmatch(require_hotfix_branch(branch))
    assert match is not None
    return normalize_optional_version(match.group(1))


def ref_namespace_conflicts(ref: str, branch_names: set[str]) -> list[str]:
    """Return existing branches that prevent creating ``ref``.

    Git stores branch refs as paths, so a branch named ``hotfix`` blocks the
    creation of ``hotfix/...`` even though GitLab reports the *source* ref as
    invalid. Only branch refs are checked: tags live under a different ref
    namespace and may share the same name.
    """
    conflicts: list[str] = []
    parts = ref.split("/")
    for index in range(1, len(parts)):
        prefix = "/".join(parts[:index])
        if prefix in branch_names and prefix not in conflicts:
            conflicts.append(prefix)
    child_prefix = f"{ref}/"
    for name in sorted(branch_names):
        if name.startswith(child_prefix) and name not in conflicts:
            conflicts.append(name)
    return conflicts


def hotfix_next_version(base_version: str, used_versions: set[str]) -> str:
    prefix = version_prefix(base_version) or "V"
    candidate = normalize_version_number(base_version)
    for _ in range(1000):
        candidate = normalize_version_number(bump_version(candidate))
        if candidate not in used_versions:
            return f"{prefix}{candidate}"
    raise ValueError("无法计算可用的 Hotfix 版本号：连续 1000 个版本均已被占用")


def version_from_changed_components(
    previous_version: str,
    changed_components: list[str] | tuple[str, ...],
    next_version: str = "",
    previous_baseline_version: str = "",
    package_version: str = "",
) -> str:
    components = [component for component in changed_components if component in VERSION_COMPONENT_REVISIONS]
    normalized_package_version = package_version.strip().strip('"')
    if not components:
        return previous_version.strip().strip('"')
    if normalized_package_version and len(components) == 1 and explicit_fourth_part(normalized_package_version):
        return normalized_package_version
    if len(components) == 1:
        return bump_version(previous_version)
    normalized_baseline_version = previous_baseline_version.strip().strip('"')
    normalized_next_version = next_version.strip().strip('"')
    revision_components = components if not normalized_package_version else [component for component in components if component != "simos"]
    revision = sum(VERSION_COMPONENT_REVISIONS[component] for component in revision_components)
    base_source = normalized_package_version or normalized_baseline_version or normalized_next_version or previous_version
    return append_component_revision(version_revision_base(base_source), revision)


def append_component_revision(base_version: str, revision: int) -> str:
    return f"{base_version}{revision}"


def explicit_fourth_part(value: str) -> bool:
    parts = normalize_version_number(value).split(".")
    return len(parts) >= 4 and parts[3].isdigit() and int(parts[3]) > 0


def version_revision_base(value: str) -> str:
    version = value.strip().strip('"')
    prefix = version_prefix(version)
    version = strip_version_prefix(version)
    parts = version.split(".")
    if not parts or not all(part.isdigit() for part in parts):
        raise ValueError(f"版本号格式无法计算模块修订位：{value}")
    parts[-1] = "0"
    return f"{prefix}{'.'.join(parts)}"


def parse_pkg_info_version(text: str) -> str:
    for line in text.splitlines():
        if line.strip().startswith("version:"):
            return line.split(":", 1)[1].strip().strip('"')
    return ""


def version_component(repo: RepositoryConfig) -> str:
    for value in (repo.id, repo.name, repo.project.rsplit("/", 1)[-1]):
        component = clean_component(value)
        if component in VERSION_COMPONENTS:
            return component
    return clean_component(repo.id) or "simos"


def is_simos_repo(repo: RepositoryConfig) -> bool:
    return version_component(repo) == "simos"


def is_config_repo(repo: RepositoryConfig) -> bool:
    project = repo.project.strip("/").lower()
    return repo.id == "config" or project == "os/config"


def clean_component(value: str) -> str:
    chars: list[str] = []
    for ch in value:
        if "A" <= ch <= "Z" or "a" <= ch <= "z" or "0" <= ch <= "9":
            chars.append(ch.lower())
        else:
            chars.append("_")
    component = "".join(chars).strip("_")
    while "__" in component:
        component = component.replace("__", "_")
    return component


def ordered_components(component: str, fields: dict[str, str]) -> list[str]:
    components: list[str] = []

    def add(value: str) -> None:
        if value and value not in components:
            components.append(value)

    for value in VERSION_COMPONENTS:
        add(value)
    add(component)
    for key in fields:
        if key.endswith("_commitid"):
            add(key[: -len("_commitid")])
        elif key.endswith("_branch"):
            add(key[: -len("_branch")])
    return components


def render_version_info(
    fields: dict[str, str],
    component: str,
    branch: str,
    commit_id: str,
    current_time: str,
) -> tuple[str, str]:
    previous_version = require_existing_version(fields)
    next_version = bump_version(previous_version)
    next_fields = dict(fields)
    next_fields[f"{component}_commitid"] = commit_id
    next_fields[f"{component}_branch"] = branch

    lines = [
        f"Version:{next_version}",
        'NextVersion:""',
        f"PreVersion:{previous_version}",
        "",
    ]
    for item in ordered_components(component, next_fields):
        lines.append(f"{item}_commitid:{next_fields.get(f'{item}_commitid', '')}")
    lines.append("")
    for item in ordered_components(component, next_fields):
        lines.append(f"{item}_branch:{next_fields.get(f'{item}_branch', '')}")
    lines.extend(["", f"Date:{current_time}"])
    return next_version, "\n".join(lines) + "\n"


def render_version_info_full(
    fields: dict[str, str],
    component_refs: dict[str, dict[str, str]],
    current_time: str,
    changed_components: list[str] | tuple[str, ...] | None = None,
    package_version: str = "",
    requested_version_prefix: str = "",
    forced_version: str = "",
) -> tuple[str, str]:
    previous_version = require_existing_version(fields)
    if forced_version:
        next_version_number = normalize_version_number(forced_version)
    else:
        next_version_number = normalize_version_number(
            version_from_changed_components(
                previous_version,
                changed_components or tuple(component_refs),
                fields.get("NextVersion", ""),
                fields.get("PreVersion", ""),
                package_version,
            )
        )
    next_prefix = normalize_version_prefix(requested_version_prefix or version_prefix(previous_version) or "V")
    next_version = apply_version_prefix(next_version_number, next_prefix)
    previous_version_for_file = apply_version_prefix(previous_version, next_prefix)
    next_fields = dict(fields)
    for component, item in component_refs.items():
        next_fields[f"{component}_commitid"] = item["commit_id"]
        next_fields[f"{component}_branch"] = item["ref"]

    lines = [
        f"Version:{next_version}",
        'NextVersion:""',
        f"PreVersion:{previous_version_for_file}",
        "",
    ]
    components = ordered_components("simos", next_fields)
    for item in components:
        lines.append(f"{item}_commitid:{next_fields.get(f'{item}_commitid', '')}")
    lines.append("")
    for item in components:
        lines.append(f"{item}_branch:{next_fields.get(f'{item}_branch', '')}")
    lines.extend(["", f"Date:{current_time}"])
    return next_version, "\n".join(lines) + "\n"


def render_pkg_info(version: str, previous_text: str = "") -> str:
    parts = version.split(".")
    pkg_version = ".".join(parts[:3] + ["0"]) if len(parts) >= 3 else version
    if not previous_text:
        return f"version:{pkg_version}\n"
    lines = previous_text.splitlines()
    replaced = False
    for index, line in enumerate(lines):
        if line.strip().startswith("version:"):
            prefix = line[: len(line) - len(line.lstrip())]
            lines[index] = f"{prefix}version:{pkg_version}"
            replaced = True
            break
    if not replaced:
        lines.append(f"version:{pkg_version}")
    return "\n".join(lines) + "\n"


def render_software_yaml(version: str, component_refs: dict[str, dict[str, str]], current_time: str) -> str:
    lines = [
        f'version: "{version}"',
        "components:",
        f'  main: "{version}"',
    ]
    for component, item in component_refs.items():
        if component != "simos":
            lines.append(f'  {component}: "{item["ref"]}"')
    lines.append("commits:")
    main_commit = component_refs.get("simos", {}).get("commit_id", "")
    lines.append(f'  main: "{main_commit}"')
    for component, item in component_refs.items():
        if component != "simos":
            lines.append(f'  {component}: "{item["commit_id"]}"')
    lines.append(f'date: "{current_time}"')
    return "\n".join(lines) + "\n"


def submodule_update_paths(component_refs: dict[str, dict[str, str]]) -> dict[str, str]:
    return {
        component: str(item.get("submodule_path") or f"src/{component}")
        for component, item in component_refs.items()
        if component != "simos"
    }


def validate_submodule_configs(repositories: list[RepositoryConfig]) -> None:
    paths: dict[str, str] = {}
    for repository in repositories:
        if is_simos_repo(repository) or is_config_repo(repository):
            continue
        path = configured_submodule_path(repository)
        if not path.startswith("src/") or ".." in path:
            raise ValueError(f"仓库 {repository.id} 的子模块路径必须是 src/... 且不能包含 ..")
        if path in paths:
            raise ValueError(f"子模块路径重复：{path}（仓库 {paths[path]} 与 {repository.id}）")
        paths[path] = repository.id


def configured_submodule_path(repository: RepositoryConfig) -> str:
    return str(repository.submodule_path or f"src/{repository.id}").strip().strip("/")


def git_project_from_remote_url(remote_url: str) -> str:
    """Return `group/project` from either GitLab HTTPS or SSH remote URLs."""
    remote_url = str(remote_url or "").strip()
    parsed = urlparse(remote_url)
    if parsed.scheme:
        path = parsed.path
    elif re.match(r"^[^/@:]+@[^:]+:", remote_url):
        path = remote_url.partition(":")[2]
    else:
        path = remote_url
    return path.strip().strip("/").removesuffix(".git")


def simos_submodule_paths(gitmodules_text: str) -> dict[str, str]:
    """Parse authoritative project-to-path mappings from a SimOS .gitmodules file."""
    result: dict[str, str] = {}
    current: dict[str, str] = {}

    def save_current() -> None:
        path = current.get("path", "").strip().strip("/")
        project = git_project_from_remote_url(current.get("url", ""))
        if path and project:
            if not path.startswith("src/") or ".." in path:
                raise ValueError(f"SimOS .gitmodules 中的子模块路径非法：{path}")
            if project in result and result[project] != path:
                raise ValueError(f"SimOS .gitmodules 中的项目路径重复：{project}")
            result[project] = path

    for raw_line in gitmodules_text.splitlines():
        line = raw_line.strip()
        if re.fullmatch(r'\[submodule\s+"[^"]+"\]', line):
            save_current()
            current = {}
            continue
        match = re.fullmatch(r"(path|url)\s*=\s*(.+)", line)
        if match:
            current[match.group(1)] = match.group(2).strip()
    save_current()
    return result


def feature_submodule_paths(simos_client: Any, source_ref: str, repositories: list[RepositoryConfig]) -> dict[str, str]:
    paths_by_project = simos_submodule_paths(simos_client.get_file_text(".gitmodules", source_ref))
    result: dict[str, str] = {}
    for repository in repositories:
        if is_simos_repo(repository):
            continue
        path = paths_by_project.get(repository.project.strip("/"))
        if not path:
            if is_config_repo(repository):
                # Config is intentionally checked out by the formal SimOS CI
                # entrypoints, not by `git submodule update`.  It may therefore
                # be absent from older SimOS commits; keep the normal
                # src/config location so prepare can clone the signed
                # component directly.
                result[repository.id] = configured_submodule_path(repository)
                continue
            raise ValueError(
                f"{repository.id} 不在 SimOS 来源提交 {source_ref} 的 .gitmodules 中，"
                "无法冻结其子模块路径；请将该 gitlink 合入 SimOS Feature 分支，"
                "或取消选择该组件"
            )
        result[repository.id] = path
    return result


def software_yaml_version(client: Any, ref: str) -> str:
    return software_yaml_version_from_text(software_yaml_text(client, ref))


def software_yaml_text(client: Any, ref: str) -> str:
    try:
        return client.get_file_text(SOFTWARE_YAML_PATH, ref)
    except GitLabError as exc:
        raise ValueError(f"远端 {SOFTWARE_YAML_PATH} 不存在，无法读取版本号") from exc


def software_yaml_version_from_text(text: str) -> str:
    match = re.search(r"(?m)^\s*version\s*:\s*[\"']?([^\"'\s#]+)", text)
    if not match:
        raise ValueError(f"远端 {SOFTWARE_YAML_PATH} 缺少 version 字段")
    version = normalize_version_number(match.group(1))
    if len(version.split(".")) != 4:
        raise ValueError(f"远端 {SOFTWARE_YAML_PATH} 的 version 必须是四段版本号")
    return version


def software_yaml_component_commits(text: str) -> dict[str, str]:
    commits: dict[str, str] = {}
    in_commits = False
    for line in text.splitlines():
        if re.fullmatch(r"\s*commits\s*:\s*(?:#.*)?", line):
            in_commits = True
            continue
        if in_commits:
            if line and not line[0].isspace():
                break
            match = re.fullmatch(r"\s{2,}([A-Za-z0-9_-]+)\s*:\s*[\"']?([^\"'\s#]+)[\"']?\s*(?:#.*)?", line)
            if match:
                commits[match.group(1)] = match.group(2)
    return commits


def changed_components_from_software_baseline(resolutions: list[dict[str, str]], baseline_commits: dict[str, str]) -> list[str]:
    changed: list[str] = []
    for item in resolutions:
        component = str(item.get("component") or "").strip()
        commit_id = str(item.get("commit_id") or "").strip()
        if not component or not commit_id or component == "simos":
            continue
        if baseline_commits.get(component) != commit_id and component not in changed:
            changed.append(component)
    return changed


def dynamic_version_from_changed_components(
    previous_version: str, changed_components: list[str], revision_bits: dict[str, int] | None = None
) -> str:
    normalized = normalize_version_number(previous_version)
    parts = normalized.split(".")
    if len(parts) != 4:
        raise ValueError("远端 software.yaml 的 version 必须是四段版本号")
    components = list(dict.fromkeys(changed_components))
    if not components:
        return normalized
    values = [int(part) for part in parts]
    revisions = dynamic_component_revisions(components, revision_bits)
    if len(components) == 1:
        values[3] += revisions[components[0]]
    else:
        values[3] = sum(revisions[component] for component in components)
    return format_four_part_version(values, max(len(parts[3]), 3))


def repository_revision_bits(repositories: list[RepositoryConfig]) -> dict[str, int]:
    return {version_component(repository): repository.revision_bit for repository in repositories if repository.revision_bit > 0}


def dynamic_component_revisions(components: list[str], revision_bits: dict[str, int] | None = None) -> dict[str, int]:
    """Return legacy revision bits plus deterministic bits for newly enabled repositories."""
    revisions = dict(revision_bits or {})
    revisions.update({component: VERSION_COMPONENT_REVISIONS[component] for component in components if component in VERSION_COMPONENT_REVISIONS})
    next_bit = max([*VERSION_COMPONENT_REVISIONS.values(), *revisions.values()], default=1) * 2
    for component in sorted(component for component in components if component not in revisions):
        revisions[component] = next_bit
        next_bit *= 2
    return revisions


def bump_week_version(version: str) -> str:
    normalized = normalize_version_number(version)
    parts = normalized.split(".")
    if len(parts) != 4:
        raise ValueError("版本号必须是四段版本号")
    values = [int(part) for part in parts]
    values[2] += 1
    return format_four_part_version(values, max(len(parts[3]), 3))


def component_commit_changed(component: str, current_commit_id: str, version_plan: dict[str, Any]) -> bool:
    recorded = version_plan.get("version_info_fields", {}).get(f"{component}_commitid", "")
    if recorded == current_commit_id:
        return False
    if component == "simos" and recorded in (version_plan.get("source_parent_ids") or []):
        return False
    return True


def is_merge_request_merged(merge_request: dict[str, Any] | None) -> bool:
    return bool(merge_request and str(merge_request.get("state", "")).lower() == "merged")


def is_merge_request_closed(merge_request: dict[str, Any] | None) -> bool:
    return bool(merge_request and str(merge_request.get("state", "")).lower() in {"closed", "canceled", "cancelled"})


def require_schedule_id(value: str) -> str:
    schedule_id = value.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{1,62}", schedule_id):
        raise ValueError("自动任务 ID 只能包含字母、数字、下划线和中划线，长度 2-63")
    return schedule_id


def normalize_schedule(payload: dict[str, Any]) -> dict[str, Any]:
    return normalize_release_task(payload)


def default_config_matrix() -> list[dict[str, Any]]:
    return [dict(item) for item in DEFAULT_SCHEDULE["config_matrix"]]


def normalize_config_matrix_items(items: Any) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        return []
    normalized: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, str):
            config_ref = item.strip()
            label = default_config_label_for_ref(config_ref)
            enabled = True
        elif isinstance(item, dict):
            config_ref = str(item.get("config_ref") or item.get("ref") or item.get("id") or "").strip()
            label = str(item.get("label") or item.get("target") or "").strip()
            enabled = truthy(item.get("enabled", True))
        else:
            continue
        if not config_ref:
            continue
        config_ref = require_ref_name(config_ref, "config 分支")
        label = label or default_config_label_for_ref(config_ref)
        if not safe_ref_name(label):
            raise ValueError("config label 只能包含字母、数字、点、下划线、横线和斜线，且不能以 / 开头或结尾")
        normalized.append({"config_ref": config_ref, "label": label, "enabled": enabled})
    return normalized


def resolve_config_matrix(task: dict[str, Any]) -> list[dict[str, str]]:
    if not truthy(task.get("config_matrix_enabled", DEFAULT_SCHEDULE["config_matrix_enabled"])):
        config_ref = str(task.get("config_ref") or "").strip()
        return [{"config_ref": require_ref_name(config_ref, "config 分支"), "label": default_config_label_for_ref(config_ref)}] if config_ref else []
    matrix = normalize_config_matrix_items(task.get("config_matrix"))
    if not matrix:
        legacy_ref = str(task.get("config_ref") or "").strip()
        if legacy_ref:
            matrix = normalize_config_matrix_items([legacy_ref])
        else:
            matrix = normalize_config_matrix_items(default_config_matrix())
    return [{"config_ref": item["config_ref"], "label": item["label"]} for item in matrix if item.get("enabled", True)]


def normalize_release_task(payload: dict[str, Any]) -> dict[str, Any]:
    task = {**DEFAULT_SCHEDULE, **payload}
    task["id"] = require_schedule_id(str(task.get("id") or DEFAULT_SCHEDULE["id"]))
    task["enabled"] = truthy(task.get("enabled", True))
    task["name"] = str(task.get("name") or task["id"]).strip()
    task["timezone"] = str(task.get("timezone") or "Asia/Shanghai").strip()
    ZoneInfo(task["timezone"])
    daily_time = str(task.get("daily_time") or time_from_cron(str(task.get("cron") or DEFAULT_SCHEDULE["cron"]))).strip()
    task["daily_time"] = normalize_daily_time(daily_time)
    task["cron"] = cron_from_daily_time(task["daily_time"])
    strategy = str(task.get("source_ref_strategy") or task.get("ref_strategy") or "fixed_ref").strip()
    if strategy == "editable":
        strategy = "fixed_ref"
    if strategy not in {"fixed_ref", "latest_fix_rc", "manual_ref"}:
        raise ValueError("source_ref_strategy 只能是 fixed_ref、latest_fix_rc 或 manual_ref")
    task["source_ref_strategy"] = strategy
    task["ref_strategy"] = "latest_fix_rc" if strategy == "latest_fix_rc" else "editable"
    task["default_ref"] = str(task.get("default_ref") or "fix").strip()
    fallback_ref = str(task.get("feature_fallback_ref") or "release").strip()
    task["feature_fallback_ref"] = require_ref_name(fallback_ref, "Feature 缺失时回退分支")
    config_ref = str(task.get("config_ref") or "").strip()
    task["config_ref"] = require_ref_name(config_ref, "config 分支") if config_ref else ""
    task["config_matrix_enabled"] = truthy(task.get("config_matrix_enabled", DEFAULT_SCHEDULE["config_matrix_enabled"]))
    if "config_matrix" not in payload and config_ref:
        task["config_matrix"] = normalize_config_matrix_items([config_ref])
    else:
        task["config_matrix"] = normalize_config_matrix_items(task.get("config_matrix")) or default_config_matrix()
    task.pop("dependency_ref", None)
    task["version_source"] = str(task.get("version_source") or "simos_version_info").strip()
    if task["version_source"] not in {"simos_version_info", "manual"}:
        raise ValueError("version_source 只能是 simos_version_info 或 manual")
    task["manual_version_number"] = normalize_version_number(str(task.get("manual_version_number") or task.get("manual_version") or ""))
    task["manual_version"] = task["manual_version_number"]
    task["version_prefix_mode"] = str(task.get("version_prefix_mode") or "auto").strip()
    if task["version_prefix_mode"] not in {"auto", "manual"}:
        raise ValueError("version_prefix_mode 只能是 auto 或 manual")
    task["manual_version_prefix"] = normalize_version_prefix(str(task.get("manual_version_prefix") or "V"))
    task["force_week_bump"] = truthy(task.get("force_week_bump", False))
    task["cloud_category"] = relative_path(str(task.get("cloud_category") or DEFAULT_SCHEDULE["cloud_category"]))
    task["cloud_path_template"] = path_template(task.get("cloud_path_template") or "{date}_{version}/" + task["cloud_category"])
    task["ota_target_envs"] = normalize_ota_target_envs(task.get("ota_target_envs", task.get("ota_target_env")))
    task.pop("ota_target_env", None)
    task["build_sim_package"] = truthy(task.get("build_sim_package", False))
    task["sim_test_target"] = normalize_sim_test_target(task.get("sim_test_target"))
    task["sim_test_note"] = normalize_sim_test_note(task.get("sim_test_note"))
    task["execution_type"] = "full_release"
    return task


def sim_package_enabled() -> bool:
    return truthy(os.environ.get("GITOPS_SIM_PACKAGE_ENABLED", "true"))


def sim_test_default_timeout_hours() -> float:
    return normalize_sim_timeout_hours(os.environ.get("GITOPS_SIM_TEST_TIMEOUT_HOURS"))


def normalize_sim_timeout_hours(value: Any) -> float:
    default = 24.0
    raw = value
    if raw in (None, ""):
        raw = os.environ.get("GITOPS_SIM_TEST_TIMEOUT_HOURS", default)
    try:
        hours = float(raw)
    except (TypeError, ValueError):
        hours = default
    if hours < 0.1:
        hours = 0.1
    if hours > 720:
        hours = 720
    return round(hours, 2)


def sim_callback_token() -> str:
    return os.environ.get("SIMOS_SIM_NOTIFY_CALLBACK_TOKEN", os.environ.get("GITOPS_SIM_TEST_CALLBACK_TOKEN", "")).strip()


def validate_sim_callback_token(provided: str) -> bool:
    expected = sim_callback_token()
    if not expected:
        return False
    return bool(provided) and hmac.compare_digest(provided, expected)


def sim_callback_url() -> str:
    return os.environ.get("GITOPS_SIM_RESULT_URL", os.environ.get("SIMOS_SIM_NOTIFY_CALLBACK_URL", "")).strip()


def sim_status_poll_seconds() -> int:
    try:
        return max(10, int(os.environ.get("GITOPS_SIM_STATUS_POLL_SECONDS", "60")))
    except ValueError:
        return 60


def sim_status_ssl_verify() -> bool:
    return truthy(os.environ.get("GITOPS_SIM_TEST_SSL_VERIFY", "true"))


def normalize_sim_test_target(value: Any) -> str:
    target = str(value or "both").strip().lower()
    if target not in SIM_TEST_TARGETS:
        raise ValueError("测试目标只能是 sim、vehicle 或 both")
    return target


def normalize_sim_test_note(value: Any) -> str:
    note = str(value or "").strip()
    if len(note) > 200:
        raise ValueError("任务备注不能超过 200 字")
    return note


def require_sim_test_id(value: str) -> str:
    task_id = str(value or "").strip()
    if not re.fullmatch(r"SIMTEST-[0-9]{14}-[0-9a-f]{6}", task_id):
        raise ValueError("自动化任务 ID 格式非法")
    return task_id


def new_sim_test_id() -> str:
    stamp = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d%H%M%S")
    return f"SIMTEST-{stamp}-{secrets.token_hex(3)}"


def copy_json_value(value: Any) -> Any:
    if value is None:
        return None
    return json.loads(json.dumps(value, ensure_ascii=False))


def config_matrix_from_tag_message(message: str) -> list[dict[str, str]]:
    """从 Tag message 提取单/双配置矩阵；未声明时返回空，由 CI 使用固定 config。"""
    fields = {}
    for raw_line in str(message or "").splitlines():
        line = raw_line.strip()
        match = re.match(r"^(SIMOS_CONFIG_MATRIX|SIMOS_CONFIG_REFS|SIMOS_CONFIG_REF)\s*[:=]\s*(.+)$", line)
        if not match:
            continue
        fields.setdefault(match.group(1), match.group(2).strip())
    for key in ("SIMOS_CONFIG_MATRIX", "SIMOS_CONFIG_REFS", "SIMOS_CONFIG_REF"):
        value = fields.get(key, "")
        if not value:
            continue
        if value.lower() in {"none", "off", "disabled", "false"}:
            return []
        if key != "SIMOS_CONFIG_MATRIX":
            refs = [item.strip() for item in value.split(",") if item.strip()]
            return [{"config_ref": ref, "label": default_config_label_for_ref(ref)} for ref in refs]
        matrix: list[dict[str, str]] = []
        for entry in value.split(","):
            entry = entry.strip()
            if not entry:
                continue
            config_ref, label = entry.split(":", 1) if ":" in entry else (entry, entry)
            if config_ref:
                matrix.append({"config_ref": config_ref, "label": label})
        return matrix
    return []


def sim_tag_supports_package(message: str) -> bool:
    """Tag message 显式声明多个 config 时不允许仿真包；未声明时使用 Tag 固定的 config。"""
    text = str(message or "")
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = re.match(r"^(SIMOS_CONFIG_MATRIX|SIMOS_CONFIG_REFS|SIMOS_CONFIG_REF)\s*[:=]\s*(.+)$", line)
        if not match:
            continue
        value = match.group(2).strip()
        if value.lower() in {"none", "off", "disabled", "false"}:
            continue
        refs = [item.strip() for item in value.split(",") if item.strip()]
        if len(refs) > 1:
            return False
    return True


def validate_release_task_sim(task: dict[str, Any]) -> None:
    if not truthy(task.get("build_sim_package", False)):
        return
    if truthy(task.get("config_matrix_enabled", DEFAULT_SCHEDULE["config_matrix_enabled"])):
        raise ValueError("双配置发版不支持 x86 仿真包；请关闭双配置矩阵并选择单配置分支")
    matrix = resolve_config_matrix(task)
    if len(matrix) != 1:
        raise ValueError("x86 仿真包需要且只能需要一个 config 分支")


def new_sim_test_task_record(
    task_id: str,
    tag: str,
    version: str,
    test_target: str,
    note: str,
    trigger: str,
    release_run_id: str,
    now: datetime,
) -> dict[str, Any]:
    stamp = now.isoformat()
    return {
        "id": task_id,
        "tag": tag,
        "version": version,
        "test_target": normalize_sim_test_target(test_target),
        "note": normalize_sim_test_note(note),
        "trigger": str(trigger or "panel"),
        "release_run_id": str(release_run_id or ""),
        "pipeline_id": "",
        "pipeline_url": "",
        "packages": {"x86": None, "arm": None},
        "notify": {"status": "", "targets": []},
        "test_status": "queued",
        "report": {"local_path": "", "cloud_dir": "", "url": "", "summary": ""},
        "timeout_hours": sim_test_default_timeout_hours(),
        "deadline_at": "",
        "payload": None,
        "events": [{"status": "queued", "at": stamp, "source": "webapp"}],
        "created_at": stamp,
        "updated_at": stamp,
        "finished_at": "",
        "error": "",
    }


def normalize_sim_test_task(task: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(task)
    normalized["id"] = str(normalized.get("id") or "")
    normalized["tag"] = str(normalized.get("tag") or "")
    try:
        hinted_version = version_hint_from_ref(normalized["tag"])
    except ValueError:
        hinted_version = ""
    normalized["version"] = str(normalized.get("version") or hinted_version)
    try:
        normalized["test_target"] = normalize_sim_test_target(normalized.get("test_target"))
    except ValueError:
        normalized["test_target"] = "both"
    try:
        normalized["note"] = normalize_sim_test_note(normalized.get("note"))
    except ValueError:
        normalized["note"] = str(normalized.get("note") or "")[:200]
    normalized["trigger"] = str(normalized.get("trigger") or "panel")
    normalized["release_run_id"] = str(normalized.get("release_run_id") or "")
    normalized["pipeline_id"] = str(normalized.get("pipeline_id") or "")
    normalized["pipeline_url"] = str(normalized.get("pipeline_url") or "")
    packages = normalized.get("packages") if isinstance(normalized.get("packages"), dict) else {}
    normalized["packages"] = {"x86": packages.get("x86"), "arm": packages.get("arm")}
    notify = normalized.get("notify") if isinstance(normalized.get("notify"), dict) else {}
    normalized["notify"] = {
        "status": str(notify.get("status") or ""),
        "targets": list(notify.get("targets") or []),
    }
    status = str(normalized.get("test_status") or "queued")
    normalized["test_status"] = status if status in SIM_TEST_STATUSES else "queued"
    report = normalized.get("report") if isinstance(normalized.get("report"), dict) else {}
    normalized["report"] = {
        "local_path": str(report.get("local_path") or ""),
        "cloud_dir": str(report.get("cloud_dir") or ""),
        "url": str(report.get("url") or ""),
        "summary": str(report.get("summary") or ""),
    }
    normalized["timeout_hours"] = normalize_sim_timeout_hours(normalized.get("timeout_hours"))
    normalized["deadline_at"] = str(normalized.get("deadline_at") or "")
    normalized["payload"] = normalized.get("payload") if isinstance(normalized.get("payload"), dict) else None
    normalized["events"] = list(normalized.get("events") or [])
    normalized["created_at"] = str(normalized.get("created_at") or "")
    normalized["updated_at"] = str(normalized.get("updated_at") or normalized["created_at"])
    normalized["finished_at"] = str(normalized.get("finished_at") or "")
    normalized["error"] = str(normalized.get("error") or "")
    normalized["retried_from"] = str(normalized.get("retried_from") or "")
    normalized["status_queried_at"] = str(normalized.get("status_queried_at") or "")
    normalized["platform_detail"] = normalized.get("platform_detail") if isinstance(normalized.get("platform_detail"), dict) else None
    return normalized


def load_sim_test_tasks() -> list[dict[str, Any]]:
    with SIM_TEST_TASKS_LOCK:
        try:
            raw = json.loads(SIM_TEST_TASKS_PATH.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return []
        if isinstance(raw, dict):
            items = raw.get("tasks", [])
        elif isinstance(raw, list):
            items = raw
        else:
            items = []
        return [normalize_sim_test_task(item) for item in items if isinstance(item, dict)]


def save_sim_test_tasks(tasks: list[dict[str, Any]]) -> None:
    with SIM_TEST_TASKS_LOCK:
        SIM_TEST_TASKS_PATH.parent.mkdir(parents=True, exist_ok=True)
        normalized = [normalize_sim_test_task(item) for item in tasks][-500:]
        temporary = SIM_TEST_TASKS_PATH.with_suffix(".tmp")
        temporary.write_text(json.dumps(normalized, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(SIM_TEST_TASKS_PATH)


def save_sim_test_task(task: dict[str, Any]) -> None:
    with SIM_TEST_TASKS_LOCK:
        tasks = [item for item in load_sim_test_tasks() if item.get("id") != task.get("id")]
        save_sim_test_tasks(tasks + [normalize_sim_test_task(task)])


def update_sim_task_pipeline(task: dict[str, Any], pipeline: dict[str, Any], now: datetime) -> dict[str, Any]:
    pipeline = pipeline if isinstance(pipeline, dict) else {}
    return {
        **task,
        "pipeline_id": str(pipeline.get("id") or pipeline.get("pipeline_id") or task.get("pipeline_id") or ""),
        "pipeline_url": str(pipeline.get("web_url") or pipeline.get("pipeline_url") or task.get("pipeline_url") or ""),
        "updated_at": now.isoformat(),
    }


def append_sim_task_event(task: dict[str, Any], status: str, at: str, source: str) -> list[dict[str, str]]:
    events = list(task.get("events") or [])
    if events and events[-1].get("status") == status and events[-1].get("source") == source:
        return events
    events.append({"status": str(status), "at": str(at), "source": str(source)})
    return events[-100:]


SIM_STATUS_RANK = {
    "queued": 0,
    "building": 1,
    "packaged": 2,
    "notify_failed": 2,
    "notified": 3,
    "running": 4,
    "passed": 5,
    "failed": 5,
    "timeout": 5,
}


def set_sim_task_status(task: dict[str, Any], status: str, now: datetime, source: str, error: str = "") -> dict[str, Any]:
    status = str(status or "").strip()
    if status not in SIM_TEST_STATUSES:
        return task
    current = str(task.get("test_status") or "queued")
    if current in {"passed", "failed", "timeout"} and current != status:
        return task
    if SIM_STATUS_RANK.get(status, 0) < SIM_STATUS_RANK.get(current, 0):
        return task
    updated = {
        **task,
        "test_status": status,
        "updated_at": now.isoformat(),
    }
    if error:
        updated["error"] = error
    elif status in {"passed", "failed", "notified"}:
        updated["error"] = ""
    if status in {"passed", "failed", "timeout"}:
        updated["finished_at"] = now.isoformat()
    if status in {"notified", "running"} and not updated.get("deadline_at"):
        updated["deadline_at"] = (now + timedelta(hours=normalize_sim_timeout_hours(updated.get("timeout_hours")))).isoformat()
    if current != status:
        updated["events"] = append_sim_task_event(updated, status, now.isoformat(), source)
    return updated


def apply_sim_status_payload(task: dict[str, Any], data: dict[str, Any], now: datetime, source: str) -> dict[str, Any]:
    status = str(data.get("status") or "").lower()
    if status not in {"running", "passed", "failed"}:
        return task
    report = dict(task.get("report") or {})
    if data.get("report_url"):
        report["url"] = str(data["report_url"])
    if data.get("summary"):
        report["summary"] = str(data["summary"])
    updated = set_sim_task_status(task, status, now, source)
    updated["report"] = report
    if status in {"passed", "failed"}:
        updated["finished_at"] = str(data.get("finished_at") or now.isoformat())
    if status == "running":
        updated["deadline_at"] = (now + timedelta(hours=normalize_sim_timeout_hours(updated.get("timeout_hours")))).isoformat()
    return updated


SIM_PLATFORM_STATUS_MAP = {
    "pending": "notified",
    "queued": "notified",
    "created": "notified",
    "waiting": "notified",
    "notified": "notified",
    "running": "running",
    "testing": "running",
    "in_progress": "running",
    "in-progress": "running",
    "processing": "running",
    "passed": "passed",
    "pass": "passed",
    "success": "passed",
    "succeeded": "passed",
    "ok": "passed",
    "complete": "passed",
    "completed": "passed",
    "failed": "failed",
    "fail": "failed",
    "failure": "failed",
    "error": "failed",
    "canceled": "failed",
    "cancelled": "failed",
    "timeout": "timeout",
    "timed_out": "timeout",
}


def map_sim_platform_status(value: Any) -> str:
    return SIM_PLATFORM_STATUS_MAP.get(str(value or "").strip().lower(), "")


def extract_sim_platform_detail(data: Any) -> dict[str, Any]:
    """Unwrap common gateway envelopes (data/result/detail/task) into the task object."""

    def has_status(item: dict[str, Any]) -> bool:
        for key in ("status", "task_status", "test_status", "testStatus", "state", "testState", "taskStatus"):
            if key in item and str(item.get(key) or "").strip().lower() in SIM_PLATFORM_STATUS_MAP:
                return True
        return False

    current = data
    for _ in range(3):
        if not isinstance(current, dict):
            return {}
        nested: dict[str, Any] | None = None
        for key in ("data", "result", "detail", "task"):
            value = current.get(key)
            if isinstance(value, dict):
                nested = value
                break
            if isinstance(value, list):
                candidates = [item for item in value if isinstance(item, dict)]
                if candidates:
                    nested = candidates[0]
                    break
        # Prefer the nested task object when it carries a recognizable status;
        # this avoids mistaking a gateway envelope such as {"status":"success","data":{...}}.
        if nested is not None and (has_status(nested) or not has_status(current)):
            current = nested
            continue
        break
    return current if isinstance(current, dict) else {}


def sim_platform_field(item: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = item.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def sim_registry_url(repo: RepositoryConfig | None, package_name: str, tag: str, file_name: str) -> str:
    if repo is None:
        return ""
    project = repo.project.strip("/")
    return f"{repo.base_url.rstrip('/')}/api/v4/projects/{quote(project, safe='')}/packages/generic/{package_name}/{tag}/{file_name}"


def merge_sim_test_artifacts(task: dict[str, Any], repo: RepositoryConfig | None = None) -> dict[str, Any]:
    updated = copy_json_value(task)
    tag = str(updated.get("tag") or "")
    task_id = str(updated.get("id") or "")
    if not tag or not task_id:
        return updated
    root = RESIDENT_ARTIFACT_ROOT / tag
    notify_dir = root / "sim-test" / task_id
    payload_path = notify_dir / "notify-payload.json"
    result_path = notify_dir / "notify-result.json"
    try:
        payload = json.loads(payload_path.read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            updated["payload"] = payload
            payload_packages = payload.get("packages") if isinstance(payload.get("packages"), dict) else {}
            packages = dict(updated.get("packages") or {})
            if not packages.get("x86") and payload_packages.get("x86"):
                packages["x86"] = payload_packages["x86"]
            if not packages.get("arm") and payload_packages.get("arm"):
                packages["arm"] = payload_packages["arm"]
            updated["packages"] = packages
    except (OSError, json.JSONDecodeError):
        pass
    try:
        result = json.loads(result_path.read_text(encoding="utf-8"))
        if isinstance(result, dict):
            updated["notify"] = {
                "status": str(result.get("status") or ""),
                "targets": list(result.get("targets") or []),
            }
    except (OSError, json.JSONDecodeError):
        pass

    packages = dict(updated.get("packages") or {"x86": None, "arm": None})
    sim_manifest_path = root / "sim-x86" / "manifest.json"
    try:
        sim_manifest = json.loads(sim_manifest_path.read_text(encoding="utf-8"))
        package_name = f"simos_x86_sim_{tag}.tar.gz"
        item = next((entry for entry in sim_manifest.get("files", []) if entry.get("file") == package_name), None)
        if item:
            packages["x86"] = {
                "name": package_name,
                "size": item.get("size", 0),
                "md5": item.get("md5", ""),
                "sha256": item.get("sha256", ""),
                "registry_url": sim_registry_url(repo, "simos-sim-x86", tag, package_name),
                "cloud_dir": str(sim_manifest.get("cloud_dir") or ""),
            }
    except (OSError, json.JSONDecodeError):
        pass

    if not packages.get("arm") or not isinstance(packages.get("arm"), dict):
        resident_manifest_path = root / "resident" / "manifest.json"
        deb_manifest_path = root / "deb" / "deb-package-manifest.json"
        try:
            resident_manifest = json.loads(resident_manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            resident_manifest = {}
        try:
            deb_manifest = json.loads(deb_manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            deb_manifest = {}
        resident_cloud_dir = str(resident_manifest.get("cloud_dir") or "")
        deb_cloud_dir = str(deb_manifest.get("cloud_dir") or "")
        resident_variants = []
        for variant in resident_manifest.get("config_variants") or []:
            label = str(variant.get("label") or "").strip()
            if not label:
                continue
            registry_file = str((variant.get("registry_files") or {}).get("resident") or f"{label}-resident.tar.gz")
            resident_variants.append({
                "label": label,
                "name": registry_file,
                "registry_url": sim_registry_url(repo, "simos-resident", tag, registry_file),
                "cloud_dir": f"{resident_cloud_dir}/{label}" if resident_cloud_dir else "",
                "sha256": str(variant.get("sha256") or ""),
                "md5": str(variant.get("md5") or ""),
            })
        resident_primary = next((item for item in resident_variants if item["label"] == "360"), resident_variants[0] if resident_variants else None)
        if resident_primary:
            resident_primary = {key: value for key, value in resident_primary.items() if key != "label"}
        deb_items = []
        for variant in deb_manifest.get("config_variants") or []:
            label = str(variant.get("label") or "").strip()
            if not label:
                continue
            zip_item = None
            for item in variant.get("files") or []:
                file_name = str(item.get("file") or "")
                path_parts = str(item.get("path") or "").split("/")
                registry_file = f"{label}-{file_name}" if len(path_parts) >= 3 and path_parts[-2] == label else file_name
                if re.fullmatch(rf"{re.escape(label)}-simos_.+\.zip", registry_file):
                    zip_item = item
                    break
            if not zip_item:
                continue
            file_name = str(zip_item.get("file") or "")
            path_parts = str(zip_item.get("path") or "").split("/")
            # manifest 里的 path 形如 deb/360/simos_xxx.zip，registry 文件名带 label 前缀。
            registry_file = f"{label}-{file_name}" if len(path_parts) >= 3 and path_parts[-2] == label else file_name
            deb_items.append({
                "label": label,
                "name": registry_file,
                "registry_url": sim_registry_url(repo, "simos-debs", tag, registry_file),
                "cloud_dir": f"{deb_cloud_dir}/{label}" if deb_cloud_dir else "",
            })
        if resident_primary or deb_items:
            packages["arm"] = {
                "resident": resident_primary,
                "resident_variants": resident_variants,
                "debs": deb_items,
            }
    updated["packages"] = packages
    return updated


def write_sim_report_file(task_id: str, filename: str, data: bytes) -> Path:
    if len(data) > 100 * 1024 * 1024:
        raise ValueError("报告文件超过 100MB 限制")
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(str(filename or "report.bin")).name).strip("._") or "report.bin"
    safe_name = safe_name[:120]
    target_dir = SIM_TEST_REPORT_ROOT / require_sim_test_id(task_id)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / safe_name
    target.write_bytes(data)
    return target


def download_sim_report(task_id: str, report_url: str) -> Path | None:
    parsed = urlparse(str(report_url or ""))
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("report_url 必须是 http/https 地址")
    request = Request(str(report_url), headers={"Accept": "application/octet-stream"}, method="GET")
    context = None if sim_status_ssl_verify() else ssl._create_unverified_context()
    with urlopen(request, timeout=60, context=context) as response:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > 100 * 1024 * 1024:
                raise ValueError("报告文件超过 100MB 限制")
            chunks.append(chunk)
    filename = Path(parsed.path).name or "report.bin"
    return write_sim_report_file(task_id, filename, b"".join(chunks))


def upload_sim_report_to_cloud(task: dict[str, Any], local_path: Path) -> str:
    key_value = os.environ.get("GITOPS_CLOUD_UPLOAD_SSH_KEY", "").strip()
    if not key_value:
        raise ValueError("GITOPS_CLOUD_UPLOAD_SSH_KEY 未配置，无法上传报告到云盘")
    host = os.environ.get("GITOPS_CLOUD_UPLOAD_HOST", "192.168.110.17")
    user = os.environ.get("GITOPS_CLOUD_UPLOAD_USER", "simos-ci-uploader")
    port = os.environ.get("GITOPS_CLOUD_UPLOAD_PORT", "22")
    incoming_base = os.environ.get("GITOPS_CLOUD_UPLOAD_BASE", "/data/simos-ci/incoming")
    category = os.environ.get("GITOPS_CLOUD_CATEGORY", "车机/CI自动构建")
    publisher = os.environ.get("GITOPS_SIM_SERVER_PUBLISHER", "/usr/local/bin/simos-ci-publish-sim")
    tag = str(task.get("tag") or "")
    task_id = require_sim_test_id(str(task.get("id") or ""))
    # 云盘目录沿用发版脚本从 Tag 解析的版本字符串（保留 V/F/T 前缀），
    # 保证仿真包与测试报告落在同一个版本目录下。
    version = ""
    match = re.search(r"_([VvFfTt]?[0-9]+(?:[.][0-9]+)+)_[0-9]{12}$", tag)
    if match:
        version = match.group(1)
    if not version:
        version = str(task.get("version") or "") or version_hint_from_ref(tag)
    if not version:
        raise ValueError("任务缺少版本号，无法上传报告")
    publish_date = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
    remote_root = f"{incoming_base}/{tag}/{task_id}"
    remote_dir = f"{remote_root}/sim-test-report"
    release = next((run for run in load_release_runs() if run.get("id") == task.get("release_run_id")), {})
    cloud_relative = str(task.get("cloud_relative") or release.get("cloud_relative") or "")
    publication_id = str(task.get("publication_id") or release.get("publication_id") or tag)
    frozen_destination = bool(cloud_relative)
    if not cloud_relative:
        # Freeze a legacy task on its creation date rather than the report upload date.
        publish_date = str(task.get("created_at") or publish_date)[:10]
        cloud_relative = f"{publish_date}_{version}/{category}"
    cloud_relative = relative_path(cloud_relative)
    cloud_dir = PUBLIC_ROOT + cloud_relative + f"/sim-test-report/{task_id}"
    ssh_dir = Path(tempfile.mkdtemp(prefix="gitops-sim-report-"))
    key_file = ssh_dir / "id_simos_ci_upload"
    try:
        key_is_file = False
        if "\n" not in key_value and "\r" not in key_value:
            try:
                key_is_file = Path(key_value).is_file()
            except OSError:
                key_is_file = False
        if key_is_file:
            shutil.copyfile(key_value, key_file)
        else:
            key_file.write_text(key_value + "\n", encoding="utf-8")
        key_file.chmod(0o600)
        ssh_opts = [
            "-i", str(key_file),
            "-p", str(port),
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
        ]
        scp_opts = [
            "-i", str(key_file),
            "-P", str(port),
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
        ]
        target = f"{user}@{host}"
        subprocess.run(["ssh", *ssh_opts, target, f"mkdir -p {shlex.quote(remote_dir)}"], check=True, capture_output=True, timeout=60)
        report_files = sorted(path for path in local_path.parent.rglob("*") if path.is_file() and path.name != "manifest.json")
        subprocess.run(
            ["scp", *scp_opts, *[str(path) for path in report_files], f"{target}:{remote_dir}/"],
            check=True,
            capture_output=True,
            timeout=120,
        )
        remote_command = " ".join(
            [
                "sudo", "-n", shlex.quote(publisher),
                "--sim-report-only",
                "--incoming", shlex.quote(remote_root),
                "--tag", shlex.quote(tag),
                "--version", shlex.quote(version),
                "--date", shlex.quote(publish_date),
                "--category", shlex.quote(category),
                *(["--cloud-relative", shlex.quote(cloud_relative),
                   "--publication-id", shlex.quote(publication_id)] if frozen_destination else []),
                "--task-id", shlex.quote(task_id),
                "--job-id", "webapp",
                "--project", "OS/simos",
            ]
        )
        subprocess.run(["ssh", *ssh_opts, target, remote_command], check=True, capture_output=True, timeout=180)
        manifest_files = []
        for path in report_files:
            data = path.read_bytes()
            manifest_files.append({
                "file": path.name,
                "size": len(data),
                "md5": hashlib.md5(data).hexdigest(),
                "sha256": hashlib.sha256(data).hexdigest(),
            })
        (local_path.parent / "manifest.json").write_text(
            json.dumps(
                {
                    "task_id": task_id,
                    "tag": tag,
                    "version": version,
                    "cloud_dir": cloud_dir,
                    "files": manifest_files,
                    "published_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        return cloud_dir
    finally:
        shutil.rmtree(ssh_dir, ignore_errors=True)


def load_sim_notify_targets() -> list[dict[str, str]]:
    return parse_sim_notify_targets(os.environ.get("GITOPS_SIM_NOTIFY_TARGETS", ""))


def parse_sim_notify_targets(raw: str) -> list[dict[str, str]]:
    raw = str(raw or "").strip()
    if not raw:
        return []
    try:
        items = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"GITOPS_SIM_NOTIFY_TARGETS 不是合法 JSON：{exc}") from exc
    if not isinstance(items, list):
        raise ValueError("GITOPS_SIM_NOTIFY_TARGETS 必须是 JSON 数组")
    targets: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict) or not truthy(item.get("enabled", True)):
            continue
        url = str(item.get("url") or "").strip()
        if not url:
            continue
        targets.append({
            "name": str(item.get("name") or "target"),
            "url": url,
            "token": str(item.get("token") or ""),
        })
    return targets


def post_sim_notify_targets(payload: dict[str, Any], targets: list[dict[str, str]]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    for target in targets:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if target.get("token"):
            headers["Authorization"] = f"Bearer {target['token']}"
        status = "failed"
        http_code = ""
        error = ""
        try:
            request = Request(target["url"], data=body, headers=headers, method="POST")
            context = None if sim_status_ssl_verify() else ssl._create_unverified_context()
            with urlopen(request, timeout=30, context=context) as response:
                http_code = str(getattr(response, "status", "") or response.getcode())
                status = "success" if http_code.startswith("2") else "failed"
        except HTTPError as exc:
            http_code = str(exc.code)
            error = str(exc)
        except (URLError, TimeoutError, OSError) as exc:
            error = str(exc)
        results.append({
            "name": target.get("name", "target"),
            "status": status,
            "http_code": http_code,
            "attempts": 1,
            "error": error,
        })
    return results


def cloud_destination(payload: dict[str, Any], version: str, branch: str, run_id: str,
                      now: datetime, *, feature: bool = False) -> dict[str, str]:
    category = str(payload.get("cloud_category") or DEFAULT_SCHEDULE["cloud_category"])
    default = category + "/{version}" if feature else "{date}_{version}/" + category
    template = path_template(payload.get("cloud_path_template") or default)
    relative = resolve_path(template, version=version, branch=branch, run_id=run_id, now=now)
    return {"cloud_path_template": template, "cloud_relative": relative, "cloud_dir": PUBLIC_ROOT + relative}


def cloud_metadata(message: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in message.splitlines()
                if line.startswith(("SIMOS_CLOUD_RELATIVE=", "SIMOS_PUBLICATION_ID=")))


def cloud_tag_message(message: str, relative: str, publication_id: str) -> str:
    relative = relative_path(relative)
    if not re.fullmatch(r"[A-Za-z0-9._-]+", publication_id):
        raise ValueError("发布编号非法")
    lines = [line for line in message.splitlines()
             if not line.startswith(("SIMOS_CLOUD_RELATIVE=", "SIMOS_PUBLICATION_ID="))]
    return "\n".join([*lines, "SIMOS_CLOUD_RELATIVE=" + relative, "SIMOS_PUBLICATION_ID=" + publication_id])


def normalize_cloud_category(value: Any) -> str:
    category = str(value or "").strip().strip("/")
    if not category or ".." in category or category.startswith("/"):
        raise ValueError("云盘分类目录非法")
    if any(not part or part in {".", ".."} for part in category.split("/")):
        raise ValueError("云盘分类目录非法")
    return category


def normalize_ota_target_envs(value: Any, default: tuple[str, ...] = ()) -> list[str]:
    if value is None:
        candidates = list(default)
    elif isinstance(value, str):
        candidates = [item.strip() for item in value.split(",") if item.strip()]
    elif isinstance(value, (list, tuple, set)):
        candidates = [str(item).strip() for item in value if str(item).strip()]
    else:
        raise ValueError("OTA 上传环境格式非法")
    if not candidates:
        return []
    invalid = [item for item in candidates if item.lower() not in OTA_TARGET_ENVIRONMENTS]
    if invalid:
        raise ValueError("OTA 上传环境只能是 dev、test 或 prod")
    selected = {item.lower() for item in candidates}
    return [item for item in ("dev", "test", "prod") if item in selected]


def normalize_optional_ota_target_envs(value: Any) -> list[str] | None:
    if value in (None, ""):
        return None
    return normalize_ota_target_envs(value)


def normalize_daily_time(value: str) -> str:
    match = re.fullmatch(r"(\d{1,2}):(\d{1,2})", value.strip())
    if not match:
        raise ValueError("执行时间格式应为 HH:mm")
    hour = int(match.group(1))
    minute = int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("执行时间超出范围")
    return f"{hour:02d}:{minute:02d}"


def cron_from_daily_time(value: str) -> str:
    hour, minute = normalize_daily_time(value).split(":")
    return f"{int(minute)} {int(hour)} * * *"


def time_from_cron(value: str) -> str:
    minute, hour, *_ = normalize_daily_cron(value).split()
    return f"{int(hour):02d}:{int(minute):02d}"


def normalize_daily_cron(value: str) -> str:
    parts = value.split()
    if len(parts) != 5 or parts[2:] != ["*", "*", "*"]:
        raise ValueError("自动任务当前支持每日 cron，格式例如：0 16 * * *")
    minute = int(parts[0])
    hour = int(parts[1])
    if not (0 <= minute <= 59 and 0 <= hour <= 23):
        raise ValueError("cron 小时或分钟超出范围")
    return f"{minute} {hour} * * *"


def load_schedules() -> list[dict[str, Any]]:
    return load_release_tasks()


def save_schedules(schedules: list[dict[str, Any]]) -> None:
    save_release_tasks(schedules)


def load_release_tasks() -> list[dict[str, Any]]:
    if RELEASE_TASKS_PATH.exists():
        raw = json.loads(RELEASE_TASKS_PATH.read_text(encoding="utf-8"))
        items = raw.get("tasks", raw.get("schedules", raw if isinstance(raw, list) else []))
        return [normalize_release_task(item) for item in items]
    if SCHEDULES_PATH.exists():
        raw = json.loads(SCHEDULES_PATH.read_text(encoding="utf-8"))
        items = raw.get("schedules", raw if isinstance(raw, list) else [])
        tasks = [normalize_release_task(item) for item in items]
        save_release_tasks(tasks)
        return tasks
    tasks = [dict(DEFAULT_SCHEDULE)]
    save_release_tasks(tasks)
    return [normalize_release_task(item) for item in tasks]


def save_release_tasks(tasks: list[dict[str, Any]]) -> None:
    RELEASE_TASKS_PATH.parent.mkdir(parents=True, exist_ok=True)
    normalized = [normalize_release_task(item) for item in tasks]
    RELEASE_TASKS_PATH.write_text(json.dumps({"tasks": normalized}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_schedule_runs() -> list[dict[str, Any]]:
    return load_release_runs()


def save_schedule_runs(runs: list[dict[str, Any]]) -> None:
    save_release_runs(runs)


def append_schedule_run(run: dict[str, Any]) -> None:
    append_release_run(run)


def load_release_runs() -> list[dict[str, Any]]:
    with RELEASE_RUNS_LOCK:
        if RELEASE_RUNS_PATH.exists():
            raw = json.loads(RELEASE_RUNS_PATH.read_text(encoding="utf-8"))
            items = raw.get("runs", raw if isinstance(raw, list) else [])
            return [item for item in items if isinstance(item, dict)]
        if SCHEDULE_RUNS_PATH.exists():
            raw = json.loads(SCHEDULE_RUNS_PATH.read_text(encoding="utf-8"))
            items = raw.get("runs", raw if isinstance(raw, list) else [])
            runs = [item for item in items if isinstance(item, dict)]
            save_release_runs(runs)
            return runs
    return []


def load_feature_package_runs() -> list[dict[str, Any]]:
    with FEATURE_PACKAGE_RUNS_LOCK:
        try:
            raw = json.loads(FEATURE_PACKAGE_RUNS_PATH.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return []
        return raw if isinstance(raw, list) else []


def save_feature_package_runs(runs: list[dict[str, Any]]) -> None:
    with FEATURE_PACKAGE_RUNS_LOCK:
        FEATURE_PACKAGE_RUNS_PATH.parent.mkdir(parents=True, exist_ok=True)
        temporary = FEATURE_PACKAGE_RUNS_PATH.with_suffix(".tmp")
        temporary.write_text(json.dumps(runs, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(FEATURE_PACKAGE_RUNS_PATH)


def append_feature_package_run(run: dict[str, Any]) -> None:
    with FEATURE_PACKAGE_RUNS_LOCK:
        runs = [item for item in load_feature_package_runs() if item.get("id") != run.get("id")]
        save_feature_package_runs(runs + [run])


def replace_feature_package_run(run: dict[str, Any]) -> None:
    append_feature_package_run(run)


def new_feature_package_run_id() -> str:
    return f"feature-{datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d%H%M%S%f')}"


def save_release_runs(runs: list[dict[str, Any]]) -> None:
    with RELEASE_RUNS_LOCK:
        RELEASE_RUNS_PATH.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{RELEASE_RUNS_PATH.name}.", suffix=".tmp", dir=RELEASE_RUNS_PATH.parent)
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                output.write(json.dumps({"runs": runs[-300:]}, ensure_ascii=False, indent=2) + "\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary_path, RELEASE_RUNS_PATH)
        finally:
            if temporary_path.exists():
                temporary_path.unlink()


def append_release_run(run: dict[str, Any]) -> None:
    with RELEASE_RUNS_LOCK:
        runs = [item for item in load_release_runs() if item.get("id") != run.get("id")]
        save_release_runs(runs + [run])


def new_release_run_id(prefix: str = "run") -> str:
    return f"{prefix}-{datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d%H%M%S%f')}"


def parse_schedule_now(value: str) -> datetime:
    return datetime.fromisoformat(value)


def coerce_schedule_now(schedule: dict[str, Any], now: datetime | None = None) -> datetime:
    tz = ZoneInfo(str(schedule.get("timezone") or "Asia/Shanghai"))
    current = now or datetime.now(tz)
    if current.tzinfo is None:
        return current.replace(tzinfo=tz)
    return current.astimezone(tz)


def schedule_due_key(schedule: dict[str, Any], local_now: datetime) -> str:
    minute_s, hour_s, *_ = normalize_daily_cron(str(schedule.get("cron") or "0 16 * * *")).split()
    scheduled = local_now.replace(hour=int(hour_s), minute=int(minute_s), second=0, microsecond=0)
    if local_now < scheduled or local_now >= scheduled + timedelta(minutes=5):
        return ""
    return f"{schedule['id']}:{scheduled.strftime('%Y-%m-%dT%H:%M')}"


def schedule_already_ran(schedule_id: str, due_key: str) -> bool:
    return any(item.get("schedule_id") == schedule_id and item.get("due_key") == due_key for item in load_release_runs())


def render_schedule_tag_name(template: str, version: str, stamp: str) -> str:
    value = template.replace("{version}", version).replace("{yyyyMMddHHmm}", stamp)
    return require_ref_name(value, "自动任务 Tag 名称")


def latest_release_tag_key(value: str) -> tuple[str, tuple[Any, ...]]:
    match = re.search(r"_(\d{12})$", value)
    stamp = match.group(1) if match else ""
    return stamp, natural_ref_key(value)


def natural_ref_key(value: str) -> tuple[Any, ...]:
    parts: list[Any] = []
    for item in re.split(r"(\d+)", value):
        parts.append(int(item) if item.isdigit() else item)
    return tuple(parts)


def start_schedule_worker(app: GitOpsApp) -> None:
    if os.environ.get("GITOPS_SCHEDULER_ENABLED", "true").lower() in {"0", "false", "no"}:
        return

    def loop() -> None:
        while True:
            try:
                schedule_worker_tick(app)
            except Exception as exc:
                print(f"[schedule] {exc}", file=sys.stderr, flush=True)
            time.sleep(release_run_poll_seconds())

    thread = threading.Thread(target=loop, name="gitops-schedule-worker", daemon=True)
    thread.start()


def schedule_worker_tick(app: GitOpsApp, now: datetime | None = None) -> dict[str, list[dict[str, Any]]]:
    builds = app.refresh_building_release_runs(now)
    resumed = app.resume_pending_release_runs(now)
    due = app.run_due_schedules(now)
    # 仿真测试任务复用同一个后台线程；返回值保持既有结构，避免影响既有调用方。
    app.refresh_sim_test_tasks(now)
    return {"builds": builds, "resumed": resumed, "due": due}


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_json_config(path: str | None) -> dict[str, Any]:
    config = DEFAULT_CONFIG
    if path:
        with open(path, "r", encoding="utf-8") as fh:
            config = deep_merge(config, json.load(fh))
    return config


def configure_tls(server: ThreadingHTTPServer) -> bool:
    cert_path = os.environ.get("GITOPS_TLS_CERT", "").strip()
    key_path = os.environ.get("GITOPS_TLS_KEY", "").strip()
    if not cert_path and not key_path:
        return False
    if not cert_path or not key_path:
        raise ValueError("GITOPS_TLS_CERT and GITOPS_TLS_KEY must be configured together")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    return True


def default_repositories(config: dict[str, Any]) -> list[RepositoryConfig]:
    repositories = config.get("repositories") or []
    if not repositories and "gitlab" in config:
        gitlab = config["gitlab"]
        repositories = [
            {
                "id": "business",
                "name": "business",
                "base_url": os.environ.get("GITLAB_BASE_URL", gitlab["base_url"]),
                "project": os.environ.get("GITLAB_PROJECT", gitlab["project"]),
                "enabled": True,
                "default_ref": "main",
                "token_env": "GITLAB_TOKEN",
                "ssl_verify": os.environ.get("GITLAB_SSL_VERIFY", str(gitlab.get("ssl_verify", True))).lower() != "false",
            }
        ]
    return [RepositoryConfig(**item) for item in repositories]


def ensure_feature_package_ci_repository(store: RepositoryStore, config: dict[str, Any]) -> None:
    """Migrate existing repository stores with the internal CI target missing."""
    feature_config = config.get("feature_package_ci") or {}
    if not isinstance(feature_config, dict):
        raise ValueError("feature_package_ci 配置非法")
    repository_id = str(feature_config.get("repository_id") or "").strip()
    if not repository_id:
        raise ValueError("缺少 feature_package_ci.repository_id 配置")
    try:
        store.get(repository_id)
        return
    except ValueError:
        pass

    repository = next((item for item in default_repositories(config) if item.id == repository_id), None)
    if repository is None:
        raise ValueError(f"缺少可信 Feature CI 仓库配置：{repository_id}")
    store.add(asdict(repository))


def build_app(config_path: str | None) -> tuple[GitOpsApp, dict[str, Any]]:
    load_dotenv(ROOT / ".env.local")
    config = load_json_config(config_path)
    store = RepositoryStore(REPOSITORIES_PATH, default_repositories(config))
    ensure_feature_package_ci_repository(store, config)
    return GitOpsApp(store, AuthManager.from_environment(accounts_path=str(ACCOUNTS_PATH)), config), config


def make_handler(app: GitOpsApp):
    class Handler(BaseHTTPRequestHandler):
        server_version = "GitOpsWorkbench/2.0"

        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            query = {key: values[0] for key, values in parse_qs(parsed.query).items()}

            sim_report_id = match_sim_test_report_path(path)
            if sim_report_id:
                self.serve_sim_test_report(sim_report_id)
                return
            routes: dict[str, tuple[str, Callable[[], Any]]] = {
                "/api/session": ("public", lambda: {"ok": True, "session": self.current_session()}),
                "/api/config": ("view", app.public_config),
                "/api/repositories": ("view", app.repositories),
                "/api/project": ("view", lambda: app.project(query.get("repository_id", ""))),
                "/api/branches": ("view", lambda: app.branches(query.get("repository_id", ""), query.get("search", ""))),
                "/api/tags": ("view", lambda: app.tags(query.get("repository_id", ""), query.get("search", ""))),
                "/api/common-refs": (
                    "view",
                    lambda: app.common_refs(parse_repository_ids_query(query.get("repository_ids", ""))),
                ),
                "/api/resident-packages": ("view", lambda: app.resident_package(query.get("tag", ""))),
                "/api/schedules": ("view", app.schedules),
                "/api/release-tasks": ("view", app.release_tasks),
                "/api/release-task-previews": ("view", app.release_task_previews),
                "/api/release-runs": ("view", lambda: {"ok": True, "runs": load_release_runs()}),
                "/api/hotfix/overview": ("create_tag", app.hotfix_overview),
                "/api/sim-test-tasks": ("view", app.sim_test_tasks),
                "/api/feature-package/runs": ("view", app.feature_package_runs),
                "/api/accounts": ("admin", app.auth.accounts),
                "/api/release-runs/manual-preview": (
                    "create_tag",
                    lambda: app.manual_release_preview(
                        {
                            **query,
                            "config_matrix": json.loads(query.get("config_matrix", "[]")),
                            "source_ref": query.get("source_ref", ""),
                            "feature_fallback_ref": query.get("feature_fallback_ref", "release"),
                            "version_prefix_mode": query.get("version_prefix_mode", "auto"),
                            "manual_version_prefix": query.get("manual_version_prefix", "V"),
                            "force_week_bump": truthy(query.get("force_week_bump", "false")),
                        }
                    ),
                ),
            }
            if path == "/api/feature-package/preview":
                routes[path] = (
                    "create_feature_package",
                    lambda: app.feature_package_preview(
                        {
                            "ref": query.get("ref", ""),
                            "baseline_ref": query.get("baseline_ref", ""),
                            "cloud_category": query.get("cloud_category", ""),
                            "cloud_path_template": query.get("cloud_path_template", ""),
                            "repository_ids": parse_repository_ids_query(query.get("repository_ids", "")),
                        }
                    ),
                )
            if path.startswith("/api/feature-package/runs/"):
                run_id = path.rsplit("/", 1)[-1]
                routes[path] = ("view", lambda run_id=run_id: app.feature_package_run(run_id))
            schedule_route = match_schedule_path(path)
            if schedule_route and schedule_route[1] == "runs":
                routes[path] = ("view", lambda schedule_id=schedule_route[0]: app.schedule_runs(schedule_id))
            release_task_route = match_release_task_path(path)
            if release_task_route and release_task_route[1] == "runs":
                routes[path] = ("view", lambda task_id=release_task_route[0]: app.schedule_runs(task_id))
            sim_task_route = match_sim_test_task_path(path)
            if sim_task_route and not sim_task_route[1]:
                routes[path] = ("view", lambda task_id=sim_task_route[0]: app.sim_test_task(task_id))
            release_run_id = match_release_run_path(path)
            if release_run_id and path not in routes:
                routes[path] = ("view", lambda run_id=release_run_id: {"ok": True, "run": next((item for item in load_release_runs() if item.get("id") == run_id), None)})
            repo_route = match_repo_get(path)
            if repo_route:
                repo_id, resource = repo_route
                if resource == "branches":
                    routes[path] = ("view", lambda repo_id=repo_id: app.branches(repo_id, query.get("search", "")))
                elif resource == "tags":
                    routes[path] = ("view", lambda repo_id=repo_id: app.tags(repo_id, query.get("search", "")))
                elif resource == "project":
                    routes[path] = ("view", lambda repo_id=repo_id: app.project(repo_id))
            if path in routes:
                permission, action = routes[path]
                self.handle_api(permission, action)
                return
            self.serve_static(path)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if path == "/api/sim-test-results":
                self.handle_sim_test_result()
                return
            payload = self.read_json()
            routes: dict[str, tuple[str, Callable[[], Any]]] = {
                "/api/login": ("public", lambda: self.login(payload)),
                "/api/logout": ("public", self.logout),
                "/api/cloud-path/preview": ("view", lambda: app.cloud_path_preview(payload)),
                "/api/cloud-path/presets": ("admin", lambda: app.save_cloud_path_presets(payload)),
                "/api/repositories": ("admin", lambda: app.add_repository(payload)),
                "/api/release/create": ("create_release", lambda: app.create_release(payload)),
                "/api/feature/create": ("create_feature", lambda: app.create_feature(payload)),
                "/api/feature-package/create": (
                    "create_feature_package",
                    lambda: app.create_feature_package({**payload, "_actor": (self.current_session() or {}).get("username", "")}),
                ),
                "/api/bugfix/create": ("create_bugfix", lambda: app.create_bugfix(payload)),
                "/api/tags/create": ("create_tag", lambda: app.create_tag(payload)),
                "/api/tags/delete": ("create_tag", lambda: app.delete_tags(payload)),
                "/api/schedules": ("admin", lambda: app.save_schedule(payload)),
                "/api/release-tasks": ("admin", lambda: app.save_release_task(payload)),
                "/api/accounts": ("admin", lambda: app.auth.add_user(payload.get("username", ""), payload.get("role", "user"), payload.get("password", ""))),
                "/api/release-runs/manual": ("create_tag", lambda: app.manual_release_run(payload)),
                "/api/release-runs/rerun-tag": ("create_tag", lambda: app.rerun_tag_release(payload)),
                "/api/hotfix/branches": ("create_tag", lambda: app.create_hotfix_branch(payload)),
                "/api/hotfix/preview": ("create_tag", lambda: app.hotfix_preview(payload)),
                "/api/hotfix/release": ("create_tag", lambda: app.hotfix_release(payload)),
                "/api/sim-test-tasks/create": ("create_tag", lambda: app.create_sim_test_task(payload)),
            }
            schedule_route = match_schedule_path(path)
            if schedule_route:
                schedule_id, action = schedule_route
                if action == "dry-run":
                    routes[path] = ("create_tag", lambda schedule_id=schedule_id: app.schedule_dry_run(schedule_id))
                elif action == "run-now":
                    routes[path] = ("create_tag", lambda schedule_id=schedule_id: app.schedule_run_now(schedule_id))
            release_task_route = match_release_task_path(path)
            if release_task_route:
                task_id, action = release_task_route
                if action == "dry-run":
                    routes[path] = ("create_tag", lambda task_id=task_id: app.schedule_dry_run(task_id))
                elif action == "run-now":
                    routes[path] = ("create_tag", lambda task_id=task_id: app.schedule_run_now(task_id))
            release_run_action = match_release_run_action_path(path)
            if release_run_action:
                run_id, action = release_run_action
                if action == "continue":
                    routes[path] = ("create_tag", lambda run_id=run_id: app.continue_release_run(run_id))
                elif action == "retry-version-merge":
                    routes[path] = ("create_tag", lambda run_id=run_id: app.retry_version_merge(run_id))
            sim_task_route = match_sim_test_task_path(path)
            if sim_task_route and sim_task_route[1]:
                task_id, action = sim_task_route
                if action == "renotify":
                    routes[path] = ("create_tag", lambda task_id=task_id: app.renotify_sim_test_task(task_id))
                elif action == "retry":
                    routes[path] = ("create_tag", lambda task_id=task_id: app.retry_sim_test_task(task_id))
                elif action == "status-query":
                    routes[path] = ("view", lambda task_id=task_id: app.query_sim_test_status(task_id))
                elif action == "report/reupload":
                    routes[path] = ("create_tag", lambda task_id=task_id: app.reupload_sim_test_report(task_id))
                elif action == "timeout":
                    routes[path] = ("create_tag", lambda task_id=task_id: app.adjust_sim_test_timeout(task_id, payload))
            self.dispatch_route(path, routes)

        def do_PUT(self) -> None:
            path = urlparse(self.path).path
            payload = self.read_json()
            schedule_route = match_schedule_path(path)
            if schedule_route and not schedule_route[1]:
                schedule_id = schedule_route[0]
                self.handle_api("admin", lambda schedule_id=schedule_id: app.save_schedule({**payload, "id": schedule_id}))
                return
            release_task_route = match_release_task_path(path)
            if release_task_route and not release_task_route[1]:
                task_id = release_task_route[0]
                self.handle_api("admin", lambda task_id=task_id: app.save_release_task({**payload, "id": task_id}))
                return
            account_route = match_account_path(path)
            if account_route:
                route_account = account_route
                self.handle_api(
                    "admin",
                    lambda route_account=route_account: self.update_account(route_account, payload),
                )
                return
            repo_id = match_repository_path(path)
            if not repo_id:
                json_response(self, 404, {"ok": False, "error": "Unknown endpoint."})
                return
            self.handle_api("admin", lambda: app.update_repository(repo_id, payload))

        def update_account(self, username: str, payload: dict[str, Any]) -> dict[str, Any]:
            current = self.current_session()
            new_role = payload.get("role")
            if current and current.get("username") == username and new_role is not None and str(new_role) != "admin":
                raise ValueError("不能移除自己账号的管理员角色")
            password = payload.get("password")
            update_password = str(password) if password is not None and str(password) != "" else None
            return app.auth.update_user(username, role=new_role, password=update_password)

        def delete_account(self, username: str) -> dict[str, Any]:
            current = self.current_session()
            if current and current.get("username") == username:
                raise ValueError("不能删除当前登录的账号")
            return app.auth.delete_user(username)

        def do_DELETE(self) -> None:
            path = urlparse(self.path).path
            if path.startswith("/api/feature-package/runs/"):
                run_id = path.rsplit("/", 1)[-1]
                self.handle_api("admin", lambda run_id=run_id: app.delete_feature_package_run(run_id))
                return
            account_route = match_account_path(path)
            if account_route:
                route_account = account_route
                self.handle_api("admin", lambda route_account=route_account: self.delete_account(route_account))
                return
            if path == "/api/release-runs":
                self.handle_api("admin", app.clear_release_runs)
                return
            if path == "/api/release-runs/":
                self.handle_api("admin", lambda: app.delete_release_run(""))
                return
            release_run_id = match_release_run_path(path)
            if release_run_id:
                self.handle_api("admin", lambda run_id=release_run_id: app.delete_release_run(run_id))
                return
            schedule_route = match_schedule_path(path)
            if schedule_route and not schedule_route[1]:
                schedule_id = schedule_route[0]
                self.handle_api("admin", lambda schedule_id=schedule_id: app.delete_schedule(schedule_id))
                return
            release_task_route = match_release_task_path(path)
            if release_task_route and not release_task_route[1]:
                task_id = release_task_route[0]
                self.handle_api("admin", lambda task_id=task_id: app.delete_release_task(task_id))
                return
            sim_task_route = match_sim_test_task_path(path)
            if sim_task_route and not sim_task_route[1]:
                task_id = sim_task_route[0]
                self.handle_api("create_tag", lambda task_id=task_id: app.delete_sim_test_task(task_id))
                return
            repo_id = match_repository_path(path)
            if not repo_id:
                json_response(self, 404, {"ok": False, "error": "Unknown endpoint."})
                return
            self.handle_api("admin", lambda: app.delete_repository(repo_id))

        def dispatch_route(self, path: str, routes: dict[str, tuple[str, Callable[[], Any]]]) -> None:
            if path not in routes:
                json_response(self, 404, {"ok": False, "error": "Unknown endpoint."})
                return
            permission, action = routes[path]
            self.handle_api(permission, action)

        def handle_api(self, permission: str, action: Callable[[], Any]) -> None:
            try:
                if permission != "public":
                    app.auth.require(self.token(), permission)
                json_response(self, 200, action())
            except SimTestNotFound as exc:
                json_response(self, 404, {"ok": False, "error": str(exc)})
            except PermissionError as exc:
                status = 401 if str(exc) == "请先登录" else 403
                json_response(self, status, {"ok": False, "error": str(exc)})
            except ValueError as exc:
                json_response(self, 400, {"ok": False, "error": str(exc)})
            except GitLabError as exc:
                json_response(
                    self,
                    502,
                    {
                        "ok": False,
                        "error": str(exc),
                        "gitlab_status": exc.status,
                        "gitlab_payload": exc.payload,
                    },
                )
            except Exception as exc:
                json_response(self, 500, {"ok": False, "error": str(exc)})

        def login(self, payload: dict[str, Any]) -> dict[str, Any]:
            session = app.auth.login(str(payload.get("username", "")), str(payload.get("password", "")))
            self.extra_headers = {"Set-Cookie": login_cookie(session["token"])}
            return {"ok": True, "session": {"username": session["username"], "role": session["role"]}}

        def logout(self) -> dict[str, Any]:
            app.auth.logout(self.token())
            self.extra_headers = {"Set-Cookie": logout_cookie()}
            return {"ok": True}

        def current_session(self) -> dict[str, str] | None:
            return app.auth.session(self.token())

        def token(self) -> str:
            return parse_cookie(self.headers.get("Cookie"))

        def read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length == 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8") or "{}")

        def serve_sim_test_report(self, task_id: str) -> None:
            try:
                app.auth.require(self.token(), "view")
                task = app.sim_test_task(task_id)["task"]
                local_path = Path(str((task.get("report") or {}).get("local_path") or ""))
                if not local_path.is_file():
                    json_response(self, 404, {"ok": False, "error": "本地报告文件不存在"})
                    return
                content_types = {
                    ".html": "text/html; charset=utf-8",
                    ".htm": "text/html; charset=utf-8",
                    ".json": "application/json; charset=utf-8",
                    ".txt": "text/plain; charset=utf-8",
                    ".log": "text/plain; charset=utf-8",
                    ".xml": "application/xml; charset=utf-8",
                    ".pdf": "application/pdf",
                    ".zip": "application/zip",
                }
                text_response(self, 200, content_types.get(local_path.suffix.lower(), "application/octet-stream"), local_path.read_bytes())
            except PermissionError as exc:
                status = 401 if str(exc) == "请先登录" else 403
                json_response(self, status, {"ok": False, "error": str(exc)})
            except SimTestNotFound as exc:
                json_response(self, 404, {"ok": False, "error": str(exc)})
            except Exception as exc:
                json_response(self, 500, {"ok": False, "error": str(exc)})

        def handle_sim_test_result(self) -> None:
            expected = app.sim_callback_token_value()
            if not expected:
                json_response(self, 503, {"ok": False, "error": "SIMOS_SIM_NOTIFY_CALLBACK_TOKEN 未配置"})
                return
            provided = self.headers.get("X-Sim-Test-Token", "")
            if not provided or not hmac.compare_digest(provided, expected):
                json_response(self, 401, {"ok": False, "error": "回调 token 无效"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length) if length else b""
                payload, report_file = self.parse_sim_test_result_body(body, self.headers.get("Content-Type", ""))
                result = app.apply_sim_test_result(payload, report_file=report_file)
                json_response(self, 200, result)
            except SimTestNotFound as exc:
                json_response(self, 404, {"ok": False, "error": str(exc)})
            except ValueError as exc:
                json_response(self, 400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                json_response(self, 500, {"ok": False, "error": str(exc)})

        @staticmethod
        def parse_sim_test_result_body(body: bytes, content_type: str) -> tuple[dict[str, Any], tuple[str, bytes] | None]:
            content_type = str(content_type or "")
            if content_type.startswith("application/json"):
                data = json.loads(body.decode("utf-8") or "{}")
                if not isinstance(data, dict):
                    raise ValueError("回调 body 必须是 JSON 对象")
                return data, None
            if not content_type.startswith("multipart/form-data"):
                raise ValueError("回调 Content-Type 必须是 application/json 或 multipart/form-data")
            from email.parser import BytesParser
            from email.policy import default as email_policy

            header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
            message = BytesParser(policy=email_policy).parsebytes(header + body)
            fields: dict[str, Any] = {}
            report_file: tuple[str, bytes] | None = None
            for part in message.iter_parts():
                name = part.get_param("name", header="content-disposition")
                if not name:
                    continue
                data = part.get_payload(decode=True) or b""
                filename = part.get_filename()
                if filename:
                    if name == "report":
                        report_file = (filename, data)
                else:
                    fields[str(name)] = data.decode("utf-8", errors="replace")
            return fields, report_file

        def serve_static(self, path: str) -> None:
            target = "index.html" if path in ("", "/") else path.lstrip("/")
            file_path = (STATIC_ROOT / target).resolve()
            if not str(file_path).startswith(str(STATIC_ROOT.resolve())):
                json_response(self, 403, {"ok": False, "error": "Forbidden."})
                return
            if not file_path.exists() or not file_path.is_file():
                json_response(self, 404, {"ok": False, "error": "Not found."})
                return
            content_types = {
                ".html": "text/html; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".js": "application/javascript; charset=utf-8",
            }
            text_response(self, 200, content_types.get(file_path.suffix, "application/octet-stream"), file_path.read_bytes())

    return Handler


def match_repository_path(path: str) -> str:
    parts = [item for item in path.split("/") if item]
    if len(parts) == 3 and parts[0] == "api" and parts[1] == "repositories":
        return parts[2]
    return ""


def parse_repository_ids_query(value: str) -> list[str] | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    return [item.strip() for item in raw.split(",") if item.strip()]


def match_repo_get(path: str) -> tuple[str, str] | None:
    parts = [item for item in path.split("/") if item]
    if len(parts) == 4 and parts[0] == "api" and parts[1] == "repositories":
        return parts[2], parts[3]
    return None


def match_schedule_path(path: str) -> tuple[str, str] | None:
    parts = [item for item in path.split("/") if item]
    if len(parts) == 3 and parts[0] == "api" and parts[1] == "schedules":
        return parts[2], ""
    if len(parts) == 4 and parts[0] == "api" and parts[1] == "schedules":
        return parts[2], parts[3]
    return None


def match_release_task_path(path: str) -> tuple[str, str] | None:
    parts = [item for item in path.split("/") if item]
    if len(parts) == 3 and parts[0] == "api" and parts[1] == "release-tasks":
        return parts[2], ""
    if len(parts) == 4 and parts[0] == "api" and parts[1] == "release-tasks":
        return parts[2], parts[3]
    return None


def match_account_path(path: str) -> str:
    parts = [item for item in path.split("/") if item]
    if len(parts) == 3 and parts[0] == "api" and parts[1] == "accounts":
        return parts[2]
    return ""


def match_release_run_path(path: str) -> str:
    parts = [item for item in path.split("/") if item]
    if len(parts) == 3 and parts[0] == "api" and parts[1] == "release-runs":
        return parts[2]
    return ""


def match_release_run_action_path(path: str) -> tuple[str, str] | None:
    parts = [item for item in path.split("/") if item]
    if len(parts) == 4 and parts[0] == "api" and parts[1] == "release-runs":
        return parts[2], parts[3]
    return None


def match_sim_test_task_path(path: str) -> tuple[str, str] | None:
    parts = [item for item in path.split("/") if item]
    if len(parts) == 3 and parts[0] == "api" and parts[1] == "sim-test-tasks":
        return parts[2], ""
    if len(parts) == 4 and parts[0] == "api" and parts[1] == "sim-test-tasks":
        return parts[2], parts[3]
    if len(parts) == 5 and parts[0] == "api" and parts[1] == "sim-test-tasks" and parts[3] == "report":
        return parts[2], f"report/{parts[4]}"
    return None


def match_sim_test_report_path(path: str) -> str:
    parts = [item for item in path.split("/") if item]
    if len(parts) == 4 and parts[0] == "api" and parts[1] == "sim-test-tasks" and parts[3] == "report":
        return parts[2]
    return ""


def json_response(handler: BaseHTTPRequestHandler, status: int, payload: Any) -> None:
    body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    for key, value in getattr(handler, "extra_headers", {}).items():
        handler.send_header(key, value)
    handler.end_headers()
    handler.wfile.write(body)
    handler.extra_headers = {}


def text_response(handler: BaseHTTPRequestHandler, status: int, content_type: str, body: bytes) -> None:
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def main() -> None:
    parser = argparse.ArgumentParser(description="GitLab branch management workbench")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--config", default=None)
    args = parser.parse_args()

    app, config = build_app(args.config)
    host = args.host or os.environ.get("GITOPS_HOST", config["server"]["host"])
    port = args.port or int(os.environ.get("GITOPS_PORT", config["server"]["port"]))
    server = ThreadingHTTPServer((host, port), make_handler(app))
    tls_enabled = configure_tls(server)
    scheme = "https" if tls_enabled else "http"
    print(f"GitLab Branch Workbench: {scheme}://{host}:{port}", flush=True)
    print(f"Repositories: {len(app.store.list())}", flush=True)
    start_schedule_worker(app)
    server.serve_forever()


if __name__ == "__main__":
    main()
