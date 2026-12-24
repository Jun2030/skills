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

    def test_evidence_publish_preserves_previous_run_files_and_indices(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            run_dir = root / "run"
            publish_root = root / "publish"
            evidence_rel = "docs/审查报告/端/模块/.data/evidence"
            config = {
                "publish": {
                    "evidence": {
                        "enabled": True,
                        "maxFileBytes": 4096,
                        "maxTotalBytes": 16384,
                    }
                }
            }
            first_run = "20261222-163654-aaaaaaa"
            second_run = "20261222-170000-bbbbbbb"
            first = run_dir / "evidence" / "ut" / first_run / "module" / "run.log"
            first.parent.mkdir(parents=True)
            first.write_text("first run", encoding="utf-8")
            summary1, staged1 = runner._stage_publish_evidence(
                run_dir=run_dir,
                run_id=first_run,
                publish_root=publish_root,
                evidence_rel_root=evidence_rel,
                config=config,
                extra_secrets=(),
            )
            second = run_dir / "evidence" / "ut" / second_run / "module" / "run.log"
            second.parent.mkdir(parents=True)
            second.write_text("second run", encoding="utf-8")
            summary2, staged2 = runner._stage_publish_evidence(
                run_dir=run_dir,
                run_id=second_run,
                publish_root=publish_root,
                evidence_rel_root=evidence_rel,
                config=config,
                extra_secrets=(),
            )
            evidence_root = publish_root / evidence_rel
            self.assertEqual(
                (evidence_root / "ut" / first_run / "module" / "run.log").read_text(
                    encoding="utf-8"
                ),
                "first run",
            )
            self.assertEqual(
                (evidence_root / "ut" / second_run / "module" / "run.log").read_text(
                    encoding="utf-8"
                ),
                "second run",
            )
            self.assertNotEqual(summary1["index"], summary2["index"])
            self.assertTrue((publish_root / summary1["index"]).is_file())
            self.assertTrue((publish_root / summary2["index"]).is_file())
            self.assertEqual(len(staged1), 2)
            self.assertEqual(len(staged2), 3)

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
