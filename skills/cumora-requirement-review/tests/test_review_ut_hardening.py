from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import review_common as common  # noqa: E402
import review_ut as ut  # noqa: E402


def write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def write_json(path: Path, payload: object) -> Path:
    return write_text(path, json.dumps(payload, ensure_ascii=False, indent=2))


def target_for(
    snapshot: Path,
    *,
    kind: str,
    changed_lines: dict[str, list[int]],
) -> ut.UtTarget:
    contract = {
        "contract_version": ut.SUPPORTED_CONTRACT,
        "repository": {"kind": kind},
        "modes": {"evidence": {"collect_coverage": True, "command": ["unused"]}},
        "source": {"include": ["src/**"], "exclude": []},
        "tests": {"report_files": []},
        "coverage": {"report_files": []},
    }
    return ut.UtTarget(
        name="svc",
        repo_name="svc",
        snapshot=snapshot.resolve(),
        kind=kind,
        module=".",
        contract=contract,
        changed_lines=changed_lines,
    )


def process_alive(pid: int) -> bool:
    if os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class CoverageParsingHardeningTests(unittest.TestCase):
    def test_report_patterns_cannot_escape_or_delete_outside_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            snapshot = root / "snapshot"
            snapshot.mkdir()
            outside = write_text(root / "outside.xml", "<testsuite/>")
            target = target_for(
                snapshot,
                kind="web",
                changed_lines={"src/app.ts": [1]},
            )
            for pattern in (
                "../outside.xml",
                "/outside.xml",
                "C:/outside.xml",
                "reports/../../outside.xml",
                "reports//outside.xml",
            ):
                with self.subTest(pattern=pattern):
                    with self.assertRaises(ut.UtExecutionError):
                        ut._clean_stale_reports(target, [pattern])
                    self.assertTrue(outside.is_file())
                    with self.assertRaises(ut.UtExecutionError):
                        ut._parse_junit([pattern], snapshot)

    def test_report_patterns_reject_symlink_escape_when_supported(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            snapshot = root / "snapshot"
            outside = root / "outside"
            snapshot.mkdir()
            outside.mkdir()
            write_text(outside / "junit.xml", "<testsuite/>")
            link = snapshot / "reports"
            try:
                os.symlink(outside, link, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symlink creation is unavailable")
            with self.assertRaises(ut.UtExecutionError):
                ut._parse_junit(["reports/junit.xml"], snapshot)
            self.assertTrue((outside / "junit.xml").is_file())

    def test_bad_jacoco_numbers_raise_execution_error(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            snapshot = Path(raw)
            write_text(
                snapshot / "target/site/jacoco/jacoco.xml",
                (
                    "<report>"
                    '<counter type="LINE" missed="bad" covered="1"/>'
                    "</report>"
                ),
            )
            target = target_for(
                snapshot,
                kind="java",
                changed_lines={"src/main/java/com/acme/App.java": [1]},
            )
            with self.assertRaisesRegex(
                ut.UtExecutionError, "JaCoCo LINE missed"
            ):
                ut._parse_jacoco(target, ["target/site/jacoco/jacoco.xml"])

    def test_bad_jacoco_line_counter_raises_execution_error(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            snapshot = Path(raw)
            write_text(
                snapshot / "target/site/jacoco/jacoco.xml",
                (
                    '<report><counter type="LINE" missed="0" covered="1"/>'
                    '<counter type="BRANCH" missed="0" covered="0"/>'
                    '<package name="com/acme"><sourcefile name="App.java">'
                    '<line nr="1" mi="0" ci="oops" mb="0" cb="0"/>'
                    "</sourcefile></package></report>"
                ),
            )
            target = target_for(
                snapshot,
                kind="java",
                changed_lines={"src/main/java/com/acme/App.java": [1]},
            )
            with self.assertRaisesRegex(ut.UtExecutionError, "JaCoCo ci"):
                ut._parse_jacoco(target, ["target/site/jacoco/jacoco.xml"])

    def test_bad_istanbul_statement_line_raises_execution_error(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            snapshot = Path(raw)
            write_json(
                snapshot / "coverage/coverage-final.json",
                {
                    str(snapshot.resolve() / "src/app.ts"): {
                        "statementMap": {
                            "0": {"start": {"line": "not-a-number"}}
                        },
                        "s": {"0": 1},
                        "branchMap": {},
                        "b": {},
                    }
                },
            )
            target = target_for(
                snapshot,
                kind="web",
                changed_lines={"src/app.ts": [1]},
            )
            with self.assertRaisesRegex(
                ut.UtExecutionError, "Istanbul statementMap line"
            ):
                ut._parse_istanbul(
                    target,
                    ["coverage/coverage-final.json"],
                )

    def test_bad_istanbul_branch_hit_shape_raises_execution_error(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            snapshot = Path(raw)
            write_json(
                snapshot / "coverage/coverage-final.json",
                {
                    str(snapshot.resolve() / "src/app.ts"): {
                        "statementMap": {
                            "0": {"start": {"line": 1}}
                        },
                        "s": {"0": 1},
                        "branchMap": {
                            "0": {"line": 1}
                        },
                        "b": {"0": "oops"},
                    }
                },
            )
            target = target_for(
                snapshot,
                kind="web",
                changed_lines={"src/app.ts": [1]},
            )
            with self.assertRaisesRegex(
                ut.UtExecutionError, "Istanbul branch hits"
            ):
                ut._parse_istanbul(
                    target,
                    ["coverage/coverage-final.json"],
                )

    def test_duplicate_junit_cases_are_counted_individually(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            snapshot = Path(raw)
            write_text(
                snapshot / "reports/junit.xml",
                (
                    '<testsuite name="com.acme.AppTest" tests="2" failures="1" '
                    'errors="0" skipped="0">\n'
                    '  <testcase classname="com.acme.AppTest" name="testRetry" '
                    'time="0.2"><failure message="first"/></testcase>\n'
                    '  <testcase classname="com.acme.AppTest" name="testRetry" '
                    'time="0.1"/>\n'
                    "</testsuite>\n"
                ),
            )
            result = ut._parse_junit(["reports/junit.xml"], snapshot)
            self.assertEqual(result["total"], 2)
            self.assertEqual(result["passed"], 1)
            self.assertEqual(result["failed"], 1)
            self.assertEqual(
                result["failed_names"], ["com.acme.AppTest#testRetry"]
            )


class ProcessHardeningTests(unittest.TestCase):
    def test_timeout_kills_descendant_process_tree(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            pid_file = root / "child.pid"
            script = write_text(
                root / "spawn_child.py",
                (
                    "import pathlib, subprocess, sys, time\n"
                    "child = subprocess.Popen("
                    "[sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                    "pathlib.Path(sys.argv[1]).write_text("
                    "str(child.pid), encoding='utf-8')\n"
                    "print('parent-ready', flush=True)\n"
                    "time.sleep(30)\n"
                ),
            )
            code, elapsed, stdout, _stderr, timed_out = ut._run_command(
                [sys.executable, str(script), str(pid_file)],
                cwd=root,
                timeout=1,
                environment=dict(os.environ),
            )
            self.assertTrue(timed_out)
            self.assertEqual(code, 124)
            self.assertLess(elapsed, 12)
            self.assertIn("parent-ready", stdout)
            child_pid = int(pid_file.read_text(encoding="utf-8"))
            deadline = time.monotonic() + 5
            while process_alive(child_pid) and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertFalse(process_alive(child_pid))

    @unittest.skipUnless(os.name == "nt", "Windows batch invocation only")
    def test_windows_batch_path_and_argument_with_spaces(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            batch = write_text(
                Path(raw) / "directory with spaces" / "echo args.cmd",
                "@echo off\r\necho %~1\r\n",
            )
            completed = common.run(
                [str(batch), "argument with spaces"],
                timeout=20,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(completed.stdout.strip(), "argument with spaces")

            code, _elapsed, stdout, stderr, timed_out = ut._run_command(
                [str(batch), "UT argument with spaces"],
                cwd=batch.parent,
                timeout=20,
                environment=dict(os.environ),
            )
            self.assertFalse(timed_out, stderr)
            self.assertEqual(code, 0, stderr)
            self.assertEqual(stdout.strip(), "UT argument with spaces")


class GitRepositoryHardeningTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("git"), "git is required")
    def test_verify_remote_test_ref_accepts_git_file_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            bare = root / "remote.git"
            bare.mkdir()
            self._git(bare, "init", "--bare")

            main = root / "main"
            main.mkdir()
            self._git(main, "init")
            self._git(main, "config", "user.name", "Synthetic User")
            self._git(main, "config", "user.email", "synthetic@example.invalid")
            self._git(main, "checkout", "-b", "test")
            write_text(main / "file.txt", "synthetic\n")
            self._git(main, "add", "file.txt")
            self._git(main, "commit", "-m", "seed")
            expected = self._git(main, "rev-parse", "HEAD")
            self._git(main, "remote", "add", "origin", str(bare))
            self._git(main, "push", "origin", "test")

            linked = root / "linked worktree"
            self._git(main, "worktree", "add", "--detach", str(linked), expected)
            self.assertTrue((linked / ".git").is_file())

            verified = common.verify_remote_test_ref(linked, "test")
            self.assertEqual(verified["snapshot_sha"], expected)
            self.assertEqual(verified["fetched_sha"], expected)

    @staticmethod
    def _git(repo: Path, *args: str) -> str:
        completed = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr or completed.stdout)
        return completed.stdout.strip()


if __name__ == "__main__":
    unittest.main()
