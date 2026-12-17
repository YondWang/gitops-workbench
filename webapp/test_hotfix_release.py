import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import auth
import server
from repository_store import RepositoryConfig
from simulated_gitlab import SimulatedGitLabClient


BASE_TAG = "bugfix-V3.2_V3.2.8.056_202611091635"
BASE_VERSION = "V3.2.8.056"
HOTFIX_BRANCH = "hotfix/V3.2.8.056_extpkg"

VERSION_INFO = """Version:V3.2.8.056
NextVersion:""
PreVersion:V3.2.8.055

simos_commitid:simos-old
business_commitid:business-old

simos_branch:bugfix-V3.2_V3.2.8.056_202611091635
business_branch:bugfix-V3.2_V3.2.8.056_202611091635

Date:2026-11-09 16:35:00
"""


class HotfixStore:
    def __init__(self, repositories):
        self.repositories = repositories

    def list(self):
        return list(self.repositories)

    def enabled(self):
        return [repo for repo in self.repositories if repo.enabled]

    def get(self, repo_id):
        return next(repo for repo in self.repositories if repo.id == repo_id)


class HotfixClient:
    def __init__(self, repo_id, branches=None, tags=None, version_info=VERSION_INFO):
        self.repo_id = repo_id
        self.branch_map = copy.deepcopy(branches or {})
        self.tag_map = copy.deepcopy(tags or {})
        self.version_info = version_info
        self.calls = []
        self.created_branches = []
        self.protected_branches = []

    def project(self):
        self.calls.append(("project",))
        return {"id": self.repo_id}

    def branch_names(self):
        return list(self.branch_map)

    def branches(self, search=""):
        return [
            {"name": name, "commit": dict(item["commit"])}
            for name, item in self.branch_map.items()
            if not search or search in name
        ]

    def tags(self, search=""):
        return [
            {"name": name, "commit": dict(item["commit"])}
            for name, item in self.tag_map.items()
            if not search or search in name
        ]

    def branch(self, name):
        self.calls.append(("branch", name))
        if name not in self.branch_map:
            raise server.GitLabError(f"missing branch {name}", status=404, payload={})
        return {
            "name": name,
            "commit": dict(
                self.branch_map[name]["commit"],
                parent_ids=self.branch_map[name].get("parent_ids", []),
            ),
        }

    def get_file_text(self, file_path, ref):
        if file_path.startswith("ci/") and "publish" in file_path:
            return "SIMOS_CLOUD_RELATIVE --cloud-relative"
        self.calls.append(("get_file_text", file_path, ref))
        if self.repo_id == "simos" and file_path == server.VERSION_INFO_PATH and ref == HOTFIX_BRANCH:
            return self.version_info
        raise server.GitLabError("missing file", status=404, payload={})

    def create_branch(self, branch, ref):
        self.created_branches.append((branch, ref))
        self.branch_map[branch] = {"commit": {"id": f"{self.repo_id}-{branch}"}}
        return {"name": branch, "ref": ref}

    def protect_branch(self, branch, push_access_level, merge_access_level):
        self.protected_branches.append((branch, push_access_level, merge_access_level))
        return {"name": branch}


def make_app(*, simos_branches=None, business_branches=None, simos_tags=None, business_tags=None, simos_version_info=VERSION_INFO):
    repositories = [
        RepositoryConfig("simos", "simos", "https://gitlab.test", "OS/simos", True, "main"),
        RepositoryConfig(
            "business",
            "business",
            "https://gitlab.test",
            "group/business",
            True,
            "main",
            submodule_path="src/business",
        ),
    ]
    branch_default = {
        "release": {"commit": {"id": "release-commit"}},
        HOTFIX_BRANCH: {"commit": {"id": "fix-commit"}},
    }
    tag_default = {BASE_TAG: {"commit": {"id": "tag-commit"}}}
    clients = {
        "simos": HotfixClient(
            "simos",
            simos_branches if simos_branches is not None else branch_default,
            simos_tags if simos_tags is not None else tag_default,
            version_info=simos_version_info,
        ),
        "business": HotfixClient(
            "business",
            business_branches if business_branches is not None else branch_default,
            business_tags if business_tags is not None else tag_default,
        ),
    }
    app = server.GitOpsApp(HotfixStore(repositories), auth.AuthManager.from_environment(), dict(server.DEFAULT_CONFIG))
    app.client_for = lambda repo: clients[repo.id]  # type: ignore[method-assign]
    app.token_loaded = lambda repo: True  # type: ignore[method-assign]
    return app, clients


def release_payload(**overrides):
    payload = {
        "branch": HOTFIX_BRANCH,
        "base_tag": BASE_TAG,
        "cloud_category": "车机/CI自动构建",
        "config_matrix_enabled": True,
        "config_matrix": [
            {"config_ref": "SIMBOT_R6_A", "label": "360", "enabled": True},
            {"config_ref": "SIMBOT_R6_B", "label": "360s", "enabled": True},
        ],
        "config_ref": "",
        "ota_target_envs": [],
        "build_sim_package": False,
        "sim_test_target": "both",
        "sim_test_note": "",
    }
    payload.update(overrides)
    return payload


class HotfixVersionTest(unittest.TestCase):
    def test_parse_release_tag_extracts_tail_version(self):
        meta = server.parse_release_tag(BASE_TAG)

        self.assertIsNotNone(meta)
        self.assertEqual(meta["version"], BASE_VERSION)
        self.assertEqual(meta["stamp"], "202611091635")
        self.assertEqual(meta["source_slug"], "bugfix-V3.2")

    def test_parse_hotfix_release_tag(self):
        meta = server.parse_release_tag("hotfix-V3.2.8.056_extpkg_V3.2.8.057_202611131530")

        self.assertIsNotNone(meta)
        self.assertEqual(meta["version"], "V3.2.8.057")
        self.assertEqual(meta["source_slug"], "hotfix-V3.2.8.056_extpkg")

    def test_next_hotfix_version_bumps_fourth_part(self):
        self.assertEqual(server.hotfix_next_version(BASE_VERSION, set()), "V3.2.8.057")

    def test_next_hotfix_version_skips_used_versions(self):
        self.assertEqual(server.hotfix_next_version(BASE_VERSION, {"3.2.8.057"}), "V3.2.8.058")

    def test_next_hotfix_version_preserves_prefix(self):
        self.assertEqual(server.hotfix_next_version("F3.2.10.42", set()), "F3.2.10.43")

    def test_hotfix_branch_name(self):
        self.assertEqual(server.hotfix_branch_name(BASE_VERSION, "extpkg"), HOTFIX_BRANCH)
        self.assertEqual(server.hotfix_branch_base_version(HOTFIX_BRANCH), BASE_VERSION)


class RefNamespaceConflictTest(unittest.TestCase):
    def test_existing_parent_branch_blocks_hotfix_branch(self):
        self.assertEqual(
            server.ref_namespace_conflicts("hotfix/V3.2.5.011_test", {"hotfix"}),
            ["hotfix"],
        )

    def test_existing_sibling_hotfix_branch_is_allowed(self):
        self.assertEqual(
            server.ref_namespace_conflicts("hotfix/V3.2.5.011_test", {"hotfix/old"}),
            [],
        )

    def test_existing_child_branch_blocks_hotfix_branch(self):
        self.assertEqual(
            server.ref_namespace_conflicts(
                "hotfix/V3.2.5.011_test",
                {"hotfix/V3.2.5.011_test/child"},
            ),
            ["hotfix/V3.2.5.011_test/child"],
        )


class HotfixBranchTest(unittest.TestCase):
    def test_create_branch_on_all_repositories(self):
        branches = {"release": {"commit": {"id": "release-commit"}}}
        app, clients = make_app(simos_branches=branches, business_branches=branches)

        result = app.create_hotfix_branch({"base_tag": BASE_TAG, "description": "extpkg"})

        self.assertTrue(result["ok"])
        self.assertEqual(result["branch"], HOTFIX_BRANCH)
        for repo_id in ("simos", "business"):
            self.assertEqual(clients[repo_id].created_branches, [(HOTFIX_BRANCH, BASE_TAG)])
            self.assertEqual(
                clients[repo_id].protected_branches,
                [(HOTFIX_BRANCH, server.BRANCH_PROTECTION["hotfix"]["push_access_level"], server.BRANCH_PROTECTION["hotfix"]["merge_access_level"])],
            )

    def test_missing_tag_creates_nothing(self):
        app, clients = make_app(business_tags={})

        result = app.create_hotfix_branch({"base_tag": BASE_TAG, "description": "extpkg"})

        self.assertFalse(result["ok"])
        self.assertEqual(result["phase"], "precheck")
        self.assertEqual(clients["simos"].created_branches, [])
        self.assertEqual(clients["business"].created_branches, [])

    def test_existing_branch_at_tag_is_skipped(self):
        branches = {
            "release": {"commit": {"id": "release-commit"}},
            HOTFIX_BRANCH: {"commit": {"id": "tag-commit"}},
        }
        app, clients = make_app(simos_branches=branches, business_branches=branches)

        result = app.create_hotfix_branch({"base_tag": BASE_TAG, "description": "extpkg"})

        self.assertTrue(result["ok"])
        self.assertTrue(all(item.get("existed") for item in result["results"]))
        self.assertEqual(clients["simos"].created_branches, [])

    def test_existing_branch_off_tag_is_rejected(self):
        branches = {
            "release": {"commit": {"id": "release-commit"}},
            HOTFIX_BRANCH: {"commit": {"id": "other-commit"}},
        }
        app, clients = make_app(simos_branches=branches)

        result = app.create_hotfix_branch({"base_tag": BASE_TAG, "description": "extpkg"})

        self.assertFalse(result["ok"])
        self.assertEqual(clients["simos"].created_branches, [])

    def test_existing_hotfix_branch_namespace_conflict_is_reported(self):
        branches = {
            "release": {"commit": {"id": "release-commit"}},
            "hotfix": {"commit": {"id": "legacy-hotfix-commit"}},
        }
        app, clients = make_app(business_branches=branches)

        result = app.create_hotfix_branch({"base_tag": BASE_TAG, "description": "extpkg"})

        self.assertFalse(result["ok"])
        self.assertEqual(result["phase"], "precheck")
        business_result = next(item for item in result["results"] if item["repository"]["id"] == "business")
        self.assertFalse(business_result["ok"])
        self.assertIn("已存在分支 hotfix", business_result["error"])
        self.assertIn("来源 Tag", business_result["error"])
        self.assertEqual(clients["simos"].created_branches, [])
        self.assertEqual(clients["business"].created_branches, [])


class HotfixPlanTest(unittest.TestCase):
    def test_preview_computes_next_version_and_tag(self):
        app, _ = make_app()

        result = app.hotfix_preview(release_payload())

        self.assertTrue(result["ok"])
        self.assertEqual(result["current_version"], BASE_VERSION)
        self.assertEqual(result["version"], "V3.2.8.057")
        self.assertEqual(result["base_tag"], BASE_TAG)
        self.assertTrue(result["tag_name"].startswith(f"hotfix-V3.2.8.056_extpkg_V3.2.8.057_"))
        self.assertEqual(len(result["component_resolutions"]), 2)

    def test_preview_skips_used_version(self):
        tags = {
            BASE_TAG: {"commit": {"id": "tag-commit"}},
            "bugfix-V3.2_V3.2.8.057_202611101000": {"commit": {"id": "tag-057"}},
        }
        app, _ = make_app(simos_tags=tags, business_tags=tags)

        result = app.hotfix_preview(release_payload())

        self.assertEqual(result["version"], "V3.2.8.058")

    def test_preview_rejects_branch_without_fix_commits(self):
        branches = {
            "release": {"commit": {"id": "release-commit"}},
            HOTFIX_BRANCH: {"commit": {"id": "tag-commit"}},
        }
        app, _ = make_app(simos_branches=branches, business_branches=branches)

        with self.assertRaises(ValueError) as raised:
            app.hotfix_preview(release_payload())

        self.assertIn("没有新提交", str(raised.exception))

    def test_preview_rejects_missing_branch(self):
        branches = {"release": {"commit": {"id": "release-commit"}}}
        app, _ = make_app(business_branches=branches)

        with self.assertRaises(ValueError) as raised:
            app.hotfix_preview(release_payload())

        self.assertIn("business", str(raised.exception))

    def test_preview_rejects_client_supplied_version(self):
        app, _ = make_app()

        with self.assertRaises(ValueError) as raised:
            app.hotfix_preview(release_payload(version="V9.9.9.999"))

        self.assertIn("不接受客户端参数", str(raised.exception))


class HotfixVersionUpdateTest(unittest.TestCase):
    def test_force_update_advances_version_for_direct_child_fix(self):
        branches = {
            "release": {"commit": {"id": "release-commit"}},
            HOTFIX_BRANCH: {"commit": {"id": "fix-commit"}, "parent_ids": ["tag-commit"]},
        }
        version_info = VERSION_INFO.replace("simos_commitid:simos-old", "simos_commitid:tag-commit")
        app, _ = make_app(simos_branches=branches, simos_version_info=version_info)
        target = app.target("simos")

        normal = app.plan_version_update(target, HOTFIX_BRANCH, BASE_TAG, "3.2.8.057", "V", True)
        forced = app.plan_version_update(target, HOTFIX_BRANCH, BASE_TAG, "3.2.8.057", "V", True, force_update=True)
        completed = app.complete_version_update_plan(
            forced,
            [target],
            {"simos": {"ref": HOTFIX_BRANCH, "ref_commit_id": "fix-commit", "_version_plan": forced}},
            force_update=True,
        )

        self.assertFalse(normal["changed"])
        self.assertTrue(forced["changed"])
        self.assertTrue(completed["changed"])
        self.assertEqual(completed["summary"]["version"], "V3.2.8.057")
        self.assertEqual(
            [item["file_path"] for item in completed["actions"]],
            [server.VERSION_INFO_PATH, server.SOFTWARE_YAML_PATH],
        )


class HotfixReleaseTest(unittest.TestCase):
    def test_unchecked_matrix_ignores_stale_dual_options(self):
        app, _ = make_app()
        task, plan = app.resolve_hotfix_plan(release_payload(config_matrix_enabled=False, config_ref="release"))
        self.assertFalse(task["config_matrix_enabled"])
        self.assertEqual(plan["config_matrix"], [{"config_ref": "release", "label": "release"}])
        self.assertNotIn("SIMBOT_R6_B", plan["message"])

    def test_unchecked_matrix_requires_a_single_ref_before_starting_release(self):
        app, _ = make_app()
        with patch.object(app, "start_full_release_run") as start:
            with self.assertRaisesRegex(ValueError, "单配置分支"):
                app.hotfix_release(release_payload(config_matrix_enabled=False, config_ref=""))
        start.assert_not_called()

    def test_release_uses_full_release_runner_with_hotfix_plan(self):
        app, _ = make_app()

        with patch.object(server.GitOpsApp, "start_full_release_run", return_value={"id": "run-1", "status": "building"}) as start:
            result = app.hotfix_release(release_payload())

        self.assertTrue(result["ok"])
        args, kwargs = start.call_args
        task, plan = args
        self.assertEqual(kwargs.get("trigger"), "hotfix")
        self.assertTrue(plan["hotfix"])
        self.assertTrue(plan["force_version_update"])
        self.assertEqual(plan["execution_type"], "full_release")
        self.assertEqual(plan["source_ref"], HOTFIX_BRANCH)
        self.assertEqual(plan["base_tag"], BASE_TAG)
        self.assertEqual(plan["version"], "V3.2.8.057")
        self.assertEqual(plan["version_number"], "3.2.8.057")
        self.assertEqual(task["id"], "hotfix-release")

    def test_release_run_record_marks_hotfix(self):
        app, _ = make_app()
        task, plan = app.resolve_hotfix_plan(release_payload())

        run = app.release_run_from_result(
            task,
            plan,
            {"ok": True, "phase": "pipeline", "pipeline": {"id": 12, "web_url": "https://gitlab.test/p/12"}},
            "hotfix",
        )

        self.assertTrue(run["hotfix"])
        self.assertEqual(run["execution_type"], "full_release")
        self.assertEqual(run["hotfix_base_tag"], BASE_TAG)
        self.assertEqual(run["trigger"], "hotfix")
        self.assertEqual(run["pipeline_id"], 12)
        self.assertTrue(run["create_tag_payload"]["force_version_update"])


class SimulatedHotfixBranchTest(unittest.TestCase):
    def test_create_branch_from_tag_copies_files(self):
        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / "simulation-state.json"
            client = SimulatedGitLabClient(
                state_path,
                repo_id="simos",
                project="OS/simos",
                initial={
                    "branches": {
                        "release": {
                            "commit_id": "release-commit-1",
                            "files": {server.VERSION_INFO_PATH: VERSION_INFO},
                        }
                    },
                    "tags": [],
                },
            )
            client.create_tag(BASE_TAG, "release", "base tag")

            client.create_branch(HOTFIX_BRANCH, BASE_TAG)

            self.assertEqual(client.branch(HOTFIX_BRANCH)["commit"]["id"], "release-commit-1")
            self.assertEqual(client.get_file_text(server.VERSION_INFO_PATH, HOTFIX_BRANCH), VERSION_INFO)


if __name__ == "__main__":
    unittest.main()
