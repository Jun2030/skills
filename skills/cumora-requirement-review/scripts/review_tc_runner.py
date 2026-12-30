#!/usr/bin/env python3
"""Execute a compiled stage-four TC plan in a visible ego-browser TaskSpace.

The runner keeps all execution behaviour declarative and fail-closed:

* ``tc-plan.json`` is re-validated against the current stage-four documents
  (SHA-256, parsed case ids, source digests and order).
* Test objects are only created through capabilities admitted by
  ``review_api_caps``; direct database writes are never performed.
* Browser actions are executed by an injectable command adapter.  With no
  ``browser_command`` the adapter drives ``ego-browser nodejs`` TaskSpace
  scripts; a custom command receives a JSON request on stdin and must print
  a ``TC_RUNNER_RESULT <json>`` line.
* Screenshots and redacted text logs are written under
  ``<run-dir>/evidence/tc/<run-id>/``.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from review_api_caps import (
    HTTP_METHODS,
    classify_api_intent,
    discover_api_capabilities,
    hardline_block_reason,
    is_terminal_api,
    verify_capability_manifest,
)
from review_common import (
    ReviewError,
    command_for_subprocess,
    read_json,
    review_time_for_zone,
    sha256_file,
    tc_evidence_case_dirname,
    tc_evidence_relative_path,
    write_json,
    write_text,
)
from review_evidence import (
    redact_sensitive_text as redact_evidence_text,
    redact_sensitive_value as redact_evidence_value,
)
from review_stage4 import (
    case_ref,
    load_json_file,
    normalize_document_path,
    parse_stage4_document,
)
from review_tc_env import (
    TcEnvironment,
    TcEnvironmentError,
    api_request,
    join_test_base_url,
    load_tc_environment,
    run_readonly_query,
    validate_readonly_sql,
)


RESULT_MARKER = "TC_RUNNER_RESULT "
UI_LOGIN_MARKER = "RV6_UI_LOGIN "
PROFILE_PROBE_MARKER = "RV6_PROFILE_PROBE "
PROFILE_CREATE_MARKER = "RV6_PROFILE_CREATE "
SESSION_FINISH_MARKER = "RV6_SESSION_FINISH "
PROFILE_DELETE_MARKER = "RV6_PROFILE_DELETE "
EGO_SCRIPT_META_PREFIX = "// rv6-ego-script: "
PLAN_SCHEMA_VERSION = "6.0"
OBJECT_PREFIX_RE = re.compile(r"^RV6-[A-Za-z0-9._-]+-$")
CASE_ID_RE = re.compile(r"^TC-\d{3,}$")
TEMPLATE_RE = re.compile(r"\{\{\s*([^{}\s]+)\s*\}\}")
SAFE_WAIT_STATES = frozenset({"visible", "hidden", "attached", "detached"})
TC_PARALLEL_SAFE_BROWSER_ACTIONS = frozenset(
    {"goto", "wait", "snapshot", "screenshot", "assertSelector", "assertText"}
)
TC_WORKER_CPU_DIVISOR = 4
TC_WORKER_MEMORY_RESERVE_MB = 2048
TC_WORKER_MEMORY_PER_SPACE_MB = 512
EGO_SELECTOR_PREFIX_RE = re.compile(r"^\s*(?:@|ref=|text=|loc=|xpath=|css=)")
SUPPORTED_BROWSER_ACTIONS = frozenset(
    {
        "goto",
        "fill",
        "click",
        "select",
        "wait",
        "press",
        "snapshot",
        "screenshot",
        "assertText",
        "assertSelector",
        "fillQueryField",
        "selectQueryOption",
        "clickText",
        "clickRowButton",
        "extract",
        "assertVar",
        "apiRequest",
        "setVar",
        "clickDialogButton",
        "fillDateRange",
    }
)
BROWSER_ASSERTION_ACTIONS = frozenset({"assertText", "assertSelector", "assertVar"})
ACTION_TYPE_BY_LOWER = {name.lower(): name for name in SUPPORTED_BROWSER_ACTIONS}
DB_EXPECTATION_KEYS = frozenset(
    {
        "expectRowCount",
        "expectRows",
        "expectMinRows",
        "expectMaxRows",
        "expectFirst",
        "expectContains",
        "expectEmpty",
    }
)
FORBIDDEN_FIXTURE_FIELDS = frozenset(
    {
        "id",
        "version",
        "tenantid",
        "isdeleted",
        "createby",
        "createname",
        "createtime",
        "createuser",
        "updateby",
        "updatename",
        "updatetime",
        "updateuser",
    }
)
VAR_ASSERTION_KEYS = frozenset(
    {
        "equals",
        "notEquals",
        "contains",
        "notContains",
        "lengthEquals",
        "lengthMin",
        "lengthMax",
        "everyEquals",
        "everyContains",
        "orderedEquals",
        "regex",
        "allMatchRegex",
        "notEmpty",
        "isEmpty",
        "greaterThan",
        "greaterOrEqual",
        "numEquals",
        "numNotEquals",
        "everyNotEmpty",
    }
)
EXTRACT_MODES = frozenset(
    {
        "text",
        "texts",
        "headers",
        "rows",
        "rowCells",
        "detailRows",
        "detailHeaders",
        "detailMap",
        "rowButtons",
        "rowButtonClasses",
        "formItemMap",
        "detailMap",
        "sections",
        "collapseSections",
        "queryLabels",
        "queryValues",
        "colValues",
        "activeTabLabels",
        "dropdownOptions",
        "paginationTotal",
        "toasts",
        "toastClasses",
        "url",
        "value",
        "count",
        "visibleButtonTexts",
        "formLabels",
    }
)


class TcPlanError(ValueError):
    pass


class PlanValidationError(TcPlanError):
    pass


class TemplateResolutionError(TcPlanError):
    pass


class BrowserActionError(RuntimeError):
    pass


class BrowserUnavailableError(RuntimeError):
    pass


@dataclass(frozen=True)
class CapabilitySet:
    index: dict[str, dict[str, Any]]
    blocked_ids: frozenset[str]
    allowed_count: int


@dataclass
class BrowserActionContext:
    session: str
    run_id: str
    case_id: str
    step: int
    timeout_ms: int
    evidence_dir: Path
    screenshot_path: Path | None = None
    app_origin: str = ""
    web_origin: str = ""
    auth_token: str = field(default="", repr=False, compare=False)


@dataclass
class CaseStats:
    created_objects: int = 0
    reused_objects: int = 0
    screenshots: int = 0
    browser_logs: int = 0
    read_only_assertions: int = 0
    db_fallback_used: bool = False
    db_fallback_reasons: list[str] = field(default_factory=list)
    blocker_chain: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class UiLoginResult:
    token: str
    menu_url: str = ""
    menu_token: str = ""
    menu_error: str = ""


def _canonical_action_type(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PlanValidationError("浏览器动作缺少 type")
    raw = value.strip()
    if raw in SUPPORTED_BROWSER_ACTIONS:
        return raw
    canonical = ACTION_TYPE_BY_LOWER.get(raw.lower())
    if canonical is None:
        raise PlanValidationError(f"不支持的浏览器动作: {value!r}")
    return canonical


def _action_target(action: Mapping[str, Any]) -> str:
    for key in ("target", "selector"):
        value = action.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _validate_assert_text_target(target: str) -> None:
    if target and EGO_SELECTOR_PREFIX_RE.match(target):
        raise PlanValidationError(
            "assertText.target 仅支持 CSS selector，不支持 ego-browser/Playwright 定位语法"
        )


def validate_browser_action(action: Any) -> None:
    if not isinstance(action, Mapping):
        raise PlanValidationError("浏览器动作必须是对象")
    kind = _canonical_action_type(action.get("type") or action.get("action"))
    if kind == "goto":
        url = action.get("url")
        path = action.get("path")
        if not (
            isinstance(url, str)
            and url.strip()
            or isinstance(path, str)
            and path.strip()
        ):
            raise PlanValidationError("goto 需要 url 或 path")
        candidate = str(url or path).strip().lower()
        if candidate.startswith(("javascript:", "file:", "data:")):
            raise PlanValidationError("goto 只允许测试环境 http(s) 地址或相对路径")
    elif kind == "fill":
        if not _action_target(action):
            raise PlanValidationError("fill 需要 target 或 selector")
        if "value" not in action:
            raise PlanValidationError("fill 需要 value")
    elif kind == "click":
        if not _action_target(action):
            raise PlanValidationError("click 需要 target 或 selector")
    elif kind == "select":
        if not _action_target(action):
            raise PlanValidationError("select 需要 target 或 selector")
        if not any(key in action for key in ("value", "label", "values")):
            raise PlanValidationError("select 需要 value、label 或 values")
    elif kind == "wait":
        has_ms = "ms" in action
        has_url = isinstance(action.get("url"), str) and str(action.get("url")).strip()
        has_target = bool(_action_target(action))
        if not (has_ms or has_url or has_target):
            raise PlanValidationError("wait 需要 ms、url 或 selector/target")
        if has_ms:
            ms = action.get("ms")
            if isinstance(ms, bool) or not isinstance(ms, (int, float)) or ms < 0:
                raise PlanValidationError("wait.ms 必须是非负数")
        state = action.get("state", "visible")
        if state not in SAFE_WAIT_STATES:
            raise PlanValidationError(f"wait.state 无效: {state!r}")
    elif kind == "press":
        if not isinstance(action.get("key"), str) or not str(action.get("key")).strip():
            raise PlanValidationError("press 需要 key")
    elif kind == "snapshot":
        scope = action.get("scope", "viewport")
        if scope not in {"viewport", "full_page"}:
            raise PlanValidationError(f"snapshot.scope 无效: {scope!r}")
    elif kind == "screenshot":
        name = action.get("name")
        if name is not None and (not isinstance(name, str) or not name.strip()):
            raise PlanValidationError("screenshot.name 必须是非空字符串")
    elif kind == "assertText":
        _validate_assert_text_target(_action_target(action))
        if not any(
            key in action and action.get(key) is not None
            for key in ("text", "expected", "contains", "equals", "notContains")
        ):
            raise PlanValidationError(
                "assertText 需要 text、expected、contains、equals 或 notContains"
            )
        for key in ("text", "expected", "contains", "notContains"):
            if key in action and action.get(key) is not None:
                if not isinstance(action.get(key), str) or not action.get(key).strip():
                    raise PlanValidationError(f"assertText.{key} 必须是非空字符串")
        if "equals" in action and action.get("equals") is not None:
            if not isinstance(action.get("equals"), str):
                raise PlanValidationError("assertText.equals 必须是字符串")
    elif kind == "assertSelector":
        if not _action_target(action):
            raise PlanValidationError("assertSelector 需要 target 或 selector")
        state = action.get("state", "visible")
        if state not in SAFE_WAIT_STATES:
            raise PlanValidationError(f"assertSelector.state 无效: {state!r}")
    elif kind == "fillQueryField":
        if not isinstance(action.get("label"), str) or not action.get("label", "").strip():
            raise PlanValidationError("fillQueryField 需要非空 label")
        if "value" not in action:
            raise PlanValidationError("fillQueryField 需要 value")
    elif kind == "selectQueryOption":
        if not isinstance(action.get("label"), str) or not action.get("label", "").strip():
            raise PlanValidationError("selectQueryOption 需要非空 label")
        if not action.get("openOnly") and action.get("option") is None and not action.get("closeDropdown"):
            raise PlanValidationError("selectQueryOption 需要 option（或 openOnly/closeDropdown）")
        if "as" in action and (
            not isinstance(action.get("as"), str) or not str(action.get("as")).strip()
        ):
            raise PlanValidationError("selectQueryOption.as 必须是非空字符串")
    elif kind == "clickText":
        if not isinstance(action.get("text"), str) or not action.get("text", "").strip():
            raise PlanValidationError("clickText 需要非空 text")
    elif kind == "clickRowButton":
        if not isinstance(action.get("rowCode"), str) or not action.get("rowCode", "").strip():
            raise PlanValidationError("clickRowButton 需要非空 rowCode")
        if not isinstance(action.get("buttonText"), str) or not action.get("buttonText", "").strip():
            raise PlanValidationError("clickRowButton 需要非空 buttonText")
        for key in ("codeColumn", "saveAs"):
            if key in action and (
                not isinstance(action.get(key), str) or not str(action.get(key)).strip()
            ):
                raise PlanValidationError(f"clickRowButton.{key} 必须是非空字符串")
        for key in ("confirm", "expectDialog"):
            if key in action and not isinstance(action.get(key), bool):
                raise PlanValidationError(f"clickRowButton.{key} 必须是布尔值")
    elif kind == "extract":
        if not isinstance(action.get("as"), str) or not str(action.get("as")).strip():
            raise PlanValidationError("extract 需要非空 as 变量名")
        mode = str(action.get("mode") or "text")
        if mode not in EXTRACT_MODES:
            raise PlanValidationError(f"extract.mode 不支持: {mode!r}")
        if mode in {"rowButtons", "rowButtonClasses", "rowCells"} and not action.get("rowCode"):
            raise PlanValidationError(f"extract mode={mode} 需要 rowCode")
        if mode == "colValues" and not (action.get("target") or action.get("column") or action.get("scope")):
            raise PlanValidationError("extract mode=colValues 需要 target/column/scope 指定列名")
    elif kind == "clickDialogButton":
        btn_text = action.get("buttonText") or action.get("text")
        if not isinstance(btn_text, str) or not btn_text.strip():
            raise PlanValidationError("clickDialogButton 需要非空 buttonText")
    elif kind == "fillDateRange":
        val = action.get("value")
        if not isinstance(val, list) or len(val) < 2:
            raise PlanValidationError("fillDateRange 需要长度为 2 的日期数组")
    elif kind == "setVar":
        if not isinstance(action.get("name"), str) or not action.get("name", "").strip():
            raise PlanValidationError("setVar 需要非空 name")
    elif kind == "assertVar":
        if not isinstance(action.get("name"), str) or not action.get("name", "").strip():
            raise PlanValidationError("assertVar 需要非空 name")
        if "field" in action and (
            not isinstance(action.get("field"), str) or not str(action.get("field")).strip()
        ):
            raise PlanValidationError("assertVar.field 必须是非空字符串")
        if not any(key in action for key in VAR_ASSERTION_KEYS):
            raise PlanValidationError(
                "assertVar 至少需要一个断言条件: " + ", ".join(sorted(VAR_ASSERTION_KEYS))
            )
        if "notEmpty" in action and not isinstance(action.get("notEmpty"), bool):
            raise PlanValidationError("assertVar.notEmpty 必须是布尔值")
        if "isEmpty" in action and not isinstance(action.get("isEmpty"), bool):
            raise PlanValidationError("assertVar.isEmpty 必须是布尔值")
        for key in ("regex", "allMatchRegex"):
            if key in action:
                try:
                    re.compile(str(action[key]))
                except re.error as exc:
                    raise PlanValidationError(f"assertVar.{key} 正则无效: {exc}") from exc
    elif kind == "apiRequest":
        method = str(action.get("method") or "POST").upper()
        if method not in HTTP_METHODS:
            raise PlanValidationError(f"apiRequest.method 只允许 GET/POST/PUT/DELETE/PATCH: {method}")
        path = action.get("path")
        if not isinstance(path, str) or not path.startswith("/api/") or ".." in path:
            raise PlanValidationError("apiRequest.path 必须是以 /api/ 开头的相对路径")
        reason = hardline_block_reason(method, path, body=action.get("body"), query=action.get("query"))
        if reason:
            raise PlanValidationError(f"API_HARDCORE_BLOCKED: {method} {path} ({reason})")
        for key in ("query", "body"):
            if key in action and action[key] is not None and not isinstance(
                action[key], (Mapping, list)
            ):
                raise PlanValidationError(f"apiRequest.{key} 必须是对象或数组")
        if "query" in action and action["query"] is not None and not isinstance(action["query"], Mapping):
            raise PlanValidationError("apiRequest.query 必须是对象")
        if "requests" in action:
            reqs = action["requests"]
            if not isinstance(reqs, list) or not reqs or len(reqs) > 10:
                raise PlanValidationError("apiRequest.requests 必须是 1..10 个元素的数组")
            for item in reqs:
                if not isinstance(item, Mapping):
                    raise PlanValidationError("apiRequest.requests 元素必须是对象")
                if "query" in item and item["query"] is not None and not isinstance(item["query"], Mapping):
                    raise PlanValidationError("apiRequest.requests[].query 必须是对象")
                if "body" in item and item["body"] is not None and not isinstance(item["body"], (Mapping, list)):
                    raise PlanValidationError("apiRequest.requests[].body 必须是对象或数组")
        if "concurrency" in action:
            conc = action["concurrency"]
            if isinstance(conc, bool) or not isinstance(conc, int) or not 1 <= conc <= 10:
                raise PlanValidationError("apiRequest.concurrency 必须是 1..10 的整数")
        if "expectBusinessError" in action and not isinstance(action.get("expectBusinessError"), bool):
            raise PlanValidationError("apiRequest.expectBusinessError 必须是布尔值")
        if "expectBusinessErrorCode" in action and not isinstance(action.get("expectBusinessErrorCode"), bool):
            raise PlanValidationError("apiRequest.expectBusinessErrorCode 必须是布尔值")
        for key in ("saveAs",):
            if key in action and (
                not isinstance(action.get(key), str) or not str(action.get(key)).strip()
            ):
                raise PlanValidationError(f"apiRequest.{key} 必须是非空字符串")


def _fixture_capability_id(fixture: Mapping[str, Any]) -> str:
    for key in ("capability", "capabilityId", "id"):
        value = fixture.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    method = str(fixture.get("method") or "").strip().upper()
    path = str(fixture.get("path") or "").strip()
    if method and path:
        if not path.startswith("/"):
            path = "/" + path
        return f"{method} {path}"
    return ""


def _normalize_field_name(name: Any) -> str:
    return re.sub(r"[\s_\-]", "", str(name)).lower()


def _is_forbidden_fixture_field(name: Any) -> bool:
    normalized = _normalize_field_name(name)
    if not normalized:
        return False
    return normalized in FORBIDDEN_FIXTURE_FIELDS or normalized.startswith(
        ("created", "updated")
    )


def _forbidden_fixture_fields(
    value: Any,
    path: str = "",
    *,
    allow_body_id: bool = False,
    allow_query_id: bool = False,
) -> list[str]:
    forbidden: list[str] = []
    if isinstance(value, Mapping):
        for key, item in value.items():
            child_path = f"{path}.{key}" if path else str(key)
            norm_key = _normalize_field_name(key)
            if allow_body_id and norm_key == "id" and path.startswith("body"):
                continue
            if allow_query_id and norm_key == "id" and path.startswith("query"):
                continue
            if _is_forbidden_fixture_field(key) or (
                allow_body_id and path != "body" and norm_key == "id" and path != "query"
            ):
                forbidden.append(child_path)
                continue
            forbidden.extend(
                _forbidden_fixture_fields(
                    item,
                    child_path,
                    allow_body_id=allow_body_id,
                    allow_query_id=allow_query_id,
                )
            )
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            forbidden.extend(
                _forbidden_fixture_fields(
                    item,
                    f"{path}[{index}]",
                    allow_body_id=allow_body_id,
                    allow_query_id=allow_query_id,
                )
            )
    return forbidden


def _fixture_path_hint(fixture: Mapping[str, Any]) -> str:
    path = str(fixture.get("path") or "").strip()
    if path:
        return path
    cap = _fixture_capability_id(fixture)
    if " " in cap:
        return cap.split(" ", 1)[1].strip()
    return ""


def _call_spec_method_path(spec: Mapping[str, Any], default_method: str = "POST") -> tuple[str, str]:
    method = str(spec.get("method") or default_method).strip().upper()
    if method not in HTTP_METHODS:
        raise PlanValidationError(f"HTTP 方法不支持: {method}（仅支持 GET/POST/PUT/DELETE/PATCH）")
    path = str(spec.get("path") or "").strip()
    if not path and spec.get("capability"):
        cap_text = str(spec.get("capability") or spec.get("capabilityId") or "").strip()
        if " " in cap_text:
            cap_method, cap_path = cap_text.split(" ", 1)
            if not spec.get("method"):
                method = cap_method.upper()
            path = cap_path.strip()
    if not path and spec.get("id") and " " in str(spec.get("id")):
        cap_method, cap_path = str(spec.get("id")).split(" ", 1)
        if not spec.get("method"):
            method = cap_method.upper()
        path = cap_path.strip()
    if not path and spec.get("capabilityId") and " " in str(spec.get("capabilityId")):
        cap_method, cap_path = str(spec.get("capabilityId")).split(" ", 1)
        if not spec.get("method"):
            method = cap_method.upper()
        path = cap_path.strip()
    if not path or not path.startswith("/api/") or ".." in path or any(ch.isspace() for ch in path):
        raise PlanValidationError(f"API path 必须是以 /api/ 开头的相对路径: {path!r}")
    return method, path


def _validate_call_spec(
    spec: Mapping[str, Any],
    *,
    label: str,
    default_method: str = "POST",
    allow_business_id_fields: bool = False,
) -> tuple[str, str]:
    method, path = _call_spec_method_path(spec, default_method)
    body = spec.get("body")
    query = spec.get("query")
    if body is not None and not isinstance(body, (Mapping, list)):
        raise PlanValidationError(f"{label}.body 必须是对象或数组")
    if query is not None and not isinstance(query, Mapping):
        raise PlanValidationError(f"{label}.query 必须是对象")
    allow_id = (
        allow_business_id_fields
        or is_terminal_api(method, path)
        or not classify_api_intent(method, path) == "create"
    )
    forbidden = _forbidden_fixture_fields(
        body, "body", allow_body_id=allow_id
    ) + _forbidden_fixture_fields(
        query, "query", allow_query_id=allow_id
    )
    if forbidden:
        raise PlanValidationError(
            "FIXTURE_FIELD_FORBIDDEN: 禁止系统/身份字段 " + ", ".join(sorted(forbidden))
        )
    reason = hardline_block_reason(method, path, body=body, query=query)
    if reason:
        raise PlanValidationError(f"API_HARDCORE_BLOCKED: {method} {path} 命中非业务硬红线 ({reason})")
    return method, path


def _validate_lookup_spec(spec: Any, label: str) -> None:
    if not isinstance(spec, Mapping):
        raise PlanValidationError(f"{label} 必须是对象")
    _validate_call_spec(spec, label=label, default_method="POST")


def validate_fixture(fixture: Any) -> None:
    if not isinstance(fixture, Mapping):
        raise PlanValidationError("fixtures 项必须是对象")
    if fixture.get("allowFailure") is not None and not isinstance(fixture.get("allowFailure"), bool):
        raise PlanValidationError("fixture.allowFailure 必须是布尔值")
    if "prelude" in fixture and not isinstance(fixture.get("prelude"), bool):
        raise PlanValidationError("fixture.prelude 必须是布尔值")
    alias = fixture.get("alias")
    if alias is not None and (not isinstance(alias, str) or not alias.strip()):
        raise PlanValidationError("fixture.alias 必须是非空字符串")

    reuse = fixture.get("reuseOrCreate")
    if reuse is not None:
        if not isinstance(reuse, Mapping):
            raise PlanValidationError("fixture.reuseOrCreate 必须是对象")
        lookup = reuse.get("lookup")
        create = reuse.get("create")
        if lookup is None and create is None:
            raise PlanValidationError("fixture.reuseOrCreate 至少需要 lookup 或 create 之一")
        if lookup is not None:
            _validate_lookup_spec(lookup, "fixture.reuseOrCreate.lookup")
        if create is not None:
            _validate_call_spec(create, label="fixture.reuseOrCreate.create")
        for key in ("where", "createWhere"):
            if key in reuse and reuse[key] is not None and not isinstance(reuse[key], Mapping):
                raise PlanValidationError(f"fixture.reuseOrCreate.{key} 必须是对象")
        return

    method, path = _validate_call_spec(fixture, label="fixture")
    intent = classify_api_intent(method, path)
    if intent in {"query"} or method == "GET":
        return
    if not fixture.get("body") and not fixture.get("query") and intent in {"delete"}:
        raise PlanValidationError("删除类 fixture 必须在 body 或 query 中显式指定目标 ID")


def validate_api_assertion(assertion: Any) -> None:
    if not isinstance(assertion, Mapping):
        raise PlanValidationError("apiAssertions 项必须是对象")
    method = str(assertion.get("method") or "GET").upper()
    if method not in {"GET", "POST"}:
        raise PlanValidationError(f"API 只读断言方法只允许 GET/POST: {method}")
    path = assertion.get("path")
    if not isinstance(path, str) or not path.startswith("/api/"):
        raise PlanValidationError("API 断言 path 必须以 /api/ 开头")
    if ".." in path or any(char.isspace() for char in path):
        raise PlanValidationError("API 断言 path 无效")
    reason = hardline_block_reason(method, path, body=assertion.get("body"), query=assertion.get("query"))
    if reason:
        raise PlanValidationError(f"API_HARDCORE_BLOCKED: {method} {path} ({reason})")
    if "query" in assertion and not isinstance(assertion.get("query"), Mapping):
        raise PlanValidationError("API 断言 query 必须是对象")
    if "body" in assertion and body_is_present(assertion):
        if method != "POST":
            raise PlanValidationError("API 断言仅 POST 可携带 body")
        if not isinstance(assertion.get("body"), (Mapping, list)):
            raise PlanValidationError("API 断言 body 必须是对象或数组")
    elif "body" in assertion and assertion.get("body") is not None and method != "POST":
        raise PlanValidationError("API 断言不能携带 body")
    if method == "POST" and is_terminal_api(method, path):
        raise PlanValidationError("API 断言不能调用删除/取消/作废类终结接口，请改用 fixtures 或浏览器 apiRequest")
    status = assertion.get("expectStatus")
    if status is not None:
        values = status if isinstance(status, list) else [status]
        if not values or any(
            isinstance(item, bool) or not isinstance(item, int) for item in values
        ):
            raise PlanValidationError("API 断言 expectStatus 必须是整数或整数数组")
    if "expectContains" in assertion and not isinstance(
        assertion.get("expectContains"), str
    ):
        raise PlanValidationError("API 断言 expectContains 必须是字符串")
    if "expectSuccess" in assertion and not isinstance(assertion.get("expectSuccess"), bool):
        raise PlanValidationError("API 断言 expectSuccess 必须是布尔值")
    if "expectMessageContains" in assertion and not isinstance(assertion.get("expectMessageContains"), str):
        raise PlanValidationError("API 断言 expectMessageContains 必须是字符串")
    if "saveAs" in assertion and (
        not isinstance(assertion.get("saveAs"), str) or not str(assertion.get("saveAs")).strip()
    ):
        raise PlanValidationError("API 断言 saveAs 必须是非空字符串")


def body_is_present(assertion: Mapping[str, Any]) -> bool:
    return "body" in assertion and assertion.get("body") not in (None, {})


def validate_db_assertion(assertion: Any) -> None:
    if not isinstance(assertion, Mapping):
        raise PlanValidationError("dbAssertions 项必须是对象")
    sql = assertion.get("sql")
    if not isinstance(sql, str) or not sql.strip():
        raise PlanValidationError("DB 断言需要非空 sql")
    try:
        validate_readonly_sql(sql)
    except TcEnvironmentError as exc:
        raise PlanValidationError(f"DB_ASSERTION_INVALID: {exc}") from exc
    fallback_reason = assertion.get("dbFallbackReason")
    if not isinstance(fallback_reason, str) or len(fallback_reason.strip()) < 4:
        raise PlanValidationError(
            "DB_FALLBACK_REASON_REQUIRED: dbAssertions 仅在无 API 查询可用（或 API 返回不含所需字段）时兜底使用，"
            "必须填写非空 dbFallbackReason 说明原因"
        )
    expectations = [key for key in DB_EXPECTATION_KEYS if key in assertion]
    if not expectations:
        raise PlanValidationError(
            "DB 断言至少需要一个期望字段: " + ", ".join(sorted(DB_EXPECTATION_KEYS))
        )
    for key in ("expectRowCount", "expectRows", "expectMinRows", "expectMaxRows"):
        if key in assertion:
            value = assertion.get(key)
            is_int_template = (
                isinstance(value, str)
                and bool(TEMPLATE_RE.fullmatch(value.strip()))
            )
            if isinstance(value, bool) or (
                not isinstance(value, int) and not is_int_template
            ) or (isinstance(value, int) and value < 0):
                raise PlanValidationError(f"DB 断言 {key} 必须是非负整数")
    for key in ("expectFirst", "expectContains"):
        if key in assertion and not isinstance(assertion.get(key), Mapping):
            raise PlanValidationError(f"DB 断言 {key} 必须是对象")
    if "expectEmpty" in assertion and not isinstance(assertion.get("expectEmpty"), bool):
        raise PlanValidationError("DB 断言 expectEmpty 必须是布尔值")


def find_sekeuitest_snapshot(manifest: Mapping[str, Any]) -> Path | None:
    repos = [
        repo for repo in manifest.get("repos") or [] if isinstance(repo, Mapping)
    ]
    preferred = [
        repo
        for repo in repos
        if repo.get("is_document_repo") is True and repo.get("snapshot_path")
    ]
    fallback = [
        repo
        for repo in repos
        if str(repo.get("name") or "") == "sekeuitest" and repo.get("snapshot_path")
    ]
    for repo in preferred + fallback:
        snapshot = Path(str(repo.get("snapshot_path")))
        if snapshot.is_dir():
            return snapshot
    return None


def load_tc_plan(run_dir: Path, plan_path: Path | None = None) -> dict[str, Any]:
    path = Path(plan_path) if plan_path else Path(run_dir) / "tc-plan.json"
    if not path.is_file():
        raise TcPlanError(f"PLAN_MISSING: 未找到 tc-plan.json: {path}")
    payload = load_json_file(path)
    if not isinstance(payload, dict):
        raise TcPlanError(f"PLAN_INVALID: tc-plan 顶层必须是对象: {path}")
    return payload


def _normalize_requirement_list(values: Sequence[Any]) -> list[str] | None:
    normalized: list[str] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            return None
        text = str(value).strip()
        if not text.isdigit():
            return None
        normalized.append(text)
    expected = sorted(set(normalized), key=lambda item: int(item))
    if normalized != expected:
        return None
    return normalized


def _validate_case_actions(
    case: Mapping[str, Any],
    case_id: str,
    *,
    reference: str | None = None,
) -> list[str]:
    label = reference or case_id
    errors: list[str] = []
    fixtures = case.get("fixtures")
    browser = case.get("browser")
    api_assertions = case.get("apiAssertions")
    db_assertions = case.get("dbAssertions")
    blocked_reason = case.get("blockedReason")
    if not isinstance(fixtures, list):
        errors.append(f"PLAN_ACTION_INVALID: {label}.fixtures 必须是数组")
        fixtures = []
    if not isinstance(browser, list):
        errors.append(f"PLAN_ACTION_INVALID: {label}.browser 必须是数组")
        browser = []
    if not isinstance(api_assertions, list):
        errors.append(f"PLAN_ACTION_INVALID: {label}.apiAssertions 必须是数组")
        api_assertions = []
    if not isinstance(db_assertions, list):
        errors.append(f"PLAN_ACTION_INVALID: {label}.dbAssertions 必须是数组")
        db_assertions = []
    if blocked_reason is not None and not isinstance(blocked_reason, str):
        errors.append(f"PLAN_INVALID: {label}.blockedReason 必须是字符串")
    if "dataSummary" in case and not isinstance(case.get("dataSummary"), str):
        errors.append(f"PLAN_INVALID: {label}.dataSummary 必须是字符串")
    if "note" in case and not isinstance(case.get("note"), str):
        errors.append(f"PLAN_INVALID: {label}.note 必须是字符串")
    if not browser and not api_assertions and not db_assertions and not str(blocked_reason or "").strip():
        errors.append(
            f"PLAN_ACTION_INVALID: {label} 缺少 browser 动作且无 blockedReason"
        )
    if not str(blocked_reason or "").strip():
        has_browser_assertion = False
        for action in browser:
            if not isinstance(action, Mapping):
                continue
            try:
                action_type = _canonical_action_type(
                    action.get("type") or action.get("action")
                )
            except PlanValidationError:
                continue
            if action_type in BROWSER_ASSERTION_ACTIONS:
                has_browser_assertion = True
                break
        has_effective_assertion = (
            has_browser_assertion
            or bool(api_assertions)
            or bool(db_assertions)
        )
        if not has_effective_assertion:
            errors.append(
                f"PLAN_ACTION_INVALID: {label} 缺少有效断言且无 blockedReason"
            )
    for fixture in fixtures:
        try:
            validate_fixture(fixture)
        except PlanValidationError as exc:
            errors.append(f"PLAN_ACTION_INVALID: {label}: {exc}")
    for action in browser:
        try:
            validate_browser_action(action)
        except PlanValidationError as exc:
            errors.append(f"PLAN_ACTION_INVALID: {label}: {exc}")
    for assertion in api_assertions:
        try:
            validate_api_assertion(assertion)
        except PlanValidationError as exc:
            errors.append(f"PLAN_ACTION_INVALID: {label}: {exc}")
    for assertion in db_assertions:
        try:
            validate_db_assertion(assertion)
        except PlanValidationError as exc:
            errors.append(f"PLAN_ACTION_INVALID: {label}: {exc}")
    return errors


def validate_compiled_plan_actions(plan: Any) -> list[str]:
    if not isinstance(plan, Mapping) or not isinstance(plan.get("cases"), list):
        return ["PLAN_ACTION_INVALID: tc-plan cases 必须是数组"]
    errors: list[str] = []
    for index, case in enumerate(plan.get("cases") or []):
        if not isinstance(case, Mapping):
            errors.append(f"PLAN_INVALID: cases[{index}] 必须是对象")
            continue
        case_id = str(case.get("id") or f"cases[{index}]")
        raw_document_path = case.get("documentPath")
        document_path = ""
        if not isinstance(raw_document_path, str) or not raw_document_path.strip():
            errors.append(f"PLAN_INVALID: {case_id} 缺少 documentPath")
        else:
            try:
                document_path = normalize_document_path(raw_document_path)
            except ValueError as exc:
                errors.append(f"PLAN_INVALID: {case_id} {exc}")
        reference = (
            case_ref(document_path, case_id) if document_path else case_id
        )
        errors.extend(_validate_case_actions(case, case_id, reference=reference))
    return errors


def validate_plan(
    plan: Any,
    manifest: Mapping[str, Any],
    sekeuitest_snapshot: Path | None = None,
) -> list[str]:
    errors: list[str] = []
    if not isinstance(plan, Mapping):
        return ["PLAN_INVALID: tc-plan 必须是对象"]
    if plan.get("schemaVersion") != PLAN_SCHEMA_VERSION:
        errors.append("PLAN_INVALID: schemaVersion 必须为 6.0")
    run_id = str(manifest.get("run_id") or "").strip()
    plan_run_id = str(plan.get("runId") or "").strip()
    if run_id and plan_run_id and run_id != plan_run_id:
        errors.append(
            f"PLAN_RUN_ID_MISMATCH: plan.runId={plan_run_id} 与 manifest.run_id={run_id} 不一致"
        )
    prefix = plan.get("objectPrefix")
    if prefix is not None:
        if not isinstance(prefix, str) or not OBJECT_PREFIX_RE.fullmatch(prefix):
            errors.append(
                "PLAN_OBJECT_PREFIX_INVALID: objectPrefix 必须匹配 RV6-<run-id>-"
            )
    session = plan.get("session")
    if session is not None and (not isinstance(session, str) or not session.strip()):
        errors.append("PLAN_INVALID: session 必须是非空字符串")

    snapshot = sekeuitest_snapshot or find_sekeuitest_snapshot(manifest)
    if snapshot is None or not Path(snapshot).is_dir():
        errors.append("SEKEUITEST_SNAPSHOT_MISSING: 未找到 sekeuitest 文档仓库快照")
        return errors
    snapshot_root = Path(snapshot).resolve()
    scope = manifest.get("scope") if isinstance(manifest.get("scope"), Mapping) else {}
    target_requirements = _normalize_requirement_list(scope.get("requirements") or [])
    if not target_requirements:
        errors.append("PLAN_INVALID: manifest.scope.requirements 无效")
        target_requirements = []
    target_set = set(target_requirements)

    documents = plan.get("documents")
    cases = plan.get("cases")
    if not isinstance(documents, list) or not documents:
        errors.append("PLAN_INVALID: tc-plan 缺少 documents")
        documents = []
    if not isinstance(cases, list):
        errors.append("PLAN_INVALID: tc-plan cases 必须是数组")
        cases = []

    parsed_cases: list[dict[str, Any]] = []
    parsed_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    seen_doc_paths: set[str] = set()
    total_documented = 0
    for doc in documents:
        if not isinstance(doc, Mapping):
            errors.append("PLAN_INVALID: documents 项必须是对象")
            continue
        try:
            path_value = normalize_document_path(
                doc.get("path"),
                label="阶段四文档路径",
            )
        except ValueError as exc:
            errors.append(f"PLAN_INVALID: {exc}")
            continue
        name = doc.get("name")
        sha = doc.get("sha256")
        case_count = doc.get("caseCount")
        if path_value in seen_doc_paths:
            errors.append(f"PLAN_INVALID: 阶段四文档重复: {path_value}")
            continue
        seen_doc_paths.add(path_value)
        if not isinstance(name, str) or not name.strip():
            errors.append(f"PLAN_INVALID: 文档缺少 name: {path_value}")
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
            errors.append(f"PLAN_INVALID: 文档 sha256 无效: {path_value}")
        if isinstance(case_count, bool) or not isinstance(case_count, int) or case_count < 0:
            errors.append(f"PLAN_INVALID: 文档 caseCount 无效: {path_value}")
        else:
            total_documented += case_count
        path = snapshot_root / path_value
        try:
            path.resolve().relative_to(snapshot_root)
        except ValueError:
            errors.append(f"PLAN_INVALID: 文档路径越界: {path_value}")
            continue
        if not path.is_file():
            errors.append(f"DOC_HASH_MISMATCH: 阶段四文档不存在: {path_value}")
            continue
        actual_text = path.read_text(encoding="utf-8")
        actual_sha = hashlib.sha256(actual_text.encode("utf-8")).hexdigest()
        if isinstance(sha, str) and actual_sha != sha:
            errors.append(
                f"DOC_HASH_MISMATCH: 阶段四文档已变化: {path_value}"
            )
            continue
        parsed = parse_stage4_document(
            path,
            relative_path=path_value,
            target_requirements=target_requirements,
        )
        if not parsed.get("valid"):
            detail = "；".join(
                str(item.get("message") or "")
                for item in parsed.get("errors") or []
                if isinstance(item, Mapping)
            )
            errors.append(
                f"DOC_SCHEMA_INVALID: {path_value}: {detail[:800]}"
            )
            continue
        if isinstance(case_count, int) and parsed.get("caseCount") != case_count:
            errors.append(
                f"PLAN_SOURCE_MISMATCH: 文档 {path_value} 用例数与计划不一致"
            )
        if isinstance(sha, str) and parsed.get("sha256") != sha:
            errors.append(f"DOC_HASH_MISMATCH: 阶段四文档哈希不一致: {path_value}")
        for parsed_case in parsed.get("cases") or []:
            parsed_cases.append(parsed_case)
            parsed_by_key[(path_value, str(parsed_case["id"]))] = parsed_case

    plan_keys: list[tuple[str, str]] = []
    seen_plan_keys: set[tuple[str, str]] = set()
    for index, case in enumerate(cases):
        if not isinstance(case, Mapping):
            errors.append(f"PLAN_INVALID: cases[{index}] 必须是对象")
            continue
        case_id = str(case.get("id") or "")
        if not CASE_ID_RE.fullmatch(case_id):
            errors.append(f"PLAN_INVALID: 用例编号无效: {case_id!r}")
        raw_document_path = case.get("documentPath")
        document_path = ""
        if not isinstance(raw_document_path, str) or not raw_document_path.strip():
            errors.append(f"PLAN_INVALID: {case_id} 缺少 documentPath")
        else:
            try:
                document_path = normalize_document_path(raw_document_path)
            except ValueError as exc:
                errors.append(f"PLAN_INVALID: {case_id} {exc}")
        reference = (
            case_ref(document_path, case_id) if document_path else case_id
        )
        case_key = (document_path, case_id)
        if case_key in seen_plan_keys:
            errors.append(
                f"PLAN_SOURCE_MISMATCH: 同一文档内用例编号重复: {reference}"
            )
        seen_plan_keys.add(case_key)
        plan_keys.append(case_key)
        source = parsed_by_key.get(case_key)
        if source is None:
            errors.append(
                f"PLAN_SOURCE_MISMATCH: 计划含文档中不存在的用例: {reference}"
            )
        else:
            if case.get("sourceDigest") != source.get("sourceDigest"):
                errors.append(
                    f"PLAN_SOURCE_MISMATCH: {reference} 来源步骤或预期已变化"
                )
            if case.get("priority") != source.get("priority"):
                errors.append(
                    f"PLAN_SOURCE_MISMATCH: {reference} 优先级与文档不一致"
                )
            if case.get("title") != source.get("title"):
                errors.append(
                    f"PLAN_SOURCE_MISMATCH: {reference} 标题与文档不一致"
                )
            requirements = case.get("requirements")
            normalized = (
                _normalize_requirement_list(requirements)
                if isinstance(requirements, list)
                else None
            )
            if normalized is None:
                errors.append(
                    f"PLAN_SOURCE_MISMATCH: {reference} requirements 无效"
                )
            else:
                if normalized != [
                    str(item) for item in source.get("requirements") or []
                ]:
                    errors.append(
                        f"PLAN_SOURCE_MISMATCH: {reference} requirements 与文档不一致"
                    )
                if not set(normalized).issubset(target_set):
                    errors.append(
                        f"PLAN_SOURCE_MISMATCH: {reference} 所属需求超出本次范围"
                    )
        if not isinstance(case.get("title"), str) or not str(case.get("title")).strip():
            errors.append(f"PLAN_INVALID: {reference} title 不能为空")
        errors.extend(_validate_case_actions(case, case_id, reference=reference))

    parsed_keys = [
        (str(item.get("documentPath") or "").replace("\\", "/"), str(item.get("id")))
        for item in parsed_cases
    ]
    if parsed_keys != plan_keys:
        errors.append(
            "PLAN_SOURCE_MISMATCH: tc-plan 必须按文档顺序覆盖全部阶段四用例"
        )
    if total_documented != len(cases) and not errors:
        errors.append(
            "PLAN_SOURCE_MISMATCH: 文档用例数之和与计划用例数不一致"
        )
    return errors


def _valid_allowed_capability(item: Any) -> bool:
    if not isinstance(item, Mapping):
        return False
    capability_id = item.get("id")
    method = str(item.get("method") or "").upper()
    path = item.get("path")
    if not isinstance(capability_id, str) or not capability_id.strip():
        return False
    if method not in HTTP_METHODS or not isinstance(path, str) or not path.startswith("/api/"):
        return False
    if capability_id != f"{method} {path}":
        return False
    if item.get("allowed") is not True:
        return False
    if hardline_block_reason(method, path):
        return False
    reasons = item.get("reasons")
    if reasons is not None and (not isinstance(reasons, list) or len(reasons) > 0):
        return False
    fields = item.get("fields")
    query_fields = item.get("queryFields", [])
    if fields is not None and not isinstance(fields, list):
        return False
    if not isinstance(query_fields, list):
        return False
    for field in [*(fields or []), *query_fields]:
        if not isinstance(field, Mapping):
            return False
        if not str(field.get("name") or "").strip():
            return False
    return True


def normalize_capability_set(capabilities: Any) -> CapabilitySet:
    empty = CapabilitySet(index={}, blocked_ids=frozenset(), allowed_count=0)
    if not isinstance(capabilities, Mapping):
        return empty
    allowed_list = capabilities.get("allowed")
    blocked_list = capabilities.get("blocked", [])
    if not isinstance(allowed_list, list):
        return empty
    if blocked_list is None:
        blocked_list = []
    if not isinstance(blocked_list, list):
        return empty
    blocked_ids: set[str] = set()
    for item in blocked_list:
        if (
            isinstance(item, Mapping)
            and isinstance(item.get("id"), str)
            and item["id"].strip()
        ):
            blocked_ids.add(item["id"])
    index: dict[str, dict[str, Any]] = {}
    invalid = False
    for item in allowed_list:
        capability_id = item.get("id") if isinstance(item, Mapping) else None
        if not _valid_allowed_capability(item):
            invalid = True
            if isinstance(capability_id, str) and capability_id.strip():
                blocked_ids.add(capability_id)
            continue
        if capability_id in index:
            invalid = True
            blocked_ids.add(str(capability_id))
            continue
        entry = dict(item)
        entry.setdefault("queryFields", [])
        index[str(capability_id)] = entry
    declared_count = capabilities.get("allowedCount")
    if (
        isinstance(declared_count, bool)
        or not isinstance(declared_count, int)
        or declared_count != len(index)
    ):
        invalid = True
    if invalid:
        return CapabilitySet(
            index={},
            blocked_ids=frozenset(blocked_ids),
            allowed_count=0,
        )
    return CapabilitySet(
        index=index,
        blocked_ids=frozenset(blocked_ids),
        allowed_count=len(index),
    )


def _lookup_variable(name: str, variables: Mapping[str, Any]) -> tuple[bool, Any]:
    if name == "nextBizId" and isinstance(variables, dict):
        base_val = variables.get("bizId")
        next_val = (int(base_val) if isinstance(base_val, (int, str)) and str(base_val).lstrip("-").isdigit() else 0) + 1
        variables["bizId"] = next_val
        variables.setdefault("vars", {})["bizId"] = next_val
        return True, next_val
    if name in variables:
        return True, variables[name]
    parts = name.split(".")
    if parts and parts[0] == "vars" and isinstance(variables.get("vars"), Mapping):
        current: Any = variables["vars"]
        parts = parts[1:]
    else:
        current = variables
    for part in parts:
        if isinstance(current, Mapping) and part in current:
            current = current[part]
            continue
        if isinstance(current, (list, tuple)) and re.fullmatch(r"\d+", part):
            idx = int(part)
            if 0 <= idx < len(current):
                current = current[idx]
                continue
        return False, None
    return True, current


def _stringify_template(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


def resolve_templates(value: Any, variables: Mapping[str, Any]) -> Any:
    if isinstance(value, Mapping):
        return {
            key: resolve_templates(item, variables)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [resolve_templates(item, variables) for item in value]
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    exact = TEMPLATE_RE.fullmatch(stripped)
    if exact:
        found, resolved = _lookup_variable(exact.group(1), variables)
        if not found:
            raise TemplateResolutionError(
                f"TEMPLATE_UNRESOLVED: 未定义模板变量 {exact.group(1)}"
            )
        if isinstance(resolved, Mapping):
            if "id" in resolved:
                return resolved["id"]
            if "key" in resolved:
                return resolved["key"]
        return resolved

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        found, resolved = _lookup_variable(name, variables)
        if not found:
            raise TemplateResolutionError(
                f"TEMPLATE_UNRESOLVED: 未定义模板变量 {name}"
            )
        return _stringify_template(resolved)

    return TEMPLATE_RE.sub(replace, value)


def _origin_tuple(origin: str) -> tuple[str, str, int | None] | None:
    parsed = urllib.parse.urlparse(origin)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    return (parsed.scheme, parsed.hostname.lower(), parsed.port)


MOBILE_VIEWPORT = {"width": 390, "height": 844, "deviceScaleFactor": 3}
DESKTOP_VIEWPORT = {"width": 1600, "height": 900, "deviceScaleFactor": 1}
MOBILE_USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36"
)
DESKTOP_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
AUTO_FINAL_SCREENSHOT_TIMEOUT_MS = 10000


def _app_origin_match_js(app_origin: str, indent: str = "  ") -> list[str]:
    raw_app = str(app_origin or "").strip()
    parsed = urllib.parse.urlparse(raw_app)
    origin_only = (
        f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""
    )
    path_prefix = (parsed.path or "").rstrip("/")
    prefix_json = json.dumps(origin_only + path_prefix, ensure_ascii=False)
    return [
        f"{indent}const APP_PREFIX = {prefix_json};",
        f"{indent}const isAppPage = (u) => {{",
        f"{indent}  if (!APP_PREFIX || !u) return false;",
        f"{indent}  try {{",
        f"{indent}    const parsed = new URL(String(u));",
        f"{indent}    const origin = parsed.origin;",
        f"{indent}    if (!APP_PREFIX.startsWith(origin)) return false;",
        f"{indent}    const basePath = APP_PREFIX.slice(origin.length);",
        f"{indent}    const p = parsed.pathname || '/';",
        f"{indent}    return !basePath || p === basePath || p.startsWith(basePath + '/');",
        f"{indent}  }} catch (e) {{ return false; }}",
        f"{indent}}};",
    ]


def _device_emulation_lines(
    app_origin: str,
    *,
    mode_expr: str,
) -> list[str]:
    mobile_json = json.dumps(MOBILE_VIEWPORT)
    desktop_json = json.dumps(DESKTOP_VIEWPORT)
    lines: list[str] = _app_origin_match_js(app_origin)
    indent = "  "
    lines.append(f"{indent}const modeIsApp = Boolean({mode_expr});")
    lines.append(f"{indent}if (page.cdp) try {{")
    inner = indent + "  "
    lines.extend(
        [
            f"{inner}if (modeIsApp) {{",
            f"{inner}  await page.cdp('Emulation.setDeviceMetricsOverride', {{ ...{mobile_json}, mobile: true, screenWidth: {MOBILE_VIEWPORT['width']}, screenHeight: {MOBILE_VIEWPORT['height']} }});",
            f"{inner}  await page.cdp('Emulation.setTouchEmulationEnabled', {{ enabled: true, maxTouchPoints: 5 }}).catch(() => null);",
            f"{inner}  await page.cdp('Emulation.setEmitTouchEventsForMouse', {{ enabled: true, configuration: 'mobile' }}).catch(() => null);",
            f"{inner}  await page.cdp('Emulation.setUserAgentOverride', {{ userAgent: {json.dumps(MOBILE_USER_AGENT)} }});",
            f"{inner}}} else {{",
            f"{inner}  await page.cdp('Emulation.setTouchEmulationEnabled', {{ enabled: false }}).catch(() => null);",
            f"{inner}  await page.cdp('Emulation.setEmitTouchEventsForMouse', {{ enabled: false }}).catch(() => null);",
            f"{inner}  await page.cdp('Emulation.setDeviceMetricsOverride', {{ ...{desktop_json}, mobile: false, screenWidth: {DESKTOP_VIEWPORT['width']}, screenHeight: {DESKTOP_VIEWPORT['height']} }});",
            f"{inner}  await page.cdp('Emulation.setUserAgentOverride', {{ userAgent: {json.dumps(DESKTOP_USER_AGENT)} }});",
            f"{inner}}}",
            f"{indent}}} catch (err) {{}}",
        ]
    )
    return lines


def _is_mobile_document(document_path: Any) -> bool:
    parts = [p for p in str(document_path or "").replace("\\", "/").split("/") if p]
    return len(parts) >= 2 and parts[0] == "docs" and parts[1].startswith("mobile")


def is_app_page_url(url: Any, app_origin: Any) -> bool:
    """Return True when url belongs to the configured app origin and path prefix."""
    raw_url = str(url or "").strip()
    raw_app = str(app_origin or "").strip()
    if not raw_url or not raw_app:
        return False
    parsed_url = urllib.parse.urlparse(raw_url)
    parsed_app = urllib.parse.urlparse(raw_app)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.hostname:
        return False
    url_origin = _origin_tuple(raw_url)
    app_tuple = _origin_tuple(raw_app)
    if url_origin is None or app_tuple is None or url_origin != app_tuple:
        return False
    app_prefix = parsed_app.path.rstrip("/") or ""
    if not app_prefix:
        return True
    return parsed_url.path == app_prefix or parsed_url.path.startswith(app_prefix + "/")


def _plan_requires_app(plan: Mapping[str, Any]) -> bool:
    for doc in plan.get("documents") or []:
        if isinstance(doc, Mapping):
            parts = [part for part in str(doc.get("path") or "").replace("\\", "/").split("/") if part]
            if len(parts) >= 2 and parts[0] == "docs" and parts[1].startswith("mobile"):
                return True
    for case in plan.get("cases") or []:
        if not isinstance(case, Mapping):
            continue
        for step in case.get("browser") or case.get("browserActions") or case.get("actions") or []:
            if isinstance(step, Mapping) and str(step.get("origin") or "").lower() == "app":
                return True
    return False


def run_requires_app(run_dir: Path) -> bool:
    for filename in ("tc-plan.json", "docs-index.json"):
        candidate = run_dir / filename
        if not candidate.is_file():
            continue
        try:
            payload = read_json(candidate)
        except Exception:
            continue
        if isinstance(payload, dict) and _plan_requires_app(payload):
            return True
    return False


def resolve_browser_url(
    action: Mapping[str, Any],
    environment: TcEnvironment,
) -> str:
    raw = action.get("url")
    path = action.get("path")
    candidate = str(raw).strip() if isinstance(raw, str) and raw.strip() else ""
    if not candidate:
        candidate = str(path or "").strip()
    if not candidate:
        raise PlanValidationError("goto 需要 url 或 path")
    if candidate.startswith("//"):
        raise PlanValidationError("goto 不允许协议相对地址")
    parsed = urllib.parse.urlparse(candidate)
    if parsed.scheme:
        if parsed.scheme not in {"http", "https"}:
            raise PlanValidationError("goto 只允许 http(s) 地址")
        if parsed.username or parsed.password:
            raise PlanValidationError("goto 地址不得包含凭据")
        url = candidate
    else:
        base_url = (
            environment.app_origin
            if str(action.get("origin") or "").lower() == "app"
            else environment.web_origin
        )
        if not base_url:
            raise PlanValidationError("测试环境缺少可用 origin")
        try:
            url = join_test_base_url(base_url, candidate)
        except TcEnvironmentError as exc:
            raise PlanValidationError(str(exc)) from exc
    parsed_url = urllib.parse.urlparse(url)
    candidate_origin = _origin_tuple(url)
    allowed_origins = {
        origin
        for origin in (
            _origin_tuple(environment.web_origin),
            _origin_tuple(environment.app_origin),
        )
        if origin is not None
    }
    if (
        parsed_url.scheme not in {"http", "https"}
        or candidate_origin is None
        or candidate_origin not in allowed_origins
    ):
        raise PlanValidationError("goto 只允许访问测试环境配置的 origin")
    return url


def _timeout_ms(action: Mapping[str, Any], default_ms: int) -> int:
    value = action.get("timeout", default_ms)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return default_ms
    return min(int(value), 600_000)


def normalize_browser_action(
    action: Mapping[str, Any],
    *,
    environment: TcEnvironment,
    variables: Mapping[str, Any],
    timeout_ms: int,
    screenshot_path: Path | None = None,
    default_origin: str = "web",
) -> dict[str, Any]:
    validate_browser_action(action)
    kind = _canonical_action_type(action.get("type") or action.get("action"))
    normalized: dict[str, Any] = {"type": kind}
    target = _action_target(action)
    if kind == "goto":
        url_action = dict(action)
        if isinstance(action.get("url"), str):
            url_action["url"] = resolve_templates(action["url"], variables)
        if isinstance(action.get("path"), str):
            url_action["path"] = resolve_templates(action["path"], variables)
        if not str(url_action.get("origin") or "").strip():
            url_action["origin"] = "app" if default_origin == "app" else "web"
        normalized["url"] = resolve_browser_url(url_action, environment)
        normalized["timeout"] = _timeout_ms(action, timeout_ms)
    elif kind == "fill":
        normalized["target"] = resolve_templates(target, variables)
        value = resolve_templates(action.get("value"), variables)
        if isinstance(value, (Mapping, list)):
            value = json.dumps(value, ensure_ascii=False)
        normalized["value"] = _stringify_template(value)
        normalized["timeout"] = _timeout_ms(action, timeout_ms)
    elif kind == "click":
        normalized["target"] = resolve_templates(target, variables)
        normalized["timeout"] = _timeout_ms(action, timeout_ms)
    elif kind == "select":
        normalized["target"] = resolve_templates(target, variables)
        for key in ("value", "label", "values"):
            if key in action:
                normalized[key] = resolve_templates(action[key], variables)
        normalized["timeout"] = _timeout_ms(action, timeout_ms)
    elif kind == "wait":
        if "ms" in action:
            normalized["ms"] = int(action["ms"])
        elif isinstance(action.get("url"), str) and str(action.get("url")).strip():
            resolved_url = resolve_templates(action["url"], variables)
            normalized["url"] = resolve_browser_url(
                {"url": resolved_url, "origin": action.get("origin")},
                environment,
            )
            normalized["timeout"] = _timeout_ms(action, timeout_ms)
        else:
            normalized["target"] = resolve_templates(target, variables)
            normalized["state"] = str(action.get("state") or "visible")
            normalized["timeout"] = _timeout_ms(action, timeout_ms)
    elif kind == "press":
        normalized["key"] = resolve_templates(action["key"], variables)
        if target:
            normalized["target"] = resolve_templates(target, variables)
            normalized["timeout"] = _timeout_ms(action, timeout_ms)
    elif kind == "snapshot":
        normalized["scope"] = (
            "full_page"
            if action.get("scope") == "full_page" or action.get("fullPage") is True
            else "viewport"
        )
    elif kind == "screenshot":
        if screenshot_path is None:
            raise PlanValidationError("截图动作缺少证据文件路径")
        normalized["path"] = str(Path(screenshot_path).resolve())
        normalized["fullPage"] = bool(action.get("fullPage") is True)
        if action.get("name"):
            normalized["name"] = str(action["name"])
    elif kind == "assertText":
        if target:
            resolved_target = resolve_templates(target, variables)
            _validate_assert_text_target(str(resolved_target))
            normalized["target"] = resolved_target
        contains = None
        for key in ("contains", "expected", "text"):
            if action.get(key) is not None:
                contains = action[key]
                break
        if contains is not None:
            normalized["contains"] = resolve_templates(contains, variables)
        if action.get("equals") is not None:
            normalized["equals"] = resolve_templates(action["equals"], variables)
        if action.get("notContains") is not None:
            normalized["notContains"] = resolve_templates(
                action["notContains"], variables
            )
        normalized["timeout"] = _timeout_ms(action, timeout_ms)
    elif kind == "assertSelector":
        normalized["target"] = resolve_templates(target, variables)
        normalized["state"] = str(action.get("state") or "visible")
        normalized["timeout"] = _timeout_ms(action, timeout_ms)
    elif kind == "fillQueryField":
        normalized["label"] = str(resolve_templates(action["label"], variables))
        value = resolve_templates(action.get("value"), variables)
        if isinstance(value, list):
            normalized["value"] = [_stringify_template(v) for v in value]
        else:
            normalized["value"] = _stringify_template(value)
        normalized["timeout"] = _timeout_ms(action, timeout_ms)
    elif kind == "selectQueryOption":
        normalized["label"] = str(resolve_templates(action["label"], variables))
        if "option" in action:
            opt = resolve_templates(action["option"], variables)
            normalized["option"] = _stringify_template(opt) if opt is not None else ""
        normalized["openOnly"] = bool(action.get("openOnly") is True)
        normalized["closeDropdown"] = bool(action.get("closeDropdown") is True)
        if action.get("as"):
            normalized["as"] = str(action["as"])
        normalized["timeout"] = _timeout_ms(action, timeout_ms)
    elif kind == "clickDialogButton":
        normalized["buttonText"] = str(resolve_templates(action.get("buttonText") or action.get("text") or "", variables))
        normalized["timeout"] = _timeout_ms(action, timeout_ms)
    elif kind == "fillDateRange":
        normalized["label"] = str(resolve_templates(action.get("label") or "创建日期", variables))
        val = resolve_templates(action.get("value"), variables)
        normalized["value"] = [str(val[0]), str(val[1])]
        normalized["timeout"] = _timeout_ms(action, timeout_ms)
    elif kind == "clickText":
        normalized["text"] = str(resolve_templates(action["text"], variables))
        if action.get("scope"):
            normalized["scope"] = str(action["scope"])
        normalized["timeout"] = _timeout_ms(action, timeout_ms)
    elif kind == "clickRowButton":
        normalized["rowCode"] = str(resolve_templates(action["rowCode"], variables))
        normalized["buttonText"] = str(resolve_templates(action["buttonText"], variables))
        if action.get("codeColumn"):
            normalized["codeColumn"] = str(action["codeColumn"])
        if "confirm" in action:
            normalized["confirm"] = bool(action["confirm"])
        if "expectDialog" in action:
            normalized["expectDialog"] = bool(action["expectDialog"])
        if action.get("saveAs"):
            normalized["saveAs"] = str(action["saveAs"])
        normalized["timeout"] = _timeout_ms(action, timeout_ms)
    elif kind == "extract":
        normalized["as"] = str(action["as"])
        normalized["mode"] = str(action.get("mode") or "text")
        if target:
            normalized["target"] = resolve_templates(target, variables)
        if action.get("rowCode") is not None:
            normalized["rowCode"] = str(resolve_templates(action["rowCode"], variables))
        if action.get("codeColumn"):
            normalized["codeColumn"] = str(action["codeColumn"])
        if action.get("scope"):
            normalized["scope"] = str(resolve_templates(action["scope"], variables))
        if action.get("column"):
            normalized["column"] = str(resolve_templates(action["column"], variables))
        normalized["timeout"] = _timeout_ms(action, timeout_ms)
    elif kind == "setVar":
        normalized["name"] = str(action["name"])
        if "value" in action:
            normalized["value"] = resolve_templates(action["value"], variables)
        elif action.get("from"):
            src_name = str(action["from"])
            fnd, val = _lookup_variable(src_name, variables)
            normalized["value"] = val if fnd else None
        normalized["fromExpr"] = str(action["from"]) if action.get("from") else ""
    elif kind == "assertVar":
        normalized["name"] = str(action["name"])
        if "field" in action:
            normalized["field"] = str(action["field"])
        for key in VAR_ASSERTION_KEYS:
            if key in action:
                val = resolve_templates(action[key], variables)
                if key in ("numEquals", "numNotEquals") and isinstance(val, str):
                    m_delta = re.fullmatch(r"([+-]\d+(?:\.\d+)?)", val.strip())
                    if m_delta and action.get("base"):
                        bfound, bval = _lookup_variable(str(action["base"]), variables)
                        try:
                            bnum = float(bval)
                            val = bnum + float(m_delta.group(1))
                        except (TypeError, ValueError):
                            pass
                normalized[key] = val
        if action.get("note"):
            normalized["note"] = str(action["note"])
        if action.get("allowMissing") is True:
            normalized["allowMissing"] = True
    elif kind == "apiRequest":
        method = str(action.get("method") or "POST").upper()
        normalized["method"] = method
        normalized["path"] = str(resolve_templates(action["path"], variables))
        if "query" in action and action["query"] is not None:
            normalized["query"] = resolve_templates(action["query"], variables)
        if "body" in action and action["body"] is not None:
            normalized["body"] = resolve_templates(action["body"], variables)
        if "requests" in action:
            normalized["requests"] = resolve_templates(action["requests"], variables)
        if "concurrency" in action:
            normalized["concurrency"] = int(action["concurrency"])
        if action.get("saveAs"):
            normalized["saveAs"] = str(action["saveAs"])
        if action.get("expectBusinessError") is True:
            normalized["expectBusinessError"] = True
            if action.get("expectBusinessErrorCode") is False:
                normalized["expectBusinessErrorCode"] = False
        normalized["timeout"] = min(_timeout_ms(action, timeout_ms), max(1000, timeout_ms))
    return normalized


def _new_owned_registry() -> dict[str, set[str]]:
    return {
        "task_ids": set(),
        "task_codes": set(),
        "source_ids": set(),
        "source_codes": set(),
        "area_ids": set(),
        "position_ids": set(),
        "container_ids": set(),
        "storage_ids": set(),
        "owned_area_ids": set(),
        "owned_position_ids": set(),
        "all_ids": set(),
        "all_codes": set(),
        "reused_ids": set(),
        "reused_codes": set(),
    }


OWNED_CREATED_ID_KEYS = (
    "all_ids",
    "area_ids",
    "position_ids",
    "container_ids",
    "storage_ids",
    "owned_area_ids",
    "owned_position_ids",
)
OWNED_CREATED_CODE_KEYS = (
    "all_codes",
    "task_codes",
)


def _owned_created_ids(owned: Mapping[str, set[str]]) -> set[str]:
    ids: set[str] = set()
    for key in OWNED_CREATED_ID_KEYS:
        values = owned.get(key) or set()
        if not isinstance(values, (set, list, tuple)):
            continue
        for item in values:
            text = str(item).strip()
            if text:
                ids.add(text)
    return ids


def _owned_created_codes(owned: Mapping[str, set[str]]) -> set[str]:
    codes: set[str] = set()
    for key in OWNED_CREATED_CODE_KEYS:
        values = owned.get(key) or set()
        if not isinstance(values, (set, list, tuple)):
            continue
        for item in values:
            text = str(item).strip()
            if text:
                codes.add(text)
    return codes


def _register_created_entity_ids(
    entity: Mapping[str, Any],
    owned: dict[str, set[str]],
    *,
    entity_kind: str = "",
) -> None:
    """Register ONLY entities this call actually created; never treat FKs like areaId/warehouseId as owned."""
    own_id = entity.get("id")
    if own_id is not None and str(own_id).strip():
        text = str(own_id).strip()
        owned["all_ids"].add(text)
        if entity_kind == "area" or (not entity_kind and "areaCode" in entity and "positionCode" not in entity):
            owned["area_ids"].add(text)
            owned["owned_area_ids"].add(text)
        elif entity_kind == "position" or (not entity_kind and "positionCode" in entity):
            owned["position_ids"].add(text)
            owned["owned_position_ids"].add(text)
        elif entity_kind == "container" or (not entity_kind and "containerCode" in entity):
            owned["container_ids"].add(text)
    for key in ("taskId", "storageId", "billId", "orderId"):
        val = entity.get(key)
        if val is not None and str(val).strip():
            owned["all_ids"].add(str(val).strip())
    code_keys = ("code", "taskCode", "areaCode", "positionCode", "containerCode", "billCode", "orderCode")
    for key in code_keys:
        val = entity.get(key)
        if val is not None and str(val).strip():
            text = str(val).strip()
            owned["all_codes"].add(text)
            if key in {"code", "taskCode"}:
                owned["task_codes"].add(text)


def _entity_kind_for_path(path: str, body: Mapping[str, Any] | None = None) -> str:
    low = str(path or "").lower()
    if re.search(r"/(area)/(add|create|save)$", low):
        return "area"
    if re.search(r"/(position)/(add|create|save)$", low):
        return "position"
    if re.search(r"/(container)/(add|create|save)$", low):
        return "container"
    return ""


def _store_variable(variables: dict[str, Any], name: str, value: Any) -> None:
    variables[name] = value
    if "." not in name:
        variables.setdefault("vars", {})[name] = value


def _register_storage_ids(payload: Any, owned: dict[str, set[str]]) -> None:
    candidates: list[Any] = []
    if isinstance(payload, Mapping):
        data = payload.get("data")
        if isinstance(data, list):
            candidates.extend(data)
        elif isinstance(data, Mapping):
            candidates.append(data)
    elif isinstance(payload, list):
        candidates.extend(payload)
    for item in candidates:
        if isinstance(item, Mapping):
            sid = item.get("storageId") or item.get("storage_id")
            if sid is not None and str(sid).strip():
                owned["storage_ids"].add(str(sid).strip())



def _register_owned_descendant_tasks(payload: Any, owned: dict[str, set[str]]) -> None:
    records: list[Any] = []
    if isinstance(payload, Mapping):
        data = payload.get("data")
        if isinstance(data, Mapping):
            for key in ("records", "list", "rows"):
                if isinstance(data.get(key), list):
                    records.extend(data.get(key) or [])
                    break
            else:
                records.append(data)
        elif isinstance(data, list):
            records.extend(data)
        if isinstance(payload.get("body"), Mapping) or isinstance(payload.get("body"), list):
            _register_owned_descendant_tasks(payload.get("body"), owned)
    elif isinstance(payload, list):
        records.extend(payload)
    for rec in records:
        if not isinstance(rec, Mapping):
            continue
        rid = str(rec.get("id") or "").strip()
        rcode = str(rec.get("code") or rec.get("taskCode") or "").strip()
        src_code = str(rec.get("sourceBusinessCode") or "").strip()
        src_id = str(rec.get("sourceBusinessId") or "").strip()
        linked = (
            (src_code and src_code in owned["task_codes"])
            or (src_id and src_id in owned["task_ids"])
            or (rcode and rcode in owned["task_codes"])
            or (src_code and src_code in owned.get("source_codes", set()))
            or (src_id and src_id in owned.get("source_ids", set()))
        )
        if linked:
            if rid:
                owned["task_ids"].add(rid)
            if rcode:
                owned["task_codes"].add(rcode)


def _register_owned_create_sources(
    action: Mapping[str, Any],
    owned: dict[str, set[str]],
) -> None:
    path = str(action.get("path") or "")
    if not path.endswith(("/shelf-recycle/create", "/loading-delivery/create", "/outbound-review/create")):
        return
    bodies: list[Any] = []
    if isinstance(action.get("body"), list):
        bodies.extend(action["body"])
    elif isinstance(action.get("body"), Mapping):
        bodies.append(action["body"])
    for item in action.get("requests") or []:
        if isinstance(item, Mapping) and isinstance(item.get("body"), Mapping):
            bodies.append(item["body"])
    for item in bodies:
        if not isinstance(item, Mapping):
            continue
        src_id = item.get("sourceBusinessId")
        src_code = item.get("sourceBusinessCode")
        if src_id is not None and str(src_id).strip():
            owned.setdefault("source_ids", set()).add(str(src_id).strip())
        if src_code is not None and str(src_code).strip():
            owned.setdefault("source_codes", set()).add(str(src_code).strip())

def _short_value(value: Any, limit: int = 500) -> str:
    try:
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(value)
    if len(text) > limit:
        return text[:limit] + f"...(共{len(text)}字符)"
    return text


def _loose_equal(actual: Any, expected: Any) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return actual is expected or actual == expected
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        return actual == expected
    if actual is None or expected is None:
        return actual is expected or (actual in (None, "") and expected in (None, ""))
    return actual == expected or str(actual) == str(expected)


def evaluate_var_assertion(
    found: bool,
    raw_actual: Any,
    assertion: Mapping[str, Any],
) -> tuple[bool, Any, str]:
    name = str(assertion.get("name") or "")
    if not found:
        if assertion.get("allowMissing") is True:
            return True, None, ""
        return False, None, f"assertVar 变量不存在: {name}"
    actual = raw_actual
    field = assertion.get("field")
    if field:
        def project(source: Any, dotted: str) -> Any:
            cur: Any = source
            for part in str(dotted).split("."):
                if isinstance(cur, Mapping) and part in cur:
                    cur = cur[part]
                elif isinstance(cur, (list, tuple)) and re.fullmatch(r"\d+", part):
                    idx = int(part)
                    cur = cur[idx] if 0 <= idx < len(cur) else None
                else:
                    return None
            return cur

        if isinstance(actual, list):
            actual = [project(item, str(field)) for item in actual]
        else:
            actual = project(actual, str(field))

    failures: list[str] = []

    def eq(a: Any, b: Any) -> bool:
        if isinstance(a, list) and isinstance(b, list):
            return len(a) == len(b) and all(eq(x, y) for x, y in zip(a, b))
        return _loose_equal(a, b)

    def contains(actual_val: Any, needle: Any) -> bool:
        if isinstance(actual_val, str):
            return str(needle) in actual_val
        if isinstance(actual_val, list):
            return any(eq(item, needle) or (isinstance(item, str) and str(needle) in item) for item in actual_val)
        if isinstance(actual_val, Mapping):
            return str(needle) in json.dumps(actual_val, ensure_ascii=False)
        return str(needle) in str(actual_val)

    if "equals" in assertion and not eq(actual, assertion["equals"]):
        failures.append("equals 不相等")
    if "notEquals" in assertion and eq(actual, assertion["notEquals"]):
        failures.append("notEquals 相等")
    if "contains" in assertion and not contains(actual, assertion["contains"]):
        failures.append("contains 未命中")
    if "notContains" in assertion and contains(actual, assertion["notContains"]):
        failures.append("notContains 命中了禁止内容")
    if "lengthEquals" in assertion:
        try:
            if len(actual) != int(assertion["lengthEquals"]):
                failures.append("lengthEquals 不满足")
        except TypeError:
            failures.append(f"变量无长度（{type(actual).__name__}）")
    if "lengthMin" in assertion:
        try:
            if len(actual) < int(assertion["lengthMin"]):
                failures.append(f"长度小于 lengthMin={assertion['lengthMin']}")
        except TypeError:
            failures.append(f"变量无长度（{type(actual).__name__}）")
    if "lengthMax" in assertion:
        try:
            if len(actual) > int(assertion["lengthMax"]):
                failures.append(f"长度大于 lengthMax={assertion['lengthMax']}")
        except TypeError:
            failures.append(f"变量无长度（{type(actual).__name__}）")
    if "everyEquals" in assertion:
        if not isinstance(actual, list) or not all(eq(item, assertion["everyEquals"]) for item in actual):
            failures.append("everyEquals 不满足（非数组或存在不等项）")
    if "everyContains" in assertion:
        if not isinstance(actual, list) or not all(
            isinstance(item, str) and str(assertion["everyContains"]) in item for item in actual
        ):
            failures.append("everyContains 不满足")
    if "orderedEquals" in assertion:
        if not isinstance(actual, list) or not isinstance(assertion["orderedEquals"], list) or not eq(actual, assertion["orderedEquals"]):
            failures.append("orderedEquals 顺序或内容不一致")
    if "regex" in assertion:
        if not re.search(str(assertion["regex"]), "" if actual is None else str(actual)):
            failures.append("regex 不匹配")
    if "allMatchRegex" in assertion:
        if not isinstance(actual, list) or not all(
            re.search(str(assertion["allMatchRegex"]), "" if item is None else str(item))
            for item in actual
        ):
            failures.append("allMatchRegex 存在不匹配项")
    if assertion.get("notEmpty") is True and (actual is None or actual == "" or actual == [] or actual == {}):
        failures.append("notEmpty 不满足（值为空）")
    if assertion.get("isEmpty") is True and not (actual is None or actual == "" or actual == [] or actual == {}):
        failures.append("isEmpty 不满足（值非空）")
    if "numEquals" in assertion or "numNotEquals" in assertion:
        try:
            num = float(actual)
            if "numEquals" in assertion and abs(num - float(assertion["numEquals"])) > 1e-6:
                failures.append(f"numEquals 不满足（期望 {assertion['numEquals']}）")
            if "numNotEquals" in assertion and abs(num - float(assertion["numNotEquals"])) <= 1e-6:
                failures.append(f"numNotEquals 不满足（不应为 {assertion['numNotEquals']}）")
        except (TypeError, ValueError):
            failures.append("数值比较失败（实际值非数字）")
    if assertion.get("everyNotEmpty") is True:
        if not isinstance(actual, list) or not actual or not all(item not in (None, "", [], {}) for item in actual):
            failures.append("everyNotEmpty 不满足")
    if "greaterThan" in assertion or "greaterOrEqual" in assertion:
        try:
            num = float(actual)
            if "greaterThan" in assertion and not num > float(assertion["greaterThan"]):
                failures.append(f"未大于 {assertion['greaterThan']}")
            if "greaterOrEqual" in assertion and not num >= float(assertion["greaterOrEqual"]):
                failures.append(f"未大于等于 {assertion['greaterOrEqual']}")
        except (TypeError, ValueError):
            failures.append("数值比较失败（实际值非数字）")

    if failures:
        return False, actual, "assertVar[" + name + "] " + "、".join(failures)
    return True, actual, ""


def _is_safe_int_id(value: Any) -> bool:
    text = str(value or "").strip()
    return bool(re.fullmatch(r"\d{1,18}", text)) and int(text) > 0


def _assert_id_owned(value: Any, owned: set[str], label: str) -> str | None:
    text = str(value if value is not None else "").strip()
    if not text or not re.fullmatch(r"-?\d+", text):
        return None
    num = int(text)
    if num <= 0:
        return None
    if num > 9_223_372_036_854_775_807:
        return None
    if num >= 9_000_000_000_000_000_000:
        return None
    if text not in owned:
        return f"OWNERSHIP_CHECK_FAILED: {label}={text} 不是本次运行创建并登记的对象"
    return None


def _assert_code_owned(value: Any, owned_codes: set[str], label: str) -> str | None:
    text = str(value if value is not None else "").strip()
    if text not in owned_codes:
        return f"OWNERSHIP_CHECK_FAILED: {label}={text or '(空)'} 不是本次运行创建的任务编码"
    return None


TERMINAL_ID_KEY_RE = re.compile(r"^(?:id|ids|.*id|.*ids)$", re.IGNORECASE)
TERMINAL_CODE_KEY_RE = re.compile(r"^(?:code|codes|taskCode|billCode|orderCode|codeList)$", re.IGNORECASE)


def _collect_terminal_targets(value: Any) -> tuple[list[str], list[str]]:
    ids: list[str] = []
    codes: list[str] = []

    def walk(node: Any, depth: int = 0) -> None:
        if depth > 6:
            return
        if isinstance(node, Mapping):
            for key, item in node.items():
                norm = str(key).strip()
                norm_flat = re.sub(r"[\s_\-]", "", norm).lower()
                if norm_flat == "tenantid":
                    continue
                if TERMINAL_CODE_KEY_RE.fullmatch(norm):
                    items = item if isinstance(item, (list, tuple)) else [item]
                    for val in items:
                        if isinstance(val, (str, int)) and not isinstance(val, bool) and str(val).strip():
                            codes.append(str(val).strip())
                    continue
                if TERMINAL_ID_KEY_RE.fullmatch(norm):
                    items = item if isinstance(item, (list, tuple)) else [item]
                    for val in items:
                        if isinstance(val, (str, int)) and not isinstance(val, bool) and str(val).strip():
                            ids.append(str(val).strip())
                    continue
                if isinstance(item, (Mapping, list, tuple)):
                    walk(item, depth + 1)
        elif isinstance(node, (list, tuple)):
            for item in node:
                walk(item, depth + 1)

    walk(value)
    return ids, codes


def _terminal_url_targets(path: str) -> list[str]:
    parts = [seg for seg in str(path or "").rstrip("/").split("/") if seg]
    found: list[str] = []
    for seg in parts[1:]:
        if seg.isdigit() and len(seg) >= 3:
            found.append(seg)
    return found


def validate_api_request_ownership(
    action: Mapping[str, Any],
    owned: Mapping[str, set[str]],
    *,
    method_name: str = "",
) -> str | None:
    method = str(action.get("method") or "POST").upper()
    path = str(action.get("path") or "")
    specs: list[tuple[Any, Any]] = []
    if isinstance(action.get("requests"), list) and action["requests"]:
        for item in action["requests"]:
            if isinstance(item, Mapping):
                specs.append((item.get("query") if item.get("query") is not None else action.get("query"), item.get("body") if item.get("body") is not None else action.get("body")))
    if not specs:
        specs.append((action.get("query"), action.get("body")))

    for query, body in specs:
        hardline = hardline_block_reason(method, path, body=body, query=query, method_name=method_name)
        if hardline:
            return f"API_HARDCORE_BLOCKED: {method} {path} 命中非业务硬红线 ({hardline})"

    if not is_terminal_api(method, path, method_name=method_name):
        return None

    created_ids = _owned_created_ids(owned)
    created_codes = _owned_created_codes(owned)
    url_targets = _terminal_url_targets(path)
    for query, body in specs:
        q_ids, q_codes = _collect_terminal_targets(query)
        b_ids, b_codes = _collect_terminal_targets(body)
        target_ids = [*q_ids, *b_ids, *url_targets]
        target_codes = [*q_codes, *b_codes]
        if not target_ids and not target_codes:
            return (
                f"TERMINAL_TARGET_REQUIRED: {method} {path} 属于删除/取消/作废/关闭类终结操作，"
                "必须在 query/body 或路径中显式指定目标对象 ID（且为本次自建）"
            )
        for tid in target_ids:
            if str(tid) not in created_ids and str(tid) not in (owned.get("all_ids") or set()):
                return (
                    f"OWNERSHIP_CHECK_FAILED: 终结类接口 {method} {path} 的目标 ID={tid} "
                    "不是本条用例本次 API 新建的对象（已有数据或 reused 对象禁止删除/取消/作废）"
                )
        for tcode in target_codes:
            if str(tcode) not in created_codes:
                return (
                    f"OWNERSHIP_CHECK_FAILED: 终结类接口 {method} {path} 的目标编码={tcode} "
                    "不是本条用例本次 API 新建的对象"
                )
    return None


def json_subset_matches(actual: Any, expected: Any) -> bool:
    if isinstance(expected, Mapping):
        if not isinstance(actual, Mapping):
            return False
        return all(
            key in actual and json_subset_matches(actual[key], value)
            for key, value in expected.items()
        )
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(actual) != len(expected):
            return False
        return all(
            json_subset_matches(actual_item, expected_item)
            for actual_item, expected_item in zip(actual, expected)
        )
    if isinstance(expected, bool) or isinstance(actual, bool):
        return isinstance(expected, bool) and isinstance(actual, bool) and actual == expected
    return actual == expected


def evaluate_api_assertion(
    response: Mapping[str, Any],
    assertion: Mapping[str, Any],
) -> tuple[bool, str]:
    status = response.get("status")
    expected_status = assertion.get("expectStatus", 200)
    allowed = expected_status if isinstance(expected_status, list) else [expected_status]
    if not isinstance(status, int) or isinstance(status, bool) or status not in allowed:
        return False, f"API 断言状态码不符: 实际 {status!r}，预期 {allowed}"
    payload = response.get("json")
    if "expectJson" in assertion and not json_subset_matches(
        payload, assertion.get("expectJson")
    ):
        return False, "API 断言响应 JSON 不匹配预期"
    if "expectSuccess" in assertion and isinstance(payload, Mapping):
        if payload.get("success") is not assertion.get("expectSuccess"):
            return False, f"API 断言 success 不符: 实际 {payload.get('success')!r}，预期 {assertion.get('expectSuccess')!r}"
    if "expectMessageContains" in assertion:
        messages = []
        if isinstance(payload, Mapping):
            if payload.get("message"):
                messages.append(str(payload.get("message")))
            for err in payload.get("errors") or []:
                if isinstance(err, Mapping) and err.get("message"):
                    messages.append(str(err.get("message")))
        joined = " | ".join(messages)
        if str(assertion["expectMessageContains"]) not in joined:
            return False, f"API 断言错误文案不符: 预期包含 {assertion['expectMessageContains']!r}，实际 {joined!r}"
    if "expectContains" in assertion:
        serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        needle = str(assertion.get("expectContains"))
        if needle not in serialized:
            return False, f"API 断言响应未包含文本: {needle}"
    return True, ""


def _db_row_matches(
    row: Mapping[str, Any],
    expected: Mapping[str, Any],
) -> bool:
    for key, value in expected.items():
        if key not in row:
            return False
        actual = row.get(key)
        if actual is None:
            actual_text = ""
        else:
            actual_text = str(actual)
        if value is None:
            if actual not in (None, "", "NULL"):
                return False
        elif actual_text != str(value):
            return False
    return True


def evaluate_db_assertion(
    rows: Sequence[Mapping[str, Any]],
    assertion: Mapping[str, Any],
) -> tuple[bool, str]:
    row_list = list(rows)
    if "expectEmpty" in assertion:
        expected_empty = bool(assertion.get("expectEmpty"))
        if (len(row_list) == 0) != expected_empty:
            return False, f"DB 断言 expectEmpty={expected_empty} 不满足，实际 {len(row_list)} 行"
    for key in ("expectRowCount", "expectRows"):
        if key in assertion and len(row_list) != int(assertion[key]):
            return False, f"DB 断言 {key}={assertion[key]} 不满足，实际 {len(row_list)} 行"
    if "expectMinRows" in assertion and len(row_list) < int(assertion["expectMinRows"]):
        return False, f"DB 断言 expectMinRows={assertion['expectMinRows']} 不满足"
    if "expectMaxRows" in assertion and len(row_list) > int(assertion["expectMaxRows"]):
        return False, f"DB 断言 expectMaxRows={assertion['expectMaxRows']} 不满足"
    if "expectFirst" in assertion:
        expected = assertion["expectFirst"]
        if not row_list or not _db_row_matches(row_list[0], expected):
            return False, "DB 断言 expectFirst 首行不匹配"
    if "expectContains" in assertion:
        expected = assertion["expectContains"]
        if not any(_db_row_matches(row, expected) for row in row_list):
            return False, "DB 断言 expectContains 未命中任何行"
    return True, ""


def redact_text(
    environment: TcEnvironment,
    text: Any,
    extra_secrets: Sequence[str] = (),
) -> str:
    secrets = environment.secret_values(extra_secrets=extra_secrets)
    value = environment.redact(str(text), extra_secrets=extra_secrets)
    return redact_evidence_text(value, extra_secrets=secrets)


def _redact_value(
    environment: TcEnvironment,
    value: Any,
    extra_secrets: Sequence[str] = (),
) -> Any:
    return redact_evidence_value(
        value,
        extra_secrets=environment.secret_values(extra_secrets=extra_secrets),
    )


def _replace_text_values(
    value: Any,
    replacements: Sequence[tuple[str, str]],
) -> Any:
    if isinstance(value, str):
        result = value
        for source, target in replacements:
            if source and source in result:
                result = result.replace(source, target)
        return result
    if isinstance(value, Mapping):
        return {
            key: _replace_text_values(item, replacements)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [
            _replace_text_values(item, replacements)
            for item in value
        ]
    return value


def format_duration(seconds: float) -> str:
    total = max(0.0, float(seconds))
    if total < 60:
        return f"{total:.1f}s"
    whole = int(round(total))
    if whole >= 3600:
        return f"{whole // 3600:02d}:{(whole % 3600) // 60:02d}:{whole % 60:02d}"
    return f"{whole // 60:02d}:{whole % 60:02d}"


def _build_runtime_variables(
    environment: TcEnvironment,
    *,
    run_id: str,
    object_prefix: str,
    session: str,
    case_id: str,
    doc_id: str = "",
    document_path: str = "",
) -> dict[str, Any]:
    env_variables = {
        "webOrigin": environment.web_origin,
        "appOrigin": environment.app_origin,
        "companyName": environment.company_name,
        "phone": environment.user_phone,
    }
    result = {
        "runId": run_id,
        "objectPrefix": object_prefix,
        "session": session,
        "caseId": case_id,
        "docId": doc_id,
        "documentPath": document_path,
        "env": env_variables,
    }
    default_warehouse_id = str(
        (getattr(environment, "transfer_task", {}) or {}).get("warehouse_id") or ""
    ).strip()
    result["warehouseId"] = default_warehouse_id
    result["caseWarehouseId"] = default_warehouse_id
    result["vars"] = dict(result)
    return result


def _extract_created_identifier(payload: Any, fallback: str) -> str:
    if isinstance(payload, Mapping):
        data = payload.get("data")
        if isinstance(data, Mapping):
            for key in ("id", "ID"):
                value = data.get(key)
                if value is not None and str(value).strip():
                    return str(value)
        elif isinstance(data, (str, int)) and not isinstance(data, bool):
            if str(data).strip():
                return str(data)
        for key in ("id", "ID"):
            value = payload.get(key)
            if value is not None and str(value).strip():
                return str(value)
    return fallback


def _contains_template_value(value: Any, needle: str) -> bool:
    if isinstance(value, str):
        return needle in value
    if isinstance(value, Mapping):
        return any(_contains_template_value(item, needle) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_template_value(item, needle) for item in value)
    if value is None or isinstance(value, bool):
        return False
    return needle in str(value)


def _normalize_menu_path(menu_url: Any) -> str:
    path = str(menu_url or "/")
    if not path.startswith("/"):
        path = "/" + path
    path = re.sub(r"/{2,}", "/", path)
    if len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    return path


def _find_menu_context(menus: Any, current_menu_url: str) -> dict[str, str] | None:
    matched: dict[str, str] | None = None
    matched_length = -1

    def walk(items: Any) -> None:
        nonlocal matched, matched_length
        if not isinstance(items, list):
            return
        for item in items:
            if not isinstance(item, Mapping):
                continue
            menu_url = _normalize_menu_path(item.get("menuUrl"))
            is_matched = current_menu_url == menu_url or current_menu_url.startswith(
                menu_url + "/"
            )
            menu_token = item.get("menuToken")
            if menu_token and is_matched and len(menu_url) > matched_length:
                matched = {
                    "menu_url": menu_url,
                    "menu_token": str(menu_token),
                }
                matched_length = len(menu_url)
            children = item.get("childList")
            if isinstance(children, list) and children:
                walk(children)

    walk(menus)
    return matched


def select_menu_context(
    user_info: Any,
    pathname: Any,
) -> tuple[str, str, str]:
    current = _normalize_menu_path(pathname)
    if not isinstance(user_info, Mapping):
        return "", "", "USER_INFO_MISSING"
    sources: list[Any] = []
    if isinstance(user_info.get("menuList"), list):
        sources.append(user_info.get("menuList"))
    app_list = user_info.get("appList")
    if isinstance(app_list, list):
        for app in app_list:
            if isinstance(app, Mapping) and isinstance(app.get("menuList"), list):
                sources.append(app.get("menuList"))
    for menus in sources:
        context = _find_menu_context(menus, current)
        if context is not None:
            return context["menu_url"], context["menu_token"], ""
    return "", "", "MENU_CONTEXT_NOT_FOUND"


def _normalize_ui_login_result(result: Any) -> UiLoginResult:
    if isinstance(result, UiLoginResult):
        return result
    if isinstance(result, Mapping):
        token = str(
            result.get("token")
            or result.get("accessToken")
            or result.get("access_token")
            or ""
        ).strip()
        menu_url = str(
            result.get("menu_url")
            or result.get("menuUrl")
            or ""
        ).strip()
        menu_token = str(
            result.get("menu_token")
            or result.get("menuToken")
            or ""
        ).strip()
        menu_error = str(
            result.get("menu_error")
            or result.get("menuError")
            or ""
        ).strip()
        return UiLoginResult(
            token=token,
            menu_url=menu_url,
            menu_token=menu_token,
            menu_error=menu_error,
        )
    return UiLoginResult(token=str(result or "").strip())


def _marker_payload(
    stdout: str,
    stderr: str,
    marker: str,
) -> tuple[dict[str, Any] | None, str]:
    """Find the last marker line in either stream.

    Real ``ego-browser nodejs`` writes script ``console.log`` output to
    stderr, while custom command adapters print to stdout. Both are valid.
    """

    combined = (stderr or "") + ("\n" + stdout if (stdout or "").strip() else "")
    for text in (stdout or "", stderr or ""):
        for line in reversed(text.splitlines()):
            if not line.startswith(marker):
                continue
            raw = line[len(marker) :].strip()
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                return None, combined
            if isinstance(payload, dict):
                return payload, combined
            return None, combined
    return None, combined


def _parse_marker_response(stdout: str, stderr: str, returncode: int) -> dict[str, Any]:
    parsed, output = _marker_payload(stdout, stderr, RESULT_MARKER)
    if parsed is None:
        detail = output.strip().splitlines()[-3:]
        raise BrowserActionError(
            f"浏览器命令未返回结果标记 (exit {returncode}): {' | '.join(detail)[:500]}"
        )
    if returncode != 0:
        message = str(parsed.get("error") or "")
        raise BrowserActionError(
            f"浏览器命令失败 (exit {returncode}): {message or output.strip()[:400]}"
        )
    parsed["_output"] = output
    return parsed


def _ego_meta(kind: str, **fields: Any) -> str:
    payload = {"kind": kind, **fields}
    return EGO_SCRIPT_META_PREFIX + json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
    )


def _render_ego_script(template: str, replacements: Mapping[str, str]) -> str:
    rendered = template
    for key, value in replacements.items():
        rendered = rendered.replace(key, value)
    return rendered.rstrip() + "\n"


_EGO_PROBE_TEMPLATE = """__META__
let result = { ok: false, error: "BROWSER_PROFILE_INVALID" };
try {
  const items = await profiles();
  const profileId = __PROFILE_ID__;
  if (profileId) {
    const profile = (items || []).find((entry) => entry && entry.id === profileId);
    if (!profile) { result = { ok: false, error: "BROWSER_PROFILE_NOT_FOUND" }; }
    else if (profile.isDefault === true) { result = { ok: false, error: "BROWSER_PROFILE_NOT_DEDICATED" }; }
    else { result = { ok: true }; }
  } else {
    const canCreate = typeof ego !== "undefined" && !!ego
      && typeof ego.createProfile === "function"
      && typeof ego.deleteProfile === "function";
    result = canCreate ? { ok: true } : { ok: false, error: "BROWSER_PROFILE_API_MISSING" };
  }
} catch (error) {
  result = { ok: false, error: String(error && error.message ? error.message : error) };
}
console.log(__MARKER__ + JSON.stringify(result));
"""

_EGO_CREATE_PROFILE_TEMPLATE = """__META__
let createdId = "";
let verifiedId = "";
let result = { ok: false, error: "BROWSER_PROFILE_CREATE_FAILED" };
try {
  if (typeof ego === "undefined" || !ego || typeof ego.createProfile !== "function") {
    throw new Error("BROWSER_PROFILE_API_MISSING");
  }
  const created = await ego.createProfile(__NAME__);
  createdId = created && created.id ? String(created.id) : "";
  if (!createdId) { throw new Error("BROWSER_PROFILE_CREATE_FAILED"); }
  const available = await profiles();
  const profile = (available || []).find((entry) => entry && entry.id === createdId);
  if (!profile) { throw new Error("BROWSER_PROFILE_NOT_FOUND"); }
  if (profile.isDefault === true) { throw new Error("BROWSER_PROFILE_NOT_DEDICATED"); }
  verifiedId = createdId;
  result = { ok: true, id: createdId };
} catch (error) {
  if (verifiedId && verifiedId === createdId && typeof ego !== "undefined" && ego && typeof ego.deleteProfile === "function") {
    try { await ego.deleteProfile(verifiedId); } catch (cleanupError) {}
  }
  result = { ok: false, error: String(error && error.message ? error.message : error) };
}
console.log(__MARKER__ + JSON.stringify(result));
"""

_EGO_FINISH_SESSION_TEMPLATE = """__META__
let result = { ok: true, finished: false };
try {
  const entries = await listTaskSpaces();
  const found = (entries || []).find((entry) => entry && entry.name === __SESSION__);
  if (found) {
    const profileId = __PROFILE_ID__;
    if (!profileId || found.profileId !== profileId) {
      result = { ok: false, finished: false, error: "BROWSER_SESSION_PROFILE_MISMATCH" };
    } else {
      const task = found.ownership === "user"
        ? await claimTaskSpace(__SESSION__)
        : found.ownership === "agentDelegatedToUser"
          ? await takeOverTaskSpace(__SESSION__)
          : await useTaskSpace(__SESSION__);
      await task.finish({ keep: [] });
      result = { ok: true, finished: true };
    }
  }
} catch (error) {
  result = { ok: false, finished: false, error: String(error && error.message ? error.message : error) };
}
console.log(__MARKER__ + JSON.stringify(result));
"""

_EGO_DELETE_PROFILE_TEMPLATE = """__META__
let result = { ok: false, error: "BROWSER_PROFILE_DELETE_FAILED" };
try {
  if (typeof ego === "undefined" || !ego || typeof ego.deleteProfile !== "function") {
    throw new Error("BROWSER_PROFILE_API_MISSING");
  }
  await ego.deleteProfile(__PROFILE_ID__);
  result = { ok: true };
} catch (error) {
  result = { ok: false, error: String(error && error.message ? error.message : error) };
}
console.log(__MARKER__ + JSON.stringify(result));
"""

_EGO_LOGIN_TEMPLATE = """__META__
const CONFIG = __CONFIG__;
const PW_TYPE = "pass" + "word";
let result = { ok: false, error: "LOGIN_NOT_STARTED" };
try {
  const available = await profiles();
  const selected = (available || []).find((entry) => entry && entry.id === CONFIG.profileId);
  if (!selected) { throw new Error("BROWSER_PROFILE_NOT_FOUND"); }
  if (selected.isDefault === true) { throw new Error("BROWSER_PROFILE_NOT_DEDICATED"); }
  const entries = await listTaskSpaces();
  const found = (entries || []).find((entry) => entry && entry.name === CONFIG.session);
  if (found && (!CONFIG.profileId || found.profileId !== CONFIG.profileId)) {
    throw new Error("BROWSER_SESSION_PROFILE_MISMATCH");
  }
  const task = !found
    ? await createTaskSpace(CONFIG.session, { profileId: CONFIG.profileId })
    : found.ownership === "user"
      ? await claimTaskSpace(CONFIG.session)
      : found.ownership === "agentDelegatedToUser"
        ? await takeOverTaskSpace(CONFIG.session)
        : await useTaskSpace(CONFIG.session);
  const page = task.page("p1");
  if (page.cdp) {
    try {
      await page.cdp("Emulation.setDeviceMetricsOverride", { width: 1600, height: 900, deviceScaleFactor: 1, mobile: false });
    } catch (err) {}
  }
  await page.goto(CONFIG.homeUrl, { timeout: CONFIG.timeoutMs }).catch(() => null);
  await new Promise((resolve) => setTimeout(resolve, 2000));
  const preCheck = await page.evaluate(() => {
    const raw = localStorage.getItem("pro_TOKEN");
    let tok = "";
    if (raw) {
      try { const parsed = JSON.parse(raw); tok = (parsed && typeof parsed === "object" && typeof parsed.value === "string") ? parsed.value : String(parsed); }
      catch (e) { tok = String(raw); }
    }
    return { path: String((window.location && window.location.pathname) || ""), hasToken: !!tok && tok !== "null" };
  });
  const alreadyLoggedIn = preCheck.hasToken && preCheck.path.indexOf("/login") < 0;
  if (!alreadyLoggedIn) {
  await page.goto(CONFIG.loginUrl, { timeout: CONFIG.timeoutMs });
  for (let i = 0; i < 60; i += 1) {
    const ready = await page.evaluate(() => {
      const root = document.querySelector(".login-bg .login-main") || document.querySelector(".login-main");
      return !!root && root.querySelectorAll("input").length >= 2;
    }).catch(() => false);
    if (ready) break;
    await new Promise((resolve) => setTimeout(resolve, 300));
  }
  await page.evaluate(() => {
    const root = document.querySelector(".login-bg .login-main") || document.querySelector(".login-main");
    const inputs = Array.from(root.querySelectorAll("input")).filter((el) => el.getBoundingClientRect().width > 0);
    for (const el of inputs) { el.setAttribute("data-rv6-phone", "0"); }
    const p = inputs.find((el) => (el.getAttribute("placeholder") || "").indexOf("手机") >= 0 || (el.getAttribute("placeholder") || "").indexOf("账号") >= 0);
    if (p) p.setAttribute("data-rv6-phone-fill", "1");
  });
  await page.fill("input[data-rv6-phone-fill='1']", CONFIG.phone, { timeout: CONFIG.timeoutMs });
  await page.fill("input[type='" + PW_TYPE + "']", CONFIG[PW_TYPE], { timeout: CONFIG.timeoutMs });
  await page.evaluate(() => {
    const root = document.querySelector(".login-bg .login-main") || document.querySelector(".login-main");
    const box = root.querySelector(".agree-box .el-checkbox") || root.querySelector(".agree-box input[type='checkbox']");
    if (box) {
      const cb = box.matches("input[type='checkbox']") ? box : box.querySelector("input[type='checkbox']");
      const checked = cb ? !!cb.checked : box.classList.contains("is-checked");
      if (!checked) box.click();
    }
  });
  await page.click("loc=role:button[name='登录']", { timeout: CONFIG.timeoutMs });
  const deadline = Date.now() + CONFIG.timeoutMs;
  let leftLogin = false;
  let lastErr = "";
  while (Date.now() < deadline) {
    const state = await page.evaluate(() => {
      const isVisible = (el) => {
        if (!el) return false;
        const r = el.getBoundingClientRect();
        const st = window.getComputedStyle(el);
        return r.width > 0 && r.height > 0 && st.display !== "none" && st.visibility !== "hidden";
      };
      const msgs = Array.from(document.querySelectorAll(".el-message, .el-form-item__error, .login-main .error, .login-main .el-alert"))
        .filter(isVisible).map((el) => String(el.innerText || el.textContent || "").trim()).filter(Boolean);
      const path = String((window.location && window.location.pathname) || "");
      let token = "";
      const rawTok = localStorage.getItem("pro_TOKEN");
      if (rawTok) {
        try {
          const parsed = JSON.parse(rawTok);
          if (parsed && typeof parsed === "object" && typeof parsed.value === "string") token = parsed.value;
          else if (typeof parsed === "string") token = parsed;
        } catch (e) { token = String(rawTok).replace(/^"|"$/g, ""); }
      }
      return { path, hasToken: !!token, msgs, bodyHasLoginError: (document.body.innerText || "").indexOf("用户名或密码错误") >= 0 || (document.body.innerText || "").indexOf("密码错误") >= 0 };
    });
    const msgText = (state.msgs || []).join("; ");
    if (state.bodyHasLoginError || (/错误|失败|不正确|失效|未开通|不存在/.test(msgText) && !/获取|加载/.test(msgText))) {
      lastErr = msgText || "登录返回错误提示";
      throw new Error("LOGIN_BUSINESS_ERROR: " + lastErr.slice(0, 200));
    }
    if (!state.path.includes("/login") && state.hasToken) {
      leftLogin = true;
      break;
    }
    await new Promise((r) => setTimeout(r, 400));
  }
  if (!leftLogin) {
    throw new Error("LOGIN_NOT_COMPLETED: 等待离开登录页超时" + (lastErr ? ": " + lastErr : ""));
  }
  }
  await page.goto(CONFIG.homeUrl, { timeout: CONFIG.timeoutMs }).catch(() => null);
  await new Promise((resolve) => setTimeout(resolve, 1500));
  const readCurrentCompany = async () => page.evaluate(() => {
    const isVisible = (el) => {
      if (!el || typeof el.getBoundingClientRect !== "function") return false;
      const style = window.getComputedStyle(el);
      if (style && (style.display === "none" || style.visibility === "hidden" || style.opacity === "0")) return false;
      const rect = el.getBoundingClientRect();
      return !!(rect && rect.width > 0 && rect.height > 0);
    };
    const label = Array.from(document.querySelectorAll(".enterprise-name, .company-name")).find(isVisible);
    return label ? String(label.innerText || label.textContent || "").trim() : "";
  });
  const expectedCompany = String(CONFIG.companyName || "").trim();
  let currentCompany = await readCurrentCompany();
  if (expectedCompany && currentCompany !== expectedCompany) {
    const opened = await page.evaluate(() => {
      const isVisible = (el) => {
        if (!el || typeof el.getBoundingClientRect !== "function") return false;
        const style = window.getComputedStyle(el);
        if (style && (style.display === "none" || style.visibility === "hidden" || style.opacity === "0")) return false;
        const rect = el.getBoundingClientRect();
        return !!(rect && rect.width > 0 && rect.height > 0);
      };
      const trigger = Array.from(document.querySelectorAll(".enterprise-name, .company-name")).find(isVisible);
      if (!trigger) return { ok: false, error: "COMPANY_TRIGGER_NOT_FOUND" };
      trigger.click();
      return { ok: true };
    });
    if (!opened || opened.ok !== true) {
      throw new Error(opened && opened.error ? opened.error : "COMPANY_SWITCH_FAILED");
    }
    await page.waitForFunction((name) => {
      const expected = String(name || "").trim();
      const isVisible = (el) => {
        if (!el || typeof el.getBoundingClientRect !== "function") return false;
        const style = window.getComputedStyle(el);
        if (style && (style.display === "none" || style.visibility === "hidden" || style.opacity === "0")) return false;
        const rect = el.getBoundingClientRect();
        return !!(rect && rect.width > 0 && rect.height > 0);
      };
      const options = Array.from(document.querySelectorAll(
        ".enterprise-header-popper .cascader-item .enterprise-name, div[role='tooltip'] .cascader-item .enterprise-name"
      )).filter(isVisible);
      return options.some((option) => String(option.innerText || option.textContent || "").trim() === expected);
    }, expectedCompany, { timeout: CONFIG.timeoutMs }).catch(() => null);
    const switched = await page.evaluate((name) => {
      const expected = String(name || "").trim();
      const isVisible = (el) => {
        if (!el || typeof el.getBoundingClientRect !== "function") return false;
        const style = window.getComputedStyle(el);
        if (style && (style.display === "none" || style.visibility === "hidden" || style.opacity === "0")) return false;
        const rect = el.getBoundingClientRect();
        return !!(rect && rect.width > 0 && rect.height > 0);
      };
      const options = Array.from(document.querySelectorAll(
        ".enterprise-header-popper .cascader-item .enterprise-name, div[role='tooltip'] .cascader-item .enterprise-name"
      )).filter(isVisible);
      const option = options.find((entry) => String(entry.innerText || entry.textContent || "").trim() === expected);
      if (!option) return { ok: false, error: "COMPANY_OPTION_NOT_FOUND" };
      option.click();
      return { ok: true };
    }, expectedCompany);
    if (!switched || switched.ok !== true) {
      throw new Error(switched && switched.error ? switched.error : "COMPANY_SWITCH_FAILED");
    }
    await page.goto(CONFIG.homeUrl, { timeout: CONFIG.timeoutMs }).catch(() => null);
    await new Promise((resolve) => setTimeout(resolve, 1500));
    currentCompany = await readCurrentCompany();
  }
  if (expectedCompany && String(currentCompany || "").trim() !== expectedCompany) {
    throw new Error("COMPANY_SWITCH_FAILED: 当前企业回读为「" + String(currentCompany || "") + "」，与预期「" + expectedCompany + "」不一致");
  }
  await page.goto(CONFIG.homeUrl, { timeout: CONFIG.timeoutMs }).catch(() => null);
  for (let i = 0; i < 40; i += 1) {
    const ready = await page.evaluate(() => {
      const rawTok = localStorage.getItem("pro_TOKEN");
      return !String(location.pathname || "").includes("/login") && !!rawTok && rawTok !== "null" && !!document.body && String(document.body.innerText || "").length > 0;
    }).catch(() => false);
    if (ready) break;
    await new Promise((resolve) => setTimeout(resolve, 400));
  }
  const tokenInfo = await page.evaluate(() => {
    const keys = [];
    for (let index = 0; index < localStorage.length; index += 1) {
      const key = localStorage.key(index);
      if (key) keys.push(key);
    }
    const tokenKeys = keys.filter((key) => String(key).toUpperCase().includes("TOKEN"));
    tokenKeys.sort((left, right) => {
      if (left === "pro_TOKEN") return -1;
      if (right === "pro_TOKEN") return 1;
      return 0;
    });
    for (const key of tokenKeys) {
      const raw = localStorage.getItem(key);
      if (!raw) continue;
      let value = "";
      try {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object" && typeof parsed.value === "string") value = parsed.value;
        else if (typeof parsed === "string") value = parsed;
        else if (typeof parsed === "number") value = String(parsed);
      } catch (error) {
        value = String(raw).trim().replace(/^"|"$/g, "");
      }
      if (value) return { ok: true, token: String(value) };
    }
    return { ok: false, error: "LOCAL_STORAGE_TOKEN_MISSING" };
  });
  if (!tokenInfo || tokenInfo.ok !== true || !tokenInfo.token) {
    throw new Error(tokenInfo && tokenInfo.error ? tokenInfo.error : "LOCAL_STORAGE_TOKEN_MISSING");
  }
  const menuData = await page.evaluate(() => {
    const currentPath = String((window.location && window.location.pathname) || "/");
    const keys = [];
    for (let index = 0; index < localStorage.length; index += 1) {
      const key = localStorage.key(index);
      if (key) keys.push(key);
    }
    const candidates = [];
    for (const preferred of ["pro_USER_INFO", "USER_INFO"]) {
      if (keys.includes(preferred) && !candidates.includes(preferred)) candidates.push(preferred);
    }
    for (const key of keys) {
      if (String(key).toUpperCase().endsWith("USER_INFO") && !candidates.includes(key)) candidates.push(key);
    }
    for (const key of candidates) {
      const raw = localStorage.getItem(key);
      if (!raw) continue;
      try {
        let parsed = JSON.parse(raw);
        for (let depth = 0; depth < 3; depth += 1) {
          if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) break;
          if (parsed.menuList !== undefined || parsed.appList !== undefined) break;
          if (parsed.value === undefined) break;
          const inner = parsed.value;
          parsed = typeof inner === "string" ? JSON.parse(inner) : inner;
        }
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
          return { ok: true, pathname: currentPath, userInfo: parsed };
        }
      } catch (error) {}
    }
    return { ok: false, error: "USER_INFO_MISSING", pathname: currentPath };
  });
  result = {
    ok: true,
    token: String(tokenInfo.token),
    pathname: menuData && typeof menuData.pathname === "string" ? menuData.pathname : "",
    userInfo: menuData && menuData.ok === true ? menuData.userInfo : null,
    menuError: menuData && menuData.ok !== true ? String(menuData.error || "USER_INFO_MISSING") : ""
  };
} catch (error) {
  result = { ok: false, error: String(error && error.message ? error.message : error) };
}
console.log(__MARKER__ + JSON.stringify(result));
"""

def build_ego_probe_script(profile_id: str | None = None) -> str:
    return _render_ego_script(
        _EGO_PROBE_TEMPLATE,
        {
            "__META__": _ego_meta("probe", profileId=str(profile_id or "")),
            "__PROFILE_ID__": json.dumps(str(profile_id or ""), ensure_ascii=False),
            "__MARKER__": json.dumps(PROFILE_PROBE_MARKER),
        },
    )


def build_ego_create_profile_script(name: str) -> str:
    return _render_ego_script(
        _EGO_CREATE_PROFILE_TEMPLATE,
        {
            "__META__": _ego_meta("profile-create", name=str(name)),
            "__NAME__": json.dumps(str(name), ensure_ascii=False),
            "__MARKER__": json.dumps(PROFILE_CREATE_MARKER),
        },
    )


def build_ego_finish_session_script(session: str, profile_id: str) -> str:
    return _render_ego_script(
        _EGO_FINISH_SESSION_TEMPLATE,
        {
            "__META__": _ego_meta(
                "session-finish",
                session=str(session),
                profileId=str(profile_id),
            ),
            "__SESSION__": json.dumps(str(session), ensure_ascii=False),
            "__PROFILE_ID__": json.dumps(str(profile_id), ensure_ascii=False),
            "__MARKER__": json.dumps(SESSION_FINISH_MARKER),
        },
    )


def build_ego_delete_profile_script(profile_id: str) -> str:
    return _render_ego_script(
        _EGO_DELETE_PROFILE_TEMPLATE,
        {
            "__META__": _ego_meta("profile-delete", profileId=str(profile_id)),
            "__PROFILE_ID__": json.dumps(str(profile_id), ensure_ascii=False),
            "__MARKER__": json.dumps(PROFILE_DELETE_MARKER),
        },
    )


def build_ego_login_script(
    *,
    session: str,
    profile_id: str,
    login_url: str,
    home_url: str,
    company_name: str,
    web_origin: str = "",
    phone: str,
    password: str,
    timeout_ms: int,
) -> str:
    timeout = max(5000, min(120000, int(timeout_ms)))
    config = {
        "session": str(session),
        "profileId": str(profile_id),
        "loginUrl": str(login_url),
        "homeUrl": str(home_url),
        "companyName": str(company_name).strip(),
        "webOrigin": str(web_origin or "").rstrip("/"),
        "phone": str(phone),
        "password": str(password),
        "timeoutMs": timeout,
    }
    return _render_ego_script(
        _EGO_LOGIN_TEMPLATE,
        {
            "__META__": _ego_meta("login", session=str(session), profileId=str(profile_id)),
            "__CONFIG__": json.dumps(config, ensure_ascii=False),
            "__PASSWORD__": "password",
            "__MARKER__": json.dumps(UI_LOGIN_MARKER),
        },
    )


def _js_indented(js_code: str, prefix: str = "    ") -> list[str]:
    return [prefix + line if line.strip() else "" for line in js_code.strip().splitlines()]


def _ego_select_option_lines(act_expr: str, timeout_expr: str) -> list[str]:
    return [
        f"  const actSel = {act_expr};",
        f"  const timeoutSel = {timeout_expr};",
        "  if (actSel.closeDropdown) {",
        '    await page.keyboard.press("Escape").catch(() => null);',
        "    await new Promise((r) => setTimeout(r, 200));",
        '    result = { ok: true, closed: true, options: [], count: 0, selected: "" };',
        "  } else {",
        "    const prep = await page.evaluate((act) => {",
        "      document.querySelectorAll('[data-rv6-qsel], [data-rv6-opt]').forEach((el) => { el.removeAttribute('data-rv6-qsel'); el.removeAttribute('data-rv6-opt'); });",
        "      const isVis = (el) => { if (!el) return false; const r = el.getBoundingClientRect(); const s = window.getComputedStyle(el); return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden'; };",
        "      const clean = (s) => String(s || '').replace(/[：:]/g, '').replace(/\\s+/g, '').trim();",
        "      let box = null;",
        "      if (act.target && !act.label) { box = document.querySelector(act.target); }",
        "      if (!box) {",
        "        const scope = document.querySelector('.query-search') || document;",
        "        const items = Array.from(scope.querySelectorAll('.info, .el-form-item')).filter(isVis).filter((el) => !el.closest('.btn-box'));",
        "        const hit = items.find((it) => { const l = it.querySelector('label'); return l && clean(l.innerText || l.textContent) === clean(act.label || act.target); });",
        "        if (hit) box = hit;",
        "      }",
        "      if (!box) return { ok: false, error: 'QUERY_SELECT_NOT_FOUND: ' + (act.label || act.target) };",
        "      const sel = box.matches('.el-select') ? box : (box.querySelector('.el-select') || box.querySelector('input') || box);",
        "      sel.setAttribute('data-rv6-qsel', '1');",
        "      const input = sel.querySelector('input');",
        "      return { ok: true, ariaControls: input ? (input.getAttribute('aria-controls') || '') : '' };",
        "    }, actSel);",
        "    if (!prep.ok) {",
        "      result = { ok: false, error: prep.error, options: [], count: 0, selected: '' };",
        "    } else {",
        '      await page.keyboard.press("Escape").catch(() => null);',
        "      await new Promise((r) => setTimeout(r, 200));",
        '      await page.click(\'css=[data-rv6-qsel="1"]\', { timeout: timeoutSel });',
        "      let texts = [];",
        "      for (let i = 0; i < 20; i += 1) {",
        "        await new Promise((r) => setTimeout(r, 200));",
        "        const snap = await page.evaluate((ac) => {",
        "          const isVis = (el) => { if (!el) return false; const r = el.getBoundingClientRect(); const s = window.getComputedStyle(el); return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden'; };",
        "          let root = null;",
        "          if (ac) { const ul = document.getElementById(ac); if (ul) root = ul.closest('.el-select-dropdown') || ul; }",
        "          if (!root) root = Array.from(document.querySelectorAll('.el-select-dropdown')).find((d) => isVis(d));",
        "          if (!root) return [];",
        "          const items = Array.from(root.querySelectorAll('.el-select-dropdown__item')).map((li) => String(li.innerText || li.textContent || '').trim()).filter((t) => t && !/\\d+\\s*条\\/页/.test(t));",
        "          return items;",
        "        }, prep.ariaControls || '');",
        "        if (snap && snap.length) { texts = snap; break; }",
        "      }",
        "      texts = await page.evaluate((ac) => {",
        "        const isVis = (el) => { if (!el) return false; const r = el.getBoundingClientRect(); const s = window.getComputedStyle(el); return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden'; };",
        "        let root = null;",
        "        if (ac) { const ul = document.getElementById(ac); if (ul) root = ul.closest('.el-select-dropdown') || ul; }",
        "        if (!root) root = Array.from(document.querySelectorAll('.el-select-dropdown')).find((d) => isVis(d));",
        "        if (!root) return [];",
        "        return Array.from(root.querySelectorAll('.el-select-dropdown__item')).map((li) => String(li.innerText || li.textContent || '').trim()).filter((t) => t && !/\\d+\\s*条\\/页/.test(t));",
        "      }, prep.ariaControls || '');",
        "      let selected = '';",
        "      let ok = true;",
        "      let error = '';",
        "      if (!actSel.openOnly && actSel.option !== undefined) {",
        "        const mark = await page.evaluate((want) => {",
        "          document.querySelectorAll('[data-rv6-opt]').forEach((el) => el.removeAttribute('data-rv6-opt'));",
        "          const isVis = (el) => { if (!el) return false; const r = el.getBoundingClientRect(); const s = window.getComputedStyle(el); return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden'; };",
        "          const d = Array.from(document.querySelectorAll('.el-select-dropdown')).find((el) => isVis(el));",
        "          if (!d) return false;",
        "          const lis = Array.from(d.querySelectorAll('.el-select-dropdown__item'));",
        "          const li = lis.find((o) => String(o.innerText || o.textContent || '').trim() === want);",
        "          if (!li) return false;",
        "          li.setAttribute('data-rv6-opt', '1');",
        "          li.scrollIntoView({ block: 'nearest' });",
        "          return true;",
        "        }, String(actSel.option));",
        "        if (!mark) {",
        "          ok = false;",
        "          error = 'OPTION_NOT_FOUND: ' + actSel.option;",
        "        } else {",
        '          await page.click(\'css=[data-rv6-opt="1"]\', { timeout: timeoutSel });',
        "          selected = String(actSel.option);",
        "          await new Promise((r) => setTimeout(r, 300));",
        "        }",
        "      }",
        "      if (actSel.openOnly || !ok) {",
        '        await page.keyboard.press("Escape").catch(() => null);',
        "        await new Promise((r) => setTimeout(r, 200));",
        "      }",
        "      result = { ok, error, options: texts, count: texts.length, selected };",
        "    }",
        "  }",
    ]


_EGO_SELECT_LINES = [
    "  const wantLabel = ACTION.label !== undefined ? String(ACTION.label) : (ACTION.values !== undefined && ACTION.values.length ? String(ACTION.values[0]) : (ACTION.value !== undefined ? String(ACTION.value) : ''));",
    "  const wantValue = ACTION.value !== undefined ? String(ACTION.value) : wantLabel;",
    "  const isNative = await page.evaluate((sel) => {",
    "    const el = document.querySelector(sel);",
    "    return !!(el && el.tagName === 'SELECT');",
    "  }, ACTION.target);",
    "  if (isNative) {",
    "    const option = ACTION.label !== undefined ? { label: ACTION.label } : (ACTION.values !== undefined ? ACTION.values : ACTION.value);",
    "    await page.selectOption(ACTION.target, option, { timeout: ACTION.timeout });",
    "    result = { ok: true, native: true };",
    "  } else {",
] + _ego_select_option_lines(
    "{ label: ACTION.label !== undefined ? String(ACTION.label) : wantLabel, target: ACTION.target, option: wantLabel, openOnly: false }",
    "ACTION.timeout",
) + [
    "  }",
]

_EGO_FILL_QUERY_FIELD_JS = r"""
const isVis = (el) => { if (!el) return false; const r = el.getBoundingClientRect(); const s = window.getComputedStyle(el); return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden'; };
const clean = (s) => String(s || '').replace(/[：:]/g, '').replace(/\s+/g, '').trim();
const scope = document.querySelector('.query-search') || document;
const items = Array.from(scope.querySelectorAll('.info, .el-form-item')).filter(isVis).filter((el) => !el.closest('.btn-box'));
const hit = items.find((it) => { const l = it.querySelector('label'); return l && clean(l.innerText || l.textContent) === clean(act.label); });
if (!hit) return { ok: false, error: 'QUERY_FIELD_NOT_FOUND: ' + act.label };
const desc = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value');
const setVal = (input, val) => {
  input.focus();
  if (desc && desc.set) desc.set.call(input, String(val)); else input.value = String(val);
  input.dispatchEvent(new Event('input', { bubbles: true }));
  input.dispatchEvent(new Event('change', { bubbles: true }));
};
if (Array.isArray(act.value)) {
  const inputs = Array.from(hit.querySelectorAll('input')).filter(isVis);
  if (inputs.length < 2) return { ok: false, error: 'QUERY_RANGE_INPUTS_NOT_FOUND: ' + act.label };
  setVal(inputs[0], act.value[0] !== undefined ? act.value[0] : '');
  if (act.value.length > 1) setVal(inputs[1], act.value[1]);
  inputs[1].dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true }));
  inputs[1].blur();
  document.body.click();
  await new Promise((r) => setTimeout(r, 200));
  return { ok: true, label: clean(act.label), value: [inputs[0].value, inputs[1].value] };
}
const input = Array.from(hit.querySelectorAll('input')).find(isVis);
if (!input) return { ok: false, error: 'QUERY_INPUT_NOT_FOUND: ' + act.label };
setVal(input, act.value);
input.blur();
await new Promise((r) => setTimeout(r, 100));
return { ok: true, label: clean(act.label), value: input.value };
"""

_EGO_CLICK_TEXT_JS = r"""
const isVis = (el) => { if (!el) return false; const r = el.getBoundingClientRect(); const s = window.getComputedStyle(el); return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden'; };
document.querySelectorAll('[data-rv6-btn]').forEach((el) => el.removeAttribute('data-rv6-btn'));
const scope = act.scope ? document.querySelector(act.scope) : document;
if (!scope) return { ok: false, error: 'CLICK_SCOPE_NOT_FOUND: ' + act.scope };
const buttons = Array.from(scope.querySelectorAll('button, .el-button, uni-button, u-button, up-button, .u-button')).filter(isVis).filter((el, idx, arr) => !arr.some((other, oi) => oi !== idx && other.contains(el) && (other.matches('button, uni-button, u-button, up-button, .el-button, .u-button')) && String(other.innerText || '').trim() === String(el.innerText || '').trim()));
const want = String(act.text || '').trim();
const hit = buttons.find((b) => String(b.innerText || b.textContent || '').trim() === want) || buttons.find((b) => String(b.innerText || b.textContent || '').replace(/\s+/g, '') === want);
if (!hit) return { ok: false, error: 'BUTTON_NOT_FOUND: ' + want, visibleButtons: buttons.map((b) => String(b.innerText || '').trim()) };
if (hit.disabled || hit.classList.contains('is-disabled') || hit.classList.contains('u-button--disabled') || hit.getAttribute('disabled') === 'true') return { ok: false, error: 'BUTTON_DISABLED: ' + want };
hit.setAttribute('data-rv6-btn', '1');
return { ok: true, marked: true, text: want };
"""

_EGO_CLICK_ROW_BUTTON_JS = r"""
const isVis = (el) => { if (!el) return false; const r = el.getBoundingClientRect(); const s = window.getComputedStyle(el); return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden'; };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const cleanCell = (td) => { const c = td.querySelector('.cell') || td; return String(c.innerText || c.textContent || '').trim(); };

if (!window.__rv6NetInstalled) {
  window.__rv6NetInstalled = true;
  window.__rv6Net = [];
  const oOpen = XMLHttpRequest.prototype.open;
  const oSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function(method, url) {
    this.__rv6Url = String(url || '');
    this.__rv6Method = String(method || '');
    return oOpen.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function() {
    this.addEventListener('load', () => {
      try {
        const u = this.__rv6Url || '';
        if (u.indexOf('/api/') >= 0 || u.indexOf('/business/') >= 0 || u.indexOf('/warehouse/') >= 0) {
          let j = null;
          try { j = JSON.parse(this.responseText); } catch (e) { j = { raw: String(this.responseText || '').slice(0, 500) }; }
          window.__rv6Net.push({ url: u.split('?')[0], fullUrl: u.slice(0, 300), method: this.__rv6Method, status: this.status, body: j });
        }
      } catch (e) {}
    });
    return oSend.apply(this, arguments);
  };
}
window.__rv6Net = [];
const toastHistory = [];
const seenNodes = new WeakSet();
const collectToasts = () => {
  for (const el of Array.from(document.querySelectorAll('.el-message'))) {
    if (!seenNodes.has(el)) {
      seenNodes.add(el);
      const txt = String(el.innerText || el.textContent || '').trim();
      const cls = String(el.className || '');
      if (txt) toastHistory.push({ text: txt, className: cls });
    }
  }
};
const observer = new MutationObserver(collectToasts);
observer.observe(document.body, { childList: true, subtree: true, characterData: true });
collectToasts();

const codeCol = act.codeColumn || '转运任务编码';
const mainTables = Array.from(document.querySelectorAll('.el-table')).filter((t) => !t.closest('.el-table__fixed') && !t.closest('.el-table__fixed-right'));
const table = mainTables[0] || document.querySelector('.el-table');
if (!table) { observer.disconnect(); return { ok: false, error: 'TABLE_NOT_FOUND' }; }
const ths = Array.from(table.querySelectorAll('.el-table__header-wrapper thead th')).filter((th) => th.getBoundingClientRect().width > 0);
let colIdx = 1;
ths.forEach((th, idx) => { const t = String((th.querySelector('.cell') || th).innerText || '').trim(); if (t === codeCol) colIdx = idx; });
const mainRows = Array.from(table.querySelectorAll('.el-table__body-wrapper tbody tr')).filter((tr) => !tr.closest('.el-table__fixed'));
let rowIndex = -1;
for (let i = 0; i < mainRows.length; i += 1) {
  const tds = Array.from(mainRows[i].querySelectorAll('td'));
  const targetCell = tds[colIdx] ? cleanCell(tds[colIdx]) : '';
  if (targetCell === act.rowCode) { rowIndex = i; break; }
}
if (rowIndex < 0) {
  for (let i = 0; i < mainRows.length; i += 1) {
    const tds = Array.from(mainRows[i].querySelectorAll('td'));
    if (tds.some((td) => cleanCell(td) === act.rowCode)) { rowIndex = i; break; }
  }
}
if (rowIndex < 0) { observer.disconnect(); return { ok: false, error: 'ROW_NOT_FOUND: ' + act.rowCode, rowCount: mainRows.length }; }

const fixedRight = Array.from(document.querySelectorAll('.el-table__fixed-right')).find((el) => isVis(el));
let scopeRow = mainRows[rowIndex];
if (fixedRight) {
  const fRows = Array.from(fixedRight.querySelectorAll('.el-table__body-wrapper tbody tr')).filter((tr) => !tr.closest('.el-table__fixed'));
  if (fRows[rowIndex]) scopeRow = fRows[rowIndex];
}
const buttons = Array.from(scopeRow.querySelectorAll('button')).filter(isVis);
const allBtnInfo = buttons.map((b) => ({ text: String(b.innerText || b.textContent || '').trim(), className: String(b.className || ''), disabled: !!(b.disabled || b.classList.contains('is-disabled')), color: window.getComputedStyle(b).color }));
const btn = buttons.find((b) => String(b.innerText || b.textContent || '').trim() === act.buttonText);
const rowTds = Array.from(mainRows[rowIndex].querySelectorAll('td')).map(cleanCell);
if (!btn) { observer.disconnect(); return { ok: false, error: 'ROW_BUTTON_NOT_FOUND: ' + act.rowCode + ' / ' + act.buttonText, buttons: allBtnInfo, row: rowTds }; }
btn.click();

let dialogTitle = '';
let dialogMessage = '';
let dialogCancelled = false;
let confirmed = false;
let dialogAppeared = false;
const doConfirm = act.confirm !== undefined ? !!act.confirm : (act.buttonText === '下发' || act.buttonText === '完成');
await sleep(350);
for (let i = 0; i < 15; i += 1) {
  const box = Array.from(document.querySelectorAll('.el-message-box, .el-dialog')).find(isVis);
  if (box) {
    dialogAppeared = true;
    const tEl = box.querySelector('.el-message-box__title, .el-dialog__title');
    const mEl = box.querySelector('.el-message-box__message, .el-dialog__body');
    dialogTitle = tEl ? String(tEl.innerText || '').trim() : '';
    dialogMessage = mEl ? String(mEl.innerText || '').trim() : '';
    if (act.expectDialog === false) {
      const cancelBtn = Array.from(box.querySelectorAll('button')).find((b) => isVis(b) && /取消/.test(String(b.innerText || '')));
      if (cancelBtn) { cancelBtn.click(); dialogCancelled = true; }
      break;
    }
    if (doConfirm) {
      const okBtn = Array.from(box.querySelectorAll('.el-message-box__btns button, .el-dialog__footer button')).find((b) => isVis(b) && /^(确定|确认|是)/.test(String(b.innerText || '').trim()));
      if (okBtn) { okBtn.click(); confirmed = true; }
    } else {
      const cancelBtn = Array.from(box.querySelectorAll('button')).find((b) => isVis(b) && /取消/.test(String(b.innerText || '')));
      if (cancelBtn && act.expectDialog !== true) { cancelBtn.click(); dialogCancelled = true; }
      else if (cancelBtn) { cancelBtn.click(); dialogCancelled = true; }
    }
    break;
  }
  await sleep(150);
}
if (act.buttonText === '查看') {
  await sleep(800);
}
if (doConfirm || act.buttonText === '分配') {
  const wantedFrag = act.buttonText === '下发' ? '/dispatch' : (act.buttonText === '完成' ? '/complete' : '/assign');
  const startNet = Date.now();
  while (Date.now() - startNet < 5000) {
    collectToasts();
    const hitNet = (window.__rv6Net || []).some((n) => n.url.indexOf(wantedFrag) >= 0);
    if (hitNet) break;
    await sleep(200);
  }
}
await sleep(700);
collectToasts();
observer.disconnect();
const stillVisible = Array.from(document.querySelectorAll('.el-message')).filter(isVis).map((el) => ({ text: String(el.innerText || '').trim(), className: String(el.className || '') }));
for (const t of stillVisible) {
  if (!toastHistory.some((h) => h.text === t.text && h.className === t.className)) toastHistory.push(t);
}
let ok = true;
let error = '';
if (act.expectDialog === true && !dialogAppeared) { ok = false; error = 'EXPECTED_DIALOG_NOT_SHOWN'; }
if (act.expectDialog === false && dialogAppeared) { ok = false; error = 'UNEXPECTED_DIALOG_SHOWN: ' + dialogTitle; }
const responses = (window.__rv6Net || []).filter((n) => n.url.indexOf('/detail') < 0 && n.url.indexOf('/page') < 0 && n.url.indexOf('/list') < 0 || (n.body && n.body.success === false));
return {
  ok,
  error,
  clicked: true,
  buttonText: act.buttonText,
  rowCode: act.rowCode,
  row: rowTds,
  buttons: allBtnInfo,
  dialogAppeared,
  dialogTitle,
  dialogMessage,
  confirmed,
  dialogCancelled,
  responses: (window.__rv6Net || []),
  actionResponses: responses,
  toasts: toastHistory.map((t) => t.text),
  toastDetails: toastHistory,
  url: String(location.href)
};
"""

_EGO_EXTRACT_JS = r"""
const isVis = (el) => { if (!el) return false; const r = el.getBoundingClientRect(); const s = window.getComputedStyle(el); return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden'; };
const clean = (s) => String(s || '').replace(/[：:]/g, '').replace(/\s+/g, '').trim();
const cellText = (td) => { const c = td.querySelector('.cell') || td; return String(c.innerText || c.textContent || '').trim(); };
const mainTable = () => {
  const ts = Array.from(document.querySelectorAll('.el-table')).filter((t) => !t.closest('.el-table__fixed') && !t.closest('.el-table__fixed-right') && isVis(t));
  return ts[0] || null;
};
const mode = act.mode || 'text';
let value = null;
if (mode === 'text') {
  const el = act.target ? document.querySelector(act.target) : document.body;
  value = el ? String(el.innerText || el.textContent || '').trim() : '';
} else if (mode === 'texts') {
  const els = Array.from(document.querySelectorAll(act.target || 'body')).filter(isVis);
  value = els.map((e) => String(e.innerText || e.textContent || '').trim());
} else if (mode === 'headers') {
  const t = mainTable();
  value = t ? Array.from(t.querySelectorAll('.el-table__header-wrapper thead th')).filter((th) => th.getBoundingClientRect().width > 0).map((th) => String((th.querySelector('.cell') || th).innerText || '').trim()) : [];
} else if (mode === 'rows') {
  const t = mainTable();
  value = t ? Array.from(t.querySelectorAll('.el-table__body-wrapper tbody tr')).filter((tr) => !tr.closest('.el-table__fixed')).map((tr) => Array.from(tr.querySelectorAll('td')).map(cellText)) : [];
} else if (mode === 'detailHeaders' || mode === 'detailRows') {
  const wrap = document.querySelector('.detail-table-wrap') || document;
  const t = wrap.querySelector('.el-table');
  if (!t) { value = mode === 'detailHeaders' ? [] : []; }
  else if (mode === 'detailHeaders') {
    value = Array.from(t.querySelectorAll('.el-table__header-wrapper thead th')).filter((th) => th.getBoundingClientRect().width > 0).map((th) => String((th.querySelector('.cell') || th).innerText || '').trim());
  } else {
    value = Array.from(t.querySelectorAll('.el-table__body-wrapper tbody tr')).filter((tr) => !tr.closest('.el-table__fixed')).map((tr) => Array.from(tr.querySelectorAll('td')).map(cellText));
  }
} else if (mode === 'rowCells') {
  const t = mainTable();
  value = [];
  if (t) {
    const codeCol = act.codeColumn || '转运任务编码';
    const ths = Array.from(t.querySelectorAll('.el-table__header-wrapper thead th')).filter((th) => th.getBoundingClientRect().width > 0);
    let colIdx = 1;
    ths.forEach((th, idx) => { if (String((th.querySelector('.cell') || th).innerText || '').trim() === codeCol) colIdx = idx; });
    const rows = Array.from(t.querySelectorAll('.el-table__body-wrapper tbody tr')).filter((tr) => !tr.closest('.el-table__fixed'));
    const hitRow = rows.find((tr) => { const tds = tr.querySelectorAll('td'); return tds[colIdx] && cellText(tds[colIdx]) === act.rowCode; }) || rows.find((tr) => Array.from(tr.querySelectorAll('td')).some((td) => cellText(td) === act.rowCode));
    value = hitRow ? Array.from(hitRow.querySelectorAll('td')).map(cellText) : [];
  }
} else if (mode === 'rowButtons' || mode === 'rowButtonClasses') {
  const t = mainTable();
  if (!t) { value = []; }
  else {
    const codeCol = act.codeColumn || '转运任务编码';
    const ths = Array.from(t.querySelectorAll('.el-table__header-wrapper thead th')).filter((th) => th.getBoundingClientRect().width > 0);
    let colIdx = 1;
    ths.forEach((th, idx) => { if (String((th.querySelector('.cell') || th).innerText || '').trim() === codeCol) colIdx = idx; });
    const rows = Array.from(t.querySelectorAll('.el-table__body-wrapper tbody tr')).filter((tr) => !tr.closest('.el-table__fixed'));
    let rowIndex = rows.findIndex((tr) => { const tds = tr.querySelectorAll('td'); return tds[colIdx] && cellText(tds[colIdx]) === act.rowCode; });
    if (rowIndex < 0) rowIndex = rows.findIndex((tr) => Array.from(tr.querySelectorAll('td')).some((td) => cellText(td) === act.rowCode));
    let rowEl = rowIndex >= 0 ? rows[rowIndex] : null;
    if (rowEl) {
      const fixedRight = Array.from(document.querySelectorAll('.el-table__fixed-right')).find(isVis);
      if (fixedRight) {
        const fRows = Array.from(fixedRight.querySelectorAll('.el-table__body-wrapper tbody tr')).filter((tr) => !tr.closest('.el-table__fixed'));
        if (fRows[rowIndex]) rowEl = fRows[rowIndex];
      }
      const btns = Array.from(rowEl.querySelectorAll('button')).filter(isVis);
      value = mode === 'rowButtons' ? btns.map((b) => String(b.innerText || '').trim()) : btns.map((b) => String(b.className || ''));
    } else { value = []; }
  }
} else if (mode === 'colValues') {
  const t = mainTable();
  value = [];
  if (t) {
    const colName = String(act.column || act.target || act.scope || '').trim();
    const ths = Array.from(t.querySelectorAll('.el-table__header-wrapper thead th')).filter((th) => th.getBoundingClientRect().width > 0);
    let colIdx = -1;
    ths.forEach((th, idx) => { if (String((th.querySelector('.cell') || th).innerText || '').trim() === colName) colIdx = idx; });
    if (colIdx >= 0) {
      value = Array.from(t.querySelectorAll('.el-table__body-wrapper tbody tr')).filter((tr) => !tr.closest('.el-table__fixed')).map((tr) => { const tds = Array.from(tr.querySelectorAll('td')); return tds[colIdx] ? cellText(tds[colIdx]) : ''; });
    }
  }
} else if (mode === 'queryValues') {
  const scope = document.querySelector('.query-search') || document;
  const items = Array.from(scope.querySelectorAll('.info, .el-form-item')).filter(isVis).filter((el) => !el.closest('.btn-box'));
  const map = {};
  for (const it of items) {
    const l = it.querySelector('label');
    const label = l ? clean(l.innerText || l.textContent) : '';
    if (!label) continue;
    const inputs = Array.from(it.querySelectorAll('input')).filter(isVis);
    if (inputs.length === 1) map[label] = inputs[0].value || '';
    else map[label] = inputs.map((x) => x.value || '');
  }
  value = map;
} else if (mode === 'activeTabLabels') {
  value = Array.from(document.querySelectorAll('.el-tabs__item.is-active, .tags-view-item.active, .el-tag.is-active, .tags-item.active')).filter(isVis).map((e) => String(e.innerText || '').trim());
} else if (mode === 'queryLabels') {
  const scope = document.querySelector('.query-search') || document;
  const items = Array.from(scope.querySelectorAll('.info, .el-form-item')).filter(isVis).filter((el) => !el.closest('.btn-box'));
  value = items.map((it) => { const l = it.querySelector('label'); return l ? clean(l.innerText || l.textContent) : ''; }).filter(Boolean);
} else if (mode === 'formLabels') {
  const scope = act.scope ? document.querySelector(act.scope) : (document.querySelector('.form-page') || document);
  const items = scope ? Array.from(scope.querySelectorAll('.el-form-item')).filter(isVis) : [];
  value = items.map((it) => { const l = it.querySelector('.el-form-item__label, label'); return l ? clean(l.innerText || l.textContent) : ''; }).filter(Boolean);
} else if (mode === 'formItemMap') {
  const scope = document.querySelector('.form-page') || document;
  const items = Array.from(scope.querySelectorAll('.el-form-item')).filter(isVis);
  const map = {};
  for (const it of items) {
    const l = it.querySelector('.el-form-item__label, label');
    const label = l ? clean(l.innerText || l.textContent) : '';
    if (!label) continue;
    const content = it.querySelector('.el-form-item__content');
    let txt = content ? String(content.innerText || content.textContent || '').trim() : '';
    if (l && txt.startsWith(String(l.innerText || '').trim())) txt = txt.slice(String(l.innerText || '').trim().length).trim();
    if (txt === '-' || txt === '--') txt = '';
    map[label] = txt;
  }
  value = map;
} else if (mode === 'detailMap') {
  const scope = document.querySelector('.form-page') || document;
  const items = Array.from(scope.querySelectorAll('.el-form-item')).filter(isVis);
  const map = {};
  for (const it of items) {
    const l = it.querySelector('.el-form-item__label, label');
    const label = l ? clean(l.innerText || l.textContent) : '';
    if (!label) continue;
    const content = it.querySelector('.el-form-item__content');
    let txt = content ? String(content.innerText || content.textContent || '').trim() : '';
    if (l && txt.startsWith(String(l.innerText || '').trim())) txt = txt.slice(String(l.innerText || '').trim().length).trim();
    if (txt === '-' || txt === '--') txt = '';
    map[label] = txt;
  }
  value = map;
} else if (mode === 'sections') {
  const panels = Array.from(document.querySelectorAll('.form-page .el-collapse-item')).filter(isVis);
  value = panels.map((p) => {
    const titleEl = p.querySelector('.el-collapse-item__header');
    return { title: titleEl ? String(titleEl.innerText || '').trim() : '', text: String(p.innerText || '').slice(0, 1500) };
  });
} else if (mode === 'collapseSections') {
  const panels = Array.from(document.querySelectorAll('.form-page .el-collapse-item')).filter(isVis);
  value = panels.map((p) => {
    const titleEl = p.querySelector('.el-collapse-item__header, .collapse_title, .title, h3, h4');
    const labels = Array.from(p.querySelectorAll('.el-form-item')).filter(isVis).map((it) => { const l = it.querySelector('.el-form-item__label, label'); return l ? clean(l.innerText || l.textContent) : ''; }).filter(Boolean);
    return { title: titleEl ? String(titleEl.innerText || '').trim() : '', labels, text: String(p.innerText || '').slice(0, 1500) };
  });
} else if (mode === 'visibleButtonTexts') {
  const scope = act.scope ? document.querySelector(act.scope) : document.body;
  value = scope ? Array.from(scope.querySelectorAll('button')).filter(isVis).map((b) => String(b.innerText || '').trim()).filter(Boolean) : [];
} else if (mode === 'dropdownOptions') {
  value = Array.from(document.querySelectorAll('.el-select-dropdown__item')).filter(isVis).map((o) => String(o.innerText || o.textContent || '').trim());
} else if (mode === 'paginationTotal') {
  const el = Array.from(document.querySelectorAll('.el-pagination__total')).find(isVis);
  const m = el ? String(el.innerText || '').match(/(\d+)/) : null;
  value = m ? Number(m[1]) : 0;
} else if (mode === 'toasts') {
  value = Array.from(document.querySelectorAll('.el-message')).filter(isVis).map((e) => String(e.innerText || '').trim());
} else if (mode === 'toastClasses') {
  value = Array.from(document.querySelectorAll('.el-message')).filter(isVis).map((e) => String(e.className || ''));
} else if (mode === 'url') {
  value = String(location.href);
} else if (mode === 'value') {
  const el = act.target ? document.querySelector(act.target) : null;
  value = el ? (el.value !== undefined ? el.value : el.innerText) : '';
} else if (mode === 'count') {
  value = act.target ? Array.from(document.querySelectorAll(act.target)).filter(isVis).length : 0;
}
return { ok: true, mode, value };
"""

_EGO_API_REQUEST_JS = r"""
let token = '';
const rawTok = localStorage.getItem('pro_TOKEN');
if (rawTok) {
  try {
    const p = JSON.parse(rawTok);
    if (p && typeof p === 'object' && typeof p.value === 'string') token = p.value;
    else if (typeof p === 'string') token = p;
  } catch (e) { token = String(rawTok).replace(/^"|"$/g, ''); }
}
if (!token && act.authToken) token = String(act.authToken);
const buildUrl = (path, query) => {
  let u = String(path || '');
  if (u.startsWith('/') && act.webOrigin) {
    try {
      if (window.location.origin !== new URL(String(act.webOrigin)).origin) u = String(act.webOrigin).replace(/\/+$/, '') + u;
    } catch (e) {}
  }
  if (query && typeof query === 'object') {
    const sp = new URLSearchParams();
    for (const [k, v] of Object.entries(query)) { if (v !== undefined && v !== null) sp.append(k, String(v)); }
    const qs = sp.toString();
    if (qs) u += (u.indexOf('?') >= 0 ? '&' : '?') + qs;
  }
  return u;
};
const callOne = async (q, b) => {
  const headers = { Accept: 'application/json' };
  if (token) headers['Authorization'] = token;
  if (act.currentMenuContext === true) {
    try {
      const pathNow = String(window.location.pathname || '/');
      const uiRaw = localStorage.getItem('pro_USER_INFO') || localStorage.getItem('USER_INFO');
      if (uiRaw) {
        let ui = JSON.parse(uiRaw);
        for (let d = 0; d < 3; d += 1) {
          if (!ui || typeof ui !== 'object' || Array.isArray(ui)) break;
          if (ui.menuList || ui.appList) break;
          if (ui.value === undefined) break;
          ui = typeof ui.value === 'string' ? JSON.parse(ui.value) : ui.value;
        }
        const norm = (s) => { let p = String(s || '/'); if (!p.startsWith('/')) p = '/' + p; p = p.replace(/\/{2,}/g, '/'); return p.length > 1 && p.endsWith('/') ? p.slice(0, -1) : p; };
        const cur = norm(pathNow);
        let best = null;
        const walk = (items) => {
          if (!Array.isArray(items)) return;
          for (const it of items) {
            if (!it) continue;
            const mu = norm(it.menuUrl);
            if (it.menuToken && (cur === mu || cur.startsWith(mu + '/')) && (!best || mu.length > best.url.length)) best = { url: mu, token: String(it.menuToken) };
            if (Array.isArray(it.childList)) walk(it.childList);
          }
        };
        if (Array.isArray(ui.menuList)) walk(ui.menuList);
        if (Array.isArray(ui.appList)) for (const app of ui.appList) if (app) walk(app.menuList);
        if (best) { headers['X-Menu-Url'] = best.url; headers['X-Menu-Token'] = best.token; }
      }
    } catch (e) {}
  }
  const init = { method: act.method || 'POST', headers, credentials: 'include' };
  if ((act.method || 'POST') !== 'GET' && b !== undefined && b !== null) {
    headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(b);
  }
  try {
    const resp = await fetch(buildUrl(act.path, q), init);
    const txt = await resp.text();
    let j = null;
    try { j = JSON.parse(txt); } catch (e) { j = { raw: txt.slice(0, 1000) }; }
    return { status: resp.status, body: j };
  } catch (e) {
    return { status: 0, body: { success: false, message: String(e && e.message ? e.message : e) }, error: String(e) };
  }
};
let results = [];
if (Array.isArray(act.requests) && act.requests.length) {
  results = await Promise.all(act.requests.map((r) => callOne(r.query || act.query || {}, r.body !== undefined ? r.body : act.body)));
} else {
  const n = Math.max(1, Math.min(10, Number(act.concurrency || 1)));
  const tasks = [];
  for (let i = 0; i < n; i += 1) tasks.push(callOne(act.query || {}, act.body));
  results = await Promise.all(tasks);
}
const first = results[0] || { status: 0, body: null };
return { ok: true, status: first.status, body: first.body, results };
"""


def build_ego_browser_script(
    session: str,
    action: Mapping[str, Any],
    *,
    timeout_ms: int,
    profile_id: str,
    app_origin: str = "",
    web_origin: str = "",
    app_auth_token: str = "",
) -> str:
    session_json = json.dumps(session, ensure_ascii=False)
    profile_json = json.dumps(profile_id, ensure_ascii=False)
    action_json = json.dumps(action, ensure_ascii=False)
    app_token_json = json.dumps(str(app_auth_token or ""))
    web_origin_json = json.dumps(str(web_origin or ""))
    kind = str(action.get("type"))
    lines = [
        f"const SESSION = {session_json};",
        f"const PROFILE_ID = {profile_json};",
        f"const ACTION = {action_json};",
        f"const APP_AUTH_TOKEN = {app_token_json};",
        "if (!PROFILE_ID) { throw new Error('BROWSER_PROFILE_REQUIRED'); }",
        "const availableProfiles = await profiles();",
        "const selectedProfile = availableProfiles.find((entry) => entry && entry.id === PROFILE_ID);",
        "if (!selectedProfile) { throw new Error('BROWSER_PROFILE_NOT_FOUND'); }",
        "if (selectedProfile.isDefault === true) { throw new Error('BROWSER_PROFILE_NOT_DEDICATED'); }",
        "const entries = await listTaskSpaces();",
        "const found = entries.find((entry) => entry && entry.name === SESSION);",
        "if (found && found.profileId !== PROFILE_ID) { throw new Error('BROWSER_SESSION_PROFILE_MISMATCH'); }",
        "const task = !found",
        "  ? await createTaskSpace(SESSION, { profileId: PROFILE_ID })",
        "  : found.ownership === 'user'",
        "    ? await claimTaskSpace(SESSION)",
        "    : found.ownership === 'agentDelegatedToUser'",
        "      ? await takeOverTaskSpace(SESSION)",
        "      : await useTaskSpace(SESSION);",
        'const page = task.page("p1");',
        "let result = { ok: true };",
        "try {",
    ]
    if kind == "goto":
        lines.extend(_device_emulation_lines(app_origin, mode_expr="isAppPage(ACTION.url)"))
        lines.append("  await page.goto(ACTION.url, { timeout: ACTION.timeout });")
        lines.append("  await page.waitForLoadState('domcontentloaded', { timeout: Math.min(10000, ACTION.timeout) }).catch(() => null);")
        lines.append("  if (modeIsApp && APP_AUTH_TOKEN) {")
        lines.append("    const syncAppSessionAndReload = async () => {")
        lines.append("      await page.evaluate((tok) => {")
        lines.append("        localStorage.setItem('token', JSON.stringify({ token: tok, loginType: 'password' }));")
        lines.append("        localStorage.removeItem('authRedirect');")
        lines.append("      }, APP_AUTH_TOKEN).catch(() => null);")
        lines.append("      await page.goto(ACTION.url, { timeout: ACTION.timeout }).catch(() => null);")
        lines.append("      const reloaded = page.cdp ? await page.cdp('Page.reload', { ignoreCache: true }).then(() => true).catch(() => false) : false;")
        lines.append("      if (!reloaded) {")
        lines.append("        await page.goto('about:blank', { timeout: ACTION.timeout }).catch(() => null);")
        lines.append("        await page.goto(ACTION.url, { timeout: ACTION.timeout }).catch(() => null);")
        lines.append("      }")
        lines.append("      await page.waitForLoadState('domcontentloaded', { timeout: Math.min(10000, ACTION.timeout) }).catch(() => null);")
        lines.append("      await new Promise((r) => setTimeout(r, 800));")
        lines.append("    };")
        lines.append("    await syncAppSessionAndReload();")
        lines.append("    const landedUrl = String(await page.url() || '');")
        lines.append("    if (landedUrl.indexOf('/pages/login') >= 0 || landedUrl.indexOf('pages/startup') >= 0) {")
        lines.append("      await syncAppSessionAndReload();")
        lines.append("    }")
        lines.append("  }")
        lines.append("  result = { ok: true, url: await page.url() };")
    elif kind == "fill":
        lines.extend(_device_emulation_lines(app_origin, mode_expr="isAppPage(String(await page.url() || ''))"))
        lines.append(
            "  await page.fill(ACTION.target, ACTION.value, { timeout: ACTION.timeout });"
        )
        lines.append("  result = { ok: true };")
    else:
        lines.extend(_device_emulation_lines(app_origin, mode_expr="isAppPage(String(await page.url() || ''))"))
        if kind == "click":
            lines.append("  await page.click(ACTION.target, { timeout: ACTION.timeout });")
            lines.append("  result = { ok: true };")
        elif kind == "select":
            lines.extend(_EGO_SELECT_LINES)
        elif kind == "wait":
            if "ms" in action:
                lines.append(
                    "  await new Promise((resolve) => setTimeout(resolve, ACTION.ms));"
                )
            elif "url" in action:
                lines.append(
                    "  await page.waitForURL(ACTION.url, { timeout: ACTION.timeout });"
                )
            else:
                lines.append(
                    '  await page.waitForSelector(ACTION.target, { state: ACTION.state || "visible", timeout: ACTION.timeout });'
                )
            lines.append("  result = { ok: true };")
        elif kind == "press":
            lines.append("  if (ACTION.target) {")
            lines.append(
                "    await page.press(ACTION.target, ACTION.key, { timeout: ACTION.timeout });"
            )
            lines.append("  } else {")
            lines.append("    await page.keyboard.press(ACTION.key);")
            lines.append("  }")
            lines.append("  result = { ok: true };")
        elif kind == "snapshot":
            lines.append(
                '  const snapshot = ACTION.scope === "full_page" ? await page.snapshot({ scope: "full_page" }) : await page.snapshot();'
            )
            lines.append("  result = { ok: true, snapshot: String(snapshot) };")
        elif kind == "screenshot":
            lines.append(
                "  const shotPath = await page.screenshot({ path: ACTION.path, fullPage: ACTION.fullPage === true });"
            )
            lines.append("  result = { ok: true, path: shotPath || ACTION.path };")
        elif kind == "assertText":
            lines.extend(
                [
                    "  await new Promise((resolve) => setTimeout(resolve, Math.min(300, ACTION.timeout)));",
                    "  const actual = await page.evaluate((selector) => {",
                    "    const element = selector ? document.querySelector(selector) : document.body;",
                    '    return element ? String(element.innerText || element.textContent || "") : "";',
                    "  }, ACTION.target || null);",
                    "  let ok = true;",
                    "  const failures = [];",
                    "  if (ACTION.contains !== undefined && !actual.includes(ACTION.contains)) { ok = false; failures.push('missing contains'); }",
                    "  if (ACTION.equals !== undefined && actual !== ACTION.equals) { ok = false; failures.push('equals mismatch'); }",
                    "  if (ACTION.notContains !== undefined && actual.includes(ACTION.notContains)) { ok = false; failures.push('forbidden text present'); }",
                    "  result = { ok, actual, error: ok ? undefined : failures.join('; ') };",
                ]
            )
        elif kind == "assertSelector":
            lines.append(
                '  await page.waitForSelector(ACTION.target, { state: ACTION.state || "visible", timeout: ACTION.timeout });'
            )
            lines.append("  result = { ok: true, matched: 1 };")
        elif kind == "fillQueryField":
            lines.append(
                "  result = await page.evaluate(async (act) => {"
            )
            lines.extend(_js_indented(_EGO_FILL_QUERY_FIELD_JS))
            lines.append("  }, ACTION);")
        elif kind == "selectQueryOption":
            lines.extend(_ego_select_option_lines("ACTION", "ACTION.timeout"))
        elif kind == "clickText":
            lines.append("  const markRes = await page.evaluate((act) => {")
            lines.extend(_js_indented(_EGO_CLICK_TEXT_JS))
            lines.append("  }, ACTION);")
            lines.append("  if (!markRes.ok) {")
            lines.append("    result = markRes;")
            lines.append("  } else {")
            lines.append('    await page.click(\'css=[data-rv6-btn="1"]\', { timeout: ACTION.timeout });')
            lines.append("    await new Promise((r) => setTimeout(r, 400));")
            lines.append("    result = { ok: true, clicked: markRes.text, url: await page.url() };")
            lines.append("  }")
        elif kind == "clickDialogButton":
            lines.append("  const markDlg = await page.evaluate((btnText) => {")
            lines.append("    document.querySelectorAll('[data-rv6-dlgbtn]').forEach((el) => el.removeAttribute('data-rv6-dlgbtn'));")
            lines.append("    const isVis = (el) => { if (!el) return false; const r = el.getBoundingClientRect(); const s = window.getComputedStyle(el); return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden'; };")
            lines.append("    const boxes = Array.from(document.querySelectorAll('.el-message-box, .el-dialog')).filter(isVis);")
            lines.append("    const box = boxes[boxes.length - 1];")
            lines.append("    if (!box) return { ok: false, error: 'DIALOG_NOT_FOUND' };")
            lines.append("    const want = String(btnText || '').trim();")
            lines.append("    const btns = Array.from(box.querySelectorAll('button')).filter(isVis);")
            lines.append("    const btn = btns.find((b) => String(b.innerText || b.textContent || '').trim() === want) || (want === '确认' ? btns.find((b) => /^(确定|确认|是)/.test(String(b.innerText || '').trim())) : null);")
            lines.append("    if (!btn) return { ok: false, error: 'DIALOG_BUTTON_NOT_FOUND: ' + want, buttons: btns.map((b) => String(b.innerText || '').trim()) };")
            lines.append("    window.__rv6DlgToasts = [];")
            lines.append("    window.__rv6DlgObserver && window.__rv6DlgObserver.disconnect();")
            lines.append("    window.__rv6DlgObserver = new MutationObserver(() => {")
            lines.append("      for (const el of Array.from(document.querySelectorAll('.el-message'))) {")
            lines.append("        const t = String(el.innerText || el.textContent || '').trim();")
            lines.append("        if (t && !window.__rv6DlgToasts.some((x) => x.text === t)) window.__rv6DlgToasts.push({ text: t, className: String(el.className || '') });")
            lines.append("      }")
            lines.append("    });")
            lines.append("    window.__rv6DlgObserver.observe(document.body, { childList: true, subtree: true, characterData: true });")
            lines.append("    btn.setAttribute('data-rv6-dlgbtn', '1');")
            lines.append("    return { ok: true, marked: true, buttonText: String(btn.innerText || '').trim() };")
            lines.append("  }, ACTION.buttonText);")
            lines.append("  if (!markDlg.ok) {")
            lines.append("    result = markDlg;")
            lines.append("  } else {")
            lines.append('    await page.click(\'css=[data-rv6-dlgbtn="1"]\', { timeout: ACTION.timeout });')
            lines.append("    await new Promise((r) => setTimeout(r, 1800));")
            lines.append("    const afterDlg = await page.evaluate(() => {")
            lines.append("      if (window.__rv6DlgObserver) window.__rv6DlgObserver.disconnect();")
            lines.append("      const isVis = (el) => { if (!el) return false; const r = el.getBoundingClientRect(); const s = window.getComputedStyle(el); return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden'; };")
            lines.append("      const msgs = Array.from(document.querySelectorAll('.el-message')).filter(isVis).map((el) => ({ text: String(el.innerText || '').trim(), className: String(el.className || '') }));")
            lines.append("      for (const m of msgs) { if (!(window.__rv6DlgToasts || []).some((x) => x.text === m.text)) (window.__rv6DlgToasts = window.__rv6DlgToasts || []).push(m); }")
            lines.append("      const details = window.__rv6DlgToasts || [];")
            lines.append("      const stillOpen = Array.from(document.querySelectorAll('.el-message-box, .el-dialog')).some(isVis);")
            lines.append("      return { ok: true, toasts: details.map((x) => x.text), toastDetails: details, dialogStillOpen: stillOpen };")
            lines.append("    });")
            lines.append("    result = { ...markDlg, ...afterDlg };")
            lines.append("  }")
        elif kind == "setVar":
            lines.append("  result = { ok: true, handledInPython: true };")
        elif kind == "fillDateRange":
            lines.append("  const drPrep = await page.evaluate((act) => {")
            lines.append("    document.querySelectorAll('[data-rv6-dr]').forEach((el) => el.removeAttribute('data-rv6-dr'));")
            lines.append("    const isVis = (el) => { if (!el) return false; const r = el.getBoundingClientRect(); const s = window.getComputedStyle(el); return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden'; };")
            lines.append("    const clean = (s) => String(s || '').replace(/[：:]/g, '').replace(/\\s+/g, '').trim();")
            lines.append("    const scope = document.querySelector('.query-search') || document;")
            lines.append("    const items = Array.from(scope.querySelectorAll('.info, .el-form-item')).filter(isVis).filter((el) => !el.closest('.btn-box'));")
            lines.append("    const hit = items.find((it) => { const l = it.querySelector('label'); return l && clean(l.innerText || l.textContent) === clean(act.label); });")
            lines.append("    if (!hit) return { ok: false, error: 'QUERY_FIELD_NOT_FOUND: ' + act.label };")
            lines.append("    const inputs = Array.from(hit.querySelectorAll('input')).filter(isVis);")
            lines.append("    if (inputs.length < 2) return { ok: false, error: 'DATE_RANGE_INPUTS_NOT_FOUND' };")
            lines.append("    inputs[0].setAttribute('data-rv6-dr', '0');")
            lines.append("    inputs[1].setAttribute('data-rv6-dr', '1');")
            lines.append("    return { ok: true };")
            lines.append("  }, ACTION);")
            lines.append("  if (!drPrep.ok) {")
            lines.append("    result = drPrep;")
            lines.append("  } else {")
            lines.append('    await page.click(\'css=[data-rv6-dr="0"]\', { timeout: ACTION.timeout }).catch(() => null);')
            lines.append('    await page.fill(\'css=[data-rv6-dr="0"]\', ACTION.value[0], { timeout: ACTION.timeout });')
            lines.append('    await page.fill(\'css=[data-rv6-dr="1"]\', ACTION.value[1], { timeout: ACTION.timeout });')
            lines.append('    await page.keyboard.press("Enter");')
            lines.append("    await new Promise((r) => setTimeout(r, 400));")
            lines.append('    await page.keyboard.press("Escape").catch(() => null);')
            lines.append("    await new Promise((r) => setTimeout(r, 200));")
            lines.append("    result = { ok: true, value: ACTION.value };")
            lines.append("  }")
        elif kind == "clickRowButton":
            lines.append(
                "  result = await page.evaluate(async (act) => {"
            )
            lines.extend(_js_indented(_EGO_CLICK_ROW_BUTTON_JS))
            lines.append("  }, ACTION);")
        elif kind == "extract":
            lines.append(
                "  result = await page.evaluate((act) => {"
            )
            lines.extend(_js_indented(_EGO_EXTRACT_JS))
            lines.append("  }, ACTION);")
        elif kind == "apiRequest":
            lines.append(
                "  result = await page.evaluate(async (act) => {"
            )
            lines.extend(_js_indented(_EGO_API_REQUEST_JS))
            lines.append(
                f"  }}, {{ ...ACTION, authToken: ACTION.authToken || APP_AUTH_TOKEN, webOrigin: {web_origin_json} }});"
            )
        else:
            raise PlanValidationError(f"不支持的浏览器动作: {kind}")
    lines.extend(
        [
            "} catch (error) {",
            "  result = { ok: false, error: String(error && error.message ? error.message : error) };",
            "}",
            f"console.log({json.dumps(RESULT_MARKER)} + JSON.stringify(result));",
        ]
    )
    return "\n".join(lines) + "\n"


class BrowserCommandAdapter:
    requires_ui_login = False

    def probe(self) -> None:
        return None

    def prepare_execution(
        self,
        *,
        run_id: str,
        session: str,
        environment: TcEnvironment,
        timeout_ms: int,
    ) -> dict[str, Any]:
        return {"profile_id": "", "created_profile": False}

    def login(
        self,
        environment: TcEnvironment,
        *,
        session: str,
        timeout_ms: int,
    ) -> UiLoginResult:
        raise BrowserUnavailableError(
            "UI_LOGIN_UNAVAILABLE: 当前浏览器适配器不支持 UI 登录，无法获取 token"
        )

    def finish_session(self, *, session: str, profile_id: str) -> None:
        return None

    def delete_profile(self, profile_id: str) -> None:
        return None

    def execute(
        self,
        action: Mapping[str, Any],
        context: BrowserActionContext,
    ) -> dict[str, Any]:
        raise NotImplementedError


class EgoBrowserCommandAdapter(BrowserCommandAdapter):
    """Run browser actions via ego-browser or an injected JSON command adapter."""

    def __init__(
        self,
        command: Sequence[str] | None = None,
        *,
        profile_id: str | None = None,
    ) -> None:
        if isinstance(command, str):
            self.command = [command]
        else:
            self.command = list(command) if command else ["ego-browser"]
        self.profile_id = str(profile_id or "").strip()

    @property
    def requires_ui_login(self) -> bool:
        return self._is_ego_command()

    def _is_ego_command(self) -> bool:
        first = Path(self.command[0]).name.lower()
        return first in {
            "ego-browser",
            "ego-browser.exe",
            "ego-browser.cmd",
            "ego-browser.ps1",
        }

    def _run(
        self,
        command: Sequence[str],
        *,
        timeout_seconds: float,
        cwd: Path | None = None,
        input_text: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        process_command = command_for_subprocess(command)
        popen_options: dict[str, Any] = {}
        if os.name == "nt":
            popen_options["creationflags"] = getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0
            )
        else:
            popen_options["start_new_session"] = True
        try:
            process = subprocess.Popen(
                process_command,
                stdin=subprocess.PIPE if input_text is not None else None,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(cwd) if cwd else None,
                **popen_options,
            )
        except FileNotFoundError as exc:
            raise BrowserUnavailableError(
                f"BROWSER_UNAVAILABLE: 无法执行浏览器命令 {command[0]}"
            ) from exc
        except OSError as exc:
            raise BrowserUnavailableError(
                f"BROWSER_UNAVAILABLE: 无法执行浏览器命令: {exc}"
            ) from exc
        try:
            stdout, stderr = process.communicate(
                input=input_text,
                timeout=timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            _terminate_process_tree(process)
            try:
                process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                _terminate_process_tree(process)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                for stream in (process.stdout, process.stderr):
                    if stream is not None:
                        stream.close()
            raise BrowserActionError(
                f"浏览器动作超时（{timeout_seconds:.0f}s）"
            )
        return subprocess.CompletedProcess(
            process_command,
            int(process.returncode),
            stdout or "",
            stderr or "",
        )

    def _run_ego_script(
        self,
        script: str,
        *,
        timeout_seconds: float,
    ) -> subprocess.CompletedProcess[str]:
        command = list(self.command)
        if not any(str(part).lower() == "nodejs" for part in command):
            command.append("nodejs")
        return self._run(
            command,
            timeout_seconds=timeout_seconds,
            input_text=script,
        )

    def probe(self) -> None:
        executable = self.command[0]
        candidate = Path(executable)
        if not candidate.is_file() and shutil.which(executable) is None:
            raise BrowserUnavailableError(
                f"BROWSER_UNAVAILABLE: 找不到浏览器命令 {executable}"
            )
        if not self._is_ego_command():
            return
        script = build_ego_probe_script(self.profile_id or None)
        completed = self._run_ego_script(script, timeout_seconds=30)
        payload, output = _marker_payload(
            completed.stdout or "",
            completed.stderr or "",
            PROFILE_PROBE_MARKER,
        )
        if completed.returncode != 0 or payload is None:
            raise BrowserUnavailableError(
                f"BROWSER_PROFILE_PROBE_FAILED: {output.strip()[:400]}"
            )
        if payload.get("ok") is not True:
            code = str(payload.get("error") or "BROWSER_PROFILE_INVALID")
            target = (
                f"ego-browser profile {self.profile_id!r}"
                if self.profile_id
                else "ego-browser 专用 profile 创建能力"
            )
            raise BrowserUnavailableError(
                f"{code}: {target} 不可用于隔离 TC 执行"
            )

    def prepare_execution(
        self,
        *,
        run_id: str,
        session: str,
        environment: TcEnvironment,
        timeout_ms: int,
    ) -> dict[str, Any]:
        if not self._is_ego_command():
            return {"profile_id": "", "created_profile": False}
        if self.profile_id:
            return {"profile_id": self.profile_id, "created_profile": False}
        profile_name = f"rv6-{run_id[:40]}-{uuid.uuid4().hex[:8]}"
        script = build_ego_create_profile_script(profile_name)
        completed = self._run_ego_script(script, timeout_seconds=30)
        payload, output = _marker_payload(
            completed.stdout or "",
            completed.stderr or "",
            PROFILE_CREATE_MARKER,
        )
        if completed.returncode != 0 or payload is None:
            raise BrowserUnavailableError(
                f"BROWSER_PROFILE_CREATE_FAILED: {output.strip()[:400]}"
            )
        if payload.get("ok") is not True or not str(payload.get("id") or "").strip():
            code = str(payload.get("error") or "BROWSER_PROFILE_CREATE_FAILED")
            raise BrowserUnavailableError(f"{code}: 无法创建专用 ego-browser profile")
        created_id = str(payload["id"])
        self.profile_id = created_id
        return {"profile_id": created_id, "created_profile": True}

    def login(
        self,
        environment: TcEnvironment,
        *,
        session: str,
        timeout_ms: int,
    ) -> UiLoginResult:
        if not self._is_ego_command():
            raise BrowserUnavailableError(
                "UI_LOGIN_UNAVAILABLE: 当前浏览器命令不支持 Ego UI 登录"
            )
        if not self.profile_id:
            raise BrowserUnavailableError(
                "BROWSER_PROFILE_REQUIRED: UI 登录需要专用 ego-browser profile"
            )
        login_timeout_ms = max(5000, min(120000, int(timeout_ms)))
        script = build_ego_login_script(
            session=session,
            profile_id=self.profile_id,
            login_url=environment.login_url(),
            home_url=environment.home_url(),
            company_name=environment.company_name,
            web_origin=environment.web_origin,
            phone=environment.user_phone,
            password=environment.user_password,
            timeout_ms=login_timeout_ms,
        )
        completed = self._run_ego_script(
            script,
            timeout_seconds=login_timeout_ms / 1000.0 + 15.0,
        )
        payload, _output = _marker_payload(
            completed.stdout or "",
            completed.stderr or "",
            UI_LOGIN_MARKER,
        )
        if completed.returncode != 0 or payload is None:
            raise BrowserActionError(
                f"UI_LOGIN_SCRIPT_FAILED: 登录脚本未返回结果 (exit {completed.returncode})"
            )
        if payload.get("ok") is not True:
            code = str(payload.get("error") or "UI_LOGIN_FAILED")
            raise BrowserActionError(code)
        token = str(payload.get("token") or "").strip()
        if not token:
            raise BrowserActionError("UI_LOGIN_FAILED: localStorage 缺少 token")
        menu_error = str(payload.get("menuError") or "")
        if menu_error:
            return UiLoginResult(token=token, menu_error=menu_error)
        menu_url, menu_token, menu_error = select_menu_context(
            payload.get("userInfo"),
            payload.get("pathname"),
        )
        return UiLoginResult(
            token=token,
            menu_url=menu_url,
            menu_token=menu_token,
            menu_error=menu_error,
        )

    def finish_session(self, *, session: str, profile_id: str) -> None:
        if not self._is_ego_command() or not profile_id:
            return
        script = build_ego_finish_session_script(session, profile_id)
        completed = self._run_ego_script(script, timeout_seconds=30)
        payload, _output = _marker_payload(
            completed.stdout or "",
            completed.stderr or "",
            SESSION_FINISH_MARKER,
        )
        if completed.returncode != 0 or payload is None or payload.get("ok") is not True:
            raise BrowserActionError("BROWSER_SESSION_FINISH_FAILED")

    def delete_profile(self, profile_id: str) -> None:
        if not self._is_ego_command() or not profile_id:
            return
        script = build_ego_delete_profile_script(profile_id)
        completed = self._run_ego_script(script, timeout_seconds=30)
        payload, _output = _marker_payload(
            completed.stdout or "",
            completed.stderr or "",
            PROFILE_DELETE_MARKER,
        )
        if completed.returncode != 0 or payload is None or payload.get("ok") is not True:
            raise BrowserActionError("BROWSER_PROFILE_DELETE_FAILED")

    def execute(
        self,
        action: Mapping[str, Any],
        context: BrowserActionContext,
    ) -> dict[str, Any]:
        timeout_seconds = max(1.0, context.timeout_ms / 1000.0 + 5.0)
        if self._is_ego_command():
            script = build_ego_browser_script(
                context.session,
                action,
                timeout_ms=context.timeout_ms,
                profile_id=self.profile_id,
                app_origin=context.app_origin,
                web_origin=context.web_origin,
                app_auth_token=context.auth_token,
            )
            completed = self._run_ego_script(
                script,
                timeout_seconds=timeout_seconds,
            )
        else:
            request_payload = {
                "protocol": "review-tc-browser/v1",
                "runId": context.run_id,
                "caseId": context.case_id,
                "session": context.session,
                "step": context.step,
                "timeoutMs": context.timeout_ms,
                "action": dict(action),
                "context": {
                    "evidenceDir": str(context.evidence_dir),
                    "screenshotPath": (
                        str(context.screenshot_path)
                        if context.screenshot_path is not None
                        else None
                    ),
                },
            }
            completed = self._run(
                list(self.command),
                timeout_seconds=timeout_seconds,
                input_text=json.dumps(request_payload, ensure_ascii=False),
            )
        secret = str(context.auth_token or "")
        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
        if secret:
            stdout = stdout.replace(secret, "[REDACTED]")
            stderr = stderr.replace(secret, "[REDACTED]")
        return _parse_marker_response(stdout, stderr, completed.returncode)


def _terminate_process_tree(process: subprocess.Popen[Any]) -> None:
    if os.name == "nt":
        try:
            subprocess.run(
                [
                    "taskkill",
                    "/PID",
                    str(process.pid),
                    "/T",
                    "/F",
                ],
                capture_output=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass
    if process.poll() is None:
        try:
            process.kill()
        except OSError:
            pass


def _screenshot_from_response(
    response: Mapping[str, Any],
    target_path: Path,
) -> bool:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    encoded = response.get("base64")
    if isinstance(encoded, str) and encoded.strip():
        try:
            target_path.write_bytes(base64.b64decode(encoded))
        except (ValueError, OSError):
            return False
    source = response.get("path")
    if isinstance(source, str) and source.strip():
        source_path = Path(source)
        try:
            if source_path.is_file() and source_path.resolve() != target_path.resolve():
                shutil.copyfile(source_path, target_path)
        except OSError:
            return False
    return target_path.is_file() and target_path.stat().st_size > 0


def _verify_browser_assertion(
    kind: str,
    normalized: Mapping[str, Any],
    response: Mapping[str, Any],
) -> tuple[bool, str]:
    if response.get("ok") is False:
        return False, str(response.get("error") or f"{kind} 未通过")
    if kind == "assertSelector":
        if response.get("ok") is True:
            return True, ""
        return False, "assertSelector 未返回有效结果"
    actual = response.get("actual")
    constraints = [
        key
        for key in ("contains", "equals", "notContains")
        if key in normalized
    ]
    if not isinstance(actual, str):
        if response.get("ok") is True and not constraints:
            return True, ""
        return False, "assertText 未返回实际文本"
    if "contains" in normalized and str(normalized["contains"]) not in actual:
        return False, "页面文本未包含预期内容"
    if "equals" in normalized and actual != str(normalized["equals"]):
        return False, "页面文本与预期不相等"
    if "notContains" in normalized and str(normalized["notContains"]) in actual:
        return False, "页面文本包含禁止内容"
    if response.get("ok") is False:
        return False, str(response.get("error") or "assertText 未通过")
    return True, ""


def _case_payload(
    *,
    case_id: str,
    document_path: str,
    priority: str,
    title: str,
    requirements: Sequence[str],
    data_summary: str,
    status: str,
    duration: str,
    evidence: str,
    note: str = "",
    screenshots: Sequence[str] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": case_id,
        "documentPath": document_path,
        "priority": priority,
        "title": title,
        "requirements": list(requirements),
        "data": data_summary or "未造数",
        "status": status,
        "duration": duration,
        "evidence": evidence or "无执行证据",
        "screenshots": list(screenshots or []),
    }
    if note:
        payload["note"] = note[:1200]
    return payload


def _data_summary(case: Mapping[str, Any], created: int, fixture_count: int) -> str:
    declared = str(case.get("dataSummary") or "").strip()
    if declared:
        return declared
    if fixture_count:
        return f"API · 已创建 {created}/{fixture_count} 个对象"
    return "无 API 造数 · 仅只读断言"


def _flush_case_logs(
    case_dir: Path,
    logs: Mapping[str, list[Mapping[str, Any]]],
    environment: TcEnvironment,
    extra_secrets: Sequence[str],
    *,
    write_if_missing_only: bool = False,
) -> dict[str, int]:
    counts = {"browser": 0, "api": 0, "db": 0}
    if not any(logs.get(key) for key in ("browser", "api", "db")):
        return counts
    case_dir.mkdir(parents=True, exist_ok=True)
    for key in ("browser", "api", "db"):
        entries = logs.get(key) or []
        target = case_dir / f"{key}.log"
        if target.is_file():
            counts[key] = 1
            continue
        if not entries:
            continue
        lines = [
            json.dumps(
                _redact_value(environment, entry, extra_secrets),
                ensure_ascii=False,
                sort_keys=True,
                default=str,
            )
            for entry in entries
        ]
        write_text(target, "\n".join(lines) + "\n")
        counts[key] = 1
    return counts


def _failure_payload(
    *,
    case: Mapping[str, Any],
    status: str,
    duration: str,
    data_summary: str,
    evidence: str,
    note: str,
    environment: TcEnvironment,
    extra_secrets: Sequence[str],
    screenshots: Sequence[str] | None = None,
) -> dict[str, Any]:
    return _case_payload(
        case_id=str(case["id"]),
        document_path=str(case.get("documentPath") or ""),
        priority=str(case["priority"]),
        title=str(case["title"]),
        requirements=[str(item) for item in case.get("requirements") or []],
        data_summary=redact_text(environment, data_summary, extra_secrets),
        status=status,
        duration=duration,
        evidence=evidence,
        note=redact_text(environment, note, extra_secrets),
        screenshots=screenshots,
    )


def _fixture_failure_message(payload: Any, status: Any) -> str:
    if not isinstance(status, int) or not 200 <= status < 300:
        return f"HTTP {status!r}"
    if isinstance(payload, Mapping):
        msg = payload.get("message") or payload.get("msg")
        errors = payload.get("errors")
        if not msg and isinstance(errors, list) and errors and isinstance(errors[0], Mapping):
            msg = errors[0].get("message")
        return str(msg or "接口返回 success=false")
    return "响应格式异常"


def _lookup_created_entity(
    *,
    path: str,
    resolved_body: Mapping[str, Any],
    environment: TcEnvironment,
    token: str,
    headers: Mapping[str, str],
    api_request_fn: Callable[..., dict[str, Any]],
    timeout: int,
) -> tuple[dict[str, Any] | None, Mapping[str, Any] | None]:
    """Query back a newly created business object so aliases expose real id/code."""
    lookup_path = ""
    lookup_body: dict[str, Any] = {"pageNum": 1, "pageSize": 100}
    matcher: Callable[[Mapping[str, Any]], bool] | None = None
    records_key = "records"

    if path.endswith("/shelf-recycle/create") or path.endswith("/loading-delivery/create") or path.endswith("/outbound-review/create"):
        lookup_path = "/api/business/transfer/task/page"
        lookup_body = {"pageNum": 1, "pageSize": 100}
        task_type = {"shelf-recycle": 7, "loading-delivery": 6, "outbound-review": 5}
        for key, val in task_type.items():
            if key in path:
                lookup_body["taskType"] = val
        src_biz_code = str(resolved_body.get("sourceBusinessCode") or "").strip()
        src_pos_code = str(resolved_body.get("sourcePositionCode") or "").strip()
        src_biz_id = str(resolved_body.get("sourceBusinessId") or "").strip()
        if src_biz_code:
            def match_biz(rec: Mapping[str, Any]) -> bool:
                if str(rec.get("sourceBusinessCode") or "") != src_biz_code:
                    return False
                if src_biz_id and src_biz_id.lstrip("-").isdigit():
                    return str(rec.get("sourceBusinessId") or "") == src_biz_id
                return True
            matcher = match_biz
        elif src_pos_code:
            def match_pos(rec: Mapping[str, Any]) -> bool:
                return str(rec.get("sourcePositionCode") or "") == src_pos_code
            matcher = match_pos
    elif path.endswith("/area/add"):
        lookup_path = "/api/warehouse/area/list"
        lookup_body = {"pageNum": 1, "pageSize": 500}
        area_code = str(resolved_body.get("areaCode") or "").strip()
        def match_area(rec: Mapping[str, Any]) -> bool:
            return str(rec.get("areaCode") or "") == area_code
        matcher = match_area
    elif path.endswith("/position/add"):
        lookup_path = "/api/warehouse/position/list"
        lookup_body = {"pageNum": 1, "pageSize": 1000}
        pos_code = str(resolved_body.get("positionCode") or "").strip()
        area_id = str(resolved_body.get("areaId") or "").strip()
        def match_p(rec: Mapping[str, Any]) -> bool:
            same_code = str(rec.get("positionCode") or "") == pos_code
            same_area = not area_id or str(rec.get("areaId") or "") == area_id
            return same_code and same_area
        matcher = match_p
    elif path.endswith("/container/add"):
        lookup_path = "/api/business/container/page"
        lookup_body = {"pageNum": 1, "pageSize": 200}
        cc = str(resolved_body.get("containerCode") or "").strip()
        def match_c(rec: Mapping[str, Any]) -> bool:
            return str(rec.get("containerCode") or rec.get("code") or "") == cc
        matcher = match_c

    if not lookup_path or matcher is None:
        return None, None
    response = api_request_fn(
        environment,
        token,
        method="POST",
        path=lookup_path,
        body=lookup_body,
        query=None,
        headers=dict(headers),
        timeout=max(5, timeout),
    )
    payload = response.get("json") if isinstance(response, Mapping) else None
    data = payload.get("data") if isinstance(payload, Mapping) else None
    if isinstance(data, list):
        records = data
    elif isinstance(data, Mapping):
        records = data.get("records") or data.get("list") or data.get("rows") or []
    else:
        records = []
    if not isinstance(records, list):
        records = []
    matched = [r for r in records if isinstance(r, Mapping) and matcher(r)]
    matched.sort(key=lambda r: int(r.get("id") or 0) if str(r.get("id") or "0").isdigit() else 0, reverse=True)
    if not matched:
        return None, response
    rec = dict(matched[0])
    return rec, response


def _evaluate_business_error_response(response: Mapping[str, Any], *, require_error_code: bool = True) -> tuple[bool, str]:
    status = response.get("status")
    body = response.get("body")
    if not isinstance(status, int) or status >= 500:
        return False, f"HTTP 状态异常: {status!r}（文档要求不出现 HTTP 500）"
    if status in (401, 403):
        return False, f"HTTP {status} 鉴权异常"
    success_val = body.get("success") if isinstance(body, Mapping) else None
    errors = body.get("errors") if isinstance(body, Mapping) else None
    err_msg = _fixture_failure_message(body, 200) if success_val is False else ""
    if success_val is True and not (isinstance(errors, list) and errors):
        return False, f"预期业务拒绝但返回 success=true: {_short_value(body, 200)}"
    code = errors[0].get("code") if isinstance(errors, list) and errors and isinstance(errors[0], Mapping) else None
    if require_error_code and code is not None and str(code) != "500":
        return False, f"业务错误码非 500: code={code}"
    if not err_msg:
        return False, f"success=false 但错误信息为空: {_short_value(body, 200)}"
    return True, ""


def _count_readonly_assertions_from_logs(logs: Mapping[str, Any]) -> int:
    total = 0
    for entry in logs.get("browser") or []:
        if not isinstance(entry, Mapping) or entry.get("skipped"):
            continue
        action = entry.get("action")
        if not isinstance(action, Mapping):
            continue
        atype = action.get("type")
        if atype in ("assertText", "assertSelector", "assertVar"):
            total += 1
        elif atype == "apiRequest" and action.get("expectBusinessError") is True:
            total += 1
    for entry in logs.get("api") or []:
        if isinstance(entry, Mapping) and entry.get("stage") == "assertion":
            total += 1
    for entry in logs.get("db") or []:
        if isinstance(entry, Mapping) and not entry.get("error") and entry.get("countAsAssertion", not entry.get("preludeFallback")):
            total += 1
    return total


def _is_api_response_success(response: Mapping[str, Any]) -> bool:
    status = response.get("status")
    payload = response.get("json")
    if isinstance(response.get("body"), Mapping) and payload is None:
        payload = response.get("body")
    if not isinstance(status, int) or not 200 <= status < 300:
        return False
    if isinstance(payload, Mapping):
        if payload.get("success") is False or payload.get("ok") is False:
            return False
        code = payload.get("code")
        if code is not None and str(code).strip() not in {"", "0", "200", "20000"}:
            if isinstance(payload.get("errors"), list) and payload.get("errors"):
                return False
    return True


def _is_transient_api_failure(response: Mapping[str, Any] | None) -> bool:
    if response is None:
        return True
    status = response.get("status")
    if isinstance(status, int):
        if status == 0 or status in (408, 429, 500, 502, 503, 504):
            return True
        if 400 <= status < 500:
            return False
        if 200 <= status < 300:
            payload = response.get("json")
            if isinstance(payload, Mapping) and (payload.get("success") is False or payload.get("ok") is False):
                return False
            return False
    err = str(response.get("error") or "")
    return any(tok in err.lower() for tok in ("timeout", "timed out", "connection", "reset", "refused", "网络", "连接"))


def _api_call_with_retry(
    api_request_fn: Callable[..., dict[str, Any]],
    environment: TcEnvironment,
    token: str,
    *,
    method: str,
    path: str,
    body: Any = None,
    query: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: int = 30,
) -> dict[str, Any]:
    attempt = 0
    last_exc: Exception | None = None
    while True:
        try:
            response = api_request_fn(
                environment,
                token,
                method=method,
                path=path,
                body=body,
                query=dict(query) if isinstance(query, Mapping) else query,
                headers=dict(headers or {}),
                timeout=max(5, int(timeout)),
            )
        except Exception as exc:
            last_exc = exc
            msg = str(exc).lower()
            transient = any(tok in msg for tok in ("timeout", "timed out", "connection", "connecterror", "reset", "refused", "broken pipe", "网络", "连接", "502", "503", "504", "bad gateway", "service unavailable", "gateway timeout"))
            if attempt == 0 and transient:
                attempt += 1
                time.sleep(1.0)
                continue
            raise
        if attempt == 0 and _is_transient_api_failure(response):
            attempt += 1
            time.sleep(1.0)
            continue
        if isinstance(response, dict):
            response = dict(response)
            response["_networkRetries"] = attempt
        return response


def _extract_records_list(payload: Any) -> list[dict[str, Any]]:
    candidates: list[Any] = []
    if isinstance(payload, Mapping):
        data = payload.get("data")
        if data is None and ("records" in payload or "list" in payload or "rows" in payload or "items" in payload):
            data = payload
        if isinstance(data, list):
            candidates = data
        elif isinstance(data, Mapping):
            for key in ("records", "list", "rows", "items", "content", "result", "data"):
                if isinstance(data.get(key), list):
                    candidates = data[key]
                    break
            else:
                candidates = [data]
    elif isinstance(payload, list):
        candidates = payload
    return [dict(item) for item in candidates if isinstance(item, Mapping)]


def _project_field_path(value: Any, dotted: str) -> Any:
    current = value
    for part in str(dotted).split("."):
        if not part:
            continue
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        elif isinstance(current, (list, tuple)) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return None
    return current


def _match_lookup_record(record: Mapping[str, Any], where: Mapping[str, Any] | None, variables: Mapping[str, Any]) -> bool:
    if not where:
        return True
    for key, expected in where.items():
        actual = _project_field_path(record, str(key))
        if isinstance(expected, str) and "{{" in expected:
            expected = resolve_templates(expected, dict(variables))
        if not _loose_equal(actual, expected):
            return False
    return True


def _execute_case(
    case: Mapping[str, Any],
    *,
    manifest: Mapping[str, Any],
    environment: TcEnvironment,
    capability_set: CapabilitySet,
    adapter: BrowserCommandAdapter,
    ensure_auth: Callable[[], tuple[str, dict[str, str]]],
    api_request_fn: Callable[..., dict[str, Any]],
    db_query_runner: Callable[..., Any],
    evidence_root: Path,
    run_id: str,
    object_prefix: str,
    session: str,
    doc_id: str,
    timeout_seconds: int,
    secret_pool: list[str],
    request_timeout_seconds: int,
    stats: CaseStats | None = None,
    owned: dict[str, set[str]] | None = None,
    doc_id_by_path: Mapping[str, str] | None = None,
    duplicate_case_ids: set[str] | None = None,
    warehouse_cache: dict[str, str] | None = None,
    warehouse_lock: threading.Lock | None = None,
    browser_session: str | None = None,
    repair_attempts: int = 0,
    attempt_number: int = 1,
) -> tuple[dict[str, Any], CaseStats]:
    case_id = str(case["id"])
    document_path = str(case.get("documentPath") or "")
    action_session = str(browser_session or session)
    started = time.monotonic()
    case_deadline = float("inf")
    stats = stats if stats is not None else CaseStats()
    teardown_done = False
    owned = _new_owned_registry()
    doc_id_by_path = doc_id_by_path or {}
    duplicate_case_ids = duplicate_case_ids or set()
    effective_assertions = 0
    assertion_failures: list[str] = []
    prereq_errors: list[str] = []
    env_blockers: list[str] = []
    skipped_browser_steps = 0
    action_errors: list[str] = []
    class _PersistingLogList(list):
        def __init__(self, channel: str) -> None:
            super().__init__()
            self._channel = channel

        def flush_to_disk(self) -> None:
            if not self:
                return
            case_dir.mkdir(parents=True, exist_ok=True)
            lines = [
                json.dumps(
                    _redact_value(environment, item, secret_pool),
                    ensure_ascii=False,
                    sort_keys=True,
                    default=str,
                )
                for item in self
            ]
            write_text(case_dir / f"{self._channel}.log", "\n".join(lines) + "\n")

        def append(self, entry: Any) -> None:
            super().append(entry)
            self.flush_to_disk()

    logs: dict[str, list[Mapping[str, Any]]] = {
        "browser": _PersistingLogList("browser"),
        "api": _PersistingLogList("api"),
        "db": _PersistingLogList("db"),
    }
    case_dir = evidence_root / doc_id / case_id
    if attempt_number > 1 and case_dir.exists():
        shutil.rmtree(case_dir)
    screenshot_dir = case_dir / "screenshots"
    variables = _build_runtime_variables(
        environment,
        run_id=run_id,
        object_prefix=object_prefix,
        session=session,
        doc_id=doc_id,
        document_path=document_path,
        case_id=case_id,
    )
    case_digits = re.sub(r"\D", "", case_id)[-3:] or "000"
    run_short = re.sub(r"[^A-Za-z0-9]", "", run_id)[-6:]
    short_seed = f"R{run_short}{case_digits}{uuid.uuid4().hex[:4]}"
    variables["shortKey"] = short_seed
    variables["vars"]["shortKey"] = short_seed
    variables["bizId"] = int(uuid.uuid4().int % 1_000_000_000_000) + int(case_digits) * 1000
    variables["vars"]["bizId"] = variables["bizId"]
    variables["caseBizId"] = int(uuid.uuid4().int % 1_000_000_000_000) + int(case_digits) * 1000
    variables["vars"]["caseBizId"] = variables["caseBizId"]
    transfer_task_cfg = getattr(environment, "transfer_task", {}) or {}
    default_warehouse_id = str(transfer_task_cfg.get("warehouse_id") or "").strip()
    case_payload_text = json.dumps(
        {
            "fixtures": case.get("fixtures") or [],
            "browser": case.get("browser") or [],
            "apiAssertions": case.get("apiAssertions") or [],
            "dbAssertions": case.get("dbAssertions") or [],
        },
        ensure_ascii=False,
        default=str,
    )
    needs_warehouse = (
        "warehouseId" in case_payload_text or "caseWarehouseId" in case_payload_text
    )
    if not default_warehouse_id and needs_warehouse:
        with warehouse_lock if warehouse_lock is not None else nullcontext():
            if warehouse_cache is not None and warehouse_cache.get("warehouseId") is not None:
                default_warehouse_id = warehouse_cache["warehouseId"]
            else:
                resolved_via_api = False
                try:
                    token, headers = ensure_auth()
                    wh_resp = _api_call_with_retry(
                        api_request_fn,
                        environment,
                        token,
                        method="POST",
                        path="/api/warehouse/list",
                        body={"pageNum": 1, "pageSize": 20},
                        timeout=request_timeout_seconds,
                        headers=headers,
                    )
                    wh_records = _extract_records_list(wh_resp.get("json") if isinstance(wh_resp, Mapping) else None)
                    for rec in wh_records:
                        wid = rec.get("id") or rec.get("warehouseId")
                        if wid is not None and str(wid).strip():
                            default_warehouse_id = str(wid).strip()
                            resolved_via_api = True
                            break
                except Exception:
                    resolved_via_api = False
                if not resolved_via_api:
                    try:
                        warehouse_rows = db_query_runner(
                            environment,
                            "SELECT DISTINCT warehouse_id FROM t_business_warehouse_position "
                            "WHERE warehouse_id IS NOT NULL LIMIT 1",
                        )
                        if (
                            isinstance(warehouse_rows, list)
                            and warehouse_rows
                            and isinstance(warehouse_rows[0], Mapping)
                        ):
                            default_warehouse_id = str(
                                warehouse_rows[0].get("warehouse_id") or ""
                            ).strip()
                            if default_warehouse_id:
                                stats.db_fallback_used = True
                                reason = "无可用仓库查询 API 返回仓库 ID，准备阶段通过只读查询获取 warehouseId"
                                if reason not in stats.db_fallback_reasons:
                                    stats.db_fallback_reasons.append(reason)
                        logs["db"].append(
                            {
                                "index": 0,
                                "sql": "SELECT DISTINCT warehouse_id FROM t_business_warehouse_position WHERE warehouse_id IS NOT NULL LIMIT 1",
                                "rowCount": len(warehouse_rows) if isinstance(warehouse_rows, list) else 0,
                                "preludeFallback": True,
                                "countAsAssertion": False,
                                "purpose": "resolve warehouseId after API lookup failed",
                            }
                        )
                    except Exception:
                        default_warehouse_id = ""
                if warehouse_cache is not None:
                    warehouse_cache["warehouseId"] = default_warehouse_id
    variables["warehouseId"] = default_warehouse_id
    variables["vars"]["warehouseId"] = default_warehouse_id
    variables["caseWarehouseId"] = default_warehouse_id
    variables["vars"]["caseWarehouseId"] = variables["caseWarehouseId"]
    variables["areaOrder"] = 1000 + int(case_digits)
    variables["vars"]["areaOrder"] = variables["areaOrder"]
    variables["areaOrder2"] = 2000 + int(case_digits)
    variables["vars"]["areaOrder2"] = variables["areaOrder2"]
    variables["areaOrder3"] = 3000 + int(case_digits)
    variables["vars"]["areaOrder3"] = variables["areaOrder3"]
    variables["transferTask"] = getattr(environment, "transfer_task", {}) or {}
    owned_area_meta = variables.setdefault("_ownedAreaMeta", {})
    case_area_ids_before = set(owned.get("area_ids", set()))
    case_position_ids_before = set(owned.get("position_ids", set()))

    # Re-map fixture `area/add` areaOrder values to currently free integers in 30000..99999
    # preserving their relative order, so re-running `execute-tc` never collides with retained areas.
    area_order_map: dict[int, int] = {}
    free_area_orders: list[int] = []
    next_area_order_idx = 0
    has_area_add = any(
        str(f.get("path") or "").endswith("/area/add") or str(f.get("capability") or "").endswith("/area/add")
        for f in (case.get("fixtures") or [])
        if isinstance(f, Mapping)
    )
    if has_area_add:
        occupied_orders: set[int] = set()
        api_area_ok = False
        try:
            token, headers = ensure_auth()
            area_resp = _api_call_with_retry(
                api_request_fn,
                environment,
                token,
                method="POST",
                path="/api/warehouse/area/list",
                body={"pageNum": 1, "pageSize": 2000},
                timeout=request_timeout_seconds,
                headers=headers,
            )
            area_recs = _extract_records_list(area_resp.get("json") if isinstance(area_resp, Mapping) else None)
            for rec in area_recs:
                raw_order = rec.get("areaOrder")
                if raw_order is not None and str(raw_order).strip().lstrip("-").isdigit():
                    occupied_orders.add(int(str(raw_order)))
            api_area_ok = True
        except Exception:
            api_area_ok = False
        if not api_area_ok:
            try:
                occupied_rows = db_query_runner(
                    environment,
                    "SELECT DISTINCT area_order FROM t_business_warehouse_area WHERE is_deleted = '0' LIMIT 5000",
                )
                occupied_orders = {
                    int(str(row.get("area_order")))
                    for row in (occupied_rows or [])
                    if isinstance(row, Mapping) and str(row.get("area_order") or "").lstrip("-").isdigit()
                }
                stats.db_fallback_used = True
                reason = "库区列表 API 查询失败，准备阶段通过只读查询规避 areaOrder 冲突"
                if reason not in stats.db_fallback_reasons:
                    stats.db_fallback_reasons.append(reason)
                logs["db"].append(
                    {
                        "index": 0,
                        "sql": "SELECT DISTINCT area_order FROM t_business_warehouse_area WHERE is_deleted = '0' LIMIT 5000",
                        "rowCount": len(occupied_rows) if isinstance(occupied_rows, list) else 0,
                        "preludeFallback": True,
                            "countAsAssertion": False,
                        "purpose": "avoid areaOrder collision after area/list failed",
                    }
                )
            except Exception:
                pass
        free_area_orders = [v for v in range(30000, 100000) if v not in occupied_orders]

    def _remap_fixture_area_order(path: str, body: Any) -> Any:
        nonlocal next_area_order_idx
        if (
            not free_area_orders
            or not path.endswith("/area/add")
            or not isinstance(body, dict)
            or body.get("areaOrder") in (None, "")
        ):
            return body
        raw_order = body.get("areaOrder")
        key_val = int(str(raw_order)) if str(raw_order).strip().lstrip("-").isdigit() else str(raw_order)
        if key_val not in area_order_map:
            idx = min(len(free_area_orders) - 1, next_area_order_idx * 3)
            area_order_map[key_val] = free_area_orders[idx]
            next_area_order_idx += 1
        updated = dict(body)
        updated["areaOrder"] = area_order_map[key_val]
        return updated

    blocked_reason = str(case.get("blockedReason") or "").strip()
    fixture_list = [
        item for item in case.get("fixtures") or [] if isinstance(item, Mapping)
    ]
    browser_actions = [
        item for item in case.get("browser") or [] if isinstance(item, Mapping)
    ]
    api_assertions = [
        item for item in case.get("apiAssertions") or [] if isinstance(item, Mapping)
    ]
    db_assertions = [
        item for item in case.get("dbAssertions") or [] if isinstance(item, Mapping)
    ]

    def _case_data_summary() -> str:
        declared = str(case.get("dataSummary") or "").strip()
        if declared:
            return declared
        return _data_summary(case, stats.created_objects, len(fixture_list))

    def _case_screenshot_paths() -> list[str]:
        case_dirname = tc_evidence_case_dirname(
            case_id, document_path, doc_id_by_path, duplicate_case_ids
        )
        if not screenshot_dir.is_dir():
            return []
        return [
            tc_evidence_relative_path(case_dirname, p.name)
            for p in sorted(screenshot_dir.glob("*.png"), key=lambda item: item.name)
            if p.is_file()
        ]

    def _quarantine_owned_positions() -> list[str]:
        """Disable still-enabled positions created by THIS case, even if it later ends as blocked/failed."""
        new_area_ids = {
            aid for aid in owned.get("area_ids", set()) if aid and aid not in case_area_ids_before
        }
        area_ids = sorted(new_area_ids)
        if not area_ids:
            return []
        warnings: list[str] = []
        try:
            token, headers = ensure_auth()
        except Exception as exc:
            return [f"收尾隔离登录态获取失败: {type(exc).__name__}"]
        seen_positions: set[str] = set()
        for aid in area_ids:
            try:
                listing = api_request_fn(
                    environment,
                    token,
                    method="POST",
                    path="/api/warehouse/position/list",
                    body={"areaId": str(aid), "pageNum": 1, "pageSize": 200},
                    query=None,
                    headers=dict(headers),
                    timeout=10,
                )
            except Exception as exc:
                warnings.append(f"库区 {aid} 库位查询失败: {type(exc).__name__}")
                continue
            payload = listing.get("json") if isinstance(listing, Mapping) else None
            data = payload.get("data") if isinstance(payload, Mapping) else None
            records = data.get("records") if isinstance(data, Mapping) else (data if isinstance(data, list) else [])
            if not isinstance(records, list):
                records = []
            for rec in records:
                if not isinstance(rec, Mapping):
                    continue
                pid = str(rec.get("id") or rec.get("positionId") or "")
                if not pid or pid in seen_positions:
                    continue
                seen_positions.add(pid)
                if str(rec.get("status")) == "1":
                    continue
                body = {
                    "id": pid,
                    "areaId": str(rec.get("areaId") or aid),
                    "positionCode": str(rec.get("positionCode") or rec.get("code") or pid),
                    "positionName": str(rec.get("positionName") or rec.get("positionCode") or pid),
                    "columnNo": rec.get("columnNo") or 1,
                    "rowNo": rec.get("rowNo") or 1,
                    "maxStackLayers": max(1, int(rec.get("maxStackLayers") or 1)),
                    "status": "1",
                }
                try:
                    resp = api_request_fn(
                        environment,
                        token,
                        method="POST",
                        path="/api/warehouse/position/update",
                        body=body,
                        query=None,
                        headers=dict(headers),
                        timeout=10,
                    )
                except Exception as exc:
                    warnings.append(f"库位 {pid} 收尾禁用异常: {type(exc).__name__}")
                    continue
                rjson = resp.get("json") if isinstance(resp, Mapping) else None
                ok = isinstance(rjson, Mapping) and rjson.get("success") is True
                logs["api"].append(
                    {
                        "stage": "teardown_quarantine",
                        "path": "/api/warehouse/position/update",
                        "positionId": pid,
                        "statusCode": resp.get("status") if isinstance(resp, Mapping) else None,
                        "ok": ok,
                        "response": rjson,
                    }
                )
                if not ok:
                    warnings.append(f"库位 {pid} 收尾禁用未成功")
        return warnings

    def finish(status: str, note: str = "") -> tuple[dict[str, Any], CaseStats]:
        nonlocal teardown_done
        if not teardown_done:
            teardown_done = True
            try:
                quarantine_warnings = _quarantine_owned_positions()
            except Exception as exc:
                quarantine_warnings = [f"收尾隔离异常: {type(exc).__name__}"]
            if quarantine_warnings:
                note = (note + " | " if note else "") + "收尾隔离告警: " + "；".join(quarantine_warnings[:3])
        for channel_list in logs.values():
            if isinstance(channel_list, _PersistingLogList):
                channel_list.flush_to_disk()
        stats.read_only_assertions = _count_readonly_assertions_from_logs(logs)
        stats.browser_logs = 1 if (case_dir / "browser.log").is_file() else 0
        shot_paths = _case_screenshot_paths()
        evidence = f"{len(shot_paths)} 张截图" if shot_paths else "无执行证据"
        payload = _failure_payload(
            case=case,
            status=status,
            duration=format_duration(time.monotonic() - started),
            data_summary=_case_data_summary(),
            evidence=evidence,
            note=note or str(case.get("note") or "").strip(),
            environment=environment,
            extra_secrets=secret_pool,
            screenshots=shot_paths,
        )
        payload["createdObjects"] = int(stats.created_objects)
        payload["reusedObjects"] = int(stats.reused_objects)
        payload["repairAttempts"] = max(0, int(repair_attempts))
        payload["attempts"] = int(attempt_number)
        payload["dbFallbackUsed"] = bool(stats.db_fallback_used)
        if stats.db_fallback_reasons:
            payload["dbFallbackReasons"] = list(dict.fromkeys(stats.db_fallback_reasons))[:10]
        if stats.blocker_chain:
            payload["blockerChain"] = list(stats.blocker_chain)[:20]
        if not note and status == "passed":
            payload.pop("note", None)
        return payload, stats

    if blocked_reason:
        return finish("blocked", blocked_reason)


    # 1. Fixtures via open business APIs (non-business hardlines and per-case terminal ownership apply).
    browser_deadline: float | None = None
    failed_fixture_aliases: set[str] = set()

    def _call_api_once(
        *,
        method: str,
        path: str,
        body: Any,
        query: Mapping[str, Any] | None,
        timeout_sec: int,
    ) -> dict[str, Any]:
        token, headers = ensure_auth()
        return _api_call_with_retry(
            api_request_fn,
            environment,
            token,
            method=method,
            path=path,
            body=body,
            query=query,
            headers=headers,
            timeout=timeout_sec,
        )

    def _apply_entity_to_alias(
        entity_var: dict[str, Any],
        *,
        alias: str,
        source: str,
        method: str,
        path: str,
        body: Any,
        payload_json: Any,
    ) -> None:
        if source == "created":
            kind = _entity_kind_for_path(path, body if isinstance(body, Mapping) else None)
            if isinstance(entity_var.get("id"), (str, int)) and not isinstance(entity_var.get("id"), bool) and str(entity_var["id"]).strip():
                owned["all_ids"].add(str(entity_var["id"]).strip())
            record = entity_var.get("record")
            if isinstance(record, Mapping):
                _register_created_entity_ids(record, owned, entity_kind=kind)
            _register_created_entity_ids(entity_var, owned, entity_kind=kind)
        else:
            rec_id = entity_var.get("id")
            if rec_id is not None and str(rec_id).strip():
                owned["reused_ids"].add(str(rec_id).strip())
            rec = entity_var.get("record")
            if isinstance(rec, Mapping):
                for k in ("id", "areaId", "positionId", "containerId"):
                    if rec.get(k) is not None and str(rec.get(k)).strip():
                        owned["reused_ids"].add(str(rec[k]).strip())
                for k in ("code", "taskCode", "positionCode", "containerCode"):
                    if rec.get(k) is not None and str(rec[k]).strip():
                        owned["reused_codes"].add(str(rec[k]).strip())
        variables[alias] = entity_var
        _store_variable(variables, alias, entity_var)

    def _build_entity_var_from_response(
        payload_json: Any,
        *,
        fallback_id: str,
        method: str,
        path: str,
        body: Any,
        short_key: str,
        object_key: str,
        lookup_spec: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        identifier = _extract_created_identifier(payload_json, "")
        entity_var: dict[str, Any] = {
            "id": identifier or fallback_id,
            "key": short_key,
            "objectKey": object_key,
            "response": payload_json,
        }
        storage_payload = payload_json.get("data") if isinstance(payload_json, Mapping) else None
        storage_items = (
            storage_payload
            if isinstance(storage_payload, list)
            else ([storage_payload] if isinstance(storage_payload, Mapping) else [])
        )
        for storage_item in storage_items:
            if isinstance(storage_item, Mapping) and storage_item.get("storageId") is not None:
                entity_var["storageId"] = str(storage_item.get("storageId"))
                break

        found_rec = None
        if lookup_spec is not None:
            try:
                lmethod = str(lookup_spec.get("method") or "POST").upper()
                lpath = str(lookup_spec.get("path") or "")
                lbody = resolve_templates(lookup_spec.get("body") or {}, variables)
                lquery = resolve_templates(lookup_spec.get("query") or {}, variables)
                lresp = _call_api_once(
                    method=lmethod,
                    path=lpath,
                    body=lbody if lbody else None,
                    query=lquery if lquery else None,
                    timeout_sec=request_timeout_seconds,
                )
                recs = _extract_records_list(lresp.get("json") if isinstance(lresp, Mapping) else None)
                where = lookup_spec.get("where") if isinstance(lookup_spec.get("where"), Mapping) else None
                matched = [r for r in recs if _match_lookup_record(r, where, variables)]
                if matched:
                    found_rec = matched[0]
            except Exception:
                found_rec = None

        if found_rec is None:
            try:
                rec, _ = _lookup_created_entity(
                    path=path,
                    resolved_body=body if isinstance(body, Mapping) else {},
                    environment=environment,
                    token=ensure_auth()[0],
                    headers=ensure_auth()[1],
                    api_request_fn=api_request_fn,
                    timeout=request_timeout_seconds,
                )
                found_rec = rec
            except Exception:
                found_rec = None

        if isinstance(found_rec, Mapping):
            entity_var.update(found_rec)
            entity_var["record"] = found_rec
            entity_var["id"] = str(found_rec.get("id") or identifier or fallback_id)
            if found_rec.get("code") is not None:
                entity_var["taskCode"] = entity_var.get("taskCode") or found_rec.get("code")
        return entity_var

    def _execute_single_fixture_call(
        spec: Mapping[str, Any],
        *,
        index: int,
        alias: str,
        require_object_key: bool,
        purpose: str,
    ) -> tuple[bool, dict[str, Any] | None, str, dict[str, Any], dict[str, Any]]:
        method, path = _call_spec_method_path(spec)
        body = resolve_templates(spec.get("body"), variables) if spec.get("body") is not None else {}
        query = resolve_templates(spec.get("query"), variables) if spec.get("query") is not None else {}
        body = _remap_fixture_area_order(path, body)
        if body is None:
            body = {}
        intent = classify_api_intent(method, path)
        is_create_like = intent == "create" and method in {"POST", "PUT"}
        object_key = f"{object_prefix}{doc_id}-{case_id}-{index}"
        short_key = f"{short_seed}{index}"[:28]
        # Keep stable variable templates for this fixture
        variables["objectKey"] = object_key
        variables["shortKey"] = short_key
        variables["identifier"] = short_key
        variables["fixtureIndex"] = index
        variables["bizId"] = int(variables.get("bizId") or 0) + 1
        # Re-resolve templates that reference {{objectKey}}/{{shortKey}} after setting them for this step
        body = resolve_templates(spec.get("body"), variables) if spec.get("body") is not None else {}
        query = resolve_templates(spec.get("query"), variables) if spec.get("query") is not None else {}
        body = _remap_fixture_area_order(path, body)

        own_err = validate_api_request_ownership(
            {"method": method, "path": path, "query": query, "body": body},
            owned,
            method_name=str(spec.get("methodName") or ""),
        )
        if own_err:
            entry = {"stage": "fixture", "origin": "action", "countAsCreate": False, "index": index, "alias": alias, "intent": intent, "method": method, "path": path, "body": body, "query": query, "error": own_err}
            logs["api"].append(entry)
            return False, None, own_err, entry, {}

        if is_create_like and require_object_key:
            if not (
                _contains_template_value(body, object_key)
                or _contains_template_value(query, object_key)
                or _contains_template_value(body, short_key)
                or _contains_template_value(query, short_key)
            ):
                note = "FIXTURE_OBJECT_KEY_REQUIRED: 新建类 fixture 解析后的 body/query 必须包含本次 objectKey 或 shortKey"
                entry = {"stage": "fixture", "origin": "action", "countAsCreate": False, "index": index, "alias": alias, "intent": intent, "method": method, "path": path, "body": body, "query": query, "error": note}
                logs["api"].append(entry)
                return False, None, note, entry, {}

        try:
            resp = _call_api_once(
                method=method,
                path=path,
                body=body if body else None,
                query=query if query else None,
                timeout_sec=request_timeout_seconds,
            )
        except Exception as exc:
            err_text = f"API_FIXTURE_ERROR: {exc}"
            entry = {"stage": "fixture", "origin": "action", "countAsCreate": False, "index": index, "alias": alias, "intent": intent, "method": method, "path": path, "body": body, "query": query, "error": err_text}
            logs["api"].append(entry)
            return False, None, err_text, entry, {}

        status_code = resp.get("status")
        payload_json = resp.get("json")
        ok = _is_api_response_success(resp)
        log_entry = {
            "stage": "fixture",
            "origin": "created" if (ok and is_create_like) else "action",
            "countAsCreate": bool(ok and is_create_like),
            "index": index,
            "alias": alias,
            "intent": intent,
            "objectKey": object_key if is_create_like else None,
            "shortKey": short_key,
            "method": method,
            "path": path,
            "body": body,
            "query": query,
            "status": status_code,
            "response": payload_json,
        }
        if ok:
            logs["api"].append(log_entry)
            entity_var = _build_entity_var_from_response(
                payload_json,
                fallback_id="",
                method=method,
                path=path,
                body=body if isinstance(body, Mapping) else {},
                short_key=short_key,
                object_key=object_key,
                lookup_spec=spec.get("lookup") if isinstance(spec.get("lookup"), Mapping) else None,
            )
            return True, entity_var, "", log_entry, entity_var

        fail_msg = _fixture_failure_message(payload_json, status_code)
        if status_code in (401, 403):
            env_blockers.append(f"API_FIXTURE_AUTH {alias} ({path}): HTTP {status_code}")
        log_entry["error"] = fail_msg
        logs["api"].append(log_entry)
        return False, None, f"API_FIXTURE_FAILED {alias} ({method} {path}): {fail_msg}", log_entry, {}

    fixture_errors: list[str] = []
    for index, fixture in enumerate(fixture_list, 1):
        alias = str(fixture.get("alias") or f"fixture{index}")
        variables["objectKey"] = f"{object_prefix}{doc_id}-{case_id}-{index}"
        variables["shortKey"] = f"{short_seed}{index}"[:28]
        try:
            validate_fixture(fixture)
        except (PlanValidationError, TemplateResolutionError) as exc:
            code = str(exc)
            fixture_errors.append(f"{alias}: {code}")
            prereq_errors.append(f"{alias}: {code}")
            logs["api"].append({"stage": "fixture", "index": index, "alias": alias, "error": code})
            continue

        try:
            reuse = fixture.get("reuseOrCreate")
            if isinstance(reuse, Mapping):
                lookup = reuse.get("lookup") if isinstance(reuse.get("lookup"), Mapping) else None
                create = reuse.get("create") if isinstance(reuse.get("create"), Mapping) else None
                create_where = reuse.get("where") if isinstance(reuse.get("where"), Mapping) else None
                matched_record = None
                lookup_error = ""
                if lookup is not None:
                    lmethod, lpath = _call_spec_method_path(lookup)
                    lbody = resolve_templates(lookup.get("body"), variables) if lookup.get("body") is not None else None
                    lquery = resolve_templates(lookup.get("query"), variables) if lookup.get("query") is not None else None
                    try:
                        lresp = _call_api_once(
                            method=lmethod,
                            path=lpath,
                            body=lbody,
                            query=lquery,
                            timeout_sec=request_timeout_seconds,
                        )
                        logs["api"].append(
                            {
                                "stage": "fixture_lookup",
                                "index": index,
                                "alias": alias,
                                "method": lmethod,
                                "path": lpath,
                                "body": lbody,
                                "query": lquery,
                                "status": lresp.get("status"),
                                "response": lresp.get("json"),
                            }
                        )
                        if _is_api_response_success(lresp):
                            recs = _extract_records_list(lresp.get("json"))
                            matched_records = [r for r in recs if _match_lookup_record(r, create_where, variables)]
                            if matched_records:
                                matched_record = matched_records[0]
                        else:
                            lookup_error = _fixture_failure_message(lresp.get("json"), lresp.get("status"))
                    except Exception as exc:
                        lookup_error = str(exc)

                if matched_record is not None:
                    stats.reused_objects += 1
                    entity_var = dict(matched_record)
                    rid = matched_record.get("id")
                    entity_var["id"] = rid if rid is not None else ""
                    entity_var["key"] = str(matched_record.get("code") or matched_record.get("containerCode") or matched_record.get("positionCode") or rid or alias)
                    entity_var["objectKey"] = entity_var["key"]
                    entity_var["record"] = matched_record
                    entity_var["reused"] = True
                    _apply_entity_to_alias(entity_var, alias=alias, source="reused", method="GET", path="", body={}, payload_json={})
                    logs["api"].append(
                        {
                            "stage": "fixture_reuse",
                            "index": index,
                            "alias": alias,
                            "id": entity_var.get("id"),
                            "record": matched_record,
                            "origin": "reused",
                        }
                    )
                    continue

                if create is None:
                    reason_msg = (
                        f"未查到可复用的已有数据且未配置 create 造数接口"
                        + (f"（lookup 失败: {lookup_error}）" if lookup_error else "")
                    )
                    fixture_errors.append(f"{alias}: {reason_msg}")
                    prereq_errors.append(f"{alias}: {reason_msg}")
                    failed_fixture_aliases.add(alias)
                    stats.blocker_chain.append(
                        {"alias": alias, "step": index, "stage": "lookup", "error": reason_msg}
                    )
                    continue

                c_alias = f"{alias}_created"
                ok, entity_var, err_msg, log_entry, _ = _execute_single_fixture_call(
                    create,
                    index=index,
                    alias=c_alias,
                    require_object_key=False,
                    purpose="reuseOrCreate.create",
                )
                if not ok and create_where is None:
                    # retry create without shortKey enforcement disabled already; keep single fail
                    pass
                if ok and entity_var is not None:
                    stats.created_objects += 1
                    _register_storage_ids(entity_var.get("response"), owned)
                    rec = entity_var.get("record") if isinstance(entity_var.get("record"), Mapping) else {}
                    for key in ("code", "taskCode"):
                        val = entity_var.get(key) or rec.get(key)
                        if val is not None and str(val).strip():
                            owned["all_codes"].add(str(val).strip())
                            owned["task_codes"].add(str(val).strip())
                    _apply_entity_to_alias(entity_var, alias=alias, source="created", method="POST", path=str(log_entry.get("path") or ""), body=log_entry.get("body"), payload_json=entity_var.get("response"))
                else:
                    allow_failure = fixture.get("allowFailure") is True
                    fixture_errors.append(f"{alias}: {err_msg}")
                    if not allow_failure:
                        prereq_errors.append(f"{alias}: {err_msg}")
                        failed_fixture_aliases.add(alias)
                    stats.blocker_chain.append({"alias": alias, "step": index, "stage": "create", "method": log_entry.get("method"), "path": log_entry.get("path"), "error": err_msg})
                continue

            ok, entity_var, err_msg, log_entry, _ = _execute_single_fixture_call(
                fixture,
                index=index,
                alias=alias,
                require_object_key=True,
                purpose="fixture",
            )
            method = str(log_entry.get("method") or fixture.get("method") or "POST").upper()
            path = str(log_entry.get("path") or fixture.get("path") or "")
            intent = classify_api_intent(method, path)
            is_create_like = intent == "create" and method in {"POST", "PUT"}
            if ok and entity_var is not None:
                if is_create_like:
                    stats.created_objects += 1
                    _register_storage_ids(entity_var.get("response"), owned)
                    _register_owned_create_sources({"path": path, "body": log_entry.get("body")}, owned)
                    _register_owned_descendant_tasks(entity_var.get("response"), owned)
                    _apply_entity_to_alias(entity_var, alias=alias, source="created", method=method, path=path, body=log_entry.get("body"), payload_json=entity_var.get("response"))
                    # Ensure downstream task ids from create body/query are tracked when linked
                    rec = entity_var.get("record") if isinstance(entity_var.get("record"), Mapping) else {}
                    tid = str(entity_var.get("id") or rec.get("id") or "")
                    if tid:
                        owned["task_ids"].add(tid)
                    tcode = str(entity_var.get("code") or rec.get("code") or "")
                    if tcode:
                        owned["task_codes"].add(tcode)
                    if entity_var.get("storageId") is not None and str(entity_var.get("storageId")).strip():
                        owned["storage_ids"].add(str(entity_var.get("storageId")).strip())
                else:
                    # Non-create fixtures (query / state action on existing or own objects)
                    # Only track IDs when this call genuinely produced a new owned id (not terminal mutation of reused ids)
                    resp_json = log_entry.get("response")
                    if isinstance(entity_var, dict):
                        entity_var = {**entity_var}
                    variables[alias] = entity_var
                    _store_variable(variables, alias, entity_var)
                    if entity_var and entity_var.get("response"):
                        _register_storage_ids(entity_var.get("response"), owned)
                    # For ownership on /area/update, /position/update of self-created objects, map body id into owned only if created earlier (already there)
            else:
                if fixture.get("allowFailure") is True:
                    variables[alias] = {"error": err_msg, "ok": False}
                    continue
                fixture_errors.append(f"{alias}: {err_msg}")
                prereq_errors.append(f"{alias}: {err_msg}")
                failed_fixture_aliases.add(alias)
                if log_entry.get("method"):
                    stats.blocker_chain.append(
                        {
                            "alias": alias,
                            "step": index,
                            "stage": "fixture",
                            "method": log_entry.get("method"),
                            "path": log_entry.get("path"),
                            "error": err_msg,
                        }
                    )
        except TemplateResolutionError as exc:
            msg = f"{alias} 模板未解析: {exc}"
            fixture_errors.append(msg)
            prereq_errors.append(msg)
            failed_fixture_aliases.add(alias)
        except Exception as exc:
            msg = f"{alias} 执行异常: {type(exc).__name__}: {exc}"
            fixture_errors.append(msg)
            prereq_errors.append(msg)
            failed_fixture_aliases.add(alias)

    # Reset shortKey back to case-level seed after fixture loop
    variables["shortKey"] = short_seed
    variables["vars"]["shortKey"] = short_seed

    # Pre-prune browser actions that reference failed fixture aliases so we fail fast with clear blocker reason
    browser_deadline = time.monotonic() + max(30.0, float(timeout_seconds))

    # 2. Browser actions in the visible TaskSpace (browser phase gets its own independent budget).
    case_deadline = browser_deadline if browser_deadline is not None else time.monotonic() + max(30.0, float(timeout_seconds))
    if browser_actions and not prereq_errors:
        case_dir.mkdir(parents=True, exist_ok=True)
        screenshot_dir.mkdir(parents=True, exist_ok=True)
        case_on_app_page = _is_mobile_document(document_path)
        screenshots_taken = 0
        has_goto_action = False
        goto_succeeded = False
        page_action_succeeded = False
        for step, raw_action in enumerate(browser_actions, 1):
            remaining_ms = int((case_deadline - time.monotonic()) * 1000)
            if remaining_ms <= 0:
                action_errors.append(f"CASE_TIMEOUT: 浏览器步骤超过 {timeout_seconds}s 上限")
                break
            kind = _canonical_action_type(raw_action.get("type") or raw_action.get("action"))
            if kind == "goto":
                has_goto_action = True
            screenshot_path = (
                screenshot_dir / f"{case_id}-{step:02d}.png"
                if kind == "screenshot"
                else None
            )
            if screenshot_path is not None:
                screenshot_path.parent.mkdir(parents=True, exist_ok=True)
                screenshot_path.unlink(missing_ok=True)
            try:
                doc_default_origin = (
                    "app"
                    if str(raw_action.get("origin") or "").strip().lower() not in {"web", "app"}
                    and _is_mobile_document(document_path)
                    else ""
                )
                normalized = normalize_browser_action(
                    raw_action,
                    environment=environment,
                    variables=variables,
                    timeout_ms=min(remaining_ms, 60000),
                    screenshot_path=screenshot_path,
                    default_origin=doc_default_origin or "web",
                )
            except TemplateResolutionError as exc:
                logs["browser"].append({"step": step, "skipped": True, "error": str(exc), "rawType": kind})
                skipped_browser_steps += 1
                prereq_errors.append(f"浏览器步骤 {step}({kind}) 因变量缺失跳过: {exc}")
                continue
            except PlanValidationError as exc:
                logs["browser"].append({"step": step, "action": dict(raw_action), "error": f"ACTION_INVALID: {exc}"})
                action_errors.append(f"步骤 {step} ACTION_INVALID: {exc}")
                continue
            if isinstance(normalized.get("timeout"), int):
                normalized["timeout"] = max(1000, min(normalized["timeout"], remaining_ms))
            if isinstance(normalized.get("ms"), int):
                normalized["ms"] = min(normalized["ms"], remaining_ms)
            context = BrowserActionContext(
                session=action_session,
                run_id=run_id,
                case_id=case_id,
                step=step,
                timeout_ms=max(2000, min(remaining_ms, 90000)),
                evidence_dir=case_dir,
                screenshot_path=screenshot_path,
                app_origin=environment.app_origin,
                    web_origin=environment.web_origin,
                auth_token=(
                        ensure_auth()[0]
                        if (
                            kind == "goto"
                            and is_app_page_url(normalized.get("url"), environment.app_origin)
                        )
                        or (kind == "apiRequest" and case_on_app_page)
                    else ""
                ),
            )
            screenshot_logical_path = ""
            log_action = normalized
            if kind == "screenshot" and screenshot_path is not None:
                screenshot_logical_path = (
                    f".data/evidence/tc/{run_id}/{doc_id}/{case_id}/screenshots/"
                    f"{screenshot_path.name}"
                )
                log_action = dict(normalized)
                log_action["path"] = screenshot_logical_path
            elif kind == "apiRequest":
                log_action = {k: v for k, v in normalized.items() if k != "body" or len(json.dumps(v, ensure_ascii=False, default=str)) < 2000}
            entry: dict[str, Any] = {"step": step, "action": log_action}

            if kind == "setVar":
                variables[str(normalized["name"])] = normalized.get("value")
                variables.setdefault("vars", {})[str(normalized["name"])] = normalized.get("value")
                logs["browser"].append({"step": step, "action": log_action, "response": {"ok": True, "value": normalized.get("value")}})
                continue

            if kind == "assertVar":
                found, actual_val = _lookup_variable(str(normalized["name"]), variables)
                ok, shown, msg = evaluate_var_assertion(found, actual_val, normalized)
                if not found and not ok:
                    prereq_errors.append(msg)
                    logs["browser"].append(
                        {
                            "step": step,
                            "skipped": True,
                            "rawType": kind,
                            "error": msg,
                        }
                    )
                    skipped_browser_steps += 1
                    continue
                logs["browser"].append(
                    {
                        **entry,
                        "response": {
                            "ok": ok,
                            "actual": shown if len(json.dumps(shown, ensure_ascii=False, default=str)) < 3000 else _short_value(shown, 1200),
                            "error": msg or None,
                        },
                    }
                )
                if not ok:
                    note_extra = str(normalized.get("note") or "")
                    detail = msg + (f"（备注：{note_extra}）" if note_extra else "") + f"；实测值={_short_value(shown, 260)}"
                    assertion_failures.append(f"assertVar[{normalized['name']}]: {detail}")
                else:
                    effective_assertions += 1
                continue

            if kind == "clickRowButton" and str(normalized.get("buttonText") or "").strip() in {"取消", "删除", "作废", "关闭"}:
                row_code = str(normalized.get("rowCode") or "")
                if row_code not in _owned_created_codes(owned):
                    note = f"OWNERSHIP_CHECK_FAILED: 页面上执行终结类按钮（{normalized.get('buttonText')}）的目标编码 {row_code} 非本条用例本次自建"
                    logs["browser"].append({**entry, "response": {"ok": False, "error": note}})
                    prereq_errors.append(note)
                    continue
            if kind == "apiRequest":
                own_err = validate_api_request_ownership(normalized, owned)
                if own_err:
                    logs["browser"].append({**entry, "response": {"ok": False, "error": own_err}})
                    prereq_errors.append(own_err)
                    continue

            try:
                response = adapter.execute(normalized, context)
                if (
                    kind == "clickRowButton"
                    and isinstance(response, dict)
                    and "ROW_NOT_FOUND" in str(response.get("error") or "")
                    and case_deadline - time.monotonic() > 5
                ):
                    time.sleep(1.5)
                    response = adapter.execute(normalized, context)
            except BrowserUnavailableError:
                logs["browser"].append({**entry, "error": "BROWSER_UNAVAILABLE"})
                for channel_list in logs.values():
                    if isinstance(channel_list, _PersistingLogList):
                        channel_list.flush_to_disk()
                raise
            except BrowserActionError as exc:
                logs["browser"].append({**entry, "error": str(exc)})
                action_errors.append(f"{kind}: {exc}")
                continue
            if not isinstance(response, dict):
                logs["browser"].append({**entry, "error": "invalid adapter response"})
                action_errors.append(f"{kind}: 适配器返回非对象")
                continue
            response = dict(response)
            output_text = response.pop("_output", None)
            if kind == "goto" and response.get("ok") is not False:
                goto_succeeded = True
                case_on_app_page = is_app_page_url(
                    response.get("url") or normalized.get("url"),
                    environment.app_origin,
                )
            elif kind != "apiRequest" and response.get("ok") is not False:
                page_action_succeeded = True
            if output_text:
                logs["browser"].append({"step": step, "output": str(output_text)})
            response_for_log = response
            if kind == "screenshot" and screenshot_path is not None:
                resolved_screenshot = screenshot_path.resolve()
                screenshot_variants = sorted(
                    {
                        str(screenshot_path),
                        screenshot_path.as_posix(),
                        str(resolved_screenshot),
                        resolved_screenshot.as_posix(),
                    },
                    key=len,
                    reverse=True,
                )
                response_for_log = _replace_text_values(
                    response,
                    [
                        (variant, screenshot_logical_path)
                        for variant in screenshot_variants
                        if variant
                    ],
                )
            logs["browser"].append({**entry, "response": response_for_log})

            if kind == "screenshot":
                assert screenshot_path is not None
                if response.get("ok") is False or not _screenshot_from_response(
                    response, screenshot_path
                ):
                    screenshot_path.unlink(missing_ok=True)
                    action_errors.append(str(response.get("error") or "SCREENSHOT_MISSING: 截图未生成文件"))
                    continue
                stats.screenshots += 1
                screenshots_taken += 1
            elif kind == "snapshot":
                snapshot_text = str(response.get("snapshot") or response.get("text") or "")
                snapshot_dir = case_dir / "snapshots"
                snapshot_dir.mkdir(parents=True, exist_ok=True)
                write_text(
                    snapshot_dir / f"{case_id}-{step:02d}.txt",
                    redact_text(environment, snapshot_text, secret_pool),
                )
                if response.get("ok") is False:
                    action_errors.append(str(response.get("error") or "SNAPSHOT_FAILED"))
            elif kind in {"assertText", "assertSelector"}:
                ok, message = _verify_browser_assertion(kind, normalized, response)
                if not ok:
                    assertion_failures.append(f"{kind}: {message}；实测={_short_value(response.get('actual', response.get('ok')), 200)}")
                    continue
                effective_assertions += 1
            elif kind == "extract":
                if response.get("ok") is False:
                    action_errors.append(f"extract: {response.get('error') or '提取失败'}")
                    continue
                val = response.get("value")
                _store_variable(variables, str(normalized["as"]), val)
            elif kind == "selectQueryOption" and normalized.get("as"):
                if response.get("ok") is not False:
                    _store_variable(variables, str(normalized["as"]), response.get("options") or [])
            elif kind == "clickRowButton":
                if normalized.get("saveAs") and response.get("ok") is not False:
                    _store_variable(variables, str(normalized["saveAs"]), response)
                _store_variable(variables, "lastClick", response)
                if response.get("ok") is False:
                    action_errors.append(
                        f"clickRowButton({normalized.get('buttonText')}): {response.get('error') or '点击失败'}"
                    )
            elif kind == "apiRequest":
                create_path = str(normalized.get("path") or "")
                req_method = str(normalized.get("method") or "POST").upper()
                # Non GET/POST methods or cross-origin-heavy calls go through Python HTTP client
                if req_method not in {"GET", "POST"} or normalized.get("viaPython") is True:
                    try:
                        py_resp = _call_api_once(
                            method=req_method,
                            path=create_path,
                            body=normalized.get("body"),
                            query=normalized.get("query"),
                            timeout_sec=request_timeout_seconds,
                        )
                        response = {
                            "ok": True,
                            "status": py_resp.get("status"),
                            "body": py_resp.get("json"),
                            "viaPython": True,
                        }
                    except Exception as exc:
                        response = {"ok": False, "status": 0, "error": str(exc)}
                    logs["browser"][-1]["response"] = response
                api_resp_ok = _is_api_response_success(
                    {"status": response.get("status"), "json": response.get("body")}
                ) if response.get("ok") is not False else False
                create_succeeded = bool(
                    not is_terminal_api(req_method, create_path)
                    and api_resp_ok
                    and classify_api_intent(req_method, create_path) == "create"
                )
                if create_succeeded:
                    created_obj_id = _extract_created_identifier(response.get("body"), "")
                    kind = _entity_kind_for_path(create_path, normalized.get("body") if isinstance(normalized.get("body"), Mapping) else None)
                    body_json = response.get("body")
                    data_part = body_json.get("data") if isinstance(body_json, Mapping) else None
                    records_to_reg: list[Mapping[str, Any]] = []
                    if isinstance(data_part, Mapping):
                        records_to_reg.append(data_part)
                    elif isinstance(data_part, list):
                        records_to_reg.extend(r for r in data_part if isinstance(r, Mapping))
                    for _rec in records_to_reg:
                        _register_created_entity_ids(_rec, owned, entity_kind=kind)
                    if created_obj_id:
                        owned["all_ids"].add(str(created_obj_id))
                        if kind == "area":
                            owned["area_ids"].add(str(created_obj_id))
                            owned["owned_area_ids"].add(str(created_obj_id))
                        elif kind == "position":
                            owned["position_ids"].add(str(created_obj_id))
                    _register_owned_create_sources(normalized, owned)
                    _register_storage_ids(response.get("body"), owned)
                save_name = str(normalized.get("saveAs") or "")
                if normalized.get("expectBusinessError") is True:
                    ok_neg, msg_neg = _evaluate_business_error_response(
                        response, require_error_code=normalized.get("expectBusinessErrorCode") is not False
                    )
                    logs["browser"][-1]["response"] = {
                        "ok": ok_neg,
                        "status": response.get("status"),
                        "error": None if ok_neg else msg_neg,
                        "body": _short_value(response.get("body"), 600),
                    }
                    if save_name:
                        _store_variable(variables, save_name, response)
                    if not ok_neg:
                        assertion_failures.append(f"apiRequest[{normalized.get('path')}]: {msg_neg}")
                    else:
                        effective_assertions += 1
                    continue
                if save_name:
                    wrapped = dict(response)
                    if create_succeeded and created_obj_id:
                        wrapped["id"] = created_obj_id
                        data_part = response.get("body")
                        if isinstance(data_part, Mapping) and isinstance(data_part.get("data"), Mapping):
                            merged_rec = dict(data_part["data"])
                            merged_rec.setdefault("id", created_obj_id)
                            wrapped["record"] = merged_rec
                    _store_variable(variables, save_name, wrapped)
                _store_variable(variables, "lastApi", response)
                _register_storage_ids(response.get("body"), owned)
                _register_owned_descendant_tasks(response.get("body"), owned)
                for sub in response.get("results") or []:
                    if isinstance(sub, Mapping):
                        _register_storage_ids(sub.get("body"), owned)
                        _register_owned_descendant_tasks(sub.get("body"), owned)
                if response.get("status") in (401, 403):
                    env_blockers.append(
                        f"apiRequest {normalized['path']} 鉴权异常 HTTP {response.get('status')}"
                    )
                elif response.get("ok") is False or response.get("status") == 0 or (
                    isinstance(response.get("body"), Mapping)
                    and (response["body"].get("success") is False or response["body"].get("ok") is False)
                ):
                    msg_err = _fixture_failure_message(response.get("body"), response.get("status"))
                    prereq_errors.append(f"apiRequest({req_method} {create_path}) 调用失败: {msg_err}")
                    stats.blocker_chain.append({"stage": "browser_apiRequest", "step": step, "method": req_method, "path": create_path, "error": msg_err})
            elif response.get("ok") is False:
                action_errors.append(f"{kind}: {response.get('error') or '动作执行失败'}")
        page_ready_for_final_shot = goto_succeeded if has_goto_action else page_action_succeeded
        if screenshots_taken == 0 and page_ready_for_final_shot:
            final_shot_path = screenshot_dir / f"{case_id}-auto-final.png"
            final_shot_path.unlink(missing_ok=True)
            auto_step = len(browser_actions) + 1
            auto_logical_path = (
                f".data/evidence/tc/{run_id}/{doc_id}/{case_id}/screenshots/"
                f"{final_shot_path.name}"
            )
            try:
                auto_action = normalize_browser_action(
                    {"type": "screenshot", "fullPage": False},
                    environment=environment,
                    variables=variables,
                    timeout_ms=AUTO_FINAL_SCREENSHOT_TIMEOUT_MS,
                    screenshot_path=final_shot_path,
                    default_origin="app" if _is_mobile_document(document_path) else "web",
                )
                auto_log_action = dict(auto_action)
                auto_log_action["path"] = auto_logical_path
                auto_context = BrowserActionContext(
                    session=action_session,
                    run_id=run_id,
                    case_id=case_id,
                    step=auto_step,
                    timeout_ms=AUTO_FINAL_SCREENSHOT_TIMEOUT_MS,
                    evidence_dir=case_dir,
                    screenshot_path=final_shot_path,
                    app_origin=environment.app_origin,
                    web_origin=environment.web_origin,
                    auth_token="",
                )
                auto_response = adapter.execute(auto_action, auto_context)
                if not isinstance(auto_response, dict):
                    auto_response = {"ok": False, "error": "invalid adapter response"}
                auto_response = dict(auto_response)
                auto_output = auto_response.pop("_output", None)
                auto_ok = (
                    auto_response.get("ok") is not False
                    and _screenshot_from_response(auto_response, final_shot_path)
                )
                if auto_ok:
                    stats.screenshots += 1
                    resolved_final = final_shot_path.resolve()
                    auto_variants = sorted(
                        {
                            str(final_shot_path),
                            final_shot_path.as_posix(),
                            str(resolved_final),
                            resolved_final.as_posix(),
                        },
                        key=len,
                        reverse=True,
                    )
                    auto_response_for_log = _replace_text_values(
                        auto_response,
                        [
                            (variant, auto_logical_path)
                            for variant in auto_variants
                            if variant
                        ],
                    )
                    auto_entry: dict[str, Any] = {
                        "step": auto_step,
                        "auto": True,
                        "action": auto_log_action,
                        "response": auto_response_for_log,
                    }
                    if auto_output:
                        auto_entry["output"] = str(auto_output)
                    logs["browser"].append(auto_entry)
                else:
                    final_shot_path.unlink(missing_ok=True)
                    logs["browser"].append(
                        {
                            "step": auto_step,
                            "auto": True,
                            "action": auto_log_action,
                            "response": {
                                "ok": False,
                                "error": "AUTO_FINAL_SCREENSHOT_FAILED: "
                                + str(auto_response.get("error") or "截图未生成文件"),
                            },
                        }
                    )
            except Exception as exc:
                final_shot_path.unlink(missing_ok=True)
                logs["browser"].append(
                    {
                        "step": auto_step,
                        "auto": True,
                        "action": {
                            "type": "screenshot",
                            "fullPage": False,
                            "path": auto_logical_path,
                        },
                        "response": {
                            "ok": False,
                            "error": f"AUTO_FINAL_SCREENSHOT_FAILED: {type(exc).__name__}: {exc}",
                        },
                    }
                )
        logs["browser"].append({"browser": "completed", "steps": len(browser_actions)})
    elif prereq_errors and browser_actions:
        logs["browser"].append(
            {
                "browser": "skipped",
                "reason": "前置 fixtures 未全部成功，浏览器步骤不执行（避免在无前置数据下误操作环境）",
                "steps": len(browser_actions),
            }
        )

    # 3. API assertions (non-hardline GET or non-terminal POST query endpoints).
    assertion_deadline = time.monotonic() + max(60.0, float(request_timeout_seconds) * max(1, len(api_assertions)))
    for index, assertion in enumerate(api_assertions, 1):
        if time.monotonic() > assertion_deadline:
            action_errors.append("API_ASSERTIONS_TIMEOUT: API 断言整体超过预算")
            break
        try:
            resolved_assertion = resolve_templates(assertion, variables)
        except TemplateResolutionError as exc:
            prereq_errors.append(f"API 断言 {index} 模板未解析: {exc}")
            continue
        method = str(resolved_assertion.get("method") or "GET").upper()
        path = str(resolved_assertion.get("path") or "")
        capability_id = f"{method} {path}"
        reason = hardline_block_reason(method, path, body=resolved_assertion.get("body"), query=resolved_assertion.get("query"))
        if reason or is_terminal_api(method, path):
            assertion_failures.append(f"API_ASSERTION_FORBIDDEN: {capability_id} 命中硬红线或终结类接口 ({reason or 'terminal'})")
            continue
        query = resolved_assertion.get("query") if "query" in resolved_assertion else None
        body = resolved_assertion.get("body") if method == "POST" and resolved_assertion.get("body") else None
        try:
            token, headers = ensure_auth()
        except Exception as exc:
            prereq_errors.append(f"API 断言 {index} 登录态失败: {redact_text(environment, str(exc), secret_pool)}")
            continue
        try:
            response = _api_call_with_retry(
                api_request_fn,
                environment,
                token,
                method=method,
                path=path,
                body=body,
                query=dict(query) if query else None,
                headers=headers,
                timeout=max(5, int(request_timeout_seconds)),
            )
        except Exception as exc:
            logs["api"].append(
                {"stage": "assertion", "index": index, "method": method, "path": path, "error": str(exc)}
            )
            assertion_failures.append(redact_text(environment, f"API_ASSERTION_ERROR: {exc}", secret_pool))
            continue
        logs["api"].append(
            {
                "stage": "assertion",
                "index": index,
                "method": method,
                "path": path,
                "query": query,
                "body": body,
                "status": response.get("status") if isinstance(response, Mapping) else None,
                "response": response.get("json") if isinstance(response, Mapping) else response,
            }
        )
        if resolved_assertion.get("saveAs"):
            _store_variable(variables, str(resolved_assertion["saveAs"]), response.get("json") if isinstance(response, Mapping) else response)
        ok, message = evaluate_api_assertion(
            response if isinstance(response, Mapping) else {},
            resolved_assertion,
        )
        if not ok:
            payload_snippet = _short_value(response.get("json") if isinstance(response, Mapping) else response, 300)
            assertion_failures.append(f"{message}；实测摘要={payload_snippet}")
        else:
            effective_assertions += 1

    # 4. Read-only database fallback assertions (explicit reason recorded and surfaced in reports).
    for index, assertion in enumerate(db_assertions, 1):
        if time.monotonic() > assertion_deadline:
            action_errors.append("DB_ASSERTIONS_TIMEOUT: DB 兜底断言超过预算")
            break
        try:
            resolved_db = resolve_templates(assertion, variables)
        except TemplateResolutionError as exc:
            prereq_errors.append(f"DB 断言 {index} 模板未解析: {exc}")
            continue
        fb_reason = str(resolved_db.get("dbFallbackReason") or assertion.get("dbFallbackReason") or "").strip()
        if not fb_reason:
            assertion_failures.append(f"DB_FALLBACK_REASON_REQUIRED: DB 断言 {index} 缺少 dbFallbackReason")
            continue
        stats.db_fallback_used = True
        if fb_reason not in stats.db_fallback_reasons:
            stats.db_fallback_reasons.append(fb_reason[:300])
        for int_key in ("expectRowCount", "expectRows", "expectMinRows", "expectMaxRows"):
            if int_key in resolved_db and resolved_db[int_key] is not None:
                try:
                    resolved_db[int_key] = int(resolved_db[int_key])
                except (TypeError, ValueError):
                    pass
        try:
            safe_sql = validate_readonly_sql(str(resolved_db.get("sql") or ""))
        except TcEnvironmentError as exc:
            assertion_failures.append(f"DB_ASSERTION_INVALID: {exc}")
            continue
        stats.read_only_assertions += 1
        try:
            rows = db_query_runner(environment, safe_sql)
            logs["db"][-1:] if False else None
        except Exception as exc:
            logs["db"].append({"index": index, "sql": safe_sql, "error": str(exc)})
            prereq_errors.append(redact_text(environment, f"DB_ASSERTION_ERROR: {exc}", secret_pool))
            continue
        row_list = [
            dict(row) if isinstance(row, Mapping) else {"value": row}
            for row in (rows or [])
        ]
        logs["db"].append(
            {"index": index, "sql": safe_sql, "rowCount": len(row_list), "rows": row_list[:20]}
        )
        ok, message = evaluate_db_assertion(row_list, resolved_db)
        if not ok:
            assertion_failures.append(f"{message}；实测首行={_short_value(row_list[:2], 220)}")
        else:
            effective_assertions += 1

    flow_blockers = [
        msg
        for msg in action_errors
        if any(
            token in msg
            for token in (
                "ROW_NOT_FOUND",
                "ROW_BUTTON_NOT_FOUND",
                "BUTTON_NOT_FOUND",
                "QUERY_FIELD_NOT_FOUND",
                "QUERY_INPUT_NOT_FOUND",
                "SELECT_TRIGGER_NOT_FOUND",
                "QUERY_SELECT_NOT_FOUND",
                "TABLE_NOT_FOUND",
                "CASE_TIMEOUT",
            )
        )
    ]
    non_flow_action_errors = [msg for msg in action_errors if msg not in flow_blockers]
    observed_failures = (
        "；后续断言实测差异: " + " | ".join(assertion_failures[:4])
        if assertion_failures
        else ""
    )
    if env_blockers and not non_flow_action_errors and not assertion_failures:
        return finish("blocked", "环境/鉴权异常: " + " | ".join(env_blockers[:4])[:1200])
    if prereq_errors:
        detail = " | ".join(prereq_errors[:6])
        extra = ""
        if non_flow_action_errors:
            extra += "；步骤异常: " + " | ".join(non_flow_action_errors[:3])
        return finish(
            "blocked",
            f"前置未满足（已完成 {effective_assertions} 项有效断言）：{detail}{extra}{observed_failures}"[:1800],
        )
    if flow_blockers:
        detail = " | ".join(flow_blockers[:5])
        return finish(
            "blocked",
            f"测试步骤未能执行到目标对象（已完成 {effective_assertions} 项有效断言）：{detail}{observed_failures}"[:1800],
        )
    if assertion_failures or non_flow_action_errors:
        extra = []
        if non_flow_action_errors:
            extra.append("步骤/UI 交互未达预期: " + "; ".join(non_flow_action_errors[:4]))
        if assertion_failures:
            extra.append("断言未通过: " + " | ".join(assertion_failures[:6]))
        return finish("failed", " || ".join(extra)[:1800])
    if effective_assertions == 0:
        return finish("blocked", "NO_EFFECTIVE_ASSERTION: 用例未形成任何有效断言")
    return finish("passed", "")


def _iter_evidence_log_entries(log_path: Path) -> list[Mapping[str, Any]]:
    entries: list[Mapping[str, Any]] = []
    try:
        raw_text = log_path.read_text(encoding="utf-8")
    except OSError:
        return entries
    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except ValueError:
            continue
        if isinstance(obj, Mapping):
            entries.append(obj)
    return entries


def _case_evidence_dir(
    evidence_root: Path,
    case_result: Mapping[str, Any],
    doc_id_by_path: Mapping[str, str],
) -> Path | None:
    case_id = str(case_result.get("id") or "")
    doc_path = str(case_result.get("documentPath") or "").replace("\\", "/")
    norm_doc = normalize_document_path(doc_path) if doc_path else ""
    doc_id = doc_id_by_path.get(norm_doc, "d01")
    for candidate in (evidence_root / doc_id / case_id, evidence_root / doc_id / f"{doc_id}-{case_id}"):
        if candidate.is_dir():
            return candidate
    return None


def summarize_tc_evidence_root(evidence_root: Path) -> dict[str, int]:
    evidence_root = Path(evidence_root)
    created_objects = 0
    assertion_entries = 0
    screenshot_files = 0
    browser_log_files = 0
    if evidence_root.is_dir():
        for path in evidence_root.rglob("*"):
            if not path.is_file():
                continue
            if path.parent.name == "screenshots" and path.suffix.lower() == ".png" and path.stat().st_size > 0:
                screenshot_files += 1
            if path.name == "browser.log":
                browser_log_files += 1
        for log_path in sorted(evidence_root.rglob("api.log")):
            for entry in _iter_evidence_log_entries(log_path):
                stage = entry.get("stage")
                if stage == "fixture":
                    if "countAsCreate" in entry:
                        if entry.get("countAsCreate") is True:
                            created_objects += 1
                    else:
                        status = entry.get("status")
                        payload = entry.get("response")
                        intent = entry.get("intent")
                        failed_flag = isinstance(payload, dict) and (
                            payload.get("success") is False or payload.get("ok") is False
                        )
                        if intent in (None, "create") and isinstance(status, int) and 200 <= status < 300 and not failed_flag:
                            created_objects += 1
                elif stage == "assertion":
                    assertion_entries += 1
        for log_path in sorted(evidence_root.rglob("browser.log")):
            for entry in _iter_evidence_log_entries(log_path):
                action = entry.get("action")
                if not entry.get("skipped") and isinstance(action, dict):
                    atype = action.get("type")
                    if atype in ("assertText", "assertSelector", "assertVar"):
                        assertion_entries += 1
                    elif atype == "apiRequest" and action.get("expectBusinessError") is True:
                        assertion_entries += 1
        for log_path in sorted(evidence_root.rglob("db.log")):
            for entry in _iter_evidence_log_entries(log_path):
                if not entry.get("error") and entry.get("countAsAssertion", not entry.get("preludeFallback")) is not False:
                    assertion_entries += 1
    return {
        "createdObjects": created_objects,
        "readOnlyAssertions": assertion_entries,
        "screenshots": screenshot_files,
        "browserLogs": browser_log_files,
    }


def _empty_tc_data(
    *,
    documents: Sequence[Mapping[str, Any]],
    session: str,
    object_prefix: str,
    evidence_path: str,
    allowed_count: int,
) -> dict[str, Any]:
    return {
        "stage4Docs": len(documents),
        "plannedCases": 0,
        "stage4Documents": [
            {
                "name": str(doc.get("name") or ""),
                "path": str(doc.get("path") or "").replace("\\", "/"),
                "caseCount": int(doc.get("caseCount") or 0),
            }
            for doc in documents
        ],
        "totalCases": 0,
        "passed": 0,
        "failed": 0,
        "blocked": 0,
        "notRun": 0,
        "apiCapabilities": int(allowed_count),
        "createdObjects": 0,
        "retainedObjects": 0,
        "directWrites": 0,
        "readOnlyAssertions": 0,
        "screenshots": 0,
        "browserLogs": 0,
        "session": session,
        "objectPrefix": object_prefix,
        "evidencePath": evidence_path,
        "reusedObjects": 0,
        "repairAttemptsTotal": 0,
        "dbFallbackCases": 0,
        "retriedCases": 0,
        "cases": [],
    }


def build_tc_data(
    *,
    documents: Sequence[Mapping[str, Any]],
    cases: Sequence[Mapping[str, Any]],
    case_results: Sequence[Mapping[str, Any]],
    session: str,
    object_prefix: str,
    evidence_path: str,
    allowed_count: int,
    created_objects: int = 0,
    screenshots: int = 0,
    browser_logs: int = 0,
    read_only_assertions: int = 0,
    environment: TcEnvironment | None = None,
    extra_secrets: Sequence[str] = (),
    summary_overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    status_counts = {
        "passed": 0,
        "failed": 0,
        "blocked": 0,
        "not_run": 0,
    }
    results = list(case_results)
    for status in status_counts:
        status_counts[status] = sum(
            1 for item in results if item.get("status") == status
        )
    if len(results) < len(cases):
        for case in cases[len(results) :]:
            note = "执行中断：未进入执行"
            if environment is not None:
                note = redact_text(environment, note, extra_secrets)
            results.append(
                _case_payload(
                    case_id=str(case["id"]),
                    document_path=str(case.get("documentPath") or ""),
                    priority=str(case.get("priority") or ""),
                    title=str(case["title"]),
                    requirements=[str(item) for item in case.get("requirements") or []],
                    data_summary="未执行",
                    status="not_run",
                    duration="0s",
                    evidence="无执行证据",
                    note=note,
                    screenshots=[],
                )
            )
        status_counts["not_run"] += len(cases) - len(case_results)
    if len(results) > len(cases):
        results = results[: len(cases)]
        for status in status_counts:
            status_counts[status] = sum(
                1 for item in results if item.get("status") == status
            )
    reused_total = sum(int(item.get("reusedObjects") or 0) for item in results if isinstance(item, Mapping) and str(item.get("reusedObjects") or "0").isdigit())
    repair_total = sum(int(item.get("repairAttempts") or 0) for item in results if isinstance(item, Mapping) and str(item.get("repairAttempts") or "0").isdigit())
    db_fallback_cases = sum(1 for item in results if isinstance(item, Mapping) and item.get("dbFallbackUsed") is True)
    retried_cases = sum(1 for item in results if isinstance(item, Mapping) and int(item.get("repairAttempts") or 0) > 0)
    out = {
        "stage4Docs": len(documents),
        "plannedCases": len(cases),
        "stage4Documents": [
            {
                "name": str(doc.get("name") or ""),
                "path": str(doc.get("path") or "").replace("\\", "/"),
                "caseCount": int(doc.get("caseCount") or 0),
            }
            for doc in documents
        ],
        "totalCases": len(cases),
        "passed": status_counts["passed"],
        "failed": status_counts["failed"],
        "blocked": status_counts["blocked"],
        "notRun": status_counts["not_run"],
        "apiCapabilities": int(allowed_count),
        "createdObjects": int(created_objects),
        "retainedObjects": int(created_objects),
        "directWrites": 0,
        "readOnlyAssertions": int(read_only_assertions),
        "screenshots": int(screenshots),
        "browserLogs": int(browser_logs),
        "session": session,
        "objectPrefix": object_prefix,
        "evidencePath": evidence_path,
        "reusedObjects": reused_total,
        "repairAttemptsTotal": repair_total,
        "dbFallbackCases": db_fallback_cases,
        "retriedCases": retried_cases,
        "cases": results,
    }
    if summary_overrides:
        for key in ("createdObjects", "retainedObjects", "readOnlyAssertions", "screenshots", "browserLogs"):
            if key in summary_overrides:
                out[key] = int(summary_overrides[key])
    return out


def _case_execution_fingerprint(case: Mapping[str, Any]) -> str:
    db_clean = []
    for item in case.get("dbAssertions") or []:
        if isinstance(item, Mapping):
            db_clean.append({k: v for k, v in item.items() if k != "dbFallbackReason"})
        else:
            db_clean.append(item)
    payload = {
        "fixtures": case.get("fixtures") or [],
        "browser": case.get("browser") or [],
        "apiAssertions": case.get("apiAssertions") or [],
        "dbAssertions": db_clean,
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _validate_max_workers(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("max_workers must be an integer >= 1")
    return value


def _available_memory_mb() -> int | None:
    try:
        if os.name == "nt":
            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = _MemoryStatusEx()
            status.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.ullAvailPhys // (1024 * 1024))
            return None
        if sys.platform.startswith("linux"):
            with open("/proc/meminfo", "r", encoding="utf-8") as handle:
                for line in handle:
                    if line.startswith("MemAvailable:"):
                        parts = line.split()
                        if len(parts) >= 2:
                            return int(parts[1]) // 1024
            return None
        if hasattr(os, "sysconf"):
            page_size = int(os.sysconf("SC_PAGE_SIZE"))
            available_pages = int(os.sysconf("SC_AVPHYS_PAGES"))
            return int(page_size * available_pages // (1024 * 1024))
    except (AttributeError, OSError, TypeError, ValueError):
        return None
    return None


def compute_tc_resource_budget(
    *,
    logical_cpus: int | None = None,
    available_memory_mb: int | None = None,
) -> dict[str, Any]:
    if logical_cpus is None:
        logical_cpus = os.cpu_count() or 1
    try:
        cpu_count = max(1, int(logical_cpus))
    except (TypeError, ValueError):
        cpu_count = 1
    cpu_budget = max(1, cpu_count // TC_WORKER_CPU_DIVISOR)
    if available_memory_mb is None:
        available_memory_mb = _available_memory_mb()
    if available_memory_mb is not None:
        try:
            available_memory = max(0, int(available_memory_mb))
        except (TypeError, ValueError):
            available_memory = None
    else:
        available_memory = None
    if available_memory is None:
        memory_budget = 1
    else:
        memory_budget = max(
            1,
            (available_memory - TC_WORKER_MEMORY_RESERVE_MB)
            // TC_WORKER_MEMORY_PER_SPACE_MB,
        )
    return {
        "logicalCpus": cpu_count,
        "cpuBudget": cpu_budget,
        "availableMemoryMb": available_memory,
        "memoryReserveMb": TC_WORKER_MEMORY_RESERVE_MB,
        "perWorkerMemoryMb": TC_WORKER_MEMORY_PER_SPACE_MB,
        "memoryBudget": memory_budget,
        "workerLimit": max(1, min(cpu_budget, memory_budget)),
        "formula": (
            "cpuBudget=max(1, logicalCpus//4); "
            "memoryBudget=max(1, (availableMemoryMb-2048)//512), "
            "unknown memory => 1; "
            "workerLimit=min(cpuBudget, memoryBudget)"
        ),
    }


def classify_tc_case_safety(case: Mapping[str, Any]) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if str(case.get("blockedReason") or "").strip():
        reasons.append("blockedReason")
    raw_fixtures = case.get("fixtures") or []
    if raw_fixtures:
        reasons.append("fixtures")
        if any(
            isinstance(item, Mapping)
            and isinstance(item.get("reuseOrCreate"), Mapping)
            for item in raw_fixtures
        ):
            reasons.append("fixture:reuseOrCreate")
        if any(
            isinstance(item, Mapping)
            and (
                str(item.get("path") or "").endswith("/area/add")
                or str(item.get("capability") or "").endswith("/area/add")
            )
            for item in raw_fixtures
        ):
            reasons.append("fixture:/area/add")
    if case.get("apiAssertions"):
        reasons.append("apiAssertions")
    if case.get("dbAssertions"):
        reasons.append("dbAssertions")
    raw_browser = case.get("browser") or []
    browser_actions = [
        item for item in raw_browser if isinstance(item, Mapping)
    ]
    if not browser_actions:
        reasons.append("no_browser_actions")
    elif len(browser_actions) != len(raw_browser):
        reasons.append("invalid_browser_action")
    action_types = sorted(
        {str(item.get("type") or "") for item in browser_actions}
    )
    disallowed = [
        kind or "<missing>"
        for kind in action_types
        if kind not in TC_PARALLEL_SAFE_BROWSER_ACTIONS
    ]
    if disallowed:
        reasons.append("unsupported_browser_actions:" + ",".join(disallowed))
    if raw_browser and _contains_template_value(raw_browser, "{{"):
        reasons.append("template_variables")
    return (not reasons, reasons)


def plan_tc_workers(
    cases: Sequence[Mapping[str, Any]],
    *,
    logical_session: str,
    max_workers: int | None = None,
    resource_budget: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    cap = _validate_max_workers(max_workers)
    budget = (
        dict(resource_budget)
        if resource_budget is not None
        else compute_tc_resource_budget()
    )
    try:
        resource_limit = max(1, int(budget.get("workerLimit") or 1))
    except (TypeError, ValueError):
        resource_limit = 1
    classified_cases: list[dict[str, Any]] = []
    safe_case_count = 0
    serial_case_count = 0
    for case in cases:
        safe, reasons = classify_tc_case_safety(case)
        if safe:
            safe_case_count += 1
        else:
            serial_case_count += 1
        classified_cases.append(
            {
                "documentPath": str(case.get("documentPath") or ""),
                "id": str(case.get("id") or ""),
                "lane": "safe" if safe else "serial",
                "reasons": reasons,
                "workerId": None,
                "session": None,
            }
        )
    if serial_case_count > 0:
        safety_limit = 1 + safe_case_count if safe_case_count else 1
    else:
        safety_limit = max(1, safe_case_count)
    effective_count = max(1, min(safety_limit, resource_limit))
    if cap is not None:
        effective_count = min(effective_count, cap)
    workers: list[dict[str, str]] = []
    for index in range(1, effective_count + 1):
        workers.append(
            {
                "workerId": f"w{index:02d}",
                "session": (
                    logical_session
                    if index == 1
                    else f"{logical_session}-w{index:02d}"
                ),
                "role": "main" if index == 1 else "extra",
            }
        )
    if effective_count == 1:
        for entry in classified_cases:
            entry["workerId"] = workers[0]["workerId"]
            entry["session"] = workers[0]["session"]
    else:
        for entry in classified_cases:
            if entry["lane"] == "serial":
                entry["workerId"] = workers[0]["workerId"]
                entry["session"] = workers[0]["session"]
    return {
        "schemaVersion": "1.0",
        "logicalSession": logical_session,
        "mode": "parallel" if effective_count > 1 else "serial",
        "effectiveWorkerCount": effective_count,
        "requestedWorkerCap": cap,
        "safeCaseCount": safe_case_count,
        "serialCaseCount": serial_case_count,
        "safetyWorkerLimit": safety_limit,
        "resourceWorkerLimit": resource_limit,
        "resourceBudget": budget,
        "workers": workers,
        "cases": classified_cases,
    }


def read_tc_workers_log(run_dir: Path) -> dict[str, Any] | None:
    path = Path(run_dir) / "logs" / "tc-workers.json"
    if not path.is_file():
        return None
    try:
        raw = read_json(path)
    except (ReviewError, OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def load_tc_retry_cases(run_dir: Path) -> dict[tuple[str, str], dict[str, Any]]:
    """The new plan may already be PENDING. Only the saved result describes the previous execution."""
    path = run_dir / "tc-result.json"
    if not path.is_file():
        raise TcPlanError("RETRY_BLOCKED_NO_RESULT：缺少上一轮 tc-result.json，请先完整执行 execute-tc。")
    try:
        result = read_json(path)
    except (ReviewError, OSError, ValueError) as exc:
        raise TcPlanError("RETRY_BLOCKED_INVALID_RESULT：无法读取上一轮 tc-result.json。") from exc
    if not isinstance(result, dict) or result.get("status") != "COMPLETED":
        raise TcPlanError(
            "RETRY_BLOCKED_INCOMPLETE：仅当上一轮 tc-result.json 顶层状态为 COMPLETED 时才可补跑。"
        )
    data = result.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
        raise TcPlanError("RETRY_BLOCKED_NO_RESULT：上一轮 tc-result.json 缺少 data.cases，无法补跑。")

    cases = {}
    for case in data["cases"]:
        if not isinstance(case, dict) or case.get("status") not in ("passed", "failed", "blocked", "not_run"):
            raise TcPlanError("RETRY_BLOCKED_INVALID_RESULT：上一轮用例状态无效。")
        key = (str(case.get("documentPath") or ""), str(case.get("id") or ""))
        if not all(key) or key in cases:
            raise TcPlanError("RETRY_BLOCKED_INVALID_RESULT：上一轮用例的文档路径或编号缺失或重复。")
        attempts = case.get("repairAttempts", 0)
        if not str(attempts).isdecimal():
            raise TcPlanError("RETRY_BLOCKED_INVALID_RESULT：上一轮用例的 repairAttempts 无效。")
        cases[key] = case
    return cases


def execute_tc_plan(
    run_dir: Path,
    manifest: Mapping[str, Any],
    plan: Mapping[str, Any],
    capabilities: Mapping[str, Any],
    environment: TcEnvironment,
    *,
    browser_command: Sequence[str] | None = None,
    browser_profile_id: str | None = None,
    timeout_seconds: int = 180,
    retry_blocked: bool = False,
    browser_adapter: BrowserCommandAdapter | None = None,
    ui_login_fn: Callable[[TcEnvironment], str] | None = None,
    api_request_fn: Callable[..., dict[str, Any]] | None = None,
    db_query_runner: Callable[..., Any] | None = None,
    request_timeout_seconds: int = 30,
    extra_secrets: Sequence[str] = (),
    max_workers: int | None = None,
) -> dict[str, Any]:
    run_dir = Path(run_dir)
    run_id = str(manifest.get("run_id") or run_dir.name)
    timezone_name = str(manifest.get("timezone") or "Asia/Shanghai")
    finished_at = review_time_for_zone(timezone_name)
    secret_pool: list[str] = list(
        environment.secret_values(extra_secrets=extra_secrets)
    )
    plan_case_count = 0
    if isinstance(plan, Mapping) and isinstance(plan.get("cases"), list):
        plan_case_count = len(plan["cases"])
    elif isinstance(plan, Mapping) and isinstance(plan.get("documents"), list):
        plan_case_count = sum(
            int(doc.get("caseCount") or 0)
            for doc in plan["documents"]
            if isinstance(doc, Mapping)
            and isinstance(doc.get("caseCount"), int)
            and not isinstance(doc.get("caseCount"), bool)
        )

    retry_gate_refusal = retry_blocked

    def write_result(
        status: str,
        *,
        message: str = "",
        completed: int = 0,
        total: int | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        wrapper = {
            "status": status,
            "message": redact_text(environment, message, secret_pool) if message else "",
            "progress": {
                "completed": int(completed),
                "total": int(plan_case_count if total is None else total),
            },
            "finishedAt": finished_at,
            "data": data,
        }
        if not retry_gate_refusal:
            write_json(run_dir / "tc-result.json", wrapper)
        else:
            wrapper["_notPersisted"] = True
        return wrapper

    if retry_blocked:
        try:
            prev_case_results = load_tc_retry_cases(run_dir)
        except TcPlanError as exc:
            return write_result("BLOCKED", message=str(exc))

    if plan is None:
        try:
            plan = load_tc_plan(run_dir)
        except TcPlanError as exc:
            return write_result("BLOCKED", message=str(exc))
    plan_errors = validate_plan(plan, manifest)
    if plan_errors:
        return write_result(
            "BLOCKED",
            message="；".join(plan_errors)[:4000],
        )

    documents = list(plan.get("documents") or [])
    cases = list(plan.get("cases") or [])
    warehouse_cache: dict[str, str] = {}
    doc_id_by_path: dict[str, str] = {}
    id_seen_counts: dict[str, int] = {}
    for case in cases:
        cid = str(case.get("id") or "")
        id_seen_counts[cid] = id_seen_counts.get(cid, 0) + 1
    duplicate_case_ids = {cid for cid, cnt in id_seen_counts.items() if cnt > 1}
    for index, doc in enumerate(documents, 1):
        if not isinstance(doc, Mapping):
            continue
        try:
            path_key = normalize_document_path(
                doc.get("path"),
                label="阶段四文档路径",
            )
        except ValueError:
            continue
        doc_id_by_path[path_key] = f"d{index:02d}"
    object_prefix = str(plan.get("objectPrefix") or f"RV6-{run_id}-")
    session = str(plan.get("session") or f"rv6-{run_id}")
    evidence_rel = f".data/evidence/tc/{run_id}/"
    evidence_root = run_dir / "evidence" / "tc" / run_id
    capability_set = normalize_capability_set(capabilities)
    api_request_callable = api_request_fn or api_request
    db_query_callable = db_query_runner or run_readonly_query
    case_results: list[dict[str, Any]] = []
    created_objects = 0
    screenshots = 0
    browser_logs = 0
    read_only_assertions = 0
    completed = 0
    repair_state: dict[tuple[str, str], dict[str, Any]] = {}
    prev_plan_cases: dict[tuple[str, str], Mapping[str, Any]] = {}
    retry_only_keys: set[tuple[str, str]] = set()
    cases_to_execute: list[Mapping[str, Any]] = list(cases)

    if retry_blocked:
        result_file = run_dir / "tc-result.json"
        fp_sidecar = run_dir / "logs" / "tc-execution-fingerprints.json"
        if fp_sidecar.is_file():
            try:
                sidecar_raw = read_json(fp_sidecar)
                if isinstance(sidecar_raw, Mapping):
                    for raw_key, fp in sidecar_raw.items():
                        if "::" in str(raw_key) and isinstance(fp, str):
                            doc_part, cid_part = str(raw_key).split("::", 1)
                            prev_plan_cases[(doc_part, cid_part)] = {"_fp": fp}
            except Exception:
                prev_plan_cases = {}
        prev_plan_path = run_dir / "tc-plan.json"

        backup_candidates = sorted((run_dir / "logs").glob("tc-plan.before-retry-*.json"), reverse=True)
        search_plans: list[dict[str, Any]] = []
        for bp in backup_candidates[:1]:
            try:
                search_plans.append(read_json(bp))
            except Exception:
                pass
        if prev_plan_path.is_file():
            try:
                search_plans.append(read_json(prev_plan_path))
            except Exception:
                pass
        for plan_raw in search_plans:
            for c in plan_raw.get("cases") or []:
                if isinstance(c, Mapping):
                    k = (str(c.get("documentPath") or ""), str(c.get("id") or ""))
                    prev_plan_cases.setdefault(k, c)

        for case in cases:
            key = (str(case.get("documentPath") or ""), str(case.get("id") or ""))
            prev_case = prev_case_results.get(key)
            if prev_case is None:
                return write_result(
                    "BLOCKED",
                    message=f"RETRY_BLOCKED_SCOPE_MISMATCH：计划用例 {case.get('id')} 在上一轮结果中不存在。",
                )
            prev_status = str(prev_case.get("status") or "")
            prev_repairs = int(prev_case.get("repairAttempts") or 0)
            if prev_status != "blocked":
                case_results_map_entry = dict(prev_case)
                repair_state[key] = {"keep": case_results_map_entry}
                continue
            prev_entry_for_fp = prev_plan_cases.get(key) or {}
            old_exec = str(prev_entry_for_fp.get("_fp") or "") or (_case_execution_fingerprint(prev_entry_for_fp) if prev_entry_for_fp else "")
            new_exec = _case_execution_fingerprint(case)
            changed_actions = (old_exec != new_exec) if old_exec else True
            if prev_repairs >= 1 and changed_actions:
                return write_result(
                    "BLOCKED",
                    message=(
                        f"REPAIR_LIMIT_EXCEEDED：{case.get('id')} 的造数/前置修正重试已达上限（1 次），"
                        "禁止盲目死循环重试。请检查断链原因或人工准备前置数据。"
                    ),
                )
            if changed_actions:
                repair_state[key] = {"repair_attempts": prev_repairs + 1, "attempt_number": prev_repairs + 2, "rerun": True}
                retry_only_keys.add(key)
            else:
                # Only text explanation updated; keep previous status and attempts, refresh note/blockedReason text
                refreshed = dict(prev_case)
                if str(case.get("note") or "").strip():
                    refreshed["note"] = str(case.get("note")).strip()[:1200]
                if str(case.get("blockedReason") or "").strip():
                    br = str(case.get("blockedReason")).strip()
                    refreshed["note"] = br[:1200] if not str(case.get("note") or "").strip() else str(case.get("note")).strip()[:1200]
                repair_state[key] = {"keep": refreshed}
                continue
        retry_gate_refusal = False
        if prev_plan_path.is_file() or result_file.is_file():
            backup_plan_dir = run_dir / "logs"
            backup_plan_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
            if prev_plan_path.is_file():
                shutil.copyfile(prev_plan_path, backup_plan_dir / f"tc-plan.before-retry-{stamp}.json")
            if result_file.is_file():
                shutil.copyfile(result_file, backup_plan_dir / f"tc-result.before-retry-{stamp}.json")
        cases_to_execute = [c for c in cases if (str(c.get("documentPath") or ""), str(c.get("id") or "")) in retry_only_keys]
        kept_results = {
            (str(entry["keep"].get("documentPath") or ""), str(entry["keep"].get("id") or "")): entry["keep"]
            for entry in repair_state.values()
            if isinstance(entry, dict) and "keep" in entry
        }
    else:
        kept_results = {}

    def ordered_case_results(current_results: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
        by_key = {
            (str(item.get("documentPath") or ""), str(item.get("id") or "")): dict(item)
            for item in current_results
        }
        by_key.update(kept_results)
        ordered: list[dict[str, Any]] = []
        for c in cases:
            k = (str(c.get("documentPath") or ""), str(c.get("id") or ""))
            if k in by_key:
                ordered.append(by_key.pop(k))
        ordered.extend(by_key.values())
        return ordered

    def evidence_summary_overrides() -> dict[str, Any]:
        return summarize_tc_evidence_root(evidence_root)

    def partial_data() -> dict[str, Any]:
        ordered = ordered_case_results(case_results)
        summary = evidence_summary_overrides()
        return build_tc_data(
            documents=documents,
            cases=cases,
            case_results=ordered,
            session=session,
            object_prefix=object_prefix,
            evidence_path=evidence_rel,
            allowed_count=capability_set.allowed_count,
            environment=environment,
            extra_secrets=secret_pool,
            summary_overrides=summary,
            created_objects=int(summary.get("createdObjects") or 0),
        )

    def _persist_fingerprints() -> None:
        try:
            fp_dir = run_dir / "logs"
            fp_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                f"{str(c.get('documentPath') or '')}::{str(c.get('id') or '')}": _case_execution_fingerprint(c)
                for c in cases
            }
            write_json(fp_dir / "tc-execution-fingerprints.json", payload)
        except OSError:
            pass

    if retry_blocked and not cases_to_execute:
        _persist_fingerprints()
        evidence_root.mkdir(parents=True, exist_ok=True)
        merged = partial_data()
        return write_result("COMPLETED", message="没有需要重新执行的阻塞用例，已保留上一轮全部结果。", completed=len(merged["cases"]), total=len(cases), data=merged)

    if not cases:
        evidence_root.mkdir(parents=True, exist_ok=True)
        data = _empty_tc_data(
            documents=documents,
            session=session,
            object_prefix=object_prefix,
            evidence_path=evidence_rel,
            allowed_count=capability_set.allowed_count,
        )
        return write_result("COMPLETED", completed=0, total=0, data=data)

    worker_cap = _validate_max_workers(max_workers)
    worker_plan = plan_tc_workers(
        cases_to_execute,
        logical_session=session,
        max_workers=worker_cap,
    )
    effective_worker_count = int(worker_plan["effectiveWorkerCount"])
    worker_entries: list[dict[str, Any]] = worker_plan["cases"]
    worker_entry_by_key: dict[tuple[str, str], dict[str, Any]] = {
        (str(entry.get("documentPath") or ""), str(entry.get("id") or "")): entry
        for entry in worker_entries
    }

    def persist_workers_log(*, final: bool) -> None:
        try:
            case_outputs: list[dict[str, Any]] = []
            case_status_counts: dict[str, int] = {}
            for entry in worker_entries:
                status = str(entry.get("status") or "")
                if not status:
                    status = "not_run" if final else "pending"
                case_status_counts[status] = case_status_counts.get(status, 0) + 1
                case_outputs.append(
                    {
                        "documentPath": str(entry.get("documentPath") or ""),
                        "id": str(entry.get("id") or ""),
                        "lane": str(entry.get("lane") or ""),
                        "reasons": list(entry.get("reasons") or []),
                        "workerId": entry.get("workerId"),
                        "session": entry.get("session"),
                        "status": status,
                    }
                )
            payload = {
                "schemaVersion": "1.0",
                "runId": run_id,
                "logicalSession": session,
                "mode": worker_plan["mode"],
                "effectiveWorkerCount": effective_worker_count,
                "requestedWorkerCap": worker_plan["requestedWorkerCap"],
                "safeCaseCount": worker_plan["safeCaseCount"],
                "serialCaseCount": worker_plan["serialCaseCount"],
                "safetyWorkerLimit": worker_plan["safetyWorkerLimit"],
                "resourceWorkerLimit": worker_plan["resourceWorkerLimit"],
                "resourceBudget": worker_plan["resourceBudget"],
                "workers": worker_plan["workers"],
                "caseStatusCounts": case_status_counts,
                "cases": case_outputs,
            }
            logs_dir = run_dir / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            write_json(logs_dir / "tc-workers.json", payload)
        except OSError:
            pass

    persist_workers_log(final=False)

    adapter = browser_adapter or EgoBrowserCommandAdapter(
        browser_command,
        profile_id=browser_profile_id,
    )
    try:
        adapter.probe()
    except BrowserUnavailableError as exc:
        persist_workers_log(final=True)
        return write_result("BLOCKED", message=str(exc), data=partial_data())

    session_state: dict[str, str] = {
        "token": "",
        "menu_url": "",
        "menu_token": "",
        "menu_error": "",
    }
    auth_lock = threading.Lock()
    warehouse_lock = threading.Lock()

    def ensure_token() -> str:
        if session_state["token"]:
            return session_state["token"]
        with auth_lock:
            if session_state["token"]:
                return session_state["token"]
            if ui_login_fn is not None:
                raw_result = ui_login_fn(environment)
            else:
                raw_result = adapter.login(
                    environment,
                    session=session,
                    timeout_ms=max(5000, int(timeout_seconds * 1000)),
                )
            result = _normalize_ui_login_result(raw_result)
            if not result.token:
                raise TcEnvironmentError("UI 登录结果缺少 token")
            session_state["token"] = result.token
            session_state["menu_url"] = result.menu_url
            session_state["menu_token"] = result.menu_token
            session_state["menu_error"] = result.menu_error
            for secret in (result.token, result.menu_token):
                if secret and secret not in secret_pool:
                    secret_pool.append(secret)
            return result.token

    def ensure_auth() -> tuple[str, dict[str, str]]:
        token = ensure_token()
        menu_url = session_state["menu_url"]
        menu_token = session_state["menu_token"]
        if menu_url and menu_token:
            return token, {"X-Menu-Url": menu_url, "X-Menu-Token": menu_token}
        return token, {}

    evidence_root.mkdir(parents=True, exist_ok=True)
    shared_owned = _new_owned_registry()
    profile_id = ""
    created_profile = False
    cleanup_warnings: list[str] = []
    try:
        try:
            prepared = adapter.prepare_execution(
                run_id=run_id,
                session=session,
                environment=environment,
                timeout_ms=max(5000, int(timeout_seconds * 1000)),
            )
        except BrowserUnavailableError:
            raise
        except Exception as exc:
            raise BrowserUnavailableError(
                f"BROWSER_PROFILE_PREPARE_FAILED: {type(exc).__name__}: {exc}"
            ) from exc
        if isinstance(prepared, Mapping):
            profile_id = str(prepared.get("profile_id") or "").strip()
            created_profile = bool(prepared.get("created_profile"))
        if getattr(adapter, "requires_ui_login", False):
            try:
                ensure_token()
            except Exception as exc:
                return write_result(
                    "BLOCKED",
                    message=redact_text(
                        environment,
                        f"UI_LOGIN_FAILED: {exc}",
                        secret_pool,
                    ),
                    data=partial_data(),
                )
        state_lock = threading.Lock()
        stop_dispatch = False
        browser_failure_message = ""
        executor_failure_message = ""
        safe_cursor = 0
        serial_lane: list[tuple[Mapping[str, Any], dict[str, Any]]] = []
        safe_lane: list[tuple[Mapping[str, Any], dict[str, Any]]] = []
        for case in cases_to_execute:
            key = (str(case.get("documentPath") or ""), str(case.get("id") or ""))
            entry = worker_entry_by_key.get(key)
            if entry is None:
                continue
            if str(entry.get("lane") or "") == "safe":
                safe_lane.append((case, entry))
            else:
                serial_lane.append((case, entry))

        def execute_single_case(
            case: Mapping[str, Any],
            worker_entry: dict[str, Any],
        ) -> None:
            nonlocal created_objects, screenshots, browser_logs, read_only_assertions, completed
            active_stats = CaseStats()
            document_path = str(case.get("documentPath") or "")
            try:
                normalized_document_path = normalize_document_path(document_path)
            except ValueError:
                normalized_document_path = ""
            doc_id = doc_id_by_path.get(normalized_document_path, "d00")
            try:
                result, stats = _execute_case(
                    case,
                    manifest=manifest,
                    environment=environment,
                    capability_set=capability_set,
                    adapter=adapter,
                    ensure_auth=ensure_auth,
                    api_request_fn=api_request_callable,
                    db_query_runner=db_query_callable,
                    evidence_root=evidence_root,
                    run_id=run_id,
                    object_prefix=object_prefix,
                    session=session,
                    browser_session=str(worker_entry.get("session") or session),
                    doc_id=doc_id,
                    timeout_seconds=timeout_seconds,
                    secret_pool=secret_pool,
                    request_timeout_seconds=request_timeout_seconds,
                    stats=active_stats,
                    owned=shared_owned,
                    doc_id_by_path=doc_id_by_path,
                    duplicate_case_ids=duplicate_case_ids,
                    warehouse_cache=warehouse_cache,
                    warehouse_lock=warehouse_lock,
                    repair_attempts=int((repair_state.get((str(document_path), str(case.get("id"))), {}) or {}).get("repair_attempts") or 0) if retry_blocked else 0,
                    attempt_number=int((repair_state.get((str(document_path), str(case.get("id"))), {}) or {}).get("attempt_number") or 1) if retry_blocked else 1,
                )
            except BrowserUnavailableError:
                with state_lock:
                    created_objects += active_stats.created_objects
                raise
            except Exception as exc:
                note = redact_text(
                    environment,
                    f"CASE_EXECUTOR_ERROR: {type(exc).__name__}: {exc}",
                    secret_pool,
                )
                case_dir = (
                    evidence_root
                    / doc_id_by_path.get(normalized_document_path, "d00")
                    / str(case.get("id"))
                )
                case_dir.mkdir(parents=True, exist_ok=True)
                write_text(
                    case_dir / "executor-error.log",
                    note + "\n",
                )
                active_stats.browser_logs = 1 if (
                    case_dir / "browser.log"
                ).is_file() else 0
                active_stats.screenshots = len(
                    list((case_dir / "screenshots").glob("*.png"))
                ) if (case_dir / "screenshots").is_dir() else 0
                result = _failure_payload(
                    case=case,
                    status="blocked",
                    duration=format_duration(0),
                    data_summary=_data_summary(
                        case, active_stats.created_objects, len(case.get("fixtures") or [])
                    ),
                    evidence=(
                        f"{active_stats.screenshots} 张截图"
                        if active_stats.screenshots
                        else "无执行证据"
                    ),
                    note=note,
                    environment=environment,
                    extra_secrets=secret_pool,
                    screenshots=[
                        tc_evidence_relative_path(
                            tc_evidence_case_dirname(
                                str(case.get("id") or ""),
                                normalized_document_path,
                                doc_id_by_path,
                                duplicate_case_ids,
                            ),
                            p.name,
                        )
                        for p in sorted(
                            (
                                evidence_root
                                / doc_id_by_path.get(normalized_document_path, "d00")
                                / str(case.get("id"))
                                / "screenshots"
                            ).glob("*.png"),
                            key=lambda item: item.name,
                        )
                        if p.is_file()
                    ],
                )
                stats = active_stats
                rk = (str(document_path), str(case.get("id")))
                rs = repair_state.get(rk) or {}
                result["createdObjects"] = int(active_stats.created_objects)
                result["reusedObjects"] = int(active_stats.reused_objects)
                result["repairAttempts"] = int(rs.get("repair_attempts") or 0)
                result["attempts"] = int(rs.get("attempt_number") or 1)
                result["dbFallbackUsed"] = bool(active_stats.db_fallback_used)
            with state_lock:
                case_results.append(result)
                created_objects += stats.created_objects
                screenshots += stats.screenshots
                browser_logs += stats.browser_logs
                read_only_assertions += stats.read_only_assertions
                completed += 1
                worker_entry["status"] = str(result.get("status") or "")

        def record_browser_failure(exc: BrowserUnavailableError) -> None:
            nonlocal stop_dispatch, browser_failure_message
            with state_lock:
                stop_dispatch = True
                if not browser_failure_message:
                    browser_failure_message = str(exc) or "BROWSER_UNAVAILABLE"

        def record_executor_failure(exc: BaseException) -> None:
            nonlocal stop_dispatch, executor_failure_message
            with state_lock:
                stop_dispatch = True
                if not executor_failure_message:
                    executor_failure_message = f"{type(exc).__name__}: {exc}"

        def consume_safe_queue(worker_entry: dict[str, Any]) -> None:
            nonlocal safe_cursor
            while True:
                with state_lock:
                    if stop_dispatch or safe_cursor >= len(safe_lane):
                        return
                    case, entry = safe_lane[safe_cursor]
                    safe_cursor += 1
                    entry["workerId"] = worker_entry["workerId"]
                    entry["session"] = worker_entry["session"]
                try:
                    execute_single_case(case, entry)
                except BrowserUnavailableError as exc:
                    record_browser_failure(exc)
                    return
                except Exception as exc:
                    record_executor_failure(exc)
                    return

        def fill_missing_not_run() -> None:
            existing_keys = {
                (str(item.get("documentPath") or ""), str(item.get("id") or ""))
                for item in case_results
            }
            for case in cases_to_execute:
                key = (str(case.get("documentPath") or ""), str(case.get("id") or ""))
                if key in existing_keys:
                    continue
                case_results.append(
                    _failure_payload(
                        case=case,
                        status="not_run",
                        duration=format_duration(0),
                        data_summary="未执行",
                        evidence="无执行证据",
                        note="执行中断：未进入执行",
                        environment=environment,
                        extra_secrets=secret_pool,
                    )
                )
                entry = worker_entry_by_key.get(key)
                if entry is not None and not entry.get("status"):
                    entry["status"] = "not_run"

        if effective_worker_count <= 1:
            main_session = str(
                (worker_plan.get("workers") or [{}])[0].get("session") or session
            )
            for case in cases_to_execute:
                key = (str(case.get("documentPath") or ""), str(case.get("id") or ""))
                entry = worker_entry_by_key.get(key)
                if entry is None:
                    continue
                entry["workerId"] = "w01"
                entry["session"] = main_session
                execute_single_case(case, entry)
        else:
            main_entry = dict(worker_plan["workers"][0])
            extra_workers = list(worker_plan["workers"][1:])
            with ThreadPoolExecutor(
                max_workers=len(extra_workers),
                thread_name_prefix="tc-worker",
            ) as pool:
                futures = [
                    pool.submit(consume_safe_queue, worker)
                    for worker in extra_workers
                ]
                for case, entry in serial_lane:
                    with state_lock:
                        if stop_dispatch:
                            break
                        entry["workerId"] = main_entry["workerId"]
                        entry["session"] = main_entry["session"]
                    try:
                        execute_single_case(case, entry)
                    except BrowserUnavailableError as exc:
                        record_browser_failure(exc)
                        break
                    except Exception as exc:
                        record_executor_failure(exc)
                        break
                consume_safe_queue(main_entry)
                for future in futures:
                    try:
                        future.result()
                    except Exception as exc:  # pragma: no cover - defensive
                        record_executor_failure(exc)
            if browser_failure_message:
                fill_missing_not_run()
                return write_result(
                    "PARTIAL" if completed else "BLOCKED",
                    message=browser_failure_message,
                    completed=completed,
                    data=partial_data(),
                )
            if executor_failure_message:
                fill_missing_not_run()
                return write_result(
                    "PARTIAL" if completed else "FAILED",
                    message=f"EXECUTOR_ERROR: {executor_failure_message}",
                    completed=completed,
                    data=partial_data(),
                )
    except BrowserUnavailableError as exc:
        return write_result(
            "PARTIAL" if completed else "BLOCKED",
            message=str(exc),
            completed=completed,
            data=partial_data(),
        )
    except Exception as exc:  # pragma: no cover - defensive executor boundary
        return write_result(
            "PARTIAL" if completed else "FAILED",
            message=f"EXECUTOR_ERROR: {type(exc).__name__}: {exc}",
            completed=completed,
            data=partial_data(),
        )
    finally:
        if profile_id:
            for worker in worker_plan.get("workers") or [
                {"session": session}
            ]:
                worker_session = str(worker.get("session") or session)
                try:
                    adapter.finish_session(
                        session=worker_session,
                        profile_id=profile_id,
                    )
                except Exception as exc:
                    cleanup_warnings.append(
                        f"BROWSER_SESSION_FINISH_FAILED: {type(exc).__name__}"
                    )
        if created_profile and profile_id:
            try:
                adapter.delete_profile(profile_id)
            except Exception as exc:
                cleanup_warnings.append(
                    f"BROWSER_PROFILE_CLEANUP_FAILED: {type(exc).__name__}"
                )
        persist_workers_log(final=True)
        if cleanup_warnings:
            try:
                evidence_root.mkdir(parents=True, exist_ok=True)
                write_text(
                    evidence_root / "cleanup-warnings.log",
                    redact_text(
                        environment,
                        "\n".join(cleanup_warnings) + "\n",
                        secret_pool,
                    ),
                )
            except OSError:
                pass

    executed_ids = {
        (str(item.get("documentPath") or ""), str(item.get("id") or ""))
        for item in case_results
    }
    for case in cases_to_execute:
        key = (str(case.get("documentPath") or ""), str(case.get("id") or ""))
        if key not in executed_ids:
            case_results.append(
                _failure_payload(
                    case=case,
                    status="not_run",
                    duration=format_duration(0),
                    data_summary=_data_summary(case, 0, len(case.get("fixtures") or [])),
                    evidence="无执行证据",
                    note="执行循环提前结束，本条用例未执行",
                    environment=environment,
                    extra_secrets=secret_pool,
                )
            )
    _persist_fingerprints()
    data = partial_data()
    return write_result(
        "COMPLETED",
        message="; ".join(cleanup_warnings),
        completed=len(ordered_case_results(case_results)),
        total=len(cases),
        data=data,
    )


def run_tc_from_run_dir(
    run_dir: Path,
    *,
    plan_path: Path | None = None,
    capabilities_path: Path | None = None,
    browser_command: Sequence[str] | None = None,
    browser_profile_id: str | None = None,
    timeout_seconds: int = 180,
    retry_blocked: bool = False,
    profile: str = "v1_test",
    test_db_config: Path | None = None,
    credentials_path: Path | str | None = None,
    extra_secrets: Sequence[str] = (),
    profile_config_path: Path | str | None = None,
    max_workers: int | None = None,
) -> dict[str, Any]:
    _validate_max_workers(max_workers)
    run_dir = Path(run_dir)
    manifest = read_json(run_dir / "run-manifest.json")
    if not isinstance(manifest, dict):
        raise TcPlanError("run-manifest.json 顶层必须是对象")
    execution = manifest.get("execution")
    execution = execution if isinstance(execution, Mapping) else {}
    tc_state = execution.get("tc")
    tc_state = tc_state if isinstance(tc_state, Mapping) else {}
    if tc_state.get("requested") is not True:
        request_source = str(tc_state.get("requestSource") or "")
        if request_source == "config:enabledByDefault=false":
            message = "本次运行配置将 execution.tc.enabledByDefault 设为 false，未请求执行。"
        elif request_source == "command:--no-tc":
            message = "用户通过 --no-tc 显式跳过 TC 主流程。"
        else:
            message = "本次运行未请求 TC 主流程。"
        return {
            "status": "SKIPPED_BY_USER",
            "message": message,
            "progress": {"completed": 0, "total": 0},
            "finishedAt": review_time_for_zone(
                str(manifest.get("timezone") or "Asia/Shanghai")
            ),
            "data": None,
        }

    def blocked(message: str) -> dict[str, Any]:
        result = {
            "status": "BLOCKED",
            "message": redact_evidence_text(
                message,
                extra_secrets=extra_secrets,
            )[:4000],
            "progress": {"completed": 0, "total": 0},
            "finishedAt": review_time_for_zone(
                str(manifest.get("timezone") or "Asia/Shanghai")
            ),
            "data": None,
        }
        if not retry_blocked:
            write_json(run_dir / "tc-result.json", result)
        return result

    if retry_blocked:
        try:
            load_tc_retry_cases(run_dir)
        except TcPlanError as exc:
            return blocked(str(exc))

    cur_tc_status = str(tc_state.get("status") or "").strip().upper()
    allowed_statuses = {"PENDING", "COMPLETED"} if retry_blocked else {"PENDING"}
    if cur_tc_status not in allowed_statuses:
        return blocked(
            "TC_PLAN_INVALID：execution.tc.status 必须为 PENDING"
            + ("（或补跑时的 COMPLETED）" if retry_blocked else "")
            + f"，当前为 {cur_tc_status or 'missing'}。"
        )
    paths = manifest.get("paths")
    paths = paths if isinstance(paths, Mapping) else {}
    canonical_plan = (run_dir / "tc-plan.json").resolve()
    try:
        if plan_path is not None:
            resolved_plan = Path(plan_path).expanduser().resolve()
            if resolved_plan != canonical_plan:
                return blocked(
                    "TC_PLAN_INVALID：--plan 只能指向 "
                    "<run-dir>/tc-plan.json。"
                )
        else:
            raw_plan = str(paths.get("tc_plan") or "").strip()
            if not raw_plan:
                return blocked(
                    "TC_PLAN_INVALID：manifest 缺少 paths.tc_plan。"
                )
            if Path(raw_plan).expanduser().resolve() != canonical_plan:
                return blocked(
                    "TC_PLAN_INVALID：paths.tc_plan 必须指向 "
                    "<run-dir>/tc-plan.json。"
                )
    except OSError as exc:
        return blocked(
            f"TC_PLAN_INVALID：无法解析 tc-plan 路径：{type(exc).__name__}"
        )
    expected_sha = str(paths.get("tc_plan_sha256") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        return blocked(
            "TC_PLAN_STALE：manifest 缺少有效的 paths.tc_plan_sha256，"
            "请重新运行 prepare-tc-plan。"
        )
    expected_generated = str(paths.get("tc_plan_generated_at") or "").strip()
    if not expected_generated:
        return blocked(
            "TC_PLAN_STALE：manifest 缺少 paths.tc_plan_generated_at，"
            "请重新运行 prepare-tc-plan。"
        )
    if not canonical_plan.is_file():
        return blocked(
            "TC_PLAN_INVALID：tc-plan.json 不存在，请重新运行 prepare-tc-plan。"
        )
    try:
        actual_sha = sha256_file(canonical_plan)
    except OSError as exc:
        return blocked(
            f"TC_PLAN_INVALID：无法读取 tc-plan.json：{type(exc).__name__}"
        )
    if actual_sha != expected_sha:
        return blocked(
            "TC_PLAN_STALE：tc-plan.json 摘要与 manifest 不一致，"
            "请重新运行 prepare-tc-plan。"
        )
    try:
        plan = load_tc_plan(run_dir, canonical_plan)
    except (TcPlanError, ValueError, OSError) as exc:
        return blocked(f"TC_PLAN_INVALID：{exc}")
    if str(plan.get("generatedAt") or "").strip() != expected_generated:
        return blocked(
            "TC_PLAN_STALE：tc-plan.json generatedAt 与 manifest 不一致，"
            "请重新运行 prepare-tc-plan。"
        )
    if capabilities_path is not None:
        cap_path = Path(capabilities_path)
    else:
        configured = paths.get("api_capabilities")
        cap_path = (
            Path(str(configured))
            if isinstance(configured, str) and configured.strip()
            else run_dir / "api-capabilities.json"
        )
        if not cap_path.is_file():
            fallback = run_dir / "tc-api-caps.json"
            if fallback.is_file():
                cap_path = fallback
    if not cap_path.is_file():
        return blocked(
            "TC_API_CAPABILITIES_MISSING：api-capabilities.json 不存在，"
            "请先运行 discover-api。"
        )
    try:
        capabilities = read_json(cap_path)
    except (ReviewError, OSError, ValueError) as exc:
        return blocked(f"TC_API_CAPABILITIES_INVALID：{exc}")
    snapshot = find_sekeuitest_snapshot(manifest)
    if snapshot is None:
        return blocked(
            "SEKEUITEST_SNAPSHOT_MISSING: 未找到 sekeuitest 文档仓库快照"
        )
    db_config = Path(
        test_db_config or Path("~/.config/recircle/test-db.json").expanduser()
    )
    try:
        environment = load_tc_environment(
            snapshot,
            db_config,
            profile=profile,
            require_app=_plan_requires_app(plan),
            credentials_path=credentials_path,
            profile_config_path=profile_config_path,
        )
    except (TcEnvironmentError, OSError, ValueError) as exc:
        return blocked(f"TC_ENVIRONMENT_INVALID：{exc}")
    try:
        fresh_capabilities = discover_api_capabilities(
            manifest,
            snapshot,
            environment,
        )
    except Exception as exc:
        return blocked(
            "TC_API_CAPABILITIES_STALE：无法重新发现 API 能力："
            f"{type(exc).__name__}: {exc}"
        )
    capability_errors = verify_capability_manifest(
        capabilities,
        fresh_capabilities,
    )
    if capability_errors:
        return blocked("；".join(capability_errors))
    return execute_tc_plan(
        run_dir,
        manifest,
        plan,
        capabilities,
        environment,
        browser_command=browser_command,
        browser_profile_id=browser_profile_id,
        timeout_seconds=timeout_seconds,
        retry_blocked=retry_blocked,
        extra_secrets=extra_secrets,
        max_workers=max_workers,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="review_tc_runner.py",
        description="Execute compiled stage-four TC plans through ego-browser.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    run_parser = sub.add_parser("run", help="execute tc-plan.json for a run")
    run_parser.add_argument("--run", required=True, help="run directory")
    run_parser.add_argument("--plan", help="override tc-plan.json path")
    run_parser.add_argument("--capabilities", help="override tc-api-caps.json path")
    run_parser.add_argument(
        "--browser-command",
        nargs="+",
        help="browser adapter command prefix (default: ego-browser)",
    )
    run_parser.add_argument(
        "--browser-profile",
        help=(
            "optional non-default ego-browser profile id; omit to create and "
            "clean a dedicated profile"
        ),
    )
    run_parser.add_argument("--timeout", type=int, default=180, help="browser phase timeout seconds per case")
    run_parser.add_argument(
        "--retry-blocked",
        action="store_true",
        help="re-run blocked cases from a COMPLETED result (max 1 action-changing repair) and merge results",
    )
    run_parser.add_argument(
        "--workers",
        type=int,
        help="optional worker upper bound (cannot exceed safety preflight or resource budget)",
    )
    run_parser.add_argument("--profile", default="v1_test", help="sekeuitest config profile")
    run_parser.add_argument("--credentials-file", help="optional TC credentials JSON override")
    run_parser.add_argument(
        "--test-db-config",
        help="read-only test db config path (default: ~/.config/recircle/test-db.json)",
    )
    run_parser.add_argument("--json", action="store_true", help="print JSON summary")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command != "run":
        parser.error("unknown command")
    try:
        result = run_tc_from_run_dir(
            Path(args.run),
            plan_path=Path(args.plan) if args.plan else None,
            capabilities_path=Path(args.capabilities) if args.capabilities else None,
            browser_command=args.browser_command,
            browser_profile_id=args.browser_profile,
            timeout_seconds=args.timeout,
            retry_blocked=bool(getattr(args, "retry_blocked", False)),
            profile=args.profile,
            test_db_config=Path(args.test_db_config) if args.test_db_config else None,
            credentials_path=args.credentials_file,
            max_workers=args.workers,
        )
    except (TcPlanError, TcEnvironmentError, OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    workers_log = read_tc_workers_log(Path(args.run))
    if args.json:
        payload = dict(result)
        if workers_log is not None:
            payload["workers"] = workers_log
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        workers_suffix = ""
        if workers_log is not None:
            workers_suffix = (
                f" workers={workers_log.get('effectiveWorkerCount', 1)}"
                f" (safe={workers_log.get('safeCaseCount', 0)}"
                f", serial={workers_log.get('serialCaseCount', 0)})"
            )
        print(
            f"TC {result['status']} progress={result['progress']['completed']}/"
            f"{result['progress']['total']}{workers_suffix}"
        )
    return 0 if result["status"] in {"COMPLETED", "PARTIAL", "SKIPPED_BY_USER"} else 1


if __name__ == "__main__":
    raise SystemExit(main())

