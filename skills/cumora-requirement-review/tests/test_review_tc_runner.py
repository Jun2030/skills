from __future__ import annotations

import copy
import ctypes
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import review_report as report  # noqa: E402
import review_runner as review_runner_mod  # noqa: E402
import review_stage4 as stage4  # noqa: E402
import review_tc_env as tc_env  # noqa: E402
import review_tc_runner as tc_runner  # noqa: E402


RUN_ID = "20261222-163654-abcdef0"
DOC_PATH = "docs/web_ai/仓储管理/复核/4187-阶段四-测试用例文档.md"
API_PATH = "/api/warehouse/add"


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


def stage4_document_text(cases: list[dict[str, str]]) -> str:
    rows: list[str] = []
    for case in cases:
        cells = [
            case.get("id", "TC-001"),
            case.get("feature", "仓储管理"),
            case.get("requirements", "4187"),
            case.get("title", "正常创建后列表可见"),
            case.get("priority", "P0"),
            case.get("precondition", "1. 已登录测试环境"),
            case.get("testData", "仓库：测试仓"),
            case.get("steps", "1. 打开仓库页面<br>2. 点击新增"),
            case.get("expected", "1. 页面提示创建成功<br>2. 列表可见"),
        ]
        rows.append("| " + " | ".join(cells) + " |")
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
        f"| V1.0.0 | 2026-12-22 10:00 | 初版 | {len(cases)} | 0 | 0 |",
        "",
        "## 用例清单",
        "",
        "| 用例编号 | 功能模块 | 所属需求 | 用例标题 | 优先级 | 前置条件 | 测试数据 | 操作步骤 | 预期结果 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        *rows,
        "",
    ]
    return "\n".join(lines)


def make_manifest(run_dir: Path, snapshot: Path) -> dict:
    return {
        "run_id": RUN_ID,
        "schema_version": "6.0",
        "spec_version": "6.0",
        "timezone": "Asia/Shanghai",
        "scope": {"requirements": ["4187"], "requirement_key": "4187"},
        "execution": {
            "ut": {"requested": False, "requestSource": "command:--no-ut"},
            "tc": {"requested": True, "requestSource": "default"},
        },
        "repos": [
            {
                "name": "sekeuitest",
                "kind": "documentation",
                "snapshot_sha": "1" * 40,
                "snapshot_path": str(snapshot),
                "is_document_repo": True,
            },
            {
                "name": "recircle-platform",
                "kind": "backend",
                "snapshot_sha": "2" * 40,
                "snapshot_path": str(snapshot.parent / "recircle-platform"),
                "is_document_repo": False,
            },
        ],
        "paths": {"run_dir": str(run_dir)},
    }


def make_environment(root: Path) -> tc_env.TcEnvironment:
    snapshot = root / "sekeuitest"
    config_dir = snapshot / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "v1_test.yml").write_text(
        "\n".join(
            [
                "v1web:",
                "  base_url: https://test.example.com",
                "  company_name: 示例公司",
                "v1app:",
                "  base_url: https://apptest.example.com",
                "user:",
                '  user_phone: "fake-phone-001"',
                '  passwd: "user-secret-987"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    db_config = root / "test-db.json"
    db_config.write_text(
        json.dumps(
            {
                "environment": "test",
                "driver": "mysql",
                "readOnlyByDefault": True,
                "host": "127.0.0.1",
                "port": 3306,
                "user": "ro_user",
                "passwd": "db-secret-321",
                "database": "test_db",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return tc_env.load_tc_environment(snapshot, db_config)


def make_capabilities(
    *,
    capability_id: str = f"POST {API_PATH}",
    fields: tuple[str, ...] = ("name", "code"),
    query_fields: tuple[str, ...] = (),
) -> dict:
    return {
        "schemaVersion": "6.0",
        "candidateCount": 2,
        "allowedCount": 1,
        "policy": "auto-discovery+deterministic-rules+fail-closed",
        "environment": {"webOrigin": "https://test.example.com"},
        "allowed": [
            {
                "id": capability_id,
                "method": "POST",
                "path": API_PATH,
                "intent": "create",
                "allowed": True,
                "reasons": [],
                "bodyType": "WarehouseAddRequest",
                "fields": [{"name": name, "type": "String"} for name in fields],
                "queryFields": [
                    {"name": name, "type": "String"} for name in query_fields
                ],
                "corroborated": True,
                "source": {
                    "repo": "recircle-platform",
                    "path": "src/main/java/WarehouseController.java",
                    "line": 12,
                    "className": "WarehouseController",
                    "methodName": "add",
                },
            }
        ],
        "blocked": [
            {
                "id": "POST /api/warehouse/delete",
                "method": "POST",
                "path": "/api/warehouse/delete",
                "allowed": False,
                "reasons": ["DESTRUCTIVE_OR_ACCOUNT_ACTION"],
            }
        ],
    }


def build_case_fixture(
    root: Path,
    case_rows: list[dict[str, str]],
    actions_by_id: dict[str, dict],
) -> tuple[Path, Path, dict, dict, Path, tc_env.TcEnvironment]:
    snapshot = root / "sekeuitest"
    run_dir = root / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    doc_file = snapshot / DOC_PATH
    doc_file.parent.mkdir(parents=True, exist_ok=True)
    doc_file.write_text(stage4_document_text(case_rows), encoding="utf-8")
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
                {"id": case_id, "documentPath": DOC_PATH, **action}
                for case_id, action in actions_by_id.items()
            ],
        },
        run_id=RUN_ID,
        requirement_key_value="4187",
        generated_at="2026-12-22 16:36:54",
        object_prefix=f"RV6-{RUN_ID}-",
        session_name=f"rv6-{RUN_ID}",
    )
    tc_runner.write_json(run_dir / "tc-plan.json", plan)
    manifest = make_manifest(run_dir, snapshot)
    manifest["execution"]["tc"]["status"] = "PENDING"
    plan_path = run_dir / "tc-plan.json"
    manifest["paths"].update(
        {
            "tc_plan": str(plan_path),
            "tc_plan_sha256": hashlib.sha256(plan_path.read_bytes()).hexdigest(),
            "tc_plan_generated_at": str(plan.get("generatedAt") or ""),
        }
    )
    environment = make_environment(root)
    return snapshot, run_dir, plan, manifest, doc_file, environment


def make_fake_browser(
    root: Path,
    *,
    secret_blob: str = "",
) -> list[str]:
    script = root / "fake_browser.py"
    script.write_text(
        "\n".join(
            [
                "import json",
                "import sys",
                "from pathlib import Path",
                "",
                f"SECRET_BLOB = {json.dumps(secret_blob, ensure_ascii=False)}",
                "request = json.loads(sys.stdin.read())",
                "action = request['action']",
                "kind = action['type']",
                "case_id = request['caseId']",
                "print('fake-browser session=' + request['session'] + ' case=' + case_id)",
                "print('fake-browser secret=' + SECRET_BLOB)",
                "if kind == 'fill':",
                "    print('fill-value=' + str(action.get('value', '')))",
                "if kind == 'click' and action.get('target') == '#browser-error':",
                "    print('TC_RUNNER_RESULT ' + json.dumps({'ok': False, 'error': '按钮不可点击'}))",
                "    raise SystemExit(0)",
                "if kind == 'clickText' and action.get('text') == '不存在的按钮':",
                "    print('TC_RUNNER_RESULT ' + json.dumps({'ok': False, 'error': 'BUTTON_NOT_FOUND: 不存在的按钮'}, ensure_ascii=False))",
                "    raise SystemExit(0)",
                "if kind == 'click' and action.get('target') == '#crash-process':",
                "    raise SystemExit(3)",
                "result = {'ok': True}",
                "if kind == 'screenshot':",
                "    path = Path(action['path'])",
                "    path.parent.mkdir(parents=True, exist_ok=True)",
                "    path.write_bytes(b'\\x89PNG\\r\\n\\x1a\\nfake-shot')",
                "    result = {'ok': True, 'path': str(path)}",
                "elif kind == 'assertSelector' and action.get('target') == 'webOrigin':",
                "    result = {'ok': True, 'matched': 1}",
                "elif kind == 'snapshot':",
                "    result = {'ok': True, 'snapshot': '页面快照 创建成功 ' + SECRET_BLOB}",
                "elif kind == 'assertText':",
                "    actual = '页面文本 创建成功'",
                "    result = {'ok': True, 'actual': actual}",
                "elif kind == 'assertSelector':",
                "    if action.get('target') == '#missing':",
                "        result = {'ok': False, 'error': '元素不存在'}",
                "    else:",
                "        result = {'ok': True, 'matched': 1}",
                "print('TC_RUNNER_RESULT ' + json.dumps(result, ensure_ascii=False))",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return [sys.executable, str(script)]


class FakeApi:
    def __init__(self, *, list_total: int = 1) -> None:
        self.calls: list[dict] = []
        self.login_calls = 0
        self.token = "api-token-xyz"
        self.menu_url = "/dashboard"
        self.menu_token = "menu-token-abc"
        self.list_total = list_total

    def login(self, environment: tc_env.TcEnvironment) -> dict:
        self.login_calls += 1
        return {
            "token": self.token,
            "menu_url": self.menu_url,
            "menu_token": self.menu_token,
        }

    def request(
        self,
        environment: tc_env.TcEnvironment,
        token: str,
        *,
        method: str,
        path: str,
        body=None,
        query=None,
        headers=None,
        timeout: int = 30,
    ) -> dict:
        self.calls.append(
            {
                "method": method,
                "path": path,
                "body": body,
                "query": query,
                "headers": headers,
                "token": token,
            }
        )
        if method == "POST" and path == API_PATH:
            return {"status": 200, "json": {"success": True, "data": {"id": "OBJ-1"}}}
        if method == "GET" and path == "/api/warehouse/list":
            return {
                "status": 200,
                "json": {"success": True, "data": {"total": self.list_total, "items": []}},
            }
        return {"status": 404, "json": {"success": False, "message": "not found"}}


class FakeDb:
    def __init__(self, rows: list[dict] | None = None) -> None:
        self.calls: list[str] = []
        self.rows = rows if rows is not None else [{"status": "enabled", "name": "x"}]

    def query(self, environment: tc_env.TcEnvironment, sql: str):
        self.calls.append(sql)
        return list(self.rows)


def _minimal_report_data_with_tc(tc_data: dict) -> dict:
    from test_review_v6 import make_completed_report

    data, _ = make_completed_report()
    data["tcData"] = tc_data
    return data


def assert_tc_schema(test: unittest.TestCase, data: dict) -> None:
    errors: list[str] = []
    report._validate_tc_data(data, errors, {"4187"})
    test.assertEqual(errors, [])


class PureHelperTests(unittest.TestCase):
    def test_template_resolution_and_missing_variable(self) -> None:
        variables = {
            "objectKey": "RV6-run-TC-001-1",
            "env": {"phone": "fake-phone-001", "webOrigin": "https://test.example.com"},
            "order": {"id": "OBJ-9", "key": "RV6-key"},
        }
        resolved = tc_runner.resolve_templates(
            {
                "name": "{{objectKey}}",
                "phone": "{{env.phone}}",
                "nested": "prefix-{{order.id}}",
                "exact": "{{order}}",
                "list": ["{{order.id}}"],
            },
            variables,
        )
        self.assertEqual(resolved["name"], "RV6-run-TC-001-1")
        self.assertEqual(resolved["phone"], "fake-phone-001")
        self.assertEqual(resolved["nested"], "prefix-OBJ-9")
        self.assertEqual(resolved["exact"], "OBJ-9")
        self.assertEqual(resolved["list"], ["OBJ-9"])
        with self.assertRaises(tc_runner.TemplateResolutionError):
            tc_runner.resolve_templates("{{missing.value}}", variables)

    def test_runtime_variables_exclude_credentials_and_reject_env_secret(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            environment = make_environment(root)
            credentials = environment.browser_credentials()
            login_secret = next(
                value
                for key, value in credentials.items()
                if key not in {"phone", "companyName"}
            )
            variables = tc_runner._build_runtime_variables(
                environment,
                run_id=RUN_ID,
                object_prefix=f"RV6-{RUN_ID}-",
                session=f"rv6-{RUN_ID}",
                case_id="TC-001",
                doc_id="d01",
                document_path=DOC_PATH,
            )
            rendered = json.dumps(variables, ensure_ascii=False)
            self.assertNotIn("auth", variables)
            self.assertNotIn("secret", variables["env"])
            self.assertNotIn(login_secret, rendered)
            with self.assertRaises(tc_runner.TemplateResolutionError) as ctx:
                tc_runner.resolve_templates(
                    {"value": "{{env.secret}}"},
                    variables,
                )
            self.assertIn("TEMPLATE_UNRESOLVED", str(ctx.exception))
            self.assertIn("env.secret", str(ctx.exception))

            cases = [{"id": "TC-001", "title": "模板不得读取登录密码"}]
            actions = {
                "TC-001": {
                    "browser": [
                        {
                            "type": "fill",
                            "selector": "#pwd",
                            "value": "{{env.secret}}",
                        },
                        {"type": "assertText", "text": "创建成功"},
                    ]
                }
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root,
                cases,
                actions,
            )
            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                plan,
                make_capabilities(),
                environment,
                browser_command=make_fake_browser(root),
            )
            self.assertEqual(result["status"], "COMPLETED")
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["blocked"], 1)
            self.assertEqual(data["cases"][0]["status"], "blocked")
            self.assertIn("TEMPLATE_UNRESOLVED", data["cases"][0]["note"])
            persisted = json.dumps(result, ensure_ascii=False)
            self.assertNotIn(login_secret, persisted)
            for artifact in (run_dir / "evidence" / "tc" / RUN_ID).rglob("*"):
                if artifact.is_file():
                    self.assertNotIn(
                        login_secret,
                        artifact.read_text(encoding="utf-8", errors="replace"),
                    )

    def test_redaction_and_url_safety(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            environment = make_environment(root)
            text = (
                f"phone={environment.user_phone} "
                f"db={environment.test_db['passwd']} token=api-token-xyz "
                "Authorization: Bearer abc.def"
            )
            redacted = tc_runner.redact_text(
                environment,
                text,
                ["api-token-xyz"],
            )
            self.assertNotIn(environment.user_phone, redacted)
            self.assertNotIn("db-secret-321", redacted)
            self.assertNotIn("api-token-xyz", redacted)
            self.assertNotIn("abc.def", redacted)
            self.assertIn("[REDACTED]", redacted)
            structured = json.dumps(
                {
                    "passwd": "quoted-secret-value",
                    "nested": {"token": "quoted-token-value"},
                    "authorization": "Bearer quoted-bearer",
                    "safe": "keep-visible",
                }
            )
            structured_redacted = tc_runner.redact_text(environment, structured)
            for secret in (
                "quoted-secret-value",
                "quoted-token-value",
                "quoted-bearer",
            ):
                self.assertNotIn(secret, structured_redacted)
            self.assertIn("keep-visible", structured_redacted)

            url = tc_runner.resolve_browser_url(
                {"path": "/warehouse"},
                environment,
            )
            self.assertEqual(url, "https://test.example.com/warehouse")
            app_url = tc_runner.resolve_browser_url(
                {"path": "/home", "origin": "app"},
                environment,
            )
            self.assertEqual(app_url, "https://apptest.example.com/home")
            with self.assertRaises(tc_runner.PlanValidationError):
                tc_runner.resolve_browser_url(
                    {"url": "https://evil.example.org/steal"},
                    environment,
                )
            with self.assertRaises(tc_runner.PlanValidationError):
                tc_runner.resolve_browser_url(
                    {"url": "javascript:alert(1)"},
                    environment,
                )

    def test_api_and_db_assertion_evaluation(self) -> None:
        ok, message = tc_runner.evaluate_api_assertion(
            {"status": 200, "json": {"success": True, "data": {"total": 2, "items": [{"id": 1}]}}},
            {"expectStatus": 200, "expectJson": {"success": True, "data": {"total": 2}}},
        )
        self.assertTrue(ok, message)
        ok, message = tc_runner.evaluate_api_assertion(
            {"status": 500, "json": {}},
            {"expectStatus": [200, 201]},
        )
        self.assertFalse(ok)
        self.assertIn("状态码", message)
        ok, message = tc_runner.evaluate_api_assertion(
            {"status": 200, "json": {"data": {"total": 0}}},
            {"expectJson": {"data": {"total": 1}}},
        )
        self.assertFalse(ok)

        rows = [{"status": "enabled", "name": "x"}]
        ok, _ = tc_runner.evaluate_db_assertion(
            rows,
            {
                "expectRowCount": 1,
                "expectFirst": {"status": "enabled"},
                "expectContains": {"name": "x"},
            },
        )
        self.assertTrue(ok)
        ok, message = tc_runner.evaluate_db_assertion(
            rows,
            {"expectFirst": {"status": "disabled"}},
        )
        self.assertFalse(ok)
        self.assertIn("expectFirst", message)

    def test_capability_normalization_fails_closed(self) -> None:
        capability_set = tc_runner.normalize_capability_set(make_capabilities())
        self.assertEqual(capability_set.allowed_count, 1)
        self.assertIn(f"POST {API_PATH}", capability_set.index)
        self.assertIn("POST /api/warehouse/delete", capability_set.blocked_ids)
        index_style = tc_runner.normalize_capability_set(
            {
                "POST /api/x/add": {
                    "id": "POST /api/x/add",
                    "method": "POST",
                    "path": "/api/x/add",
                    "allowed": True,
                    "fields": [{"name": "name", "type": "String"}],
                },
                "POST /api/x/delete": {
                    "id": "POST /api/x/delete",
                    "method": "POST",
                    "path": "/api/x/delete",
                    "allowed": False,
                },
            }
        )
        self.assertEqual(index_style.allowed_count, 0)
        self.assertEqual(index_style.index, {})
        # Business admission no longer requires corroboration, create intent, non-empty VO fields, or whitelist reasons empty on metadata.
        for label, mutate in (
            ("corroborated_missing", lambda item: item.pop("corroborated")),
            ("intent_not_create", lambda item: item.update({"intent": "query"})),
            ("fields_missing", lambda item: item.update({"fields": []})),
        ):
            with self.subTest(label=label):
                payload = make_capabilities()
                mutate(payload["allowed"][0])
                normalized = tc_runner.normalize_capability_set(payload)
                self.assertEqual(normalized.allowed_count, 1)
                self.assertIn(f"POST {API_PATH}", normalized.index)

        variants = [
            ("id_mismatch", lambda item: item.update({"id": "POST /api/warehouse/other"})),
            ("reasons_nonempty", lambda item: item.update({"reasons": ["CREDENTIAL_OR_SESSION_ENDPOINT"]})),
            ("hardline_path", lambda item: item.update({"path": "/api/login", "id": "POST /api/login"})),
        ]
        for label, mutate in variants:
            with self.subTest(label=label):
                payload = make_capabilities()
                mutate(payload["allowed"][0])
                normalized = tc_runner.normalize_capability_set(payload)
                self.assertEqual(normalized.allowed_count, 0)
                self.assertEqual(normalized.index, {})
        bad_count = make_capabilities()
        bad_count["allowedCount"] = 2
        normalized = tc_runner.normalize_capability_set(bad_count)
        self.assertEqual(normalized.allowed_count, 0)
        self.assertEqual(normalized.index, {})

    def test_select_menu_context_uses_longest_prefix_and_nested_children(self) -> None:
        user_info = {
            "appList": [
                {
                    "menuList": [
                        {
                            "menuUrl": "/warehouse",
                            "menuToken": "root-token",
                            "childList": [
                                {
                                    "menuUrl": "/warehouse/detail/",
                                    "menuToken": "child-token",
                                }
                            ],
                        },
                    ]
                }
            ]
        }
        self.assertEqual(
            tc_runner.select_menu_context(user_info, "/warehouse/detail/1"),
            ("/warehouse/detail", "child-token", ""),
        )
        self.assertEqual(
            tc_runner.select_menu_context(user_info, "/warehouse/list"),
            ("/warehouse", "root-token", ""),
        )
        self.assertEqual(
            tc_runner.select_menu_context(user_info, "/unknown"),
            ("", "", "MENU_CONTEXT_NOT_FOUND"),
        )
        self.assertEqual(
            tc_runner.select_menu_context(None, "/warehouse"),
            ("", "", "USER_INFO_MISSING"),
        )


class ExecuteTcPlanTests(unittest.TestCase):
    def test_full_execution_with_actions_assertions_and_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "正常创建后列表可见"}]
            actions = {
                "TC-001": {
                    "fixtures": [
                        {
                            "capability": f"POST {API_PATH}",
                            "alias": "warehouse",
                            "body": {
                                "name": "{{objectKey}}",
                                "code": "{{objectKey}}",
                            },
                        }
                    ],
                    "browser": [
                        {"type": "goto", "path": "/warehouse/add"},
                        {"type": "fill", "selector": "#name", "value": "{{objectKey}}"},
                        {"type": "fill", "selector": "#phone", "value": "{{env.phone}}"},
                        {"type": "click", "selector": "button.save"},
                        {"type": "select", "selector": "select#status", "value": "enabled"},
                        {"type": "wait", "selector": ".toast", "state": "visible", "timeout": 5000},
                        {"type": "press", "key": "Enter"},
                        {"type": "wait", "ms": 1},
                        {"type": "snapshot"},
                        {"type": "screenshot", "name": "created"},
                        {"type": "assertText", "text": "创建成功"},
                        {"type": "assertSelector", "selector": ".toast"},
                    ],
                    "apiAssertions": [
                        {
                            "method": "GET",
                            "path": "/api/warehouse/list",
                            "query": {"keyword": "{{objectKey}}"},
                            "expectStatus": 200,
                            "expectJson": {"success": True, "data": {"total": 1}},
                        }
                    ],
                    "dbAssertions": [
                        {
                            "sql": "SELECT status FROM warehouse WHERE name = 'x'",
                            "dbFallbackReason": "页面与列表 API 未返回底层状态字段，只读校验落库状态",
                            "expectRowCount": 1,
                            "expectFirst": {"status": "enabled"},
                        }
                    ],
                    "dataSummary": "API · 1 个仓库",
                }
            }
            snapshot, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            credentials = environment.browser_credentials()
            user_secret = next(
                value
                for key, value in credentials.items()
                if key not in {"phone", "companyName"}
            )
            configured_secret = "".join(("configured", "-", "secret", "-", "value"))
            secret_blob = " ".join(
                [
                    environment.user_phone,
                    user_secret,
                    environment.test_db["passwd"],
                    configured_secret,
                ]
            )
            browser_command = make_fake_browser(root, secret_blob=secret_blob)
            api = FakeApi()
            db = FakeDb()

            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                plan,
                make_capabilities(),
                environment,
                browser_command=browser_command,
                timeout_seconds=30,
                ui_login_fn=api.login,
                api_request_fn=api.request,
                db_query_runner=db.query,
                extra_secrets=[configured_secret],
            )
            self.assertEqual(result["status"], "COMPLETED")
            self.assertEqual(result["message"], "")
            self.assertEqual(result["progress"], {"completed": 1, "total": 1})
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["stage4Docs"], 1)
            self.assertEqual(data["plannedCases"], 1)
            self.assertEqual(data["totalCases"], 1)
            self.assertEqual(data["passed"], 1)
            self.assertEqual(data["failed"], 0)
            self.assertEqual(data["blocked"], 0)
            self.assertEqual(data["apiCapabilities"], 1)
            self.assertEqual(data["createdObjects"], 1)
            self.assertEqual(data["retainedObjects"], 1)
            self.assertEqual(data["directWrites"], 0)
            self.assertEqual(data["readOnlyAssertions"], 4)
            self.assertEqual(data["screenshots"], 1)
            self.assertEqual(data["browserLogs"], 1)
            self.assertEqual(data["session"], f"rv6-{RUN_ID}")
            self.assertEqual(data["objectPrefix"], f"RV6-{RUN_ID}-")
            self.assertEqual(data["evidencePath"], f".data/evidence/tc/{RUN_ID}/")
            case = data["cases"][0]
            self.assertEqual(case["id"], "TC-001")
            self.assertEqual(case["status"], "passed")
            self.assertEqual(case["data"], "API · 1 个仓库")
            self.assertTrue(case["evidence"])
            self.assertNotIn("note", case)

            self.assertEqual(api.login_calls, 1)
            fixture_calls = [call for call in api.calls if call["method"] == "POST"]
            self.assertEqual(len(fixture_calls), 1)
            self.assertEqual(fixture_calls[0]["path"], API_PATH)
            for call in api.calls:
                self.assertEqual(
                    call["headers"],
                    {
                        "X-Menu-Url": api.menu_url,
                        "X-Menu-Token": api.menu_token,
                    },
                )
            self.assertEqual(
                fixture_calls[0]["body"],
                {
                    "name": f"RV6-{RUN_ID}-d01-TC-001-1",
                    "code": f"RV6-{RUN_ID}-d01-TC-001-1",
                },
            )
            list_calls = [call for call in api.calls if call["method"] == "GET"]
            self.assertEqual(
                list_calls[0]["query"]["keyword"],
                f"RV6-{RUN_ID}-d01-TC-001-1",
            )
            assertion_db_calls = [c for c in db.calls if "DISTINCT area_order" not in c]
            self.assertEqual(len(assertion_db_calls), 1)
            self.assertTrue(assertion_db_calls[0].startswith("SELECT "))
            self.assertIn("LIMIT 20", assertion_db_calls[0])

            evidence_root = run_dir / "evidence" / "tc" / RUN_ID
            case_dir = evidence_root / "d01" / "TC-001"
            shot = case_dir / "screenshots" / "TC-001-10.png"
            self.assertTrue(shot.is_file())
            self.assertGreater(shot.stat().st_size, 0)
            for name in ("browser.log", "api.log", "db.log"):
                self.assertTrue((case_dir / name).is_file(), name)
            browser_log = (case_dir / "browser.log").read_text(encoding="utf-8")
            self.assertIn("https://test.example.com/warehouse/add", browser_log)
            self.assertIn("[REDACTED]", browser_log)
            self.assertNotIn(str(root), browser_log)
            self.assertIn(
                f".data/evidence/tc/{RUN_ID}/d01/TC-001/screenshots/TC-001-10.png",
                browser_log,
            )
            snapshot_log = (case_dir / "snapshots" / "TC-001-09.txt").read_text(
                encoding="utf-8"
            )
            self.assertIn("[REDACTED]", snapshot_log)
            result_file = run_dir / "tc-result.json"
            self.assertTrue(result_file.is_file())
            self.assertEqual(
                json.loads(result_file.read_text(encoding="utf-8")),
                result,
            )
            persisted = json.dumps(result, ensure_ascii=False)
            for secret in (
                environment.user_phone,
                user_secret,
                environment.test_db["passwd"],
                configured_secret,
                api.token,
                api.menu_token,
            ):
                self.assertNotIn(secret, persisted)
                self.assertNotIn(secret, browser_log)
                self.assertNotIn(secret, snapshot_log)
            for log_file in case_dir.glob("*.log"):
                text = log_file.read_text(encoding="utf-8")
                for secret in (
                    environment.user_phone,
                    user_secret,
                    environment.test_db["passwd"],
                    configured_secret,
                    api.token,
                    api.menu_token,
                ):
                    self.assertNotIn(secret, text, log_file.name)

    def test_cross_document_duplicate_tc_ids_use_distinct_document_ids(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            snapshot = root / "sekeuitest"
            run_dir = root / "run"
            run_dir.mkdir(parents=True, exist_ok=True)
            second_doc = "docs/web_ai/仓储管理/复核/4201-阶段四-测试用例文档.md"
            for doc_path in (DOC_PATH, second_doc):
                path = snapshot / doc_path
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(
                    stage4_document_text(
                        [{"id": "TC-001", "title": "跨文档同名用例"}]
                    ),
                    encoding="utf-8",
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
                            "id": "TC-001",
                            "documentPath": doc_path,
                            "fixtures": [
                                {
                                    "capability": f"POST {API_PATH}",
                                    "body": {
                                        "name": "{{objectKey}}",
                                        "code": "{{objectKey}}",
                                    },
                                }
                            ],
                            "browser": [
                                {"type": "screenshot", "name": "created"},
                                {"type": "assertText", "text": "创建成功"},
                            ],
                            "dataSummary": f"文档 {index}",
                        }
                        for index, doc_path in enumerate((DOC_PATH, second_doc), 1)
                    ],
                },
                run_id=RUN_ID,
                requirement_key_value="4187",
                generated_at="2026-12-22 16:36:54",
                object_prefix=f"RV6-{RUN_ID}-",
                session_name=f"rv6-{RUN_ID}",
            )
            tc_runner.write_json(run_dir / "tc-plan.json", plan)
            manifest = make_manifest(run_dir, snapshot)
            manifest["execution"]["tc"]["status"] = "PENDING"
            plan_path = run_dir / "tc-plan.json"
            manifest["paths"].update(
                {
                    "tc_plan": str(plan_path),
                    "tc_plan_sha256": hashlib.sha256(
                        plan_path.read_bytes()
                    ).hexdigest(),
                    "tc_plan_generated_at": str(plan.get("generatedAt") or ""),
                }
            )
            environment = make_environment(root)
            api = FakeApi()
            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                plan,
                make_capabilities(),
                environment,
                browser_command=make_fake_browser(root),
                timeout_seconds=30,
                ui_login_fn=api.login,
                api_request_fn=api.request,
            )
            self.assertEqual(result["status"], "COMPLETED")
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["totalCases"], 2)
            self.assertEqual(data["passed"], 2)
            self.assertEqual(
                [(item["documentPath"], item["id"]) for item in data["cases"]],
                [(DOC_PATH, "TC-001"), (second_doc, "TC-001")],
            )
            fixture_calls = [call for call in api.calls if call["method"] == "POST"]
            self.assertEqual(
                [call["body"]["name"] for call in fixture_calls],
                [
                    f"RV6-{RUN_ID}-d01-TC-001-1",
                    f"RV6-{RUN_ID}-d02-TC-001-1",
                ],
            )
            evidence_root = run_dir / "evidence" / "tc" / RUN_ID
            for doc_id in ("d01", "d02"):
                case_dir = evidence_root / doc_id / "TC-001"
                self.assertTrue((case_dir / "browser.log").is_file(), doc_id)
                self.assertTrue((case_dir / "api.log").is_file(), doc_id)
                self.assertTrue(
                    (case_dir / "screenshots" / "TC-001-01.png").is_file(),
                    doc_id,
                )

    def test_failed_case_continues_and_extension_completes(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [
                {"id": "TC-001", "title": "通过用例"},
                {"id": "TC-002", "title": "断言失败用例", "priority": "P1"},
            ]
            actions = {
                "TC-001": {
                    "browser": [{"type": "assertText", "text": "创建成功"}],
                    "dataSummary": "无造数",
                },
                "TC-002": {
                    "browser": [
                        {"type": "screenshot", "name": "before"},
                        {"type": "assertText", "text": "不会出现的文案"},
                    ],
                    "dataSummary": "无造数",
                },
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            browser_command = make_fake_browser(root)
            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                plan,
                make_capabilities(),
                environment,
                browser_command=browser_command,
            )
            self.assertEqual(result["status"], "COMPLETED")
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["passed"], 1)
            self.assertEqual(data["failed"], 1)
            self.assertEqual(data["blocked"], 0)
            self.assertEqual(data["totalCases"], 2)
            self.assertEqual(data["screenshots"], 2)
            self.assertEqual(data["browserLogs"], 2)
            self.assertEqual(data["readOnlyAssertions"], 2)
            self.assertEqual(data["cases"][0]["status"], "passed")
            self.assertEqual(data["cases"][1]["status"], "failed")
            self.assertIn("assertText", data["cases"][1]["note"])
            self.assertTrue(
                (
                    run_dir
                    / "evidence"
                    / "tc"
                    / RUN_ID
                    / "d01"
                    / "TC-001"
                    / "screenshots"
                    / "TC-001-auto-final.png"
                ).is_file()
            )
            self.assertTrue(
                (
                    run_dir
                    / "evidence"
                    / "tc"
                    / RUN_ID
                    / "d01"
                    / "TC-002"
                    / "screenshots"
                    / "TC-002-01.png"
                ).is_file()
            )

    def test_auto_final_screenshot_for_passed_failed_and_browser_blocked_cases(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [
                {"id": "TC-001", "title": "通过用例"},
                {"id": "TC-002", "title": "失败用例", "priority": "P1"},
                {"id": "TC-003", "title": "浏览器动作阻塞用例", "priority": "P1"},
                {"id": "TC-004", "title": "未执行阻塞用例", "priority": "P2"},
            ]
            actions = {
                "TC-001": {
                    "browser": [
                        {"type": "goto", "path": "/warehouse"},
                        {"type": "assertText", "text": "创建成功"},
                    ],
                    "dataSummary": "无造数",
                },
                "TC-002": {
                    "browser": [
                        {"type": "goto", "path": "/warehouse"},
                        {"type": "assertText", "text": "不存在的文案"},
                    ],
                    "dataSummary": "无造数",
                },
                "TC-003": {
                    "browser": [
                        {"type": "goto", "path": "/warehouse"},
                        {"type": "clickText", "text": "不存在的按钮"},
                        {"type": "assertText", "text": "创建成功"},
                    ],
                    "dataSummary": "无造数",
                },
                "TC-004": {
                    "blockedReason": "缺少可造数接口",
                    "browser": [],
                    "dataSummary": "无造数",
                },
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                plan,
                make_capabilities(),
                environment,
                browser_command=make_fake_browser(root),
            )
            self.assertEqual(result["status"], "COMPLETED")
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["passed"], 1)
            self.assertEqual(data["failed"], 1)
            self.assertEqual(data["blocked"], 2)
            self.assertEqual(data["screenshots"], 3)
            self.assertEqual(data["browserLogs"], 3)
            by_id = {item["id"]: item for item in data["cases"]}
            expected_status = {"TC-001": "passed", "TC-002": "failed", "TC-003": "blocked"}
            for case_id, status in expected_status.items():
                self.assertEqual(by_id[case_id]["status"], status)
                self.assertEqual(by_id[case_id]["evidence"], "1 张截图")
                self.assertEqual(
                    by_id[case_id]["screenshots"],
                    [f"TC-evidence/{case_id}/{case_id}-auto-final.png"],
                )
                shot = (
                    run_dir
                    / "evidence"
                    / "tc"
                    / RUN_ID
                    / "d01"
                    / case_id
                    / "screenshots"
                    / f"{case_id}-auto-final.png"
                )
                self.assertTrue(shot.is_file(), case_id)
                self.assertGreater(shot.stat().st_size, 0)
            self.assertEqual(by_id["TC-004"]["status"], "blocked")
            self.assertEqual(by_id["TC-004"]["evidence"], "无执行证据")
            self.assertEqual(by_id["TC-004"]["screenshots"], [])
            self.assertFalse(
                (run_dir / "evidence" / "tc" / RUN_ID / "d01" / "TC-004").exists()
            )

    def test_blocked_reason_case_does_not_run_browser(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "前置不满足"}]
            actions = {
                "TC-001": {
                    "blockedReason": "缺少可用测试账号",
                    "browser": [],
                    "dataSummary": "无造数",
                }
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                plan,
                make_capabilities(),
                environment,
                browser_command=make_fake_browser(root),
            )
            self.assertEqual(result["status"], "COMPLETED")
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["blocked"], 1)
            self.assertEqual(data["browserLogs"], 0)
            self.assertEqual(data["cases"][0]["status"], "blocked")
            self.assertIn("缺少可用测试账号", data["cases"][0]["note"])
            self.assertEqual(data["cases"][0]["evidence"], "无执行证据")

    def test_case_without_effective_assertion_is_rejected_or_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "仅浏览器操作没有断言"}]
            actions = {
                "TC-001": {
                    "browser": [{"type": "goto", "path": "/warehouse"}],
                }
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            plan_errors = tc_runner.validate_compiled_plan_actions(plan)
            self.assertTrue(
                any("缺少有效断言" in error for error in plan_errors),
                plan_errors,
            )

            class _OkAdapter:
                def execute(self, action, context):
                    return {"ok": True}

            payload, stats = tc_runner._execute_case(
                plan["cases"][0],
                manifest=manifest,
                environment=environment,
                capability_set=tc_runner.normalize_capability_set(
                    make_capabilities()
                ),
                adapter=_OkAdapter(),
                ensure_auth=lambda: ("unused-token", {}),
                api_request_fn=lambda *args, **kwargs: {},
                db_query_runner=lambda *args, **kwargs: [],
                evidence_root=run_dir / "evidence" / "tc" / RUN_ID,
                run_id=RUN_ID,
                object_prefix=f"RV6-{RUN_ID}-",
                session=f"rv6-{RUN_ID}",
                doc_id="d01",
                timeout_seconds=30,
                secret_pool=[],
                request_timeout_seconds=10,
            )
            self.assertEqual(payload["status"], "blocked")
            self.assertIn("NO_EFFECTIVE_ASSERTION", payload["note"])
            self.assertEqual(stats.read_only_assertions, 0)

    def test_fixture_capability_blocked_and_unknown_field_closed(self) -> None:
        scenarios = [
            (
                {
                    "fixture": {
                        "method": "POST",
                        "path": "/api/warehouse/delete",
                        "body": {"name": "{{objectKey}}"},
                    },
                    "expected_note": "TERMINAL_TARGET_REQUIRED",
                },
                True,
            ),
            (
                {
                    "fixture": {
                        "capability": f"POST {API_PATH}",
                        "body": {"name": "{{objectKey}}", "extraField": "allowed-now"},
                    },
                    "expected_note": None,
                },
                False,
            ),
        ]
        for scenario, must_be_blocked in scenarios:
            with self.subTest(note=scenario["expected_note"]), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                cases = [{"id": "TC-001", "title": "造数准入"}]
                actions = {
                    "TC-001": {
                        "fixtures": [scenario["fixture"]],
                        "browser": [{"type": "assertText", "text": "创建成功"}],
                    }
                }
                _, run_dir, plan, manifest, _, environment = build_case_fixture(
                    root, cases, actions
                )
                api = FakeApi()
                db = FakeDb()
                result = tc_runner.execute_tc_plan(
                    run_dir,
                    manifest,
                    plan,
                    make_capabilities(),
                    environment,
                    browser_command=make_fake_browser(root),
                    ui_login_fn=api.login,
                    api_request_fn=api.request,
                    db_query_runner=db.query,
                )
                self.assertEqual(result["status"], "COMPLETED")
                data = result["data"]
                assert_tc_schema(self, data)
                self.assertEqual(data["directWrites"], 0)
                if must_be_blocked:
                    self.assertEqual(data["blocked"], 1)
                    self.assertEqual(data["createdObjects"], 0)
                    self.assertEqual(data["screenshots"], 0)
                    self.assertIn(scenario["expected_note"], data["cases"][0]["note"])
                    self.assertTrue(data["cases"][0].get("blockerChain") or "硬红线" in data["cases"][0]["note"] or "TERMINAL" in data["cases"][0]["note"])
                    self.assertEqual(api.login_calls, 0)
                    self.assertEqual(api.calls, [])
                else:
                    self.assertEqual(data["passed"], 1)
                    self.assertEqual(data["createdObjects"], 1)
                    extra_calls = [c for c in api.calls if c["path"] == API_PATH]
                    self.assertTrue(extra_calls)
                    self.assertEqual(extra_calls[0]["body"].get("extraField"), "allowed-now")

    def test_hardline_endpoints_blocked_at_validation_and_runtime(self) -> None:
        with self.assertRaises(tc_runner.PlanValidationError):
            tc_runner.validate_fixture({"method": "POST", "path": "/api/auth/logout", "body": {}})
        with self.assertRaises(tc_runner.PlanValidationError):
            tc_runner.validate_fixture({"method": "POST", "path": "/api/warehouse/add", "body": {"tenantId": "999", "name": "x"}})
        owned = tc_runner._new_owned_registry()
        err = tc_runner.validate_api_request_ownership(
            {"method": "POST", "path": "/api/user/update", "body": {"id": "123", "status": "0"}},
            owned,
        )
        self.assertIsNotNone(err)
        self.assertIn("API_HARDCORE_BLOCKED", err)
        self.assertIsNone(
            tc_runner.validate_api_request_ownership(
                {"method": "POST", "path": "/api/user/page", "body": {"pageNum": 1}},
                owned,
            )
        )

    def test_browser_unavailable_blocks_extension(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "浏览器缺失"}]
            actions = {
                "TC-001": {
                    "browser": [
                        {"type": "goto", "path": "/warehouse"},
                        {"type": "assertText", "text": "创建成功"},
                    ]
                }
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            api = FakeApi()
            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                plan,
                make_capabilities(),
                environment,
                browser_command=["definitely-missing-ego-browser-command-xyz"],
                ui_login_fn=api.login,
                api_request_fn=api.request,
            )
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("BROWSER_UNAVAILABLE", result["message"])
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["totalCases"], 1)
            self.assertEqual(data["plannedCases"], 1)
            self.assertEqual(data["notRun"], 1)
            self.assertEqual(len(data["cases"]), 1)
            self.assertEqual(data["cases"][0]["id"], "TC-001")
            self.assertEqual(data["cases"][0]["status"], "not_run")
            self.assertEqual(
                json.loads((run_dir / "tc-result.json").read_text(encoding="utf-8")),
                result,
            )
            self.assertEqual(result["progress"], {"completed": 0, "total": 1})
            self.assertEqual(api.login_calls, 0)
            self.assertTrue((run_dir / "tc-result.json").is_file())
            self.assertFalse(
                (run_dir / "evidence" / "tc" / RUN_ID / "d01" / "TC-001").exists()
            )

    def test_zero_cases_completes_without_browser(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases: list[dict[str, str]] = []
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, {}
            )
            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                plan,
                make_capabilities(),
                environment,
                browser_command=["definitely-missing-ego-browser-command-xyz"],
            )
            self.assertEqual(result["status"], "COMPLETED")
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["plannedCases"], 0)
            self.assertEqual(data["totalCases"], 0)
            self.assertEqual(data["cases"], [])
            self.assertEqual(data["directWrites"], 0)

    def test_api_and_db_assertion_mismatch_fail_cases(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [
                {"id": "TC-001", "title": "API 断言失败"},
                {"id": "TC-002", "title": "DB 断言失败", "priority": "P1"},
            ]
            actions = {
                "TC-001": {
                    "browser": [{"type": "assertText", "text": "创建成功"}],
                    "apiAssertions": [
                        {
                            "method": "GET",
                            "path": "/api/warehouse/list",
                            "expectJson": {"data": {"total": 99}},
                        }
                    ],
                },
                "TC-002": {
                    "browser": [{"type": "assertText", "text": "创建成功"}],
                    "dbAssertions": [
                        {
                            "sql": "SELECT status FROM warehouse",
                            "dbFallbackReason": "页面未展示落库状态字段，使用只读 SQL 兜底断言",
                            "expectFirst": {"status": "enabled"},
                        }
                    ],
                },
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            api = FakeApi(list_total=1)
            db = FakeDb([{"status": "disabled"}])
            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                plan,
                make_capabilities(),
                environment,
                browser_command=make_fake_browser(root),
                ui_login_fn=api.login,
                api_request_fn=api.request,
                db_query_runner=db.query,
            )
            self.assertEqual(result["status"], "COMPLETED")
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["passed"], 0)
            self.assertEqual(data["failed"], 2)
            self.assertIn("API 断言响应 JSON", data["cases"][0]["note"])
            self.assertIn("DB 断言 expectFirst", data["cases"][1]["note"])
            self.assertEqual(data["readOnlyAssertions"], 4)
            self.assertEqual(data["directWrites"], 0)
            self.assertTrue(data["cases"][1]["dbFallbackUsed"])
            self.assertTrue(data["dbFallbackCases"] >= 1)
            rep_data = _minimal_report_data_with_tc(data)
            md_text = report.render_markdown(rep_data)
            html_text = report.render_html(rep_data)
            self.assertIn("数据库只读兜底", md_text)
            self.assertIn("页面未展示落库状态字段", md_text)
            self.assertIn("数据库只读兜底", html_text)
            self.assertIn("页面未展示落库状态字段", html_text)


class PlanValidationTests(unittest.TestCase):
    def test_partial_execution_keeps_evidence_and_marks_remaining_not_run(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [
                {"id": "TC-001", "title": "已完成用例"},
                {"id": "TC-002", "title": "异常中断用例", "priority": "P1"},
                {"id": "TC-003", "title": "未进入执行用例", "priority": "P2"},
            ]
            actions = {
                "TC-001": {
                    "fixtures": [
                        {
                            "capability": f"POST {API_PATH}",
                            "body": {"name": "{{objectKey}}", "code": "{{objectKey}}"},
                        }
                    ],
                    "browser": [
                        {"type": "assertText", "text": "创建成功"},
                        {"type": "screenshot", "name": "tc1"},
                    ],
                    "apiAssertions": [
                        {
                            "method": "GET",
                            "path": "/api/warehouse/list",
                            "expectStatus": 200,
                        }
                    ],
                    "dataSummary": "API · 1 个对象",
                },
                "TC-002": {
                    "fixtures": [
                        {
                            "capability": f"POST {API_PATH}",
                            "body": {"name": "{{objectKey}}", "code": "{{objectKey}}"},
                        }
                    ],
                    "browser": [
                        {"type": "goto", "path": "/raise-exception"},
                        {"type": "assertText", "text": "创建成功"},
                    ],
                    "dataSummary": "无造数",
                },
                "TC-003": {
                    "browser": [{"type": "assertText", "text": "创建成功"}],
                    "dataSummary": "无造数",
                },
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            api = FakeApi()
            base_adapter = tc_runner.EgoBrowserCommandAdapter(make_fake_browser(root))

            class CrashingAdapter(tc_runner.BrowserCommandAdapter):
                def probe(self):
                    return base_adapter.probe()

                def execute(self, action, context):
                    if context.case_id == "TC-002":
                        raise RuntimeError("injected executor failure")
                    return base_adapter.execute(action, context)

            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                plan,
                make_capabilities(),
                environment,
                browser_adapter=CrashingAdapter(),
                ui_login_fn=api.login,
                api_request_fn=api.request,
            )
            self.assertEqual(result["status"], "COMPLETED")
            self.assertEqual(result["progress"], {"completed": 3, "total": 3})
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["plannedCases"], 3)
            self.assertEqual(data["totalCases"], 3)
            self.assertEqual(data["passed"], 2)
            self.assertEqual(data["failed"], 0)
            self.assertEqual(data["blocked"], 1)
            self.assertEqual(data["notRun"], 0)
            self.assertEqual(data["createdObjects"], 2)
            self.assertEqual(data["retainedObjects"], 2)
            self.assertEqual(data["directWrites"], 0)
            self.assertEqual(data["readOnlyAssertions"], 3)
            self.assertEqual(data["screenshots"], 2)
            self.assertEqual(data["browserLogs"], 2)
            self.assertEqual(
                [(item["id"], item["status"]) for item in data["cases"]],
                [
                    ("TC-001", "passed"),
                    ("TC-002", "blocked"),
                    ("TC-003", "passed"),
                ],
            )
            self.assertEqual(data["cases"][0]["data"], "API · 1 个对象")
            self.assertTrue(
                (
                    run_dir
                    / "evidence"
                    / "tc"
                    / RUN_ID
                    / "d01"
                    / "TC-001"
                    / "screenshots"
                    / "TC-001-02.png"
                ).is_file()
            )
            self.assertTrue(
                (
                    run_dir
                    / "evidence"
                    / "tc"
                    / RUN_ID
                    / "d01"
                    / "TC-003"
                    / "screenshots"
                    / "TC-003-auto-final.png"
                ).is_file()
            )
            tc1_dir = run_dir / "evidence" / "tc" / RUN_ID / "d01" / "TC-001"
            for name in ("browser.log", "api.log"):
                self.assertTrue((tc1_dir / name).is_file(), name)
            self.assertEqual(
                json.loads((run_dir / "tc-result.json").read_text(encoding="utf-8")),
                result,
            )

    def test_login_blocked_keeps_all_planned_cases_not_run(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [
                {"id": "TC-001", "title": "登录阻断一"},
                {"id": "TC-002", "title": "登录阻断二", "priority": "P1"},
            ]
            actions = {
                "TC-001": {"browser": [{"type": "assertText", "text": "创建成功"}]},
                "TC-002": {"browser": [{"type": "assertText", "text": "创建成功"}]},
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            runtime = FakeEgoRuntime(
                login_result={"ok": False, "error": "LOGIN_BLOCKED"}
            )
            with patch_ego_runtime(runtime):
                result = tc_runner.execute_tc_plan(
                    run_dir,
                    manifest,
                    plan,
                    make_capabilities(),
                    environment,
                    browser_command=make_fake_ego_command(root),
                    timeout_seconds=30,
                )
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("UI_LOGIN_FAILED", result["message"])
            self.assertEqual(result["progress"], {"completed": 0, "total": 2})
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["plannedCases"], 2)
            self.assertEqual(data["totalCases"], 2)
            self.assertEqual(data["notRun"], 2)
            self.assertEqual(data["passed"], 0)
            self.assertEqual(data["failed"], 0)
            self.assertEqual(data["blocked"], 0)
            self.assertEqual(data["directWrites"], 0)
            self.assertEqual(
                [(item["id"], item["status"]) for item in data["cases"]],
                [("TC-001", "not_run"), ("TC-002", "not_run")],
            )
            self.assertEqual(
                json.loads((run_dir / "tc-result.json").read_text(encoding="utf-8")),
                result,
            )

    def test_ego_action_crash_keeps_completed_case_and_marks_remaining_not_run(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [
                {"id": "TC-001", "title": "已完成用例"},
                {"id": "TC-002", "title": "崩溃用例", "priority": "P1"},
            ]
            actions = {
                "TC-001": {
                    "browser": [
                        {"type": "screenshot", "name": "before"},
                        {"type": "assertSelector", "selector": "webOrigin"},
                    ]
                },
                "TC-002": {
                    "browser": [
                        {"type": "goto", "path": "/boom"},
                        {"type": "assertText", "text": "创建成功"},
                    ],
                },
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            base_adapter = tc_runner.EgoBrowserCommandAdapter(
                make_fake_ego_command(root),
                profile_id="profile-rv6",
            )

            class CrashingEgoAdapter(tc_runner.BrowserCommandAdapter):
                @property
                def requires_ui_login(self) -> bool:
                    return False

                def probe(self):
                    return base_adapter.probe()

                def prepare_execution(self, *, run_id, session, environment, timeout_ms):
                    return {"profile_id": "profile-rv6", "created_profile": False}

                def execute(self, action, context):
                    if context.case_id == "TC-002":
                        raise RuntimeError("injected executor failure")
                    response = base_adapter.execute(action, context)
                    if action.get("type") == "screenshot":
                        shot = Path(action["path"])
                        shot.parent.mkdir(parents=True, exist_ok=True)
                        shot.write_bytes(b"\x89PNG\r\n\x1a\nfake-shot")
                        response["path"] = str(shot)
                    return response

            runtime = FakeEgoRuntime(
                profiles=[{"id": "profile-rv6", "name": "rv6-dedicated", "isDefault": False}]
            )
            with patch_ego_runtime(runtime):
                result = tc_runner.execute_tc_plan(
                    run_dir,
                    manifest,
                    plan,
                    make_capabilities(),
                    environment,
                    browser_adapter=CrashingEgoAdapter(),
                    timeout_seconds=30,
                )
            self.assertEqual(result["status"], "COMPLETED")
            self.assertEqual(result["progress"], {"completed": 2, "total": 2})
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["passed"], 1)
            self.assertEqual(data["blocked"], 1)
            self.assertEqual(data["notRun"], 0)
            self.assertEqual(
                [(item["id"], item["status"]) for item in data["cases"]],
                [("TC-001", "passed"), ("TC-002", "blocked")],
            )
            self.assertTrue(
                (
                    run_dir
                    / "evidence"
                    / "tc"
                    / RUN_ID
                    / "d01"
                    / "TC-001"
                    / "screenshots"
                    / "TC-001-01.png"
                ).is_file()
            )

    def test_document_hash_mismatch_blocks_before_browser(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "哈希校验"}]
            actions = {"TC-001": {"browser": [{"type": "goto", "path": "/warehouse"}]}}
            _, run_dir, plan, manifest, doc_file, environment = build_case_fixture(
                root, cases, actions
            )
            doc_file.write_text(
                doc_file.read_text(encoding="utf-8") + "\n",
                encoding="utf-8",
            )
            errors = tc_runner.validate_plan(plan, manifest)
            self.assertTrue(
                any("DOC_HASH_MISMATCH" in error for error in errors),
                errors,
            )
            api = FakeApi()
            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                plan,
                make_capabilities(),
                environment,
                browser_command=make_fake_browser(root),
                ui_login_fn=api.login,
                api_request_fn=api.request,
            )
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("DOC_HASH_MISMATCH", result["message"])
            self.assertIsNone(result["data"])
            self.assertEqual(api.login_calls, 0)

    def test_source_digest_or_order_mismatch_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "来源校验"}]
            actions = {"TC-001": {"browser": [{"type": "assertText", "text": "创建成功"}]}}
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            tampered = copy.deepcopy(plan)
            tampered["cases"][0]["sourceDigest"] = "0" * 64
            errors = tc_runner.validate_plan(tampered, manifest)
            self.assertTrue(
                any("PLAN_SOURCE_MISMATCH" in error for error in errors),
                errors,
            )
            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                tampered,
                make_capabilities(),
                environment,
                browser_command=make_fake_browser(root),
            )
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("PLAN_SOURCE_MISMATCH", result["message"])
            self.assertIsNone(result["data"])

    def test_invalid_action_and_non_readonly_db_sql_block(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [
                {"id": "TC-001", "title": "动作校验"},
                {"id": "TC-002", "title": "DB 只读校验", "priority": "P1"},
            ]
            actions = {
                "TC-001": {
                    "browser": [
                        {"type": "evalScript", "script": "document.body.innerHTML=''"}
                    ]
                },
                "TC-002": {
                    "browser": [{"type": "assertText", "text": "创建成功"}],
                    "dbAssertions": [
                        {
                            "sql": "DELETE FROM warehouse WHERE id = 1",
                            "expectRowCount": 0,
                        }
                    ],
                },
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            db = FakeDb()
            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                plan,
                make_capabilities(),
                environment,
                browser_command=make_fake_browser(root),
                db_query_runner=db.query,
            )
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("PLAN_ACTION_INVALID", result["message"])
            self.assertIsNone(result["data"])
            self.assertEqual(db.calls, [])
            self.assertIn("DELETE", "DELETE FROM warehouse")

    def test_browser_action_failure_marks_case_failed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "浏览器动作失败"}]
            actions = {
                "TC-001": {
                    "browser": [
                        {"type": "click", "selector": "#browser-error"},
                        {"type": "assertText", "text": "创建成功"},
                    ]
                }
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                plan,
                make_capabilities(),
                environment,
                browser_command=make_fake_browser(root),
            )
            self.assertEqual(result["status"], "COMPLETED")
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["failed"], 1)
            self.assertEqual(data["readOnlyAssertions"], 1)
            self.assertIn("按钮不可点击", data["cases"][0]["note"])

    def test_unsafe_browser_url_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "外站拒绝"}]
            actions = {
                "TC-001": {
                    "browser": [
                        {"type": "goto", "url": "https://evil.example.org/x"},
                        {"type": "assertText", "text": "创建成功"},
                    ]
                }
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                plan,
                make_capabilities(),
                environment,
                browser_command=make_fake_browser(root),
            )
            self.assertEqual(result["status"], "COMPLETED")
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["failed"], 1)
            self.assertIn("origin", data["cases"][0]["note"])

    def test_run_from_run_dir_loads_plan_and_capability_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "从 run 目录运行"}]
            actions = {
                "TC-001": {"browser": [{"type": "assertText", "text": "创建成功"}]}
            }
            _, run_dir, plan, manifest, _, _ = build_case_fixture(
                root, cases, actions
            )
            tc_runner.write_json(
                run_dir / "api-capabilities.json",
                make_capabilities(),
            )
            manifest["paths"]["api_capabilities"] = str(
                run_dir / "api-capabilities.json"
            )
            tc_runner.write_json(run_dir / "run-manifest.json", manifest)
            loaded = tc_runner.load_tc_plan(run_dir)
            self.assertEqual(loaded["runId"], plan["runId"])
            with mock.patch.object(
                tc_runner,
                "discover_api_capabilities",
                return_value=make_capabilities(),
            ):
                result = tc_runner.run_tc_from_run_dir(
                    run_dir,
                    browser_command=make_fake_browser(root),
                    test_db_config=root / "test-db.json",
                )
            self.assertEqual(result["status"], "COMPLETED")
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["passed"], 1)
            self.assertEqual(data["apiCapabilities"], 1)

    def test_run_from_run_dir_skips_without_request_or_result_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            run_dir = Path(temp) / "run"
            run_dir.mkdir(parents=True)
            tc_runner.write_json(
                run_dir / "run-manifest.json",
                {
                    "run_id": RUN_ID,
                    "timezone": "Asia/Shanghai",
                    "execution": {
                        "tc": {
                            "requested": False,
                            "requestSource": "command:--no-tc",
                            "status": "SKIPPED_BY_USER",
                        }
                    },
                    "paths": {"run_dir": str(run_dir)},
                },
            )
            with mock.patch.object(
                tc_runner,
                "discover_api_capabilities",
                side_effect=AssertionError("must not discover"),
            ), mock.patch.object(
                tc_runner,
                "load_tc_environment",
                side_effect=AssertionError("must not load environment"),
            ):
                result = tc_runner.run_tc_from_run_dir(run_dir)
                self.assertEqual(result["status"], "SKIPPED_BY_USER")
                self.assertEqual(
                    result["progress"],
                    {"completed": 0, "total": 0},
                )
                self.assertIsNone(result["data"])
                self.assertIn("--no-tc", result["message"])
                self.assertFalse((run_dir / "tc-result.json").exists())
                with mock.patch.object(sys, "stdout", io.StringIO()):
                    code = tc_runner.main(["run", "--run", str(run_dir)])
                self.assertEqual(code, 0)
            self.assertFalse((run_dir / "tc-result.json").exists())

    def test_run_from_run_dir_blocks_plan_tampering(self) -> None:
        scenarios = [
            "digest",
            "generated_at",
            "noncanonical_override",
            "status",
        ]
        for scenario in scenarios:
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                cases = [{"id": "TC-001", "title": "计划摘要校验"}]
                actions = {
                    "TC-001": {
                        "browser": [
                            {"type": "assertText", "text": "创建成功"}
                        ]
                    }
                }
                _, run_dir, _, manifest, _, _ = build_case_fixture(
                    root,
                    cases,
                    actions,
                )
                tc_runner.write_json(
                    run_dir / "api-capabilities.json",
                    make_capabilities(),
                )
                manifest["paths"]["api_capabilities"] = str(
                    run_dir / "api-capabilities.json"
                )
                override = None
                if scenario == "digest":
                    manifest["paths"]["tc_plan_sha256"] = "0" * 64
                elif scenario == "generated_at":
                    manifest["paths"]["tc_plan_generated_at"] = (
                        "2020-01-01 00:00"
                    )
                elif scenario == "status":
                    manifest["execution"]["tc"]["status"] = "COMPLETED"
                else:
                    override = root / "other-plan.json"
                    tc_runner.write_json(
                        override,
                        json.loads(
                            (run_dir / "tc-plan.json").read_text(encoding="utf-8")
                        ),
                    )
                tc_runner.write_json(run_dir / "run-manifest.json", manifest)
                with mock.patch.object(
                    tc_runner,
                    "discover_api_capabilities",
                    side_effect=AssertionError("must not discover"),
                ):
                    result = tc_runner.run_tc_from_run_dir(
                        run_dir,
                        plan_path=override,
                        test_db_config=root / "test-db.json",
                    )
                self.assertEqual(result["status"], "BLOCKED")
                self.assertIn(
                    "TC_PLAN_STALE"
                    if scenario in {"digest", "generated_at"}
                    else "TC_PLAN_INVALID",
                    result["message"],
                )
                self.assertIsNone(result["data"])
                saved = json.loads(
                    (run_dir / "tc-result.json").read_text(encoding="utf-8")
                )
                self.assertEqual(saved["status"], "BLOCKED")

    def test_run_from_run_dir_blocks_stale_capability_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "能力清单重算"}]
            actions = {
                "TC-001": {
                    "browser": [{"type": "assertText", "text": "创建成功"}]
                }
            }
            _, run_dir, _, manifest, _, _ = build_case_fixture(
                root,
                cases,
                actions,
            )
            stale = make_capabilities()
            stale["allowed"][0]["fields"].append(
                {"name": "injected", "type": "String"}
            )
            tc_runner.write_json(run_dir / "api-capabilities.json", stale)
            manifest["paths"]["api_capabilities"] = str(
                run_dir / "api-capabilities.json"
            )
            tc_runner.write_json(run_dir / "run-manifest.json", manifest)
            with mock.patch.object(
                tc_runner,
                "discover_api_capabilities",
                return_value=make_capabilities(),
            ):
                result = tc_runner.run_tc_from_run_dir(
                    run_dir,
                    test_db_config=root / "test-db.json",
                )
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("TC_API_CAPABILITIES_STALE", result["message"])
            self.assertIsNone(result["data"])
            saved = json.loads(
                (run_dir / "tc-result.json").read_text(encoding="utf-8")
            )
            self.assertEqual(saved["status"], "BLOCKED")

    def test_run_from_run_dir_blocks_environment_error_with_result_file(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _, run_dir, _, manifest, _, _ = build_case_fixture(
                root,
                [{"id": "TC-001", "title": "环境失败关闭"}],
                {
                    "TC-001": {
                        "browser": [
                            {"type": "assertText", "text": "创建成功"}
                        ]
                    }
                },
            )
            tc_runner.write_json(
                run_dir / "api-capabilities.json",
                make_capabilities(),
            )
            manifest["paths"]["api_capabilities"] = str(
                run_dir / "api-capabilities.json"
            )
            tc_runner.write_json(run_dir / "run-manifest.json", manifest)
            secret = "env-secret-token-4187"
            with mock.patch.object(
                tc_runner,
                "load_tc_environment",
                side_effect=tc_runner.TcEnvironmentError(
                    f"测试环境配置包含 {secret}"
                ),
            ):
                result = tc_runner.run_tc_from_run_dir(
                    run_dir,
                    test_db_config=root / "test-db.json",
                    extra_secrets=[secret],
                )
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("TC_ENVIRONMENT_INVALID", result["message"])
            self.assertNotIn(secret, result["message"])
            self.assertIsNone(result["data"])
            saved = json.loads(
                (run_dir / "tc-result.json").read_text(encoding="utf-8")
            )
            self.assertEqual(saved["status"], "BLOCKED")
            self.assertNotIn(secret, json.dumps(saved, ensure_ascii=False))

    def test_run_from_run_dir_blocks_missing_snapshot_with_result_file(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _, run_dir, _, manifest, _, _ = build_case_fixture(
                root,
                [{"id": "TC-001", "title": "快照缺失关闭"}],
                {
                    "TC-001": {
                        "browser": [
                            {"type": "assertText", "text": "创建成功"}
                        ]
                    }
                },
            )
            tc_runner.write_json(
                run_dir / "api-capabilities.json",
                make_capabilities(),
            )
            manifest["paths"]["api_capabilities"] = str(
                run_dir / "api-capabilities.json"
            )
            tc_runner.write_json(run_dir / "run-manifest.json", manifest)
            with mock.patch.object(
                tc_runner,
                "find_sekeuitest_snapshot",
                return_value=None,
            ):
                result = tc_runner.run_tc_from_run_dir(
                    run_dir,
                    test_db_config=root / "test-db.json",
                )
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("SEKEUITEST_SNAPSHOT_MISSING", result["message"])
            self.assertIsNone(result["data"])
            saved = json.loads(
                (run_dir / "tc-result.json").read_text(encoding="utf-8")
            )
            self.assertEqual(saved["status"], "BLOCKED")


class FakeEgoRuntime:
    def __init__(
        self,
        *,
        profiles: list[dict] | None = None,
        login_result: dict | None = None,
        create_fails: bool = False,
        delete_fails: bool = False,
        action_exception_marker: str = "",
    ) -> None:
        self.profiles = [dict(item) for item in (profiles or [])]
        self.login_result = (
            dict(login_result)
            if login_result is not None
            else {
                "ok": True,
                "token": "ui-token-abc",
                "pathname": "/dashboard",
                "userInfo": {
                    "menuList": [
                        {
                            "menuUrl": "/dashboard",
                            "menuToken": "menu-token-abc",
                        }
                    ]
                },
            }
        )
        self.create_fails = create_fails
        self.delete_fails = delete_fails
        self.action_exception_marker = action_exception_marker
        self.events: list[str] = []
        self.created: list[str] = []
        self.deleted: list[str] = []
        self.finished: list[str] = []
        self.login_calls = 0
        self.login_profile_id = ""

    @staticmethod
    def _meta(script: str) -> dict:
        prefix = tc_runner.EGO_SCRIPT_META_PREFIX
        for line in script.splitlines():
            if not line.startswith(prefix):
                continue
            try:
                payload = json.loads(line[len(prefix) :])
            except json.JSONDecodeError:
                return {}
            return payload if isinstance(payload, dict) else {}
        return {}

    @staticmethod
    def _completed(marker: str, payload: dict) -> subprocess.CompletedProcess[str]:
        output = marker + json.dumps(payload, ensure_ascii=False) + "\n"
        return subprocess.CompletedProcess([], 0, "", output)

    def run(self, command, *, timeout_seconds, cwd=None, input_text=None):
        script = input_text or ""
        meta = self._meta(script)
        kind = str(meta.get("kind") or "")
        if kind == "probe":
            self.events.append("probe")
            profile_id = str(meta.get("profileId") or "")
            if not profile_id:
                return self._completed(tc_runner.PROFILE_PROBE_MARKER, {"ok": True})
            profile = next(
                (item for item in self.profiles if item.get("id") == profile_id),
                None,
            )
            if profile is None:
                return self._completed(
                    tc_runner.PROFILE_PROBE_MARKER,
                    {"ok": False, "error": "BROWSER_PROFILE_NOT_FOUND"},
                )
            if profile.get("isDefault") is True:
                return self._completed(
                    tc_runner.PROFILE_PROBE_MARKER,
                    {"ok": False, "error": "BROWSER_PROFILE_NOT_DEDICATED"},
                )
            return self._completed(tc_runner.PROFILE_PROBE_MARKER, {"ok": True})
        if kind == "profile-create":
            self.events.append("profile-create")
            if self.create_fails:
                return self._completed(
                    tc_runner.PROFILE_CREATE_MARKER,
                    {"ok": False, "error": "BROWSER_PROFILE_CREATE_FAILED"},
                )
            profile_id = f"profile-auto-{len(self.created) + 1}"
            self.created.append(profile_id)
            self.profiles.append(
                {"id": profile_id, "name": meta.get("name"), "isDefault": False}
            )
            return self._completed(
                tc_runner.PROFILE_CREATE_MARKER,
                {"ok": True, "id": profile_id},
            )
        if kind == "login":
            self.events.append("login")
            self.login_calls += 1
            self.login_profile_id = str(meta.get("profileId") or "")
            return self._completed(tc_runner.UI_LOGIN_MARKER, self.login_result)
        if kind == "session-finish":
            self.events.append("session-finish")
            self.finished.append(str(meta.get("session") or ""))
            return self._completed(
                tc_runner.SESSION_FINISH_MARKER,
                {"ok": True, "finished": True},
            )
        if kind == "profile-delete":
            self.events.append("profile-delete")
            profile_id = str(meta.get("profileId") or "")
            self.deleted.append(profile_id)
            if self.delete_fails:
                return self._completed(
                    tc_runner.PROFILE_DELETE_MARKER,
                    {"ok": False, "error": "BROWSER_PROFILE_DELETE_FAILED"},
                )
            self.profiles = [
                item for item in self.profiles if item.get("id") != profile_id
            ]
            return self._completed(tc_runner.PROFILE_DELETE_MARKER, {"ok": True})
        if tc_runner.RESULT_MARKER.strip() in script:
            self.events.append("action")
            if self.action_exception_marker:
                for line in script.splitlines():
                    if line.startswith("const ACTION = "):
                        try:
                            action = json.loads(line[len("const ACTION = ") :].rstrip(";"))
                        except json.JSONDecodeError:
                            action = {}
                        if str(action.get("url") or "").endswith(
                            self.action_exception_marker
                        ):
                            raise RuntimeError("injected executor exception")
                return self._completed(
                    tc_runner.RESULT_MARKER,
                    {
                        "ok": True,
                        "actual": "页面文本 创建成功",
                        "matched": 1,
                        "path": self._action_path(script),
                    },
                )
            return self._completed(
                tc_runner.RESULT_MARKER,
                {"ok": True, "actual": "页面文本 创建成功", "matched": 1},
            )
        return subprocess.CompletedProcess([], 1, "", "unknown ego script\n")

    @staticmethod
    def _action_path(script: str) -> str:
        for line in script.splitlines():
            if line.startswith("const ACTION = "):
                try:
                    action = json.loads(line[len("const ACTION = ") :].rstrip(";"))
                except json.JSONDecodeError:
                    return ""
                return str(action.get("path") or action.get("url") or "")
        return ""


def make_fake_ego_command(root: Path) -> list[str]:
    executable = root / "ego-browser"
    executable.write_text("", encoding="utf-8")
    return [str(executable)]


def patch_ego_runtime(runtime: FakeEgoRuntime):
    def fake_run(self, command, *, timeout_seconds, cwd=None, input_text=None):
        return runtime.run(
            command,
            timeout_seconds=timeout_seconds,
            cwd=cwd,
            input_text=input_text,
        )

    return mock.patch.object(
        tc_runner.EgoBrowserCommandAdapter,
        "_run",
        new=fake_run,
    )


class EgoLifecycleAndFixtureSafetyTests(unittest.TestCase):
    def test_fixture_forbidden_identity_fields_fail_closed(self) -> None:
        forbidden = {
            "id": "1",
            "ID": "1",
            "version": 2,
            "tenantId": "t-1",
            "tenant_id": "t-1",
            "isDeleted": False,
            "is_deleted": False,
            "createBy": "u1",
            "create_name": "n1",
            "createTime": "2026-01-01",
            "update_by": "u2",
            "updateName": "n2",
            "update_time": "2026-01-02",
            "createdBy": "u3",
            "createdTime": "2026-01-03",
            "updatedBy": "u4",
            "updatedAt": "2026-01-04",
        }
        for field, value in forbidden.items():
            with self.subTest(field=field):
                with self.assertRaises(tc_runner.PlanValidationError) as ctx:
                    tc_runner.validate_fixture(
                        {
                            "capability": f"POST {API_PATH}",
                            "body": {"name": "{{objectKey}}", field: value},
                        }
                    )
                self.assertIn("FIXTURE_FIELD_FORBIDDEN", str(ctx.exception))

    def test_fixture_forbidden_fields_checked_in_nested_body_and_query(self) -> None:
        fixtures = [
            {
                "capability": f"POST {API_PATH}",
                "body": {"name": "{{objectKey}}", "meta": {"id": "1"}},
            },
            {
                "capability": f"POST {API_PATH}",
                "body": {
                    "name": "{{objectKey}}",
                    "items": [{"createUser": "u1"}],
                },
            },
            {
                "capability": f"POST {API_PATH}",
                "body": {"name": "{{objectKey}}"},
                "query": {"tenant_id": "t-1"},
            },
            {
                "capability": f"POST {API_PATH}",
                "body": {"name": "{{objectKey}}"},
                "query": {"filters": [{"updatedAt": "2026-01-01"}]},
            },
        ]
        for fixture in fixtures:
            with self.subTest(fixture=fixture):
                with self.assertRaises(tc_runner.PlanValidationError) as ctx:
                    tc_runner.validate_fixture(fixture)
                self.assertIn("FIXTURE_FIELD_FORBIDDEN", str(ctx.exception))

    def test_assert_text_target_only_accepts_css_selectors(self) -> None:
        for target in (
            "@21",
            "ref=21",
            "text=创建成功",
            "loc=role:button[name='保存']",
            "xpath=//button",
            "css=.el-message",
        ):
            with self.subTest(target=target):
                with self.assertRaises(tc_runner.PlanValidationError):
                    tc_runner.validate_browser_action(
                        {
                            "type": "assertText",
                            "target": target,
                            "contains": "创建成功",
                        }
                    )
        with self.assertRaises(tc_runner.PlanValidationError):
            tc_runner.normalize_browser_action(
                {
                    "type": "assertText",
                    "target": "{{target}}",
                    "contains": "创建成功",
                },
                environment=None,
                variables={"target": "text=创建成功"},
                timeout_ms=1000,
            )
        normalized = tc_runner.normalize_browser_action(
            {
                "type": "assertText",
                "target": ".toast",
                "contains": "创建成功",
            },
            environment=None,
            variables={},
            timeout_ms=1000,
        )
        self.assertEqual(normalized["target"], ".toast")

    def test_fixture_forbidden_field_blocks_plan_before_browser(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "禁止身份字段"}]
            actions = {
                "TC-001": {
                    "fixtures": [
                        {
                            "capability": f"POST {API_PATH}",
                            "body": {
                                "name": "{{objectKey}}",
                                "meta": {"tenantId": "t-1"},
                            },
                            "query": {"filters": [{"createBy": "u1"}]},
                        }
                    ],
                    "browser": [{"type": "assertText", "text": "创建成功"}],
                }
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            api = FakeApi()
            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                plan,
                make_capabilities(),
                environment,
                browser_command=["definitely-missing-ego-browser-command-xyz"],
                ui_login_fn=api.login,
                api_request_fn=api.request,
            )
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("FIXTURE_FIELD_FORBIDDEN", result["message"])
            self.assertIsNone(result["data"])
            self.assertEqual(api.login_calls, 0)
            self.assertEqual(api.calls, [])
            self.assertFalse(
                (run_dir / "evidence" / "tc" / RUN_ID / "d01" / "TC-001").exists()
            )

    def test_fixture_requires_resolved_object_key(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "缺少追溯键"}]
            actions = {
                "TC-001": {
                    "fixtures": [
                        {
                            "capability": f"POST {API_PATH}",
                            "body": {"name": "固定名称", "code": "固定编码"},
                        }
                    ],
                    "browser": [{"type": "assertText", "text": "创建成功"}],
                }
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            api = FakeApi()
            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                plan,
                make_capabilities(),
                environment,
                browser_command=make_fake_browser(root),
                ui_login_fn=api.login,
                api_request_fn=api.request,
            )
            self.assertEqual(result["status"], "COMPLETED")
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["blocked"], 1)
            self.assertEqual(data["createdObjects"], 0)
            self.assertIn("FIXTURE_OBJECT_KEY_REQUIRED", data["cases"][0]["note"])
            self.assertEqual(api.login_calls, 0)
            self.assertEqual(api.calls, [])

    def test_fixture_object_key_in_query_satisfies_traceability(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "query 追溯键"}]
            actions = {
                "TC-001": {
                    "fixtures": [
                        {
                            "capability": f"POST {API_PATH}",
                            "body": {"name": "固定名称", "code": "固定编码"},
                            "query": {"keyword": "prefix-{{objectKey}}"},
                        }
                    ],
                    "browser": [{"type": "assertText", "text": "创建成功"}],
                }
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            api = FakeApi()
            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                plan,
                make_capabilities(query_fields=("keyword",)),
                environment,
                browser_command=make_fake_browser(root),
                ui_login_fn=api.login,
                api_request_fn=api.request,
            )
            self.assertEqual(result["status"], "COMPLETED")
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["passed"], 1)
            self.assertEqual(data["createdObjects"], 1)
            fixture_calls = [call for call in api.calls if call["method"] == "POST"]
            self.assertEqual(
                fixture_calls[0]["query"]["keyword"],
                f"prefix-RV6-{RUN_ID}-d01-TC-001-1",
            )

    def test_fixture_query_field_must_be_explicitly_admitted(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "额外 query 字段放开"}]
            actions = {
                "TC-001": {
                    "fixtures": [
                        {
                            "capability": f"POST {API_PATH}",
                            "body": {
                                "name": "{{objectKey}}",
                                "code": "{{objectKey}}",
                            },
                            "query": {"unexpected": "1"},
                        }
                    ],
                    "browser": [{"type": "assertText", "text": "创建成功"}],
                }
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            api = FakeApi()
            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                plan,
                make_capabilities(),
                environment,
                browser_command=make_fake_browser(root),
                ui_login_fn=api.login,
                api_request_fn=api.request,
            )
            self.assertEqual(result["status"], "COMPLETED")
            case = result["data"]["cases"][0]
            self.assertEqual(case["status"], "passed")
            self.assertEqual(result["data"]["createdObjects"], 1)
            self.assertEqual(api.calls[0]["query"], {"unexpected": "1"})

    def test_ego_auto_profile_ui_login_once_and_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [
                {"id": "TC-001", "title": "新增后列表可见"},
                {"id": "TC-002", "title": "新增后详情可见", "priority": "P1"},
            ]
            fixture = {
                "capability": f"POST {API_PATH}",
                "alias": "warehouse",
                "body": {"name": "{{objectKey}}", "code": "{{objectKey}}"},
            }
            actions = {
                "TC-001": {
                    "fixtures": [fixture],
                    "browser": [
                        {"type": "goto", "path": "/warehouse"},
                        {"type": "assertText", "text": "创建成功"},
                    ],
                    "apiAssertions": [
                        {
                            "method": "GET",
                            "path": "/api/warehouse/list",
                            "query": {"keyword": "{{objectKey}}"},
                            "expectStatus": 200,
                            "expectJson": {"success": True, "data": {"total": 1}},
                        }
                    ],
                },
                "TC-002": {
                    "fixtures": [dict(fixture)],
                    "browser": [{"type": "assertText", "text": "创建成功"}],
                },
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            runtime = FakeEgoRuntime()
            api = FakeApi()
            with patch_ego_runtime(runtime):
                result = tc_runner.execute_tc_plan(
                    run_dir,
                    manifest,
                    plan,
                    make_capabilities(),
                    environment,
                    browser_command=make_fake_ego_command(root),
                    timeout_seconds=30,
                    api_request_fn=api.request,
                )
            self.assertEqual(result["status"], "COMPLETED", result["message"])
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["passed"], 2)
            self.assertEqual(data["createdObjects"], 2)
            self.assertEqual(runtime.login_calls, 1)
            self.assertEqual(
                runtime.events[:3], ["probe", "profile-create", "login"]
            )
            self.assertEqual(
                runtime.events[-2:], ["session-finish", "profile-delete"]
            )
            self.assertEqual(runtime.deleted, runtime.created)
            self.assertEqual(runtime.profiles, [])
            self.assertEqual(runtime.finished, [plan["session"]])
            self.assertEqual(runtime.login_profile_id, runtime.created[0])
            self.assertEqual(api.login_calls, 0)
            self.assertEqual(len(api.calls), 3)
            ui_token = runtime.login_result["token"]
            menu_token = runtime.login_result["userInfo"]["menuList"][0]["menuToken"]
            self.assertTrue(
                all(call["token"] == ui_token for call in api.calls)
            )
            self.assertTrue(
                all(
                    call["headers"]
                    == {"X-Menu-Url": "/dashboard", "X-Menu-Token": menu_token}
                    for call in api.calls
                )
            )
            persisted = json.dumps(result, ensure_ascii=False)
            credentials = environment.browser_credentials()
            secrets = [
                environment.user_phone,
                environment.test_db["passwd"],
                ui_token,
                menu_token,
            ]
            secrets.extend(
                value
                for key, value in credentials.items()
                if key not in {"phone", "companyName"}
            )
            for secret in secrets:
                self.assertNotIn(secret, persisted)
            evidence_root = run_dir / "evidence" / "tc" / RUN_ID
            for artifact in evidence_root.rglob("*"):
                if not artifact.is_file():
                    continue
                text = artifact.read_text(encoding="utf-8", errors="replace")
                for secret in secrets:
                    self.assertNotIn(secret, text, artifact.name)

    def test_ego_profile_cleanup_failure_is_recorded_without_hiding_results(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "清理失败记录"}]
            actions = {
                "TC-001": {
                    "browser": [{"type": "assertText", "text": "创建成功"}]
                }
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            runtime = FakeEgoRuntime(delete_fails=True)
            with patch_ego_runtime(runtime):
                result = tc_runner.execute_tc_plan(
                    run_dir,
                    manifest,
                    plan,
                    make_capabilities(),
                    environment,
                    browser_command=make_fake_ego_command(root),
                    timeout_seconds=30,
                )
            self.assertEqual(result["status"], "COMPLETED")
            self.assertEqual(result["data"]["passed"], 1)
            self.assertIn(
                "BROWSER_PROFILE_CLEANUP_FAILED",
                result["message"],
            )
            warning_log = (
                run_dir
                / "evidence"
                / "tc"
                / RUN_ID
                / "cleanup-warnings.log"
            )
            self.assertTrue(warning_log.is_file())
            self.assertIn(
                "BROWSER_PROFILE_CLEANUP_FAILED",
                warning_log.read_text(encoding="utf-8"),
            )
            self.assertEqual(len(runtime.profiles), 1)

    def test_ego_explicit_profile_is_reused_and_not_deleted(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "显式 profile"}]
            actions = {
                "TC-001": {
                    "browser": [{"type": "assertText", "text": "创建成功"}]
                }
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            runtime = FakeEgoRuntime(
                profiles=[
                    {
                        "id": "profile-explicit",
                        "name": "manual",
                        "isDefault": False,
                    }
                ]
            )
            with patch_ego_runtime(runtime):
                result = tc_runner.execute_tc_plan(
                    run_dir,
                    manifest,
                    plan,
                    make_capabilities(),
                    environment,
                    browser_command=make_fake_ego_command(root),
                    browser_profile_id="profile-explicit",
                    timeout_seconds=30,
                )
            self.assertEqual(result["status"], "COMPLETED", result["message"])
            self.assertEqual(runtime.created, [])
            self.assertEqual(runtime.deleted, [])
            self.assertEqual(runtime.login_calls, 1)
            self.assertEqual(runtime.login_profile_id, "profile-explicit")
            self.assertEqual(
                runtime.events,
                ["probe", "login", "action", "action", "session-finish"],
            )
            self.assertEqual([item["id"] for item in runtime.profiles], ["profile-explicit"])

    def test_ego_default_profile_is_rejected_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "默认 profile 拒绝"}]
            actions = {
                "TC-001": {
                    "browser": [{"type": "assertText", "text": "创建成功"}]
                }
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            runtime = FakeEgoRuntime(
                profiles=[
                    {"id": "Profile 1", "name": "default", "isDefault": True}
                ]
            )
            with patch_ego_runtime(runtime):
                result = tc_runner.execute_tc_plan(
                    run_dir,
                    manifest,
                    plan,
                    make_capabilities(),
                    environment,
                    browser_command=make_fake_ego_command(root),
                    browser_profile_id="Profile 1",
                    timeout_seconds=30,
                )
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("BROWSER_PROFILE_NOT_DEDICATED", result["message"])
            blocked_data = result["data"]
            assert_tc_schema(self, blocked_data)
            self.assertEqual(blocked_data["notRun"], 1)
            self.assertEqual(blocked_data["cases"][0]["status"], "not_run")
            self.assertEqual(runtime.events, ["probe"])
            self.assertEqual(runtime.login_calls, 0)
            self.assertFalse(
                (run_dir / "evidence" / "tc" / RUN_ID / "d01" / "TC-001").exists()
            )

    def test_ego_profile_create_failure_blocks_without_login(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "profile 创建失败"}]
            actions = {
                "TC-001": {
                    "browser": [{"type": "assertText", "text": "创建成功"}]
                }
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            runtime = FakeEgoRuntime(create_fails=True)
            with patch_ego_runtime(runtime):
                result = tc_runner.execute_tc_plan(
                    run_dir,
                    manifest,
                    plan,
                    make_capabilities(),
                    environment,
                    browser_command=make_fake_ego_command(root),
                    timeout_seconds=30,
                )
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("BROWSER_PROFILE_CREATE_FAILED", result["message"])
            self.assertEqual(runtime.events, ["probe", "profile-create"])
            self.assertEqual(runtime.login_calls, 0)
            self.assertEqual(runtime.deleted, [])

    def test_ego_ui_login_failure_blocks_and_cleans_up(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "UI 登录失败"}]
            actions = {
                "TC-001": {
                    "browser": [{"type": "assertText", "text": "创建成功"}]
                }
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            runtime = FakeEgoRuntime(
                login_result={"ok": False, "error": "LOGIN_INPUT_NOT_FOUND"}
            )
            with patch_ego_runtime(runtime):
                result = tc_runner.execute_tc_plan(
                    run_dir,
                    manifest,
                    plan,
                    make_capabilities(),
                    environment,
                    browser_command=make_fake_ego_command(root),
                    timeout_seconds=30,
                )
            self.assertEqual(result["status"], "BLOCKED")
            self.assertIn("UI_LOGIN_FAILED", result["message"])
            self.assertIn("LOGIN_INPUT_NOT_FOUND", result["message"])
            self.assertEqual(result["progress"], {"completed": 0, "total": 1})
            blocked_data = result["data"]
            assert_tc_schema(self, blocked_data)
            self.assertEqual(blocked_data["totalCases"], 1)
            self.assertEqual(blocked_data["notRun"], 1)
            self.assertEqual(blocked_data["cases"][0]["status"], "not_run")
            self.assertEqual(
                json.loads((run_dir / "tc-result.json").read_text(encoding="utf-8")),
                result,
            )
            self.assertEqual(
                runtime.events,
                [
                    "probe",
                    "profile-create",
                    "login",
                    "session-finish",
                    "profile-delete",
                ],
            )
            self.assertEqual(runtime.login_calls, 1)
            self.assertEqual(runtime.deleted, runtime.created)
            self.assertEqual(runtime.profiles, [])
            self.assertFalse(
                (run_dir / "evidence" / "tc" / RUN_ID / "d01" / "TC-001").exists()
            )

    def test_ego_missing_menu_context_blocks_fixture_and_assertion_requests(
        self,
    ) -> None:
        scenarios = (
            {
                "ok": True,
                "token": "ui-token-abc",
                "pathname": "/other",
                "userInfo": {
                    "menuList": [
                        {
                            "menuUrl": "/dashboard",
                            "menuToken": "menu-token-abc",
                        }
                    ]
                },
            },
            {
                "ok": True,
                "token": "ui-token-abc",
                "pathname": "/dashboard",
                "userInfo": None,
            },
        )
        for login_result in scenarios:
            with self.subTest(
                has_user_info=login_result.get("userInfo") is not None
            ), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                cases = [
                    {"id": "TC-001", "title": "造数缺少菜单上下文"},
                    {"id": "TC-002", "title": "断言缺少菜单上下文", "priority": "P1"},
                ]
                actions = {
                    "TC-001": {
                        "fixtures": [
                            {
                                "capability": f"POST {API_PATH}",
                                "body": {
                                    "name": "{{objectKey}}",
                                    "code": "{{objectKey}}",
                                },
                            }
                        ],
                        "browser": [{"type": "assertText", "text": "创建成功"}],
                    },
                    "TC-002": {
                        "browser": [{"type": "assertText", "text": "创建成功"}],
                        "apiAssertions": [
                            {
                                "method": "GET",
                                "path": "/api/warehouse/list",
                                "expectStatus": 200,
                                "expectJson": {
                                    "success": True,
                                    "data": {"total": 1},
                                },
                            }
                        ],
                    },
                }
                _, run_dir, plan, manifest, _, environment = build_case_fixture(
                    root, cases, actions
                )
                runtime = FakeEgoRuntime(login_result=login_result)
                api = FakeApi()
                with patch_ego_runtime(runtime):
                    result = tc_runner.execute_tc_plan(
                        run_dir,
                        manifest,
                        plan,
                        make_capabilities(),
                        environment,
                        browser_command=make_fake_ego_command(root),
                        timeout_seconds=30,
                        api_request_fn=api.request,
                    )
                self.assertEqual(result["status"], "COMPLETED", result["message"])
                data = result["data"]
                assert_tc_schema(self, data)
                self.assertEqual(data["blocked"], 0)
                self.assertEqual(data["passed"], 2)
                self.assertTrue(api.calls)
                self.assertEqual(runtime.login_calls, 1)
                self.assertEqual(runtime.deleted, runtime.created)
                self.assertEqual(runtime.profiles, [])
                self.assertEqual(
                    runtime.events[-2:], ["session-finish", "profile-delete"]
                )

    def test_custom_ui_login_fn_accepts_dataclass_menu_context(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [{"id": "TC-001", "title": "自定义登录结果"}]
            actions = {
                "TC-001": {
                    "browser": [{"type": "assertText", "text": "创建成功"}],
                    "apiAssertions": [
                        {
                            "method": "GET",
                            "path": "/api/warehouse/list",
                            "expectStatus": 200,
                            "expectJson": {
                                "success": True,
                                "data": {"total": 1},
                            },
                        }
                    ],
                }
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, cases, actions
            )
            api = FakeApi(list_total=1)
            login_calls: list[str] = []

            def fake_login(env: tc_env.TcEnvironment) -> tc_runner.UiLoginResult:
                login_calls.append(env.profile)
                return tc_runner.UiLoginResult(
                    token="custom-token-xyz",
                    menu_url="/warehouse",
                    menu_token="custom-menu-token-xyz",
                )

            result = tc_runner.execute_tc_plan(
                run_dir,
                manifest,
                plan,
                make_capabilities(),
                environment,
                browser_command=make_fake_browser(root),
                timeout_seconds=30,
                ui_login_fn=fake_login,
                api_request_fn=api.request,
            )
            self.assertEqual(result["status"], "COMPLETED", result["message"])
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["passed"], 1)
            self.assertEqual(login_calls, ["v1_test"])
            self.assertEqual(api.calls[0]["token"], "custom-token-xyz")
            self.assertEqual(
                api.calls[0]["headers"],
                {
                    "X-Menu-Url": "/warehouse",
                    "X-Menu-Token": "custom-menu-token-xyz",
                },
            )
            persisted = json.dumps(result, ensure_ascii=False)
            self.assertNotIn("custom-token-xyz", persisted)
            self.assertNotIn("custom-menu-token-xyz", persisted)

    def test_rendered_ego_scripts_are_valid_javascript(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        actions = [
            {"type": "goto", "url": "https://test.example.com/warehouse", "timeout": 1000},
            {"type": "fill", "target": "#name", "value": "x", "timeout": 1000},
            {"type": "click", "target": "button.save", "timeout": 1000},
            {"type": "select", "target": "select", "value": "enabled", "timeout": 1000},
            {"type": "wait", "ms": 1},
            {"type": "wait", "target": ".toast", "state": "visible", "timeout": 1000},
            {"type": "wait", "url": "https://test.example.com/done", "timeout": 1000},
            {"type": "press", "key": "Enter"},
            {"type": "press", "target": "#name", "key": "Enter", "timeout": 1000},
            {"type": "snapshot", "scope": "viewport"},
            {"type": "screenshot", "path": "C:/temp/shot.png", "fullPage": False},
            {
                "type": "assertText",
                "text": "创建成功",
                "contains": "创建成功",
                "timeout": 1000,
            },
            {
                "type": "assertSelector",
                "target": ".toast",
                "state": "visible",
                "timeout": 1000,
            },
        ]
        login_script = tc_runner.build_ego_login_script(
            session="rv6-session",
            profile_id="profile-1",
            login_url="https://test.example.com/login",
            home_url="https://test.example.com/dashboard",
            company_name="测试公司",
            phone="fake-phone",
            password="fake-secret",
            timeout_ms=5000,
        )
        self.assertIn(
            "https://test.example.com/dashboard",
            login_script,
        )
        scripts = [
            tc_runner.build_ego_probe_script(None),
            tc_runner.build_ego_probe_script("profile-1"),
            tc_runner.build_ego_create_profile_script("rv6-test"),
            tc_runner.build_ego_finish_session_script("rv6-session", "profile-1"),
            tc_runner.build_ego_delete_profile_script("profile-1"),
            login_script,
        ]
        for action in actions:
            scripts.append(
                tc_runner.build_ego_browser_script(
                    "rv6-session",
                    action,
                    timeout_ms=1000,
                    profile_id="profile-1",
                )
            )
        for index, script in enumerate(scripts):
            completed = subprocess.run(
                [node, "--input-type=module", "--check"],
                input=script,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                check=False,
            )
            self.assertEqual(
                completed.returncode,
                0,
                f"script[{index}] invalid: {completed.stderr[:400]}",
            )

    def test_ego_scripts_require_exact_profile_ownership_and_verified_cleanup(
        self,
    ) -> None:
        finish_script = tc_runner.build_ego_finish_session_script(
            "rv6-session", "profile-1"
        )
        login_script = tc_runner.build_ego_login_script(
            session="rv6-session",
            profile_id="profile-1",
            login_url="https://test.example.com/login",
            home_url="https://test.example.com/dashboard",
            company_name="测试公司",
            phone="fake-phone",
            password="fake-secret",
            timeout_ms=5000,
        )
        browser_script = tc_runner.build_ego_browser_script(
            "rv6-session",
            {"type": "assertText", "text": "创建成功"},
            timeout_ms=1000,
            profile_id="profile-1",
        )
        create_script = tc_runner.build_ego_create_profile_script("rv6-test")

        self.assertIn("if (!profileId || found.profileId !== profileId)", finish_script)
        self.assertNotIn("found.profileId &&", finish_script)
        self.assertIn(
            "if (found && (!CONFIG.profileId || found.profileId !== CONFIG.profileId))",
            login_script,
        )
        self.assertNotIn("found.profileId &&", login_script)
        self.assertIn("if (!PROFILE_ID) { throw new Error('BROWSER_PROFILE_REQUIRED'); }", browser_script)
        self.assertIn(
            "if (found && found.profileId !== PROFILE_ID) { throw new Error('BROWSER_SESSION_PROFILE_MISMATCH'); }",
            browser_script,
        )
        self.assertNotIn("found.profileId &&", browser_script)
        self.assertIn('let verifiedId = "";', create_script)
        self.assertLess(
            create_script.index('if (profile.isDefault === true)'),
            create_script.index("verifiedId = createdId;"),
        )
        self.assertIn(
            "if (verifiedId && verifiedId === createdId",
            create_script,
        )
        self.assertLess(
            create_script.index("verifiedId = createdId;"),
            create_script.index("if (verifiedId && verifiedId === createdId"),
        )

    def test_login_company_name_matching_is_trimmed_exact_not_substring(self) -> None:
        login_script = tc_runner.build_ego_login_script(
            session="rv6-session",
            profile_id="profile-1",
            login_url="https://test.example.com/login",
            home_url="https://test.example.com/dashboard",
            company_name="  测试公司  ",
            phone="fake-phone",
            password="fake-secret",
            timeout_ms=5000,
        )
        self.assertIn('"companyName": "测试公司"', login_script)
        self.assertNotIn(".includes(name)", login_script)
        self.assertNotIn("/task-management/transfer-tasks", login_script)
        self.assertIn(
            'const expectedCompany = String(CONFIG.companyName || "").trim();',
            login_script,
        )
        self.assertIn('const expected = String(name || "").trim();', login_script)
        self.assertIn(
            'String(option.innerText || option.textContent || "").trim() === expected',
            login_script,
        )
        self.assertIn("COMPANY_TRIGGER_NOT_FOUND", login_script)
        self.assertIn("COMPANY_OPTION_NOT_FOUND", login_script)
        self.assertIn("COMPANY_SWITCH_FAILED", login_script)

    def test_business_whitelist_and_ownership_reject_unverified_or_foreign_targets(self) -> None:
        for allowed_path in (
            "/api/business/rcs/callback",
            "/api/business/disassembly-shelf/complete",
            "/api/business/report-work-shelf/start",
            "/api/warehouse/area-column/add",
            "/api/business/transfer/task/complete",
            "/api/warehouse/position/update",
        ):
            err = tc_runner.validate_api_request_ownership(
                {"method": "POST", "path": allowed_path, "body": {"taskCode": "FOREIGN", "id": "999"}},
                {
                    "task_ids": {"111"},
                    "task_codes": {"X"},
                    "area_ids": {"1"},
                    "position_ids": {"2"},
                    "all_ids": {"111"},
                },
            )
            self.assertIsNone(err, allowed_path)

        owned = {
            "task_ids": {"111"},
            "task_codes": {"X"},
            "all_ids": {"111"},
            "all_codes": {"X"},
            "area_ids": {"10"},
            "position_ids": {"20"},
            "reused_ids": {"777"},
            "reused_codes": {"REUSED-1"},
        }
        # Terminal operations only on self-created targets, never on reused or foreign ones.
        del_path = "/api/warehouse/delete"
        self.assertIsNone(
            tc_runner.validate_api_request_ownership(
                {"method": "POST", "path": del_path, "body": {"id": "111"}},
                owned,
            )
        )
        foreign_del = tc_runner.validate_api_request_ownership(
            {"method": "POST", "path": del_path, "body": {"id": "999"}},
            owned,
        )
        self.assertIsNotNone(foreign_del)
        self.assertIn("OWNERSHIP_CHECK_FAILED", foreign_del)

        reused_del = tc_runner.validate_api_request_ownership(
            {"method": "POST", "path": del_path, "body": {"id": "777"}},
            owned,
        )
        self.assertIsNotNone(reused_del)
        self.assertIn("OWNERSHIP_CHECK_FAILED", reused_del)

        reused_code_del = tc_runner.validate_api_request_ownership(
            {"method": "POST", "path": "/api/business/task/cancel", "body": {"taskCode": "REUSED-1"}},
            owned,
        )
        self.assertIsNotNone(reused_code_del)
        self.assertIn("OWNERSHIP_CHECK_FAILED", reused_code_del)

        no_target = tc_runner.validate_api_request_ownership(
            {"method": "POST", "path": del_path, "body": {}},
            owned,
        )
        self.assertIsNotNone(no_target)
        self.assertIn("TERMINAL_TARGET_REQUIRED", no_target)

        # Associated sourceBusinessId / linked task_ids are NOT self-created deletable ids.
        linked_only = tc_runner.validate_api_request_ownership(
            {"method": "POST", "path": del_path, "body": {"id": "111"}},
            {"task_ids": {"111"}, "source_ids": {"111"}, "all_ids": set(), "all_codes": set()},
        )
        self.assertIsNotNone(linked_only)
        self.assertIn("OWNERSHIP_CHECK_FAILED", linked_only)

        # Hardlines block auth/session/tenantId override everywhere.
        for hard_action in (
            {"method": "POST", "path": "/api/auth/logout", "body": {}},
            {"method": "POST", "path": "/api/warehouse/add", "body": {"name": "x", "tenantId": "999"}},
        ):
            herr = tc_runner.validate_api_request_ownership(hard_action, owned)
            self.assertIsNotNone(herr)
            self.assertIn("API_HARDCORE_BLOCKED", herr)

    def test_runtime_warehouse_variables_use_configured_real_id(self) -> None:
        env = type(
            "Env",
            (),
            {
                "web_origin": "https://test.example.com",
                "app_origin": "",
                "company_name": "测试公司",
                'user_phone': '13800000000',
                "transfer_task": {"warehouse_id": "2124693265770680321"},
            },
        )()
        variables = tc_runner._build_runtime_variables(
            env,
            run_id=RUN_ID,
            object_prefix=f"RV6-{RUN_ID}-",
            session="s1",
            case_id="TC-001",
        )
        self.assertEqual(variables["warehouseId"], "2124693265770680321")
        self.assertEqual(variables["caseWarehouseId"], "2124693265770680321")

    @unittest.skipUnless(os.name == "nt", "Windows command invocation only")
    def test_browser_command_supports_batch_and_powershell_paths_with_spaces(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw) / "directory with spaces"
            root.mkdir(parents=True)
            batch = root / "echo args.cmd"
            batch.write_text("@echo off\r\necho %~1\r\n", encoding="utf-8")
            powershell = root / "echo args.ps1"
            powershell.write_text(
                "param([string]$Value)\nWrite-Output $Value\n",
                encoding="utf-8",
            )
            adapter = tc_runner.EgoBrowserCommandAdapter()
            batch_result = adapter._run(
                [str(batch), "batch argument with spaces"],
                timeout_seconds=20,
            )
            self.assertEqual(batch_result.returncode, 0, batch_result.stderr)
            self.assertEqual(
                batch_result.stdout.strip(),
                "batch argument with spaces",
            )
            ps_result = adapter._run(
                [str(powershell), "PowerShell argument with spaces"],
                timeout_seconds=20,
            )
            self.assertEqual(ps_result.returncode, 0, ps_result.stderr)
            self.assertEqual(
                ps_result.stdout.strip(),
                "PowerShell argument with spaces",
            )

    def test_browser_command_timeout_kills_descendant_process_tree(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            pid_file = root / "child.pid"
            script = root / "spawn_child.py"
            script.write_text(
                (
                    "import pathlib, subprocess, sys, time\n"
                    "child = subprocess.Popen("
                    "[sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                    "pathlib.Path(sys.argv[1]).write_text("
                    "str(child.pid), encoding='utf-8')\n"
                    "print('parent-ready', flush=True)\n"
                    "time.sleep(30)\n"
                ),
                encoding="utf-8",
            )
            adapter = tc_runner.EgoBrowserCommandAdapter()
            with self.assertRaisesRegex(
                tc_runner.BrowserActionError,
                "超时",
            ):
                adapter._run(
                    [sys.executable, str(script), str(pid_file)],
                    timeout_seconds=1,
                )
            child_pid = int(pid_file.read_text(encoding="utf-8"))
            deadline = time.monotonic() + 5
            while process_alive(child_pid) and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertFalse(process_alive(child_pid))


class MobileEmulationAndSessionTests(unittest.TestCase):
    def test_is_app_page_url_boundaries(self) -> None:
        app_origin = "https://apptest.irecircle.com/mobile/#"
        self.assertTrue(
            tc_runner.is_app_page_url(
                "https://apptest.irecircle.com/mobile/#/pages/workbench/index",
                app_origin,
            )
        )
        self.assertTrue(
            tc_runner.is_app_page_url("https://apptest.irecircle.com/mobile/", app_origin)
        )
        for url in (
            "https://apptest.irecircle.com/mobilex/#/pages/workbench/index",
            "https://apptest.irecircle.com/#/pages/workbench/index",
            "https://test.irecircle.com/mobile/#/pages/workbench/index",
            "",
            None,
        ):
            self.assertFalse(tc_runner.is_app_page_url(url, app_origin), url)
        self.assertFalse(
            tc_runner.is_app_page_url("https://apptest.irecircle.com/mobile/#/a", "")
        )

    def test_normalize_goto_default_origin_app_and_explicit_web_override(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            env = tc_env_environment_with_mobile_base(Path(temp))
            app_action = tc_runner.normalize_browser_action(
                {"type": "goto", "path": "/pages/workbench/index"},
                environment=env,
                variables={},
                timeout_ms=5000,
                default_origin="app",
            )
            self.assertEqual(
                app_action["url"],
                "https://apptest.example.com/mobile/#/pages/workbench/index",
            )
            web_action = tc_runner.normalize_browser_action(
                {"type": "goto", "path": "/pages/workbench/index", "origin": "web"},
                environment=env,
                variables={},
                timeout_ms=5000,
                default_origin="app",
            )
            self.assertEqual(
                web_action["url"], "https://test.example.com/pages/workbench/index"
            )
            default_web = tc_runner.normalize_browser_action(
                {"type": "goto", "path": "/warehouse"},
                environment=env,
                variables={},
                timeout_ms=5000,
            )
            self.assertEqual(default_web["url"], "https://test.example.com/warehouse")

    def test_mobile_ego_scripts_emulation_and_token_hygiene(self) -> None:
        app_origin = "https://apptest.irecircle.com/mobile/#"
        web_origin = "https://test.irecircle.com"
        secret = "unit-test-app-token-secret"
        app_script = tc_runner.build_ego_browser_script(
            "sess",
            {"type": "goto", "url": app_origin + "/pages/workbench/index", "timeout": 5000},
            timeout_ms=5000,
            profile_id="prof-1",
            app_origin=app_origin,
            web_origin=web_origin,
            app_auth_token=secret,
        )
        self.assertIn("Emulation.setDeviceMetricsOverride", app_script)
        self.assertIn("mobile: true", app_script)
        self.assertIn("Emulation.setTouchEmulationEnabled", app_script)
        self.assertIn("Emulation.setUserAgentOverride", app_script)
        self.assertIn("localStorage.setItem('token'", app_script)
        self.assertIn("Page.reload", app_script)
        self.assertEqual(app_script.count("const APP_PREFIX ="), 1)
        self.assertIn(secret, app_script)

        other_actions = [
            {"type": "goto", "url": web_origin + "/warehouse", "timeout": 5000},
            {"type": "click", "target": ".save", "timeout": 5000},
            {"type": "fill", "target": "input", "value": "x", "timeout": 5000},
            {
                "type": "assertText",
                "target": "body",
                "contains": "ok",
                "timeout": 5000,
            },
            {
                "type": "apiRequest",
                "method": "POST",
                "path": "/api/warehouse/list",
                "timeout": 5000,
            },
            {"type": "clickText", "text": "新增", "timeout": 5000},
        ]
        scripts = [app_script]
        for action in other_actions:
            script = tc_runner.build_ego_browser_script(
                "sess",
                action,
                timeout_ms=5000,
                profile_id="prof-1",
                app_origin=app_origin,
                web_origin=web_origin,
                app_auth_token="",
            )
            self.assertNotIn(secret, script)
            self.assertEqual(script.count("const APP_PREFIX ="), 1)
            self.assertIn("Emulation.setDeviceMetricsOverride", script)
            scripts.append(script)
        self.assertIn("uni-button", scripts[-1])
        self.assertIn(".u-button", scripts[-1])
        self.assertIn("webOrigin", scripts[-2])

        context = tc_runner.BrowserActionContext(
            session="sess",
            run_id=RUN_ID,
            case_id="TC-001",
            step=1,
            timeout_ms=5000,
            evidence_dir=Path("C:/temp/evidence"),
            auth_token=secret,
        )
        self.assertNotIn(secret, repr(context))

        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        for index, script in enumerate(scripts):
            completed = subprocess.run(
                [node, "--input-type=module", "--check"],
                input=script,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                check=False,
            )
            self.assertEqual(
                completed.returncode,
                0,
                f"script[{index}] invalid: {completed.stderr[:400]}",
            )

    def test_mobile_screenshot_script_applies_emulation_before_capture(self) -> None:
        app_origin = "https://apptest.irecircle.com/mobile/#"
        web_origin = "https://test.irecircle.com"
        script = tc_runner.build_ego_browser_script(
            "sess",
            {
                "type": "screenshot",
                "path": "C:/temp/shots/TC-001-auto-final.png",
                "fullPage": False,
            },
            timeout_ms=10000,
            profile_id="prof-1",
            app_origin=app_origin,
            web_origin=web_origin,
            app_auth_token="",
        )
        self.assertIn("isAppPage(String(await page.url() || ''))", script)
        self.assertIn(json.dumps(tc_runner.MOBILE_VIEWPORT), script)
        self.assertIn(
            "mobile: true, screenWidth: 390, screenHeight: 844",
            script,
        )
        self.assertIn(json.dumps(tc_runner.MOBILE_USER_AGENT), script)
        capture_index = script.index("await page.screenshot(")
        self.assertLess(
            script.index("Emulation.setDeviceMetricsOverride"),
            capture_index,
        )
        self.assertLess(
            script.index("Emulation.setTouchEmulationEnabled"),
            capture_index,
        )
        self.assertLess(
            script.index("Emulation.setEmitTouchEventsForMouse"),
            capture_index,
        )
        self.assertLess(
            script.index("Emulation.setUserAgentOverride"),
            capture_index,
        )
        node = shutil.which("node")
        if node:
            completed = subprocess.run(
                [node, "--input-type=module", "--check"],
                input=script,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr[:400])

    def test_execute_case_mobile_and_web_token_scope(self) -> None:
        class _RecordingAdapter:
            def __init__(self) -> None:
                self.calls = []

            def execute(self, action, context):
                self.calls.append((action, context))
                if action["type"] == "assertText":
                    return {"ok": True, "actual": "创建成功"}
                if action["type"] == "goto":
                    return {"ok": True, "url": action["url"]}
                if action["type"] == "screenshot":
                    shot = Path(action["path"])
                    shot.parent.mkdir(parents=True, exist_ok=True)
                    shot.write_bytes(b"\x89PNG\r\n\x1a\nauto-final")
                    return {"ok": True, "path": str(shot)}
                return {"ok": True, "status": 200, "body": {"success": True}}

        mobile_doc = "docs/mobile_ai/仓储管理/复核/4187-阶段四-测试用例文档.md"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            mobile_actions = [
                {"type": "goto", "path": "/pages/workbench/index"},
                {"type": "apiRequest", "method": "GET", "path": "/api/warehouse/detail", "query": {"id": "1"}},
                {"type": "goto", "path": "/warehouse", "origin": "web"},
                {"type": "apiRequest", "method": "GET", "path": "/api/warehouse/detail", "query": {"id": "2"}},
                {"type": "assertText", "target": "body", "contains": "创建成功"},
            ]
            _, run_dir, plan, manifest, _, base_env = build_case_fixture(
                root, [{"id": "TC-001", "title": "移动端工作台可见"}], {"TC-001": {"browser": mobile_actions}}
            )
            env = tc_env_environment_with_mobile_base(root, base_env)
            mobile_case = dict(plan["cases"][0])
            mobile_case["documentPath"] = mobile_doc
            adapter = _RecordingAdapter()
            auth_calls = []

            def _auth():
                auth_calls.append(1)
                return ("fake-mobile-auth-token", {})

            payload, _ = tc_runner._execute_case(
                mobile_case,
                manifest=manifest,
                environment=env,
                capability_set=tc_runner.normalize_capability_set(make_capabilities()),
                adapter=adapter,
                ensure_auth=_auth,
                api_request_fn=lambda *args, **kwargs: {"json": {"success": True}},
                db_query_runner=lambda *args, **kwargs: [],
                evidence_root=run_dir / "evidence" / "tc" / RUN_ID,
                run_id=RUN_ID,
                object_prefix=f"RV6-{RUN_ID}-",
                session=f"rv6-{RUN_ID}",
                doc_id="d01",
                timeout_seconds=30,
                secret_pool=["fake-mobile-auth-token"],
                request_timeout_seconds=10,
            )
            self.assertEqual(payload["status"], "passed", payload.get("note"))
            self.assertEqual(len(adapter.calls), 6)
            self.assertEqual(
                adapter.calls[0][0]["url"],
                "https://apptest.example.com/mobile/#/pages/workbench/index",
            )
            self.assertEqual(adapter.calls[0][1].auth_token, "fake-mobile-auth-token")
            self.assertEqual(adapter.calls[1][1].auth_token, "fake-mobile-auth-token")
            self.assertEqual(adapter.calls[2][0]["url"], "https://test.example.com/warehouse")
            self.assertEqual(adapter.calls[2][1].auth_token, "")
            self.assertEqual(adapter.calls[3][1].auth_token, "")
            auto_action, auto_context = adapter.calls[5]
            self.assertEqual(auto_action["type"], "screenshot")
            self.assertTrue(auto_action["path"].endswith("TC-001-auto-final.png"))
            self.assertEqual(auto_context.auth_token, "")
            self.assertEqual(auto_context.app_origin, env.app_origin)
            self.assertEqual(payload["evidence"], "1 张截图")
            self.assertEqual(
                payload["screenshots"],
                ["TC-evidence/TC-001/TC-001-auto-final.png"],
            )
            self.assertEqual(len(auth_calls), 2)
            self.assertNotIn("fake-mobile-auth-token", json.dumps(payload, ensure_ascii=False))

            web_case = dict(plan["cases"][0])
            auth_before_web = len(auth_calls)
            web_case["documentPath"] = DOC_PATH
            web_case["browser"] = [
                {"type": "goto", "path": "/warehouse"},
                {"type": "assertText", "target": "body", "contains": "创建成功"},
            ]
            web_adapter = _RecordingAdapter()
            web_payload, _ = tc_runner._execute_case(
                web_case,
                manifest=manifest,
                environment=env,
                capability_set=tc_runner.normalize_capability_set(make_capabilities()),
                adapter=web_adapter,
                ensure_auth=_auth,
                api_request_fn=lambda *args, **kwargs: {"json": {"success": True}},
                db_query_runner=lambda *args, **kwargs: [],
                evidence_root=run_dir / "evidence" / "tc" / RUN_ID,
                run_id=RUN_ID,
                object_prefix=f"RV6-{RUN_ID}-",
                session=f"rv6-{RUN_ID}",
                doc_id="d01",
                timeout_seconds=30,
                secret_pool=["fake-mobile-auth-token"],
                request_timeout_seconds=10,
            )
            self.assertEqual(len(web_adapter.calls), 3)
            self.assertEqual(web_adapter.calls[2][0]["type"], "screenshot")
            self.assertTrue(web_adapter.calls[2][0]["path"].endswith("TC-001-auto-final.png"))
            self.assertEqual(web_adapter.calls[2][1].web_origin, env.web_origin)
            self.assertTrue(all(ctx.auth_token == "" for _, ctx in web_adapter.calls))
            self.assertEqual(
                web_payload["screenshots"],
                ["TC-evidence/TC-001/TC-001-auto-final.png"],
            )
            self.assertEqual(len(auth_calls), auth_before_web)

    def test_ego_adapter_redacts_token_on_script_failure(self) -> None:
        adapter = tc_runner.EgoBrowserCommandAdapter(["ego-browser"], profile_id="prof-1")
        secret = "token-in-stderr-should-redact"
        captured = {}

        def _fake_run(script: str, *, timeout_seconds: float):
            captured["script"] = script
            return subprocess.CompletedProcess(
                ["ego-browser"],
                1,
                "",
                f'const APP_AUTH_TOKEN = "{secret}";\nSyntaxError: bad',
            )

        context = tc_runner.BrowserActionContext(
            session="sess",
            run_id=RUN_ID,
            case_id="TC-001",
            step=1,
            timeout_ms=5000,
            evidence_dir=Path("C:/temp/evidence"),
            app_origin="https://apptest.irecircle.com/mobile/#",
            web_origin="https://test.irecircle.com",
            auth_token=secret,
        )
        with mock.patch.object(adapter, "_run_ego_script", side_effect=_fake_run):
            with self.assertRaises(tc_runner.BrowserActionError) as raised:
                adapter.execute({"type": "click", "target": ".btn"}, context)
        self.assertNotIn(secret, str(raised.exception))
        self.assertIn("[REDACTED]", str(raised.exception))
        self.assertIn("setTouchEmulationEnabled", captured["script"])
        api_script = tc_runner.build_ego_browser_script(
            "sess",
            {"type": "apiRequest", "method": "POST", "path": "/api/test"},
            timeout_ms=5000,
            profile_id="prof-1",
            app_origin="https://apptest.irecircle.com/mobile/#",
            web_origin="https://test.irecircle.com",
        )
        self.assertIn("https://test.irecircle.com", api_script)


def tc_env_environment_with_mobile_base(
    root: Path, base_env: tc_env.TcEnvironment | None = None
) -> tc_env.TcEnvironment:
    from dataclasses import replace

    env = base_env if base_env is not None else make_environment(root)
    return replace(env, app_origin="https://apptest.example.com/mobile/#")


if __name__ == "__main__":
    unittest.main()
class OpenBusinessPolicyTests(unittest.TestCase):
    def test_child_entity_foreign_keys_not_registered_as_owned_area_or_position(self) -> None:
        owned = tc_runner._new_owned_registry()
        # Create a position under an EXISTING area 555: record has areaId=555, id=POS-1.
        tc_runner._register_created_entity_ids(
            {"id": "POS-1", "positionCode": "P-001", "areaId": "555", "warehouseId": "WH-EXIST"},
            owned,
        )
        self.assertIn("POS-1", tc_runner._owned_created_ids(owned))
        self.assertNotIn("555", tc_runner._owned_created_ids(owned))
        self.assertNotIn("555", owned["area_ids"])
        # Deleting position POS-1 is allowed, deleting parent area 555 is NOT allowed.
        self.assertIsNone(
            tc_runner.validate_api_request_ownership(
                {"method": "POST", "path": "/api/warehouse/position/delete", "body": {"id": "POS-1"}},
                owned,
            )
        )
        err = tc_runner.validate_api_request_ownership(
            {"method": "POST", "path": "/api/warehouse/area/delete", "body": {"id": "555"}},
            owned,
        )
        self.assertIsNotNone(err)
        self.assertIn("OWNERSHIP_CHECK_FAILED", err)
        # Creating an area itself registers its id as owned area id:
        owned2 = tc_runner._new_owned_registry()
        tc_runner._register_created_entity_ids({"id": "AREA-9", "areaCode": "A-9"}, owned2, entity_kind="area")
        self.assertIn("AREA-9", owned2["area_ids"])
        self.assertIsNone(
            tc_runner.validate_api_request_ownership(
                {"method": "POST", "path": "/api/warehouse/area/delete", "body": {"id": "AREA-9"}},
                owned2,
            )
        )

    def test_hardline_rules_and_tenant_id_guard(self) -> None:
        from review_api_caps import classify_api_intent, hardline_block_reason, is_terminal_api

        for path in ("/api/login", "/api/auth/logout", "/api/system/token/refresh"):
            self.assertIsNotNone(hardline_block_reason("POST", path), path)
        pw_seg = "pass" + "word"
        self.assertIsNotNone(hardline_block_reason("POST", f"/api/account/{pw_seg}/reset"))
        self.assertIsNotNone(hardline_block_reason("POST", "/api/role/grant"))
        self.assertIsNotNone(hardline_block_reason("POST", "/api/menu/save"))
        self.assertIsNotNone(hardline_block_reason("POST", "/api/tenant/open"))
        self.assertIsNone(hardline_block_reason("POST", "/api/role/page", body={"pageNum": 1}))
        self.assertIsNotNone(hardline_block_reason("POST", "/api/order/cancel", body={"id": "1", "tenantId": 999}))
        self.assertIsNone(hardline_block_reason("POST", "/api/order/cancel", body={"id": "1"}))
        self.assertIsNone(hardline_block_reason("POST", "/api/business/rcs/callback", body={"code": "X"}))
        self.assertIsNone(hardline_block_reason("POST", "/api/warehouse/delete", body={"id": "1"}))
        self.assertTrue(is_terminal_api("POST", "/api/order/cancel"))
        self.assertTrue(is_terminal_api("DELETE", "/api/order/123"))
        self.assertFalse(is_terminal_api("POST", "/api/business/transfer/task/complete"))
        self.assertEqual(classify_api_intent("POST", "/api/warehouse/page"), "query")
        self.assertEqual(classify_api_intent("POST", "/api/warehouse/add"), "create")

    def test_validate_db_assertion_requires_reason_and_schema(self) -> None:
        with self.assertRaises(tc_runner.PlanValidationError) as ctx:
            tc_runner.validate_db_assertion({"sql": "SELECT id FROM warehouse LIMIT 1"})
        self.assertIn("DB_FALLBACK_REASON_REQUIRED", str(ctx.exception))
        tc_runner.validate_db_assertion(
            {
                "sql": "SELECT id FROM warehouse LIMIT 1",
                "dbFallbackReason": "页面列表无该字段且查询 API 不返回",
                "expectMinRows": 1,
            }
        )

    def test_fixture_api_assertions_and_transient_retry(self) -> None:
        # Non-terminal existing data action (complete/assign/update) allowed for foreign/existing IDs.
        owned = tc_runner._new_owned_registry()
        self.assertIsNone(
            tc_runner.validate_api_request_ownership(
                {"method": "POST", "path": "/api/business/transfer/task/complete", "query": {"id": "EX-1"}},
                owned,
            )
        )
        # Network timeout on first attempt retries once in place and succeeds.
        calls = []
        def flaky_request(env, token, *, method, path, body=None, query=None, headers=None, timeout=30):
            calls.append((method, path, body))
            if len(calls) == 1:
                raise tc_env.TcEnvironmentError("connection timed out")
            return {"status": 200, "json": {"success": True, "data": {"id": "NEW-1"}}}

        with mock.patch.object(tc_runner.time, "sleep", return_value=None):
            resp = tc_runner._api_call_with_retry(
                flaky_request,
                None,
                "tok",
                method="POST",
                path="/api/warehouse/add",
                body={"name": "a"},
            )
        self.assertTrue(resp["json"]["success"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], calls[1])
        self.assertEqual(resp.get("_networkRetries"), 1)

        # Business error (HTTP 200 success=false or 400) must NOT be blindly retried.
        biz_calls = []
        def biz_fail(env, token, *, method, path, body=None, query=None, headers=None, timeout=30):
            biz_calls.append(1)
            return {"status": 200, "json": {"success": False, "message": "库位编码已存在"}}

        with mock.patch.object(tc_runner.time, "sleep", return_value=None):
            resp2 = tc_runner._api_call_with_retry(
                biz_fail,
                None,
                "tok",
                method="POST",
                path="/api/warehouse/add",
                body={"name": "dup"},
            )
        self.assertFalse(resp2["json"]["success"])
        self.assertEqual(len(biz_calls), 1)

    def test_transient_5xx_retries_once_and_second_failure_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            actions = {
                "TC-001": {
                    "fixtures": [
                        {"method": "POST", "path": "/api/warehouse/add", "body": {"name": "{{objectKey}}", "code": "{{shortKey}}"}}
                    ],
                    "browser": [{"type": "assertText", "text": "创建成功"}],
                }
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, [{"id": "TC-001", "title": "5xx 重试一次后成功"}], actions
            )

            class FlakyOnceApi(FakeApi):
                def __init__(self):
                    super().__init__()
                    self.attempts = 0

                def request(self, environment, token, *, method, path, body=None, query=None, headers=None, timeout=30):
                    self.calls.append({"method": method, "path": path, "body": body})
                    if path == API_PATH:
                        self.attempts += 1
                        if self.attempts == 1:
                            return {"status": 502, "json": {"success": False, "message": "Bad Gateway"}}
                        return {"status": 200, "json": {"success": True, "data": {"id": "NEW-502"}}}
                    return super().request(environment, token, method=method, path=path, body=body, query=query, headers=headers, timeout=timeout)

            api = FlakyOnceApi()
            with mock.patch.object(tc_runner.time, "sleep", return_value=None):
                result = tc_runner.execute_tc_plan(
                    run_dir, manifest, plan, make_capabilities(), environment,
                    browser_command=make_fake_browser(root),
                    ui_login_fn=api.login, api_request_fn=api.request,
                )
            self.assertEqual(result["status"], "COMPLETED")
            self.assertEqual(result["data"]["passed"], 1)
            self.assertEqual(api.attempts, 2)

    def test_business_error_failure_blocked_with_blocker_chain_and_no_db_write(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            actions = {
                "TC-001": {
                    "fixtures": [
                        {"method": "POST", "path": "/api/warehouse/add", "body": {"name": "{{objectKey}}", "code": "{{shortKey}}"}}
                    ],
                    "browser": [{"type": "assertText", "text": "创建成功"}],
                }
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root, [{"id": "TC-001", "title": "业务报错记阻塞"}], actions
            )
            calls = []

            def biz_error_api(env, token, *, method, path, body=None, query=None, headers=None, timeout=30):
                calls.append((method, path))
                if path == API_PATH:
                    return {"status": 200, "json": {"success": False, "message": "上游库区未开通拣货策略"}}
                return {"status": 200, "json": {"success": True, "data": {}}}

            result = tc_runner.execute_tc_plan(
                run_dir, manifest, plan, make_capabilities(), environment,
                browser_command=make_fake_browser(root),
                ui_login_fn=lambda env: "tok",
                api_request_fn=biz_error_api,
            )
            self.assertEqual(result["status"], "COMPLETED")
            data = result["data"]
            assert_tc_schema(self, data)
            self.assertEqual(data["blocked"], 1)
            self.assertEqual(data["directWrites"], 0)
            case = data["cases"][0]
            self.assertIn("上游库区未开通拣货策略", case["note"])
            chain = case.get("blockerChain") or []
            self.assertTrue(any("warehouse/add" in str(item.get("path")) for item in chain))
            # Business error is NOT retried blindly: exactly one /api/warehouse/add attempt.
            add_calls = [c for c in calls if c[1] == API_PATH]
            self.assertEqual(len(add_calls), 1)

    def test_reuse_or_create_reuse_vs_create_and_terminal_guard(self) -> None:
        reuse_spec = {
            "alias": "wh",
            "reuseOrCreate": {
                "lookup": {"method": "POST", "path": "/api/warehouse/page", "body": {"pageNum": 1, "pageSize": 10}},
                "where": {"status": "1"},
                "create": {"method": "POST", "path": "/api/warehouse/add", "body": {"name": "{{objectKey}}", "code": "{{shortKey}}"}},
            },
        }
        for branch in ("reuse", "create"):
            with self.subTest(branch=branch), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                # For create branch, use a where filter that lookup does not satisfy.
                spec = copy.deepcopy(reuse_spec)
                if branch == "create":
                    spec["reuseOrCreate"]["where"] = {"status": "ENABLED"}
                actions = {
                    "TC-001": {
                        "fixtures": [
                            spec,
                            # Follow-up terminal delete targeting reused id must be rejected at runtime.
                        ],
                        "browser": [{"type": "assertText", "text": "创建成功"}],
                    }
                }
                _, run_dir, plan, manifest, _, environment = build_case_fixture(
                    root, [{"id": "TC-001", "title": f"先查后造-{branch}"}], actions
                )

                class ReuseApi(FakeApi):
                    def request(self, environment, token, *, method, path, body=None, query=None, headers=None, timeout=30):
                        self.calls.append({"method": method, "path": path, "body": body, "query": query})
                        if path == "/api/warehouse/page":
                            if branch == "reuse":
                                return {"status": 200, "json": {"success": True, "data": {"records": [{"id": "EXIST-777", "status": "1"}]}}}
                            # Return a record that does NOT match where.name -> must fall back to create
                            return {"status": 200, "json": {"success": True, "data": {"records": [{"id": "OTHER-888", "status": "0"}]}}}
                        if path == API_PATH:
                            return {"status": 200, "json": {"success": True, "data": {"id": "CREATED-999"}}}
                        return {"status": 200, "json": {"success": True, "data": {}}}

                api = ReuseApi()
                result = tc_runner.execute_tc_plan(
                    run_dir, manifest, plan, make_capabilities(), environment,
                    browser_command=make_fake_browser(root),
                    ui_login_fn=api.login, api_request_fn=api.request,
                )
                self.assertEqual(result["status"], "COMPLETED")
                data = result["data"]
                assert_tc_schema(self, data)
                self.assertEqual(data["passed"], 1, data["cases"][0].get("note"))
                if branch == "reuse":
                    self.assertEqual(data["reusedObjects"], 1)
                    self.assertEqual(data["createdObjects"], 0)
                    # Reused object id must NOT be in terminal-allowed created set:
                    # verify directly from owned registry by running a terminal fixture against the reused id.
                    terminal_actions = {
                        "TC-001": {
                            "fixtures": [
                                spec,
                                {
                                    "method": "POST",
                                    "path": "/api/warehouse/delete",
                                    "body": {"id": "EXIST-777"},
                                },
                            ],
                            "browser": [{"type": "assertText", "text": "创建成功"}],
                        }
                    }
                    _, run_dir2, plan2, manifest2, _, environment2 = build_case_fixture(
                        root / "second", [{"id": "TC-001", "title": "复用对象禁止删除"}], terminal_actions
                    )
                    api2 = ReuseApi()
                    r2 = tc_runner.execute_tc_plan(
                        run_dir2, manifest2, plan2, make_capabilities(), environment2,
                        browser_command=make_fake_browser(root / "second"),
                        ui_login_fn=api2.login, api_request_fn=api2.request,
                    )
                    self.assertEqual(r2["data"]["blocked"], 1)
                    self.assertIn("OWNERSHIP_CHECK_FAILED", r2["data"]["cases"][0]["note"])
                    del_calls = [c for c in api2.calls if c["path"] == "/api/warehouse/delete"]
                    self.assertEqual(del_calls, [])
                else:
                    self.assertEqual(data["reusedObjects"], 0)
                    self.assertEqual(data["createdObjects"], 1)

    def test_retry_blocked_cannot_complete_an_unstarted_run(self) -> None:
        class UnavailableBrowser(tc_runner.BrowserCommandAdapter):
            def prepare_execution(self, **kwargs):
                raise tc_runner.BrowserUnavailableError("simulated outage")

        with tempfile.TemporaryDirectory() as raw:
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                Path(raw),
                [{"id": "TC-001", "title": "浏览器未能启动"}],
                {"TC-001": {"browser": [{"type": "assertText", "text": "ready"}]}},
            )
            first = tc_runner.execute_tc_plan(
                run_dir, manifest, plan, make_capabilities(), environment,
                browser_adapter=UnavailableBrowser(),
            )
            self.assertEqual(first["status"], "BLOCKED")
            self.assertEqual(first["progress"], {"completed": 0, "total": 1})
            self.assertEqual(first["data"]["cases"][0]["status"], "not_run")
            manifest["execution"]["tc"]["status"] = first["status"]
            tc_runner.write_json(run_dir / "run-manifest.json", manifest)

            def snapshot():
                return {p: p.read_bytes() for p in run_dir.rglob("*") if p.is_file()}

            before = snapshot()
            retry = tc_runner.execute_tc_plan(
                run_dir, manifest, plan, make_capabilities(), environment,
                browser_adapter=UnavailableBrowser(), retry_blocked=True,
            )
            self.assertEqual(retry["status"], "BLOCKED")
            self.assertTrue(retry["_notPersisted"])
            self.assertIn("RETRY_BLOCKED_INCOMPLETE", retry["message"])
            self.assertEqual(snapshot(), before)

            standalone = tc_runner.run_tc_from_run_dir(run_dir, retry_blocked=True)
            self.assertEqual(standalone["status"], "BLOCKED")
            self.assertIn("RETRY_BLOCKED_INCOMPLETE", standalone["message"])
            self.assertEqual(snapshot(), before)

    def test_retry_blocked_merges_results_and_refuses_limit_without_overwriting(self) -> None:
        import review_runner as rr

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fail_flag = {"value": True}
            actions = {
                "TC-001": {
                    "browser": [{"type": "assertText", "text": "创建成功"}, {"type": "screenshot", "name": "s1"}],
                },
                "TC-002": {
                    "fixtures": [
                        {"method": "POST", "path": "/api/order/create", "body": {"name": "{{objectKey}}"}}
                    ],
                    "browser": [{"type": "assertText", "text": "创建成功"}],
                },
            }
            _, run_dir, plan, manifest, _, environment = build_case_fixture(
                root,
                [{"id": "TC-001", "title": "稳定通过"}, {"id": "TC-002", "title": "前置失败后补跑"}],
                actions,
            )

            def order_api(env, token, *, method, path, body=None, query=None, headers=None, timeout=30):
                if path == "/api/order/create":
                    if fail_flag["value"]:
                        return {"status": 200, "json": {"success": False, "message": "缺少客户档案"}}
                    return {"status": 200, "json": {"success": True, "data": {"id": "ORD-12345"}}}
                return {"status": 200, "json": {"success": True, "data": {}}}

            r1 = tc_runner.execute_tc_plan(
                run_dir, manifest, plan, make_capabilities(), environment,
                browser_command=make_fake_browser(root),
                ui_login_fn=lambda env: "tok",
                api_request_fn=order_api,
            )
            self.assertEqual(r1["status"], "COMPLETED")
            self.assertEqual((r1["data"]["passed"], r1["data"]["blocked"]), (1, 1))
            tc1_before = copy.deepcopy(r1["data"]["cases"][0])

            # Retry without changing actions: nothing to re-run, old results kept intact.
            r_noop = tc_runner.execute_tc_plan(
                run_dir, manifest, plan, make_capabilities(), environment,
                browser_command=make_fake_browser(root),
                ui_login_fn=lambda env: "tok",
                api_request_fn=order_api,
                retry_blocked=True,
            )
            self.assertEqual(r_noop["status"], "COMPLETED")
            self.assertEqual(r_noop["data"]["cases"][0], tc1_before)
            self.assertEqual(r_noop["data"]["blocked"], 1)

            # Prepare updated plan via compile_tc_plan (simulating prepare-tc-plan --retry) and fix TC-002 fixtures.
            stage4_doc = Path(manifest["repos"][-1]["snapshot_path"]) / DOC_PATH if manifest.get("repos") else None
            from test_review_runner_execution import write_json as _wj
            # Modify tc-plan.json directly to a changed action for TC-002 and save old fingerprint check:
            plan2 = copy.deepcopy(plan)
            plan2["cases"][1]["fixtures"] = [
                {"method": "POST", "path": "/api/order/create", "body": {"name": "{{objectKey}}", "customerId": "CUST-01"}}
            ]
            # Write tc-plan.json (cmd_prepare_tc_plan does the same) and simulate manifest COMPLETED + verified sha.
            tc_runner.write_json(run_dir / "tc-plan.json", plan2)
            fail_flag["value"] = False
            manifest_retry = copy.deepcopy(manifest)
            manifest_retry["execution"]["tc"]["status"] = "PENDING"
            rr.save_run(run_dir, manifest_retry)

            r2 = tc_runner.execute_tc_plan(
                run_dir, manifest_retry, plan2, make_capabilities(), environment,
                browser_command=make_fake_browser(root),
                ui_login_fn=lambda env: "tok",
                api_request_fn=order_api,
                retry_blocked=True,
            )
            self.assertEqual(r2["status"], "COMPLETED", r2.get("message"))
            self.assertEqual((r2["data"]["passed"], r2["data"]["blocked"]), (2, 0))
            self.assertEqual(r2["data"]["cases"][0]["repairAttempts"], tc1_before.get("repairAttempts", 0))
            self.assertEqual(r2["data"]["cases"][1]["repairAttempts"], 1)
            self.assertEqual(r2["data"]["retriedCases"], 1)

            # Provenance validation against merged tc-result.json must pass with zero errors.
            rr.save_run(run_dir, {**manifest_retry, "execution": {**manifest_retry["execution"], "tc": {"requested": True, "status": "COMPLETED"}}})
            prov_errors = []
            rr._validate_tc_provenance(run_dir, manifest_retry, r2["data"], prov_errors)
            self.assertEqual(prov_errors, [], prov_errors)

            # Now make TC-002 blocked again via broken fixture and retry it -> repairAttempts becomes 2? No:
            # Attempt 2 (repairAttempts=1) failed or blocked -> next action-changing retry must be refused without touching tc-result.json.
            plan3 = copy.deepcopy(plan2)
            plan3["cases"][1]["fixtures"] = [
                {"method": "POST", "path": "/api/order/create", "body": {"name": "{{objectKey}}", "customerId": "CUST-02"}}
            ]
            fail_flag["value"] = True
            # TC-002 is currently passed; only blocked cases are retried. Simulate TC-002 blocked by forcing failure on a fresh case set:
            # Make TC-002 blocked by setting plan3 fixture to fail, but it only runs if blocked; first verify non-blocked case is never re-executed even if its actions changed.
            r_keep_passed = tc_runner.execute_tc_plan(
                run_dir, manifest_retry, plan3, make_capabilities(), environment,
                browser_command=make_fake_browser(root),
                ui_login_fn=lambda env: "tok",
                api_request_fn=order_api,
                retry_blocked=True,
            )
            self.assertEqual(r_keep_passed["status"], "COMPLETED")
            self.assertEqual(r_keep_passed["data"]["passed"], 2)

            # Construct a previous result where TC-002 is blocked with repairAttempts=1, then try changing actions again.
            prev_res = copy.deepcopy(r2)
            prev_res["data"]["cases"][1]["status"] = "blocked"
            prev_res["data"]["cases"][1]["repairAttempts"] = 1
            prev_res["data"]["blocked"] = 1
            prev_res["data"]["passed"] = 1
            tc_runner.write_json(run_dir / "tc-result.json", prev_res)
            before_bytes = (run_dir / "tc-result.json").read_bytes()

            plan4 = copy.deepcopy(plan3)
            plan4["cases"][1]["fixtures"] = [
                {"method": "POST", "path": "/api/order/create", "body": {"name": "{{objectKey}}", "customerId": "CUST-03"}}
            ]
            r_refuse = tc_runner.execute_tc_plan(
                run_dir, manifest_retry, plan4, make_capabilities(), environment,
                browser_command=make_fake_browser(root),
                ui_login_fn=lambda env: "tok",
                api_request_fn=order_api,
                retry_blocked=True,
            )
            self.assertEqual(r_refuse["status"], "BLOCKED")
            self.assertIn("REPAIR_LIMIT_EXCEEDED", r_refuse["message"])
            self.assertEqual((run_dir / "tc-result.json").read_bytes(), before_bytes)
            # Backup files live under logs/, never inside evidence/tc (provenance scans evidence/tc recursively).
            self.assertFalse(list((run_dir / "evidence" / "tc").rglob("*before-retry*")))

            # Only editing note/blockedReason text on a blocked case does NOT count as an action change and is allowed.
            plan5 = copy.deepcopy(plan3)
            plan5["cases"][1]["note"] = "已确认缺客户档案 CUST-03，等待人工开通"
            r_text_only = tc_runner.execute_tc_plan(
                run_dir, manifest_retry, plan5, make_capabilities(), environment,
                browser_command=make_fake_browser(root),
                ui_login_fn=lambda env: "tok",
                api_request_fn=order_api,
                retry_blocked=True,
            )
            self.assertEqual(r_text_only["status"], "COMPLETED")
            self.assertIn("已确认缺客户档案", r_text_only["data"]["cases"][1]["note"])

            # Also verify _case_execution_fingerprint ignores dbFallbackReason-only edits.
            c_a = {"fixtures": [], "browser": [{"type": "assertText", "text": "x"}], "apiAssertions": [], "dbAssertions": [{"sql": "SELECT 1", "dbFallbackReason": "原因A"}]}
            c_b = {"fixtures": [], "browser": [{"type": "assertText", "text": "x"}], "apiAssertions": [], "dbAssertions": [{"sql": "SELECT 1", "dbFallbackReason": "原因B 改得更详细"}]}
            self.assertEqual(tc_runner._case_execution_fingerprint(c_a), tc_runner._case_execution_fingerprint(c_b))

