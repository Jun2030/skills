from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
TESTS = ROOT / "tests"
for entry in (str(SCRIPTS), str(TESTS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import review_report as report  # noqa: E402
import review_runner as runner  # noqa: E402
import review_ut as ut  # noqa: E402
from test_review_v6 import make_completed_report  # noqa: E402


FAKE_VITEST_MJS = r"""
import fs from 'node:fs';
import path from 'node:path';

const args = process.argv.slice(2);
const root = process.cwd();

let configPath = '';
for (let i = 0; i < args.length; i++) {
  if (args[i] === '-c') configPath = args[i + 1];
}

const isRef = configPath.includes('review-ut-reference.vitest.config.mjs');
const junitDefault = path.join(root, 'reports', 'unit-tests', 'junit.xml');
let junitFile = junitDefault;
let covDir = path.join(root, 'coverage');

for (let i = 0; i < args.length; i++) {
  if (args[i] === '--outputFile.junit' && i + 1 < args.length) junitFile = args[i + 1];
}

if (isRef) {
  if (args.includes('--coverage') || args.some((a) => a.startsWith('--outputFile') || a.startsWith('--coverage.reportsDirectory'))) {
    process.stderr.write('CAC conflict: boolean --coverage with dot notation / output override leaked\n');
    process.exit(2);
  }
  const wrapper = fs.readFileSync(configPath, 'utf-8');
  const covMatch = wrapper.match(/reportsDirectory:\s*"([^"]+)"/);
  const junitMatch = wrapper.match(/junit:\s*"([^"]+)"/);
  if (covMatch) covDir = covMatch[1];
  if (junitMatch) junitFile = junitMatch[1];
}

const junitXml = (
  '<testsuite name="s" tests="3" failures="1" errors="0" skipped="0">' +
  '<testcase classname="s" name="ok1" time="0.1"/>' +
  '<testcase classname="s" name="ok2" time="0.1"/>' +
  '<testcase classname="s" name="bad" time="0.1"><failure message="boom">trace</failure></testcase>' +
  '</testsuite>'
);

fs.mkdirSync(path.dirname(junitFile), { recursive: true });
fs.writeFileSync(junitFile, junitXml, 'utf-8');

const modeFile = path.join(root, 'vitest-fake-mode.txt');
const mode = fs.existsSync(modeFile) ? fs.readFileSync(modeFile, 'utf-8').trim() : 'fail-no-cov';

if (mode === 'corrupt-junit') {
  fs.writeFileSync(junitFile, '', 'utf-8');
  process.stdout.write('ran some tests before truncation\n');
  process.exit(1);
}

const srcFile = path.resolve(root, 'src/foo.ts').split(path.sep).join('/');
const coverage = {
  [srcFile]: {
    path: srcFile,
    statementMap: {
      '0': { start: { line: 1, column: 0 }, end: { line: 1, column: 10 } },
      '1': { start: { line: 2, column: 0 }, end: { line: 2, column: 10 } },
    },
    s: { '0': 1, '1': 0 },
    branchMap: {},
    b: {},
    fnMap: {},
    f: {},
  },
};

if (mode === 'pass-with-cov') {
  fs.mkdirSync(covDir, { recursive: true });
  fs.writeFileSync(path.join(covDir, 'coverage-final.json'), JSON.stringify(coverage), 'utf-8');
  process.stdout.write('original coverage written\n');
  process.exit(0);
}

if (!isRef) {
  process.stdout.write('original config run done; reportOnFailure=false so skipping coverage\n');
  process.exit(1);
}

fs.mkdirSync(covDir, { recursive: true });
fs.writeFileSync(path.join(covDir, 'coverage-final.json'), JSON.stringify(coverage), 'utf-8');
process.stdout.write('reference coverage written\n');
process.exit(1);
"""


def _make_web_fixture(base: Path) -> tuple[ut.UtTarget, Path]:
    snapshot = base / "snapshot"
    run_dir = base / "run"
    (snapshot / "node_modules" / "vitest").mkdir(parents=True)
    (snapshot / "src").mkdir(parents=True)
    (snapshot / "node_modules" / "vitest" / "vitest.mjs").write_text(
        FAKE_VITEST_MJS, encoding="utf-8", newline="\n"
    )
    (snapshot / "src" / "foo.ts").write_text("export const a = 1\nexport const b = 2\n", encoding="utf-8")
    (snapshot / "vitest.config.ts").write_text(
        "export default { test: { coverage: { provider: 'v8', reportOnFailure: false } } }\n",
        encoding="utf-8",
    )
    contract = {
        "contract_version": ut.SUPPORTED_CONTRACT,
        "repository": {"kind": "web"},
        "modes": {
            "evidence": {
                "collect_coverage": True,
                "command": ["pnpm", "test:unit", "--run", "{test_files}", "--coverage"],
            }
        },
        "source": {"include": ["src/**/*.ts"], "exclude": []},
        "tests": {"report_files": ["reports/unit-tests/junit.xml"]},
        "coverage": {
            "report_format": "istanbul-json",
            "report_files": ["coverage/coverage-final.json"],
        },
    }
    target = ut.UtTarget(
        name="recircle-platform-front",
        repo_name="recircle-platform-front",
        snapshot=snapshot,
        kind="web",
        module=".",
        contract=contract,
        changed_lines={"src/foo.ts": [1, 2]},
    )
    return target, run_dir


class WebVitestDirectCommandTests(unittest.TestCase):
    def test_web_command_uses_node_directly_and_sanitizes_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target, _ = _make_web_fixture(Path(tmp))
            cmd = ut._build_web_runtime_command(target)
            self.assertTrue(Path(cmd[0]).name.lower().startswith("node"))
            self.assertTrue(cmd[1].endswith("vitest.mjs"))
            self.assertEqual(cmd[2], "run")
            self.assertNotIn("pnpm", " ".join(cmd).lower())
            self.assertNotIn("{test_files}", cmd)
            self.assertEqual(cmd.count("--coverage"), 1)
            env = ut._test_environment(target)
            self.assertEqual(env["CI"], "true")
            self.assertEqual(env["NODE_PATH"], "")

    def test_cache_guard_wrapper_preserves_cache_false_and_redirects_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target, _ = _make_web_fixture(root)
            (target.snapshot / "vitest.config.ts").write_text(
                "export default { test: { cache: false, coverage: { provider: 'v8' } } }\n",
                encoding="utf-8",
            )
            cfg = ut._write_web_cache_guard_config(
                target, root / "guard", cache_dir=root / "guard" / "cache"
            )
            self.assertIsNotNone(cfg)
            text = cfg.read_text(encoding="utf-8")
            self.assertIn("baseTest.cache === false ? false", text)
            self.assertIn((root / "guard" / "cache").resolve().as_posix(), text)

    def test_reference_command_avoids_vitest_cac_conflicts_and_config_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target, _ = _make_web_fixture(Path(tmp))
            target.contract["modes"]["evidence"]["command"] = [
                "pnpm",
                "test:unit",
                "--run",
                "{test_files}",
                "--coverage",
                "--outputFile",
                "reports/unit-tests/junit.xml",
            ]
            wrapper_cfg = Path(tmp) / "review-ut-reference.vitest.config.mjs"
            wrapper_cfg.write_text("export default {}\n", encoding="utf-8")
            cmd = ut._build_web_runtime_command(
                target,
                config_path=wrapper_cfg,
                force_report_on_failure=True,
                junit_files=[Path(tmp) / "ref.xml"],
            )
            self.assertNotIn("--coverage", cmd)
            self.assertFalse(any(arg.startswith("--coverage.") and arg != "--coverage.enabled" for arg in cmd))
            self.assertFalse(any(arg == "--outputFile" or arg.startswith("--outputFile.") for arg in cmd))
            self.assertIn("--coverage.enabled", cmd)
            self.assertIn("-c", cmd)
            self.assertIn(str(wrapper_cfg.resolve()), cmd)

    def test_missing_vitest_entry_classifies_missing_dependency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target, run_dir = _make_web_fixture(Path(tmp))
            (target.snapshot / "node_modules" / "vitest" / "vitest.mjs").unlink()
            (target.snapshot / "package.json").write_text(
                json.dumps({"scripts": {"test:unit": "vitest"}}), encoding="utf-8"
            )
            with self.assertRaises(ut.UtExecutionError) as ctx:
                ut._execute_target(target, run_dir=run_dir, run_id="run-x", timeout=30)
            self.assertEqual(ctx.exception.category, "MISSING_DEPENDENCY")


class ReferenceCoverageExecutionTests(unittest.TestCase):
    def test_failed_original_with_missing_coverage_produces_reference_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target, run_dir = _make_web_fixture(base)
            (target.snapshot / "reports").mkdir(parents=True)
            (target.snapshot / "coverage").mkdir(parents=True)
            with self.assertRaises(ut.UtExecutionError) as ctx:
                ut._execute_target(
                    target,
                    run_dir=run_dir,
                    run_id="run-ref",
                    timeout=60,
                )
            self.assertEqual(ctx.exception.category, "COVERAGE_REPORT_MISSING")
            message = str(ctx.exception)
            self.assertIn("单测已完整执行 3 项（通过 2 项、失败 1 项", message)
            self.assertIn("【失败现场参考】", message)
            self.assertIn("V8 分支为块计数口径", message)

            evidence_dir = Path(tmp) / "run" / "evidence" / "ut" / "run-ref" / "recircle-platform-front"
            summary = json.loads((evidence_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["failureCategory"], "COVERAGE_REPORT_MISSING")
            self.assertEqual(summary["tests"]["failed"], 1)
            self.assertEqual(summary["failures"], "1 项失败：bad")
            self.assertEqual(ctx.exception.failures, "1 项失败：bad")
            self.assertEqual(summary["referenceActual"]["lineCovered"], 1)
            self.assertEqual(summary["referenceActual"]["lineTotal"], 2)
            self.assertEqual(summary["referenceActual"]["lineRate"], 50.0)
            self.assertIsNone(summary["referenceActual"]["branchRate"])
            self.assertIn("referenceChanged", summary)
            self.assertTrue((evidence_dir / "reference" / "summary.json").is_file())
            self.assertFalse(list((evidence_dir / "reference").glob("ref-junit-*.xml")))
            ref_summary = json.loads((evidence_dir / "reference" / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(ref_summary["tests"]["failed"], 1)
            self.assertTrue(ref_summary["failedTestsMatchOriginal"])
            self.assertEqual(summary["referenceFailedTestsMatchOriginal"], True)
            # 参考 JUnit 写到独立临时路径，不覆盖契约原样 JUnit
            orig_junit_in_snapshot = (target.snapshot / "reports" / "unit-tests" / "junit.xml").read_text(encoding="utf-8")
            self.assertIn('name="bad"', orig_junit_in_snapshot)

            original_junit = (evidence_dir / "junit.xml").read_text(encoding="utf-8")
            self.assertIn('name="bad"', original_junit)
            self.assertLess((evidence_dir / "run.log").stat().st_size, 100 * 1024)
            ref_cov_json = evidence_dir / "reference" / "coverage-final.json"
            self.assertTrue(ref_cov_json.is_file())
            self.assertLess(ref_cov_json.stat().st_size, 4096)
            command_record = json.loads((evidence_dir / "command.json").read_text(encoding="utf-8"))
            self.assertEqual(command_record["coverageStrategy"], "original-then-isolated-reference")
            self.assertFalse(command_record["command"][0].lower().endswith(("pnpm.cmd", "pnpm")))

            self.assertFalse((target.snapshot / "coverage" / "coverage-final.json").exists())
            leftover = list(target.snapshot.glob(".ut-reference-*"))
            self.assertEqual(leftover, [])
            temp_wrappers = [
                p for p in Path(tempfile.gettempdir()).glob("review-ut-ref-*")
                if (p / "review-ut-reference.vitest.config.mjs").is_file()
            ]
            self.assertEqual(temp_wrappers, [])
            self.assertFalse((run_dir / "evidence" / "ut" / "run-ref" / ".staging").exists())

    def test_original_with_coverage_does_not_run_reference(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target, run_dir = _make_web_fixture(base)
            (target.snapshot / "vitest-fake-mode.txt").write_text("pass-with-cov", encoding="utf-8")
            module, _changed, detail = ut._execute_target(
                target,
                run_dir=run_dir,
                run_id="run-pass",
                timeout=60,
            )
            self.assertEqual(module["status"], "COMPLETED")
            self.assertEqual(detail["outcome"]["status"], "COMPLETED")
            self.assertNotIn("referenceActual", detail["outcome"])
            evidence_dir = run_dir / "evidence" / "ut" / "run-pass" / target.name
            self.assertFalse((evidence_dir / "reference").exists())
            self.assertIn("original coverage written", (evidence_dir / "run.log").read_text(encoding="utf-8"))

    def test_zero_byte_junit_still_persists_evidence_and_logs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target, run_dir = _make_web_fixture(base)
            (target.snapshot / "vitest-fake-mode.txt").write_text("corrupt-junit", encoding="utf-8")
            with self.assertRaises(ut.UtExecutionError) as ctx:
                ut._execute_target(
                    target,
                    run_dir=run_dir,
                    run_id="run-bad-junit",
                    timeout=60,
                )
            self.assertNotEqual(ctx.exception.evidence_path, "")
            evidence_dir = (
                Path(tmp)
                / "run"
                / "evidence"
                / "ut"
                / "run-bad-junit"
                / "recircle-platform-front"
            )
            self.assertTrue((evidence_dir / "run.log").is_file())
            self.assertTrue((evidence_dir / "command.json").is_file())
            log_text = (evidence_dir / "run.log").read_text(encoding="utf-8")
            self.assertIn("ran some tests before truncation", log_text)
            command_record = json.loads((evidence_dir / "command.json").read_text(encoding="utf-8"))
            self.assertIn("junitParseError", command_record)

    def test_compact_istanbul_reference_uses_relative_paths_without_collision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = {
                str(root / "src/views/a/index.vue"): {
                    "statementMap": {"0": {"start": {"line": 1, "column": 0}, "end": {"line": 1, "column": 5}}},
                    "s": {"0": 1},
                    "branchMap": {},
                    "b": {},
                },
                str(root / "src/views/b/index.vue"): {
                    "statementMap": {"0": {"start": {"line": 2, "column": 0}, "end": {"line": 2, "column": 5}}},
                    "s": {"0": 1},
                    "branchMap": {},
                    "b": {},
                },
            }
            src = root / "coverage-final.json"
            dst = root / "out.json"
            src.write_text(json.dumps(payload), encoding="utf-8")
            ut._write_compact_istanbul_reference(
                src,
                dst,
                keep_paths={"src/views/a/index.vue"},
                snapshot=root,
                extra_secrets=(),
            )
            compact = json.loads(dst.read_text(encoding="utf-8"))
            self.assertIn("src/views/a/index.vue", compact)
            self.assertNotIn("src/views/b/index.vue", compact)
            self.assertEqual(compact["src/views/a/index.vue"]["s"]["0"], 1)

    def test_module_outcomes_reference_actual_and_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target, run_dir = _make_web_fixture(base)
            run_id = "20261225-130000-abcdef0"
            ev_rel = f".data/evidence/ut/{run_id}/recircle-platform-front/"
            ev_dir = run_dir / "evidence" / "ut" / run_id / "recircle-platform-front"
            ev_dir.mkdir(parents=True)
            ref_actual = {
                "lineCovered": 1,
                "lineTotal": 2,
                "lineRate": 50.0,
                "branchCovered": 0,
                "branchTotal": 0,
                "branchRate": None,
            }
            (ev_dir / "summary.json").write_text(
                json.dumps(
                    {
                        "target": target.name,
                        "status": "COVERAGE_REPORT_MISSING",
                        "failureCategory": "COVERAGE_REPORT_MISSING",
                        "message": "failed",
                        "tests": {"total": 3, "passed": 2, "failed": 1, "skipped": 0, "duration": "00:01"},
                        "referenceActual": ref_actual,
                    }
                ),
                encoding="utf-8",
            )
            outcome = {
                "name": target.name,
                "status": "FAILED",
                "category": "COVERAGE_REPORT_MISSING",
                "evidencePath": ev_rel,
                "actual": None,
                "referenceActual": ref_actual,
                "tests": {"total": 3, "passed": 2, "failed": 1, "duration": "00:01"},
                "message": "单测失败，参考覆盖率见 referenceActual",
            }
            manifest = {"run_id": run_id, "execution": {"ut": {"status": "FAILED"}}}
            report_data = {
                "execution": {
                    "ut": {
                        "status": "FAILED",
                        "message": "失败",
                        "moduleOutcomes": [outcome],
                    }
                },
                "utData": None,
            }
            (run_dir / "ut-result.json").write_text(
                json.dumps(
                    {
                        "status": "FAILED",
                        "message": "失败",
                        "data": None,
                        "progress": {"completed": 0, "total": 1},
                        "moduleOutcomes": [outcome],
                    }
                ),
                encoding="utf-8",
            )
            errors = runner._validate_extension_provenance(run_dir, manifest, report_data)
            self.assertEqual(errors, [])

            tampered = copy.deepcopy(report_data)
            tampered["execution"]["ut"]["moduleOutcomes"][0]["referenceActual"]["lineCovered"] = 2
            prov_errors = runner._validate_extension_provenance(run_dir, manifest, tampered)
            self.assertTrue(any("referenceActual" in e for e in prov_errors))

            val_errors: list[str] = []
            report._validate_module_outcomes([outcome], "x", val_errors)
            self.assertEqual(val_errors, [])

            null_ref = {**outcome, "referenceActual": None}
            val_errors_null: list[str] = []
            report._validate_module_outcomes([null_ref], "x", val_errors_null)
            self.assertEqual(val_errors_null, [])

            completed_with_ref = {
                **outcome,
                "status": "COMPLETED",
                "category": "COMPLETED",
                "actual": ref_actual,
                "tests": {"total": 3, "passed": 2, "failed": 1, "duration": "00:01"},
                "message": "",
            }
            val_errors_completed: list[str] = []
            report._validate_module_outcomes([completed_with_ref], "x", val_errors_completed)
            self.assertTrue(any("referenceActual" in e for e in val_errors_completed))

            md_lines = report._markdown_module_outcomes_table(report_data["execution"]["ut"])
            md_text = "\n".join(md_lines)
            self.assertIn("覆盖率报告未生成", md_text)
            self.assertIn("50.0%（1/2）*", md_text)

    def test_report_data_schema_accepts_missing_category_and_reference_actual(self) -> None:
        from jsonschema import Draft202012Validator

        schema = json.loads(
            (ROOT / "references" / "schemas" / "report-data.schema.json").read_text(encoding="utf-8")
        )
        validator = Draft202012Validator(schema)
        base, (manifest, _cs, _di) = make_completed_report()
        partial = copy.deepcopy(base)
        ref_actual = {
            "lineCovered": 89164,
            "lineTotal": 502201,
            "lineRate": 17.75,
            "branchCovered": 5919,
            "branchTotal": 8812,
            "branchRate": 67.17,
        }
        partial["execution"]["ut"] = {
            "requested": True,
            "requestSource": "default",
            "status": "FAILED",
            "message": "recircle-platform-front 未产出原配置覆盖率",
            "moduleOutcomes": [
                {
                    "name": "recircle-platform-front",
                    "status": "FAILED",
                    "category": "COVERAGE_REPORT_MISSING",
                    "evidencePath": "",
                    "actual": None,
                    "referenceActual": ref_actual,
                    "tests": {"total": 1021, "passed": 953, "failed": 68, "duration": "02:55"},
                    "message": "单测已完整执行 1021 项（通过 953 项、失败 68 项）；覆盖率报告未生成。",
                }
            ],
        }
        partial["utData"] = None
        manifest["execution"] = copy.deepcopy(partial["execution"])
        self.assertEqual(list(validator.iter_errors(partial)), [])
        self.assertEqual(report.validate_report_data(partial, manifest=manifest), [])
        _, md_text = report.validate_and_render_report(partial, manifest=manifest)
        self.assertIn("覆盖率报告未生成", md_text)
        self.assertIn("17.8%（89164/502201）*", md_text)
        self.assertIn("67.2%（5919/8812）*", md_text)
        self.assertIn("单测失败 68 项：68 项失败", md_text)
        self.assertIn("未完成模块 1 个", md_text)

        with_detail = copy.deepcopy(partial)
        with_detail["execution"]["ut"]["moduleOutcomes"][0]["failures"] = (
            "68 项失败：caseA、caseB 等"
        )
        _, md_detail = report.validate_and_render_report(
            with_detail, manifest=manifest
        )
        self.assertIn("单测失败 68 项：68 项失败：caseA、caseB 等", md_detail)

        completed_with_ref = copy.deepcopy(partial)
        completed_with_ref["execution"]["ut"]["status"] = "PARTIAL"
        completed_with_ref["execution"]["ut"]["moduleOutcomes"][0].update(
            {
                "status": "COMPLETED",
                "category": "COMPLETED",
                "actual": ref_actual,
            }
        )
        self.assertTrue(list(validator.iter_errors(completed_with_ref)))
        self.assertTrue(report.validate_report_data(completed_with_ref, manifest=manifest))

    def test_tests_none_with_zero_summary_does_not_raise_false_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            run_id = "20261225-130100-abcdef0"
            ev_dir = run_dir / "evidence" / "ut" / run_id / "mod"
            ev_dir.mkdir(parents=True)
            (ev_dir / "summary.json").write_text(
                json.dumps({"tests": {"total": 0, "passed": 0, "failed": 0, "duration": "00:00"}}),
                encoding="utf-8",
            )
            outcome = {
                "name": "mod",
                "status": "FAILED",
                "category": "MISSING_DEPENDENCY",
                "evidencePath": f".data/evidence/ut/{run_id}/mod/",
                "actual": None,
                "tests": None,
                "message": "no tests",
            }
            manifest = {"run_id": run_id, "execution": {"ut": {"status": "FAILED"}}}
            report_data = {"execution": {"ut": {"status": "FAILED", "moduleOutcomes": [outcome]}}}
            (run_dir / "ut-result.json").write_text(
                json.dumps(
                    {
                        "status": "FAILED",
                        "data": None,
                        "moduleOutcomes": [outcome],
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(runner._validate_extension_provenance(run_dir, manifest, report_data), [])

    def test_run_ut_execution_keeps_failed_module_failures_and_tests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target, run_dir = _make_web_fixture(Path(tmp))
            error = ut.UtExecutionError(
                "单测已完整执行 3 项（通过 2 项、失败 1 项）；未生成覆盖率报告",
                category="COVERAGE_REPORT_MISSING",
                evidence_path="",
                tests={"total": 3, "passed": 2, "failed": 1, "duration": "00:01"},
                failures="1 项失败：bad",
            )
            with (
                mock.patch.object(ut, "_prepare_targets", return_value=[target]),
                mock.patch.object(ut, "_source_repo_path_for", return_value=None),
                mock.patch.object(ut, "_execute_target", side_effect=error),
            ):
                result = ut.run_ut_execution(
                    run_dir,
                    {"run_id": "run-fail", "timezone": "Asia/Shanghai"},
                    {},
                    timeout=30,
                )
            self.assertEqual(result["status"], "FAILED")
            outcome = result["moduleOutcomes"][0]
            self.assertEqual(
                outcome["tests"],
                {"total": 3, "passed": 2, "failed": 1, "duration": "00:01"},
            )
            self.assertEqual(outcome["failures"], "1 项失败：bad")


if __name__ == "__main__":
    unittest.main()
