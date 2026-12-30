from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from argparse import Namespace
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import review_report as report  # noqa: E402
import review_runner as runner  # noqa: E402
import review_stage4 as stage4  # noqa: E402


RUN_ID = "20261222-163654-abcdef0"
DOC_PATH = "docs/web_ai/仓储管理/复核/4187-阶段四-测试用例文档.md"


def build_inputs(*, sekeuitest_snapshot: Path | None = None) -> tuple[dict, dict, dict]:
    snapshot = sekeuitest_snapshot or Path(tempfile.gettempdir()) / "missing-sekeuitest"
    manifest = {
        "run_id": RUN_ID,
        "schema_version": "6.0",
        "spec_version": "6.0",
        "status": "running",
        "timezone": "Asia/Shanghai",
        "sekeuitest": {"report_root": "docs/审查报告"},
        "scope": {"requirements": ["4187"], "requirement_key": "4187"},
        "execution": runner.build_execution_request(),
        "repos": [
            {
                "name": "repo-a",
                "kind": "backend",
                "snapshot_sha": "abcdef0" + "0" * 33,
                "snapshot_path": str(snapshot.parent / "repo-a"),
                "is_document_repo": False,
            },
            {
                "name": "sekeuitest",
                "kind": "documentation",
                "snapshot_sha": "1234567" + "0" * 33,
                "snapshot_path": str(snapshot),
                "is_document_repo": True,
            },
        ],
        "paths": {"run_dir": str(snapshot.parent / "run")},
    }
    change_set = {
        "run_id": RUN_ID,
        "requirements": ["4187"],
        "repo_order": ["repo-a"],
        "commits": [
            {
                "sha": "1" * 40,
                "repo": "repo-a",
                "author": "Alice",
                "timestamp": 1,
                "subject": "4187 feature",
                "requirements": ["4187"],
                "files": ["src/main/java/App.java"],
            }
        ],
        "files": [
            {
                "repo": "repo-a",
                "path": "src/main/java/App.java",
                "commits": ["1" * 40],
            }
        ],
    }
    docs_index = {
        "status": "ok",
        "requirements": ["4187"],
        "documents": [
            {
                "stage": "阶段四-测试用例",
                "name": Path(DOC_PATH).name,
                "path": DOC_PATH,
                "requirements": ["4187"],
            }
        ],
        "source_documents": [],
        "title_hints": {"4187": "需求 A"},
        "anomalies": [],
    }
    return manifest, change_set, docs_index


def make_ut_data(
    manifest: dict,
    docs_index: dict,
    *,
    comparison: dict | None = None,
) -> dict:
    scope_key = report.compute_ut_scope_key("4187", docs_index["documents"], ["repo-a"])
    return {
        "runId": manifest["run_id"],
        "finishedAt": "2026-12-22 16:00",
        "scopeKey": scope_key,
        "comparison": comparison or {"baseline": None, "previous": None},
        "aggregate": {
            "lineCovered": 80,
            "lineTotal": 100,
            "lineRate": 80.0,
            "branchCovered": 40,
            "branchTotal": 50,
            "branchRate": 80.0,
            "testsTotal": 10,
            "testsPassed": 9,
            "testsFailed": 1,
            "duration": "01:00",
        },
        "modules": [
            {
                "name": "repo-a",
                "sublabel": "业务模块 A",
                "status": "COMPLETED",
                "record": "ut-repo-a-01",
                "evidencePath": f".data/evidence/ut/{RUN_ID}/repo-a/",
                "changed": {
                    "lineCovered": 50,
                    "lineTotal": 80,
                    "lineRate": 62.5,
                    "branchCovered": 20,
                    "branchTotal": 40,
                    "branchRate": 50.0,
                },
                "actual": {
                    "lineCovered": 800,
                    "lineTotal": 1000,
                    "lineRate": 80.0,
                    "branchCovered": 400,
                    "branchTotal": 500,
                    "branchRate": 80.0,
                },
                "tests": {
                    "total": 10,
                    "passed": 9,
                    "failed": 1,
                    "duration": "01:00",
                },
                "failures": "入库导入失败 1 项",
            }
        ],
    }


def make_tc_data() -> dict:
    return {
        "stage4Docs": 1,
        "plannedCases": 2,
        "stage4Documents": [
            {
                "name": Path(DOC_PATH).name,
                "path": DOC_PATH,
                "caseCount": 2,
            }
        ],
        "totalCases": 2,
        "passed": 1,
        "failed": 1,
        "blocked": 0,
        "notRun": 0,
        "apiCapabilities": 2,
        "createdObjects": 2,
        "retainedObjects": 2,
        "directWrites": 0,
        "readOnlyAssertions": 2,
        "screenshots": 2,
        "browserLogs": 2,
        "session": "rv6-session-01",
        "objectPrefix": f"RV6-{RUN_ID}-",
        "evidencePath": f".data/evidence/tc/{RUN_ID}/",
        "cases": [
            {
                "id": "TC-001",
                "documentPath": DOC_PATH,
                "priority": "P0",
                "title": "正常创建后列表可见",
                "requirements": ["4187"],
                "data": "API · 1 个对象",
                "status": "passed",
                "duration": "10s",
                "evidence": "1 截图 · 1 trace",
            },
            {
                "id": "TC-002",
                "documentPath": DOC_PATH,
                "priority": "P1",
                "title": "重复提交返回明确提示",
                "requirements": ["4187"],
                "data": "API · 1 个对象",
                "status": "failed",
                "duration": "12s",
                "evidence": "1 截图 · 1 trace",
                "note": "未出现预期提示",
            },
        ],
    }


def write_completed_evidence(
    run_dir: Path,
    *,
    ut_data: dict,
    tc_data: dict,
) -> None:
    run_id = RUN_ID
    ut_root = run_dir / "evidence" / "ut" / run_id
    for module in ut_data.get("modules") or []:
        if not isinstance(module, dict):
            continue
        raw = str(module.get("evidencePath") or "")
        prefix = f".data/evidence/ut/{run_id}/"
        relative = (
            raw[len(prefix):].strip("/")
            if raw.startswith(prefix)
            else str(module.get("name") or "module")
        )
        module_dir = ut_root / relative
        module_dir.mkdir(parents=True, exist_ok=True)
        tests = dict(module.get("tests") or {})
        tests.setdefault("skipped", 0)
        write_json(
            module_dir / "summary.json",
            {
                "target": module.get("name"),
                "changed": module.get("changed"),
                "actual": module.get("actual"),
                "tests": tests,
            },
        )
        write_json(module_dir / "command.json", {"command": ["pytest"]})
        (module_dir / "run.log").write_text("$ pytest\n", encoding="utf-8")

    tc_root = run_dir / "evidence" / "tc" / run_id
    tc_root.mkdir(parents=True, exist_ok=True)
    cases = [case for case in tc_data.get("cases") or [] if isinstance(case, dict)]
    if not cases:
        return
    doc_ids = {
        str(doc.get("path")): f"d{index:02d}"
        for index, doc in enumerate(tc_data.get("stage4Documents") or [], 1)
        if isinstance(doc, dict)
    }
    case_dirs = [
        tc_root
        / doc_ids.get(str(case.get("documentPath")), "d01")
        / str(case.get("id") or f"TC-{index + 1:03d}")
        for index, case in enumerate(cases)
    ]
    for case, case_dir in zip(cases, case_dirs):
        if str(case.get("evidence") or "") not in {"", "无执行证据"}:
            case_dir.mkdir(parents=True, exist_ok=True)

    for index in range(int(tc_data.get("screenshots") or 0)):
        case_dir = case_dirs[index % len(case_dirs)]
        shot_dir = case_dir / "screenshots"
        shot_dir.mkdir(parents=True, exist_ok=True)
        (shot_dir / f"shot-{index + 1:02d}.png").write_bytes(
            b"\x89PNG\r\n\x1a\nfake"
        )

    browser_entries: dict[Path, list[dict]] = {}
    browser_logs = int(tc_data.get("browserLogs") or 0)
    for index in range(browser_logs):
        case_dir = case_dirs[index % len(case_dirs)]
        browser_entries.setdefault(case_dir, []).append(
            {"step": index + 1, "action": {"type": "assertText"}}
        )
    assertions_left = max(
        0,
        int(tc_data.get("readOnlyAssertions") or 0)
        - sum(len(entries) for entries in browser_entries.values()),
    )
    db_entries: dict[Path, list[dict]] = {}
    index = 0
    while assertions_left > 0:
        case_dir = case_dirs[index % len(case_dirs)]
        db_entries.setdefault(case_dir, []).append(
            {"index": index + 1, "sql": "SELECT 1"}
        )
        assertions_left -= 1
        index += 1
    for case_dir, entries in browser_entries.items():
        case_dir.mkdir(parents=True, exist_ok=True)
        (case_dir / "browser.log").write_text(
            "\n".join(json.dumps(entry, ensure_ascii=False) for entry in entries) + "\n",
            encoding="utf-8",
        )
    for case_dir, entries in db_entries.items():
        case_dir.mkdir(parents=True, exist_ok=True)
        (case_dir / "db.log").write_text(
            "\n".join(json.dumps(entry, ensure_ascii=False) for entry in entries) + "\n",
            encoding="utf-8",
        )

    api_entries: dict[Path, list[dict]] = {}
    for index in range(int(tc_data.get("createdObjects") or 0)):
        case_dir = case_dirs[index % len(case_dirs)]
        api_entries.setdefault(case_dir, []).append(
            {
                "stage": "fixture",
                "index": index + 1,
                "capability": "POST /api/x",
                "objectKey": f"RV6-{run_id}-d01-TC-{index + 1:03d}-1",
                "method": "POST",
                "path": "/api/x",
                "body": {"name": "x"},
                "query": None,
                "status": 200,
                "response": {"success": True, "data": {"id": index + 1}},
            }
        )
    for case_dir, entries in api_entries.items():
        case_dir.mkdir(parents=True, exist_ok=True)
        (case_dir / "api.log").write_text(
            "\n".join(json.dumps(entry, ensure_ascii=False) for entry in entries) + "\n",
            encoding="utf-8",
        )


def make_completed_report(
    *,
    comparison: dict | None = None,
    sekeuitest_snapshot: Path | None = None,
) -> tuple[dict, tuple[dict, dict, dict]]:
    inputs = build_inputs(sekeuitest_snapshot=sekeuitest_snapshot)
    manifest, change_set, docs_index = inputs
    execution = {
        "ut": {"requested": True, "requestSource": "default", "status": "COMPLETED"},
        "tc": {"requested": True, "requestSource": "default", "status": "COMPLETED"},
    }
    data = report.build_report_data(
        manifest,
        change_set,
        docs_index,
        [],
        "Asia/Shanghai",
        "2026-12-22 16:00",
        execution=execution,
        ut_data=make_ut_data(manifest, docs_index, comparison=comparison),
        tc_data=make_tc_data(),
    )
    manifest["execution"] = copy.deepcopy(execution)
    return data, inputs


def write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def stage4_document_text() -> str:
    rows = [
        [
            "TC-001",
            "仓储管理",
            "4187",
            "正常创建后列表可见",
            "P0",
            "1. 已登录测试环境",
            "仓库：测试仓",
            "1. 打开仓库页面<br>2. 点击新增",
            "1. 页面提示创建成功<br>2. 列表可见",
        ],
        [
            "TC-002",
            "仓储管理",
            "4187",
            "重复提交返回明确提示",
            "P1",
            "1. 已登录测试环境",
            "仓库：测试仓",
            "1. 打开仓库页面<br>2. 重复提交",
            "1. 页面提示请勿重复提交",
        ],
    ]
    lines = [
        "---",
        "requirements:",
        "  - 4187",
        "---",
        "# 阶段四-测试用例文档",
        "",
        "## 版本变更日志",
        "",
        "| 文档版本 | 更新时间 | 变更内容 | 新增 | 修改 | 删除 |",
        "| --- | --- | --- | --- | --- | --- |",
        "| V1.0.0 | 2026-12-22 10:00 | 初版 | 2 | 0 | 0 |",
        "",
        "## 用例清单",
        "",
        "| 用例编号 | 功能模块 | 所属需求 | 用例标题 | 优先级 | 前置条件 | 测试数据 | 操作步骤 | 预期结果 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in rows)
    lines.append("")
    return "\n".join(lines)


def write_stage4_document(snapshot: Path) -> Path:
    path = snapshot / DOC_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(stage4_document_text(), encoding="utf-8")
    return path


def build_valid_tc_plan(
    snapshot: Path,
    run_dir: Path,
    manifest: dict,
) -> dict:
    parsed = stage4.parse_stage4_documents(
        snapshot,
        [{"path": DOC_PATH}],
        ["4187"],
    )
    if not parsed["valid"]:
        raise AssertionError(parsed["errors"])
    plan = stage4.compile_tc_plan(
        parsed=parsed,
        actions_payload={
            "schemaVersion": "6.0",
            "cases": [
                {
                    "id": "TC-001",
                    "documentPath": DOC_PATH,
                    "browser": [
                        {"type": "goto", "path": "/warehouse/list"},
                        {"type": "assertText", "text": "创建成功"},
                    ],
                    "dataSummary": "API · 1 个对象",
                },
                {
                    "id": "TC-002",
                    "documentPath": DOC_PATH,
                    "browser": [
                        {"type": "goto", "path": "/warehouse/list"},
                        {"type": "assertText", "text": "创建成功"},
                    ],
                    "dataSummary": "API · 1 个对象",
                },
            ],
        },
        run_id=RUN_ID,
        requirement_key_value="4187",
        generated_at="2026-12-22 16:00",
        object_prefix=f"RV6-{RUN_ID}-",
        session_name="rv6-session-01",
    )
    write_json(run_dir / "tc-plan.json", plan)
    manifest.setdefault("paths", {})["tc_plan"] = str(run_dir / "tc-plan.json")
    return plan


class ExecutionRequestTests(unittest.TestCase):
    def test_default_and_skip_combinations(self) -> None:
        cases = [
            (False, False, True, True),
            (True, False, False, True),
            (False, True, True, False),
            (True, True, False, False),
        ]
        for no_ut, no_tc, ut_requested, tc_requested in cases:
            with self.subTest(no_ut=no_ut, no_tc=no_tc):
                execution = runner.build_execution_request(
                    no_ut=no_ut,
                    no_tc=no_tc,
                )
                self.assertEqual(execution["ut"]["requested"], ut_requested)
                self.assertEqual(execution["tc"]["requested"], tc_requested)
                self.assertEqual(
                    execution["ut"]["requestSource"],
                    "default" if ut_requested else "command:--no-ut",
                )
                self.assertEqual(
                    execution["tc"]["requestSource"],
                    "default" if tc_requested else "command:--no-tc",
                )
                self.assertEqual(
                    execution["ut"]["status"],
                    "PENDING" if ut_requested else "SKIPPED_BY_USER",
                )
                self.assertEqual(
                    execution["tc"]["status"],
                    "PENDING" if tc_requested else "SKIPPED_BY_USER",
                )

    def test_prepare_inputs_blocks_missing_results_then_completes(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest, _, docs_index = build_inputs(
                sekeuitest_snapshot=root / "sekeuitest"
            )
            run_dir = root / "run"
            manifest["paths"]["run_dir"] = str(run_dir)

            execution, ut_data, tc_data = runner._prepare_extension_inputs(
                manifest,
                docs_index,
                ["4187"],
                result_override={"ut": None, "tc": None},
            )
            self.assertEqual(execution["ut"]["status"], "BLOCKED")
            self.assertEqual(execution["tc"]["status"], "BLOCKED")
            self.assertIsNone(ut_data)
            self.assertIsNone(tc_data)

            write_json(
                run_dir / "ut-result.json",
                {
                    "status": "COMPLETED",
                    "finishedAt": "2026-12-22 16:00",
                    "data": {
                        "finishedAt": "2026-12-22 16:00",
                        "aggregate": make_ut_data(manifest, docs_index)["aggregate"],
                        "modules": make_ut_data(manifest, docs_index)["modules"],
                    },
                },
            )
            write_json(
                run_dir / "tc-result.json",
                {"status": "COMPLETED", "data": make_tc_data()},
            )
            manifest["execution"]["ut"]["status"] = "COMPLETED"
            manifest["execution"]["tc"]["status"] = "COMPLETED"
            execution, ut_data, tc_data = runner._prepare_extension_inputs(
                manifest,
                docs_index,
                ["4187"],
                result_override={"ut": None, "tc": None},
            )
            self.assertEqual(execution["ut"]["status"], "COMPLETED")
            self.assertEqual(execution["tc"]["status"], "COMPLETED")
            self.assertEqual(ut_data["runId"], RUN_ID)
            self.assertRegex(ut_data["scopeKey"], r"^sha256:[0-9a-f]{64}$")
            self.assertEqual(
                ut_data["comparison"],
                {"baseline": None, "previous": None},
            )

            manifest, change_set, docs_index = build_inputs(
                sekeuitest_snapshot=root / "sekeuitest"
            )
            data = report.build_report_data(
                manifest,
                change_set,
                docs_index,
                [],
                "Asia/Shanghai",
                "2026-12-22 16:00",
                execution=execution,
                ut_data=ut_data,
                tc_data=tc_data,
            )
            validation_manifest = copy.deepcopy(manifest)
            validation_manifest["execution"] = execution
            self.assertEqual(
                report.validate_report_data(
                    data,
                    manifest=validation_manifest,
                    change_set=change_set,
                    docs_index=docs_index,
                ),
                [],
            )

    def test_prepare_inputs_preserves_blocked_manifest_details_without_result_file(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest, _, docs_index = build_inputs(
                sekeuitest_snapshot=root / "sekeuitest"
            )
            run_dir = root / "run"
            manifest["paths"]["run_dir"] = str(run_dir)
            manifest["execution"]["ut"].update(
                {
                    "status": "BLOCKED",
                    "message": "UT 执行前置检查失败",
                    "progress": {"completed": 1, "total": 3},
                    "evidence": {
                        "evidencePath": ".data/evidence/ut/example",
                        "reason": "missing fixture",
                    },
                }
            )
            manifest["execution"]["tc"].update(
                {
                    "status": "BLOCKED",
                    "message": "TC 缺少计划文件",
                }
            )

            execution, ut_data, tc_data = runner._prepare_extension_inputs(
                manifest,
                docs_index,
                ["4187"],
                result_override={"ut": None, "tc": None},
            )

            self.assertIsNone(ut_data)
            self.assertIsNone(tc_data)
            self.assertEqual(execution["ut"]["status"], "BLOCKED")
            self.assertEqual(execution["ut"]["message"], "UT 执行前置检查失败")
            self.assertEqual(
                execution["ut"]["progress"],
                {"completed": 1, "total": 3},
            )
            self.assertEqual(
                execution["ut"]["evidence"],
                {
                    "evidencePath": ".data/evidence/ut/example",
                    "reason": "missing fixture",
                },
            )
            self.assertEqual(execution["tc"]["status"], "BLOCKED")
            self.assertEqual(execution["tc"]["message"], "TC 缺少计划文件")

    def test_skip_ignores_result_files_and_preserves_null_data(self) -> None:
        cases = [
            ("no_ut", True, False),
            ("no_tc", False, True),
            ("both", True, True),
        ]
        for name, no_ut, no_tc in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                manifest, change_set, docs_index = build_inputs(
                    sekeuitest_snapshot=root / "sekeuitest"
                )
                manifest["execution"] = runner.build_execution_request(
                    no_ut=no_ut,
                    no_tc=no_tc,
                )
                if not no_ut:
                    manifest["execution"]["ut"]["status"] = "COMPLETED"
                if not no_tc:
                    manifest["execution"]["tc"]["status"] = "COMPLETED"
                run_dir = root / "run"
                manifest["paths"]["run_dir"] = str(run_dir)
                ut_raw = make_ut_data(manifest, docs_index)
                write_json(
                    run_dir / "ut-result.json",
                    {
                        "status": "COMPLETED",
                        "finishedAt": ut_raw["finishedAt"],
                        "data": {
                            "finishedAt": ut_raw["finishedAt"],
                            "aggregate": ut_raw["aggregate"],
                            "modules": ut_raw["modules"],
                        },
                    },
                )
                write_json(
                    run_dir / "tc-result.json",
                    {"status": "COMPLETED", "data": make_tc_data()},
                )
                execution, ut_data, tc_data = runner._prepare_extension_inputs(
                    manifest,
                    docs_index,
                    ["4187"],
                    result_override={"ut": None, "tc": None},
                )
                self.assertEqual(
                    ut_data is not None,
                    execution["ut"]["requested"],
                )
                self.assertEqual(
                    tc_data is not None,
                    execution["tc"]["requested"],
                )
                if not execution["ut"]["requested"]:
                    self.assertEqual(execution["ut"]["status"], "SKIPPED_BY_USER")
                if not execution["tc"]["requested"]:
                    self.assertEqual(execution["tc"]["status"], "SKIPPED_BY_USER")
                data = report.build_report_data(
                    manifest,
                    change_set,
                    docs_index,
                    [],
                    "Asia/Shanghai",
                    "2026-12-22 16:00",
                    execution=execution,
                    ut_data=ut_data,
                    tc_data=tc_data,
                )
                validation_manifest = copy.deepcopy(manifest)
                validation_manifest["execution"] = execution
                self.assertEqual(
                    report.validate_report_data(
                        data,
                        manifest=validation_manifest,
                        change_set=change_set,
                        docs_index=docs_index,
                    ),
                    [],
                )

    def test_result_wrapper_detection_accepts_failed_null_data(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "ut-result.json"
            write_json(
                path,
                {
                    "status": "FAILED",
                    "message": "maven failed",
                    "progress": {"completed": 0, "total": 1},
                    "data": None,
                },
            )
            result = runner._load_extension_result(
                Path(temp),
                "ut",
                override=str(path),
            )
            self.assertEqual(result["status"], "FAILED")
            self.assertEqual(result["message"], "maven failed")
            self.assertIsNone(result["data"])


class UtValidationTests(unittest.TestCase):
    def test_rate_count_and_aggregate_mismatches_are_rejected(self) -> None:
        base, inputs = make_completed_report()
        manifest, change_set, docs_index = inputs
        manifest["execution"] = base["execution"]
        self.assertEqual(
            report.validate_report_data(
                base,
                manifest=manifest,
                change_set=change_set,
                docs_index=docs_index,
            ),
            [],
        )

        cases = [
            (
                lambda item: item["utData"]["aggregate"].update(lineRate=99.0),
                "rate 99.0 does not match",
            ),
            (
                lambda item: item["utData"]["modules"][0]["tests"].update(passed=8),
                "passed + failed must equal total",
            ),
            (
                lambda item: item["utData"]["aggregate"].update(testsTotal=11),
                "must equal module total 10",
            ),
            (
                lambda item: item["utData"]["aggregate"].update(duration="01:01"),
                "must equal the sum of module durations",
            ),
            (
                lambda item: item["utData"].update(
                    scopeKey="sha256:" + "0" * 64
                ),
                "does not match the statistical scope",
            ),
            (
                lambda item: item["utData"].update(runId="another-run"),
                "does not match run manifest run_id",
            ),
            (
                lambda item: item["utData"]["comparison"].update(
                    baseline={
                        "run": "old",
                        "finishedAt": "2026-12-18 16:20",
                        "scopeKey": "sha256:" + "1" * 64,
                        "main": {"lineRate": 70.0, "branchRate": 60.0},
                        "modules": {
                            "repo-a": {
                                "actualLineRate": 70.0,
                                "actualBranchRate": 60.0,
                            }
                        },
                    }
                ),
                "must match the current statistical scope",
            ),
        ]
        for mutate, expected in cases:
            with self.subTest(expected=expected):
                candidate = copy.deepcopy(base)
                mutate(candidate)
                errors = report.validate_report_data(
                    candidate,
                    manifest=manifest,
                    change_set=change_set,
                    docs_index=docs_index,
                )
                self.assertTrue(
                    any(expected in error for error in errors),
                    errors,
                )

    def test_empty_denominator_requires_null_rate(self) -> None:
        base, inputs = make_completed_report()
        manifest, change_set, docs_index = inputs
        manifest["execution"] = base["execution"]
        candidate = copy.deepcopy(base)
        candidate["utData"]["aggregate"].update(
            lineCovered=0,
            lineTotal=0,
            lineRate=0.0,
        )
        errors = report.validate_report_data(
            candidate,
            manifest=manifest,
            change_set=change_set,
            docs_index=docs_index,
        )
        self.assertTrue(
            any("rate must be null when total is 0" in error for error in errors),
            errors,
        )
        candidate["utData"]["aggregate"]["lineRate"] = None
        errors = report.validate_report_data(
            candidate,
            manifest=manifest,
            change_set=change_set,
            docs_index=docs_index,
        )
        self.assertEqual(errors, [])

    def test_rate_text_uses_half_up_rounding(self) -> None:
        self.assertEqual(report._rate_text(6.25), "6.3%")
        self.assertEqual(report._rate_text(6.24), "6.2%")
        self.assertEqual(report._rate_text(None), "—")
        self.assertEqual(report._delta_text(6.25, 3.75), "+2.5%")
        self.assertEqual(report._delta_text(6.25, 7.5), "-1.3%")
        self.assertEqual(report._delta_text(80.0, 80.0), "0.0%")
        self.assertEqual(report._rate_text(report._count_rate(1, 29)), "3.4%")
        self.assertIsNone(report._count_rate(0, 0))

    def test_history_uses_first_and_latest_matching_scope(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            snapshot = root / "sekeuitest"
            manifest, _, docs_index = build_inputs(sekeuitest_snapshot=snapshot)
            current_scope = report.compute_ut_scope_key(
                "4187",
                docs_index["documents"],
                ["repo-a"],
            )
            base_report, _ = make_completed_report(sekeuitest_snapshot=snapshot)

            def history(
                run_id: str,
                finished_at: str,
                scope_key: str,
                line_rate: float,
                requirements: list[str] | None = None,
            ) -> dict:
                payload = copy.deepcopy(base_report)
                req_values = requirements or ["4187"]
                payload["meta"]["requirements"] = [
                    {"id": item, "title": f"需求 {item}"} for item in req_values
                ]
                payload["meta"]["requirementKey"] = "-".join(req_values)
                payload["execution"]["ut"] = {
                    "requested": True,
                    "requestSource": "default",
                    "status": "COMPLETED",
                }
                payload["utData"].update(
                    runId=run_id,
                    finishedAt=finished_at,
                    scopeKey=scope_key,
                    comparison={"baseline": None, "previous": None},
                )
                payload["utData"]["aggregate"].update(
                    lineCovered=int(line_rate),
                    lineTotal=100,
                    lineRate=line_rate,
                    branchCovered=int(line_rate - 10),
                    branchTotal=100,
                    branchRate=line_rate - 10,
                )
                payload["utData"]["modules"][0]["actual"].update(
                    lineCovered=int(line_rate),
                    lineTotal=100,
                    lineRate=line_rate,
                    branchCovered=int(line_rate - 10),
                    branchTotal=100,
                    branchRate=line_rate - 10,
                )
                return payload

            reports = {
                "invalid": history(
                    "run-000",
                    "2026-12-17 12:00",
                    current_scope,
                    99.0,
                ),
                "baseline": history(
                    "run-001",
                    "2026-12-18 16:20",
                    current_scope,
                    70.0,
                ),
                "middle": history(
                    "run-002",
                    "2026-12-20 10:00",
                    current_scope,
                    74.0,
                ),
                "previous": history(
                    "run-003",
                    "2026-12-21 18:10",
                    current_scope,
                    76.0,
                ),
                "wrong_scope": history(
                    "run-004",
                    "2026-12-22 08:00",
                    "sha256:" + "f" * 64,
                    99.0,
                ),
                "wrong_requirement": history(
                    "run-005",
                    "2026-12-22 09:00",
                    current_scope,
                    99.0,
                    requirements=["9999"],
                ),
                "current_alias": history(
                    RUN_ID,
                    "2026-12-22 10:00",
                    current_scope,
                    99.0,
                ),
                "current_alias_prefixed": history(
                    f"RV6-{RUN_ID}",
                    "2026-12-22 10:01",
                    current_scope,
                    99.0,
                ),
            }
            reports["invalid"]["utData"]["aggregate"].pop("branchRate")
            report_root = snapshot / "docs" / "审查报告" / "web_ai" / "仓储管理"
            for index, payload in enumerate(reports.values(), start=1):
                write_json(
                    report_root / f"run-{index}-data" / "report-data.json",
                    payload,
                )

            comparison = runner._load_ut_comparison(
                manifest,
                requirement_ids=["4187"],
                current_run_id=RUN_ID,
                current_scope_key=current_scope,
                current_modules=["repo-a"],
            )
            self.assertEqual(comparison["baseline"]["run"], "run-001")
            self.assertEqual(comparison["previous"]["run"], "run-003")
            self.assertEqual(comparison["baseline"]["main"]["lineRate"], 70.0)
            self.assertEqual(comparison["previous"]["main"]["lineRate"], 76.0)

            mismatch = runner._load_ut_comparison(
                manifest,
                requirement_ids=["4187"],
                current_run_id=RUN_ID,
                current_scope_key="sha256:" + "e" * 64,
                current_modules=["repo-a"],
            )
            self.assertEqual(mismatch, {"baseline": None, "previous": None})


class TcAndStateValidationTests(unittest.TestCase):
    def test_tc_validation_rejects_partial_plan_writes_and_counts(self) -> None:
        base, inputs = make_completed_report()
        manifest, change_set, docs_index = inputs
        manifest["execution"] = base["execution"]
        cases = [
            (
                lambda item: item["tcData"].update(directWrites=1),
                "directWrites: must be 0",
            ),
            (
                lambda item: item["tcData"].update(totalCases=1),
                "all stage4 cases must execute",
            ),
            (
                lambda item: item["tcData"]["cases"].pop(),
                "cases: length must equal totalCases",
            ),
            (
                lambda item: item["tcData"]["stage4Documents"][0].update(
                    caseCount=1
                ),
                "must equal the sum of stage4 document case counts",
            ),
            (
                lambda item: item["tcData"].update(retainedObjects=3),
                "retainedObjects: cannot exceed createdObjects",
            ),
            (
                lambda item: item["tcData"]["cases"][1].update(id="TC-001"),
                "duplicate TC-001",
            ),
            (
                lambda item: item["tcData"]["cases"][0].update(
                    requirements=["9999"]
                ),
                "must intersect target requirements",
            ),
            (
                lambda item: item["tcData"].update(
                    evidencePath="../outside/"
                ),
                "must be under .data/evidence/tc/",
            ),
        ]
        for mutate, expected in cases:
            with self.subTest(expected=expected):
                candidate = copy.deepcopy(base)
                mutate(candidate)
                errors = report.validate_report_data(
                    candidate,
                    manifest=manifest,
                    change_set=change_set,
                    docs_index=docs_index,
                )
                self.assertTrue(
                    any(expected in error for error in errors),
                    errors,
                )

    def test_validation_matches_schema_for_requirement_fields_and_evidence_paths(
        self,
    ) -> None:
        base, inputs = make_completed_report()
        manifest, change_set, docs_index = inputs
        manifest["execution"] = base["execution"]

        def errors_for(candidate: dict) -> list[str]:
            return report.validate_report_data(
                candidate,
                manifest=manifest,
                change_set=change_set,
                docs_index=docs_index,
            )

        extra_requirement = copy.deepcopy(base)
        extra_requirement["meta"]["requirements"][0]["extra"] = "x"
        self.assertTrue(
            any(
                "meta.requirements[0]: unexpected fields: extra" in error
                for error in errors_for(extra_requirement)
            )
        )

        for mutate, expected in (
            (
                lambda item: item["tcData"].update(evidencePath=".data/evidence/tc/"),
                "tcData.evidencePath: must be under .data/evidence/tc/",
            ),
            (
                lambda item: item["utData"]["modules"][0].update(
                    evidencePath=".data/evidence/ut/"
                ),
                "utData.modules[0].evidencePath: must be under .data/evidence/ut/",
            ),
        ):
            with self.subTest(expected=expected):
                candidate = copy.deepcopy(base)
                mutate(candidate)
                self.assertTrue(
                    any(expected in error for error in errors_for(candidate))
                )

        partial = copy.deepcopy(base)
        partial["utData"] = None
        partial["execution"]["ut"] = {
            "requested": True,
            "requestSource": "default",
            "status": "PARTIAL",
            "evidence": {
                "summary": "已完成 1/2 个模块。",
                "evidencePath": ".data/evidence/ut/",
            },
        }
        manifest["execution"] = partial["execution"]
        self.assertTrue(
            any(
                "execution.ut.evidence.evidencePath: must be under .data/evidence/ut/"
                in error
                for error in errors_for(partial)
            )
        )

    def test_shared_documents_may_carry_cross_requirement_ids(self) -> None:
        base, inputs = make_completed_report()
        manifest, change_set, docs_index = inputs
        shared_reqs = ["4187", "4201"]
        base["documents"][0]["requirements"] = list(shared_reqs)
        docs_index["documents"][0]["requirements"] = list(shared_reqs)
        shared_source = {
            "name": "共享需求.md",
            "path": "docs/源需求/共享需求.md",
            "requirements": list(shared_reqs),
        }
        base["sourceDocuments"] = [dict(shared_source)]
        docs_index["source_documents"] = [dict(shared_source)]
        base["meta"]["sourceDocs"] = [shared_source["name"]]
        errors = report.validate_report_data(
            base,
            manifest=manifest,
            change_set=change_set,
            docs_index=docs_index,
        )
        self.assertEqual(errors, [])

        no_doc_intersection = copy.deepcopy(base)
        no_doc_index = copy.deepcopy(docs_index)
        no_doc_intersection["documents"][0]["requirements"] = ["4201"]
        no_doc_index["documents"][0]["requirements"] = ["4201"]
        errors = report.validate_report_data(
            no_doc_intersection,
            manifest=manifest,
            change_set=change_set,
            docs_index=no_doc_index,
        )
        self.assertTrue(
            any(
                "documents[0].requirements: must intersect target requirements"
                in error
                for error in errors
            ),
            errors,
        )

        no_source_intersection = copy.deepcopy(base)
        no_source_index = copy.deepcopy(docs_index)
        no_source_intersection["sourceDocuments"][0]["requirements"] = ["4201"]
        no_source_index["source_documents"][0]["requirements"] = ["4201"]
        errors = report.validate_report_data(
            no_source_intersection,
            manifest=manifest,
            change_set=change_set,
            docs_index=no_source_index,
        )
        self.assertTrue(
            any(
                "sourceDocuments[0].requirements: must intersect target requirements"
                in error
                for error in errors
            ),
            errors,
        )

        unsorted = copy.deepcopy(base)
        unsorted_index = copy.deepcopy(docs_index)
        unsorted["documents"][0]["requirements"] = ["4201", "4187"]
        unsorted_index["documents"][0]["requirements"] = ["4201", "4187"]
        errors = report.validate_report_data(
            unsorted,
            manifest=manifest,
            change_set=change_set,
            docs_index=unsorted_index,
        )
        self.assertTrue(
            any(
                "documents[0].requirements: must be deduplicated ascending strings"
                in error
                for error in errors
            ),
            errors,
        )

        cross_case = copy.deepcopy(base)
        cross_case["tcData"]["cases"][0]["requirements"] = ["4187", "4201"]
        errors = report.validate_report_data(
            cross_case,
            manifest=manifest,
            change_set=change_set,
            docs_index=docs_index,
        )
        self.assertEqual(errors, [])

        case_outside_scope = copy.deepcopy(base)
        case_outside_scope["tcData"]["cases"][0]["requirements"] = ["4201"]
        errors = report.validate_report_data(
            case_outside_scope,
            manifest=manifest,
            change_set=change_set,
            docs_index=docs_index,
        )
        self.assertTrue(
            any(
                "tcData.cases[0].requirements: must intersect target requirements"
                in error
                for error in errors
            ),
            errors,
        )

    def test_skip_state_requires_null_data(self) -> None:
        base, inputs = make_completed_report()
        manifest, change_set, docs_index = inputs
        manifest["execution"] = base["execution"]
        candidates = []

        first = copy.deepcopy(base)
        first["execution"]["ut"] = {
            "requested": False,
            "requestSource": "command:--no-ut",
            "status": "SKIPPED_BY_USER",
        }
        candidates.append((first, "only COMPLETED may carry utData"))

        second = copy.deepcopy(base)
        second["execution"]["ut"] = {
            "requested": True,
            "requestSource": "default",
            "status": "SKIPPED_BY_USER",
        }
        second["utData"] = None
        candidates.append((second, "requested execution cannot be SKIPPED_BY_USER"))

        third = copy.deepcopy(base)
        third["execution"]["ut"] = {
            "requested": False,
            "requestSource": "command:--no-ut",
            "status": "FAILED",
        }
        third["utData"] = None
        candidates.append((third, "unrequested execution must be SKIPPED_BY_USER"))

        for candidate, expected in candidates:
            with self.subTest(expected=expected):
                errors = report.validate_report_data(
                    candidate,
                    manifest=manifest,
                    change_set=change_set,
                    docs_index=docs_index,
                )
                self.assertTrue(
                    any(expected in error for error in errors),
                    errors,
                )

    def test_doc_schema_block_only_blocks_tc(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest, change_set, docs_index = build_inputs(
                sekeuitest_snapshot=root / "sekeuitest"
            )
            run_dir = root / "run"
            manifest["paths"]["run_dir"] = str(run_dir)
            ut_raw = make_ut_data(manifest, docs_index)
            write_json(
                run_dir / "ut-result.json",
                {
                    "status": "COMPLETED",
                    "finishedAt": "2026-12-22 16:00",
                    "data": {
                        "finishedAt": ut_raw["finishedAt"],
                        "aggregate": ut_raw["aggregate"],
                        "modules": ut_raw["modules"],
                    },
                },
            )
            write_json(
                run_dir / "tc-result.json",
                {
                    "status": "BLOCKED",
                    "message": "DOC_SCHEMA_INVALID: 阶段四文档列顺序不符合 9 列规范",
                    "progress": {"completed": 0, "total": 1},
                    "data": None,
                },
            )
            manifest["execution"]["ut"]["status"] = "COMPLETED"
            manifest["execution"]["tc"]["status"] = "BLOCKED"
            execution, ut_data, tc_data = runner._prepare_extension_inputs(
                manifest,
                docs_index,
                ["4187"],
                result_override={"ut": None, "tc": None},
            )
            self.assertEqual(execution["ut"]["status"], "COMPLETED")
            self.assertEqual(execution["tc"]["status"], "BLOCKED")
            self.assertIsNotNone(ut_data)
            self.assertIsNone(tc_data)
            data = report.build_report_data(
                manifest,
                change_set,
                docs_index,
                [],
                "Asia/Shanghai",
                "2026-12-22 16:00",
                execution=execution,
                ut_data=ut_data,
                tc_data=tc_data,
            )
            validation_manifest = copy.deepcopy(manifest)
            validation_manifest["execution"] = execution
            self.assertEqual(
                report.validate_report_data(
                    data,
                    manifest=validation_manifest,
                    change_set=change_set,
                    docs_index=docs_index,
                ),
                [],
            )
            markdown = report.render_markdown(data)
            self.assertIn("## 03 UT 覆盖率", markdown)
            self.assertIn("变更行 80.0% · 变更分支 80.0%", markdown)
            self.assertIn("DOC_SCHEMA_INVALID", markdown)
            self.assertNotIn("| TC通过率 | **50.0%**", markdown)


class RenderingAndRunnerTests(unittest.TestCase):
    def test_markdown_order_comparison_and_failure_copy(self) -> None:
        base, inputs = make_completed_report()
        scope_key = base["utData"]["scopeKey"]
        base["utData"]["comparison"] = {
            "baseline": {
                "run": "run-baseline",
                "finishedAt": "2026-12-18 16:20",
                "scopeKey": scope_key,
                "main": {"lineRate": 70.0, "branchRate": 60.0},
                "modules": {
                    "repo-a": {
                        "actualLineRate": 70.0,
                        "actualBranchRate": 60.0,
                    }
                },
            },
            "previous": {
                "run": "run-previous",
                "finishedAt": "2026-12-21 18:10",
                "scopeKey": scope_key,
                "main": {"lineRate": 75.0, "branchRate": 65.0},
                "modules": {
                    "repo-a": {
                        "actualLineRate": 75.0,
                        "actualBranchRate": 65.0,
                    }
                },
            },
        }
        manifest, change_set, docs_index = inputs
        manifest["execution"] = base["execution"]
        self.assertEqual(
            report.validate_report_data(
                base,
                manifest=manifest,
                change_set=change_set,
                docs_index=docs_index,
            ),
            [],
        )
        markdown = report.render_markdown(base)
        headings = [
            "## 01 审查概览",
            "## 02 评审问题",
            "## 03 UT 覆盖率",
            "## 04 TC 真实执行",
            "## 05 评审范围",
        ]
        positions = [markdown.index(item) for item in headings]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("| 执行组合 | 审查 / UT / TC |", markdown)
        self.assertIn("核心指标 · 需求变更", markdown)
        self.assertIn("| 变更行覆盖率 | 80.0% | +10.0% | +5.0% | 80 / 100 变更行被覆盖 |", markdown)
        self.assertIn("| 变更分支覆盖率 | 80.0% | +20.0% | +15.0% | 40 / 50 变更分支被覆盖 |", markdown)
        self.assertIn(
            "| 模块 / 仓库 | 执行记录 | 变更行 · 覆盖率 | 变更分支 · 覆盖率 | 整模块 · 行覆盖率 | 整模块 · 分支覆盖率 | 单测 | 通过 / 失败 | 耗时 | 状态 |",
            markdown,
        )
        self.assertIn("62.5%（50/80） | 50.0%（20/40） | 80.0% | 80.0%", markdown)
        self.assertNotIn(" pp", markdown)
        self.assertIn("单测失败 1 项：入库导入失败 1 项。", markdown)
        self.assertNotIn("不形成需求级", markdown)

    def test_tc_validation_allows_cross_document_duplicate_ids_by_document_path(
        self,
    ) -> None:
        base, _ = make_completed_report()
        second_doc = "docs/web_ai/仓储管理/复核/4201-阶段四-测试用例文档.md"
        candidate = copy.deepcopy(base)
        tc = candidate["tcData"]
        tc["stage4Docs"] = 2
        tc["plannedCases"] = 3
        tc["totalCases"] = 3
        tc["passed"] = 2
        tc["stage4Documents"].append(
            {
                "name": Path(second_doc).name,
                "path": second_doc,
                "caseCount": 1,
            }
        )
        extra_case = copy.deepcopy(tc["cases"][0])
        extra_case["documentPath"] = second_doc
        tc["cases"].append(extra_case)
        self.assertEqual(report.validate_report_data(candidate), [])

        bad_document = copy.deepcopy(candidate)
        bad_document["tcData"]["cases"][0]["documentPath"] = "docs/other.md"
        errors = report.validate_report_data(bad_document)
        self.assertTrue(
            any(
                "documentPath: must match a stage4Documents path" in error
                for error in errors
            ),
            errors,
        )

        duplicate_in_document = copy.deepcopy(candidate)
        duplicate_in_document["tcData"]["cases"][2]["documentPath"] = DOC_PATH
        errors = report.validate_report_data(duplicate_in_document)
        self.assertTrue(
            any(
                f"duplicate TC-001 in {DOC_PATH}" in error for error in errors
            ),
            errors,
        )

    def test_markdown_rates_use_counts_and_half_up_rounding(self) -> None:
        base, inputs = make_completed_report()
        manifest, change_set, docs_index = inputs
        scope_key = base["utData"]["scopeKey"]
        base["utData"]["aggregate"].update(
            lineCovered=1,
            lineTotal=16,
            lineRate=6.25,
            branchCovered=1,
            branchTotal=16,
            branchRate=6.25,
        )
        base["utData"]["modules"][0]["actual"].update(
            lineCovered=1,
            lineTotal=29,
            lineRate=3.45,
            branchCovered=1,
            branchTotal=16,
            branchRate=6.25,
        )
        base["utData"]["comparison"] = {
            "baseline": {
                "run": "run-baseline",
                "finishedAt": "2026-12-18 16:20",
                "scopeKey": scope_key,
                "main": {"lineRate": 3.75, "branchRate": 7.5},
                "modules": {
                    "repo-a": {
                        "actualLineRate": 3.75,
                        "actualBranchRate": 7.5,
                    }
                },
            },
            "previous": None,
        }
        manifest["execution"] = base["execution"]
        self.assertEqual(
            report.validate_report_data(
                base,
                manifest=manifest,
                change_set=change_set,
                docs_index=docs_index,
            ),
            [],
        )
        markdown = report.render_markdown(base)
        self.assertIn("| 变更行覆盖率 | 6.3% | +2.5% | — | 1 / 16 变更行被覆盖 |", markdown)
        self.assertIn("| 变更分支覆盖率 | 6.3% | -1.3% | — | 1 / 16 变更分支被覆盖 |", markdown)
        self.assertIn("| 3.4% | 6.3% |", markdown)
        self.assertNotIn("3.5%", markdown)
        self.assertIn("变更行 6.3% · 变更分支 6.3%", markdown)

    def test_skipped_markdown_has_no_metrics(self) -> None:
        manifest, change_set, docs_index = build_inputs()
        execution = runner.build_execution_request(no_ut=True, no_tc=True)
        data = report.build_report_data(
            manifest,
            change_set,
            docs_index,
            [],
            "Asia/Shanghai",
            "2026-12-22 16:00",
            execution=execution,
        )
        validation_manifest = copy.deepcopy(manifest)
        validation_manifest["execution"] = execution
        self.assertEqual(
            report.validate_report_data(
                data,
                manifest=validation_manifest,
                change_set=change_set,
                docs_index=docs_index,
            ),
            [],
        )
        markdown = report.render_markdown(data)
        self.assertIn("| 执行组合 | 审查 |", markdown)
        self.assertIn("用户选择未执行", markdown)
        self.assertIn("本次触发通过 `--no-ut` 显式关闭该增量能力", markdown)
        self.assertIn("本次触发通过 `--no-tc` 显式关闭该增量能力", markdown)
        self.assertNotIn("行 80.0%", markdown)
        self.assertNotIn("TC 通过率 | **", markdown)

    def test_config_disabled_markdown_names_the_config_key(self) -> None:
        manifest, change_set, docs_index = build_inputs()
        execution = runner.build_execution_request(
            config={
                "execution": {
                    "ut": {"enabledByDefault": False},
                    "tc": {"enabledByDefault": False},
                }
            }
        )
        data = report.build_report_data(
            manifest,
            change_set,
            docs_index,
            [],
            "Asia/Shanghai",
            "2026-12-22 16:00",
            execution=execution,
        )
        markdown = report.render_markdown(data)
        self.assertIn("`execution.ut.enabledByDefault` 设为 `false`", markdown)
        self.assertIn("`execution.tc.enabledByDefault` 设为 `false`", markdown)
        self.assertNotIn("`enabledByDefault=false` 显式关闭", markdown)

    def test_partial_execution_renders_preserved_evidence_without_metrics(self) -> None:
        data, inputs = make_completed_report()
        manifest, change_set, docs_index = inputs
        data["execution"]["ut"] = {
            "requested": True,
            "requestSource": "default",
            "status": "PARTIAL",
            "message": "一个模块执行失败",
            "progress": {"completed": 1, "total": 2},
            "evidence": {
                "summary": "已完成 1/2 个模块；已保留 1 份模块执行记录、10 项单测结果（1 项失败）。",
                "evidencePath": f".data/evidence/ut/{RUN_ID}/",
            },
        }
        data["utData"] = None
        manifest["execution"] = data["execution"]
        self.assertEqual(
            report.validate_report_data(
                data,
                manifest=manifest,
                change_set=change_set,
                docs_index=docs_index,
            ),
            [],
        )
        markdown = report.render_markdown(data)
        self.assertIn("| 已保留证据 | 已完成 1/2 个模块", markdown)
        self.assertIn(f"| 证据目录 | `.data/evidence/ut/{RUN_ID}/` |", markdown)
        self.assertNotIn("变更行 80.0% · 变更分支 80.0%", markdown)

        bad = copy.deepcopy(data)
        bad["execution"]["ut"]["status"] = "COMPLETED"
        bad["execution"]["ut"].pop("evidence")
        bad["utData"] = make_ut_data(manifest, docs_index)
        bad["execution"]["ut"]["evidence"] = {
            "summary": "不应出现在完成结果中。"
        }
        errors = report.validate_report_data(bad)
        self.assertTrue(
            any("only PARTIAL, FAILED or BLOCKED may carry evidence" in error for error in errors),
            errors,
        )

    def test_html_injects_v6_assets_without_placeholders(self) -> None:
        data, _ = make_completed_report()
        html = report.render_html(data)
        self.assertNotIn("__REPORT_DATA__", html)
        self.assertNotIn("/* __V6_CSS__ */", html)
        self.assertNotIn("/* __V6_JS__ */", html)
        self.assertIn("const REPORT_V6", html)
        self.assertIn('"requirementKey":"4187"', html)
        self.assertIn('id="utContent"', html)
        self.assertIn('id="tcExplorer"', html)

    def test_ut_module_table_renders_changed_columns_and_handles_legacy(self) -> None:
        data, _ = make_completed_report()
        html = report.render_html(data)
        md = report.render_markdown(data)
        self.assertIn(
            "<th>执行记录</th><th>变更行 · 覆盖率</th><th>变更分支 · 覆盖率</th><th>整模块 · 行覆盖率</th><th>整模块 · 分支覆盖率</th>",
            html,
        )
        self.assertIn("module.changed?.lineCovered", html)
        self.assertIn("62.5%（50/80） | 50.0%（20/40） | 80.0% | 80.0%", md)
        self.assertEqual(report.validate_report_data(data), [])

        empty_changed = copy.deepcopy(data)
        empty_changed["utData"]["modules"][0]["changed"] = {
            "lineCovered": 0,
            "lineTotal": 0,
            "lineRate": None,
            "branchCovered": 0,
            "branchTotal": 0,
            "branchRate": None,
        }
        self.assertEqual(report.validate_report_data(empty_changed), [])
        self.assertIn(
            "—（0/0） | —（0/0） | 80.0% | 80.0%",
            report.render_markdown(empty_changed),
        )

        legacy = copy.deepcopy(data)
        legacy["utData"]["modules"][0].pop("changed")
        self.assertEqual(report.validate_report_data(legacy), [])
        self.assertIn("— | — | 80.0% | 80.0%", report.render_markdown(legacy))

        bad_changed = copy.deepcopy(data)
        bad_changed["utData"]["modules"][0]["changed"]["lineRate"] = 99.0
        errors = report.validate_report_data(bad_changed)
        self.assertTrue(any("changed.line" in e for e in errors), errors)

        bad_sum = copy.deepcopy(data)
        bad_sum["utData"]["aggregate"]["lineCovered"] = 999
        self.assertTrue(report.validate_report_data(bad_sum))

    def test_markdown_tc_detail_always_shows_document_column(self) -> None:
        self.assertEqual(
            report._tc_document_short_name(
                "docs/a/4184-4189-4190-阶段四-测试用例文档.md"
            ),
            "4184-4189-4190",
        )
        self.assertEqual(report._tc_document_short_name("docs/a/custom.md"), "custom")

        base, _ = make_completed_report()
        original = report.render_markdown(base)
        self.assertIn(
            "| 用例 | 归属文档 | 需求 | 优先级 | 场景与结果说明 | 负责人 | 测试数据 | 状态 | 证据 |",
            original,
        )
        tc_lines = [line for line in original.splitlines() if line.startswith("| TC-")]
        self.assertTrue(tc_lines)
        for line in tc_lines:
            self.assertIn("| 4187 |", line, line)
            self.assertEqual(10, line.count("|"), line)

        second_doc = "docs/web_ai/仓储管理/复核/4201-阶段四-测试用例文档.md"
        duplicated = copy.deepcopy(base)
        tc = duplicated["tcData"]
        tc["stage4Docs"] = 2
        tc["plannedCases"] = 3
        tc["totalCases"] = 3
        tc["passed"] = 2
        tc["stage4Documents"].append(
            {
                "name": Path(second_doc).name,
                "path": second_doc,
                "caseCount": 1,
            }
        )
        extra_case = copy.deepcopy(tc["cases"][0])
        extra_case["documentPath"] = second_doc
        tc["cases"].append(extra_case)

        markdown = report.render_markdown(duplicated)
        self.assertIn(
            "| 用例 | 归属文档 | 需求 | 优先级 | 场景与结果说明 | 负责人 | 测试数据 | 状态 | 证据 |",
            markdown,
        )
        self.assertIn("| TC-001 | 4187 | 4187 | P0 |", markdown)
        self.assertIn("| TC-002 | 4187 | 4187 | P1 |", markdown)
        self.assertIn("| TC-001 | 4201 | 4187 | P0 |", markdown)
        self.assertIn(
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
            markdown,
        )

    def test_html_template_always_shows_document_column_without_h_scroll(self) -> None:
        data, _ = make_completed_report()
        html = report.render_html(data)
        self.assertIn("function tcDocShortNameV6", html)
        self.assertNotIn("tcDuplicateIdSetV6", html)
        self.assertIn('<table class="data-table tc-cases-table">', html)
        self.assertIn("<th>归属文档</th>", html)
        self.assertIn('<div class="tc-doc-name" data-tc-tip-title="归属文档"', html)
        self.assertIn(
            ".data-table.tc-cases-table{width:100%;min-width:0;max-width:100%;table-layout:fixed}",
            html,
        )
        self.assertNotIn(".tc-cases-table.has-doc-col{min-width:", html)
        widths = []
        for cls in ("case", "doc", "req", "priority", "title", "owner", "data", "status", "evidence"):
            marker = f".tc-cases-table .col-{cls}{{width:"
            self.assertIn(marker, html)
            widths.append(float(html.split(marker, 1)[1].split("%}", 1)[0]))
        self.assertAlmostEqual(100.0, sum(widths), places=6)

    def test_tc_evidence_column_and_dialog_follow_compact_demo(self) -> None:
        data, _ = make_completed_report()
        data["execution"]["tc"].update({"requested": True, "status": "COMPLETED"})
        tc = data["tcData"]
        tc.update({"passed": 1, "failed": 0, "blocked": 1, "notRun": 0})
        tc["cases"] = [
                {
                    "id": "TC-001",
                    "documentPath": "docs/4184-阶段四-测试用例文档.md",
                    "requirements": ["4184"],
                    "priority": "P0",
                    "title": "验证库位数量上限",
                    "data": "库位编码=A-01",
                    "owner": "张三",
                    "status": "passed",
                    "note": "符合预期",
                    "duration": "10s",
                    "evidence": "1 张截图",
                    "screenshots": ["TC-evidence/TC-001/step-01.png"],
                },
                {
                    "id": "TC-002",
                    "documentPath": "docs/4184-阶段四-测试用例文档.md",
                    "requirements": ["4184"],
                    "priority": "P1",
                    "title": "未截图用例",
                    "data": "无",
                    "owner": "张三",
                    "status": "blocked",
                    "note": "前置不满足",
                    "duration": "12s",
                    "evidence": "无截图",
                    "screenshots": [],
                },
        ]
        markdown = report.render_markdown(data)
        tc_rows = [
            line for line in markdown.splitlines() if line.startswith("| TC-00")
        ]
        self.assertEqual(2, len(tc_rows))
        self.assertTrue(tc_rows[0].endswith("| 1 张截图 |"), tc_rows[0])
        self.assertTrue(tc_rows[1].endswith("| 无截图 |"), tc_rows[1])
        self.assertNotIn("10s", tc_rows[0])

        html = report.render_html(data, data_dir_name="4184-20261225-data")
        rows_fn = html.split("function renderCaseRowsV6(){", 1)[1].split(
            "function tcNoteLabelV6", 1
        )[0]
        self.assertNotIn(' title="', rows_fn)
        self.assertIn('data-tc-tip-title="', rows_fn)
        self.assertIn('data-tc-open-shot="1"', html)
        self.assertIn("dlg.id = 'tcDetailDialog'", html.replace('"', "'"))
        self.assertIn("执行状态 / 耗时", html)
        self.assertIn("isTcCellTruncatedV6", html)
        self.assertIn('const TC_DATA_DIR_NAME = "4184-20261225-data";', html)

    def test_html_injects_report_data_after_css_and_js_assets(self) -> None:
        data, _ = make_completed_report()
        literal_markers = "/* __V6_CSS__ */ /* __V6_JS__ */"
        data["meta"]["footerNote"] = literal_markers
        html = report.render_html(data)
        self.assertIn(
            f'"footerNote":"{literal_markers}"',
            html,
        )
        self.assertIn("const REPORT_V6", html)
        self.assertIn('id="utContent"', html)

    def test_sensitive_scan_covers_metadata_and_documents(self) -> None:
        data, _ = make_completed_report()
        data["meta"]["reportTag"] = "token=abcd12345678"
        errors = report.validate_report_data(data)
        self.assertTrue(
            any("report-data.meta.reportTag" in error for error in errors),
            errors,
        )

        data, _ = make_completed_report()
        data["meta"]["footerNote"] = "mysql://user:pass@example.test/db"
        errors = report.validate_report_data(data)
        self.assertTrue(
            any("report-data.meta.footerNote" in error for error in errors),
            errors,
        )

        data, _ = make_completed_report()
        data["documents"][0]["name"] = "13800138000-测试用例.md"
        errors = report.validate_report_data(data)
        self.assertTrue(
            any("report-data.documents[0].name" in error for error in errors),
            errors,
        )

    def test_build_report_rerun_from_blocked_to_completed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            snapshot = root / "sekeuitest"
            (snapshot / "docs" / "审查报告").mkdir(parents=True)
            manifest, change_set, docs_index = build_inputs(
                sekeuitest_snapshot=snapshot
            )
            run_dir = root / "run"
            manifest["paths"]["run_dir"] = str(run_dir)
            manifest["scan_status"] = "ok"
            write_json(run_dir / "run-manifest.json", manifest)
            write_json(run_dir / "change-set.json", change_set)
            write_json(run_dir / "docs-index.json", docs_index)
            write_json(run_dir / "merged-issues.json", [])
            args = Namespace(
                run=str(run_dir),
                issues=None,
                review_time="2026-12-22 16:00",
                report_tag=None,
                footer_note=None,
                ut_result=None,
                tc_result=None,
                json=True,
            )

            first = runner.cmd_build_report(args)
            self.assertTrue(first["ok"], first)
            self.assertEqual(first["summary"]["ut_status"], "BLOCKED")
            self.assertEqual(first["summary"]["tc_status"], "BLOCKED")
            first_validation = runner.cmd_validate(
                Namespace(run=str(run_dir), data=None)
            )
            self.assertTrue(first_validation["ok"], first_validation)

            ut_raw = make_ut_data(manifest, docs_index)
            write_json(
                run_dir / "ut-result.json",
                {
                    "status": "COMPLETED",
                    "finishedAt": ut_raw["finishedAt"],
                    "data": {
                        "finishedAt": ut_raw["finishedAt"],
                        "aggregate": ut_raw["aggregate"],
                        "modules": ut_raw["modules"],
                    },
                },
            )
            write_json(
                run_dir / "tc-result.json",
                {"status": "COMPLETED", "data": make_tc_data()},
            )

            reconciled_build = runner.cmd_build_report(args)
            self.assertFalse(reconciled_build["ok"], reconciled_build)
            self.assertEqual(reconciled_build["status"], "invalid")
            reconciled = runner.load_run(run_dir)
            self.assertEqual(reconciled["execution"]["ut"]["status"], "COMPLETED")
            self.assertEqual(reconciled["execution"]["tc"]["status"], "COMPLETED")

            manifest = runner.load_run(run_dir)
            ut_raw = make_ut_data(manifest, docs_index)
            runner._persist_extension_result(
                run_dir,
                manifest,
                "ut",
                {
                    "status": "COMPLETED",
                    "finishedAt": ut_raw["finishedAt"],
                    "data": {
                        "finishedAt": ut_raw["finishedAt"],
                        "aggregate": ut_raw["aggregate"],
                        "modules": ut_raw["modules"],
                    },
                },
            )
            runner._persist_extension_result(
                run_dir,
                manifest,
                "tc",
                {"status": "COMPLETED", "data": make_tc_data()},
            )
            write_completed_evidence(
                run_dir,
                ut_data=ut_raw,
                tc_data=make_tc_data(),
            )
            missing_plan = runner.cmd_build_report(args)
            self.assertFalse(missing_plan["ok"], missing_plan)
            self.assertEqual(missing_plan["status"], "invalid")
            self.assertTrue(
                any("tc-plan" in error or "PLAN" in error for error in missing_plan["errors"]),
                missing_plan,
            )

            write_stage4_document(snapshot)
            build_valid_tc_plan(snapshot, run_dir, manifest)
            write_json(run_dir / "run-manifest.json", manifest)

            second = runner.cmd_build_report(args)
            self.assertTrue(second["ok"], second)
            self.assertEqual(second["summary"]["ut_status"], "COMPLETED")
            self.assertEqual(second["summary"]["tc_status"], "COMPLETED")
            saved_manifest = json.loads(
                (run_dir / "run-manifest.json").read_text(encoding="utf-8")
            )
            self.assertEqual(saved_manifest["execution"]["ut"]["status"], "COMPLETED")
            saved_report = json.loads(
                (run_dir / "report-data.json").read_text(encoding="utf-8")
            )
            self.assertEqual(saved_report["execution"]["tc"]["status"], "COMPLETED")
            second_validation = runner.cmd_validate(
                Namespace(run=str(run_dir), data=None)
            )
            self.assertTrue(second_validation["ok"], second_validation)
            rolled_back = runner.load_run(run_dir)
            rolled_back["execution"]["ut"]["status"] = "PENDING"
            rolled_back["execution"]["tc"]["status"] = "PENDING"
            runner.save_run(run_dir, rolled_back)
            healed_validation = runner.cmd_validate(
                Namespace(run=str(run_dir), data=None)
            )
            self.assertTrue(healed_validation["ok"], healed_validation)
            healed_manifest = runner.load_run(run_dir)
            self.assertEqual(
                healed_manifest["execution"]["ut"]["status"], "COMPLETED"
            )
            self.assertEqual(
                healed_manifest["execution"]["tc"]["status"], "COMPLETED"
            )


class ReportAuthenticityTests(unittest.TestCase):
    def test_result_override_is_confined_to_run_dir(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest, _, docs_index = build_inputs(
                sekeuitest_snapshot=root / "sekeuitest"
            )
            run_dir = root / "run"
            run_dir.mkdir(parents=True)
            manifest["paths"]["run_dir"] = str(run_dir)
            external = root / "external-ut-result.json"
            write_json(
                external,
                {
                    "status": "COMPLETED",
                    "data": make_ut_data(manifest, docs_index),
                },
            )
            with self.assertRaisesRegex(
                runner.ReviewError,
                r"must point to <run-dir>/ut-result\.json",
            ):
                runner._load_extension_result(run_dir, "ut", str(external))

    def test_unwrapped_result_payload_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            run_dir = Path(temp)
            write_json(run_dir / "ut-result.json", {"aggregate": {}})
            with self.assertRaisesRegex(
                runner.ReviewError,
                r"wrapper object with status and data",
            ):
                runner._load_extension_result(run_dir, "ut")

    def test_unrecorded_result_and_ut_runid_mismatch_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manifest, _, docs_index = build_inputs(
                sekeuitest_snapshot=root / "sekeuitest"
            )
            run_dir = root / "run"
            run_dir.mkdir(parents=True)
            manifest["paths"]["run_dir"] = str(run_dir)
            manifest["execution"] = runner.build_execution_request()
            manifest["execution"]["tc"] = {
                "requested": False,
                "requestSource": "command:--no-tc",
                "status": "SKIPPED_BY_USER",
            }

            write_json(
                run_dir / "ut-result.json",
                {
                    "status": "COMPLETED",
                    "data": make_ut_data(manifest, docs_index),
                },
            )
            with self.assertRaisesRegex(
                runner.ReviewError,
                r"refusing to consume ut-result\.json",
            ):
                runner._prepare_extension_inputs(
                    manifest,
                    docs_index,
                    ["4187"],
                    result_override={"ut": None, "tc": None},
                )

            manifest["execution"]["ut"]["status"] = "COMPLETED"
            bad_ut = make_ut_data(manifest, docs_index)
            bad_ut["runId"] = "external-run-id"
            write_json(
                run_dir / "ut-result.json",
                {"status": "COMPLETED", "data": bad_ut},
            )
            with self.assertRaisesRegex(
                runner.ReviewError,
                r"runId .* does not match manifest run_id",
            ):
                runner._prepare_extension_inputs(
                    manifest,
                    docs_index,
                    ["4187"],
                    result_override={"ut": None, "tc": None},
                )

    def test_tc_plan_cross_validation_rejects_mismatched_results_and_plan(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            snapshot = root / "sekeuitest"
            write_stage4_document(snapshot)
            manifest, change_set, docs_index = build_inputs(
                sekeuitest_snapshot=snapshot
            )
            run_dir = root / "run"
            run_dir.mkdir(parents=True)
            manifest["paths"]["run_dir"] = str(run_dir)
            plan = build_valid_tc_plan(snapshot, run_dir, manifest)
            data, inputs = make_completed_report(sekeuitest_snapshot=snapshot)
            validation_manifest, validation_change_set, validation_docs = inputs
            write_json(
                run_dir / "ut-result.json",
                {
                    "status": "COMPLETED",
                    "finishedAt": data["utData"]["finishedAt"],
                    "data": {
                        "finishedAt": data["utData"]["finishedAt"],
                        "aggregate": data["utData"]["aggregate"],
                        "modules": data["utData"]["modules"],
                    },
                },
            )
            write_json(
                run_dir / "tc-result.json",
                {"status": "COMPLETED", "data": data["tcData"]},
            )
            write_completed_evidence(
                run_dir,
                ut_data=data["utData"],
                tc_data=data["tcData"],
            )

            self.assertEqual(
                report.validate_report_data(
                    data,
                    manifest=validation_manifest,
                    change_set=validation_change_set,
                    docs_index=validation_docs,
                    tc_plan=plan,
                ),
                [],
            )
            self.assertEqual(
                runner._validate_report_with_run_context(
                    run_dir,
                    validation_manifest,
                    validation_change_set,
                    validation_docs,
                    data,
                ),
                [],
            )
            missing_docs = runner._validate_report_with_run_context(
                run_dir,
                validation_manifest,
                validation_change_set,
                None,
                data,
            )
            self.assertTrue(
                any("TC_DOCS_INDEX_MISSING" in error for error in missing_docs),
                missing_docs,
            )

            bad_cases = copy.deepcopy(data)
            bad_cases["tcData"]["cases"][1]["title"] = "被篡改的用例标题"
            errors = report.validate_report_data(
                bad_cases,
                manifest=validation_manifest,
                change_set=validation_change_set,
                docs_index=validation_docs,
                tc_plan=plan,
            )
            self.assertTrue(
                any("tcData.cases" in error and "tc-plan" in error for error in errors),
                errors,
            )

            bad_docs = copy.deepcopy(data)
            bad_docs["tcData"]["stage4Documents"][0]["path"] = (
                "docs/other/4187-阶段四-测试用例文档.md"
            )
            for case in bad_docs["tcData"]["cases"]:
                case["documentPath"] = "docs/other/4187-阶段四-测试用例文档.md"
            errors = report.validate_report_data(
                bad_docs,
                manifest=validation_manifest,
                change_set=validation_change_set,
                docs_index=validation_docs,
            )
            self.assertTrue(
                any("docs-index stage-4 documents" in error for error in errors),
                errors,
            )

            bad_plan = copy.deepcopy(plan)
            bad_plan["cases"][0]["priority"] = "P2"
            errors = report.validate_report_data(
                data,
                manifest=validation_manifest,
                change_set=validation_change_set,
                docs_index=validation_docs,
                tc_plan=bad_plan,
            )
            self.assertTrue(
                any("priority" in error for error in errors),
                errors,
            )

            bad_run_plan = copy.deepcopy(plan)
            bad_run_plan["runId"] = "another-run"
            errors = report.validate_report_data(
                data,
                manifest=validation_manifest,
                change_set=validation_change_set,
                docs_index=validation_docs,
                tc_plan=bad_run_plan,
            )
            self.assertTrue(
                any("tc-plan.runId" in error for error in errors),
                errors,
            )

    def test_evidence_refs_are_bound_to_snapshot_files_lines_and_quotes(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            snapshot = root / "sekeuitest"
            write_stage4_document(snapshot)
            code_snapshot = root / "repo-a"
            code_file = code_snapshot / "src" / "main" / "java" / "App.java"
            code_file.parent.mkdir(parents=True)
            code_file.write_text(
                "\n".join(
                    [
                        "package demo;",
                        "public class App {",
                        '  private static final String KEY = "createWarehouse";',
                        "}",
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            manifest, change_set, docs_index = build_inputs(
                sekeuitest_snapshot=snapshot
            )
            sha = next(
                repo["snapshot_sha"]
                for repo in manifest["repos"]
                if repo["name"] == "repo-a"
            )
            execution = {
                "ut": {
                    "requested": True,
                    "requestSource": "default",
                    "status": "BLOCKED",
                },
                "tc": {
                    "requested": True,
                    "requestSource": "default",
                    "status": "BLOCKED",
                },
            }
            raw_issues = [
                {
                    "id": "DOC-01",
                    "area": "doc",
                    "severity": "P2",
                    "needsDecision": False,
                    "requirements": ["4187"],
                    "title": "文档问题",
                    "description": "说明",
                    "impact": "影响",
                    "recommendation": "建议",
                    "fixPlan": "修复",
                    "acceptance": ["验收"],
                    "recorder": "Nova",
                    "dimensions": ["口径一致性"],
                    "stage": "阶段四-测试用例",
                    "evidenceLevel": "E2",
                    "evidence": [
                        {
                            "ref": f"{DOC_PATH}#3.2 数量校验",
                            "quote": "初版",
                        }
                    ],
                },
                {
                    "id": "CODE-01",
                    "area": "code",
                    "severity": "P2",
                    "needsDecision": False,
                    "requirements": ["4187"],
                    "title": "代码问题",
                    "description": "说明",
                    "impact": "影响",
                    "recommendation": "建议",
                    "fixPlan": "修复",
                    "acceptance": ["验收"],
                    "recorder": "Nova",
                    "dimensions": ["正确性"],
                    "perspective": "代码实现",
                    "repo": "repo-a",
                    "evidence": [
                        {
                            "ref": f"repo-a@{sha[:7]}:src/main/java/App.java:3",
                            "quote": "createWarehouse",
                        }
                    ],
                },
            ]
            data = report.build_report_data(
                manifest,
                change_set,
                docs_index,
                raw_issues,
                "Asia/Shanghai",
                "2026-12-22 16:00",
                execution=execution,
            )
            manifest["execution"] = data["execution"]
            self.assertEqual(
                report.validate_report_data(
                    data,
                    manifest=manifest,
                    change_set=change_set,
                    docs_index=docs_index,
                ),
                [],
            )

            def code_item(payload: dict) -> dict:
                issue = next(item for item in payload["issues"] if item["area"] == "code")
                return issue["evidence"][0]

            def doc_item(payload: dict) -> dict:
                issue = next(item for item in payload["issues"] if item["area"] == "doc")
                return issue["evidence"][0]

            cases = [
                (
                    lambda payload: code_item(payload).update(
                        ref=f"repo-a@fffffff:src/main/java/App.java:3"
                    ),
                    "snapshot SHA",
                ),
                (
                    lambda payload: code_item(payload).update(
                        ref=f"repo-a@{sha[:7]}:src/main/java/Missing.java:3"
                    ),
                    "code evidence file not found",
                ),
                (
                    lambda payload: code_item(payload).update(
                        ref=f"repo-a@{sha[:7]}:src/main/java/App.java:99"
                    ),
                    "exceeds",
                ),
                (
                    lambda payload: code_item(payload).update(
                        quote="missing-code-quote"
                    ),
                    "does not appear",
                ),
                (
                    lambda payload: code_item(payload).update(
                        ref="repo-a@not-a-valid-ref"
                    ),
                    "malformed code evidence reference",
                ),
                (
                    lambda payload: doc_item(payload).update(
                        quote="missing-doc-quote"
                    ),
                    "does not appear",
                ),
                (
                    lambda payload: doc_item(payload).update(
                        ref="docs/unknown.md#1"
                    ),
                    "docs-index",
                ),
            ]
            for mutate, expected in cases:
                with self.subTest(expected=expected):
                    candidate = copy.deepcopy(data)
                    mutate(candidate)
                    errors = report.validate_report_data(
                        candidate,
                        manifest=manifest,
                        change_set=change_set,
                        docs_index=docs_index,
                    )
                    self.assertTrue(
                        any(expected in error for error in errors),
                        errors,
                    )

    def test_tc_plan_cross_validation_supports_cross_document_duplicate_ids(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            snapshot = root / "sekeuitest"
            second_doc = "docs/web_ai/仓储管理/复核/4201-阶段四-测试用例文档.md"
            for doc_path in (DOC_PATH, second_doc):
                path = snapshot / doc_path
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(stage4_document_text(), encoding="utf-8")

            manifest, change_set, docs_index = build_inputs(
                sekeuitest_snapshot=snapshot
            )
            docs_index["documents"].append(
                {
                    "stage": "阶段四-测试用例",
                    "name": Path(second_doc).name,
                    "path": second_doc,
                    "requirements": ["4187"],
                }
            )
            parsed = stage4.parse_stage4_documents(
                snapshot,
                [{"path": DOC_PATH}, {"path": second_doc}],
                ["4187"],
            )
            self.assertTrue(parsed["valid"], parsed["errors"])
            plan = stage4.compile_tc_plan(
                parsed=parsed,
                actions_payload={
                    "schemaVersion": "6.0",
                    "cases": [
                        {
                            "id": case_id,
                            "documentPath": doc_path,
                            "browser": [
                                {"type": "assertText", "text": "创建成功"}
                            ],
                            "dataSummary": "API · 1 个对象",
                        }
                        for doc_path in (DOC_PATH, second_doc)
                        for case_id in ("TC-001", "TC-002")
                    ],
                },
                run_id=RUN_ID,
                requirement_key_value="4187",
                generated_at="2026-12-22 16:00",
                object_prefix=f"RV6-{RUN_ID}-",
                session_name="rv6-session-01",
            )

            execution = {
                "ut": {
                    "requested": True,
                    "requestSource": "default",
                    "status": "COMPLETED",
                },
                "tc": {
                    "requested": True,
                    "requestSource": "default",
                    "status": "COMPLETED",
                },
            }
            manifest["execution"] = copy.deepcopy(execution)
            tc_data = make_tc_data()
            tc_data.update(
                stage4Docs=2,
                plannedCases=4,
                totalCases=4,
                passed=4,
                failed=0,
                blocked=0,
                notRun=0,
            )
            tc_data["stage4Documents"] = [
                {
                    "name": Path(doc_path).name,
                    "path": doc_path,
                    "caseCount": 2,
                }
                for doc_path in (DOC_PATH, second_doc)
            ]
            base_cases = copy.deepcopy(tc_data["cases"])
            tc_data["cases"] = []
            for doc_path in (DOC_PATH, second_doc):
                for base_case in base_cases:
                    case = copy.deepcopy(base_case)
                    case["documentPath"] = doc_path
                    case["status"] = "passed"
                    case.pop("note", None)
                    tc_data["cases"].append(case)
            data = report.build_report_data(
                manifest,
                change_set,
                docs_index,
                [],
                "Asia/Shanghai",
                "2026-12-22 16:00",
                execution=execution,
                ut_data=make_ut_data(manifest, docs_index),
                tc_data=tc_data,
            )
            self.assertEqual(
                report.validate_report_data(
                    data,
                    manifest=manifest,
                    change_set=change_set,
                    docs_index=docs_index,
                    tc_plan=plan,
                ),
                [],
            )

    def test_report_commands_reject_failed_missing_or_foreign_scan(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            run_dir = Path(temp)
            manifest, change_set, docs_index = build_inputs()
            write_json(run_dir / "docs-index.json", docs_index)
            write_json(run_dir / "report-data.json", {})
            args = Namespace(
                run=str(run_dir),
                config=str(ROOT / "config" / "review.config.example.json"),
                dry_run=True,
                yes=False,
            )
            for status, source_run, error in (
                ("failed", RUN_ID, "init-run"),
                ("ok", None, "change-set.json"),
                ("ok", "other-run", "change-set.json"),
            ):
                manifest["scan_status"] = status
                write_json(run_dir / "run-manifest.json", manifest)
                path = run_dir / "change-set.json"
                if source_run:
                    write_json(path, {**change_set, "run_id": source_run})
                else:
                    path.unlink()
                for command in (
                    runner.cmd_build_report,
                    runner.cmd_validate,
                    runner.cmd_render,
                    runner.cmd_publish,
                ):
                    with self.subTest(command=command.__name__, status=status, source_run=source_run):
                        with self.assertRaisesRegex(runner.ReviewError, error):
                            command(args)

    def test_publish_rejects_tampered_rendered_html_and_markdown(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            snapshot = root / "sekeuitest"
            snapshot.mkdir(parents=True)
            manifest, change_set, docs_index = build_inputs(
                sekeuitest_snapshot=snapshot
            )
            run_dir = root / "run"
            run_dir.mkdir(parents=True)
            manifest["paths"]["run_dir"] = str(run_dir)
            manifest["scan_status"] = "ok"
            execution = {
                "ut": {
                    "requested": True,
                    "requestSource": "default",
                    "status": "BLOCKED",
                },
                "tc": {
                    "requested": True,
                    "requestSource": "default",
                    "status": "BLOCKED",
                },
            }
            data = report.build_report_data(
                manifest,
                change_set,
                docs_index,
                [],
                "Asia/Shanghai",
                "2026-12-22 16:00",
                execution=execution,
            )
            manifest["execution"] = data["execution"]
            write_json(run_dir / "run-manifest.json", manifest)
            write_json(run_dir / "change-set.json", change_set)
            write_json(run_dir / "docs-index.json", docs_index)
            write_json(run_dir / "report-data.json", data)
            config_path = root / "review.config.json"
            write_json(
                config_path,
                {
                    "temp_root": str(root / "worktrees"),
                    "timezone": "Asia/Shanghai",
                    "sekeuitest": {
                        "path": str(snapshot),
                        "branch": "test",
                        "report_root": "docs/审查报告",
                    },
                    "repos": [],
                    "publish": {"branch": "test", "require_yes": True},
                },
            )
            rendered = runner.cmd_render(
                Namespace(
                    run=str(run_dir),
                    timestamp="20261222-163654",
                    json=True,
                )
            )
            self.assertTrue(rendered["ok"], rendered)
            saved_manifest = runner.load_run(run_dir)
            html_path = Path(saved_manifest["render"]["html_file"])
            md_path = Path(saved_manifest["render"]["markdown_file"])

            def publish_args() -> Namespace:
                return Namespace(
                    run=str(run_dir),
                    config=str(config_path),
                    dry_run=True,
                    yes=False,
                    no_push=False,
                    json=True,
                )

            self.assertTrue(runner.cmd_publish(publish_args())["ok"])
            html_text = html_path.read_text(encoding="utf-8")
            html_path.write_text(html_text + "\n<!-- tampered -->", encoding="utf-8")
            with self.assertRaisesRegex(
                runner.ReviewError,
                r"rendered HTML is stale",
            ):
                runner.cmd_publish(publish_args())
            html_path.write_text(html_text, encoding="utf-8")

            md_text = md_path.read_text(encoding="utf-8")
            md_path.write_text(md_text + "\nTAMPERED", encoding="utf-8")
            with self.assertRaisesRegex(
                runner.ReviewError,
                r"rendered Markdown is stale",
            ):
                runner.cmd_publish(publish_args())


    def test_validate_requires_result_files_and_evidence_consistency(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            snapshot = root / "sekeuitest"
            write_stage4_document(snapshot)
            data, inputs = make_completed_report(sekeuitest_snapshot=snapshot)
            manifest, change_set, docs_index = inputs
            run_dir = root / "run"
            run_dir.mkdir(parents=True)
            manifest["paths"]["run_dir"] = str(run_dir)
            manifest["scan_status"] = "ok"
            build_valid_tc_plan(snapshot, run_dir, manifest)
            write_json(
                run_dir / "ut-result.json",
                {
                    "status": "COMPLETED",
                    "finishedAt": data["utData"]["finishedAt"],
                    "data": {
                        "finishedAt": data["utData"]["finishedAt"],
                        "aggregate": data["utData"]["aggregate"],
                        "modules": data["utData"]["modules"],
                    },
                },
            )
            write_json(
                run_dir / "tc-result.json",
                {"status": "COMPLETED", "data": data["tcData"]},
            )
            write_completed_evidence(
                run_dir,
                ut_data=data["utData"],
                tc_data=data["tcData"],
            )
            write_json(run_dir / "run-manifest.json", manifest)
            write_json(run_dir / "change-set.json", change_set)
            write_json(run_dir / "docs-index.json", docs_index)
            write_json(run_dir / "report-data.json", data)

            def validate(candidate: dict | None = None) -> list[str]:
                return runner._validate_report_with_run_context(
                    run_dir,
                    manifest,
                    change_set,
                    docs_index,
                    candidate if candidate is not None else data,
                )

            self.assertEqual(validate(), [])

            ut_result_path = run_dir / "ut-result.json"
            ut_result_text = ut_result_path.read_text(encoding="utf-8")
            ut_result_path.unlink()
            errors = validate()
            self.assertTrue(
                any("ut-result.json" in error for error in errors), errors
            )
            ut_result_path.write_text(ut_result_text, encoding="utf-8")

            tampered = copy.deepcopy(data)
            tampered["utData"]["aggregate"]["lineCovered"] = 70
            tampered["utData"]["aggregate"]["lineRate"] = 70.0
            errors = validate(tampered)
            self.assertTrue(
                any(
                    "utData.aggregate" in error and "ut-result.json" in error
                    for error in errors
                ),
                errors,
            )

            tampered = copy.deepcopy(data)
            tampered["utData"]["modules"][0]["evidencePath"] = (
                f".data/evidence/ut/{RUN_ID}/missing-module/"
            )
            errors = validate(tampered)
            self.assertTrue(
                any("evidence directory not found" in error for error in errors),
                errors,
            )

            tampered = copy.deepcopy(data)
            tampered["utData"]["modules"][0]["evidencePath"] = (
                ".data/evidence/ut/other-run/repo-a/"
            )
            errors = validate(tampered)
            self.assertTrue(
                any("evidencePath" in error for error in errors), errors
            )

            tampered = copy.deepcopy(data)
            tampered["utData"]["modules"][0]["changed"]["lineCovered"] = 99
            errors = validate(tampered)
            self.assertTrue(
                any("changed" in error for error in errors), errors
            )

            tampered = copy.deepcopy(data)
            tampered["tcData"]["screenshots"] = 9999
            errors = validate(tampered)
            self.assertTrue(
                any("screenshot files in evidence" in error for error in errors),
                errors,
            )

            tampered = copy.deepcopy(data)
            tampered["tcData"]["browserLogs"] = 0
            errors = validate(tampered)
            self.assertTrue(
                any("browser.log files in evidence" in error for error in errors),
                errors,
            )

            tampered = copy.deepcopy(data)
            tampered["tcData"]["createdObjects"] = 9999
            tampered["tcData"]["retainedObjects"] = 9999
            errors = validate(tampered)
            self.assertTrue(
                any(
                    "successful fixture entries in evidence logs" in error
                    for error in errors
                ),
                errors,
            )

            tampered = copy.deepcopy(data)
            tampered["tcData"]["readOnlyAssertions"] = 9999
            errors = validate(tampered)
            self.assertTrue(
                any(
                    "assertion entries in evidence logs" in error
                    for error in errors
                ),
                errors,
            )

            shot = next((run_dir / "evidence" / "tc" / RUN_ID).rglob("*.png"))
            shot.unlink()
            result = runner.cmd_validate(Namespace(run=str(run_dir), data=None))
            self.assertFalse(result["ok"], result)
            self.assertTrue(
                any(
                    "screenshot files in evidence" in error
                    for error in result["errors"]
                ),
                result["errors"],
            )


class TimingAndIssueDensityTests(unittest.TestCase):
    def test_duration_format_boundaries(self) -> None:
        cases = [
            (None, "—"),
            (0, "0 秒"),
            (42, "42 秒"),
            (59, "59 秒"),
            (60, "1 分 0 秒"),
            (186, "3 分 6 秒"),
            (3599, "59 分 59 秒"),
            (3600, "1 小时 0 分钟"),
            (3659, "1 小时 0 分钟"),
            (7199, "1 小时 59 分钟"),
            (90061, "25 小时 1 分钟"),
        ]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(report._chinese_duration_text(value), expected)

    def test_timings_and_section_durations_render_in_markdown(self) -> None:
        manifest, change_set, docs_index = build_inputs()
        manifest["created_at"] = "2026-12-28T16:01:25+08:00"
        execution = {
            "ut": {"requested": True, "requestSource": "default", "status": "COMPLETED"},
            "tc": {"requested": True, "requestSource": "default", "status": "COMPLETED"},
        }
        ut_data = make_ut_data(manifest, docs_index)
        tc_data = make_tc_data()
        tc_data["cases"][0]["duration"] = "6.4s"
        tc_data["cases"][1]["duration"] = "01:07"
        merged_at = datetime(2026, 12, 28, 17, 41, 12, tzinfo=timezone(timedelta(hours=8)))
        data = report.build_report_data(
            manifest,
            change_set,
            docs_index,
            [],
            "Asia/Shanghai",
            "2026-12-29 10:29",
            execution=execution,
            ut_data=ut_data,
            tc_data=tc_data,
            merged_issues_mtime=merged_at.timestamp(),
            review_finished_at="2026-12-29T10:29:12+08:00",
        )
        self.assertEqual(
            data["timings"],
            {
                "totalSeconds": 66467,
                "issuesSeconds": 5987,
                "utSeconds": 60,
                "tcSeconds": 73,
            },
        )
        manifest["execution"] = copy.deepcopy(execution)
        self.assertEqual(
            report.validate_report_data(
                data,
                manifest=manifest,
                change_set=change_set,
                docs_index=docs_index,
            ),
            [],
        )
        markdown = report.render_markdown(data)
        self.assertIn("| 评审耗时 | 18 小时 27 分钟 |", markdown)
        self.assertIn(
            "统一列出文档与代码问题，按严重度从高到低分组；每个问题包含列表概览与完整详情。耗时：1 小时 39 分钟",
            markdown,
        )
        self.assertIn(
            "## 03 UT 覆盖率\n\n耗时：1 分 0 秒\n\n### 核心指标 · 需求变更",
            markdown,
        )
        self.assertIn(
            "阶段四文档全部用例由 ego-browser 真实执行；测试对象仅经业务 API 创建并保留。耗时：1 分 13 秒",
            markdown,
        )
        html = report.render_html(data)
        self.assertIn("function chineseDurationText(seconds)", html)
        self.assertIn("['评审耗时', chineseDurationText(timings.totalSeconds)]", html)
        self.assertIn("issues-table-scroll", html)
        self.assertIn("syncIssueTableHeight", html)
        self.assertIn("applySectionDurationsV6", html)

    def test_missing_stage_durations_are_omitted_without_zero_fill(self) -> None:
        manifest, change_set, docs_index = build_inputs()
        manifest["created_at"] = "2026-12-28T16:01:25+08:00"
        execution = {
            "ut": {"requested": False, "requestSource": "command:--no-ut", "status": "SKIPPED_BY_USER"},
            "tc": {"requested": False, "requestSource": "command:--no-tc", "status": "SKIPPED_BY_USER"},
        }
        merged_at = datetime(2026, 12, 28, 16, 2, 5, tzinfo=timezone(timedelta(hours=8)))
        data = report.build_report_data(
            manifest,
            change_set,
            docs_index,
            [],
            "Asia/Shanghai",
            "2026-12-28 16:03",
            execution=execution,
            ut_data=None,
            tc_data=None,
            merged_issues_mtime=merged_at.timestamp(),
            review_finished_at="2026-12-28T16:03:00+08:00",
        )
        self.assertEqual(
            data["timings"],
            {
                "totalSeconds": 95,
                "issuesSeconds": 40,
                "utSeconds": None,
                "tcSeconds": None,
            },
        )
        manifest["execution"] = copy.deepcopy(execution)
        self.assertEqual(
            report.validate_report_data(
                data,
                manifest=manifest,
                change_set=change_set,
                docs_index=docs_index,
            ),
            [],
        )
        markdown = report.render_markdown(data)
        self.assertIn("| 评审耗时 | 1 分 35 秒 |", markdown)
        self.assertIn("详情。耗时：40 秒", markdown)
        self.assertNotIn("## 03 UT 覆盖率\n\n耗时：", markdown)
        self.assertNotIn("保留。耗时：", markdown)

        legacy = copy.deepcopy(data)
        legacy.pop("timings")
        self.assertEqual(
            report.validate_report_data(
                legacy,
                manifest=manifest,
                change_set=change_set,
                docs_index=docs_index,
            ),
            [],
        )
        legacy_markdown = report.render_markdown(legacy)
        self.assertIn("| 评审耗时 | — |", legacy_markdown)
        self.assertNotIn("详情。耗时：", legacy_markdown)

    def test_partial_ut_and_mixed_tc_durations_are_summed(self) -> None:
        execution = {
            "ut": {
                "moduleOutcomes": [
                    {
                        "status": "COMPLETED",
                        "tests": {"total": 10, "passed": 9, "failed": 1, "duration": "03:16"},
                    },
                    {
                        "status": "FAILED",
                        "tests": {"total": 119, "passed": 99, "failed": 20, "duration": "00:02"},
                    },
                ]
            }
        }
        self.assertEqual(report._ut_timing_seconds(execution, None), 198)
        self.assertEqual(report._chinese_duration_text(198), "3 分 18 秒")
        self.assertIsNone(report._ut_timing_seconds({"ut": {}}, None))
        self.assertEqual(report._tc_case_duration_seconds("6.4s"), 6.4)
        self.assertEqual(report._tc_case_duration_seconds("01:07"), 67.0)
        self.assertEqual(report._tc_case_duration_seconds("01:02:03"), 3723.0)
        self.assertIsNone(report._tc_case_duration_seconds("—"))
        self.assertEqual(
            report._tc_timing_seconds(
                {"cases": [{"duration": "6.4s"}, {"duration": "01:07"}]}
            ),
            73,
        )
        self.assertIsNone(report._tc_timing_seconds({"cases": []}))

    def test_timings_validation_rejects_bad_shapes(self) -> None:
        base, inputs = make_completed_report()
        manifest, change_set, docs_index = inputs
        self.assertIn("timings", base)
        self.assertEqual(
            report.validate_report_data(
                base,
                manifest=manifest,
                change_set=change_set,
                docs_index=docs_index,
            ),
            [],
        )
        legacy = copy.deepcopy(base)
        legacy.pop("timings")
        self.assertEqual(
            report.validate_report_data(
                legacy,
                manifest=manifest,
                change_set=change_set,
                docs_index=docs_index,
            ),
            [],
        )
        candidates: list[tuple[object, str]] = []
        negative = copy.deepcopy(base)
        negative["timings"]["totalSeconds"] = -1
        candidates.append((negative, "report-data.timings.totalSeconds"))
        wrong_type = copy.deepcopy(base)
        wrong_type["timings"]["utSeconds"] = "60"
        candidates.append((wrong_type, "report-data.timings.utSeconds"))
        missing_key = copy.deepcopy(base)
        missing_key["timings"].pop("tcSeconds")
        candidates.append((missing_key, "report-data.timings: missing fields"))
        extra_key = copy.deepcopy(base)
        extra_key["timings"]["extra"] = 1
        candidates.append((extra_key, "report-data.timings: unexpected fields"))
        not_object = copy.deepcopy(base)
        not_object["timings"] = []
        candidates.append((not_object, "report-data.timings: must be an object"))
        for candidate, expected in candidates:
            with self.subTest(expected=expected):
                errors = report.validate_report_data(
                    candidate,
                    manifest=manifest,
                    change_set=change_set,
                    docs_index=docs_index,
                )
                self.assertTrue(any(expected in error for error in errors), errors)


class SchemaFileTests(unittest.TestCase):
    def test_schema_json_files_parse(self) -> None:
        schema_dir = ROOT / "references" / "schemas"
        for path in schema_dir.glob("*.json"):
            with self.subTest(path=path.name):
                payload = json.loads(path.read_text(encoding="utf-8"))
                self.assertIsInstance(payload, dict)

    def test_report_schema_matches_completed_and_partial_state_relations(self) -> None:
        try:
            from jsonschema import Draft202012Validator
        except ImportError:
            self.skipTest("jsonschema is unavailable")
        schema = json.loads(
            (ROOT / "references" / "schemas" / "report-data.schema.json").read_text(
                encoding="utf-8"
            )
        )
        validator = Draft202012Validator(schema)
        data, _ = make_completed_report()
        self.assertEqual(list(validator.iter_errors(data)), [])

        partial = copy.deepcopy(data)
        partial["execution"]["ut"] = {
            "requested": True,
            "requestSource": "default",
            "status": "PARTIAL",
            "progress": {"completed": 1, "total": 2},
            "evidence": {
                "summary": "已完成 1/2 个模块。",
                "evidencePath": f".data/evidence/ut/{RUN_ID}/",
            },
        }
        partial["utData"] = None
        self.assertEqual(list(validator.iter_errors(partial)), [])

        invalid = copy.deepcopy(data)
        invalid["execution"]["ut"] = {
            "requested": True,
            "requestSource": "default",
            "status": "PARTIAL",
        }
        self.assertTrue(list(validator.iter_errors(invalid)))

        skipped_with_evidence = copy.deepcopy(partial)
        skipped_with_evidence["execution"]["ut"] = {
            "requested": False,
            "requestSource": "command:--no-ut",
            "status": "SKIPPED_BY_USER",
            "evidence": {"summary": "不应保留证据。"},
        }
        self.assertTrue(list(validator.iter_errors(skipped_with_evidence)))


if __name__ == "__main__":
    unittest.main()
