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
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.parse
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from review_api_caps import discover_api_capabilities, verify_capability_manifest
from review_common import (
    ReviewError,
    command_for_subprocess,
    read_json,
    review_time_for_zone,
    sha256_file,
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
    }
)
BROWSER_ASSERTION_ACTIONS = frozenset({"assertText", "assertSelector"})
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
        "updateby",
        "updatename",
        "updatetime",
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


@dataclass
class CaseStats:
    created_objects: int = 0
    screenshots: int = 0
    browser_logs: int = 0
    read_only_assertions: int = 0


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
        ("create", "created", "update", "updated")
    )


def _forbidden_fixture_fields(value: Any, path: str = "") -> list[str]:
    forbidden: list[str] = []
    if isinstance(value, Mapping):
        for key, item in value.items():
            child_path = f"{path}.{key}" if path else str(key)
            if _is_forbidden_fixture_field(key):
                forbidden.append(child_path)
                continue
            forbidden.extend(_forbidden_fixture_fields(item, child_path))
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            forbidden.extend(_forbidden_fixture_fields(item, f"{path}[{index}]"))
    return forbidden


def validate_fixture(fixture: Any) -> None:
    if not isinstance(fixture, Mapping):
        raise PlanValidationError("fixtures 项必须是对象")
    if not _fixture_capability_id(fixture):
        raise PlanValidationError("fixture 需要 capability 或 method+path")
    body = fixture.get("body")
    query = fixture.get("query")
    if body is not None and not isinstance(body, Mapping):
        raise PlanValidationError("fixture.body 必须是对象")
    if query is not None and not isinstance(query, Mapping):
        raise PlanValidationError("fixture.query 必须是对象")
    forbidden = _forbidden_fixture_fields(body, "body") + _forbidden_fixture_fields(
        query, "query"
    )
    if forbidden:
        raise PlanValidationError(
            "FIXTURE_FIELD_FORBIDDEN: 禁止系统/身份字段 " + ", ".join(sorted(forbidden))
        )
    if not body and not query:
        raise PlanValidationError("fixture 至少需要非空 body 或 query")
    alias = fixture.get("alias")
    if alias is not None and (not isinstance(alias, str) or not alias.strip()):
        raise PlanValidationError("fixture.alias 必须是非空字符串")


def validate_api_assertion(assertion: Any) -> None:
    if not isinstance(assertion, Mapping):
        raise PlanValidationError("apiAssertions 项必须是对象")
    method = str(assertion.get("method") or "GET").upper()
    if method != "GET":
        raise PlanValidationError(f"API 只读断言方法只允许 GET: {method}")
    path = assertion.get("path")
    if not isinstance(path, str) or not path.startswith("/api/"):
        raise PlanValidationError("API 断言 path 必须以 /api/ 开头")
    if ".." in path or any(char.isspace() for char in path):
        raise PlanValidationError("API 断言 path 无效")
    if "query" in assertion and not isinstance(assertion.get("query"), Mapping):
        raise PlanValidationError("API 断言 query 必须是对象")
    if "body" in assertion:
        raise PlanValidationError("API 只读断言不能携带 body")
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
    expectations = [key for key in DB_EXPECTATION_KEYS if key in assertion]
    if not expectations:
        raise PlanValidationError(
            "DB 断言至少需要一个期望字段: " + ", ".join(sorted(DB_EXPECTATION_KEYS))
        )
    for key in ("expectRowCount", "expectRows", "expectMinRows", "expectMaxRows"):
        if key in assertion:
            value = assertion.get(key)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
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
    if not browser and not str(blocked_reason or "").strip():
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
    method = item.get("method")
    path = item.get("path")
    if not isinstance(capability_id, str) or not capability_id.strip():
        return False
    if method != "POST" or not isinstance(path, str) or not path.startswith("/api/"):
        return False
    if capability_id != f"{method} {path}":
        return False
    if item.get("allowed") is not True or item.get("corroborated") is not True:
        return False
    if item.get("intent") != "create":
        return False
    reasons = item.get("reasons")
    if not isinstance(reasons, list) or reasons:
        return False
    fields = item.get("fields")
    if not isinstance(fields, list) or not fields:
        return False
    query_fields = item.get("queryFields", [])
    if not isinstance(query_fields, list):
        return False
    for field in [*fields, *query_fields]:
        if not isinstance(field, Mapping):
            return False
        name = field.get("name")
        field_type = field.get("type")
        if not isinstance(name, str) or not name.strip():
            return False
        if not isinstance(field_type, str) or not field_type.strip():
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
    if name in variables:
        return True, variables[name]
    parts = name.split(".")
    current: Any = variables
    for part in parts:
        if isinstance(current, Mapping) and part in current:
            current = current[part]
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


def _plan_requires_app(plan: Mapping[str, Any]) -> bool:
    for doc in plan.get("documents") or []:
        if isinstance(doc, Mapping):
            parts = [part for part in str(doc.get("path") or "").replace("\\", "/").split("/") if part]
            if len(parts) >= 2 and parts[0] == "docs" and parts[1].startswith("mobile"):
                return True
    for case in plan.get("cases") or []:
        if not isinstance(case, Mapping):
            continue
        for step in case.get("browserActions") or case.get("actions") or []:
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
    return normalized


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
    return {
        "runId": run_id,
        "objectPrefix": object_prefix,
        "session": session,
        "caseId": case_id,
        "docId": doc_id,
        "documentPath": document_path,
        "env": env_variables,
    }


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
  await page.goto(CONFIG.loginUrl, { timeout: CONFIG.timeoutMs });
  await page.waitForFunction(() => {
    const root = document.querySelector(".login-bg .login-main") || document.querySelector(".login-main");
    return !!root;
  }, undefined, { timeout: CONFIG.timeoutMs });
  const filled = await page.evaluate((cfg) => {
    const isVisible = (el) => {
      if (!el || typeof el.getBoundingClientRect !== "function") return false;
      const style = window.getComputedStyle(el);
      if (style && (style.display === "none" || style.visibility === "hidden" || style.opacity === "0")) return false;
      const rect = el.getBoundingClientRect();
      return !!(rect && rect.width > 0 && rect.height > 0);
    };
    const root = document.querySelector(".login-bg .login-main") || document.querySelector(".login-main");
    if (!root) return { ok: false, error: "LOGIN_FORM_NOT_FOUND" };
    const items = Array.from(root.querySelectorAll(".el-form-item"));
    const pickInput = (labels) => {
      for (const item of items) {
        const text = String(item.innerText || item.textContent || "").replace(/\\s+/g, "");
        if (!labels.some((label) => text.includes(label))) continue;
        const candidate = Array.from(item.querySelectorAll("input")).find(isVisible) || item.querySelector("input");
        if (candidate) return candidate;
      }
      return null;
    };
    const phoneInput = pickInput(["手机号码", "手机号", "账号"]);
    const passwordInput = pickInput(["账号密码", "密码"])
      || Array.from(root.querySelectorAll("input[type='__PASSWORD__']")).find(isVisible)
      || null;
    if (!phoneInput || !passwordInput) return { ok: false, error: "LOGIN_INPUT_NOT_FOUND" };
    const setValue = (input, value) => {
      input.focus();
      const descriptor = window.HTMLInputElement
        && Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value");
      if (descriptor && descriptor.set) descriptor.set.call(input, value);
      else input.value = value;
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.dispatchEvent(new Event("change", { bubbles: true }));
    };
    setValue(phoneInput, cfg.phone);
    setValue(passwordInput, cfg.__PASSWORD__);
    const agree = root.querySelector(".agree-box .el-checkbox__inner")
      || root.querySelector(".agree-box input[type='checkbox']");
    if (agree) {
      const checkbox = agree.matches && agree.matches("input[type='checkbox']")
        ? agree
        : (agree.closest ? agree.closest(".el-checkbox")?.querySelector("input[type='checkbox']") : null);
      const checked = checkbox
        ? !!checkbox.checked
        : !!(agree.closest && agree.closest(".el-checkbox")?.classList.contains("is-checked"));
      if (!checked) agree.click();
    }
    const loginButton = Array.from(root.querySelectorAll("button"))
      .filter(isVisible)
      .find((button) => String(button.innerText || button.textContent || "").trim().includes("登录"));
    if (!loginButton) return { ok: false, error: "LOGIN_BUTTON_NOT_FOUND" };
    loginButton.click();
    return { ok: true };
  }, { phone: CONFIG.phone, __PASSWORD__: CONFIG.__PASSWORD__ });
  if (!filled || filled.ok !== true) {
    throw new Error(filled && filled.error ? filled.error : "LOGIN_FORM_FAILED");
  }
  await page.waitForFunction(() => {
    const isVisible = (el) => {
      if (!el || typeof el.getBoundingClientRect !== "function") return false;
      const style = window.getComputedStyle(el);
      if (style && (style.display === "none" || style.visibility === "hidden" || style.opacity === "0")) return false;
      const rect = el.getBoundingClientRect();
      return !!(rect && rect.width > 0 && rect.height > 0);
    };
    return Array.from(document.querySelectorAll(".enterprise-name, .company-name")).some(isVisible);
  }, undefined, { timeout: CONFIG.timeoutMs });
  const currentCompany = await page.evaluate(() => {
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
  if (expectedCompany && String(currentCompany || "").trim() !== expectedCompany) {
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
    }, expectedCompany, { timeout: CONFIG.timeoutMs });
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
    await page.waitForFunction((name) => {
      const expected = String(name || "").trim();
      const isVisible = (el) => {
        if (!el || typeof el.getBoundingClientRect !== "function") return false;
        const style = window.getComputedStyle(el);
        if (style && (style.display === "none" || style.visibility === "hidden" || style.opacity === "0")) return false;
        const rect = el.getBoundingClientRect();
        return !!(rect && rect.width > 0 && rect.height > 0);
      };
      return Array.from(document.querySelectorAll(".enterprise-name, .company-name"))
        .filter(isVisible)
        .some((label) => String(label.innerText || label.textContent || "").trim() === expected);
    }, expectedCompany, { timeout: CONFIG.timeoutMs });
  }
  await page.goto(CONFIG.homeUrl, { timeout: CONFIG.timeoutMs });
  await page.waitForFunction((name) => {
    const isVisible = (el) => {
      if (!el || typeof el.getBoundingClientRect !== "function") return false;
      const style = window.getComputedStyle(el);
      if (style && (style.display === "none" || style.visibility === "hidden" || style.opacity === "0")) return false;
      const rect = el.getBoundingClientRect();
      return !!(rect && rect.width > 0 && rect.height > 0);
    };
    if (String(location.pathname || "").includes("/login")) return false;
    const menu = document.querySelector(".sk-top-menu .el-menu .el-menu-item")
      || document.querySelector(".sk-top-menu .el-menu-item");
    if (!menu) return false;
    if (name) {
      const expected = String(name || "").trim();
      const names = Array.from(document.querySelectorAll(".enterprise-name, .company-name"))
        .filter(isVisible)
        .map((label) => String(label.innerText || label.textContent || "").trim());
      if (!names.some((label) => label === expected)) return false;
    }
    return !!localStorage.getItem("pro_TOKEN");
  }, expectedCompany, { timeout: CONFIG.timeoutMs });
  await new Promise((resolve) => setTimeout(resolve, 1000));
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


def build_ego_browser_script(
    session: str,
    action: Mapping[str, Any],
    *,
    timeout_ms: int,
    profile_id: str,
) -> str:
    session_json = json.dumps(session, ensure_ascii=False)
    profile_json = json.dumps(profile_id, ensure_ascii=False)
    action_json = json.dumps(action, ensure_ascii=False)
    kind = str(action.get("type"))
    lines = [
        f"const SESSION = {session_json};",
        f"const PROFILE_ID = {profile_json};",
        f"const ACTION = {action_json};",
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
        lines.append("  await page.goto(ACTION.url, { timeout: ACTION.timeout });")
        lines.append("  result = { ok: true, url: await page.url() };")
    elif kind == "fill":
        lines.append(
            "  await page.fill(ACTION.target, ACTION.value, { timeout: ACTION.timeout });"
        )
        lines.append("  result = { ok: true };")
    elif kind == "click":
        lines.append("  await page.click(ACTION.target, { timeout: ACTION.timeout });")
        lines.append("  result = { ok: true };")
    elif kind == "select":
        lines.append(
            "  const option = ACTION.label !== undefined ? { label: ACTION.label } : "
            "(ACTION.values !== undefined ? ACTION.values : ACTION.value);"
        )
        lines.append(
            "  await page.selectOption(ACTION.target, option, { timeout: ACTION.timeout });"
        )
        lines.append("  result = { ok: true };")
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
            '  const snapshot = await page.snapshot({ scope: ACTION.scope === "full_page" ? "full_page" : "only_within_viewport" });'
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
                "  await page.waitForFunction(({ target, contains, equals, notContains }) => {",
                "    const element = target ? document.querySelector(target) : document.body;",
                "    if (!element) { return false; }",
                '    const text = String(element.innerText || element.textContent || "");',
                "    if (contains !== undefined && !text.includes(contains)) { return false; }",
                "    if (equals !== undefined && text !== equals) { return false; }",
                "    if (notContains !== undefined && text.includes(notContains)) { return false; }",
                "    return true;",
                "  }, {",
                "    target: ACTION.target || null,",
                "    contains: ACTION.contains,",
                "    equals: ACTION.equals,",
                "    notContains: ACTION.notContains",
                "  }, { timeout: ACTION.timeout });",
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
        return _parse_marker_response(
            completed.stdout or "",
            completed.stderr or "",
            completed.returncode,
        )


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
) -> dict[str, int]:
    counts = {"browser": 0, "api": 0, "db": 0}
    if not any(logs.get(key) for key in ("browser", "api", "db")):
        return counts
    case_dir.mkdir(parents=True, exist_ok=True)
    for key in ("browser", "api", "db"):
        entries = logs.get(key) or []
        if not entries:
            continue
        lines = [
            redact_text(
                environment,
                json.dumps(
                    _redact_value(environment, entry, extra_secrets),
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                extra_secrets,
            )
            for entry in entries
        ]
        write_text(case_dir / f"{key}.log", "\n".join(lines) + "\n")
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
    )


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
) -> tuple[dict[str, Any], CaseStats]:
    case_id = str(case["id"])
    document_path = str(case.get("documentPath") or "")
    started = time.monotonic()
    case_deadline = started + float(timeout_seconds)
    stats = stats if stats is not None else CaseStats()
    effective_assertions = 0
    logs: dict[str, list[Mapping[str, Any]]] = {"browser": [], "api": [], "db": []}
    case_dir = evidence_root / doc_id / case_id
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

    def finish(status: str, note: str = "") -> tuple[dict[str, Any], CaseStats]:
        counts = _flush_case_logs(case_dir, logs, environment, secret_pool)
        stats.browser_logs = counts["browser"]
        log_count = counts["browser"] + counts["api"] + counts["db"]
        evidence = (
            f"{stats.screenshots} 截图 · {log_count} 日志"
            if stats.screenshots or log_count
            else "无执行证据"
        )
        payload = _failure_payload(
            case=case,
            status=status,
            duration=format_duration(time.monotonic() - started),
            data_summary=_data_summary(case, stats.created_objects, len(fixture_list)),
            evidence=evidence,
            note=note,
            environment=environment,
            extra_secrets=secret_pool,
        )
        return payload, stats

    if blocked_reason:
        return finish("blocked", blocked_reason)

    # 1. Fixtures: only through admitted create capabilities.
    for index, fixture in enumerate(fixture_list, 1):
        remaining_seconds = case_deadline - time.monotonic()
        if remaining_seconds <= 0:
            return finish("failed", f"CASE_TIMEOUT: 超过 {timeout_seconds}s")
        capability_id = _fixture_capability_id(fixture)
        capability = capability_set.index.get(capability_id)
        if capability is None:
            code = (
                "API_CAPABILITY_BLOCKED"
                if capability_id in capability_set.blocked_ids
                else "API_CAPABILITY_NOT_ALLOWED"
            )
            logs["api"].append(
                {"stage": "fixture", "index": index, "capability": capability_id, "error": code}
            )
            return finish("blocked", f"{code}: {capability_id}")
        method = str(capability.get("method") or "POST").upper()
        path = str(capability.get("path") or "")
        if not path.startswith("/api/"):
            logs["api"].append(
                {"stage": "fixture", "index": index, "capability": capability_id, "error": "CAPABILITY_PATH_INVALID"}
            )
            return finish("blocked", f"API_CAPABILITY_INVALID: {capability_id}")
        fields = [
            str(item.get("name"))
            for item in capability.get("fields") or []
            if isinstance(item, Mapping) and item.get("name")
        ]
        query_fields = [
            str(item.get("name"))
            for item in capability.get("queryFields") or []
            if isinstance(item, Mapping) and item.get("name")
        ]
        if not fields:
            logs["api"].append(
                {"stage": "fixture", "index": index, "capability": capability_id, "error": "FIXTURE_FIELDS_UNRESOLVED"}
            )
            return finish("blocked", f"FIXTURE_FIELDS_UNRESOLVED: {capability_id}")
        object_key = f"{object_prefix}{doc_id}-{case_id}-{index}"
        variables["objectKey"] = object_key
        variables["identifier"] = object_key
        variables["fixtureIndex"] = index
        try:
            body = resolve_templates(fixture.get("body") or {}, variables)
            query = resolve_templates(fixture.get("query") or {}, variables)
        except TemplateResolutionError as exc:
            logs["api"].append(
                {"stage": "fixture", "index": index, "capability": capability_id, "error": str(exc)}
            )
            return finish("blocked", str(exc))
        if not isinstance(body, Mapping):
            return finish("blocked", "FIXTURE_BODY_INVALID: body 必须是对象")
        forbidden_fields = _forbidden_fixture_fields(
            body, "body"
        ) + _forbidden_fixture_fields(query, "query")
        if forbidden_fields:
            note = "FIXTURE_FIELD_FORBIDDEN: 禁止系统/身份字段 " + ", ".join(
                sorted(forbidden_fields)
            )
            logs["api"].append(
                {
                    "stage": "fixture",
                    "index": index,
                    "capability": capability_id,
                    "error": note,
                }
            )
            return finish("blocked", note)
        unknown_fields = sorted(set(body) - set(fields))
        if unknown_fields:
            note = "FIXTURE_FIELD_NOT_ALLOWED: " + ", ".join(unknown_fields)
            logs["api"].append(
                {
                    "stage": "fixture",
                    "index": index,
                    "capability": capability_id,
                    "error": note,
                }
            )
            return finish("blocked", note)
        unknown_query_fields = sorted(set(query) - set(query_fields))
        if unknown_query_fields:
            note = (
                "FIXTURE_QUERY_FIELD_NOT_ALLOWED: "
                + ", ".join(unknown_query_fields)
            )
            logs["api"].append(
                {
                    "stage": "fixture",
                    "index": index,
                    "capability": capability_id,
                    "error": note,
                }
            )
            return finish("blocked", note)
        if not body and not query:
            return finish("blocked", "FIXTURE_BODY_EMPTY: 至少需要非空 body 或 query")
        if not _contains_template_value(body, object_key) and not _contains_template_value(
            query, object_key
        ):
            note = (
                "FIXTURE_OBJECT_KEY_REQUIRED: fixture 解析后的 body/query "
                "必须包含本次 objectKey"
            )
            logs["api"].append(
                {
                    "stage": "fixture",
                    "index": index,
                    "capability": capability_id,
                    "error": note,
                }
            )
            return finish("blocked", note)
        try:
            token, headers = ensure_auth()
        except Exception as exc:
            note = redact_text(environment, str(exc), secret_pool)
            if not note.startswith("API_MENU_CONTEXT_MISSING"):
                note = f"UI_LOGIN_FAILED: {note}"
            logs["api"].append(
                {"stage": "fixture", "index": index, "capability": capability_id, "error": note}
            )
            return finish("blocked", note)
        try:
            response = api_request_fn(
                environment,
                token,
                method=method,
                path=path,
                body=dict(body),
                query=dict(query) if query else None,
                headers=headers,
                timeout=max(
                    1,
                    min(request_timeout_seconds, int(remaining_seconds)),
                ),
            )
        except Exception as exc:
            note = redact_text(environment, f"API_FIXTURE_ERROR: {exc}", secret_pool)
            logs["api"].append(
                {
                    "stage": "fixture",
                    "index": index,
                    "capability": capability_id,
                    "error": note,
                }
            )
            return finish("blocked", note)
        status_code = response.get("status") if isinstance(response, Mapping) else None
        payload_json = response.get("json") if isinstance(response, Mapping) else None
        logs["api"].append(
            {
                "stage": "fixture",
                "index": index,
                "capability": capability_id,
                "objectKey": object_key,
                "method": method,
                "path": path,
                "body": dict(body),
                "query": dict(query),
                "status": status_code,
                "response": payload_json,
            }
        )
        if not isinstance(status_code, int) or not 200 <= status_code < 300:
            return finish(
                "blocked",
                f"API_FIXTURE_FAILED: {capability_id} 返回 HTTP {status_code!r}",
            )
        if isinstance(payload_json, Mapping) and (
            payload_json.get("success") is False or payload_json.get("ok") is False
        ):
            message = payload_json.get("message") or payload_json.get("msg") or "接口返回失败"
            return finish(
                "blocked",
                f"API_FIXTURE_FAILED: {capability_id} {message}",
            )
        stats.created_objects += 1
        identifier = _extract_created_identifier(payload_json, object_key)
        alias = str(fixture.get("alias") or f"fixture{index}")
        variables[alias] = {
            "id": identifier,
            "key": object_key,
            "response": payload_json,
        }

    # 2. Browser actions in the visible TaskSpace.
    if browser_actions:
        case_dir.mkdir(parents=True, exist_ok=True)
        screenshot_dir.mkdir(parents=True, exist_ok=True)
        for step, raw_action in enumerate(browser_actions, 1):
            remaining_ms = int((case_deadline - time.monotonic()) * 1000)
            if remaining_ms <= 0:
                return finish("failed", f"CASE_TIMEOUT: 超过 {timeout_seconds}s")
            kind = _canonical_action_type(raw_action.get("type") or raw_action.get("action"))
            screenshot_path = (
                screenshot_dir / f"{case_id}-{step:02d}.png"
                if kind == "screenshot"
                else None
            )
            if screenshot_path is not None:
                screenshot_path.parent.mkdir(parents=True, exist_ok=True)
                screenshot_path.unlink(missing_ok=True)
            try:
                normalized = normalize_browser_action(
                    raw_action,
                    environment=environment,
                    variables=variables,
                    timeout_ms=remaining_ms,
                    screenshot_path=screenshot_path,
                )
            except TemplateResolutionError as exc:
                logs["browser"].append({"step": step, "error": str(exc)})
                return finish("blocked", str(exc))
            except PlanValidationError as exc:
                logs["browser"].append(
                    {"step": step, "error": f"ACTION_INVALID: {exc}"}
                )
                return finish("failed", f"ACTION_INVALID: {exc}")
            if isinstance(normalized.get("timeout"), int):
                normalized["timeout"] = min(normalized["timeout"], remaining_ms)
            if isinstance(normalized.get("ms"), int):
                normalized["ms"] = min(normalized["ms"], remaining_ms)
            context = BrowserActionContext(
                session=session,
                run_id=run_id,
                case_id=case_id,
                step=step,
                timeout_ms=remaining_ms,
                evidence_dir=case_dir,
                screenshot_path=screenshot_path,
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
            entry: dict[str, Any] = {"step": step, "action": log_action}
            if kind in {"assertText", "assertSelector"}:
                stats.read_only_assertions += 1
            try:
                response = adapter.execute(normalized, context)
            except BrowserUnavailableError:
                logs["browser"].append({**entry, "error": "BROWSER_UNAVAILABLE"})
                _flush_case_logs(case_dir, logs, environment, secret_pool)
                raise
            except BrowserActionError as exc:
                logs["browser"].append({**entry, "error": str(exc)})
                return finish("failed", f"BROWSER_ACTION_FAILED: {exc}")
            if not isinstance(response, dict):
                logs["browser"].append({**entry, "error": "invalid adapter response"})
                return finish("failed", "BROWSER_ACTION_FAILED: 适配器返回非对象")
            output_text = response.pop("_output", None)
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
                    return finish(
                        "failed",
                        str(response.get("error") or "SCREENSHOT_MISSING: 截图未生成文件"),
                    )
                stats.screenshots += 1
            elif kind == "snapshot":
                snapshot_text = str(
                    response.get("snapshot") or response.get("text") or ""
                )
                snapshot_dir = case_dir / "snapshots"
                snapshot_dir.mkdir(parents=True, exist_ok=True)
                write_text(
                    snapshot_dir / f"{case_id}-{step:02d}.txt",
                    redact_text(environment, snapshot_text, secret_pool),
                )
                if response.get("ok") is False:
                    return finish(
                        "failed",
                        str(response.get("error") or "SNAPSHOT_FAILED"),
                    )
            elif kind in {"assertText", "assertSelector"}:
                ok, message = _verify_browser_assertion(kind, normalized, response)
                if not ok:
                    return finish("failed", f"{kind}: {message}")
                effective_assertions += 1
            elif response.get("ok") is False:
                return finish(
                    "failed",
                    f"{kind}: {response.get('error') or '动作执行失败'}",
                )
        if browser_actions:
            logs["browser"].append({"browser": "completed", "steps": len(browser_actions)})

    # 3. API read-only assertions.
    for index, assertion in enumerate(api_assertions, 1):
        remaining_seconds = case_deadline - time.monotonic()
        if remaining_seconds <= 0:
            return finish("failed", f"CASE_TIMEOUT: 超过 {timeout_seconds}s")
        method = "GET"
        path = str(assertion.get("path") or "")
        capability_id = f"{method} {path}"
        if capability_id in capability_set.blocked_ids:
            return finish(
                "failed",
                f"API_ASSERTION_BLOCKED: {capability_id}",
            )
        if capability_id in capability_set.index:
            return finish(
                "failed",
                f"API_ASSERTION_MUTATING: {capability_id} 是已准入写接口，不能作为断言",
            )
        try:
            query = (
                resolve_templates(assertion.get("query"), variables)
                if "query" in assertion
                else None
            )
        except TemplateResolutionError as exc:
            return finish("failed", str(exc))
        try:
            token, headers = ensure_auth()
        except Exception as exc:
            note = redact_text(environment, str(exc), secret_pool)
            if not note.startswith("API_MENU_CONTEXT_MISSING"):
                note = f"UI_LOGIN_FAILED: {note}"
            return finish(
                "blocked",
                note,
            )
        stats.read_only_assertions += 1
        try:
            response = api_request_fn(
                environment,
                token,
                method=method,
                path=path,
                body=None,
                query=dict(query) if query else None,
                headers=headers,
                timeout=max(
                    1,
                    min(request_timeout_seconds, int(remaining_seconds)),
                ),
            )
        except Exception as exc:
            logs["api"].append(
                {"stage": "assertion", "index": index, "method": method, "path": path, "error": str(exc)}
            )
            return finish(
                "failed",
                redact_text(environment, f"API_ASSERTION_ERROR: {exc}", secret_pool),
            )
        logs["api"].append(
            {
                "stage": "assertion",
                "index": index,
                "method": method,
                "path": path,
                "query": query,
                "status": response.get("status") if isinstance(response, Mapping) else None,
                "response": response.get("json") if isinstance(response, Mapping) else response,
            }
        )
        ok, message = evaluate_api_assertion(
            response if isinstance(response, Mapping) else {},
            assertion,
        )
        if not ok:
            return finish("failed", message)
        effective_assertions += 1

    # 4. Read-only database assertions.
    for index, assertion in enumerate(db_assertions, 1):
        if case_deadline - time.monotonic() <= 0:
            return finish("failed", f"CASE_TIMEOUT: 超过 {timeout_seconds}s")
        try:
            safe_sql = validate_readonly_sql(str(assertion.get("sql") or ""))
        except TcEnvironmentError as exc:
            return finish("failed", f"DB_ASSERTION_INVALID: {exc}")
        stats.read_only_assertions += 1
        try:
            rows = db_query_runner(environment, safe_sql)
        except Exception as exc:
            logs["db"].append(
                {"index": index, "sql": safe_sql, "error": str(exc)}
            )
            return finish(
                "blocked",
                redact_text(environment, f"DB_ASSERTION_ERROR: {exc}", secret_pool),
            )
        row_list = [
            dict(row) if isinstance(row, Mapping) else {"value": row}
            for row in (rows or [])
        ]
        logs["db"].append(
            {
                "index": index,
                "sql": safe_sql,
                "rowCount": len(row_list),
                "rows": row_list[:20],
            }
        )
        ok, message = evaluate_db_assertion(row_list, assertion)
        if not ok:
            return finish("failed", message)
        effective_assertions += 1

    if effective_assertions == 0:
        return finish(
            "blocked",
            "NO_EFFECTIVE_ASSERTION: 用例未形成任何有效断言",
        )
    return finish("passed")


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
                )
            )
        status_counts["not_run"] += len(cases) - len(case_results)
    if len(results) > len(cases):
        results = results[: len(cases)]
        for status in status_counts:
            status_counts[status] = sum(
                1 for item in results if item.get("status") == status
            )
    return {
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
        "cases": results,
    }


def execute_tc_plan(
    run_dir: Path,
    manifest: Mapping[str, Any],
    plan: Mapping[str, Any],
    capabilities: Mapping[str, Any],
    environment: TcEnvironment,
    *,
    browser_command: Sequence[str] | None = None,
    browser_profile_id: str | None = None,
    timeout_seconds: int = 120,
    browser_adapter: BrowserCommandAdapter | None = None,
    ui_login_fn: Callable[[TcEnvironment], str] | None = None,
    api_request_fn: Callable[..., dict[str, Any]] | None = None,
    db_query_runner: Callable[..., Any] | None = None,
    request_timeout_seconds: int = 30,
    extra_secrets: Sequence[str] = (),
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
        write_json(run_dir / "tc-result.json", wrapper)
        return wrapper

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
    doc_id_by_path: dict[str, str] = {}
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

    def partial_data() -> dict[str, Any]:
        return build_tc_data(
            documents=documents,
            cases=cases,
            case_results=case_results,
            session=session,
            object_prefix=object_prefix,
            evidence_path=evidence_rel,
            allowed_count=capability_set.allowed_count,
            created_objects=created_objects,
            screenshots=screenshots,
            browser_logs=browser_logs,
            read_only_assertions=read_only_assertions,
            environment=environment,
            extra_secrets=secret_pool,
        )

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

    adapter = browser_adapter or EgoBrowserCommandAdapter(
        browser_command,
        profile_id=browser_profile_id,
    )
    try:
        adapter.probe()
    except BrowserUnavailableError as exc:
        return write_result("BLOCKED", message=str(exc), data=partial_data())

    session_state: dict[str, str] = {
        "token": "",
        "menu_url": "",
        "menu_token": "",
        "menu_error": "",
    }

    def ensure_token() -> str:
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
        if not menu_url or not menu_token:
            reason = session_state["menu_error"] or "MENU_CONTEXT_NOT_FOUND"
            raise TcEnvironmentError(f"API_MENU_CONTEXT_MISSING: {reason}")
        return token, {"X-Menu-Url": menu_url, "X-Menu-Token": menu_token}

    evidence_root.mkdir(parents=True, exist_ok=True)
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
        for case in cases:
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
                    doc_id=doc_id,
                    timeout_seconds=timeout_seconds,
                    secret_pool=secret_pool,
                    request_timeout_seconds=request_timeout_seconds,
                    stats=active_stats,
                )
            except Exception:
                created_objects += active_stats.created_objects
                raise
            case_results.append(result)
            created_objects += stats.created_objects
            screenshots += stats.screenshots
            browser_logs += stats.browser_logs
            read_only_assertions += stats.read_only_assertions
            completed += 1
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
            try:
                adapter.finish_session(session=session, profile_id=profile_id)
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

    data = partial_data()
    return write_result(
        "COMPLETED",
        message="; ".join(cleanup_warnings),
        completed=len(case_results),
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
    timeout_seconds: int = 120,
    profile: str = "v1_test",
    test_db_config: Path | None = None,
    extra_secrets: Sequence[str] = (),
) -> dict[str, Any]:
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
        write_json(run_dir / "tc-result.json", result)
        return result

    if str(tc_state.get("status") or "").strip().upper() != "PENDING":
        return blocked(
            "TC_PLAN_INVALID：execution.tc.status 必须为 PENDING，"
            f"当前为 {str(tc_state.get('status') or 'missing')}。"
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
        extra_secrets=extra_secrets,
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
    run_parser.add_argument("--timeout", type=int, default=120, help="per action timeout seconds")
    run_parser.add_argument("--profile", default="v1_test", help="sekeuitest config profile")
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
            profile=args.profile,
            test_db_config=Path(args.test_db_config) if args.test_db_config else None,
        )
    except (TcPlanError, TcEnvironmentError, OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(
            f"TC {result['status']} progress={result['progress']['completed']}/"
            f"{result['progress']['total']}"
        )
    return 0 if result["status"] in {"COMPLETED", "PARTIAL", "SKIPPED_BY_USER"} else 1


if __name__ == "__main__":
    raise SystemExit(main())

