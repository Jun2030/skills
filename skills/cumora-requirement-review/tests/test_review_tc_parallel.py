import json
import sys
import tempfile
import threading
import time
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import review_runner as runner  # noqa: E402
import review_tc_runner as tc_runner  # noqa: E402
from test_review_tc_runner import (  # noqa: E402
    API_PATH,
    DOC_PATH,
    RUN_ID,
    FakeApi,
    FakeDb,
    FakeEgoRuntime,
    build_case_fixture,
    make_capabilities,
    make_fake_ego_command,
    patch_ego_runtime,
)


def fixed_budget(worker_limit: int) -> dict:
    return {
        "logicalCpus": 8,
        "cpuBudget": worker_limit,
        "availableMemoryMb": 8192,
        "memoryReserveMb": 2048,
        "perWorkerMemoryMb": 512,
        "memoryBudget": worker_limit,
        "workerLimit": worker_limit,
        "formula": "test",
    }


def safe_browser_actions() -> list[dict]:
    return [
        {"type": "goto", "path": "/warehouse/list"},
        {"type": "wait", "target": ".page", "timeout": 2000},
        {"type": "assertSelector", "target": ".page"},
        {"type": "assertText", "text": "创建成功"},
    ]


class TcWorkerPlanningTests(unittest.TestCase):
    def test_classify_safety_strict_rule(self) -> None:
        safe_case = {
            "id": "TC-001",
            "documentPath": DOC_PATH,
            "browser": safe_browser_actions(),
        }
        safe, reasons = tc_runner.classify_tc_case_safety(safe_case)
        self.assertTrue(safe)
        self.assertEqual(reasons, [])

        blocked_case = {
            **safe_case,
            "blockedReason": "环境阻断",
        }
        safe, reasons = tc_runner.classify_tc_case_safety(blocked_case)
        self.assertFalse(safe)
        self.assertIn("blockedReason", reasons)

        fixture_case = {
            **safe_case,
            "fixtures": [
                {
                    "alias": "area",
                    "path": "/api/warehouse/area/add",
                    "body": {"areaOrder": 1},
                },
                {
                    "alias": "warehouse",
                    "reuseOrCreate": {
                        "lookup": {"method": "POST", "path": "/api/warehouse/list"}
                    },
                },
            ],
        }
        safe, reasons = tc_runner.classify_tc_case_safety(fixture_case)
        self.assertFalse(safe)
        self.assertIn("fixtures", reasons)
        self.assertIn("fixture:reuseOrCreate", reasons)
        self.assertIn("fixture:/area/add", reasons)

        for key, reason in (
            ("apiAssertions", "apiAssertions"),
            ("dbAssertions", "dbAssertions"),
        ):
            safe, reasons = tc_runner.classify_tc_case_safety(
                {**safe_case, key: [{"path": "/api/x"}]}
            )
            self.assertFalse(safe)
            self.assertIn(reason, reasons)

        tampering_actions = [
            {"type": "goto", "path": "/x"},
            {"type": "fill", "target": "#q", "value": "a"},
            {"type": "click", "target": "#q"},
            {"type": "extract", "as": "v"},
            {"type": "assertVar", "name": "v"},
            {"type": "apiRequest", "path": "/api/x"},
        ]
        safe, reasons = tc_runner.classify_tc_case_safety(
            {**safe_case, "browser": tampering_actions}
        )
        self.assertFalse(safe)
        self.assertTrue(
            any(item.startswith("unsupported_browser_actions:") for item in reasons)
        )

        template_case = {
            **safe_case,
            "browser": [
                {"type": "goto", "path": "/detail/{{objectKey}}"},
                {"type": "assertText", "text": "OK"},
            ],
        }
        safe, reasons = tc_runner.classify_tc_case_safety(template_case)
        self.assertFalse(safe)
        self.assertIn("template_variables", reasons)

        safe, reasons = tc_runner.classify_tc_case_safety(
            {"id": "TC-002", "documentPath": DOC_PATH, "browser": []}
        )
        self.assertFalse(safe)
        self.assertIn("no_browser_actions", reasons)

    def test_resource_budget_formula(self) -> None:
        budget = tc_runner.compute_tc_resource_budget(
            logical_cpus=20,
            available_memory_mb=17510,
        )
        self.assertEqual(budget["cpuBudget"], 5)
        self.assertEqual(budget["memoryBudget"], 30)
        self.assertEqual(budget["workerLimit"], 5)
        low_memory = tc_runner.compute_tc_resource_budget(
            logical_cpus=20,
            available_memory_mb=2600,
        )
        self.assertEqual(low_memory["memoryBudget"], 1)
        self.assertEqual(low_memory["workerLimit"], 1)
        with mock.patch.object(tc_runner, "_available_memory_mb", return_value=None):
            unknown = tc_runner.compute_tc_resource_budget(logical_cpus=8)
        self.assertIsNone(unknown["availableMemoryMb"])
        self.assertEqual(unknown["memoryBudget"], 1)
        self.assertEqual(unknown["workerLimit"], 1)

    def test_plan_workers_effective_count_and_sessions(self) -> None:
        serial_case = {
            "id": "TC-001",
            "documentPath": DOC_PATH,
            "blockedReason": "blocked",
        }
        safe_cases = [
            {
                "id": f"TC-00{index}",
                "documentPath": DOC_PATH,
                "browser": safe_browser_actions(),
            }
            for index in range(2, 5)
        ]
        plan = tc_runner.plan_tc_workers(
            [serial_case, *safe_cases],
            logical_session=f"rv6-{RUN_ID}",
            resource_budget=fixed_budget(5),
        )
        self.assertEqual(plan["mode"], "parallel")
        self.assertEqual(plan["effectiveWorkerCount"], 4)
        self.assertEqual(plan["safeCaseCount"], 3)
        self.assertEqual(plan["serialCaseCount"], 1)
        self.assertEqual(
            [item["session"] for item in plan["workers"]],
            [
                f"rv6-{RUN_ID}",
                f"rv6-{RUN_ID}-w02",
                f"rv6-{RUN_ID}-w03",
                f"rv6-{RUN_ID}-w04",
            ],
        )
        self.assertEqual(plan["cases"][0]["workerId"], "w01")
        self.assertEqual(plan["cases"][0]["lane"], "serial")
        self.assertIsNone(plan["cases"][1]["workerId"])
        self.assertEqual(plan["cases"][1]["lane"], "safe")

        capped = tc_runner.plan_tc_workers(
            [serial_case, *safe_cases],
            logical_session=f"rv6-{RUN_ID}",
            resource_budget=fixed_budget(5),
            max_workers=2,
        )
        self.assertEqual(capped["effectiveWorkerCount"], 2)
        self.assertEqual(capped["requestedWorkerCap"], 2)
        self.assertEqual(len(capped["workers"]), 2)

        safe_only = tc_runner.plan_tc_workers(
            safe_cases,
            logical_session=f"rv6-{RUN_ID}",
            resource_budget=fixed_budget(5),
        )
        self.assertEqual(safe_only["effectiveWorkerCount"], 3)
        self.assertIsNone(safe_only["cases"][0]["workerId"])

        single_safe = tc_runner.plan_tc_workers(
            safe_cases[:1],
            logical_session=f"rv6-{RUN_ID}",
            resource_budget=fixed_budget(5),
        )
        self.assertEqual(single_safe["effectiveWorkerCount"], 1)
        self.assertEqual(single_safe["mode"], "serial")
        self.assertEqual(single_safe["cases"][0]["workerId"], "w01")

        serial_only = tc_runner.plan_tc_workers(
            [serial_case],
            logical_session=f"rv6-{RUN_ID}",
            resource_budget=fixed_budget(5),
        )
        self.assertEqual(serial_only["effectiveWorkerCount"], 1)

        low_resource = tc_runner.plan_tc_workers(
            [serial_case, *safe_cases],
            logical_session=f"rv6-{RUN_ID}",
            resource_budget=fixed_budget(1),
        )
        self.assertEqual(low_resource["effectiveWorkerCount"], 1)
        self.assertEqual(low_resource["mode"], "serial")

        with self.assertRaises(ValueError):
            tc_runner.plan_tc_workers(
                [serial_case],
                logical_session=f"rv6-{RUN_ID}",
                max_workers=0,
            )


class _RecordingAdapter(tc_runner.BrowserCommandAdapter):
    requires_ui_login = True

    def __init__(
        self,
        *,
        profile_id: str = "profile-parallel-test",
        overlap_cases: tuple[str, ...] = ("TC-002", "TC-003"),
        wait_case: str = "TC-001",
    ) -> None:
        self.profile_id = profile_id
        self.overlap_cases = set(overlap_cases)
        self.wait_case = wait_case
        self.lock = threading.Lock()
        self.login_sessions: list[str] = []
        self.prepare_sessions: list[str] = []
        self.finish_calls: list[tuple[str, str]] = []
        self.delete_calls: list[str] = []
        self.case_sessions: dict[str, str] = {}
        self.case_first_seen: dict[str, int] = {}
        self.started_cases: list[str] = []
        self.active = 0
        self.max_active = 0
        self.overlap_barrier = threading.Barrier(
            max(1, len(self.overlap_cases)), timeout=5
        )
        self.overlap_done = threading.Event()
        self._counter = 0

    def probe(self) -> None:
        return None

    def prepare_execution(
        self,
        *,
        run_id: str,
        session: str,
        environment,
        timeout_ms: int,
    ) -> dict:
        with self.lock:
            self.prepare_sessions.append(session)
        return {"profile_id": self.profile_id, "created_profile": True}

    def login(self, environment, *, session: str, timeout_ms: int):
        with self.lock:
            self.login_sessions.append(session)
        return {
            "token": "ui-token-parallel",
            "menu_url": "/dashboard",
            "menu_token": "menu-token-parallel",
        }

    def finish_session(self, *, session: str, profile_id: str) -> None:
        with self.lock:
            self.finish_calls.append((session, profile_id))

    def delete_profile(self, profile_id: str) -> None:
        with self.lock:
            self.delete_calls.append(profile_id)

    def execute(self, action, context):
        with self.lock:
            if context.case_id not in self.case_first_seen:
                self._counter += 1
                self.case_first_seen[context.case_id] = self._counter
                self.started_cases.append(context.case_id)
            self.case_sessions.setdefault(context.case_id, context.session)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if action.get("type") == "goto":
                if context.case_id in self.overlap_cases:
                    self.overlap_barrier.wait()
                    self.overlap_done.set()
                elif context.case_id == self.wait_case:
                    self.overlap_done.wait(5)
                elif context.case_id == "TC-004":
                    time.sleep(0.05)
            if action.get("type") == "assertText":
                return {"ok": True, "actual": "创建成功"}
            if action.get("type") == "assertSelector":
                return {"ok": True, "matched": 1}
            return {"ok": True}
        finally:
            with self.lock:
                self.active -= 1


class TcParallelExecutionTests(unittest.TestCase):
    def test_parallel_safe_pool_shares_profile_and_restores_plan_order(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [
                {"id": "TC-001", "title": "串行造数用例"},
                {"id": "TC-002", "title": "安全页面断言一"},
                {"id": "TC-003", "title": "安全页面断言二"},
                {"id": "TC-004", "title": "安全页面断言三"},
            ]
            fixture = {
                "capability": f"POST {API_PATH}",
                "body": {"name": "{{objectKey}}", "code": "{{objectKey}}"},
            }
            actions = {
                "TC-001": {
                    "fixtures": [fixture],
                    "browser": [{"type": "assertText", "text": "创建成功"}],
                },
                "TC-002": {"browser": safe_browser_actions()},
                "TC-003": {"browser": safe_browser_actions()},
                "TC-004": {"browser": safe_browser_actions()},
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            api = FakeApi()
            db = FakeDb()
            adapter = _RecordingAdapter()
            with mock.patch.object(
                tc_runner,
                "compute_tc_resource_budget",
                return_value=fixed_budget(5),
            ):
                result = tc_runner.execute_tc_plan(
                    run_dir,
                    manifest,
                    plan,
                    make_capabilities(),
                    environment,
                    browser_adapter=adapter,
                    timeout_seconds=30,
                    api_request_fn=api.request,
                    db_query_runner=db.query,
                )
            self.assertEqual(result["status"], "COMPLETED", result["message"])
            data = result["data"]
            self.assertEqual(data["session"], f"rv6-{RUN_ID}")
            self.assertEqual(data["passed"], 4)
            self.assertEqual(
                [item["id"] for item in data["cases"]],
                ["TC-001", "TC-002", "TC-003", "TC-004"],
            )
            self.assertEqual(adapter.max_active >= 2, True)
            main_session = f"rv6-{RUN_ID}"
            expected_sessions = [
                main_session,
                f"{main_session}-w02",
                f"{main_session}-w03",
                f"{main_session}-w04",
            ]
            self.assertEqual(adapter.prepare_sessions, [main_session])
            self.assertEqual(adapter.login_sessions, [main_session])
            self.assertEqual(api.login_calls, 0)
            self.assertEqual(
                adapter.finish_calls,
                [(session, adapter.profile_id) for session in expected_sessions],
            )
            self.assertEqual(adapter.delete_calls, [adapter.profile_id])
            self.assertEqual(adapter.case_sessions["TC-001"], main_session)
            self.assertIn(adapter.case_sessions["TC-002"], expected_sessions[1:])
            self.assertIn(adapter.case_sessions["TC-003"], expected_sessions[1:])
            self.assertNotEqual(
                adapter.case_sessions["TC-002"],
                adapter.case_sessions["TC-003"],
            )
            self.assertIn(adapter.case_sessions["TC-004"], expected_sessions[1:])
            workers_log = json.loads(
                (run_dir / "logs" / "tc-workers.json").read_text(encoding="utf-8")
            )
            self.assertEqual(workers_log["effectiveWorkerCount"], 4)
            self.assertEqual(workers_log["mode"], "parallel")
            self.assertEqual(workers_log["safeCaseCount"], 3)
            self.assertEqual(workers_log["serialCaseCount"], 1)
            self.assertEqual(workers_log["resourceBudget"]["workerLimit"], 5)
            self.assertEqual(
                [item["session"] for item in workers_log["workers"]],
                expected_sessions,
            )
            log_cases = {item["id"]: item for item in workers_log["cases"]}
            self.assertEqual(log_cases["TC-001"]["lane"], "serial")
            self.assertIn("fixtures", log_cases["TC-001"]["reasons"])
            self.assertEqual(log_cases["TC-001"]["workerId"], "w01")
            self.assertEqual(log_cases["TC-002"]["lane"], "safe")
            self.assertEqual(log_cases["TC-002"]["status"], "passed")
            self.assertNotEqual(log_cases["TC-002"]["workerId"], "w01")
            self.assertEqual(workers_log["caseStatusCounts"], {"passed": 4})
            persisted = json.dumps(result, ensure_ascii=False)
            self.assertNotIn("ui-token-parallel", persisted)
            self.assertNotIn("menu-token-parallel", persisted)

    def test_worker_browser_unavailable_stops_dispatch_and_marks_not_run(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [
                {"id": f"TC-{index:03d}", "title": f"安全断言{index}"}
                for index in range(1, 5)
            ]
            actions = {
                case["id"]: {"browser": safe_browser_actions()} for case in cases
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )

            class FailOneAdapter(_RecordingAdapter):
                def __init__(self) -> None:
                    super().__init__(
                        profile_id="profile-stop",
                        overlap_cases=("TC-001", "TC-002"),
                        wait_case="",
                    )
                    self.failure_raised = threading.Event()
                    self.executed_cases: list[str] = []

                def execute(self, action, context):
                    with self.lock:
                        self.executed_cases.append(context.case_id)
                    if action.get("type") == "goto":
                        if context.case_id == "TC-001":
                            self.overlap_barrier.wait()
                            self.failure_raised.set()
                            raise tc_runner.BrowserUnavailableError(
                                "BROWSER_UNAVAILABLE: injected worker failure"
                            )
                        if context.case_id == "TC-002":
                            self.overlap_barrier.wait()
                            self.failure_raised.wait(2)
                            time.sleep(0.3)
                    if action.get("type") == "assertText":
                        return {"ok": True, "actual": "创建成功"}
                    if action.get("type") == "assertSelector":
                        return {"ok": True, "matched": 1}
                    return {"ok": True}

            adapter = FailOneAdapter()
            with mock.patch.object(
                tc_runner,
                "compute_tc_resource_budget",
                return_value=fixed_budget(2),
            ):
                result = tc_runner.execute_tc_plan(
                    run_dir,
                    manifest,
                    plan,
                    make_capabilities(),
                    environment,
                    browser_adapter=adapter,
                    timeout_seconds=30,
                    max_workers=2,
                )
            self.assertEqual(result["status"], "PARTIAL")
            self.assertIn("BROWSER_UNAVAILABLE", result["message"])
            self.assertEqual(result["progress"], {"completed": 1, "total": 4})
            data = result["data"]
            self.assertEqual(data["passed"], 1)
            self.assertEqual(data["notRun"], 3)
            self.assertEqual(
                [(item["id"], item["status"]) for item in data["cases"]],
                [
                    ("TC-001", "not_run"),
                    ("TC-002", "passed"),
                    ("TC-003", "not_run"),
                    ("TC-004", "not_run"),
                ],
            )
            self.assertEqual(set(adapter.executed_cases), {"TC-001", "TC-002"})
            self.assertEqual(adapter.delete_calls, ["profile-stop"])
            self.assertEqual(
                [call[0] for call in adapter.finish_calls],
                [f"rv6-{RUN_ID}", f"rv6-{RUN_ID}-w02"],
            )
            workers_log = json.loads(
                (run_dir / "logs" / "tc-workers.json").read_text(encoding="utf-8")
            )
            log_cases = {item["id"]: item for item in workers_log["cases"]}
            self.assertEqual(log_cases["TC-001"]["status"], "not_run")
            self.assertIsNotNone(log_cases["TC-001"]["workerId"])
            self.assertEqual(log_cases["TC-002"]["status"], "passed")
            self.assertEqual(log_cases["TC-003"]["status"], "not_run")
            self.assertIsNone(log_cases["TC-003"]["workerId"])
            self.assertEqual(log_cases["TC-004"]["status"], "not_run")
            self.assertIsNone(log_cases["TC-004"]["workerId"])
            self.assertEqual(
                workers_log["caseStatusCounts"],
                {"not_run": 3, "passed": 1},
            )

    def test_max_workers_one_preserves_plan_order(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [
                {"id": "TC-001", "title": "安全一"},
                {"id": "TC-002", "title": "串行造数"},
                {"id": "TC-003", "title": "安全二"},
            ]
            fixture = {
                "capability": f"POST {API_PATH}",
                "body": {"name": "{{objectKey}}", "code": "{{objectKey}}"},
            }
            actions = {
                "TC-001": {"browser": safe_browser_actions()},
                "TC-002": {
                    "fixtures": [fixture],
                    "browser": [{"type": "assertText", "text": "创建成功"}],
                },
                "TC-003": {"browser": safe_browser_actions()},
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            api = FakeApi()
            db = FakeDb()
            adapter = _RecordingAdapter(
                overlap_cases=(),
                wait_case="",
            )
            adapter.overlap_barrier = threading.Barrier(1)
            with mock.patch.object(
                tc_runner,
                "compute_tc_resource_budget",
                return_value=fixed_budget(5),
            ):
                result = tc_runner.execute_tc_plan(
                    run_dir,
                    manifest,
                    plan,
                    make_capabilities(),
                    environment,
                    browser_adapter=adapter,
                    timeout_seconds=30,
                    max_workers=1,
                    ui_login_fn=api.login,
                    api_request_fn=api.request,
                    db_query_runner=db.query,
                )
            self.assertEqual(result["status"], "COMPLETED", result["message"])
            self.assertEqual(
                adapter.started_cases,
                ["TC-001", "TC-002", "TC-003"],
            )
            self.assertEqual(adapter.finish_calls, [(f"rv6-{RUN_ID}", adapter.profile_id)])
            self.assertEqual(adapter.delete_calls, [adapter.profile_id])
            workers_log = json.loads(
                (run_dir / "logs" / "tc-workers.json").read_text(encoding="utf-8")
            )
            self.assertEqual(workers_log["effectiveWorkerCount"], 1)
            self.assertEqual(workers_log["mode"], "serial")
            self.assertEqual(workers_log["requestedWorkerCap"], 1)
            self.assertEqual(len(workers_log["workers"]), 1)
            self.assertTrue(
                all(item["workerId"] == "w01" for item in workers_log["cases"])
            )

    def test_parallel_ego_lifecycle_uses_main_and_extra_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [
                {"id": "TC-001", "title": "安全断言一"},
                {"id": "TC-002", "title": "安全断言二"},
            ]
            actions = {
                case["id"]: {"browser": [{"type": "assertText", "text": "创建成功"}]}
                for case in cases
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            runtime = FakeEgoRuntime()
            with mock.patch.object(
                tc_runner,
                "compute_tc_resource_budget",
                return_value=fixed_budget(2),
            ), patch_ego_runtime(runtime):
                result = tc_runner.execute_tc_plan(
                    run_dir,
                    manifest,
                    plan,
                    make_capabilities(),
                    environment,
                    browser_command=make_fake_ego_command(root),
                    timeout_seconds=30,
                )
            self.assertEqual(result["status"], "COMPLETED", result["message"])
            self.assertEqual(result["data"]["passed"], 2)
            main_session = f"rv6-{RUN_ID}"
            self.assertEqual(
                runtime.finished,
                [main_session, f"{main_session}-w02"],
            )
            self.assertEqual(runtime.login_calls, 1)
            self.assertEqual(len(runtime.created), 1)
            self.assertEqual(runtime.deleted, runtime.created)
            self.assertEqual(runtime.profiles, [])
            self.assertEqual(runtime.events[:3], ["probe", "profile-create", "login"])
            self.assertEqual(runtime.events[-2:], ["session-finish", "profile-delete"])


class ExecuteTcWorkersCliTests(unittest.TestCase):
    def test_execute_tc_passes_workers_cap_and_reports_workers_log(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            from test_review_runner_execution import RunnerExtensionCommandTests

            helper = RunnerExtensionCommandTests()
            run_dir, config_path, manifest, digest = helper._plan_run(root)
            stored = json.loads(
                (run_dir / "api-capabilities.json").read_text(encoding="utf-8")
            )
            workers_log = {
                "runId": RUN_ID,
                "effectiveWorkerCount": 3,
                "mode": "parallel",
                "cases": [],
            }
            log_path = run_dir / "logs" / "tc-workers.json"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(
                json.dumps(workers_log, ensure_ascii=False),
                encoding="utf-8",
            )
            completed = {
                "status": "COMPLETED",
                "message": "",
                "progress": {"completed": 1, "total": 1},
                "finishedAt": "2026-12-22 16:40",
                "data": {
                    "totalCases": 1,
                    "passed": 1,
                    "failed": 0,
                    "blocked": 0,
                    "notRun": 0,
                },
            }
            with mock.patch.object(
                runner,
                "load_tc_environment",
                return_value=object(),
            ), mock.patch.object(
                runner,
                "discover_api_capabilities",
                return_value=stored,
            ), mock.patch.object(
                runner,
                "execute_tc_plan",
                return_value=completed,
            ) as execute_mock:
                result = runner.cmd_execute_tc(
                    Namespace(
                        run=str(run_dir),
                        config=str(config_path),
                        timeout=None,
                        workers=3,
                    )
                )
            self.assertTrue(result["ok"])
            self.assertEqual(execute_mock.call_args.kwargs["max_workers"], 3)
            self.assertEqual(result["workers"]["effectiveWorkerCount"], 3)

    def test_execute_tc_rejects_invalid_workers_cap(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            from test_review_runner_execution import RunnerExtensionCommandTests

            helper = RunnerExtensionCommandTests()
            run_dir, config_path, _manifest, _digest = helper._plan_run(root)
            with mock.patch.object(runner, "execute_tc_plan") as execute_mock:
                result = runner.cmd_execute_tc(
                    Namespace(
                        run=str(run_dir),
                        config=str(config_path),
                        timeout=None,
                        workers=0,
                    )
                )
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("TC_WORKERS_INVALID", result["message"])
            execute_mock.assert_not_called()

    def test_cli_parses_workers_flag(self) -> None:
        args = tc_runner.build_parser().parse_args(
            ["run", "--run", "run-dir", "--workers", "2"]
        )
        self.assertEqual(args.workers, 2)
        args = tc_runner.build_parser().parse_args(["run", "--run", "run-dir"])
        self.assertIsNone(args.workers)


if __name__ == "__main__":
    unittest.main()
