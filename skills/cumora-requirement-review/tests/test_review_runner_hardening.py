from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import review_runner as runner  # noqa: E402
import review_report as report  # noqa: E402


RUN_ID = "20261222-163654-abcdef0"


def write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed: {completed.stdout}\n{completed.stderr}"
        )
    return completed.stdout.strip()


class ExecutionConfigurationTests(unittest.TestCase):
    def test_enabled_by_default_false_is_honored_without_hiding_command_source(self) -> None:
        config = {
            "execution": {
                "ut": {"enabledByDefault": False},
                "tc": {"enabledByDefault": True},
            }
        }
        request = runner.build_execution_request(config=config)
        self.assertFalse(request["ut"]["requested"])
        self.assertEqual(
            request["ut"]["requestSource"], "config:enabledByDefault=false"
        )
        self.assertEqual(request["ut"]["status"], "SKIPPED_BY_USER")
        self.assertTrue(request["tc"]["requested"])

        explicit = runner.build_execution_request(config=config, no_tc=True)
        self.assertFalse(explicit["tc"]["requested"])
        self.assertEqual(explicit["tc"]["requestSource"], "command:--no-tc")

    def test_config_skip_command_names_config_instead_of_no_flag(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir = Path(raw) / "run"
            run_dir.mkdir(parents=True)
            write_json(
                run_dir / "run-manifest.json",
                {
                    "run_id": RUN_ID,
                    "execution": {
                        "ut": {
                            "requested": False,
                            "requestSource": "config:enabledByDefault=false",
                            "status": "SKIPPED_BY_USER",
                        },
                        "tc": {
                            "requested": False,
                            "requestSource": "config:enabledByDefault=false",
                            "status": "SKIPPED_BY_USER",
                        },
                    },
                    "paths": {"run_dir": str(run_dir)},
                },
            )
            ut = runner.cmd_execute_ut(Namespace(run=str(run_dir), config=None))
            tc = runner.cmd_execute_tc(Namespace(run=str(run_dir), config=None))
            self.assertEqual(ut["status"], "SKIPPED_BY_USER")
            self.assertIn("execution.ut.enabledByDefault", ut["message"])
            self.assertNotIn("--no-ut", ut["message"])
            self.assertEqual(tc["status"], "SKIPPED_BY_USER")
            self.assertIn("execution.tc.enabledByDefault", tc["message"])
            self.assertNotIn("--no-tc", tc["message"])


class DoctorPrerequisiteTests(unittest.TestCase):
    def _run_doctor(
        self,
        *,
        no_ut: bool = False,
        no_tc: bool = False,
        execution: dict | None = None,
    ) -> tuple[dict, object]:
        config = {
            "_config_path": "synthetic-review.config.json",
            "sekeuitest": {"path": "synthetic-sekeuitest"},
            "timezone": "Asia/Shanghai",
            "repos": [],
            "execution": execution
            or {
                "ut": {"enabledByDefault": True},
                "tc": {"enabledByDefault": True},
            },
        }
        tools = {
            "ego-browser": {"path": "", "ok": False},
            "node": {"path": "", "ok": False},
            "pnpm": {"path": "", "ok": False},
            "npm": {"path": "", "ok": False},
            "mvn": {"path": "", "ok": False},
            "mysql": {"path": "", "ok": False},
        }
        completed = subprocess.CompletedProcess(["git"], 0, "git version 2", "")
        with patch.object(runner, "load_config", return_value=config), patch.object(
            runner, "_snapshot_repos", return_value=[]
        ), patch.object(
            runner, "tool_info", return_value={"git": {"path": "git"}}
        ), patch.object(
            runner, "run", return_value=completed
        ), patch.object(
            runner, "_execution_tool_info", return_value=tools
        ), patch.object(
            runner, "_python_module_available", return_value=True
        ), patch.object(
            runner,
            "load_tc_environment",
            side_effect=runner.TcEnvironmentError("missing tc environment"),
        ) as tc_environment:
            result = runner.cmd_doctor(
                Namespace(
                    config="synthetic-review.config.json",
                    json=True,
                    no_ut=no_ut,
                    no_tc=no_tc,
                )
            )
        return result, tc_environment

    def test_optional_tc_and_ut_failures_are_warnings_not_blocking_errors(self) -> None:
        result, tc_environment = self._run_doctor()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["errors"], [])
        self.assertEqual(tc_environment.call_count, 1)
        self.assertTrue(
            any("ego-browser" in warning for warning in result["warnings"])
        )
        self.assertTrue(
            any("TC test environment invalid" in warning for warning in result["warnings"])
        )
        self.assertTrue(any("node" in warning for warning in result["warnings"]))
        self.assertEqual(
            result["checks"]["execution_request"]["tc"]["requestSource"], "default"
        )

    def test_skip_flags_and_config_skip_avoid_extension_prerequisites(self) -> None:
        result, tc_environment = self._run_doctor(no_ut=True, no_tc=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["errors"], [])
        tc_environment.assert_not_called()
        self.assertEqual(result["warnings"], [])
        self.assertTrue(result["checks"]["tc_environment"]["skipped"])
        self.assertEqual(
            result["checks"]["execution_request"]["tc"]["requestSource"],
            "command:--no-tc",
        )
        self.assertEqual(
            result["checks"]["execution_request"]["ut"]["requestSource"],
            "command:--no-ut",
        )

        config_result, config_environment = self._run_doctor(
            execution={
                "ut": {"enabledByDefault": True},
                "tc": {"enabledByDefault": False},
            }
        )
        self.assertTrue(config_result["ok"], config_result)
        config_environment.assert_not_called()
        self.assertTrue(config_result["checks"]["tc_environment"]["skipped"])
        self.assertEqual(
            config_result["checks"]["execution_request"]["tc"]["requestSource"],
            "config:enabledByDefault=false",
        )


class ExtensionResultHardeningTests(unittest.TestCase):
    def _manifest(self, root: Path) -> tuple[Path, dict]:
        run_dir = root / "run"
        run_dir.mkdir(parents=True)
        manifest = {
            "run_id": RUN_ID,
            "execution": {
                "ut": {
                    "requested": True,
                    "requestSource": "default",
                    "status": "PENDING",
                }
            },
            "paths": {"run_dir": str(run_dir)},
        }
        write_json(run_dir / "run-manifest.json", manifest)
        return run_dir, manifest

    def test_persist_normalizes_lowercase_status_and_reloads_failed_wrapper(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir, manifest = self._manifest(Path(raw))
            path = runner._persist_extension_result(
                run_dir,
                manifest,
                "ut",
                {
                    "status": "failed",
                    "message": "synthetic failure",
                    "progress": {"completed": 0, "total": 1},
                    "data": {"ignored": True},
                },
            )
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "FAILED")
            self.assertEqual(saved["data"], {"ignored": True})
            self.assertIn("已完成 0/1 个模块", saved["evidence"]["summary"])
            self.assertNotIn("evidencePath", saved["evidence"])
            self.assertEqual(manifest["execution"]["ut"]["status"], "FAILED")

            saved["errorCode"] = "SYNTHETIC"
            write_json(path, saved)
            loaded = runner._load_extension_result(run_dir, "ut")
            self.assertEqual(loaded["status"], "FAILED")
            self.assertEqual(loaded["data"], {"ignored": True})

    def test_prepare_inputs_refuses_missing_run_dir_instead_of_using_cwd(self) -> None:
        manifest = {
            "run_id": RUN_ID,
            "execution": {
                "ut": {"requested": True, "requestSource": "default"},
                "tc": {"requested": True, "requestSource": "default"},
            },
            "paths": {},
        }
        with self.assertRaisesRegex(runner.ReviewError, r"paths\.run_dir"):
            runner._prepare_extension_inputs(
                manifest,
                {},
                ["4187"],
                result_override={"ut": None, "tc": None},
            )

    def test_persist_partial_result_keeps_data_and_records_evidence_summary(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir, manifest = self._manifest(Path(raw))
            (run_dir / "evidence" / "tc" / RUN_ID).mkdir(parents=True)
            manifest["execution"]["tc"] = {
                "requested": True,
                "requestSource": "default",
                "status": "PENDING",
            }
            result = {
                "status": "PARTIAL",
                "message": "second case aborted",
                "progress": {"completed": 1, "total": 2},
                "data": {
                    "totalCases": 2,
                    "passed": 1,
                    "failed": 0,
                    "blocked": 0,
                    "notRun": 1,
                    "createdObjects": 2,
                    "retainedObjects": 2,
                    "readOnlyAssertions": 1,
                    "screenshots": 1,
                    "browserLogs": 1,
                    "evidencePath": f".data/evidence/tc/{RUN_ID}/",
                    "cases": [
                        {"id": "TC-001", "status": "passed"},
                        {"id": "TC-002", "status": "not_run"},
                    ],
                },
            }
            path = runner._persist_extension_result(run_dir, manifest, "tc", result)
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "PARTIAL")
            self.assertEqual(saved["data"], result["data"])
            self.assertIn("已完成 1/2 条用例", saved["evidence"]["summary"])
            self.assertIn("1 通过", saved["evidence"]["summary"])
            self.assertIn("1 未执行", saved["evidence"]["summary"])
            self.assertEqual(
                saved["evidence"]["evidencePath"],
                f".data/evidence/tc/{RUN_ID}/",
            )
            self.assertEqual(
                manifest["execution"]["tc"]["evidence"],
                saved["evidence"],
            )

    def test_persist_partial_ut_result_summarizes_completed_modules(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir, manifest = self._manifest(Path(raw))
            (run_dir / "evidence" / "ut" / RUN_ID).mkdir(parents=True)
            result = {
                "status": "PARTIAL",
                "message": "svc-b failed",
                "progress": {"completed": 1, "total": 2},
                "data": {
                    "aggregate": {"testsTotal": 4, "testsFailed": 1},
                    "modules": [
                        {
                            "name": "svc-a",
                            "tests": {"total": 4, "passed": 3, "failed": 1},
                            "evidencePath": f".data/evidence/ut/{RUN_ID}/svc-a/",
                        }
                    ],
                    "errors": ["svc-b: failed"],
                },
            }
            path = runner._persist_extension_result(run_dir, manifest, "ut", result)
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["data"], result["data"])
            self.assertIn("已完成 1/2 个模块", saved["evidence"]["summary"])
            self.assertIn("4 项单测结果（1 项失败）", saved["evidence"]["summary"])
            self.assertEqual(
                saved["evidence"]["evidencePath"],
                f".data/evidence/ut/{RUN_ID}/",
            )

    def test_persist_failed_ut_without_modules_keeps_evidence_path(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir, manifest = self._manifest(Path(raw))
            (run_dir / "evidence" / "ut" / RUN_ID / "svc").mkdir(parents=True)
            result = {
                "status": "FAILED",
                "message": "svc: 未取得有效单测结果",
                "progress": {"completed": 0, "total": 1},
                "data": None,
            }
            path = runner._persist_extension_result(run_dir, manifest, "ut", result)
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertIsNone(saved["data"])
            self.assertIn("已完成 0/1 个模块", saved["evidence"]["summary"])
            self.assertIn("已保留失败摘要", saved["evidence"]["summary"])
            self.assertEqual(
                saved["evidence"]["evidencePath"],
                f".data/evidence/ut/{RUN_ID}/",
            )

    def test_persist_partial_ut_result_counts_failed_module_outcomes(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            run_dir, manifest = self._manifest(Path(raw))
            (run_dir / "evidence" / "ut" / RUN_ID).mkdir(parents=True)
            result = {
                "status": "PARTIAL",
                "message": "svc-b coverage missing",
                "progress": {"completed": 1, "total": 2},
                "data": {
                    "aggregate": {"testsTotal": 4, "testsFailed": 1},
                    "modules": [
                        {
                            "name": "svc-a",
                            "tests": {"total": 4, "passed": 3, "failed": 1},
                            "evidencePath": f".data/evidence/ut/{RUN_ID}/svc-a/",
                        }
                    ],
                    "errors": ["svc-b: COVERAGE_REPORT_MISSING"],
                },
                "moduleOutcomes": [
                    {
                        "name": "svc-a",
                        "status": "COMPLETED",
                        "category": "COMPLETED",
                        "evidencePath": f".data/evidence/ut/{RUN_ID}/svc-a/",
                        "tests": {"total": 4, "passed": 3, "failed": 1, "duration": "00:04"},
                        "message": "",
                    },
                    {
                        "name": "svc-b",
                        "status": "FAILED",
                        "category": "COVERAGE_REPORT_MISSING",
                        "evidencePath": f".data/evidence/ut/{RUN_ID}/svc-b/",
                        "tests": {"total": 3, "passed": 2, "failed": 1, "duration": "00:01"},
                        "message": "未生成覆盖率报告",
                        "failures": "1 项失败：bad",
                    },
                ],
            }
            path = runner._persist_extension_result(run_dir, manifest, "ut", result)
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(
                saved["evidence"]["summary"],
                "已完成 1/2 个模块；已保留 2 份模块执行记录、7 项单测结果（2 项失败）。",
            )
            self.assertEqual(
                manifest["execution"]["ut"]["evidence"], saved["evidence"]
            )
            self.assertEqual(
                saved["moduleOutcomes"][1]["failures"], "1 项失败：bad"
            )


class CleanupSafetyTests(unittest.TestCase):
    def test_cleanup_rejects_missing_temp_root_before_touching_paths(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            run_dir = root / "run"
            run_dir.mkdir()
            sentinel = root / "sentinel.txt"
            sentinel.write_text("keep", encoding="utf-8")
            write_json(
                run_dir / "run-manifest.json",
                {
                    "run_id": RUN_ID,
                    "paths": {"run_dir": str(run_dir), "temp_root": ""},
                    "repos": [
                        {
                            "name": "sekeuitest",
                            "path": str(root),
                            "snapshot_path": "",
                        }
                    ],
                },
            )
            with self.assertRaisesRegex(runner.ReviewError, r"paths\.temp_root"):
                runner.cmd_cleanup(
                    Namespace(
                        run=str(run_dir),
                        yes=True,
                        dry_run=False,
                        delete_run=True,
                    )
                )
            self.assertTrue(sentinel.is_file())

    def test_cleanup_rejects_cwd_as_temp_root(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            run_dir = root / "run"
            run_dir.mkdir()
            sentinel = root / "sentinel.txt"
            sentinel.write_text("keep", encoding="utf-8")
            write_json(
                run_dir / "run-manifest.json",
                {
                    "run_id": RUN_ID,
                    "paths": {"run_dir": str(run_dir), "temp_root": str(root)},
                    "repos": [
                        {
                            "name": "sekeuitest",
                            "path": str(root),
                            "snapshot_path": "",
                        }
                    ],
                },
            )
            with patch.object(Path, "cwd", return_value=root):
                with self.assertRaisesRegex(runner.ReviewError, r"unsafe directory"):
                    runner.cmd_cleanup(
                        Namespace(
                            run=str(run_dir),
                            yes=True,
                            dry_run=False,
                            delete_run=True,
                        )
                    )
            self.assertTrue(sentinel.is_file())

    def test_cleanup_rejects_snapshot_overlapping_run_artifacts(self) -> None:
        for relative in (".", "rendered", "rendered/nested"):
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as raw:
                root = Path(raw)
                temp_root = root / "temp"
                run_dir = temp_root / "run"
                target = (run_dir / relative).resolve()
                target.mkdir(parents=True)
                sentinel = target / "keep.txt"
                sentinel.write_text("keep", encoding="utf-8")
                repo = root / "repo"
                repo.mkdir()
                write_json(
                    run_dir / "run-manifest.json",
                    {
                        "run_id": RUN_ID,
                        "paths": {"run_dir": str(run_dir), "temp_root": str(temp_root)},
                        "repos": [
                            {
                                "name": "sekeuitest",
                                "path": str(repo),
                                "snapshot_path": str(target),
                            }
                        ],
                    },
                )
                with self.assertRaisesRegex(
                    runner.ReviewError, r"overlaps run directory"
                ):
                    runner.cmd_cleanup(
                        Namespace(
                            run=str(run_dir),
                            yes=True,
                            dry_run=False,
                            delete_run=True,
                        )
                    )
                self.assertTrue(sentinel.is_file())

    def test_cleanup_rejects_unregistered_snapshot_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            temp_root = root / "temp"
            run_dir = temp_root / "run"
            snapshot = temp_root / "repos" / "sekeuitest"
            run_dir.mkdir(parents=True)
            snapshot.mkdir(parents=True)
            sentinel = snapshot / "keep.txt"
            sentinel.write_text("keep", encoding="utf-8")
            repo = root / "repo"
            repo.mkdir()
            write_json(
                run_dir / "run-manifest.json",
                {
                    "run_id": RUN_ID,
                    "paths": {"run_dir": str(run_dir), "temp_root": str(temp_root)},
                    "repos": [
                        {
                            "name": "sekeuitest",
                            "path": str(repo),
                            "snapshot_path": str(snapshot),
                        }
                    ],
                },
            )
            with patch.object(
                runner,
                "registered_linked_worktree",
                return_value=(False, "target is not a registered linked worktree"),
            ), patch.object(runner, "remove_worktree") as remove_mock:
                with self.assertRaisesRegex(runner.ReviewError, r"not registered"):
                    runner.cmd_cleanup(
                        Namespace(
                            run=str(run_dir),
                            yes=True,
                            dry_run=False,
                            delete_run=False,
                        )
                    )
            remove_mock.assert_not_called()
            self.assertTrue(sentinel.is_file())

    @unittest.skipUnless(shutil.which("git"), "git is required")
    def test_remove_worktree_refuses_unverified_targets_and_removes_registered(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repo = root / "repo"
            repo.mkdir()
            git(repo, "init", "-q")
            git(repo, "config", "user.email", "test@example.invalid")
            git(repo, "config", "user.name", "Test")
            git(repo, "config", "commit.gpgsign", "false")
            (repo / "file.txt").write_text("x", encoding="utf-8")
            git(repo, "add", "file.txt")
            git(repo, "commit", "-q", "-m", "init")

            unregistered = root / "unregistered"
            unregistered.mkdir()
            sentinel = unregistered / "keep.txt"
            sentinel.write_text("keep", encoding="utf-8")
            ok, detail = runner.remove_worktree(repo, unregistered)
            self.assertFalse(ok)
            self.assertIn("not a registered linked worktree", detail)
            self.assertTrue(sentinel.is_file())

            ok, detail = runner.remove_worktree(repo, repo)
            self.assertFalse(ok)
            self.assertIn("main worktree", detail)
            self.assertTrue(repo.is_dir())

            worktree = root / "worktree"
            git(repo, "worktree", "add", "--detach", str(worktree), "HEAD")
            (worktree / "untracked.tmp").write_text("tmp", encoding="utf-8")
            ok, detail = runner.remove_worktree(repo, worktree)
            self.assertTrue(ok, detail)
            self.assertFalse(worktree.exists())

    @unittest.skipUnless(shutil.which("git"), "git is required")
    def test_cleanup_removes_registered_snapshot_and_preserves_run_dir(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            repo = root / "repo"
            repo.mkdir()
            git(repo, "init", "-q")
            git(repo, "config", "user.email", "test@example.invalid")
            git(repo, "config", "user.name", "Test")
            git(repo, "config", "commit.gpgsign", "false")
            (repo / "file.txt").write_text("x", encoding="utf-8")
            git(repo, "add", "file.txt")
            git(repo, "commit", "-q", "-m", "init")

            temp_root = root / "temp"
            run_dir = temp_root / "run"
            snapshot = temp_root / "repos" / "sekeuitest"
            snapshot.parent.mkdir(parents=True)
            git(repo, "worktree", "add", "--detach", str(snapshot), "HEAD")
            sentinel = run_dir / "rendered" / "keep.txt"
            sentinel.parent.mkdir(parents=True)
            sentinel.write_text("keep", encoding="utf-8")
            write_json(
                run_dir / "run-manifest.json",
                {
                    "run_id": RUN_ID,
                    "paths": {"run_dir": str(run_dir), "temp_root": str(temp_root)},
                    "repos": [
                        {
                            "name": "sekeuitest",
                            "path": str(repo),
                            "snapshot_path": str(snapshot),
                        }
                    ],
                },
            )
            result = runner.cmd_cleanup(
                Namespace(
                    run=str(run_dir),
                    yes=True,
                    dry_run=False,
                    delete_run=False,
                )
            )
            self.assertTrue(result["ok"], result)
            self.assertFalse(snapshot.exists())
            self.assertTrue(sentinel.is_file())


class PublishSafetyTests(unittest.TestCase):
    def test_render_artifact_paths_must_stay_in_rendered_directory(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            run_dir = root / "run"
            rendered = run_dir / "rendered"
            outside = root / "outside"
            rendered.mkdir(parents=True)
            outside.mkdir()
            html_name = "4187-20261222-163654-审查报告.html"
            data_dir_name = "4187-20261222-163654-data"
            markdown_name = "4187-审查报告.md"
            html_path = outside / html_name
            data_file = outside / data_dir_name / "report-data.json"
            md_path = outside / markdown_name
            data_file.parent.mkdir(parents=True)
            for path in (html_path, data_file, md_path):
                path.write_text("{}", encoding="utf-8")
            render_info = {
                "timestamp": "20261222-163654",
                "requirement_key": "4187",
                "html_name": html_name,
                "data_dir_name": data_dir_name,
                "markdown_name": markdown_name,
                "html_file": str(html_path),
                "data_file": str(data_file),
                "markdown_file": str(md_path),
            }
            with self.assertRaisesRegex(runner.ReviewError, r"escapes allowed"):
                runner._validate_render_artifacts(
                    run_dir,
                    {"run_id": RUN_ID},
                    render_info,
                )

    def test_evidence_summary_publish_writes_only_lightweight_json(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            run_dir = root / "run"
            publish_root = root / "publish"
            summary_rel = (
                f"docs/审查报告/端/模块/1-{RUN_ID}-data/evidence-summary.json"
            )
            run_id = "20261222-163654-aaaaaaa"
            module_dir = run_dir / "evidence" / "ut" / run_id / "module"
            staging_dir = (
                run_dir / "evidence" / "ut" / run_id / ".staging" / "m-1" / "r0"
            )
            staging_dir.mkdir(parents=True)
            (staging_dir / "TEST-staged.xml").write_text(
                "<testsuite/>", encoding="utf-8"
            )
            module_dir.mkdir(parents=True, exist_ok=True)
            (module_dir / "TEST-report.xml").write_text(
                "<testsuite/>", encoding="utf-8"
            )
            (module_dir / "summary.json").write_text(
                json.dumps({"target": "module", "tests": {"total": 3, "passed": 3, "failed": 0, "skipped": 0}}),
                encoding="utf-8",
            )
            (module_dir / "command.json").write_text(
                json.dumps(
                    {
                        "command": ["mvn", "test", "-Ddb.password=topsecret"],
                        "exitCode": 0,
                        "timedOut": False,
                        "elapsedSeconds": 1.25,
                        "internalNote": "should not leak",
                    }
                ),
                encoding="utf-8",
            )
            (module_dir / "run.log").write_text(
                "token=supersecret123\n" + ("x" * 5000) + "\nBUILD SUCCESS\n",
                encoding="utf-8",
            )
            summary, size = runner._stage_publish_evidence_summary(
                run_dir=run_dir,
                run_id=run_id,
                publish_root=publish_root,
                summary_rel_path=summary_rel,
                extra_secrets=("topsecret", "supersecret123"),
            )
            out_files = [
                p.relative_to(publish_root).as_posix()
                for p in publish_root.rglob("*")
                if p.is_file()
            ]
            self.assertEqual(out_files, [summary_rel])
            self.assertFalse((publish_root / "docs" / "审查报告" / "端" / "模块" / ".data").exists())
            raw_text = (publish_root / summary_rel).read_text(encoding="utf-8")
            self.assertNotIn("topsecret", raw_text)
            self.assertNotIn("supersecret123", raw_text)
            self.assertLess(size, 8192)
            self.assertEqual(summary["ut"]["moduleCount"], 1)
            module_entry = summary["ut"]["modules"][0]
            self.assertEqual(module_entry["summary"]["tests"]["total"], 3)
            self.assertEqual(module_entry["command"]["exitCode"], 0)
            self.assertNotIn("internalNote", module_entry["command"])
            self.assertIn("BUILD SUCCESS", module_entry["runLogDigest"])

    def test_git_add_paths_batches_long_staging_commands(self) -> None:
        repo = Path("C:/synthetic/publish")
        paths = [
            f"docs/审查报告/端/模块/report-{index:04d}-"
            + ("x" * 120)
            for index in range(260)
        ]
        calls: list[list] = []

        def fake_run(args: list, **_kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")

        with patch.object(runner, "run", side_effect=fake_run):
            runner._git_add_paths(repo, paths)

        self.assertGreater(len(calls), 1)
        for args in calls:
            self.assertEqual(args[:2], ["git", "-C"])
            self.assertEqual(Path(args[2]), repo)
            self.assertEqual(args[3:5], ["add", "--"])
            batch = args[5:]
            self.assertNotIn("-f", args[:7])
            self.assertNotIn("core.longpaths=true", args)
            self.assertLessEqual(sum(len(item) + 4 for item in batch), 12000)

    def test_git_add_paths_preserves_failure_details(self) -> None:
        failed = subprocess.CompletedProcess(["git"], 128, "", "index locked")
        with patch.object(runner, "run", return_value=failed):
            with self.assertRaisesRegex(runner.ReviewError, "index locked"):
                runner._git_add_paths(Path("C:/synthetic/publish"), ["report.html"])

    def test_remote_verification_accepts_commit_reachable_after_concurrent_push(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            remote = root / "remote.git"
            remote.mkdir()
            git(remote, "init", "--bare")
            first = root / "first"
            first.mkdir()
            git(first, "init")
            git(first, "config", "user.name", "Synthetic User")
            git(first, "config", "user.email", "synthetic@example.invalid")
            git(first, "checkout", "-b", "test")
            (first / "report.txt").write_text("review report", encoding="utf-8")
            git(first, "add", "report.txt")
            git(first, "commit", "-m", "publish report")
            published_sha = git(first, "rev-parse", "HEAD")
            git(first, "remote", "add", "origin", str(remote))
            git(first, "push", "origin", "HEAD:refs/heads/test")

            second = root / "second"
            git(root, "clone", str(remote), str(second))
            git(second, "config", "user.name", "Synthetic User")
            git(second, "config", "user.email", "synthetic@example.invalid")
            git(second, "checkout", "test")
            (second / "other.txt").write_text("concurrent", encoding="utf-8")
            git(second, "add", "other.txt")
            git(second, "commit", "-m", "concurrent change")
            git(second, "push", "origin", "test")
            expected_head = git(second, "rev-parse", "HEAD")

            verified, error, remote_head = runner._verify_remote_files(
                first,
                "test",
                published_sha,
                ["report.txt"],
            )
            self.assertTrue(verified, error)
            self.assertEqual(error, "")
            self.assertEqual(remote_head, expected_head)


class ReportSensitiveScanTests(unittest.TestCase):
    def test_json_string_and_sensitive_mapping_key_are_detected(self) -> None:
        errors: list[str] = []
        report._scan_sensitive(
            {
                "raw": '{"token":"abcdefgh12345678"}',
                "nested": {"access_token": "opaque-value"},
            },
            "root",
            errors,
        )
        self.assertGreaterEqual(len(errors), 2)
        self.assertTrue(any("raw" in item for item in errors))
        self.assertTrue(any("access_token" in item for item in errors))


if __name__ == "__main__":
    unittest.main()
