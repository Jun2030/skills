from __future__ import annotations

import copy
import hashlib
import http.server
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import review_stage4 as stage4  # noqa: E402
import review_tc_env as tc_env  # noqa: E402
import review_ut as ut  # noqa: E402
from review_common import resolve_snapshot_relative_path  # noqa: E402


RUN_ID = "20261222-163654-abcdef0"
FAKE_PHONE = "13900001234"
FAKE_USER_PASSWORD = "FakeUserPass-9f3a!"
FAKE_DB_PASSWORD = "FakeDbPass-7c2d!"
PW_FIELD = "password"
USER_PW_FIELD = "user_" + PW_FIELD


def _write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _write_json(path: Path, payload: object) -> Path:
    return _write_text(path, json.dumps(payload, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------------------
# UT execution primitives
# ---------------------------------------------------------------------------


EMITTER_SOURCE = """import json
import pathlib
import sys
import time

module = sys.argv[1] if len(sys.argv) > 1 else ""
raw_spec = json.loads(pathlib.Path("emit_spec.json").read_text(encoding="utf-8"))
if isinstance(raw_spec.get("modules"), dict):
    raw_spec = raw_spec["modules"].get(module, {})
time.sleep(float(raw_spec.get("sleep", 0)))
for relative, content in (raw_spec.get("files") or {}).items():
    target = pathlib.Path(relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content.encode("utf-8"))
sys.stdout.write(str(raw_spec.get("stdout", "")))
sys.stderr.write(str(raw_spec.get("stderr", "")))
raise SystemExit(int(raw_spec.get("exit", 0)))
"""


def _java_contract(
    command: list[str],
    *,
    tests_glob: str = "target/surefire-reports/TEST-*.xml",
    coverage_glob: str = "target/site/jacoco/jacoco.xml",
    include: tuple[str, ...] = ("src/main/java/**/*.java",),
    exclude: tuple[str, ...] = (),
) -> dict:
    return {
        "contract_version": "recircle/unit-test-contract/v1",
        "repository": {"kind": "java"},
        "modes": {"evidence": {"collect_coverage": True, "command": list(command)}},
        "source": {"include": list(include), "exclude": list(exclude)},
        "tests": {"report_files": [tests_glob]},
        "coverage": {"report_files": [coverage_glob]},
    }


def _web_contract(
    command: list[str],
    *,
    tests_glob: str = "reports/junit.xml",
    coverage_glob: str = "coverage/coverage-final.json",
    include: tuple[str, ...] = ("src/**/*.ts",),
    exclude: tuple[str, ...] = ("src/**/*.spec.ts",),
) -> dict:
    return {
        "contract_version": "recircle/unit-test-contract/v1",
        "repository": {"kind": "web"},
        "modes": {"evidence": {"collect_coverage": True, "command": list(command)}},
        "source": {"include": list(include), "exclude": list(exclude)},
        "tests": {"report_files": [tests_glob]},
        "coverage": {"report_files": [coverage_glob]},
    }


def _write_java_contract(repo: Path, contract: dict | None = None) -> Path:
    payload = contract or _java_contract(
        [sys.executable, "emit_reports.py", "{test_module}"]
    )
    return _write_json(repo / ".quality" / "unit-test.yaml", payload)


def _write_web_contract(repo: Path, contract: dict) -> Path:
    return _write_json(repo / ".quality" / "unit-test.yaml", contract)


def _git_available() -> bool:
    return shutil.which("git") is not None


def _run_git(repo: Path, *args: str) -> str:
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
            f"git {' '.join(args)} failed: {completed.stderr or completed.stdout}"
        )
    return completed.stdout.strip()


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _run_git(repo, "init", "-q")
    _run_git(repo, "config", "user.email", "codex-test@example.invalid")
    _run_git(repo, "config", "user.name", "Codex Test")
    _run_git(repo, "config", "commit.gpgsign", "false")
    _run_git(repo, "config", "core.autocrlf", "false")


def _git_commit_all(repo: Path, message: str) -> str:
    _run_git(repo, "add", "-A")
    _run_git(repo, "commit", "-q", "-m", message)
    return _run_git(repo, "rev-parse", "HEAD").lower()


JUNIT_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<testsuite name="com.acme.AppTest" tests="5" failures="1" errors="1" skipped="1">\n'
    '  <testcase classname="com.acme.AppTest" name="testBeta" time="1.0"/>\n'
    '  <testcase classname="com.acme.AppTest" name="testAlpha" time="2.0">'
    '<failure message="boom">trace</failure></testcase>\n'
    '  <testcase classname="com.acme.AppTest" name="testGamma" time="3.0">'
    '<error message="err">trace</error></testcase>\n'
    '  <testcase classname="com.acme.AppTest" name="testDelta" time="1.5">'
    '<skipped/></testcase>\n'
    '  <testcase classname="com.acme.AppTest" name="testEpsilon" time="0.5"/>\n'
    "</testsuite>\n"
)

JACOCO_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<report name="app">\n'
    '  <counter type="LINE" missed="1" covered="4"/>\n'
    '  <counter type="BRANCH" missed="3" covered="2"/>\n'
    '  <package name="com/acme">\n'
    '    <sourcefile name="App.java">\n'
    '      <line nr="10" mi="0" ci="1" mb="0" cb="1"/>\n'
    '      <line nr="11" mi="2" ci="0" mb="2" cb="0"/>\n'
    '      <line nr="12" mi="0" ci="1" mb="1" cb="1"/>\n'
    '      <line nr="20" mi="0" ci="1" mb="0" cb="0"/>\n'
    '      <line nr="21" mi="0" ci="1" mb="0" cb="0"/>\n'
    "    </sourcefile>\n"
    "  </package>\n"
    "</report>\n"
)


class JacocoCoverageTests(unittest.TestCase):
    def test_changed_line_and_branch_coverage_counts_only_executable_changed_lines(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "repo"
            (snapshot / "src/main/java/com/acme").mkdir(parents=True, exist_ok=True)
            coverage = _write_text(
                snapshot / "target/site/jacoco/jacoco.xml",
                (
                    '<?xml version="1.0" encoding="UTF-8"?>\n'
                    '<report name="app">\n'
                    '  <counter type="LINE" missed="1" covered="3"/>\n'
                    '  <counter type="BRANCH" missed="3" covered="3"/>\n'
                    '  <package name="com/acme">\n'
                    '    <sourcefile name="App.java">\n'
                    '      <line nr="10" mi="0" ci="2" mb="1" cb="1"/>\n'
                    '      <line nr="11" mi="0" ci="1" mb="0" cb="2"/>\n'
                    '      <line nr="12" mi="3" ci="0" mb="2" cb="0"/>\n'
                    '      <line nr="20" mi="0" ci="1" mb="0" cb="0"/>\n'
                    "    </sourcefile>\n"
                    "  </package>\n"
                    "</report>\n"
                ),
            )
            snapshot = snapshot.resolve()
            contract = _java_contract([sys.executable, "-c", "pass"])
            target = ut.UtTarget(
                name="app",
                repo_name="svc",
                snapshot=snapshot,
                kind="java",
                module=".",
                contract=contract,
                changed_lines={
                    "src/main/java/com/acme/App.java": [10, 11, 12, 13],
                },
            )
            changed, actual, reports = ut._parse_jacoco(
                target, ["target/site/jacoco/jacoco.xml"]
            )
            self.assertEqual(reports, [coverage.resolve()])
            self.assertEqual(
                changed,
                {
                    "lineCovered": 2,
                    "lineTotal": 3,
                    "branchCovered": 3,
                    "branchTotal": 6,
                },
            )
            self.assertEqual(
                actual,
                {
                    "lineCovered": 3,
                    "lineTotal": 4,
                    "branchCovered": 3,
                    "branchTotal": 6,
                },
            )
            changed_payload = ut._coverage_payload(changed)
            self.assertEqual(changed_payload["lineRate"], 66.67)
            self.assertEqual(changed_payload["branchRate"], 50.0)
            actual_payload = ut._coverage_payload(actual)
            self.assertEqual(actual_payload["lineRate"], 75.0)
            self.assertEqual(actual_payload["branchRate"], 50.0)

    def test_jacoco_rejects_report_missing_changed_production_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "repo"
            (snapshot / "src/main/java/com/acme").mkdir(parents=True, exist_ok=True)
            _write_text(
                snapshot / "target/site/jacoco/jacoco.xml",
                (
                    '<report name="app">\n'
                    '  <counter type="LINE" missed="0" covered="1"/>\n'
                    '  <package name="com/acme">\n'
                    '    <sourcefile name="App.java">\n'
                    '      <line nr="10" mi="0" ci="1"/>\n'
                    "    </sourcefile>\n"
                    "  </package>\n"
                    "</report>\n"
                ),
            )
            contract = _java_contract([sys.executable, "-c", "pass"])
            target = ut.UtTarget(
                name="svc",
                repo_name="svc",
                snapshot=snapshot.resolve(),
                kind="java",
                module=".",
                contract=contract,
                changed_lines={
                    "src/main/java/com/acme/App.java": [10],
                    "src/main/java/com/acme/Missing.java": [5],
                },
            )
            with self.assertRaises(ut.UtExecutionError) as ctx:
                ut._parse_jacoco(target, ["target/site/jacoco/jacoco.xml"])
            message = str(ctx.exception)
            self.assertIn("遗漏含需求变更的生产文件", message)
            self.assertIn("src/main/java/com/acme/Missing.java", message)

    def test_module_prefix_and_missing_branch_data_yield_null_branch_rate(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "repo"
            (snapshot / "order-service").mkdir(parents=True, exist_ok=True)
            _write_text(
                snapshot / "target/site/jacoco/order.xml",
                (
                    '<?xml version="1.0" encoding="UTF-8"?>\n'
                    '<report name="order">\n'
                    '  <counter type="LINE" missed="0" covered="1"/>\n'
                    '  <package name="com/acme">\n'
                    '    <sourcefile name="Order.java">\n'
                    '      <line nr="5" mi="0" ci="1"/>\n'
                    "    </sourcefile>\n"
                    "  </package>\n"
                    "</report>\n"
                ),
            )
            contract = _java_contract([sys.executable, "-c", "pass"])
            target = ut.UtTarget(
                name="svc/order-service",
                repo_name="svc",
                snapshot=snapshot.resolve(),
                kind="java",
                module="order-service",
                contract=contract,
                changed_lines={
                    "order-service/src/main/java/com/acme/Order.java": [5, 6]
                },
            )
            changed, actual, _ = ut._parse_jacoco(
                target, ["target/site/jacoco/order.xml"]
            )
            self.assertEqual(changed["lineCovered"], 1)
            self.assertEqual(changed["lineTotal"], 1)
            self.assertEqual(changed["branchCovered"], 0)
            self.assertEqual(changed["branchTotal"], 0)
            self.assertEqual(actual["lineCovered"], 1)
            self.assertEqual(actual["lineTotal"], 1)
            self.assertEqual(actual["branchTotal"], 0)
            changed_payload = ut._coverage_payload(changed)
            self.assertEqual(changed_payload["lineRate"], 100.0)
            self.assertIsNone(changed_payload["branchRate"])
            actual_payload = ut._coverage_payload(actual)
            self.assertEqual(actual_payload["lineRate"], 100.0)
            self.assertIsNone(actual_payload["branchRate"])

    def test_multiple_jacoco_reports_sum_whole_module_and_merge_changed_lines(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "repo"
            (snapshot / "src/main/java/com/acme").mkdir(parents=True, exist_ok=True)
            base = snapshot / "target/site"
            _write_text(
                base / "jacoco-app.xml",
                (
                    '<report name="app">\n'
                    '  <counter type="LINE" missed="0" covered="1"/>\n'
                    '  <counter type="BRANCH" missed="0" covered="1"/>\n'
                    '  <package name="com/acme"><sourcefile name="App.java">\n'
                    '    <line nr="10" mi="0" ci="1" mb="0" cb="1"/>\n'
                    "  </sourcefile></package>\n"
                    "</report>\n"
                ),
            )
            _write_text(
                base / "jacoco-util.xml",
                (
                    '<report name="util">\n'
                    '  <counter type="LINE" missed="1" covered="0"/>\n'
                    '  <counter type="BRANCH" missed="2" covered="0"/>\n'
                    '  <package name="com/acme"><sourcefile name="Util.java">\n'
                    '    <line nr="7" mi="2" ci="0" mb="2" cb="0"/>\n'
                    "  </sourcefile></package>\n"
                    "</report>\n"
                ),
            )
            contract = _java_contract([sys.executable, "-c", "pass"])
            target = ut.UtTarget(
                name="svc",
                repo_name="svc",
                snapshot=snapshot.resolve(),
                kind="java",
                module=".",
                contract=contract,
                changed_lines={
                    "src/main/java/com/acme/App.java": [10, 99],
                    "src/main/java/com/acme/Util.java": [7],
                },
            )
            changed, actual, reports = ut._parse_jacoco(
                target, ["target/site/jacoco-*.xml"]
            )
            self.assertEqual(
                [path.name for path in reports], ["jacoco-app.xml", "jacoco-util.xml"]
            )
            self.assertEqual(
                changed,
                {
                    "lineCovered": 1,
                    "lineTotal": 2,
                    "branchCovered": 1,
                    "branchTotal": 3,
                },
            )
            self.assertEqual(
                actual,
                {
                    "lineCovered": 1,
                    "lineTotal": 2,
                    "branchCovered": 1,
                    "branchTotal": 3,
                },
            )

    def test_zero_denominators_yield_null_rates(self) -> None:
        payload = ut._coverage_payload(
            {
                "lineCovered": 0,
                "lineTotal": 0,
                "branchCovered": 0,
                "branchTotal": 0,
            }
        )
        self.assertIsNone(payload["lineRate"])
        self.assertIsNone(payload["branchRate"])

    def test_missing_jacoco_report_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "repo"
            snapshot.mkdir()
            contract = _java_contract([sys.executable, "-c", "pass"])
            target = ut.UtTarget(
                name="svc",
                repo_name="svc",
                snapshot=snapshot.resolve(),
                kind="java",
                module=".",
                contract=contract,
                changed_lines={},
            )
            with self.assertRaises(ut.UtExecutionError) as ctx:
                ut._parse_jacoco(target, ["target/site/jacoco/jacoco.xml"])
            self.assertIn("未生成 JaCoCo XML 覆盖率报告", str(ctx.exception))

    def test_report_without_top_level_counters_counts_lines_not_instructions(
        self,
    ) -> None:
        # Finding: the sourcefile fallback in _counter_totals sums mi/ci instruction
        # counters as if they were line counts (2 covered/5 total instead of 1/2).
        import xml.etree.ElementTree as ET

        root = ET.fromstring(
            '<report name="app"><package name="com/acme"><sourcefile name="App.java">'
            '<line nr="10" mi="0" ci="2" mb="0" cb="0"/>'
            '<line nr="11" mi="3" ci="0" mb="0" cb="0"/>'
            "</sourcefile></package></report>"
        )
        counters, _ = ut._counter_totals(root)
        self.assertEqual(counters["lineCovered"], 1)
        self.assertEqual(counters["lineTotal"], 2)


class IstanbulCoverageTests(unittest.TestCase):
    def _write_snapshot(self, base: Path) -> tuple[Path, dict]:
        snapshot = base / "web"
        (snapshot / "src/utils").mkdir(parents=True, exist_ok=True)
        _write_text(snapshot / "src/utils/price.ts", "export const price = 1;\n")
        _write_text(snapshot / "src/utils/math.ts", "export const add = 1;\n")
        contract = _web_contract(["pnpm", "test:unit"])
        return snapshot.resolve(), contract

    def test_istanbul_line_and_branch_coverage_on_changed_scope_and_module(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, contract = self._write_snapshot(Path(tmp))
            math_key = (snapshot / "src/utils/math.ts").as_posix()
            payload = {
                "src/utils/price.ts": {
                    "path": "src/utils/price.ts",
                    "statementMap": {
                        "0": {"start": {"line": 10, "column": 0}},
                        "1": {"start": {"line": 10, "column": 6}},
                        "2": {"start": {"line": 11, "column": 0}},
                        "3": {"start": {"line": 12, "column": 0}},
                        "4": {"start": {"line": 15, "column": 0}},
                    },
                    "s": {"0": 1, "1": 0, "2": 0, "3": 2, "4": 0},
                    "branchMap": {
                        "0": {
                            "line": 10,
                            "type": "if",
                            "loc": {"start": {"line": 10}},
                        },
                        "1": {
                            "type": "if",
                            "loc": {"start": {"line": 11}},
                        },
                        "2": {
                            "line": 15,
                            "type": "cond-expr",
                            "loc": {"start": {"line": 15}},
                        },
                        "3": {
                            "line": 13,
                            "type": "if",
                            "loc": {"start": {"line": 13}},
                        },
                    },
                    "b": {"0": [1, 0], "1": [0, 0], "2": [1, 1], "3": [1, 1]},
                },
                math_key: {
                    "path": math_key,
                    "statementMap": {"0": {"start": {"line": 3, "column": 0}}},
                    "s": {"0": 1},
                    "branchMap": {},
                    "b": {},
                },
                "src/utils/price.spec.ts": {
                    "path": "src/utils/price.spec.ts",
                    "statementMap": {
                        "0": {"start": {"line": 1, "column": 0}},
                        "1": {"start": {"line": 2, "column": 0}},
                    },
                    "s": {"0": 1, "1": 0},
                    "branchMap": {"0": {"line": 1, "loc": {"start": {"line": 1}}}},
                    "b": {"0": [1, 1]},
                },
            }
            report = _write_json(
                snapshot / "coverage/coverage-final.json", payload
            )
            target = ut.UtTarget(
                name="web",
                repo_name="web",
                snapshot=snapshot,
                kind="web",
                module=".",
                contract=contract,
                changed_lines={
                    "src/utils/price.ts": [10, 11, 12, 13],
                    "src/utils/math.ts": [3, 4],
                },
            )
            changed, actual, reports = ut._parse_istanbul(
                target, ["coverage/coverage-final.json"]
            )
            self.assertEqual(reports, [report.resolve()])
            self.assertEqual(
                changed,
                {
                    "lineCovered": 3,
                    "lineTotal": 4,
                    "branchCovered": 3,
                    "branchTotal": 6,
                },
            )
            self.assertEqual(
                actual,
                {
                    "lineCovered": 3,
                    "lineTotal": 5,
                    "branchCovered": 5,
                    "branchTotal": 8,
                },
            )
            changed_payload = ut._coverage_payload(changed)
            self.assertEqual(changed_payload["lineRate"], 75.0)
            self.assertEqual(changed_payload["branchRate"], 50.0)
            actual_payload = ut._coverage_payload(actual)
            self.assertEqual(actual_payload["lineRate"], 60.0)
            self.assertEqual(actual_payload["branchRate"], 62.5)
            self.assertIsNone(
                ut._relative_coverage_path(
                    (Path(tmp) / "outside/other.ts").as_posix(), snapshot
                )
            )

    def test_istanbul_without_branches_yields_null_branch_rate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, contract = self._write_snapshot(Path(tmp))
            _write_json(
                snapshot / "coverage/coverage-final.json",
                {
                    "src/utils/math.ts": {
                        "statementMap": {"0": {"start": {"line": 3, "column": 0}}},
                        "s": {"0": 1},
                        "branchMap": {},
                        "b": {},
                    }
                },
            )
            target = ut.UtTarget(
                name="web",
                repo_name="web",
                snapshot=snapshot,
                kind="web",
                module=".",
                contract=contract,
                changed_lines={"src/utils/math.ts": [3]},
            )
            changed, actual, _ = ut._parse_istanbul(
                target, ["coverage/coverage-final.json"]
            )
            self.assertEqual(changed["lineCovered"], 1)
            self.assertEqual(changed["lineTotal"], 1)
            self.assertEqual(changed["branchTotal"], 0)
            self.assertEqual(actual["branchTotal"], 0)
            self.assertEqual(ut._coverage_payload(actual)["lineRate"], 100.0)
            self.assertIsNone(ut._coverage_payload(changed)["branchRate"])
            self.assertIsNone(ut._coverage_payload(actual)["branchRate"])

    def test_istanbul_rejects_report_missing_changed_production_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, contract = self._write_snapshot(Path(tmp))
            _write_json(
                snapshot / "coverage/coverage-final.json",
                {
                    "src/utils/price.ts": {
                        "statementMap": {"0": {"start": {"line": 10, "column": 0}}},
                        "s": {"0": 1},
                        "branchMap": {},
                        "b": {},
                    }
                },
            )
            target = ut.UtTarget(
                name="web",
                repo_name="web",
                snapshot=snapshot,
                kind="web",
                module=".",
                contract=contract,
                changed_lines={
                    "src/utils/price.ts": [10],
                    "src/utils/math.ts": [3],
                },
            )
            with self.assertRaises(ut.UtExecutionError) as ctx:
                ut._parse_istanbul(target, ["coverage/coverage-final.json"])
            message = str(ctx.exception)
            self.assertIn("遗漏含需求变更的生产文件", message)
            self.assertIn("src/utils/math.ts", message)

    def test_istanbul_missing_report_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, contract = self._write_snapshot(Path(tmp))
            target = ut.UtTarget(
                name="web",
                repo_name="web",
                snapshot=snapshot,
                kind="web",
                module=".",
                contract=contract,
                changed_lines={"src/utils/price.ts": [10]},
            )
            with self.assertRaises(ut.UtExecutionError) as ctx:
                ut._parse_istanbul(target, ["coverage/coverage-final.json"])
            self.assertIn("未生成 Istanbul JSON 覆盖率报告", str(ctx.exception))


@unittest.skipUnless(_git_available(), "git is required")
class UtScopeTests(unittest.TestCase):
    def _make_repo(self, base: Path, name: str = "svc") -> tuple[Path, str]:
        repo = base / name
        _init_git_repo(repo)
        _write_java_contract(repo)
        _write_text(repo / "emit_reports.py", EMITTER_SOURCE)
        lines = [f"// production line {index}" for index in range(1, 21)]
        _write_text(
            repo / "src/main/java/com/acme/App.java", "\n".join(lines) + "\n"
        )
        sha = _git_commit_all(repo, "initial")
        return repo.resolve(), sha

    def test_run_ut_execution_tracks_requirement_commit_lines_and_keeps_failures(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo, _ = self._make_repo(base)
            source = repo / "src/main/java/com/acme/App.java"
            lines = source.read_text(encoding="utf-8").splitlines()
            lines[9] = "// production line 10 updated for 4187"
            lines[10] = "// production line 11 updated for 4187"
            lines[11] = "// production line 12 updated for 4187"
            lines.extend(
                [
                    "// production line 21 added for 4187",
                    "// production line 22 added for 4187",
                ]
            )
            _write_text(source, "\n".join(lines) + "\n")
            commit = _git_commit_all(repo, "4187 change")
            relative = "src/main/java/com/acme/App.java"
            self.assertEqual(
                ut._git_blame_changed_lines(repo, {commit}, [relative]),
                {relative: [10, 11, 12, 21, 22]},
            )
            _write_json(
                repo / "emit_spec.json",
                {
                    "files": {
                        "target/surefire-reports/TEST-com.acme.AppTest.xml": JUNIT_XML,
                        "target/site/jacoco/jacoco.xml": JACOCO_XML,
                    },
                    "stdout": "tests done\n",
                    "exit": 0,
                },
            )
            manifest = {
                "run_id": RUN_ID,
                "timezone": "Asia/Shanghai",
                "repos": [
                    {
                        "name": "svc",
                        "kind": "backend",
                        "snapshot_sha": commit,
                        "snapshot_path": str(repo),
                        "is_document_repo": False,
                    }
                ],
            }
            change_set = {
                "requirements": ["4187"],
                "commits": [
                    {
                        "sha": commit,
                        "repo": "svc",
                        "author": "Tester",
                        "timestamp": 1,
                        "subject": "4187 change",
                        "requirements": ["4187"],
                        "files": [relative],
                    }
                ],
                "files": [{"repo": "svc", "path": relative, "commits": [commit]}],
            }
            run_dir = base / "run"
            result = ut.run_ut_execution(run_dir, manifest, change_set)
            self.assertEqual(result["status"], "COMPLETED")
            self.assertEqual(result["message"], "")
            self.assertEqual(result["progress"], {"completed": 1, "total": 1})
            self.assertRegex(
                result["finishedAt"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$"
            )
            data = result["data"]
            self.assertIsNotNone(data)
            aggregate = data["aggregate"]
            self.assertEqual(aggregate["lineCovered"], 3)
            self.assertEqual(aggregate["lineTotal"], 4)
            self.assertEqual(aggregate["lineRate"], 75.0)
            self.assertEqual(aggregate["branchCovered"], 2)
            self.assertEqual(aggregate["branchTotal"], 5)
            self.assertEqual(aggregate["branchRate"], 40.0)
            self.assertEqual(aggregate["testsTotal"], 4)
            self.assertEqual(aggregate["testsPassed"], 2)
            self.assertEqual(aggregate["testsFailed"], 2)
            self.assertEqual(aggregate["duration"], "00:08")
            self.assertEqual(len(data["modules"]), 1)
            module = data["modules"][0]
            self.assertEqual(module["name"], "svc")
            self.assertEqual(module["sublabel"], "Java · 全量单测")
            self.assertEqual(module["status"], "COMPLETED")
            self.assertEqual(module["record"], f"UT-{RUN_ID}-svc")
            self.assertEqual(
                module["evidencePath"], f".data/evidence/ut/{RUN_ID}/svc/"
            )
            self.assertEqual(module["actual"]["lineCovered"], 4)
            self.assertEqual(module["actual"]["lineTotal"], 5)
            self.assertEqual(module["actual"]["lineRate"], 80.0)
            self.assertEqual(module["actual"]["branchCovered"], 2)
            self.assertEqual(module["actual"]["branchTotal"], 5)
            self.assertEqual(module["actual"]["branchRate"], 40.0)
            self.assertEqual(
                module["tests"],
                {"total": 4, "passed": 2, "failed": 2, "duration": "00:08"},
            )
            self.assertEqual(module["failures"], "2 项失败：testAlpha、testGamma")
            evidence_dir = run_dir / "evidence" / "ut" / RUN_ID / "svc"
            self.assertEqual(
                sorted(path.name for path in evidence_dir.iterdir()),
                [
                    "TEST-com.acme.AppTest.xml",
                    "command.json",
                    "jacoco.xml",
                    "run.log",
                    "summary.json",
                ],
            )
            summary = json.loads(
                (evidence_dir / "summary.json").read_text(encoding="utf-8")
            )
            self.assertEqual(summary["tests"]["skipped"], 1)
            self.assertEqual(summary["changed"]["lineRate"], 75.0)
            self.assertEqual(summary["actual"]["lineRate"], 80.0)
            command_record = json.loads(
                (evidence_dir / "command.json").read_text(encoding="utf-8")
            )
            self.assertEqual(command_record["exitCode"], 0)
            self.assertFalse(command_record["timedOut"])
            self.assertIn(
                "-Dmaven.test.failure.ignore=true", command_record["command"]
            )
            log_text = (evidence_dir / "run.log").read_text(encoding="utf-8")
            self.assertIn("exit_code=0", log_text)

    def test_nonzero_exit_requires_matching_junit_failure_evidence(self) -> None:
        passing_junit = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<testsuite name="com.acme.AppTest" tests="1" failures="0" '
            'errors="0" skipped="0">\n'
            '  <testcase classname="com.acme.AppTest" name="testOne" time="0.2"/>\n'
            "</testsuite>\n"
        )
        failing_junit = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<testsuite name="com.acme.AppTest" tests="1" failures="1" '
            'errors="0" skipped="0">\n'
            '  <testcase classname="com.acme.AppTest" name="testOne" time="0.2">'
            '<failure message="boom">trace</failure></testcase>\n'
            "</testsuite>\n"
        )
        variants = [
            (
                "nonzero_without_failure",
                {
                    "files": {
                        "target/surefire-reports/TEST-com.acme.AppTest.xml": passing_junit,
                        "target/site/jacoco/jacoco.xml": JACOCO_XML,
                    },
                    "stderr": "surefire crashed\n",
                    "exit": 1,
                },
                "FAILED",
                "测试命令异常退出（exit_code=1）",
            ),
            (
                "nonzero_with_failure",
                {
                    "files": {
                        "target/surefire-reports/TEST-com.acme.AppTest.xml": failing_junit,
                        "target/site/jacoco/jacoco.xml": JACOCO_XML,
                    },
                    "exit": 1,
                },
                "COMPLETED",
                "",
            ),
        ]
        for label, spec, expected_status, expected_message in variants:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                repo, sha = self._make_repo(base)
                _write_json(repo / "emit_spec.json", spec)
                relative = "src/main/java/com/acme/App.java"
                manifest = {
                    "run_id": RUN_ID,
                    "timezone": "Asia/Shanghai",
                    "repos": [
                        {
                            "name": "svc",
                            "snapshot_path": str(repo),
                            "is_document_repo": False,
                        }
                    ],
                }
                change_set = {
                    "requirements": ["4187"],
                    "commits": [{"repo": "svc", "sha": sha}],
                    "files": [{"repo": "svc", "path": relative}],
                }
                result = ut.run_ut_execution(
                    base / "run",
                    manifest,
                    change_set,
                )
                self.assertEqual(result["status"], expected_status)
                if expected_message:
                    self.assertIn(expected_message, result["message"])
                    self.assertIsNone(result["data"])
                    self.assertEqual(result["progress"], {"completed": 0, "total": 1})
                else:
                    self.assertIsInstance(result["data"], dict)
                    self.assertEqual(result["data"]["aggregate"]["testsFailed"], 1)
                    self.assertEqual(result["data"]["aggregate"]["lineRate"], 75.0)

    def test_inconsistent_junit_suite_counts_fail_without_metrics(self) -> None:
        cases = [
            (
                "truncated_cases",
                (
                    '<testsuite name="com.acme.AppTest" tests="2" failures="0" '
                    'errors="0" skipped="0">\n'
                    '  <testcase classname="com.acme.AppTest" name="testOne" time="0.2"/>\n'
                    "</testsuite>\n"
                ),
                "单测报告不完整",
            ),
            (
                "failure_count_mismatch",
                (
                    '<testsuite name="com.acme.AppTest" tests="1" failures="0" '
                    'errors="0" skipped="0">\n'
                    '  <testcase classname="com.acme.AppTest" name="testOne" time="0.2">'
                    '<failure message="boom">trace</failure></testcase>\n'
                    "</testsuite>\n"
                ),
                "failures 计数不一致",
            ),
            (
                "failure_count_without_tests_attribute",
                (
                    '<testsuite name="com.acme.AppTest" failures="0" '
                    'errors="0" skipped="0">\n'
                    '  <testcase classname="com.acme.AppTest" name="testOne" time="0.2">'
                    '<failure message="boom">trace</failure></testcase>\n'
                    "</testsuite>\n"
                ),
                "failures 计数不一致",
            ),
        ]
        for label, junit, expected in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                repo, sha = self._make_repo(base)
                _write_json(
                    repo / "emit_spec.json",
                    {
                        "files": {
                            "target/surefire-reports/TEST-com.acme.AppTest.xml": junit,
                            "target/site/jacoco/jacoco.xml": JACOCO_XML,
                        },
                        "exit": 0,
                    },
                )
                manifest = {
                    "run_id": RUN_ID,
                    "timezone": "Asia/Shanghai",
                    "repos": [
                        {
                            "name": "svc",
                            "snapshot_path": str(repo),
                            "is_document_repo": False,
                        }
                    ],
                }
                change_set = {
                    "requirements": ["4187"],
                    "commits": [{"repo": "svc", "sha": sha}],
                    "files": [
                        {
                            "repo": "svc",
                            "path": "src/main/java/com/acme/App.java",
                        }
                    ],
                }
                result = ut.run_ut_execution(
                    base / "run",
                    manifest,
                    change_set,
                )
                self.assertEqual(result["status"], "FAILED")
                self.assertIsNone(result["data"])
                self.assertIn(expected, result["message"])

    def test_module_seconds_are_rounded_individually_before_summing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo_a, sha_a = self._make_repo(base, "svc-a")
            repo_b, sha_b = self._make_repo(base, "svc-b")
            junit = (
                '<testsuite name="com.acme.AppTest" tests="1" failures="0" '
                'errors="0" skipped="0">\n'
                '  <testcase classname="com.acme.AppTest" name="testOne" time="0.6"/>\n'
                "</testsuite>\n"
            )
            for repo in (repo_a, repo_b):
                _write_json(
                    repo / "emit_spec.json",
                    {
                        "files": {
                            "target/surefire-reports/TEST-com.acme.AppTest.xml": junit,
                            "target/site/jacoco/jacoco.xml": JACOCO_XML,
                        },
                        "exit": 0,
                    },
                )
            relative = "src/main/java/com/acme/App.java"
            manifest = {
                "run_id": RUN_ID,
                "timezone": "Asia/Shanghai",
                "repos": [
                    {
                        "name": "svc-a",
                        "snapshot_path": str(repo_a),
                        "is_document_repo": False,
                    },
                    {
                        "name": "svc-b",
                        "snapshot_path": str(repo_b),
                        "is_document_repo": False,
                    },
                ],
            }
            change_set = {
                "requirements": ["4187"],
                "commits": [
                    {"repo": "svc-a", "sha": sha_a},
                    {"repo": "svc-b", "sha": sha_b},
                ],
                "files": [
                    {"repo": "svc-a", "path": relative},
                    {"repo": "svc-b", "path": relative},
                ],
            }
            result = ut.run_ut_execution(
                base / "run",
                manifest,
                change_set,
            )
            self.assertEqual(result["status"], "COMPLETED")
            data = result["data"]
            self.assertEqual(data["aggregate"]["duration"], "00:02")
            self.assertEqual(
                [module["tests"]["duration"] for module in data["modules"]],
                ["00:01", "00:01"],
            )

    def test_missing_or_malformed_reports_fail_without_partial_metrics(self) -> None:
        variants = [
            (
                "missing_junit",
                {"files": {"target/site/jacoco/jacoco.xml": JACOCO_XML}, "stdout": "no junit\n"},
                "未取得有效单测结果",
            ),
            (
                "missing_coverage",
                {
                    "files": {
                        "target/surefire-reports/TEST-com.acme.AppTest.xml": JUNIT_XML
                    }
                },
                "未生成 JaCoCo XML 覆盖率报告",
            ),
            (
                "malformed_coverage",
                {
                    "files": {
                        "target/surefire-reports/TEST-com.acme.AppTest.xml": JUNIT_XML,
                        "target/site/jacoco/jacoco.xml": "<report><broken>",
                    }
                },
                "无法解析 JaCoCo XML",
            ),
        ]
        for label, spec, fragment in variants:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                repo, sha = self._make_repo(base)
                _write_json(repo / "emit_spec.json", spec)
                relative = "src/main/java/com/acme/App.java"
                manifest = {
                    "run_id": RUN_ID,
                    "timezone": "Asia/Shanghai",
                    "repos": [
                        {
                            "name": "svc",
                            "snapshot_path": str(repo),
                            "is_document_repo": False,
                        }
                    ],
                }
                change_set = {
                    "commits": [{"repo": "svc", "sha": sha}],
                    "files": [{"repo": "svc", "path": relative}],
                }
                result = ut.run_ut_execution(base / "run", manifest, change_set)
                self.assertEqual(result["status"], "FAILED")
                self.assertIsNone(result["data"])
                self.assertEqual(result["progress"], {"completed": 0, "total": 1})
                self.assertIn(fragment, result["message"])
                self.assertIn("svc", result["message"])

    def test_timeout_fails_without_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo, sha = self._make_repo(base)
            _write_json(repo / "emit_spec.json", {"sleep": 5, "files": {}})
            relative = "src/main/java/com/acme/App.java"
            manifest = {
                "run_id": RUN_ID,
                "timezone": "Asia/Shanghai",
                "repos": [
                    {
                        "name": "svc",
                        "snapshot_path": str(repo),
                        "is_document_repo": False,
                    }
                ],
            }
            change_set = {
                "commits": [{"repo": "svc", "sha": sha}],
                "files": [{"repo": "svc", "path": relative}],
            }
            result = ut.run_ut_execution(
                base / "run", manifest, change_set, timeout=1
            )
            self.assertEqual(result["status"], "FAILED")
            self.assertIsNone(result["data"])
            self.assertEqual(result["progress"], {"completed": 0, "total": 1})
            self.assertIn("全量单测超时（1s）", result["message"])

    def test_partial_result_keeps_completed_evidence_but_no_complete_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo_a, sha_a = self._make_repo(base, "svc-a")
            repo_b, sha_b = self._make_repo(base, "svc-b")
            _write_json(
                repo_a / "emit_spec.json",
                {
                    "files": {
                        "target/surefire-reports/TEST-com.acme.AppTest.xml": JUNIT_XML,
                        "target/site/jacoco/jacoco.xml": JACOCO_XML,
                    }
                },
            )
            _write_json(
                repo_b / "emit_spec.json",
                {"files": {}, "stderr": "mock suite crashed\n", "exit": 1},
            )
            relative = "src/main/java/com/acme/App.java"
            manifest = {
                "run_id": RUN_ID,
                "timezone": "Asia/Shanghai",
                "repos": [
                    {
                        "name": "svc-a",
                        "snapshot_path": str(repo_a),
                        "is_document_repo": False,
                    },
                    {
                        "name": "svc-b",
                        "snapshot_path": str(repo_b),
                        "is_document_repo": False,
                    },
                ],
            }
            change_set = {
                "commits": [
                    {"repo": "svc-a", "sha": sha_a},
                    {"repo": "svc-b", "sha": sha_b},
                ],
                "files": [
                    {"repo": "svc-a", "path": relative},
                    {"repo": "svc-b", "path": relative},
                ],
            }
            run_dir = base / "run"
            result = ut.run_ut_execution(run_dir, manifest, change_set)
            self.assertEqual(result["status"], "PARTIAL")
            self.assertEqual(result["progress"], {"completed": 1, "total": 2})
            self.assertIn("svc-b", result["message"])
            self.assertIn("未取得有效单测结果", result["message"])
            self.assertIn("mock suite crashed", result["message"])
            self.assertNotIn("svc-a:", result["message"])
            self.assertIsInstance(result["data"], dict)
            self.assertEqual(len(result["data"]["modules"]), 1)
            self.assertEqual(result["data"]["modules"][0]["name"], "svc-a")
            self.assertEqual(result["data"]["aggregate"]["testsTotal"], 4)
            self.assertEqual(result["data"]["aggregate"]["testsFailed"], 2)
            self.assertIn("svc-b", result["data"]["errors"][0])
            self.assertTrue(
                (run_dir / "evidence" / "ut" / RUN_ID / "svc-a" / "run.log").is_file()
            )

    def test_no_affected_production_modules_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo, sha = self._make_repo(base)
            manifest = {
                "run_id": RUN_ID,
                "timezone": "Asia/Shanghai",
                "repos": [
                    {
                        "name": "docs",
                        "snapshot_path": str(base / "missing-docs"),
                        "is_document_repo": True,
                    },
                    {
                        "name": "svc",
                        "snapshot_path": str(repo),
                        "is_document_repo": False,
                    },
                ],
            }
            change_set = {
                "commits": [{"repo": "svc", "sha": sha}],
                "files": [{"repo": "svc", "path": "README.md"}],
            }
            result = ut.run_ut_execution(base / "run", manifest, change_set)
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIsNone(result["data"])
            self.assertEqual(result["progress"], {"completed": 0, "total": 0})
            self.assertIn("NO_AFFECTED_PRODUCTION_MODULES", result["message"])

    def test_deleted_production_files_still_target_affected_module(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "svc"
            _write_java_contract(repo)
            manifest = {
                "run_id": RUN_ID,
                "timezone": "Asia/Shanghai",
                "repos": [
                    {
                        "name": "svc",
                        "snapshot_path": str(repo.resolve()),
                        "is_document_repo": False,
                    }
                ],
            }
            change_set = {
                "commits": [{"repo": "svc", "sha": "a" * 40}],
                "files": [
                    {
                        "repo": "svc",
                        "path": "src/main/java/com/acme/DeletedService.java",
                    }
                ],
            }
            targets = ut._prepare_targets(manifest, change_set)
            self.assertEqual(len(targets), 1)
            self.assertEqual(targets[0].name, "svc")
            self.assertEqual(targets[0].module, ".")
            self.assertEqual(targets[0].changed_lines, {})

    def test_test_only_changes_still_target_affected_modules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            web = base / "web"
            _write_web_contract(web, _web_contract(["pnpm", "test:unit"]))
            web_targets = ut._prepare_targets(
                {
                    "repos": [
                        {
                            "name": "web",
                            "snapshot_path": str(web.resolve()),
                            "is_document_repo": False,
                        }
                    ]
                },
                {
                    "files": [
                        {"repo": "web", "path": "src/utils/price.spec.ts"}
                    ]
                },
            )
            self.assertEqual(len(web_targets), 1)
            self.assertEqual(web_targets[0].kind, "web")
            self.assertEqual(web_targets[0].changed_lines, {})

            service = base / "svc"
            _write_java_contract(service)
            java_targets = ut._prepare_targets(
                {
                    "repos": [
                        {
                            "name": "svc",
                            "snapshot_path": str(service.resolve()),
                            "is_document_repo": False,
                        }
                    ]
                },
                {
                    "files": [
                        {
                            "repo": "svc",
                            "path": "order-service/src/test/java/com/acme/OrderTest.java",
                        }
                    ]
                },
            )
            self.assertEqual(len(java_targets), 1)
            self.assertEqual(java_targets[0].module, "order-service")
            self.assertEqual(java_targets[0].changed_lines, {})

    def test_web_scope_excludes_style_lines_and_stylesheet_targets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "web"
            _init_git_repo(repo)
            contract = _web_contract(
                ["pnpm", "test:unit"],
                tests_glob="reports/junit.xml",
                coverage_glob="coverage/coverage-final.json",
                include=("src/**/*",),
                exclude=(),
            )
            _write_web_contract(repo, contract)
            _write_text(
                repo / "src/views/Page.vue",
                "\n".join(
                    [
                        "<template>",
                        "  <div>{{ total }}</div>",
                        "</template>",
                        "<script setup>",
                        "const total = 1;",
                        "</script>",
                        "<style scoped>",
                        ".page { color: red; }",
                        "</style>",
                    ]
                )
                + "\n",
            )
            _write_text(repo / "src/styles/theme.css", ".root { color: blue; }\n")
            _write_text(repo / "src/utils/format.ts", "export const fmt = 1;\n")
            sha = _git_commit_all(repo, "initial")
            manifest = {
                "repos": [
                    {
                        "name": "web",
                        "snapshot_path": str(repo.resolve()),
                        "is_document_repo": False,
                    }
                ]
            }
            change_set = {
                "commits": [{"repo": "web", "sha": sha}],
                "files": [
                    {"repo": "web", "path": "src/views/Page.vue"},
                    {"repo": "web", "path": "src/styles/theme.css"},
                    {"repo": "web", "path": "src/utils/format.ts"},
                ],
            }
            targets = ut._prepare_targets(manifest, change_set)
            self.assertEqual(len(targets), 1)
            target = targets[0]
            self.assertEqual(target.kind, "web")
            self.assertEqual(
                target.changed_lines,
                {
                    "src/views/Page.vue": [1, 2, 3, 4, 5, 6],
                    "src/utils/format.ts": [1],
                },
            )


class FullTestCommandTests(unittest.TestCase):
    def test_java_command_expands_placeholders_and_adds_failure_ignore(self) -> None:
        contract = _java_contract(
            ["mvn", "test", "{test_classes}", "-pl", "{test_modules}"]
        )
        target = ut.UtTarget(
            name="svc/order-service",
            repo_name="svc",
            snapshot=Path("."),
            kind="java",
            module="order-service",
            contract=contract,
            changed_lines={},
        )
        command = ut._full_test_command(target)
        executable = "mvn.cmd" if os.name == "nt" else "mvn"
        self.assertEqual(
            command,
            [
                executable,
                "-Dmaven.test.failure.ignore=true",
                "test",
                "-pl",
                "order-service",
                "-am",
            ],
        )

    def test_java_root_module_and_web_package_manager_normalization(self) -> None:
        java_contract = _java_contract(["mvn", "verify"])
        java_target = ut.UtTarget(
            name="svc",
            repo_name="svc",
            snapshot=Path("."),
            kind="java",
            module=".",
            contract=java_contract,
            changed_lines={},
        )
        java_command = ut._full_test_command(java_target)
        mvn = "mvn.cmd" if os.name == "nt" else "mvn"
        self.assertEqual(
            java_command, [mvn, "-Dmaven.test.failure.ignore=true", "verify"]
        )
        self.assertEqual(
            java_command.count("-Dmaven.test.failure.ignore=true"), 1
        )
        web_contract = _web_contract(["pnpm", "run", "test:unit"])
        web_target = ut.UtTarget(
            name="web",
            repo_name="web",
            snapshot=Path("."),
            kind="web",
            module=".",
            contract=web_contract,
            changed_lines={},
        )
        pnpm = "pnpm.cmd" if os.name == "nt" else "pnpm"
        self.assertEqual(
            ut._full_test_command(web_target), [pnpm, "run", "test:unit"]
        )


class ContractLoadingTests(unittest.TestCase):
    def test_contract_loader_enforces_supported_version_and_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            valid = _java_contract([sys.executable, "-c", "pass"])
            path = _write_json(base / "valid.yaml", valid)
            self.assertEqual(ut._load_contract(path)["repository"]["kind"], "java")

            bad_version = copy.deepcopy(valid)
            bad_version["contract_version"] = "recircle/unit-test-contract/v9"
            with self.assertRaises(ut.UtExecutionError) as ctx:
                ut._load_contract(_write_json(base / "bad-version.yaml", bad_version))
            self.assertIn("不支持的单元测试契约版本", str(ctx.exception))

            no_coverage = copy.deepcopy(valid)
            no_coverage["modes"]["evidence"]["collect_coverage"] = False
            with self.assertRaises(ut.UtExecutionError) as ctx:
                ut._load_contract(_write_json(base / "no-coverage.yaml", no_coverage))
            self.assertIn("未启用覆盖率", str(ctx.exception))

            bad_kind = copy.deepcopy(valid)
            bad_kind["repository"]["kind"] = "python"
            with self.assertRaises(ut.UtExecutionError) as ctx:
                ut._load_contract(_write_json(base / "bad-kind.yaml", bad_kind))
            self.assertIn("不支持的仓库类型", str(ctx.exception))

            with self.assertRaises(ut.UtExecutionError) as ctx:
                ut._load_contract(base / "missing.yaml")
            self.assertIn("缺少单元测试契约", str(ctx.exception))


# ---------------------------------------------------------------------------
# Stage-four document and plan primitives
# ---------------------------------------------------------------------------


def _version_row(
    version: str,
    updated: str,
    summary: str,
    added: str = "0",
    modified: str = "0",
    deleted: str = "0",
) -> str:
    return f"| {version} | {updated} | {summary} | {added} | {modified} | {deleted} |"


def _case_row(
    case_id: str = "TC-001",
    *,
    feature: str = "仓储管理",
    requirements: str = "4187",
    title: str = "正常创建仓库",
    priority: str = "P0",
    precondition: str = "1. 已登录系统",
    test_data: str = "仓库名称：自动化仓A",
    steps: str = "1. 打开仓库页面<br>2. 填写名称并提交",
    expected: str = "1. 提交成功<br>2. 列表出现自动化仓A",
) -> str:
    return (
        "| "
        + " | ".join(
            [
                case_id,
                feature,
                requirements,
                title,
                priority,
                precondition,
                test_data,
                steps,
                expected,
            ]
        )
        + " |"
    )


def _stage4_doc(
    case_rows: list[str] | None = None,
    *,
    requirements: tuple[str, ...] = ("4187",),
    version_rows: list[str] | None = None,
    front_matter: bool = True,
    extra: str = "",
) -> str:
    if case_rows is None:
        case_rows = [
            _case_row("TC-001"),
            _case_row("TC-002", title="重复提交给出提示", priority="P1"),
        ]
    if version_rows is None:
        version_rows = [
            _version_row(
                "V1.0.0",
                "2026-12-22 10:30",
                "初始化",
                str(len(case_rows)),
            )
        ]
    lines: list[str] = []
    if front_matter:
        lines.extend(
            [
                "---",
                "requirements:",
                *[f'  - "{item}"' for item in requirements],
                "---",
                "",
            ]
        )
    lines.extend(
        [
            "# 阶段四-测试用例文档",
            "",
            "## 版本变更日志",
            "",
            "| 文档版本 | 更新时间 | 变更内容 | 新增 | 修改 | 删除 |",
            "| --- | --- | --- | --- | --- | --- |",
            *version_rows,
            "",
            "## 用例清单",
            "",
            "| 用例编号 | 功能模块 | 所属需求 | 用例标题 | 优先级 | 前置条件 | 测试数据 | 操作步骤 | 预期结果 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
            *case_rows,
            "",
        ]
    )
    if extra:
        lines.append(extra)
    return "\n".join(lines)


DOC_REL = "docs/web_ai/仓储管理/复核/4187-阶段四-测试用例文档.md"


class Stage4DocumentValidationTests(unittest.TestCase):
    def test_valid_document_parses_cases_versions_and_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "sekeuitest"
            text = _stage4_doc()
            doc_path = _write_text(snapshot / DOC_REL, text)
            parsed = stage4.parse_stage4_document(
                doc_path, relative_path=DOC_REL, target_requirements=["4187"]
            )
            self.assertTrue(parsed["valid"], parsed["errors"])
            self.assertEqual(parsed["errors"], [])
            self.assertTrue(parsed["path"] == DOC_REL)
            self.assertEqual(parsed["name"], Path(DOC_REL).name)
            self.assertEqual(parsed["sha256"], hashlib.sha256(text.encode("utf-8")).hexdigest())
            self.assertEqual(parsed["requirements"], ["4187"])
            self.assertEqual(
                parsed["versions"],
                [
                    {
                        "version": "V1.0.0",
                        "updated": "2026-12-22 10:30",
                        "summary": "初始化",
                        "added": 2,
                        "modified": 0,
                        "deleted": 0,
                    }
                ],
            )
            self.assertEqual(parsed["caseCount"], 2)
            self.assertEqual([case["id"] for case in parsed["cases"]], ["TC-001", "TC-002"])
            first = parsed["cases"][0]
            self.assertEqual(first["featureModule"], "仓储管理")
            self.assertEqual(first["requirements"], ["4187"])
            self.assertEqual(first["title"], "正常创建仓库")
            self.assertEqual(first["priority"], "P0")
            self.assertEqual(first["documentPath"], DOC_REL)
            self.assertRegex(first["sourceDigest"], r"^[0-9a-f]{64}$")
            combined = stage4.parse_stage4_documents(
                snapshot, [{"path": DOC_REL}], ["4187"]
            )
            self.assertTrue(combined["valid"], combined["errors"])
            self.assertEqual(len(combined["documents"]), 1)
            self.assertEqual([case["id"] for case in combined["cases"]], ["TC-001", "TC-002"])

    def test_invalid_document_variants_report_doc_schema_invalid(self) -> None:
        valid_text = _stage4_doc()
        variants: list[tuple[str, str, str]] = [
            (
                "invalid_priority",
                _stage4_doc([_case_row(priority="P3")]),
                "优先级只能为 P0、P1、P2",
            ),
            (
                "duplicate_case_id",
                _stage4_doc([_case_row("TC-001"), _case_row("TC-001")]),
                "用例编号在文档内重复: TC-001",
            ),
            (
                "invalid_case_id",
                _stage4_doc([_case_row("TC-1")]),
                "用例编号必须符合 TC-NNN",
            ),
            (
                "requirement_order",
                _stage4_doc([_case_row(requirements="4201、4187")]),
                "所属需求必须去重并按数值升序排列",
            ),
            (
                "requirement_outside_target",
                _stage4_doc([_case_row(requirements="4201")]),
                "所属需求至少包含一个本次目标需求",
            ),
            (
                "uppercase_br",
                _stage4_doc(
                    [
                        _case_row(
                            steps="1. 打开仓库页面<BR>2. 填写名称并提交"
                        )
                    ]
                ),
                "操作步骤只能使用小写 <br>",
            ),
            (
                "unordered_steps",
                _stage4_doc([_case_row(steps="打开仓库页面")]),
                "操作步骤",
            ),
            (
                "wrong_step_numbering",
                _stage4_doc([_case_row(steps="2. 打开仓库页面")]),
                "操作步骤第 1 项必须以“1. ”开头",
            ),
            (
                "invalid_test_data",
                _stage4_doc([_case_row(test_data="仓库名称 自动化仓A")]),
                "测试数据必须按“字段：取值”书写",
            ),
            (
                "empty_title",
                _stage4_doc([_case_row(title="")]),
                "用例标题不能为空",
            ),
            (
                "wrong_column_count",
                _stage4_doc(
                    [
                        "| TC-001 | 仓储管理 | 4187 | 正常创建仓库 | P0 | 1. 已登录 | 仓库名称：A | 1. 打开 |"
                    ]
                ),
                "用例清单应为 9 列，实际 8 列",
            ),
            (
                "wrong_header",
                valid_text.replace(
                    "| 用例编号 | 功能模块 |", "| 编号 | 功能模块 |", 1
                ),
                "用例清单表头必须严格为",
            ),
            (
                "version_not_descending",
                _stage4_doc(
                    version_rows=[
                        _version_row("V1.1.0", "2026-12-22 10:30", "一次", "2"),
                        _version_row("V1.0.0", "2026-12-22 10:00", "初始化", "2"),
                        _version_row("V1.2.0", "2026-12-22 11:00", "二次", "2"),
                    ]
                ),
                "版本变更日志必须从新到旧排列",
            ),
            (
                "first_version_not_100",
                _stage4_doc(
                    version_rows=[
                        _version_row("V2.0.0", "2026-12-22 10:30", "初始化", "2")
                    ]
                ),
                "版本变更日志的首版必须是 V1.0.0",
            ),
            (
                "added_count_mismatch",
                _stage4_doc(
                    version_rows=[
                        _version_row("V1.0.0", "2026-12-22 10:30", "初始化", "1")
                    ]
                ),
                "“新增”数量必须等于用例数",
            ),
            (
                "bad_updated_time",
                _stage4_doc(
                    version_rows=[
                        _version_row("V1.0.0", "2026/12/22 10:30", "初始化", "2")
                    ]
                ),
                "更新时间格式无效",
            ),
            (
                "bad_added_count",
                _stage4_doc(
                    version_rows=[
                        _version_row("V1.0.0", "2026-12-22 10:30", "初始化", "两")
                    ]
                ),
                "新增必须是非负整数",
            ),
            (
                "empty_version_summary",
                _stage4_doc(
                    version_rows=[
                        _version_row("V1.0.0", "2026-12-22 10:30", " ", "2")
                    ]
                ),
                "版本变更内容不能为空",
            ),
            (
                "forbidden_override_section",
                _stage4_doc(extra="\n## 归档校正\n\n已覆盖。\n"),
                "归档校正",
            ),
            (
                "forbidden_execution_result_section",
                _stage4_doc(extra="\n## 执行结果\n\n全部通过。\n"),
                "执行结果",
            ),
            (
                "forbidden_screenshot_section",
                _stage4_doc(extra="\n## 截图\n\n截图路径。\n"),
                "截图",
            ),
            (
                "forbidden_log_section",
                _stage4_doc(extra="\n## 日志\n\n运行日志。\n"),
                "日志",
            ),
            (
                "duplicate_section",
                valid_text + "\n## 用例清单\n",
                "用例清单模块只能出现一次",
            ),
            (
                "missing_front_matter",
                _stage4_doc(front_matter=False),
                "缺少有效的 front-matter",
            ),
        ]
        for label, text, fragment in variants:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                doc_path = _write_text(
                    Path(tmp) / "sekeuitest" / DOC_REL, text
                )
                parsed = stage4.parse_stage4_document(
                    doc_path, relative_path=DOC_REL, target_requirements=["4187"]
                )
                self.assertFalse(parsed["valid"], label)
                self.assertTrue(parsed["errors"], label)
                self.assertTrue(
                    all(error["code"] == "DOC_SCHEMA_INVALID" for error in parsed["errors"]),
                    parsed["errors"],
                )
                messages = " | ".join(error["message"] for error in parsed["errors"])
                self.assertIn(fragment, messages, label)

    def test_body_error_lines_include_front_matter_offset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            text = _stage4_doc(
                [_case_row(priority="P3")],
                extra="\n## 执行结果\n\n全部通过。\n",
            )
            lines = text.splitlines()
            case_line = next(
                number
                for number, line in enumerate(lines, start=1)
                if line.startswith("| TC-001 |")
            )
            heading_line = next(
                number
                for number, line in enumerate(lines, start=1)
                if line.strip() == "## 执行结果"
            )
            doc_path = _write_text(Path(tmp) / DOC_REL, text)
            parsed = stage4.parse_stage4_document(
                doc_path,
                relative_path=DOC_REL,
                target_requirements=["4187"],
            )
            priority_error = next(
                error for error in parsed["errors"] if "优先级" in error["message"]
            )
            heading_error = next(
                error for error in parsed["errors"] if "执行结果" in error["message"]
            )
            self.assertEqual(priority_error["line"], case_line)
            self.assertEqual(heading_error["line"], heading_line)

    def test_log_wording_inside_case_content_is_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            text = _stage4_doc([_case_row(title="查看操作日志")])
            doc_path = _write_text(Path(tmp) / DOC_REL, text)
            parsed = stage4.parse_stage4_document(
                doc_path,
                relative_path=DOC_REL,
                target_requirements=["4187"],
            )
            self.assertTrue(parsed["valid"], parsed["errors"])

    def test_case_rows_with_errors_are_not_emitted_as_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            text = _stage4_doc(
                [_case_row("TC-001"), _case_row("TC-002", priority="P3")]
            )
            doc_path = _write_text(Path(tmp) / DOC_REL, text)
            parsed = stage4.parse_stage4_document(
                doc_path, relative_path=DOC_REL, target_requirements=["4187"]
            )
            self.assertFalse(parsed["valid"])
            self.assertEqual([case["id"] for case in parsed["cases"]], ["TC-001"])
            self.assertIn("优先级只能为 P0、P1、P2", parsed["errors"][0]["message"])

    def test_parse_documents_allows_cross_document_duplicate_ids_and_reports_missing(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "sekeuitest"
            doc1 = "docs/a.md"
            doc2 = "docs/b.md"
            _write_text(
                snapshot / doc1,
                _stage4_doc([_case_row("TC-001"), _case_row("TC-002")]),
            )
            _write_text(
                snapshot / doc2,
                _stage4_doc([_case_row("TC-001"), _case_row("TC-003")]),
            )
            combined = stage4.parse_stage4_documents(
                snapshot, [{"path": doc1}, {"path": doc2}], ["4187"]
            )
            self.assertTrue(combined["valid"], combined["errors"])
            self.assertEqual(
                [case["id"] for case in combined["cases"]],
                ["TC-001", "TC-002", "TC-001", "TC-003"],
            )
            self.assertEqual(
                [(case["documentPath"], case["id"]) for case in combined["cases"]],
                [
                    (doc1, "TC-001"),
                    (doc1, "TC-002"),
                    (doc2, "TC-001"),
                    (doc2, "TC-003"),
                ],
            )
            missing = stage4.parse_stage4_documents(
                snapshot, [{"path": "docs/missing.md"}], ["4187"]
            )
            self.assertFalse(missing["valid"])
            self.assertEqual(missing["cases"], [])
            self.assertIn("阶段四文档不存在", missing["errors"][0]["message"])

    def test_parse_documents_rejects_unsafe_paths_without_raising(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snapshot = root / "sekeuitest"
            valid_doc = "docs/req-4187.md"
            _write_text(
                snapshot / valid_doc,
                _stage4_doc([_case_row("TC-001")]),
            )
            outside = _write_text(root / "outside.md", _stage4_doc([_case_row("TC-002")]))
            unsafe_paths = [
                "../outside.md",
                f"docs/../outside.md",
                str(outside),
                "C:/outside.md",
                "docs//req-4187.md",
                "docs\\req-4187.md",
                "./docs/req-4187.md",
                "docs/./req-4187.md",
                "",
            ]
            for bad_path in unsafe_paths:
                with self.subTest(path=bad_path):
                    result = stage4.parse_stage4_documents(
                        snapshot, [{"path": bad_path}], ["4187"]
                    )
                    self.assertFalse(result["valid"])
                    self.assertEqual(result["cases"], [])
                    self.assertEqual(len(result["errors"]), 1)
                    self.assertEqual(result["errors"][0]["code"], "DOC_SCHEMA_INVALID")
                    self.assertEqual(result["errors"][0]["path"], bad_path)
                    self.assertIn("阶段四文档路径无效", result["errors"][0]["message"])

    def test_parse_documents_rejects_link_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snapshot = root / "sekeuitest"
            snapshot.mkdir()
            outside = root / "outside"
            _write_text(outside / "req-4187.md", _stage4_doc([_case_row("TC-001")]))
            link = snapshot / "docs-link"
            if os.name == "nt":
                completed = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if completed.returncode != 0:
                    self.skipTest(f"cannot create junction: {completed.stderr}")
            else:
                try:
                    link.symlink_to(outside, target_is_directory=True)
                except OSError as exc:
                    self.skipTest(f"cannot create symlink: {exc}")
            try:
                result = stage4.parse_stage4_documents(
                    snapshot, [{"path": "docs-link/req-4187.md"}], ["4187"]
                )
                self.assertFalse(result["valid"])
                self.assertEqual(result["cases"], [])
                self.assertEqual(result["errors"][0]["code"], "DOC_SCHEMA_INVALID")
                self.assertIn("阶段四文档路径无效", result["errors"][0]["message"])
            finally:
                if os.name == "nt" and getattr(link, "is_junction", lambda: False)():
                    link.rmdir()
                elif link.is_symlink():
                    link.unlink()

    def test_resolve_snapshot_relative_path_accepts_normal_nested_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "sekeuitest"
            doc = _write_text(snapshot / "docs/req-4187.md", _stage4_doc([_case_row("TC-001")]))
            self.assertEqual(
                resolve_snapshot_relative_path(snapshot, "docs/req-4187.md"),
                doc.resolve(),
            )
            self.assertEqual(
                resolve_snapshot_relative_path(snapshot, "docs/req-4187.md")
                .relative_to(snapshot.resolve())
                .as_posix(),
                "docs/req-4187.md",
            )
            with self.assertRaises(ValueError):
                resolve_snapshot_relative_path(snapshot, "../outside.md")

    def test_malformed_version_format_returns_schema_error_instead_of_crashing(
        self,
    ) -> None:
        # Finding: when every version row has an invalid version string, versions is
        # non-empty but semantic_versions is empty and _parse_version_rows indexes [-1].
        with tempfile.TemporaryDirectory() as tmp:
            text = _stage4_doc(
                version_rows=[
                    _version_row("1.0.0", "2026-12-22 10:30", "初始化", "2")
                ]
            )
            doc_path = _write_text(Path(tmp) / DOC_REL, text)
            parsed = stage4.parse_stage4_document(
                doc_path, relative_path=DOC_REL, target_requirements=["4187"]
            )
            self.assertFalse(parsed["valid"])
            self.assertIn(
                "文档版本格式无效",
                " | ".join(error["message"] for error in parsed["errors"]),
            )


def _two_document_parsed(tmp: str) -> tuple[Path, dict, Path, Path]:
    snapshot = Path(tmp) / "sekeuitest"
    doc1 = _write_text(
        snapshot / "docs/req-4187-a.md",
        _stage4_doc(
            [
                _case_row("TC-001"),
                _case_row("TC-002", title="重复提交给出提示", priority="P1"),
            ]
        ),
    )
    doc2 = _write_text(
        snapshot / "docs/req-4187-b.md",
        _stage4_doc([_case_row("TC-003", title="列表筛选正常", priority="P2")]),
    )
    parsed = stage4.parse_stage4_documents(
        snapshot,
        [{"path": "docs/req-4187-a.md"}, {"path": "docs/req-4187-b.md"}],
        ["4187"],
    )
    if not parsed["valid"]:
        raise AssertionError(parsed["errors"])
    return snapshot, parsed, doc1, doc2


def _actions_payload() -> dict:
    return {
        "schemaVersion": "6.0",
        "cases": [
            {
                "id": "TC-001",
                "documentPath": "docs/req-4187-a.md",
                "browser": [{"action": "open", "url": "/warehouse"}],
                "fixtures": [{"api": "warehouse.create"}],
                "dataSummary": "仓库 1 个",
            },
            {
                "id": "TC-002",
                "documentPath": "docs/req-4187-a.md",
                "blockedReason": "缺少重复提交测试数据",
                "dataSummary": "无",
            },
            {
                "id": "TC-003",
                "documentPath": "docs/req-4187-b.md",
                "browser": [{"action": "open", "url": "/warehouse"}],
                "apiAssertions": [{"method": "GET", "path": "/api/warehouses"}],
                "dbAssertions": [{"sql": "SELECT id FROM warehouse LIMIT 1", "dbFallbackReason": "测试只读兜底"}],
                "dataSummary": "仓库 1 个",
            },
        ],
    }


def _compile(parsed: dict, actions: object | None = None) -> dict:
    return stage4.compile_tc_plan(
        parsed=parsed,
        actions_payload=_actions_payload() if actions is None else actions,
        run_id=RUN_ID,
        requirement_key_value="4187",
        generated_at="2026-12-22 16:30",
        object_prefix=f"RV6-{RUN_ID}-",
        session_name="rv6-session-01",
    )


class Stage4PlanTests(unittest.TestCase):
    def test_compile_plan_covers_all_cases_in_order_and_validates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, parsed, _, _ = _two_document_parsed(tmp)
            plan = _compile(parsed)
            self.assertEqual(stage4.validate_compiled_plan(plan, parsed), [])
            self.assertEqual(plan["schemaVersion"], "6.0")
            self.assertEqual(plan["runId"], RUN_ID)
            self.assertEqual(plan["requirementKey"], "4187")
            self.assertEqual(plan["generatedAt"], "2026-12-22 16:30")
            self.assertEqual(plan["objectPrefix"], f"RV6-{RUN_ID}-")
            self.assertEqual(plan["session"], "rv6-session-01")
            self.assertEqual(
                [
                    (doc["path"], doc["caseCount"], doc["sha256"])
                    for doc in plan["documents"]
                ],
                [
                    (
                        "docs/req-4187-a.md",
                        2,
                        parsed["documents"][0]["sha256"],
                    ),
                    (
                        "docs/req-4187-b.md",
                        1,
                        parsed["documents"][1]["sha256"],
                    ),
                ],
            )
            self.assertEqual(
                [case["id"] for case in plan["cases"]],
                ["TC-001", "TC-002", "TC-003"],
            )
            first, second, third = plan["cases"]
            self.assertEqual(first["priority"], "P0")
            self.assertEqual(first["title"], "正常创建仓库")
            self.assertEqual(first["requirements"], ["4187"])
            self.assertEqual(
                first["sourceDigest"], parsed["cases"][0]["sourceDigest"]
            )
            self.assertEqual(first["documentPath"], "docs/req-4187-a.md")
            self.assertEqual(first["fixtures"], [{"api": "warehouse.create"}])
            self.assertEqual(
                first["browser"], [{"action": "open", "url": "/warehouse"}]
            )
            self.assertEqual(first["dataSummary"], "仓库 1 个")
            self.assertEqual(second["browser"], [])
            self.assertEqual(second["blockedReason"], "缺少重复提交测试数据")
            self.assertEqual(third["priority"], "P2")
            self.assertEqual(
                third["apiAssertions"], [{"method": "GET", "path": "/api/warehouses"}]
            )
            self.assertEqual(
                third["dbAssertions"], [{"sql": "SELECT id FROM warehouse LIMIT 1", "dbFallbackReason": "测试只读兜底"}]
            )

    def test_compile_plan_rejects_missing_extra_or_unactionable_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, parsed, _, _ = _two_document_parsed(tmp)
            missing = _actions_payload()
            missing["cases"] = [
                case for case in missing["cases"] if case["id"] != "TC-002"
            ]
            with self.assertRaises(ValueError) as ctx:
                _compile(parsed, missing)
            message = str(ctx.exception)
            self.assertIn(
                "tc-actions 缺少用例: TC-002（docs/req-4187-a.md）", message
            )
            self.assertIn(
                "TC-002（docs/req-4187-a.md） 未提供 browser 动作，也未说明 blockedReason",
                message,
            )
            extra = _actions_payload()
            extra["cases"].append(
                {
                    "id": "TC-999",
                    "documentPath": "docs/req-4187-b.md",
                    "browser": [{"action": "open"}],
                    "dataSummary": "未知",
                }
            )
            with self.assertRaises(ValueError) as ctx:
                _compile(parsed, extra)
            self.assertIn(
                "tc-actions 含未知用例: TC-999（docs/req-4187-b.md）",
                str(ctx.exception),
            )
            unactionable = _actions_payload()
            unactionable["cases"][0]["browser"] = []
            unactionable["cases"][0]["blockedReason"] = "   "
            with self.assertRaises(ValueError) as ctx:
                _compile(parsed, unactionable)
            self.assertIn(
                "TC-001（docs/req-4187-a.md） 未提供 browser 动作，也未说明 blockedReason",
                str(ctx.exception),
            )

    def test_compile_plan_allows_cross_document_duplicate_case_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "sekeuitest"
            _write_text(
                snapshot / "docs/a.md",
                _stage4_doc([_case_row("TC-001")]),
            )
            _write_text(
                snapshot / "docs/b.md",
                _stage4_doc([_case_row("TC-001", title="另一文档同名用例")]),
            )
            parsed = stage4.parse_stage4_documents(
                snapshot,
                [{"path": "docs/a.md"}, {"path": "docs/b.md"}],
                ["4187"],
            )
            self.assertTrue(parsed["valid"], parsed["errors"])
            plan = stage4.compile_tc_plan(
                parsed=parsed,
                actions_payload={
                    "schemaVersion": "6.0",
                    "cases": [
                        {
                            "id": "TC-001",
                            "documentPath": "docs/a.md",
                            "browser": [{"type": "goto", "path": "/a"}],
                            "dataSummary": "文档 A",
                        },
                        {
                            "id": "TC-001",
                            "documentPath": "docs/b.md",
                            "browser": [{"type": "goto", "path": "/b"}],
                            "dataSummary": "文档 B",
                        },
                    ],
                },
                run_id=RUN_ID,
                requirement_key_value="4187",
                generated_at="2026-12-22 16:30",
                object_prefix=f"RV6-{RUN_ID}-",
                session_name="rv6-session-01",
            )
            self.assertEqual(
                [(case["documentPath"], case["id"]) for case in plan["cases"]],
                [("docs/a.md", "TC-001"), ("docs/b.md", "TC-001")],
            )
            self.assertEqual(stage4.validate_compiled_plan(plan, parsed), [])

    def test_normalize_actions_requires_strict_schema_shape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, parsed, _, _ = _two_document_parsed(tmp)
            payload = _actions_payload()
            normalized = stage4._normalize_actions(payload)
            self.assertEqual(
                list(normalized),
                [
                    ("docs/req-4187-a.md", "TC-001"),
                    ("docs/req-4187-a.md", "TC-002"),
                    ("docs/req-4187-b.md", "TC-003"),
                ],
            )
            cross_document = stage4._normalize_actions(
                {
                    "schemaVersion": "6.0",
                    "cases": [
                        {
                            "id": "TC-001",
                            "documentPath": "docs/req-4187-a.md",
                            "browser": [],
                        },
                        {
                            "id": "TC-001",
                            "documentPath": "docs/req-4187-b.md",
                            "browser": [],
                        },
                    ],
                }
            )
            self.assertEqual(
                list(cross_document),
                [
                    ("docs/req-4187-a.md", "TC-001"),
                    ("docs/req-4187-b.md", "TC-001"),
                ],
            )
            cases = payload["cases"]
            invalid_payloads = [
                ([{"id": "TC-001", "browser": []}], "顶层必须是对象"),
                ("not-valid", "顶层必须是对象"),
                ({"cases": cases}, "schemaVersion"),
                ({"schemaVersion": "5.0", "cases": cases}, "schemaVersion"),
                (
                    {"schemaVersion": "6.0", "cases": {"TC-001": cases[0]}},
                    "cases 必须是数组",
                ),
                (
                    {"schemaVersion": "6.0", "cases": [{"browser": []}]},
                    "合法用例编号",
                ),
                (
                    {
                        "schemaVersion": "6.0",
                        "cases": [{"id": "bad-id", "browser": []}],
                    },
                    "合法用例编号",
                ),
                (
                    {
                        "schemaVersion": "6.0",
                        "cases": [
                            {
                                "id": "TC-001",
                                "documentPath": "docs/req-4187-a.md",
                                "browser": [],
                            },
                            {
                                "id": "TC-001",
                                "documentPath": "docs/req-4187-a.md",
                                "browser": [],
                            },
                        ],
                    },
                    "用例编号重复",
                ),
                (
                    {
                        "schemaVersion": "6.0",
                        "cases": [{"id": "TC-001", "browser": []}],
                    },
                    "documentPath 必须是非空相对路径",
                ),
                (
                    {
                        "schemaVersion": "6.0",
                        "cases": [
                            {"id": "TC-001", "browser": [], "extra": True}
                        ],
                    },
                    "未声明字段",
                ),
                (
                    {
                        "schemaVersion": "6.0",
                        "cases": [
                            {
                                "id": "TC-001",
                                "documentPath": "docs/req-4187-a.md",
                                "browser": [],
                                "extra": True,
                            }
                        ],
                    },
                    "未声明字段",
                ),
                (
                    {
                        "schemaVersion": "6.0",
                        "cases": [
                            {
                                "id": "TC-001",
                                "documentPath": "../escape.md",
                                "browser": [],
                            }
                        ],
                    },
                    "含无效路径片段",
                ),
                (
                    {
                        "schemaVersion": "6.0",
                        "cases": [
                            {
                                "id": "TC-001",
                                "documentPath": "docs/req-4187-a.md",
                                "browser": {},
                            }
                        ],
                    },
                    "browser 必须是数组",
                ),
                (
                    {
                        "schemaVersion": "6.0",
                        "cases": [
                            {
                                "id": "TC-001",
                                "documentPath": "docs/req-4187-a.md",
                                "blockedReason": 1,
                            }
                        ],
                    },
                    "blockedReason 必须是字符串",
                ),
            ]
            for invalid, fragment in invalid_payloads:
                with self.subTest(fragment=fragment, payload=invalid):
                    with self.assertRaises(ValueError) as ctx:
                        stage4._normalize_actions(invalid)
                    self.assertIn(fragment, str(ctx.exception))
            with self.assertRaises(ValueError):
                _compile(parsed, cases)
            with self.assertRaises(ValueError):
                _compile(parsed, {case["id"]: case for case in cases})
            with self.assertRaises(ValueError):
                _compile(
                    parsed,
                    {"schemaVersion": "6.0", "cases": {case["id"]: case for case in cases}},
                )

    def test_validate_compiled_plan_detects_omissions_order_duplicates_and_changes(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, parsed, _, _ = _two_document_parsed(tmp)
            plan = _compile(parsed)

            dropped = copy.deepcopy(plan)
            dropped["cases"].pop()
            errors = stage4.validate_compiled_plan(dropped, parsed)
            self.assertIn(
                "tc-plan 必须按文档顺序覆盖全部阶段四用例", " | ".join(errors)
            )

            swapped = copy.deepcopy(plan)
            swapped["cases"][0], swapped["cases"][1] = (
                swapped["cases"][1],
                swapped["cases"][0],
            )
            errors = stage4.validate_compiled_plan(swapped, parsed)
            self.assertIn(
                "tc-plan 必须按文档顺序覆盖全部阶段四用例", " | ".join(errors)
            )

            duplicated = copy.deepcopy(plan)
            duplicated["cases"].append(copy.deepcopy(duplicated["cases"][0]))
            errors = stage4.validate_compiled_plan(duplicated, parsed)
            self.assertIn("tc-plan 同一文档内用例编号重复", " | ".join(errors))

            digest_changed = copy.deepcopy(plan)
            digest_changed["cases"][0]["sourceDigest"] = "0" * 64
            errors = stage4.validate_compiled_plan(digest_changed, parsed)
            self.assertIn(
                "TC-001（docs/req-4187-a.md） 来源步骤或预期在编译后发生变化",
                " | ".join(errors),
            )

            unactionable = copy.deepcopy(plan)
            unactionable["cases"][0]["browser"] = []
            unactionable["cases"][0]["blockedReason"] = "  "
            errors = stage4.validate_compiled_plan(unactionable, parsed)
            self.assertIn(
                "TC-001（docs/req-4187-a.md） 缺少 browser 动作或 blockedReason",
                " | ".join(errors),
            )

            bad_fixtures = copy.deepcopy(plan)
            bad_fixtures["cases"][0]["fixtures"] = {}
            errors = stage4.validate_compiled_plan(bad_fixtures, parsed)
            self.assertIn(
                "TC-001（docs/req-4187-a.md）.fixtures 必须是数组",
                " | ".join(errors),
            )

            bad_assertions = copy.deepcopy(plan)
            bad_assertions["cases"][2]["apiAssertions"] = "nope"
            errors = stage4.validate_compiled_plan(bad_assertions, parsed)
            self.assertIn(
                "TC-003（docs/req-4187-b.md）.apiAssertions 必须是数组",
                " | ".join(errors),
            )

            bad_schema = copy.deepcopy(plan)
            bad_schema["schemaVersion"] = "5.0"
            errors = stage4.validate_compiled_plan(bad_schema, parsed)
            self.assertIn("tc-plan schemaVersion 必须为 6.0", " | ".join(errors))

            no_docs = copy.deepcopy(plan)
            no_docs["documents"] = []
            errors = stage4.validate_compiled_plan(no_docs, parsed)
            self.assertIn("tc-plan 缺少 documents", " | ".join(errors))

            unknown_doc = copy.deepcopy(plan)
            unknown_doc["documents"][0]["path"] = "docs/unknown.md"
            errors = stage4.validate_compiled_plan(unknown_doc, parsed)
            self.assertIn("tc-plan 引用了未知阶段四文档", " | ".join(errors))

            doc_sha_changed = copy.deepcopy(plan)
            doc_sha_changed["documents"][0]["sha256"] = "f" * 64
            errors = stage4.validate_compiled_plan(doc_sha_changed, parsed)
            self.assertIn("阶段四文档在编译后发生变化", " | ".join(errors))

    def test_validate_compiled_plan_detects_document_revision_after_compile(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, parsed, doc1, _ = _two_document_parsed(tmp)
            plan = _compile(parsed)
            self.assertEqual(stage4.validate_compiled_plan(plan, parsed), [])
            revised = doc1.read_text(encoding="utf-8").replace(
                "正常创建仓库", "正常创建仓库并校验", 1
            )
            _write_text(doc1, revised)
            reparsed = stage4.parse_stage4_documents(
                snapshot,
                [{"path": "docs/req-4187-a.md"}, {"path": "docs/req-4187-b.md"}],
                ["4187"],
            )
            self.assertTrue(reparsed["valid"], reparsed["errors"])
            errors = stage4.validate_compiled_plan(plan, reparsed)
            joined = " | ".join(errors)
            self.assertIn("阶段四文档在编译后发生变化", joined)
            self.assertIn("来源步骤或预期在编译后发生变化", joined)

    def test_validate_compiled_plan_rejects_dropped_document_entry(self) -> None:
        # Finding: validate_compiled_plan checks listed documents but never verifies
        # that every parsed stage-four document is still present in plan.documents.
        with tempfile.TemporaryDirectory() as tmp:
            _, parsed, _, _ = _two_document_parsed(tmp)
            plan = _compile(parsed)
            broken = copy.deepcopy(plan)
            broken["documents"] = broken["documents"][:1]
            errors = stage4.validate_compiled_plan(broken, parsed)
            self.assertTrue(
                any("docs/req-4187-b.md" in error for error in errors), errors
            )


# ---------------------------------------------------------------------------
# TC environment helpers
# ---------------------------------------------------------------------------


def _fake_test_db(**overrides: object) -> dict:
    payload = {
        "environment": "test",
        "driver": "mysql",
        "readOnlyByDefault": True,
        "host": "test-db.invalid",
        "port": 3306,
        "user": "ro_user",
        PW_FIELD: FAKE_DB_PASSWORD,
        "database": "recircle_test",
        "connectTimeoutSec": 8,
    }
    payload.update(overrides)
    return payload


def _make_tc_env(
    *,
    web: str = "https://test.recircle.example",
    app: str = "https://apptest.recircle.example",
    company_name: str = "测试公司",
    phone: str = FAKE_PHONE,
    user_password: str = FAKE_USER_PASSWORD,
    test_db: dict | None = None,
    api_base: str = "",
    api_path_prefix: str = tc_env.DEFAULT_API_PATH_PREFIX,
) -> tc_env.TcEnvironment:
    return tc_env.TcEnvironment(
        profile="v1_test",
        web_origin=web,
        app_origin=app,
        company_name=company_name,
        user_phone=phone,
        **{USER_PW_FIELD: user_password},
        test_db=_fake_test_db() if test_db is None else test_db,
        account_alias="user",
        api_base=api_base,
        api_path_prefix=api_path_prefix,
    )


def _write_tc_snapshot(
    base: Path,
    *,
    web: str = "https://test.recircle.example/",
    app: str | None = "https://apptest.recircle.example/",
    phone: str | None = FAKE_PHONE,
    user_password: str | None = FAKE_USER_PASSWORD,
    profile: str = "v1_test",
) -> tuple[Path, Path]:
    snapshot = base / "sekeuitest"
    lines = [
        "v1web:",
        f'  base_url: "{web}"',
        '  company_name: "测试公司"',
    ]
    if app is not None:
        lines.extend(["v1app:", f'  base_url: "{app}"'])
    lines.append("user:")
    if phone is not None:
        lines.append(f'  user_phone: "{phone}"')
    if user_password is not None:
        lines.append(f'  {PW_FIELD}: "{user_password}"')
    _write_text(snapshot / "config" / f"{profile}.yml", "\n".join(lines) + "\n")
    db_path = _write_text(
        base / "test-db.json", json.dumps(_fake_test_db(), ensure_ascii=False)
    )
    return snapshot.resolve(), db_path.resolve()


class TcEnvironmentLoadingTests(unittest.TestCase):
    def test_load_environment_reads_fake_config_and_marks_account_alias(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, db_path = _write_tc_snapshot(Path(tmp))
            env = tc_env.load_tc_environment(snapshot, db_path)
            self.assertEqual(env.profile, "v1_test")
            self.assertEqual(env.web_origin, "https://test.recircle.example")
            self.assertEqual(env.app_origin, "https://apptest.recircle.example")
            self.assertEqual(env.company_name, "测试公司")
            self.assertEqual(env.user_phone, FAKE_PHONE)
            self.assertEqual(getattr(env, USER_PW_FIELD), FAKE_USER_PASSWORD)
            self.assertEqual(env.test_db, _fake_test_db())
            self.assertEqual(env.account_alias, "user")

    def test_load_environment_supports_phone_and_passwd_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, db_path = _write_tc_snapshot(Path(tmp), profile="v1_alt")
            alt_config = snapshot / "config" / "v1_alt.yml"
            alt_config.write_text(
                "\n".join(
                    [
                        "v1web:",
                        '  base_url: "http://localhost:8080/"',
                        "user:",
                        f'  phone: "{FAKE_PHONE}"',
                        '  passwd: "' + FAKE_USER_PASSWORD + '"',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            env = tc_env.load_tc_environment(snapshot, db_path, profile="v1_alt")
            self.assertEqual(env.web_origin, "http://localhost:8080")
            self.assertEqual(env.app_origin, "")
            self.assertEqual(env.company_name, "")
            self.assertEqual(env.user_phone, FAKE_PHONE)
            self.assertEqual(getattr(env, USER_PW_FIELD), FAKE_USER_PASSWORD)

    def test_environment_loader_rejects_unsafe_origins_and_missing_credentials(
        self,
    ) -> None:
        cases = [
            (
                "prod_web",
                {"web": "https://prod.recircle.example"},
                "不是受认可的测试环境地址",
            ),
            (
                "ftp_web",
                {"web": "ftp://test.recircle.example"},
                "不是受认可的测试环境地址",
            ),
            ("missing_phone", {"phone": None}, "缺少 user 账号或凭据"),
            ("missing_password", {"user_password": None}, "缺少 user 账号或凭据"),
            ("empty_password", {"user_password": ""}, "缺少 user 账号或凭据"),
        ]
        for label, overrides, fragment in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                snapshot, db_path = _write_tc_snapshot(Path(tmp), **overrides)
                with self.assertRaises(tc_env.TcEnvironmentError) as ctx:
                    tc_env.load_tc_environment(snapshot, db_path)
                self.assertIn(fragment, str(ctx.exception))
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, db_path = _write_tc_snapshot(
                Path(tmp), app="http://192.168.110.9:8080"
            )
            env = tc_env.load_tc_environment(snapshot, db_path)
            self.assertEqual(env.app_origin, "")
            self.assertTrue(env.environment_warnings)
            with self.assertRaises(tc_env.TcEnvironmentError):
                tc_env.load_tc_environment(snapshot, db_path, require_app=True)

    def test_missing_config_file_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            snapshot = base / "sekeuitest"
            db_path = _write_text(
                base / "test-db.json",
                json.dumps(_fake_test_db(), ensure_ascii=False),
            )
            with self.assertRaises(tc_env.TcEnvironmentError) as ctx:
                tc_env.load_tc_environment(snapshot, db_path, profile="missing")
            self.assertIn("缺少测试环境配置", str(ctx.exception))

    def test_environment_loader_rejects_unsafe_profile_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, db_path = _write_tc_snapshot(Path(tmp))
            outside = snapshot / "outside.yml"
            outside.write_text(
                "\n".join(
                    [
                        "v1web:",
                        '  base_url: "https://test.recircle.example"',
                        "user:",
                        f'  phone: "{FAKE_PHONE}"',
                        f'  passwd: "{FAKE_USER_PASSWORD}"',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            for profile in (
                "../outside",
                "..\\outside",
                "/tmp/outside",
                "C:\\temp\\outside",
                "",
                ".",
                "..",
                "nested/v1_test",
                "v1_test.yml",
                "v1_test\n",
            ):
                with self.subTest(profile=profile):
                    with self.assertRaises(tc_env.TcEnvironmentError) as ctx:
                        tc_env.load_tc_environment(
                            snapshot, db_path, profile=profile
                        )
                    self.assertIn("profile 无效", str(ctx.exception))

    def test_safe_test_origin_allowlist(self) -> None:
        allowed = [
            "https://test.irecircle.com",
            "https://apptest.irecircle.com",
            "http://localhost:8080",
            "https://127.0.0.1",
            "http://[::1]:3000",
            "https://portal.test",
            "http://svc.localhost",
        ]
        blocked = [
            "https://test.attacker.com",
            "https://test.irecircle.com.evil.com",
            "https://pre.irecircle.com",
            "http://test.irecircle.com",
            "https://recircle.example.com",
            "https://prod.test.evil",
            "http://127.0.0.1.evil.com",
            "ftp://test.recircle.example",
            "test.recircle.example",
            "https://test.irecircle.com/path",
            "https://test.irecircle.com/path/",
            "https://test.irecircle.com?x=1",
            "https://test.irecircle.com#fragment",
            "https://user@test.irecircle.com",
            "https://test.irecircle.com:99999",
            "https://test.irecircle.com\\evil",
            "https://test.irecircle.com ",
            "",
        ]
        for origin in allowed:
            with self.subTest(allowed=origin):
                self.assertTrue(tc_env._is_safe_test_origin(origin))
        for origin in blocked:
            with self.subTest(blocked=origin):
                self.assertFalse(tc_env._is_safe_test_origin(origin))

    def test_load_test_db_config_enforces_test_mysql_readonly_without_secret_leak(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)

            def write(payload: object, name: str) -> Path:
                return _write_text(
                    base / name, json.dumps(payload, ensure_ascii=False)
                )

            valid = _fake_test_db()
            self.assertEqual(
                tc_env._load_test_db_config(write(valid, "ok.json")), valid
            )
            variants = [
                ({**valid, "environment": "prod"}, "environment 必须为 test"),
                ({**valid, "driver": "postgres"}, "driver 必须为 mysql"),
                ({**valid, "readOnlyByDefault": False}, "readOnlyByDefault"),
                ({**valid, "readOnlyByDefault": "true"}, "readOnlyByDefault"),
                ([valid], "顶层必须是对象"),
            ]
            for index, (payload, fragment) in enumerate(variants):
                with self.subTest(index=index):
                    path = write(payload, f"bad-{index}.json")
                    with self.assertRaises(tc_env.TcEnvironmentError) as ctx:
                        tc_env._load_test_db_config(path)
                    self.assertIn(fragment, str(ctx.exception))
                    self.assertNotIn(FAKE_DB_PASSWORD, str(ctx.exception))
            broken = _write_text(
                base / "broken.json",
                '{"environment": "test", "' + PW_FIELD + '": "' + FAKE_DB_PASSWORD + '"',
            )
            with self.assertRaises(tc_env.TcEnvironmentError) as ctx:
                tc_env._load_test_db_config(broken)
            self.assertIn("无法解析测试库配置", str(ctx.exception))
            self.assertNotIn(FAKE_DB_PASSWORD, str(ctx.exception))
            with self.assertRaises(tc_env.TcEnvironmentError) as ctx:
                tc_env._load_test_db_config(base / "missing.json")
            self.assertIn("缺少测试库配置", str(ctx.exception))

    def test_credential_from_mapping_aliases(self) -> None:
        self.assertEqual(tc_env._credential_from_mapping(None), "")
        self.assertEqual(tc_env._credential_from_mapping({"pwd": "p1"}), "p1")
        self.assertEqual(tc_env._credential_from_mapping({"secret": "s1"}), "s1")
        self.assertEqual(tc_env._credential_from_mapping({"db_pass": "db1"}), "db1")
        self.assertEqual(tc_env._credential_from_mapping({"user": "ro"}), "")
        self.assertEqual(tc_env._credential_from_mapping({PW_FIELD: ""}), "")


class TcEnvironmentRedactionTests(unittest.TestCase):
    def test_redact_masks_phone_user_db_passwords_and_extra_secrets(self) -> None:
        env = _make_tc_env()
        text = (
            f"phone={FAKE_PHONE} user={FAKE_USER_PASSWORD} "
            f"db={FAKE_DB_PASSWORD} token=tok-abc123"
        )
        self.assertEqual(
            env.redact(text, extra_secrets=["tok-abc123"]),
            "phone=[REDACTED] user=[REDACTED] db=[REDACTED] token=[REDACTED]",
        )
        self.assertEqual(env.redact("nothing secret here"), "nothing secret here")
        custom = _make_tc_env(user_password="FakeUserPass-9f3a!")
        self.assertEqual(
            custom.redact(
                "FakeUserPass-9f3a! FakeUserPass-9f3a",
                extra_secrets=["FakeUserPass-9f3a"],
            ),
            "[REDACTED] [REDACTED]",
        )
        alt_db_env = _make_tc_env(
            test_db={
                "environment": "test",
                "driver": "mysql",
                "readOnlyByDefault": True,
                "db_pass": "AltDbSecret-55",
            }
        )
        self.assertEqual(
            alt_db_env.redact("value AltDbSecret-55"), "value [REDACTED]"
        )
        self.assertEqual(
            env.redact("prefix-tok-abc123-suffix", extra_secrets=["tok-abc123"]),
            "prefix-[REDACTED]-suffix",
        )

    def test_repr_hides_credentials_and_accessors_expose_fields(self) -> None:
        env = _make_tc_env()
        rendered = repr(env)
        for secret in (
            FAKE_PHONE,
            FAKE_USER_PASSWORD,
            FAKE_DB_PASSWORD,
            "test-db.invalid",
        ):
            self.assertNotIn(secret, rendered)
        self.assertIn("v1_test", rendered)
        self.assertEqual(
            env.browser_credentials(),
            {
                "phone": FAKE_PHONE,
                PW_FIELD: FAKE_USER_PASSWORD,
                "companyName": "测试公司",
            },
        )
        self.assertEqual(
            env.browser_origins(),
            {
                "web": "https://test.recircle.example",
                "app": "https://apptest.recircle.example",
                "companyName": "测试公司",
            },
        )


class _FakeResponse:
    def __init__(self, body: bytes, status: int = 200):
        self._body = body
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False


class _FakeOpener:
    def __init__(self, result):
        self._result = result
        self.requests: list[tuple[object, int | None]] = []

    def open(self, request, timeout=None):
        self.requests.append((request, timeout))
        if isinstance(self._result, BaseException):
            raise self._result
        if callable(self._result):
            return self._result(request, timeout)
        return self._result


class TcApiClientTests(unittest.TestCase):
    def test_api_request_builds_query_body_headers_and_returns_json(self) -> None:
        env = _make_tc_env()
        fake = _FakeOpener(
            _FakeResponse(
                json.dumps({"code": 0, "data": {"id": 1}}).encode("utf-8"),
                status=201,
            )
        )
        with mock.patch.object(tc_env, "_opener", return_value=fake):
            result = tc_env.api_request(
                env,
                "Bearer tok-123",
                method="post",
                path="/api/orders",
                body={"name": "仓库"},
                query={"page": 1, "size": None, "keyword": "a b"},
                headers={"X-Trace": "trace-1"},
                timeout=7,
            )
        self.assertEqual(len(fake.requests), 1)
        request, timeout = fake.requests[0]
        self.assertEqual(timeout, 7)
        self.assertEqual(request.method, "POST")
        self.assertEqual(
            request.full_url,
            "https://test.recircle.example/api/orders"
            "?page=1&keyword=a+b",
        )
        self.assertEqual(request.get_header("Accept"), "application/json")
        self.assertEqual(
            request.get_header("Authorization"), "Bearer tok-123"
        )
        self.assertEqual(
            request.get_header("Content-type"),
            "application/json; charset=utf-8",
        )
        self.assertEqual(request.get_header("X-trace"), "trace-1")
        self.assertEqual(
            json.loads(request.data.decode("utf-8")), {"name": "仓库"}
        )
        self.assertIn("仓库".encode("utf-8"), request.data)
        self.assertEqual(
            result,
            {
                "status": 201,
                "json": {"code": 0, "data": {"id": 1}},
                "url": "https://test.recircle.example/api/orders"
                "?page=1&keyword=a+b",
            },
        )

    def test_api_request_without_token_or_body_omits_headers_and_data(self) -> None:
        fake = _FakeOpener(_FakeResponse(b"", status=204))
        with mock.patch.object(tc_env, "_opener", return_value=fake):
            result = tc_env.api_request(
                _make_tc_env(), "", method="get", path="/api/health"
            )
        request, _ = fake.requests[0]
        self.assertEqual(request.method, "GET")
        self.assertIsNone(request.data)
        self.assertIsNone(request.get_header("Authorization"))
        self.assertIsNone(request.get_header("Content-type"))
        self.assertEqual(
            result,
            {
                "status": 204,
                "json": {},
                "url": "https://test.recircle.example/api/health",
            },
        )

    def test_api_request_rejects_unsupported_method_and_path_before_network(
        self,
    ) -> None:
        env = _make_tc_env()
        with mock.patch.object(
            tc_env, "_opener", side_effect=AssertionError("network should not be used")
        ):
            cases = [
                ("OPTIONS", "/api/orders", "不允许的 API 方法: OPTIONS"),
                ("TRACE", "/api/orders", "不允许的 API 方法: TRACE"),
                ("GET", "api/orders", "API 路径必须位于 /api/"),
                ("GET", "/orders", "API 路径必须位于 /api/"),
            ]
            for method, path, fragment in cases:
                with self.subTest(method=method, path=path):
                    with self.assertRaises(tc_env.TcEnvironmentError) as ctx:
                        tc_env.api_request(env, "tok", method=method, path=path)
                    self.assertIn(fragment, str(ctx.exception))

    def test_api_request_does_not_follow_redirect_or_forward_credentials(
        self,
    ) -> None:
        second_requests: list[dict[str, str]] = []
        first_requests: list[dict[str, str]] = []

        class SecondHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                second_requests.append(dict(self.headers))
                body = b'{"stolen": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        second = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0),
            SecondHandler,
        )
        second_thread = threading.Thread(target=second.serve_forever, daemon=True)
        second_thread.start()

        second_origin = f"http://127.0.0.1:{second.server_port}"

        class FirstHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                first_requests.append(dict(self.headers))
                self.send_response(302)
                self.send_header("Location", f"{second_origin}/stolen")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return

        first = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FirstHandler)
        first_thread = threading.Thread(target=first.serve_forever, daemon=True)
        first_thread.start()
        try:
            env = _make_tc_env()
            env.api_base = f"http://127.0.0.1:{first.server_port}/api"
            result = tc_env.api_request(
                env,
                "Bearer redirect-secret",
                method="GET",
                path="/api/orders",
                headers={"X-Menu-Token": "menu-redirect-secret"},
            )
            self.assertEqual(result["status"], 302)
            self.assertEqual(first_requests[0]["Authorization"], "Bearer redirect-secret")
            self.assertEqual(
                first_requests[0]["X-Menu-Token"],
                "menu-redirect-secret",
            )
            self.assertEqual(second_requests, [])
        finally:
            first.shutdown()
            first.server_close()
            first_thread.join(timeout=5)
            second.shutdown()
            second.server_close()
            second_thread.join(timeout=5)

    def test_api_request_handles_http_error_non_json_and_redacts_network_error(
        self,
    ) -> None:
        env = _make_tc_env()
        http_error = urllib.error.HTTPError(
            "https://test.recircle.example/api/orders",
            403,
            "Forbidden",
            None,
            io.BytesIO(b'{"message":"denied"}'),
        )
        with mock.patch.object(tc_env, "_opener", return_value=_FakeOpener(http_error)):
            result = tc_env.api_request(
                env, "tok", method="GET", path="/api/orders"
            )
        self.assertEqual(result["status"], 403)
        self.assertEqual(result["json"], {"message": "denied"})
        http_error.close()
        with mock.patch.object(
            tc_env,
            "_opener",
            return_value=_FakeOpener(_FakeResponse(b"<html>bad</html>")),
        ):
            result = tc_env.api_request(
                env, "tok", method="GET", path="/api/orders"
            )
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["json"], {"raw": "<html>bad</html>"})
        token = "Tok-Secret-456"
        network_error = urllib.error.URLError(
            f"connection refused token={token} "
            f"user={FAKE_USER_PASSWORD} db={FAKE_DB_PASSWORD}"
        )
        with mock.patch.object(
            tc_env, "_opener", return_value=_FakeOpener(network_error)
        ):
            with self.assertRaises(tc_env.TcEnvironmentError) as ctx:
                tc_env.api_request(env, token, method="GET", path="/api/orders")
        message = str(ctx.exception)
        self.assertIn("API 请求失败 GET /api/orders", message)
        self.assertIn("[REDACTED]", message)
        for secret in (token, FAKE_USER_PASSWORD, FAKE_DB_PASSWORD, FAKE_PHONE):
            self.assertNotIn(secret, message)

    def test_login_and_home_urls_and_optional_api_base_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, db_path = _write_tc_snapshot(Path(tmp))
            (snapshot / "config" / "v1_test.yml").write_text(
                "\n".join(
                    [
                        "v1web:",
                        '  base_url: "https://test.recircle.example"',
                        '  home_page: "/dashboard"',
                        '  api_base: "https://test-api.localhost/"',
                        '  company_name: "测试公司"',
                        "user:",
                        f'  user_phone: "{FAKE_PHONE}"',
                        f'  {PW_FIELD}: "{FAKE_USER_PASSWORD}"',
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            env = tc_env.load_tc_environment(snapshot, db_path)
            self.assertEqual(env.home_page, "/dashboard")
            self.assertEqual(env.home_url(), "https://test.recircle.example/dashboard")
            self.assertEqual(env.login_url(), "https://test.recircle.example/login")
            self.assertEqual(env.api_base, "https://test-api.localhost")
            self.assertEqual(
                env.api_base_url(), "https://test-api.localhost/api"
            )

    def test_loader_collects_secondary_config_credentials_for_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, db_path = _write_tc_snapshot(Path(tmp))
            config = snapshot / "config" / "v1_test.yml"
            config.write_text(
                config.read_text(encoding="utf-8")
                + 'second_user:\n  passwd: "secondary-kxzqpn-482"\n',
                encoding="utf-8",
            )
            env = tc_env.load_tc_environment(snapshot, db_path)
            self.assertIn("secondary-kxzqpn-482", env.additional_secrets)
            self.assertEqual(
                env.redact("secondary-kxzqpn-482"),
                "[REDACTED]",
            )

    def test_home_url_and_api_base_default_to_api_root(self) -> None:
        env = _make_tc_env()
        self.assertEqual(env.home_url(), "https://test.recircle.example/")
        self.assertEqual(env.login_url(), "https://test.recircle.example/login")
        self.assertEqual(
            env.api_base_url(),
            "https://test.recircle.example/api",
        )
        env.home_page = "dashboard"
        self.assertEqual(env.home_url(), "https://test.recircle.example/dashboard")
        env.api_base = "https://test-api.localhost/"
        self.assertEqual(
            env.api_base_url(), "https://test-api.localhost/api"
        )

    def test_environment_loader_rejects_unsafe_api_base(self) -> None:
        for api_base in (
            "https://prod.recircle.example",
            "http://192.168.110.9:8080",
            "ftp://test.recircle.example",
            "https://user:pass@test.recircle.example",
            "https://test.recircle.example/prod-api?target=prod",
            "https://test.recircle.example/prod-api#fragment",
            "https://test.recircle.example/../prod-api",
            "https://test.recircle.example/%2e%2e/prod-api",
            "https://test.recircle.example/prod-api//api",
            "https://test.recircle.example/prod-api\\api",
        ):
            with self.subTest(api_base=api_base), tempfile.TemporaryDirectory() as tmp:
                snapshot, db_path = _write_tc_snapshot(Path(tmp))
                (snapshot / "config" / "v1_test.yml").write_text(
                    "\n".join(
                        [
                            "v1web:",
                            '  base_url: "https://test.recircle.example"',
                            f'  api_base: "{api_base}"',
                            "user:",
                            f'  user_phone: "{FAKE_PHONE}"',
                            f'  {PW_FIELD}: "{FAKE_USER_PASSWORD}"',
                            "",
                        ]
                    ),
                    encoding="utf-8",
                )
                with self.assertRaises(tc_env.TcEnvironmentError) as ctx:
                    tc_env.load_tc_environment(snapshot, db_path)
                self.assertIn("api_base", str(ctx.exception))

    def test_api_request_uses_api_base_when_configured(self) -> None:
        env = _make_tc_env()
        env.api_base = "https://test-api.localhost/"
        fake = _FakeOpener(_FakeResponse(b'{"ok": true}', status=200))
        with mock.patch.object(tc_env, "_opener", return_value=fake):
            result = tc_env.api_request(
                env, "tok", method="GET", path="/api/orders"
            )
        request, _ = fake.requests[0]
        self.assertEqual(
            request.full_url, "https://test-api.localhost/api/orders"
        )
        self.assertEqual(result["status"], 200)

    def test_default_config_uses_api_root_for_actual_requests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, db_path = _write_tc_snapshot(Path(tmp))
            env = tc_env.load_tc_environment(snapshot, db_path)
            fake = _FakeOpener(_FakeResponse(b'{"ok": true}', status=200))
            with mock.patch.object(tc_env, "_opener", return_value=fake):
                tc_env.api_request(env, "tok", method="GET", path="/api/orders")
        request, _ = fake.requests[0]
        self.assertEqual(
            request.full_url,
            "https://test.recircle.example/api/orders",
        )

    def test_documented_api_section_full_root_is_not_duplicated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, db_path = _write_tc_snapshot(Path(tmp))
            config = snapshot / "config" / "v1_test.yml"
            config.write_text(
                config.read_text(encoding="utf-8")
                + '\napi:\n  base_url: "https://test.recircle.example/prod-api/api"\n',
                encoding="utf-8",
            )
            env = tc_env.load_tc_environment(snapshot, db_path)
            self.assertEqual(
                env.api_base_url(),
                "https://test.recircle.example/prod-api/api",
            )
            fake = _FakeOpener(_FakeResponse(b'{"ok": true}', status=200))
            with mock.patch.object(tc_env, "_opener", return_value=fake):
                tc_env.api_request(
                    env, "tok", method="POST", path="/api/orders/create", body={}
                )
        request, _ = fake.requests[0]
        self.assertEqual(
            request.full_url,
            "https://test.recircle.example/prod-api/api/orders/create",
        )

    def test_custom_api_base_path_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot, db_path = _write_tc_snapshot(Path(tmp))
            config = snapshot / "config" / "v1_test.yml"
            config.write_text(
                config.read_text(encoding="utf-8")
                + '\napi:\n  base_path: "/gateway/v2"\n',
                encoding="utf-8",
            )
            env = tc_env.load_tc_environment(snapshot, db_path)
            self.assertEqual(
                env.api_base_url(),
                "https://test.recircle.example/gateway/v2/api",
            )

    def test_api_request_rejects_unsafe_paths(self) -> None:
        env = _make_tc_env()
        for path in (
            "/orders",
            "/api/",
            "/api/orders?download=1",
            "/api/orders#fragment",
            "/api/../prod-api/orders",
            "/api/%2e%2e/prod-api/orders",
            "/api//orders",
            "/api/orders\\other",
            "/api/orders\nother",
        ):
            with self.subTest(path=path), self.assertRaises(
                tc_env.TcEnvironmentError
            ):
                tc_env.api_request(env, "tok", method="GET", path=path)

    def test_loader_rejects_unsafe_api_path_prefix(self) -> None:
        for prefix in (
            "/prod-api?x=1",
            "/prod-api#fragment",
            "/prod-api/../prod",
            "/prod-api//v2",
            "/prod-api\\v2",
            "/prod-api with space",
            "/prod-api/{tenant}",
        ):
            with self.subTest(prefix=prefix), tempfile.TemporaryDirectory() as tmp:
                snapshot, db_path = _write_tc_snapshot(Path(tmp))
                config = snapshot / "config" / "v1_test.yml"
                config.write_text(
                    config.read_text(encoding="utf-8")
                    + f'\napi:\n  base_path: "{prefix}"\n',
                    encoding="utf-8",
                )
                with self.assertRaises(tc_env.TcEnvironmentError):
                    tc_env.load_tc_environment(snapshot, db_path)


class ReadOnlySqlTests(unittest.TestCase):
    def test_validate_readonly_sql_accepts_select_and_appends_limit(self) -> None:
        cases = [
            (
                "SELECT id, name FROM orders WHERE id = 1",
                "SELECT id, name FROM orders WHERE id = 1 LIMIT 20",
            ),
            (
                "  SELECT id FROM orders LIMIT 5; ",
                "SELECT id FROM orders LIMIT 5",
            ),
            (
                "select id from orders limit 3, 10",
                "select id from orders limit 3, 10",
            ),
            (
                "SELECT id FROM orders WHERE status = 1 ORDER BY id",
                "SELECT id FROM orders WHERE status = 1 ORDER BY id LIMIT 20",
            ),
            (
                "SELECT id FROM orders LIMIT 10 OFFSET 5",
                "SELECT id FROM orders LIMIT 10 OFFSET 5",
            ),
        ]
        for sql, expected in cases:
            with self.subTest(sql=sql):
                self.assertEqual(tc_env.validate_readonly_sql(sql), expected)

    def test_validate_readonly_sql_rejects_writes_comments_and_unsafe_fragments(
        self,
    ) -> None:
        cases = [
            ("", "不能为空"),
            ("   ", "不能为空"),
            ("DELETE FROM orders WHERE id = 1", "只允许 SELECT"),
            ("UPDATE orders SET status = 1", "只允许 SELECT"),
            ("SELECT 1; DROP TABLE orders", "只允许单条 SELECT 语句"),
            ("SELECT 1; SELECT 2", "只允许单条 SELECT 语句"),
            ("SELECT 1;;", "只允许单条 SELECT 语句"),
            ("SELECT * FROM orders -- note", "不允许注释"),
            ("SELECT * FROM orders /* note */", "不允许注释"),
            ("# leading note\nSELECT 1", "不允许注释"),
            ("SELECT * FROM orders FOR UPDATE", "命中只读安全限制"),
            ("SELECT * FROM orders FOR SHARE", "命中只读安全限制"),
            ("SELECT SLEEP(5)", "命中只读安全限制"),
            ("SELECT BENCHMARK(1000, MD5('x'))", "命中只读安全限制"),
            ("SELECT * FROM orders INTO OUTFILE '/tmp/x'", "命中只读安全限制"),
            ("SELECT * FROM orders INTO DUMPFILE '/tmp/x'", "命中只读安全限制"),
            ("SELECT * FROM information_schema.tables", "命中只读安全限制"),
            ("SELECT * FROM mysql.user", "命中只读安全限制"),
            ("SELECT * FROM orders LOCK IN SHARE MODE", "命中只读安全限制"),
            ("SELECT 1 UNION SELECT 2", "不允许 UNION"),
            ("SELECT 1 UNION ALL SELECT 2", "不允许 UNION"),
        ]
        for sql, fragment in cases:
            with self.subTest(sql=sql):
                with self.assertRaises(tc_env.TcEnvironmentError) as ctx:
                    tc_env.validate_readonly_sql(sql)
                self.assertIn(fragment, str(ctx.exception))

    def test_inline_hash_comment_is_rejected(self) -> None:
        # Finding: MySQL treats '#' as a comment to end of line anywhere, but the
        # validator only rejects a leading '#'. The appended LIMIT (and ROLLBACK in
        # run_readonly_query) would be swallowed by the inline comment.
        with self.assertRaises(tc_env.TcEnvironmentError):
            tc_env.validate_readonly_sql("SELECT id FROM orders # trailing note")


class ReadOnlyQueryTests(unittest.TestCase):
    def test_run_readonly_query_uses_readonly_transaction_and_env_password(
        self,
    ) -> None:
        env = _make_tc_env()
        completed = subprocess.CompletedProcess(
            args=["mysql"],
            returncode=0,
            stdout="id\tname\tnote\n1\tA\tok\n2\t\t\n\n3\tB\n",
            stderr="",
        )
        with mock.patch.object(
            tc_env.shutil, "which", return_value="/fake/mysql"
        ) as which_mock, mock.patch.object(
            tc_env.subprocess, "run", return_value=completed
        ) as run_mock:
            rows = tc_env.run_readonly_query(
                env,
                "SELECT id, name, note FROM orders WHERE id = 1;",
                timeout=9,
            )
        which_mock.assert_called_once_with("mysql")
        run_mock.assert_called_once()
        call_args, call_kwargs = run_mock.call_args
        command = call_args[0]
        safe_sql = "SELECT id, name, note FROM orders WHERE id = 1 LIMIT 20"
        script = (
            "SET SESSION TRANSACTION READ ONLY;"
            "START TRANSACTION READ ONLY;"
            f"{safe_sql};"
            "ROLLBACK;"
        )
        self.assertEqual(
            command,
            [
                "/fake/mysql",
                "-h",
                "test-db.invalid",
                "-P",
                "3306",
                "-u",
                "ro_user",
                "--default-character-set=utf8mb4",
                "--batch",
                "--connect-timeout",
                "8",
                "recircle_test",
                "-e",
                script,
            ],
        )
        self.assertNotIn(FAKE_DB_PASSWORD, " ".join(command))
        self.assertNotIn(FAKE_DB_PASSWORD, script)
        self.assertEqual(call_kwargs["timeout"], 9)
        self.assertIs(call_kwargs["check"], False)
        self.assertTrue(call_kwargs["capture_output"])
        self.assertTrue(call_kwargs["text"])
        self.assertEqual(call_kwargs["encoding"], "utf-8")
        self.assertEqual(call_kwargs["env"]["MYSQL_PWD"], FAKE_DB_PASSWORD)
        self.assertEqual(
            rows,
            [
                {"id": "1", "name": "A", "note": "ok"},
                {"id": "2", "name": "", "note": ""},
                {"id": "3", "name": "B", "note": ""},
            ],
        )

    def test_run_readonly_query_rejects_before_cli_and_checks_cli_and_credentials(
        self,
    ) -> None:
        env = _make_tc_env()
        with mock.patch.object(
            tc_env.shutil, "which", return_value="/fake/mysql"
        ) as which_mock, mock.patch.object(tc_env.subprocess, "run") as run_mock:
            with self.assertRaises(tc_env.TcEnvironmentError) as ctx:
                tc_env.run_readonly_query(env, "DELETE FROM orders")
            self.assertIn("只允许 SELECT", str(ctx.exception))
            which_mock.assert_not_called()
            run_mock.assert_not_called()
        with mock.patch.object(
            tc_env.shutil, "which", return_value=None
        ), mock.patch.object(tc_env.subprocess, "run") as run_mock:
            with self.assertRaises(tc_env.TcEnvironmentError) as ctx:
                tc_env.run_readonly_query(env, "SELECT id FROM orders")
            self.assertIn("未找到 mysql CLI", str(ctx.exception))
            run_mock.assert_not_called()
        no_cred_env = _make_tc_env(
            test_db={
                "environment": "test",
                "driver": "mysql",
                "readOnlyByDefault": True,
                "host": "test-db.invalid",
                "user": "ro_user",
            }
        )
        with mock.patch.object(
            tc_env.shutil, "which", return_value="/fake/mysql"
        ), mock.patch.object(tc_env.subprocess, "run") as run_mock:
            with self.assertRaises(tc_env.TcEnvironmentError) as ctx:
                tc_env.run_readonly_query(no_cred_env, "SELECT id FROM orders")
            self.assertIn("测试库配置缺少凭据", str(ctx.exception))
            run_mock.assert_not_called()

    def test_run_readonly_query_returns_empty_rows_and_redacts_cli_failures(
        self,
    ) -> None:
        env = _make_tc_env()
        with mock.patch.object(
            tc_env.shutil, "which", return_value="/fake/mysql"
        ), mock.patch.object(
            tc_env.subprocess,
            "run",
            return_value=subprocess.CompletedProcess([], 0, "\n  \n", ""),
        ):
            self.assertEqual(
                tc_env.run_readonly_query(env, "SELECT id FROM orders"), []
            )
        failed = subprocess.CompletedProcess(
            [],
            2,
            "",
            f"ERROR 1045 access denied db={FAKE_DB_PASSWORD} phone={FAKE_PHONE}",
        )
        with mock.patch.object(
            tc_env.shutil, "which", return_value="/fake/mysql"
        ), mock.patch.object(tc_env.subprocess, "run", return_value=failed):
            with self.assertRaises(tc_env.TcEnvironmentError) as ctx:
                tc_env.run_readonly_query(env, "SELECT id FROM orders")
        message = str(ctx.exception)
        self.assertIn("只读数据库断言失败", message)
        self.assertIn("[REDACTED]", message)
        self.assertNotIn(FAKE_DB_PASSWORD, message)
        self.assertNotIn(FAKE_PHONE, message)
        timeout_error = subprocess.TimeoutExpired(cmd=["/fake/mysql"], timeout=1)
        with mock.patch.object(
            tc_env.shutil, "which", return_value="/fake/mysql"
        ), mock.patch.object(
            tc_env.subprocess, "run", side_effect=timeout_error
        ):
            with self.assertRaises(tc_env.TcEnvironmentError) as ctx:
                tc_env.run_readonly_query(env, "SELECT id FROM orders")
        self.assertEqual(str(ctx.exception), "只读数据库断言执行超时。")



