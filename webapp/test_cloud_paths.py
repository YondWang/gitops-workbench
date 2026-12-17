from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

import server
from cloud_paths import path_template, relative_path, resolve_path
from test_feature_package import make_feature_app
from test_schedule_automation import FakeClient, FakeStore
from repository_store import RepositoryConfig


class CloudPathsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.paths = patch.multiple(server, RELEASE_RUNS_PATH=self.root / "runs.json",
                                    RELEASE_TASKS_PATH=self.root / "tasks.json",
                                    FEATURE_PACKAGE_RUNS_PATH=self.root / "features.json",
                                    CLOUD_PRESETS_PATH=self.root / "presets.json")
        self.paths.start()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.paths.stop)

    def test_templates_allow_chinese_and_resolve_date_in_shanghai(self):
        self.assertEqual(resolve_path("项目 A/{date}/{branch}/{version}/{run_id}",
                                     version="V3.1.2.3", branch="feature/release_login",
                                     run_id="release-123", now=datetime(2026, 12, 13, 20, tzinfo=timezone.utc)),
                         "项目 A/2026-12-14/feature-release_login/V3.1.2.3/release-123")

    def test_invalid_paths_and_unknown_variables_fail_before_execution(self):
        for value in ("", "/public/Versions/a", "../outside", "a/../b", "a//b", "a/./b",
                      "a\\b", "a\nb", "a\x00b", "a/", "文" * 86):
            with self.subTest(value=value), self.assertRaises(ValueError):
                relative_path(value)
        for value in ("a/{unknown}", "a/{version!r}", "a/{version:10}", "a/{version.x}", "a/{", "{{version}}"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                path_template(value)

    def test_legacy_schedule_keeps_layout_and_new_rule_is_saved(self):
        task = server.normalize_release_task({"id": "nightly", "cloud_category": "车机/CI自动构建"})
        self.assertEqual(task["cloud_path_template"], "{date}_{version}/车机/CI自动构建")
        updated = server.normalize_release_task({**task, "cloud_path_template": "项目A/{branch}/{version}"})
        self.assertEqual(updated["cloud_path_template"], "项目A/{branch}/{version}")

    def test_feature_signed_context_and_record_share_arbitrary_versions_path(self):
        app, clients = make_feature_app()
        with patch.dict(os.environ, {"GITOPS_FEATURE_CONTEXT_HMAC_KEY": "test-key"}):
            result = app.create_feature_package({"ref": "feature/release_login", "baseline_ref": "release",
                "repository_ids": ["simos", "business"], "cloud_path_template": "项目A/{branch}/{version}/{run_id}"})
        self.assertTrue(result["ok"], result)
        variables = clients["gitops-workbench"].created_pipelines[0]["variables"]
        context = json.loads(base64.urlsafe_b64decode(variables["GITOPS_FEATURE_CONTEXT_B64"]))
        record = server.load_feature_package_runs()[0]
        self.assertEqual(context["cloud_relative"], record["cloud_relative"])
        self.assertEqual(context["publication_id"], record["id"])
        self.assertEqual(record["cloud_relative"], f"项目A/feature-release_login/{record['version']}/{record['id']}")
        self.assertEqual(record["cloud_dir"], server.PUBLIC_ROOT + record["cloud_relative"])

    def make_release_app(self):
        repo = RepositoryConfig("simos", "simos", "https://gitlab.example", "OS/simos")
        app = server.GitOpsApp(FakeStore([repo]), server.AuthManager.from_environment())
        client = FakeClient()
        app.client_for = lambda repo: client
        app.token_loaded = lambda repo: True
        return app, client

    def test_release_freezes_run_id_and_path_before_creating_tag(self):
        app, _ = self.make_release_app()
        task = server.normalize_release_task({"id": "nightly", "config_ref": "SIMBOT_R6_A",
                                              "cloud_path_template": "项目A/{date}/{version}/{run_id}"})
        plan = app.resolve_release_plan(task, "2026-12-14T23:59:00+08:00")
        app.create_tag = Mock(return_value={"ok": True})
        run = app.start_full_release_run(task, plan, "manual")
        expected = f"项目A/2026-12-14/{run['version']}/{run['id']}"
        self.assertEqual(run["cloud_relative"], expected)
        self.assertEqual(run["create_tag_payload"]["cloud_relative"], expected)
        self.assertIn("SIMOS_CLOUD_RELATIVE=" + expected, app.create_tag.call_args.args[0]["message"])
        self.assertEqual(server.load_release_runs()[0]["cloud_relative"], expected)

    def test_rerun_inherits_original_frozen_path_and_owner(self):
        app, client = self.make_release_app()
        tag = "fix_V3.1.24.020_202612141530"
        server.append_release_run({"id": "release-original", "tag_name": tag,
                                   "cloud_relative": "项目A/固定位置", "publication_id": "release-original"})
        client.create_pipeline = Mock(return_value={"id": 42})
        app.resident_package = Mock(return_value={"status": "pending_or_missing"})
        result = app.rerun_tag_release({"tag_name": tag})
        variables = client.create_pipeline.call_args.args[1]
        self.assertEqual(variables["SIMOS_CLOUD_RELATIVE"], "项目A/固定位置")
        self.assertEqual(variables["SIMOS_PUBLICATION_ID"], "release-original")
        self.assertEqual(result["run"]["cloud_dir"], "/public/Versions/项目A/固定位置")

    def test_old_tag_rejects_custom_path_before_starting_pipeline(self):
        app, client = self.make_release_app()
        client.get_file_text = Mock(side_effect=server.GitLabError("missing", status=404, payload={}))
        client.create_pipeline = Mock()
        with self.assertRaisesRegex(ValueError, "CI 尚不支持"):
            app.start_simos_pipeline("fix_V3.1.24.020_202612141530", cloud_relative="项目A/自定义")
        client.create_pipeline.assert_not_called()

    def test_report_reupload_uses_frozen_destination_and_publication_owner(self):
        report = self.root / "report/report.html"
        report.parent.mkdir()
        report.write_text("report")
        task = {"id": "SIMTEST-20261214150000-a1b2c3", "tag": "fix_V3.1.24.020_202612141530",
                "created_at": "2026-12-14T15:00:00+08:00", "cloud_relative": "项目A/原运行目录",
                "publication_id": "release-original"}
        with patch.dict(os.environ, {"GITOPS_CLOUD_UPLOAD_SSH_KEY": "test-key\n"}), \
             patch.object(server.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
            directory = server.upload_sim_report_to_cloud(task, report)
        self.assertEqual(directory, "/public/Versions/项目A/原运行目录/sim-test-report/" + task["id"])
        command = run.call_args.args[0][-1]
        self.assertIn("--cloud-relative '项目A/原运行目录'", command)
        self.assertIn("--publication-id release-original", command)

    def test_presets_save_and_reload_without_changing_tasks(self):
        app, _ = self.make_release_app()
        preset = {"name": "项目 A 测试包", "template": "项目A/测试/{version}", "is_default": True}
        self.assertEqual(app.save_cloud_path_presets({"presets": [preset]})["presets"], [preset])
        self.assertEqual(app.cloud_path_presets(), [preset])
        for presets in ([preset, preset], [{"name": "bad", "template": "../escape", "is_default": True}],
                        [{"name": "missing default", "template": "项目A/无默认"}],
                        [{"name": "two defaults", "template": "a", "is_default": True},
                         {"name": "also default", "template": "b", "is_default": True}], []):
            with self.assertRaises(ValueError):
                app.save_cloud_path_presets({"presets": presets})
        self.assertEqual(app.cloud_path_presets(), [preset])

    def test_default_preset_is_marked_for_every_package_entry_point(self):
        app, _ = self.make_release_app()
        rules = app.save_cloud_path_presets({"presets": [
            {"name": "旧位置", "template": "旧/{version}", "is_default": False},
            {"name": "统一默认", "template": "项目A/{date}/{version}", "is_default": True},
        ]})["presets"]
        self.assertEqual([rule["name"] for rule in rules if rule["is_default"]], ["统一默认"])
        self.assertEqual(app.public_config()["cloud_path_presets"], rules)

    def test_existing_presets_without_default_migrate_to_one_default(self):
        app, _ = self.make_release_app()
        for names, expected in ((["自定义", "车机/CI自动构建"], "车机/CI自动构建"),
                                (["自定义", "其他位置"], "自定义")):
            with self.subTest(names=names):
                rules = [{"name": name, "template": name + "/{version}"} for name in names]
                server.CLOUD_PRESETS_PATH.write_text(json.dumps(rules), encoding="utf-8")
                loaded = app.cloud_path_presets()
                self.assertEqual([rule["name"] for rule in loaded if rule["is_default"]], [expected])


class VersionsPublisherTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.env = {**os.environ, "SIMOS_PUBLISH_ARTIFACT_ROOT": str(self.root / "artifacts"),
                    "SIMOS_PUBLISH_NEXTCLOUD_VERSIONS_ROOT": str(self.root / "Versions"), "SIMOS_PUBLISH_SKIP_OCC": "true"}
        incoming = self.root / "incoming"
        (incoming / "resident-packages").mkdir(parents=True)
        for name in ("resident.tar.gz", "simos.config", "deploy.sh", "remote_run.sh", "checksum.md5"):
            (incoming / "resident-packages" / name).write_text("package")
        (incoming / "deb-packages").mkdir()
        (incoming / "deb-packages/app.deb").write_text("deb")
        (incoming / "sim-x86").mkdir()
        (incoming / "sim-x86/sim.tar.gz").write_text("sim")
        (incoming / "sim-test-report").mkdir()
        (incoming / "sim-test-report/report.html").write_text("report")

    def publish(self, kind="resident", relative="项目 A/任意目录/测试包", owner="run-1"):
        publisher = "simos-ci-publish-sim" if kind in {"sim", "report"} else "simos-ci-publish-resident"
        mode = {"resident": [], "deb": ["--deb-only"], "sim": ["--sim-only"],
                "report": ["--sim-report-only", "--task-id", "SIMTEST-20261214150000-a1b2c3"]}[kind]
        return subprocess.run(["bash", str(server.ROOT.parent / "deploy/publishers" / publisher), *mode,
            "--incoming", str(self.root / "incoming"), "--tag", "fix_V3.1.24.020_202612141530",
            "--version", "V3.1.24.020", "--date", "2026-12-14", "--category", "车机/CI自动构建",
            "--cloud-relative", relative, "--publication-id", owner], env=self.env, capture_output=True, text=True)

    def test_all_artifact_types_publish_to_same_custom_path_and_retry(self):
        for kind, suffix in (("resident", "resident/resident.tar.gz"), ("deb", "deb/app.deb"),
                             ("sim", "sim-x86/sim.tar.gz"), ("report", "sim-test-report/SIMTEST-20261214150000-a1b2c3/report.html")):
            result = self.publish(kind)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue((self.root / "Versions/项目 A/任意目录/测试包" / suffix).is_file())
        result = self.publish()
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = json.loads((self.root / "Versions/项目 A/任意目录/测试包/resident/manifest.json").read_text())
        self.assertEqual(manifest["cloud_dir"], "/public/Versions/项目 A/任意目录/测试包/resident")

    def test_conflicting_build_cannot_replace_original(self):
        self.assertEqual(self.publish().returncode, 0)
        package = self.root / "Versions/项目 A/任意目录/测试包/resident/resident.tar.gz"
        package.write_text("original")
        result = self.publish(owner="run-2")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("another build", result.stderr)
        self.assertEqual(package.read_text(), "original")

    def test_rejects_escape_symlinks_and_nested_publication(self):
        outside = self.root / "outside"
        outside.mkdir()
        (self.root / "Versions").mkdir()
        (self.root / "Versions/link").symlink_to(outside, target_is_directory=True)
        for path in ("../escape", "/tmp/escape", "a//b", "link/package"):
            with self.subTest(path=path):
                self.assertNotEqual(self.publish(relative=path).returncode, 0)
        self.assertFalse(any(outside.iterdir()))
        self.assertEqual(self.publish().returncode, 0)
        self.assertNotEqual(self.publish(relative="项目 A/任意目录/测试包/child").returncode, 0)


if __name__ == "__main__":
    unittest.main()
