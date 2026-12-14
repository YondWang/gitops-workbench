from __future__ import annotations

import unittest
import tempfile
from pathlib import Path
from typing import Any
from unittest import mock

import branch_policy
import server
from repository_store import RepositoryConfig, RepositoryStore


VERSION_INFO = """Version:1.0.0
NextVersion:""
PreVersion:0.9.9

simos_commitid:simos-old
business_commitid:business-old
localization_commitid:localization-old
perception_commitid:perception-old
mapengine_commitid:mapengine-old
pnc_commitid:pnc-old

simos_branch:release
business_branch:release
localization_branch:release
perception_branch:release
mapengine_branch:release
pnc_branch:release

Date:2026-06-01 10:00:00
"""

SIMOS_CURRENT_VERSION_INFO = VERSION_INFO.replace("simos_commitid:simos-old", "simos_commitid:simos-new")

CURRENT_VERSION_INFO = (
    VERSION_INFO.replace("simos_commitid:simos-old", "simos_commitid:simos-new")
    .replace("business_commitid:business-old", "business_commitid:business-new")
    .replace("localization_commitid:localization-old", "localization_commitid:localization-new")
    .replace("perception_commitid:perception-old", "perception_commitid:perception-new")
    .replace("mapengine_commitid:mapengine-old", "mapengine_commitid:mapengine-new")
    .replace("pnc_commitid:pnc-old", "pnc_commitid:pnc-new")
)


class FakeStore:
    def __init__(self, repos: list[RepositoryConfig]) -> None:
        self.repos = repos

    def list(self) -> list[RepositoryConfig]:
        return self.repos

    def enabled(self) -> list[RepositoryConfig]:
        return [repo for repo in self.repos if repo.enabled]

    def get(self, repo_id: str) -> RepositoryConfig:
        for repo in self.repos:
            if repo.id == repo_id:
                return repo
        raise ValueError(f"repo not found: {repo_id}")


class RepositoryStoreRecoveryTest(unittest.TestCase):
    def test_missing_repository_file_is_recreated_from_defaults(self):
        default = RepositoryConfig("simos", "simos", "https://gitlab.test", "OS/simos")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "repositories.json"
            store = RepositoryStore(path, [default])
            path.unlink()

            self.assertEqual([repository.id for repository in store.list()], ["simos"])
            self.assertTrue(path.is_file())

    def test_production_compose_uses_a_managed_volume_for_application_data(self):
        compose = (Path(__file__).resolve().parents[1] / "docker-compose.yml").read_text(encoding="utf-8")

        self.assertIn("gitops-workbench-data:/app/data", compose)
        self.assertIn("gitops-workbench-data:", compose)
        self.assertIn("external: true", compose)
        self.assertNotIn("/data/gitops-workbench/data:/app/data", compose)

    def test_deployment_verifies_repository_data_without_an_authenticated_http_request(self):
        deploy_script = (Path(__file__).resolve().parents[1] / "deploy" / "deploy-to-server.sh").read_text(encoding="utf-8")

        self.assertIn("docker exec gitops-workbench python -c", deploy_script)
        self.assertNotIn("https://127.0.0.1:9910/api/config", deploy_script)


class FakeClient:
    def __init__(
        self,
        repo_id: str,
        *,
        version_info: str | None = None,
        branch_names: list[str] | None = None,
        tag_names: list[str] | None = None,
        call_log: list[tuple[str, tuple[str, Any]]] | None = None,
    ) -> None:
        self.repo_id = repo_id
        self.calls: list[tuple[str, Any]] = []
        self.call_log = call_log
        self.version_info = version_info
        self.pkg_info = "version:1.0.0\n"
        self.software_yaml = """version: "1.0.0.000"
components:
  main: "1.0.0.000"
  business: "release"
commits:
  main: "simos-old"
  business: "business-old"
date: "2026-06-01 10:00:00"
"""
        self._branch_names = branch_names or ["release"]
        self._tag_names = tag_names or []
        self.fail_create_commit_status: int | None = None
        self._merge_requests: list[dict[str, Any]] = []
        self.created_branches: set[str] = set()
        self.open_merge_request_state = "opened"
        self.branch_commit = {
            "id": f"{repo_id}-new",
            "short_id": f"{repo_id}-new",
            "title": "fix release issue",
            "parent_ids": [],
        }

    def record(self, call: tuple[str, Any]) -> None:
        self.calls.append(call)
        if self.call_log is not None:
            self.call_log.append((self.repo_id, call))

    def project(self) -> dict[str, Any]:
        return {"id": self.repo_id}

    def branches(self, search: str = "") -> list[dict[str, Any]]:
        self.record(("branches", search))
        return [{"name": name, "commit": {"id": f"{self.repo_id}-{name}"}} for name in self._branch_names]

    def tags(self, search: str = "") -> list[dict[str, Any]]:
        self.record(("tags", search))
        return [{"name": name, "commit": {"id": f"{self.repo_id}-{name}"}} for name in self._tag_names]

    def branch_names(self) -> list[str]:
        self.record(("branch_names",))
        return self._branch_names

    def tag_names(self) -> list[str]:
        self.record(("tag_names",))
        return self._tag_names

    def branch(self, name: str) -> dict[str, Any]:
        self.record(("branch", name))
        return {"name": name, "commit": self.branch_commit}

    def get_file_text(self, file_path: str, ref: str) -> str:
        if file_path.startswith("ci/") and "publish" in file_path:
            return "SIMOS_CLOUD_RELATIVE --cloud-relative"
        self.record(("get_file_text", file_path, ref))
        if file_path == "version.info" and self.version_info is not None:
            return self.version_info
        if file_path == "pkg.info":
            return self.pkg_info
        if file_path == "software.yaml":
            return self.software_yaml
        raise server.GitLabError("missing", status=404, payload={})

    def file_exists(self, file_path: str, ref: str) -> bool:
        self.record(("file_exists", file_path, ref))
        return file_path == "version.info" and self.version_info is not None

    def create_commit(self, branch: str, commit_message: str, actions: list[dict[str, str]]) -> dict[str, Any]:
        self.record(("create_commit", branch, commit_message, actions))
        if self.fail_create_commit_status:
            raise server.GitLabError("commit api failed", status=self.fail_create_commit_status, payload={})
        return {"id": f"{self.repo_id}-version-commit", "short_id": "version"}

    def update_file(self, file_path: str, branch: str, content: str, commit_message: str) -> dict[str, Any]:
        self.record(("update_file", file_path, branch, content, commit_message))
        self.branch_commit = {
            "id": f"{self.repo_id}-file-update-commit",
            "short_id": "file-update",
            "title": commit_message,
            "parent_ids": [self.branch_commit["id"]],
        }
        return {"file_path": file_path, "branch": branch}

    def create_tag(self, tag_name: str, ref: str, message: str = "") -> dict[str, Any]:
        self.record(("create_tag", tag_name, ref, message))
        return {"name": tag_name, "target": ref}

    def delete_tag(self, tag_name: str) -> dict[str, Any]:
        self.record(("delete_tag", tag_name))
        self._tag_names = [name for name in self._tag_names if name != tag_name]
        return {"name": tag_name, "deleted": True}

    def create_branch(self, branch: str, ref: str) -> dict[str, Any]:
        self.record(("create_branch", branch, ref))
        self.created_branches.add(branch)
        return {"name": branch, "ref": ref}

    def opened_merge_requests(self, source_branch: str, target_branch: str) -> list[dict[str, Any]]:
        self.record(("opened_merge_requests", source_branch, target_branch))
        return [item for item in self._merge_requests if item["source_branch"] == source_branch and item["target_branch"] == target_branch and item.get("state") == "opened"]

    def merge_requests(self, source_branch: str, target_branch: str, state: str = "all") -> list[dict[str, Any]]:
        self.record(("merge_requests", source_branch, target_branch, state))
        if self._merge_requests:
            return [
                item
                for item in self._merge_requests
                if item["source_branch"] == source_branch
                and item["target_branch"] == target_branch
                and (state == "all" or item.get("state") == state)
            ]
        return []

    def create_merge_request(self, source_branch: str, target_branch: str, title: str) -> dict[str, Any]:
        self.record(("create_merge_request", source_branch, target_branch, title))
        existing = self.opened_merge_requests(source_branch, target_branch)
        if existing:
            existing[0]["_reused"] = True
            return existing[0]
        item = {
            "iid": 7,
            "source_branch": source_branch,
            "target_branch": target_branch,
            "title": title,
            "state": self.open_merge_request_state,
            "web_url": f"https://gitlab.example/{self.repo_id}/-/merge_requests/7",
        }
        self._merge_requests.append(item)
        return item

    def accept_merge_request(self, iid: int) -> dict[str, Any]:
        self.record(("accept_merge_request", iid))
        return next(item for item in self._merge_requests if item.get("iid") == iid)


class TagVersionUpdateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.version_settings_tmp = tempfile.TemporaryDirectory()
        self.original_version_settings_path = server.VERSION_SETTINGS_PATH
        server.VERSION_SETTINGS_PATH = Path(self.version_settings_tmp.name) / "version-settings.json"
        self.business_repo = RepositoryConfig(
            id="business",
            name="business",
            base_url="https://gitlab.example",
            project="group/business",
            token_env="GITLAB_TOKEN",
            submodule_path="src/business",
        )
        self.workbench_repo = RepositoryConfig(
            id="gitops-workbench",
            name="gitops-workbench",
            base_url="https://gitlab.example",
            project="group/gitops-workbench",
            token_env="GITLAB_TOKEN",
            submodule_path="src/workbench",
        )
        self.simos_repo = RepositoryConfig(
            id="simos",
            name="simos",
            base_url="https://gitlab.example",
            project="group/simos",
            token_env="GITLAB_TOKEN",
        )
        self.call_log: list[tuple[str, tuple[str, Any]]] = []
        self.business_client = FakeClient("business", version_info=None, call_log=self.call_log)
        self.workbench_client = FakeClient("gitops-workbench", version_info=None, call_log=self.call_log)
        self.simos_client = FakeClient("simos", version_info=VERSION_INFO, call_log=self.call_log)
        self.simos_client.pkg_info = """simos_branch:fix
business_branch:fix
localization_branch:fix
mapengine_branch:fix
perception_branch:fix
pnc_branch:fix
version:1.0.0
"""
        self.app = server.GitOpsApp(
            FakeStore([self.business_repo, self.workbench_repo, self.simos_repo]),
            server.AuthManager.from_environment(),
        )
        self.clients = {
            "business": self.business_client,
            "gitops-workbench": self.workbench_client,
            "simos": self.simos_client,
        }
        self.app.client_for = lambda repo: self.clients[repo.id]  # type: ignore[method-assign]

    def tearDown(self) -> None:
        server.VERSION_SETTINGS_PATH = self.original_version_settings_path
        self.version_settings_tmp.cleanup()

    def add_localization_component(self) -> tuple[RepositoryConfig, FakeClient]:
        """Add a real business component; the Workbench CI repo is not one."""
        repository = RepositoryConfig(
            id="localization",
            name="localization",
            base_url="https://gitlab.example",
            project="group/localization",
            token_env="GITLAB_TOKEN",
            submodule_path="src/localization",
        )
        client = FakeClient("localization", version_info=None, call_log=self.call_log)
        self.app.store.repos = [self.business_repo, repository, self.workbench_repo, self.simos_repo]
        self.clients[repository.id] = client
        return repository, client

    def test_update_version_is_only_allowed_for_all_repositories_scope(self) -> None:
        with self.assertRaisesRegex(ValueError, "只能在全部启用仓库"):
            self.app.create_tag(
                {
                    "repository_ids": ["simos"],
                    "ref": "release",
                    "tag_name": "release-20260615100000",
                    "message": "candidate build",
                    "update_version": True,
                }
            )

    def test_legacy_write_target_fields_are_rejected_for_every_operation(self) -> None:
        legacy_payloads = [
            (self.app.create_release, {"scope": "all", "ref": "release"}),
            (self.app.create_feature, {"repository_id": "business", "ticket": "TASK1", "desc": "login", "ref": "release"}),
            (self.app.create_bugfix, {"repo_id": "business", "version": "V1.0.0", "ref": "release"}),
            (self.app.create_tag, {"scope": "all", "ref": "release", "tag_name": "release-old", "message": "legacy"}),
            (self.app.delete_tags, {"repository_id": "business", "tags": "legacy"}),
        ]
        for operation, payload in legacy_payloads:
            with self.subTest(operation=operation.__name__), self.assertRaisesRegex(ValueError, "旧 scope/repository_id"):
                operation(payload)

    def test_bump_version_preserves_last_segment_zero_padding(self) -> None:
        self.assertEqual(server.bump_version("3.1.21.063"), "3.1.21.064")

    def test_default_tag_name_uses_source_version_and_minute_stamp(self) -> None:
        self.assertEqual(branch_policy.default_tag_name("fix", "3.1.22.046", "202606241430"), "fix_3.1.22.046_202606241430")
        self.assertEqual(
            branch_policy.default_tag_name("bugfix/V3.1.23.0", "3.1.23.046", "202606241430"),
            "bugfix-V3.1.23.0_3.1.23.046_202606241430",
        )

    def test_version_rule_uses_update_version_component_revisions(self) -> None:
        self.assertEqual(server.version_from_changed_components("3.1.21.063", ["business"]), "3.1.21.064")
        self.assertEqual(server.version_from_changed_components("3.1.22.0", ["simos", "business"], package_version="3.1.22.0"), "3.1.22.02")
        self.assertEqual(server.version_from_changed_components("3.1.22.0", ["mapengine", "perception"]), "3.1.22.024")
        self.assertEqual(
            server.version_from_changed_components(
                "3.1.22.055",
                ["simos", "business", "localization", "mapengine", "pnc"],
                package_version="3.1.22.0",
            ),
            "3.1.22.046",
        )
        self.assertEqual(
            server.version_from_changed_components(
                "3.1.22.055",
                ["simos", "business", "localization", "mapengine", "pnc"],
                '""',
                package_version="3.1.22.0",
            ),
            "3.1.22.046",
        )
        self.assertEqual(
            server.version_from_changed_components(
                "3.1.22.055",
                ["simos", "business", "localization", "mapengine", "pnc"],
                package_version="3.1.23.0",
            ),
            "3.1.23.046",
        )
        self.assertEqual(
            server.version_from_changed_components("3.1.22.0", ["simos", "business", "localization", "mapengine", "perception", "pnc"]),
            "3.1.22.063",
        )

    def test_submodule_path_mapping_skips_simos_main_component(self) -> None:
        refs = {
            "simos": {"ref": "release", "commit_id": "simos-new"},
            "business": {"ref": "release", "commit_id": "business-new"},
            "localization": {"ref": "release", "commit_id": "localization-new"},
        }

        self.assertEqual(
            server.submodule_update_paths(refs),
            {
                "business": "src/business",
                "localization": "src/localization",
            },
        )

    def test_submodule_path_mapping_uses_dynamic_repository_paths(self) -> None:
        refs = {
            "costmap_node": {"ref": "fix", "commit_id": "costmap-new", "submodule_path": "src/costmap_node"},
            "laser_filter": {"ref": "fix", "commit_id": "laser-new", "submodule_path": "src/laser_filter"},
        }
        self.assertEqual(
            server.submodule_update_paths(refs),
            {"costmap_node": "src/costmap_node", "laser_filter": "src/laser_filter"},
        )

    def test_remote_software_yaml_is_release_version_source(self) -> None:
        self.simos_client.software_yaml = 'version: "3.1.24.020"\ncomponents:\n'
        self.assertEqual(server.software_yaml_version(self.simos_client, "fix"), "3.1.24.020")

    def test_remote_software_yaml_version_rejects_missing_version(self) -> None:
        self.simos_client.software_yaml = "components:\n"
        with self.assertRaisesRegex(ValueError, "software.yaml.*version"):
            server.software_yaml_version(self.simos_client, "fix")

    def test_new_enabled_components_receive_deterministic_version_revision_bits(self) -> None:
        self.assertEqual(
            server.dynamic_version_from_changed_components("3.1.24.020", ["costmap_node", "laser_filter"]),
            "3.1.24.192",
        )

    def test_component_change_detection_compares_software_yaml_commits(self) -> None:
        baseline = server.software_yaml_component_commits(
            """version: \"3.1.24.020\"
commits:
  main: \"simos-old\"
  business: \"business-old\"
  costmap_node: \"costmap-old\"
"""
        )
        resolutions = [
            {"component": "simos", "commit_id": "simos-old"},
            {"component": "business", "commit_id": "business-new"},
            {"component": "costmap_node", "commit_id": "costmap-old"},
        ]

        self.assertEqual(server.changed_components_from_software_baseline(resolutions, baseline), ["business"])

    def test_component_change_detection_ignores_simos_main_commit(self) -> None:
        baseline = server.software_yaml_component_commits(
            """version: \"3.1.24.020\"
commits:
  main: \"simos-old\"
"""
        )

        self.assertEqual(
            server.changed_components_from_software_baseline(
                [{"component": "simos", "commit_id": "simos-new"}], baseline
            ),
            [],
        )

    def test_dynamic_component_bits_are_stable_repository_configuration(self) -> None:
        repositories = [
            RepositoryConfig(
                id="costmap_node",
                name="costmap_node",
                base_url="https://gitlab.example",
                project="group/costmap_node",
                revision_bit=64,
            ),
            RepositoryConfig(
                id="laser_filter",
                name="laser_filter",
                base_url="https://gitlab.example",
                project="group/laser_filter",
                revision_bit=128,
            ),
        ]

        self.assertEqual(server.repository_revision_bits(repositories), {"costmap_node": 64, "laser_filter": 128})
        self.assertEqual(
            server.dynamic_version_from_changed_components("3.1.24.020", ["laser_filter"], {"laser_filter": 128}),
            "3.1.24.148",
        )

    def test_new_repository_receives_and_preserves_next_revision_bit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = RepositoryStore(Path(directory) / "repositories.json", [])
            created = store.add(
                {
                    "id": "costmap_node",
                    "name": "costmap_node",
                    "base_url": "https://gitlab.example",
                    "project": "group/costmap_node",
                }
            )
            updated = store.update("costmap_node", {"name": "costmap node"})

            self.assertEqual(created.revision_bit, 64)
            self.assertEqual(updated.revision_bit, 64)
            self.assertEqual(store.get("costmap_node").revision_bit, 64)

    def test_config_repository_does_not_consume_a_component_revision_bit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = RepositoryStore(Path(directory) / "repositories.json", [])
            config = store.add(
                {
                    "id": "config",
                    "name": "config",
                    "base_url": "https://gitlab.example",
                    "project": "OS/config",
                }
            )
            component = store.add(
                {
                    "id": "costmap_node",
                    "name": "costmap_node",
                    "base_url": "https://gitlab.example",
                    "project": "group/costmap_node",
                }
            )

            self.assertEqual(config.revision_bit, 0)
            self.assertEqual(component.revision_bit, 64)

    def test_single_repository_tag_without_version_info_falls_back_to_simos_version(self) -> None:
        with mock.patch.object(server, "default_tag_name", side_effect=lambda ref, version: f"{ref}_{version}_DATE"):
            result = self.app.create_tag(
                {
                    "repository_ids": ["business"],
                    "ref": "release",
                    "message": "candidate build",
                }
            )

        self.assertTrue(result["ok"])
        self.assertEqual(
            next(call for call in self.business_client.calls if call[0] == "create_tag"),
            ("create_tag", "release_1.0.0_DATE", "release", "candidate build"),
        )

    def test_all_repository_update_version_autogenerates_tag_name_from_planned_version(self) -> None:
        with mock.patch.object(server, "default_tag_name", side_effect=lambda ref, version: f"{ref}_{version}_DATE"):
            result = self.app.create_tag(
                {
                    "repository_ids": ["simos", "business"],
                    "ref": "release",
                    "message": "candidate build",
                    "update_version": True,
                }
            )

        self.assertFalse(result["ok"])
        self.assertEqual(result["phase"], "waiting_version_mr")
        self.assertEqual(result["tag_name"], "release_V1.0.02_DATE")

    def test_fix_source_uses_v_version_prefix(self) -> None:
        for client in (self.business_client, self.workbench_client, self.simos_client):
            client._branch_names.append("fix")
        with mock.patch.object(server, "default_tag_name", side_effect=lambda ref, version: f"{ref}_{version}_DATE"):
            result = self.app.create_tag(
                {
                    "repository_ids": ["simos", "business"],
                    "ref": "fix",
                    "message": "candidate build",
                    "update_version": True,
                }
            )

        self.assertFalse(result["ok"])
        self.assertEqual(result["tag_name"], "fix_V1.0.02_DATE")
        version_commit = next(call for call in self.simos_client.calls if call[0] == "create_commit")
        version_action = next(action for action in version_commit[3] if action["file_path"] == "version.info")
        self.assertIn("Version:V1.0.02", version_action["content"])

    def test_manual_t_version_prefix_is_written_to_version_files(self) -> None:
        result = self.app.create_tag(
            {
                "repository_ids": ["simos", "business"],
                "ref": "release",
                "tag_name": "release_T1.0.02_202606151000",
                "message": "custom build",
                "update_version": True,
                "version_prefix": "T",
            }
        )

        self.assertFalse(result["ok"])
        version_commit = next(call for call in self.simos_client.calls if call[0] == "create_commit")
        actions = version_commit[3]
        version_action = next(action for action in actions if action["file_path"] == "version.info")
        software_action = next(action for action in actions if action["file_path"] == "software.yaml")
        self.assertIn("Version:T1.0.02", version_action["content"])
        self.assertIn('version: "T1.0.02"', software_action["content"])

    def test_delete_tags_deletes_requested_tags_in_single_repository(self) -> None:
        self.business_client._tag_names = ["release-20260615100000", "fix-20260615110000", "keep-me"]

        result = self.app.delete_tags(
            {
                "repository_ids": ["business"],
                "tags": "release-20260615100000\nfix-20260615110000",
            }
        )

        self.assertTrue(result["ok"])
        deleted = result["results"][0]["result"]["deleted_tags"]
        self.assertEqual([item["name"] for item in deleted], ["release-20260615100000", "fix-20260615110000"])
        self.assertEqual(result["results"][0]["result"]["missing_tags"], [])
        self.assertEqual(self.business_client._tag_names, ["keep-me"])

    def test_delete_tags_reports_missing_tags_across_repositories(self) -> None:
        self.business_client._tag_names = ["release-20260615100000"]
        self.simos_client._tag_names = ["keep-me"]

        result = self.app.delete_tags(
            {
                "repository_ids": ["simos", "business"],
                "tags": "release-20260615100000\nfix-20260615110000",
            }
        )

        self.assertFalse(result["ok"])
        by_repo = {item["repository"]["id"]: item for item in result["results"]}
        self.assertEqual([item["name"] for item in by_repo["business"]["result"]["deleted_tags"]], ["release-20260615100000"])
        self.assertEqual(by_repo["business"]["result"]["missing_tags"], ["fix-20260615110000"])
        self.assertEqual(by_repo["simos"]["result"]["missing_tags"], ["release-20260615100000", "fix-20260615110000"])

    def test_delete_tags_accepts_tag_arrays(self) -> None:
        self.business_client._tag_names = ["release-20260615100000", "fix-20260615110000"]

        result = self.app.delete_tags(
            {
                "repository_ids": ["business"],
                "tags": ["release-20260615100000", "fix-20260615110000"],
            }
        )

        self.assertTrue(result["ok"])
        self.assertEqual(self.business_client._tag_names, [])

    def test_all_repository_tag_creates_simos_version_mr_before_any_tag(self) -> None:
        result = self.app.create_tag(
            {
                "repository_ids": ["simos", "business"],
                "ref": "release",
                "tag_name": "release-20260615100000",
                "message": "candidate build",
                "update_version": True,
            }
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["phase"], "waiting_version_mr")
        self.assertEqual(result["tag_name"], "release-20260615100000")
        self.assertTrue(result["blocked"])
        business_call_names = [call[0] for call in self.business_client.calls]
        workbench_call_names = [call[0] for call in self.workbench_client.calls]
        simos_call_names = [call[0] for call in self.simos_client.calls]

        self.assertNotIn("get_file_text", business_call_names)
        self.assertNotIn("create_commit", business_call_names)
        self.assertNotIn("get_file_text", workbench_call_names)
        self.assertNotIn("create_commit", workbench_call_names)
        self.assertNotIn("create_tag", business_call_names)
        self.assertNotIn("create_tag", workbench_call_names)
        self.assertNotIn("create_tag", simos_call_names)

        branch_call = next(call for call in self.simos_client.calls if call[0] == "create_branch")
        self.assertEqual(branch_call, ("create_branch", "automation/version-info/release-20260615100000", "release"))
        version_commit = next(call for call in self.simos_client.calls if call[0] == "create_commit")
        self.assertEqual(version_commit[1], "automation/version-info/release-20260615100000")
        self.assertEqual(version_commit[2], "Update version info before tag release-20260615100000")
        action_paths = [action["file_path"] for action in version_commit[3]]
        self.assertEqual(action_paths, ["version.info", "software.yaml"])
        self.assertEqual(
            next(call for call in self.simos_client.calls if call[0] == "create_merge_request"),
            (
                "create_merge_request",
                "automation/version-info/release-20260615100000",
                "release",
                "Update version info before tag release-20260615100000",
            ),
        )

        actions = version_commit[3]
        version_action = next(action for action in actions if action["file_path"] == "version.info")
        self.assertIn("Version:V1.0.02", version_action["content"])
        self.assertIn("simos_commitid:simos-new", version_action["content"])
        self.assertIn("business_commitid:business-new", version_action["content"])
        self.assertIn("simos_branch:release-20260615100000", version_action["content"])
        self.assertIn("business_branch:release-20260615100000", version_action["content"])
        software_action = next(action for action in actions if action["file_path"] == "software.yaml")
        self.assertIn('version: "V1.0.02"', software_action["content"])
        self.assertIn('business: "release-20260615100000"', software_action["content"])
        self.assertNotIn("pkg.info", result["version_update"]["files"])
        self.assertEqual(result["merge_request"]["state"], "opened")

    def test_direct_all_scope_tag_waits_for_version_mr_without_auto_merge_metadata(self) -> None:
        result = self.app.create_tag(
            {
                "repository_ids": ["simos", "business"],
                "ref": "release",
                "tag_name": "release-20260615100000",
                "message": "candidate build",
                "update_version": True,
            }
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["phase"], "waiting_version_mr")
        self.assertFalse(result.get("auto_merge_version_mr", False))
        self.assertNotIn("version_merge", result)
        self.assertNotIn("run", result)
        self.assertNotIn("accept_merge_request", [call[0] for call in self.simos_client.calls])

    def test_all_repository_tag_uses_manual_base_version_and_saves_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            original_settings_path = server.VERSION_SETTINGS_PATH
            server.VERSION_SETTINGS_PATH = Path(tmp) / "version-settings.json"
            try:
                result = self.app.create_tag(
                    {
                        "repository_ids": ["simos", "business"],
                        "ref": "release",
                        "tag_name": "release-20260615100000",
                        "message": "candidate build",
                        "update_version": True,
                        "base_version": "1.1.0",
                    }
                )
                version_commit = next(call for call in self.simos_client.calls if call[0] == "create_commit")
                version_action = next(action for action in version_commit[3] if action["file_path"] == "version.info")

                self.assertIn("Version:V1.1.02", version_action["content"])
                self.assertEqual(result["version_update"]["base_version"], "1.1.0")
                self.assertEqual(self.app.public_config()["version_update"]["base_version"], "1.1.0")
            finally:
                server.VERSION_SETTINGS_PATH = original_settings_path

    def test_all_repository_tag_waits_for_merged_version_mr_then_tags_all_repositories(self) -> None:
        self.simos_client.version_info = CURRENT_VERSION_INFO
        self.simos_client._merge_requests = [
            {
                "iid": 7,
                "source_branch": "automation/version-info/release-20260615100000",
                "target_branch": "release",
                "title": "Update version info before tag release-20260615100000",
                "state": "merged",
                "web_url": "https://gitlab.example/simos/-/merge_requests/7",
            }
        ]
        self.simos_client.branch_commit = {
            "id": "version-head",
            "short_id": "version-head",
            "title": "Merge branch automation/version-info/release-20260615100000",
            "parent_ids": ["simos-new"],
        }

        result = self.app.create_tag(
            {
                "repository_ids": ["simos", "business"],
                "ref": "release",
                "tag_name": "release-20260615100000",
                "message": "candidate build",
                "update_version": True,
                "version_update_branch": "automation/version-info/release-20260615100000",
            }
        )

        self.assertTrue(result["ok"])
        self.assertEqual(result["phase"], "execute")
        self.assertNotIn("create_commit", [call[0] for call in self.simos_client.calls])
        business_tag = next(call for call in self.business_client.calls if call[0] == "create_tag")
        simos_tag = next(call for call in self.simos_client.calls if call[0] == "create_tag")
        self.assertEqual(business_tag, ("create_tag", "release-20260615100000", "release", "candidate build"))
        self.assertEqual(simos_tag, ("create_tag", "release-20260615100000", "version-head", "candidate build"))
        self.assertFalse(any(call[0] == "create_tag" for call in self.workbench_client.calls))

    def test_closed_version_mr_terminates_pending_tag_workflow(self) -> None:
        self.simos_client._merge_requests = [
            {
                "iid": 7,
                "source_branch": "automation/version-info/release-20260615100000",
                "target_branch": "release",
                "title": "Update version info before tag release-20260615100000",
                "state": "closed",
                "web_url": "https://gitlab.example/simos/-/merge_requests/7",
            }
        ]

        result = self.app.create_tag(
            {
                "repository_ids": ["simos", "business"],
                "ref": "release",
                "tag_name": "release-20260615100000",
                "message": "candidate build",
                "update_version": True,
            }
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["phase"], "version_update_aborted")
        self.assertTrue(result["terminated"])
        self.assertIn("已终止发版或打 Tag 流程", result["message"])
        self.assertNotIn("create_tag", [call[0] for call in self.simos_client.calls])

    def test_version_mr_is_created_when_non_simos_component_changed(self) -> None:
        self.simos_client.version_info = SIMOS_CURRENT_VERSION_INFO

        result = self.app.create_tag(
            {
                "repository_ids": ["simos", "business"],
                "ref": "release",
                "tag_name": "release-20260615100000",
                "message": "candidate build",
                "update_version": True,
            }
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["phase"], "waiting_version_mr")
        version_commit = next(call for call in self.simos_client.calls if call[0] == "create_commit")
        version_action = next(action for action in version_commit[3] if action["file_path"] == "version.info")
        self.assertIn("Version:V1.0.1", version_action["content"])
        self.assertIn("business_commitid:business-new", version_action["content"])

    def test_version_update_uses_tag_name_not_source_branch_in_software_yaml_and_version_info(self) -> None:
        self.simos_client._branch_names = ["fix", "release"]
        self.business_client._branch_names = ["fix", "release"]
        self.workbench_client._branch_names = ["fix", "release"]

        result = self.app.create_tag(
            {
                "repository_ids": ["simos", "business"],
                "ref": "fix",
                "tag_name": "fix_3.1.22.046_202606241430",
                "message": "fix build",
                "update_version": True,
            }
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["phase"], "waiting_version_mr")
        version_commit = next(call for call in self.simos_client.calls if call[0] == "create_commit")
        actions = version_commit[3]
        version_action = next(action for action in actions if action["file_path"] == "version.info")
        software_action = next(action for action in actions if action["file_path"] == "software.yaml")
        self.assertIn("simos_branch:fix_3.1.22.046_202606241430", version_action["content"])
        self.assertIn("business_branch:fix_3.1.22.046_202606241430", version_action["content"])
        self.assertNotIn("simos_branch:fix\n", version_action["content"])
        self.assertIn('business: "fix_3.1.22.046_202606241430"', software_action["content"])
        self.assertNotIn('business: "fix"', software_action["content"])

    def test_version_update_falls_back_to_file_api_when_commit_api_returns_500(self) -> None:
        self.skipTest("Direct release update is replaced by version MR flow.")
        self.simos_client.fail_create_commit_status = 500

        result = self.app.create_tag(
            {
                "repository_ids": ["simos", "business"],
                "ref": "release",
                "tag_name": "release-20260615100000",
                "message": "candidate build",
                "update_version": True,
            }
        )

        self.assertTrue(result["ok"])
        simos_call_names = [call[0] for call in self.simos_client.calls]
        self.assertLess(simos_call_names.index("create_commit"), simos_call_names.index("update_file"))
        self.assertLess(simos_call_names.index("update_file"), simos_call_names.index("create_tag"))
        self.assertEqual(
            next(call for call in self.simos_client.calls if call[0] == "create_tag"),
            ("create_tag", "release-20260615100000", "simos-file-update-commit", "candidate build"),
        )

    def test_does_not_bump_again_when_branch_head_is_prior_version_update_commit(self) -> None:
        self.workbench_repo = RepositoryConfig(
            **{**self.workbench_repo.__dict__, "enabled": False}
        )
        self.app.store.repos = [self.business_repo, self.workbench_repo, self.simos_repo]
        self.simos_client.version_info = CURRENT_VERSION_INFO
        self.simos_client.branch_commit = {
            "id": "version-head",
            "short_id": "version-head",
            "title": "Update version info before tag release-20260614100000",
            "parent_ids": ["simos-new"],
        }

        result = self.app.create_tag(
            {
                "repository_ids": ["simos", "business"],
                "ref": "release",
                "tag_name": "release-20260615100000",
                "message": "candidate build",
                "update_version": True,
            }
        )

        simos_call_names = [call[0] for call in self.simos_client.calls]
        self.assertNotIn("create_commit", simos_call_names)
        self.assertEqual(
            next(call for call in self.simos_client.calls if call[0] == "create_tag"),
            ("create_tag", "release-20260615100000", "version-head", "candidate build"),
        )
        self.assertTrue(result["ok"])

    def test_skips_version_update_when_tag_version_matches_version_info(self) -> None:
        self.workbench_repo = RepositoryConfig(
            **{**self.workbench_repo.__dict__, "enabled": False}
        )
        self.app.store.repos = [self.business_repo, self.workbench_repo, self.simos_repo]
        self.simos_client.version_info = CURRENT_VERSION_INFO.replace("Version:1.0.0", "Version:V1.0.0")

        result = self.app.create_tag(
            {
                "repository_ids": ["simos", "business"],
                "ref": "release",
                "tag_name": "release_V1.0.0_202606151000",
                "message": "candidate build",
                "update_version": True,
            }
        )

        simos_call_names = [call[0] for call in self.simos_client.calls]
        self.assertNotIn("create_commit", simos_call_names)
        self.assertEqual(
            next(call for call in self.simos_client.calls if call[0] == "create_tag"),
            ("create_tag", "release_V1.0.0_202606151000", "simos-new", "candidate build"),
        )
        self.assertTrue(result["ok"])

    def test_tag_version_mismatch_forces_version_update_even_when_components_unchanged(self) -> None:
        self.workbench_repo = RepositoryConfig(
            **{**self.workbench_repo.__dict__, "enabled": False}
        )
        self.app.store.repos = [self.business_repo, self.workbench_repo, self.simos_repo]
        self.simos_client.version_info = CURRENT_VERSION_INFO

        result = self.app.create_tag(
            {
                "repository_ids": ["simos", "business"],
                "ref": "release",
                "tag_name": "release_V1.0.01_202606151000",
                "message": "candidate build",
                "update_version": True,
            }
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["phase"], "waiting_version_mr")
        version_commit = next(call for call in self.simos_client.calls if call[0] == "create_commit")
        version_action = next(action for action in version_commit[3] if action["file_path"] == "version.info")
        self.assertIn("Version:V1.0.01", version_action["content"])
        self.assertNotIn("create_tag", [call[0] for call in self.simos_client.calls])

    def test_present_simos_version_error_does_not_report_simos_as_disabled(self) -> None:
        self.simos_client.version_info = None

        result = self.app.create_tag(
            {
                "repository_ids": ["simos", "business"],
                "ref": "release",
                "tag_name": "release-20260615100000",
                "message": "candidate build",
                "update_version": True,
            }
        )

        self.assertFalse(result["ok"])
        errors = [item.get("error", "") for item in result["precheck"]]
        self.assertTrue(any("version.info 不存在" in error for error in errors))
        self.assertFalse(any("需要启用 simos 仓库" in error for error in errors))

    def test_common_refs_returns_only_refs_available_in_every_enabled_repository(self) -> None:
        self.business_client._branch_names = ["release", "feature/business_only", "bugfix/V1.0.0"]
        self.simos_client._branch_names = ["release", "feature/simos_only", "bugfix/V1.0.0"]
        self.workbench_client._branch_names = ["release", "feature/workbench_only", "bugfix/V1.0.0"]
        self.business_client._tag_names = ["v1", "business-only"]
        self.simos_client._tag_names = ["v1", "simos-only"]
        self.workbench_client._tag_names = ["v1", "workbench-only"]

        result = self.app.common_refs()

        self.assertEqual([item["name"] for item in result["branches"]], ["bugfix/V1.0.0", "release"])
        self.assertEqual([item["name"] for item in result["tags"]], ["v1"])

    def test_overview_lists_all_business_repositories_without_a_current_repository(self) -> None:
        self.business_client._branch_names = ["release", "feature/business_login"]
        self.simos_client._branch_names = ["release", "feature/simos_login"]
        self.business_client._tag_names = ["business-v1"]
        self.simos_client._tag_names = ["simos-v1"]

        branches = self.app.branches("")
        tags = self.app.tags("")

        self.assertIsNone(branches["repository"])
        self.assertEqual({item["repository_id"] for item in branches["branches"]}, {"business", "simos"})
        self.assertEqual({item["repository_id"] for item in tags["tags"]}, {"business", "simos"})
        index = (server.STATIC_ROOT / "index.html").read_text(encoding="utf-8")
        app_js = (server.STATIC_ROOT / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("overviewRepositorySelect", index)
        self.assertNotIn("currentRepositoryId", app_js)
        self.assertIn('id="overviewRepositoryFilter"', index)
        self.assertIn("filterOverviewByRepository", app_js)

    def test_feature_release_resolves_each_component_or_falls_back_to_release(self) -> None:
        _, localization_client = self.add_localization_component()
        self.simos_client._branch_names = ["release", "feature/ABC"]
        self.business_client._branch_names = ["release", "feature/ABC"]
        localization_client._branch_names = ["release"]

        resolutions = self.app.resolve_full_release_components("feature/ABC")

        by_repository = {item["repository_id"]: item for item in resolutions}
        self.assertEqual(by_repository["simos"]["resolved_ref"], "feature/ABC")
        self.assertEqual(by_repository["simos"]["resolution"], "simos_source")
        self.assertEqual(by_repository["business"]["resolved_ref"], "feature/ABC")
        self.assertEqual(by_repository["business"]["resolution"], "requested_ref")
        self.assertEqual(by_repository["localization"]["resolved_ref"], "release")
        self.assertEqual(by_repository["localization"]["resolution"], "fallback_release")
        self.assertEqual(by_repository["localization"]["commit_id"], "localization-new")

    def test_feature_release_resolves_missing_component_to_selected_fallback_ref(self) -> None:
        _, localization_client = self.add_localization_component()
        self.simos_client._branch_names = ["release", "feature/ABC"]
        self.business_client._branch_names = ["release", "feature/ABC"]
        localization_client._branch_names = ["release", "bugfix/V1.2.3"]

        resolutions = self.app.resolve_full_release_components("feature/ABC", "bugfix/V1.2.3")

        by_repository = {item["repository_id"]: item for item in resolutions}
        self.assertEqual(by_repository["localization"]["resolved_ref"], "bugfix/V1.2.3")
        self.assertEqual(by_repository["localization"]["resolution"], "fallback_ref")

    def test_feature_release_fails_when_selected_fallback_ref_is_missing(self) -> None:
        _, localization_client = self.add_localization_component()
        self.simos_client._branch_names = ["release", "feature/ABC"]
        self.business_client._branch_names = ["release", "feature/ABC"]
        localization_client._branch_names = ["release"]

        with self.assertRaisesRegex(ValueError, "localization.*回退分支不存在：bugfix/V1.2.3"):
            self.app.resolve_full_release_components("feature/ABC", "bugfix/V1.2.3")

    def test_feature_release_fails_when_missing_component_has_no_release(self) -> None:
        _, localization_client = self.add_localization_component()
        self.simos_client._branch_names = ["release", "feature/ABC"]
        self.business_client._branch_names = ["release", "feature/ABC"]
        localization_client._branch_names = []

        with self.assertRaisesRegex(ValueError, "release 分支不存在"):
            self.app.resolve_full_release_components("feature/ABC")

    def test_simos_source_ref_is_still_required(self) -> None:
        self.simos_client._branch_names = ["fix"]
        self.business_client._branch_names = ["release"]
        self.workbench_client._branch_names = ["release"]

        with self.assertRaisesRegex(ValueError, "simos 不存在来源分支：fix_otaEnvVi"):
            self.app.resolve_full_release_components("fix_otaEnvVi")

    def test_non_simos_missing_requested_ref_falls_back_to_selected_ref(self) -> None:
        self.simos_client._branch_names = ["fix_otaEnvVi"]
        self.business_client._branch_names = ["release"]
        self.workbench_client._branch_names = ["release"]

        resolutions = self.app.resolve_full_release_components("fix_otaEnvVi", "release")

        by_repository = {item["repository_id"]: item for item in resolutions}
        self.assertEqual(by_repository["simos"]["resolved_ref"], "fix_otaEnvVi")
        self.assertEqual(by_repository["business"]["resolved_ref"], "release")
        self.assertEqual(by_repository["business"]["resolution"], "fallback_release")

    def test_feature_release_version_plan_uses_the_snapshotted_fallback_commit(self) -> None:
        _, localization_client = self.add_localization_component()
        self.simos_client._branch_names = ["release", "feature/ABC"]
        self.business_client._branch_names = ["release", "feature/ABC"]
        localization_client._branch_names = ["release"]
        resolutions = self.app.resolve_full_release_components("feature/ABC")
        fallback = next(item for item in resolutions if item["repository_id"] == "localization")
        fallback["commit_id"] = "release-commit-captured-before-mr"

        result = self.app.create_tag(
            {
                "repository_ids": ["simos", "business", "localization"],
                "ref": "feature/ABC",
                "tag_name": "feature-ABC_F1.0.2_202607281000",
                "message": "feature build",
                "update_version": True,
                "component_resolutions": resolutions,
            }
        )

        self.assertEqual(result["phase"], "waiting_version_mr")
        precheck = {item["repository"]["id"]: item["context"] for item in result["precheck"]}
        self.assertEqual(precheck["localization"]["ref"], "release")
        self.assertEqual(precheck["localization"]["ref_commit_id"], "release-commit-captured-before-mr")

    def test_feature_release_plan_uses_fallback_snapshot_when_calculating_version(self) -> None:
        _, localization_client = self.add_localization_component()
        self.simos_client.version_info = VERSION_INFO.replace("Version:1.0.0", "Version:V3.1.24.020")
        self.simos_client._branch_names = ["release", "feature/release_multifloor"]
        self.business_client._branch_names = ["release", "feature/release_multifloor"]
        localization_client._branch_names = ["release"]

        original_branch = localization_client.branch

        def branch_with_only_release(name: str) -> dict[str, Any]:
            if name != "release":
                raise server.GitLabError("Branch Not Found", status=404, payload={})
            return original_branch(name)

        with mock.patch.object(localization_client, "branch", side_effect=branch_with_only_release):
            plan = self.app.resolve_release_plan(
                {**server.DEFAULT_SCHEDULE, "id": "feature-release", "default_ref": "feature/release_multifloor"},
                now="2026-07-04T16:00:00+08:00",
            )

        fallback = next(item for item in plan["component_resolutions"] if item["repository_id"] == "localization")
        self.assertEqual(fallback["resolved_ref"], "release")

    def test_version_fallbacks_are_isolated_by_exact_source_branch(self) -> None:
        server.save_version_settings({"base_versions": {"fix": "3.1.24.020"}})
        server.save_version_settings({"base_versions": {"release": "3.2.0.0", "feature/ABC": "3.2.0.1"}})

        settings = server.load_version_settings()

        self.assertEqual(settings["base_versions"]["fix"], "3.1.24.020")
        self.assertEqual(settings["base_versions"]["release"], "3.2.0.0")
        self.assertEqual(settings["base_versions"]["feature/ABC"], "3.2.0.1")

    def test_default_tag_version_uses_only_the_requested_branch_fallback(self) -> None:
        self.simos_client.version_info = None
        server.save_version_settings(
            {"base_versions": {"fix": "3.1.24.020", "feature/ABC": "3.2.0.1"}}
        )

        self.assertEqual(
            self.app.default_tag_version_for_request({"repository_ids": ["simos", "business"]}, "feature/ABC", False, ""),
            "3.2.0.1",
        )
        self.assertEqual(
            self.app.default_tag_version_for_request({"repository_ids": ["simos", "business"]}, "fix", False, ""),
            "3.1.24.020",
        )

    def test_render_pkg_info_preserves_existing_branch_lines(self) -> None:
        previous_pkg_info = """simos_branch:fix
business_branch:fix
localization_branch:fix
mapengine_branch:fix
perception_branch:fix
pnc_branch:fix
version:3.1.21.0
"""

        result = server.render_pkg_info("3.1.22.055", previous_pkg_info)

        self.assertEqual(
            result,
            """simos_branch:fix
business_branch:fix
localization_branch:fix
mapengine_branch:fix
perception_branch:fix
pnc_branch:fix
version:3.1.22.0
""",
        )

    def test_git_version_commit_clones_into_empty_child_directory(self) -> None:
        git_client = server.GitLabClient(
            server.GitLabConfig(
                base_url="https://gitlab.example",
                project="group/simos",
                token="secret-token",
            )
        )
        target = server.OperationTarget(self.simos_repo, git_client)
        calls: list[tuple[list[str], str | None]] = []
        clone_target_state: dict[str, Any] = {}

        def fake_run_git(args: list[str], cwd: str | None, env: dict[str, str] | None = None) -> str:
            calls.append((args, cwd))
            if args[0] == "clone":
                clone_target = Path(args[-1])
                clone_target_state["target_name"] = clone_target.name
                clone_target_state["target_exists"] = clone_target.exists()
                clone_target_state["parent_entries"] = sorted(item.name for item in clone_target.parent.iterdir())
            if args[0] == "rev-parse":
                return "abcdef1234567890\n"
            return ""

        self.app.run_git = fake_run_git  # type: ignore[method-assign]

        result = self.app.commit_version_update_with_git(
            target,
            {
                "ref": "release",
                "actions": [
                    {"action": "update", "file_path": "version.info", "content": "Version:1.0.1\n"},
                    {"action": "update", "file_path": "pkg.info", "content": "version:1.0.0\n"},
                    {"action": "update", "file_path": "software.yaml", "content": 'version: "1.0.1"\n'},
                ],
                "component_refs": {
                    "business": {"ref": "release", "commit_id": "business-new", "submodule_path": "src/business"},
                },
            },
            "automation/version-info/release-20260615100000",
            "Update version info before tag release-20260615100000",
        )

        self.assertEqual(result["id"], "abcdef1234567890")
        self.assertEqual(clone_target_state["target_name"], "repo")
        self.assertFalse(clone_target_state["target_exists"])
        self.assertEqual(clone_target_state["parent_entries"], ["git-askpass.sh"])
        working_cwds = [cwd for args, cwd in calls if args[0] != "clone"]
        self.assertTrue(all(cwd and Path(cwd).name == "repo" for cwd in working_cwds))
        update_index_calls = [args for args, _cwd in calls if args[:1] == ["update-index"]]
        self.assertEqual(
            update_index_calls,
            [["update-index", "--add", "--cacheinfo", "160000", "business-new", "src/business"]],
        )

    def test_git_version_commit_updates_each_dynamic_submodule_path(self) -> None:
        git_client = server.GitLabClient(
            server.GitLabConfig(base_url="https://gitlab.example", project="group/simos", token="secret-token")
        )
        target = server.OperationTarget(self.simos_repo, git_client)
        calls: list[list[str]] = []

        def fake_run_git(args: list[str], cwd: str | None, env: dict[str, str] | None = None) -> str:
            calls.append(args)
            return "abcdef1234567890\n" if args[0] == "rev-parse" else ""

        self.app.run_git = fake_run_git  # type: ignore[method-assign]
        self.app.commit_version_update_with_git(
            target,
            {
                "ref": "fix",
                "actions": [{"action": "update", "file_path": "version.info", "content": "Version:1.0.0\n"}],
                "component_refs": {
                    "costmap_node": {"commit_id": "costmap-new", "submodule_path": "src/costmap_node"},
                    "laser_filter": {"commit_id": "laser-new", "submodule_path": "src/laser_filter"},
                },
            },
            "automation/feature-package/test",
            "test dynamic submodules",
        )
        self.assertEqual(
            [args for args in calls if args[0] == "update-index"],
            [
                ["update-index", "--add", "--cacheinfo", "160000", "costmap-new", "src/costmap_node"],
                ["update-index", "--add", "--cacheinfo", "160000", "laser-new", "src/laser_filter"],
            ],
        )


if __name__ == "__main__":
    unittest.main()
