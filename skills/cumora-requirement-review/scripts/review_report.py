#!/usr/bin/env python3
"""v6 report data validation and deterministic HTML/Markdown rendering."""

from __future__ import annotations

import json
import math
import re
import zipfile
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from review_common import (
    CODE_DIMENSIONS,
    DECISION_VALUES,
    DOC_DIMENSIONS,
    DOC_STAGE_VALUES,
    PERSPECTIVES,
    PROMPT_OPENING_DECISION,
    PROMPT_OPENING_FIX,
    ROLES,
    SCOPE_NOTE,
    SEVERITIES,
    SEVERITY_ORDER,
    STAGE_ORDER,
    STAGES,
    TEMPLATE_DIR,
    ReviewError,
    canonical_hash,
    get_timezone,
    read_json,
    resolve_snapshot_relative_path,
)
from review_stage4 import parse_stage4_documents, validate_compiled_plan


SEVERITY_NAMES = {"P0": "严重", "P1": "较高", "P2": "一般", "P3": "建议"}
SEVERITY_RANK = SEVERITY_ORDER
AREA_LABEL = {"doc": "文档质量", "code": "代码质量"}
FIXED_TOP_KEYS = {
    "meta",
    "documents",
    "sourceDocuments",
    "issues",
    "execution",
    "utData",
    "tcData",
}
OPTIONAL_TOP_KEYS = {"timings"}
TIMING_KEYS = ("totalSeconds", "issuesSeconds", "utSeconds", "tcSeconds")
FIXED_META_KEYS = {
    "requirementKey",
    "requirements",
    "requirementOwners",
    "requirementCode",
    "scopeGroups",
    "reviewTime",
    "timezone",
    "commits",
    "files",
    "repos",
    "sourceDocs",
    "scopeNote",
    "reportTag",
    "footerNote",
}
DOC_ISSUE_KEYS = {
    "id",
    "area",
    "severity",
    "needsDecision",
    "requirements",
    "title",
    "description",
    "impact",
    "recommendation",
    "fixPlan",
    "acceptance",
    "recorder",
    "dimensions",
    "evidence",
    "stage",
    "evidenceLevel",
    "relatedPerspectives",
}
CODE_ISSUE_KEYS = {
    "id",
    "area",
    "severity",
    "needsDecision",
    "requirements",
    "title",
    "description",
    "impact",
    "recommendation",
    "fixPlan",
    "acceptance",
    "recorder",
    "dimensions",
    "evidence",
    "perspective",
    "repo",
    "relatedPerspectives",
}
FORBIDDEN_ISSUE_KEYS = {
    "owner",
    "owners",
    "status",
    "review",
    "lifecycle",
    "confidence",
    "fingerprint",
    "ac_ids",
    "conclusion",
    "decision",
    "verdict",
    "prompt",
    "aiPrompt",
}
SENSITIVE_PATTERNS = [
    re.compile(
        r"(?i)[\"']?\b(?:password|passwd|pwd|secret|api[_-]?key|"
        r"access[_-]?token|refresh[_-]?token|token|cookie|authorization)\b[\"']?"
        r"\s*[:=]\s*[\"']?[A-Za-z0-9._\-+/=]{8,}"
    ),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-+/=]{12,}"),
    re.compile(
        r"(?i)\b(?:mysql|postgresql|postgres|mongodb|redis|amqp|jdbc:[a-z]+)://[^\s\"']+"
    ),
    re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
]
SENSITIVE_KEY_PATTERN = re.compile(
    r"(?i)(?:^|[._-])(?:password|passwd|pwd|secret|token|access[_-]?token|"
    r"refresh[_-]?token|api[_-]?key|cookie|authorization|phone)(?:$|[._-])"
)
EVIDENCE_CODE_REF_RE = re.compile(
    r"^([^@\s]+)@([0-9a-fA-F]{7,40}):(.+):(\d+)(?:-(\d+))?$"
)

V6_EXECUTION_STATES = {
    "COMPLETED",
    "PARTIAL",
    "FAILED",
    "BLOCKED",
    "SKIPPED_BY_USER",
}
V6_TC_STATUSES = {"passed", "failed", "blocked", "not_run"}
V6_EXTENSION_KEYS = {
    "requested",
    "requestSource",
    "status",
    "message",
    "progress",
    "evidence",
    "moduleOutcomes",
}

EVIDENCE_DOC_LINE_RE = re.compile(r"^(?P<path>.+?):(?P<start>\d+)(?:-(?P<end>\d+))?$")
EVIDENCE_TEXT_EXTENSIONS = {".md", ".txt", ".rst", ".csv"}
EVIDENCE_BINARY_SOURCE_EXTENSIONS = {".docx", ".pdf"}
UT_FAILURE_CATEGORIES = {
    "MISSING_TOOL",
    "MISSING_DEPENDENCY",
    "COMPILE_FAILED",
    "TIMED_OUT",
    "COMMAND_FAILED",
    "COVERAGE_REPORT_MISSING",
    "COVERAGE_REPORT_INVALID",
}
V6_TC_CASE_KEYS = {
    "id",
    "documentPath",
    "priority",
    "title",
    "requirements",
    "data",
    "status",
    "duration",
    "evidence",
    "screenshots",
    "note",
    "createdObjects",
    "reusedObjects",
    "repairAttempts",
    "attempts",
    "dbFallbackUsed",
    "dbFallbackReasons",
    "blockerChain",
}

TC_SCREENSHOT_REL_PATTERN = re.compile(r"^TC-evidence/[^/\\]+/[^/\\]+\.png$")


def _tc_screenshot_label_text(case: dict[str, Any]) -> str:
    shots = case.get("screenshots")
    if isinstance(shots, list):
        count = len(shots)
    else:
        match = re.search(r"(\d+)\s*张截图", str(case.get("evidence") or ""))
        count = int(match.group(1)) if match else 0
    return f"{count} 张截图" if count > 0 else "无截图"


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _js_pct(part: int, total: int) -> str:
    if not total:
        return "0%"
    return f"{int(math.floor(part / total * 100 + 0.5))}%"


def _is_rate(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and 0 <= float(value) <= 100
    )


def _validate_rate(
    errors: list[str],
    path: str,
    value: Any,
    covered: Any,
    total: Any,
    *,
    allow_null_when_empty: bool = True,
) -> None:
    if not _is_int(covered) or covered < 0:
        errors.append(f"{path}: covered count must be a non-negative integer")
        return
    if not _is_int(total) or total < 0:
        errors.append(f"{path}: total count must be a non-negative integer")
        return
    if covered > total:
        errors.append(f"{path}: covered count cannot exceed total")
    if total == 0:
        if allow_null_when_empty and value is not None:
            errors.append(f"{path}: rate must be null when total is 0")
        elif not allow_null_when_empty and not _is_rate(value):
            errors.append(f"{path}: rate must be 0-100 when total is 0")
        return
    if not _is_rate(value):
        errors.append(f"{path}: rate must be a number between 0 and 100")
        return
    expected = covered / total * 100
    if abs(float(value) - expected) > 0.051:
        errors.append(
            f"{path}: rate {value} does not match {covered}/{total} ({expected:.3f})"
        )


def _duration_seconds(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{2})", value.strip())
    if not match:
        return None
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2))
    seconds = int(match.group(3))
    if minutes >= 60 or seconds >= 60:
        return None
    return hours * 3600 + minutes * 60 + seconds


def _round_half_up_seconds(value: float) -> int:
    return max(0, int(math.floor(float(value) + 0.5)))


def _tc_case_duration_seconds(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)s", text)
    if match:
        return float(match.group(1))
    seconds = _duration_seconds(text)
    return float(seconds) if seconds is not None else None


def _parse_moment(value: Any, timezone_name: str) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=get_timezone(timezone_name))
    return moment


def _ut_timing_seconds(execution: dict[str, Any], ut_data: Any) -> int | None:
    if isinstance(ut_data, dict):
        aggregate = ut_data.get("aggregate")
        if isinstance(aggregate, dict):
            seconds = _duration_seconds(aggregate.get("duration"))
            if seconds is not None:
                return seconds
    ut_execution = execution.get("ut") if isinstance(execution, dict) else None
    outcomes = (
        ut_execution.get("moduleOutcomes")
        if isinstance(ut_execution, dict)
        else None
    )
    if not isinstance(outcomes, list) or not outcomes:
        return None
    total = 0
    has_tests = False
    for item in outcomes:
        if not isinstance(item, dict):
            continue
        tests = item.get("tests") if isinstance(item.get("tests"), dict) else None
        if not tests:
            continue
        seconds = _duration_seconds(tests.get("duration"))
        if seconds is None:
            return None
        has_tests = True
        total += seconds
    return total if has_tests else None


def _tc_timing_seconds(tc_data: Any) -> int | None:
    if not isinstance(tc_data, dict):
        return None
    cases = tc_data.get("cases")
    if not isinstance(cases, list) or not cases:
        return None
    total = 0.0
    has_duration = False
    for case in cases:
        if not isinstance(case, dict):
            continue
        seconds = _tc_case_duration_seconds(case.get("duration"))
        if seconds is None:
            continue
        has_duration = True
        total += seconds
    return _round_half_up_seconds(total) if has_duration else None


def _build_report_timings(
    manifest: dict[str, Any],
    execution: dict[str, Any],
    ut_data: Any,
    tc_data: Any,
    *,
    timezone_name: str,
    review_time: str,
    merged_issues_mtime: float | None,
    review_finished_at: str | None,
) -> dict[str, int | None]:
    created = _parse_moment(
        manifest.get("created_at") if isinstance(manifest, dict) else None,
        timezone_name,
    )
    finished = _parse_moment(review_finished_at, timezone_name)
    if finished is None:
        try:
            finished = datetime.strptime(review_time, "%Y-%m-%d %H:%M").replace(
                tzinfo=get_timezone(timezone_name)
            )
        except (TypeError, ValueError):
            finished = None
    total_seconds = None
    if created is not None and finished is not None:
        total_seconds = _round_half_up_seconds((finished - created).total_seconds())
    issues_seconds = None
    if created is not None and merged_issues_mtime is not None:
        try:
            merged_at = datetime.fromtimestamp(
                float(merged_issues_mtime), tz=timezone.utc
            )
        except (OverflowError, OSError, TypeError, ValueError):
            merged_at = None
        if merged_at is not None:
            issues_seconds = _round_half_up_seconds(
                (merged_at - created).total_seconds()
            )
    return {
        "totalSeconds": total_seconds,
        "issuesSeconds": issues_seconds,
        "utSeconds": _ut_timing_seconds(execution, ut_data),
        "tcSeconds": _tc_timing_seconds(tc_data),
    }


def _timing_seconds(data: dict[str, Any], key: str) -> int | None:
    timings = data.get("timings")
    if not isinstance(timings, dict):
        return None
    value = timings.get(key)
    if _is_int(value) and value >= 0:
        return value
    return None


def _chinese_duration_text(seconds: int | None) -> str:
    if seconds is None:
        return "—"
    total = max(0, int(seconds))
    if total < 60:
        return f"{total} 秒"
    if total < 3600:
        return f"{total // 60} 分 {total % 60} 秒"
    return f"{total // 3600} 小时 {(total % 3600) // 60} 分钟"


def _duration_suffix_text(seconds: int | None) -> str:
    if seconds is None:
        return ""
    return f"耗时：{_chinese_duration_text(seconds)}"


def _sort_requirements(values: Any) -> list[str]:
    if not isinstance(values, (list, tuple, set)):
        return []
    result: set[str] = set()
    for value in values:
        token = str(value).strip().lstrip("#")
        if token.isdigit():
            result.add(str(int(token)))
    return sorted(result, key=int)


def _sort_issues(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        issues,
        key=lambda item: (
            SEVERITY_RANK.get(str(item.get("severity") or ""), 99),
            0 if item.get("needsDecision") is True else 1,
            str(item.get("id") or ""),
        ),
    )


def _derive_scope_groups(documents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = []
    by_end: dict[str, dict[str, Any]] = {}
    for doc in documents:
        raw_path = str(doc.get("path") or "").replace("\\", "/")
        parts = [part for part in raw_path.split("/") if part]
        if len(parts) >= 4 and parts[0] == "docs":
            end_name = parts[1]
            module_name = parts[2]
        else:
            end_name = "未识别端"
            module_name = "未识别模块"
        group = by_end.get(end_name)
        if group is None:
            group = {"end": end_name, "modules": []}
            by_end[end_name] = group
            groups.append(group)
        if module_name and module_name not in group["modules"]:
            group["modules"].append(module_name)
    return groups


def compute_ut_scope_key(
    requirement_key_value: str,
    documents: list[dict[str, Any]],
    module_names: list[str],
) -> str:
    paths = sorted(
        {
            str(doc.get("path") or "").replace("\\", "/")
            for doc in documents
            if isinstance(doc, dict) and str(doc.get("path") or "").strip()
        }
    )
    return canonical_hash(
        {
            "requirementKey": requirement_key_value,
            "scopeGroups": _derive_scope_groups([{"path": path} for path in paths]),
            "modules": sorted(
                {
                    str(name).strip()
                    for name in module_names
                    if str(name).strip()
                }
            ),
        }
    )


def _scope_bucket(scope_groups: list[dict[str, Any]]) -> tuple[str, str]:
    ends: list[str] = []
    modules: list[str] = []
    for group in scope_groups:
        end_name = str(group.get("end") or "")
        if end_name and end_name not in ends:
            ends.append(end_name)
        for module in group.get("modules") or []:
            if module and module not in modules:
                modules.append(module)
    if len(ends) == 1 and len(modules) == 1:
        return ends[0], modules[0]
    if len(ends) == 1:
        return ends[0], "跨模块"
    if len(modules) == 1:
        return "跨端", modules[0]
    return "跨端", "跨模块"


def source_stage_issues(issues: list[dict[str, Any]], stage: str) -> list[dict[str, Any]]:
    return [
        issue
        for issue in issues
        if issue.get("area") == "doc" and issue.get("stage") == stage
    ]


def highest_severity(issues: list[dict[str, Any]]) -> str | None:
    if not issues:
        return None
    return min(issues, key=lambda item: SEVERITY_RANK.get(str(item.get("severity")), 99))[
        "severity"
    ]


def requirement_title(requirement: str, docs_index: dict[str, Any] | None) -> str:
    if not docs_index:
        return f"需求 {requirement}"
    hints = docs_index.get("title_hints")
    if isinstance(hints, dict):
        value = str(hints.get(requirement) or "").strip()
        if value:
            return value
    for doc in docs_index.get("documents") or []:
        if doc.get("stage") != STAGES[0]:
            continue
        reqs = [str(item) for item in (doc.get("requirements") or [])]
        if reqs == [requirement]:
            hint = str(doc.get("title_hint") or "").strip()
            if hint:
                return hint
    return f"需求 {requirement}"


def compute_requirement_stats(
    change_set: dict[str, Any],
    requirements: list[str],
    repo_order: list[str],
) -> tuple[dict[str, str], dict[str, dict[str, Any]], int, int]:
    commits = change_set.get("commits") or []
    ordered = sorted(
        (item for item in commits if isinstance(item, dict)),
        key=lambda item: (
            int(item.get("timestamp") or 0),
            str(item.get("sha") or ""),
            str(item.get("repo") or ""),
        ),
    )
    deduped: dict[str, dict[str, Any]] = {}
    for commit in ordered:
        sha = str(commit.get("sha") or "")
        if not sha:
            continue
        if sha not in deduped:
            deduped[sha] = {
                "sha": sha,
                "repo": str(commit.get("repo") or ""),
                "author": str(commit.get("author") or "").strip() or "未指定",
                "requirements": set(_sort_requirements(commit.get("requirements") or [])),
                "files": set(str(path) for path in (commit.get("files") or []) if str(path)),
                "timestamp": int(commit.get("timestamp") or 0),
            }
        else:
            deduped[sha]["requirements"].update(
                _sort_requirements(commit.get("requirements") or [])
            )
            deduped[sha]["files"].update(
                str(path) for path in (commit.get("files") or []) if str(path)
            )
    unique_commits = list(deduped.values())
    total_files: set[tuple[str, str]] = set()
    for commit in unique_commits:
        for path in commit["files"]:
            total_files.add((commit["repo"], path))

    owners: dict[str, str] = {}
    code_stats: dict[str, dict[str, Any]] = {}
    for requirement in requirements:
        req_commits = [
            commit for commit in unique_commits if requirement in commit["requirements"]
        ]
        committers: list[str] = []
        repos_present: set[str] = set()
        files: set[tuple[str, str]] = set()
        for commit in req_commits:
            author = commit["author"]
            if author and author != "未指定" and author not in committers:
                committers.append(author)
            if commit["repo"]:
                repos_present.add(commit["repo"])
            for path in commit["files"]:
                files.add((commit["repo"], path))
        ordered_repos = [name for name in repo_order if name in repos_present]
        ordered_repos.extend(sorted(repos_present - set(ordered_repos)))
        owners[requirement] = " / ".join(committers) if committers else "未指定"
        code_stats[requirement] = {
            "commits": len(req_commits),
            "files": len(files),
            "committers": committers,
            "repos": ordered_repos,
        }
    return owners, code_stats, len(unique_commits), len(total_files)


def _normalize_issue_for_build(issue: dict[str, Any], counter: dict[str, int]) -> dict[str, Any]:
    item = dict(issue)
    area = str(item.get("area") or "")
    if area in {"doc", "code"} and not _is_nonempty_str(item.get("id")):
        counter[area] += 1
        prefix = "DOC" if area == "doc" else "CODE"
        item["id"] = f"{prefix}-{counter[area]:02d}"
    if "requirements" in item:
        item["requirements"] = _sort_requirements(item.get("requirements") or [])
    if area == "code":
        item.setdefault("relatedPerspectives", [])
    if item.get("acceptance") == None:
        item["acceptance"] = []
    return item


def _normalize_execution_for_report(
    source: dict[str, Any] | None,
    *,
    ut_data: dict[str, Any] | None,
    tc_data: dict[str, Any] | None,
) -> dict[str, Any]:
    source = source if isinstance(source, dict) else {}
    result: dict[str, Any] = {}
    for kind, data_value in (("ut", ut_data), ("tc", tc_data)):
        raw = source.get(kind)
        raw = raw if isinstance(raw, dict) else {}
        requested = raw.get("requested")
        if not isinstance(requested, bool):
            requested = True
        request_source = str(raw.get("requestSource") or ("default" if requested else "unspecified"))
        status = raw.get("status")
        message = raw.get("message")
        progress = raw.get("progress")
        if not requested:
            status = "SKIPPED_BY_USER"
            data_value = None
        elif data_value is not None and status in (None, "", "PENDING", "COMPLETED"):
            status = "COMPLETED"
        elif status not in V6_EXECUTION_STATES or status == "SKIPPED_BY_USER":
            status = "BLOCKED"
            if not _is_nonempty_str(message):
                message = "本次已请求执行，但未提供完整结果；不生成指标或空图。"
        extension: dict[str, Any] = {
            "requested": requested,
            "requestSource": request_source,
            "status": status,
        }
        if isinstance(message, str) and message.strip():
            extension["message"] = message.strip()
        if isinstance(progress, dict) and _is_int(progress.get("completed")) and _is_int(
            progress.get("total")
        ):
            extension["progress"] = {
                "completed": int(progress["completed"]),
                "total": int(progress["total"]),
            }
        evidence = raw.get("evidence")
        if (
            status in {"PARTIAL", "FAILED", "BLOCKED"}
            and isinstance(evidence, dict)
            and _is_nonempty_str(evidence.get("summary"))
        ):
            normalized_evidence: dict[str, Any] = {
                "summary": str(evidence["summary"]).strip()[:800]
            }
            if _is_nonempty_str(evidence.get("evidencePath")):
                normalized_evidence["evidencePath"] = str(evidence["evidencePath"])
            extension["evidence"] = normalized_evidence
        module_outcomes = raw.get("moduleOutcomes")
        if kind == "ut" and status in {"PARTIAL", "FAILED"} and isinstance(module_outcomes, list):
            if module_outcomes:
                extension["moduleOutcomes"] = module_outcomes
        result[kind] = extension
    return result


def build_report_data(
    manifest: dict[str, Any],
    change_set: dict[str, Any],
    docs_index: dict[str, Any],
    raw_issues: list[dict[str, Any]],
    timezone_name: str,
    review_time: str,
    report_tag: str | None = None,
    footer_note: str | None = None,
    execution: dict[str, Any] | None = None,
    ut_data: dict[str, Any] | None = None,
    tc_data: dict[str, Any] | None = None,
    merged_issues_mtime: float | None = None,
    review_finished_at: str | None = None,
) -> dict[str, Any]:
    requirements = [str(item) for item in manifest_requirements_local(manifest)]
    counter = {"doc": 0, "code": 0}
    issues = [_normalize_issue_for_build(item, counter) for item in raw_issues if isinstance(item, dict)]
    issues = _sort_issues(issues)

    documents = []
    for doc in docs_index.get("documents") or []:
        documents.append(
            {
                "stage": doc["stage"],
                "name": doc["name"],
                "path": doc["path"],
                "requirements": _sort_requirements(doc.get("requirements") or []),
            }
        )
    documents.sort(key=lambda item: (STAGE_ORDER.get(item["stage"], 99), item["path"]))

    source_documents = []
    for doc in docs_index.get("source_documents") or []:
        source_documents.append(
            {
                "name": doc["name"],
                "path": doc["path"],
                "requirements": _sort_requirements(doc.get("requirements") or []),
            }
        )
    source_documents.sort(key=lambda item: item["path"])

    repo_order = [
        str(item.get("name"))
        for item in (manifest.get("repos") or [])
        if isinstance(item, dict) and item.get("name")
    ]
    owners, code_stats, total_commits, total_files = compute_requirement_stats(
        change_set, requirements, repo_order
    )
    changed_repos = {str(item.get("repo")) for item in change_set.get("commits") or [] if item.get("repo")}

    repo_rows = []
    configured_seen: set[str] = set()
    for repo in manifest.get("repos") or []:
        if not isinstance(repo, dict):
            continue
        name = str(repo.get("name") or "")
        if not name:
            continue
        configured_seen.add(name)
        repo_rows.append(
            {
                "name": name,
                "sha": str(repo.get("snapshot_sha") or "")[:7],
                "changed": name in changed_repos,
            }
        )
    for name in sorted(changed_repos - configured_seen):
        repo_rows.append({"name": name, "sha": "", "changed": True})

    scope_groups = _derive_scope_groups(documents)
    meta: dict[str, Any] = {
        "requirementKey": "-".join(requirements),
        "requirements": [
            {"id": requirement, "title": requirement_title(requirement, docs_index)}
            for requirement in requirements
        ],
        "requirementOwners": owners,
        "requirementCode": code_stats,
        "scopeGroups": scope_groups,
        "reviewTime": review_time,
        "timezone": timezone_name,
        "commits": total_commits,
        "files": total_files,
        "repos": repo_rows,
        "sourceDocs": [doc["name"] for doc in source_documents],
        "scopeNote": SCOPE_NOTE,
    }
    if report_tag:
        meta["reportTag"] = report_tag
    if footer_note:
        meta["footerNote"] = footer_note
    execution_source = execution if isinstance(execution, dict) else manifest.get("execution")
    normalized_execution = _normalize_execution_for_report(
        execution_source if isinstance(execution_source, dict) else None,
        ut_data=ut_data,
        tc_data=tc_data,
    )
    if normalized_execution["ut"]["status"] != "COMPLETED":
        ut_data = None
    if normalized_execution["tc"]["status"] != "COMPLETED":
        tc_data = None
    timings = _build_report_timings(
        manifest,
        normalized_execution,
        ut_data,
        tc_data,
        timezone_name=timezone_name,
        review_time=review_time,
        merged_issues_mtime=merged_issues_mtime,
        review_finished_at=review_finished_at,
    )
    return {
        "meta": meta,
        "documents": documents,
        "sourceDocuments": source_documents,
        "issues": issues,
        "execution": normalized_execution,
        "utData": ut_data,
        "tcData": tc_data,
        "timings": timings,
    }


def manifest_requirements_local(manifest: dict[str, Any]) -> list[str]:
    scope = manifest.get("scope") or {}
    values = scope.get("requirements") or manifest.get("requirements") or []
    return _sort_requirements(values)


def _check_relative_path(value: str) -> bool:
    if not value or value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        return False
    parts = Path(value.replace("\\", "/")).parts
    return ".." not in parts


def _check_evidence_path(value: Any, kind: str) -> bool:
    if not _is_nonempty_str(value) or not _check_relative_path(str(value)):
        return False
    return bool(re.fullmatch(rf"\.data/evidence/{kind}/.+", str(value)))


def _scan_sensitive(value: Any, path: str, errors: list[str]) -> None:
    if isinstance(value, str):
        for pattern in SENSITIVE_PATTERNS:
            if pattern.search(value):
                errors.append(f"{path}: found potential credential or personal sensitive information")
                break
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _scan_sensitive(item, f"{path}[{index}]", errors)
    elif isinstance(value, dict):
        for key, item in value.items():
            child_path = f"{path}.{key}"
            if (
                SENSITIVE_KEY_PATTERN.search(str(key))
                and item not in (None, "", [], {})
            ):
                errors.append(
                    f"{child_path}: sensitive field names are not allowed in report data"
                )
            _scan_sensitive(item, child_path, errors)


def _normalize_quote_space(value: str) -> str:
    return " ".join(value.split())


def _normalize_quote_equivalence(value: str) -> str:
    text = value.replace("\\|", "|")
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.IGNORECASE)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    return " ".join(text.split())


def _strip_markdown_heading_marker(line: str) -> str:
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", line)
    return re.sub(r"\s+#+\s*$", "", text).strip()


def _parse_document_ref(ref: str) -> tuple[str, str, int | None, int | None]:
    path_part = ref
    fragment = ""
    if "#" in ref:
        path_part, fragment = ref.split("#", 1)
        fragment = fragment.strip()
    line_start: int | None = None
    line_end: int | None = None
    inline_lines: str | None = None
    match = EVIDENCE_DOC_LINE_RE.match(path_part)
    if match is not None:
        path_part = match.group("path")
        line_start = int(match.group("start"))
        line_end = int(match.group("end")) if match.group("end") else line_start
    frag_line_match = re.search(r":(\d+)(?:-(\d+))?$", fragment)
    if frag_line_match is not None:
        inline_lines = frag_line_match.group(0)
        frag_start = int(frag_line_match.group(1))
        frag_end = (
            int(frag_line_match.group(2))
            if frag_line_match.group(2)
            else frag_start
        )
        if line_start is None:
            line_start, line_end = frag_start, frag_end
        fragment = fragment[: -len(inline_lines)].rstrip()
    return path_part.strip(), fragment, line_start, line_end


def _extract_docx_lines_for_evidence(path: Path) -> list[str]:
    try:
        from xml.etree import ElementTree as ET
    except Exception:
        ET = None
    namespace = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    lines: list[str] = []
    try:
        with zipfile.ZipFile(path) as archive:
            xml_bytes = archive.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        body = root.find(f"{namespace}body")
        if body is None:
            return []
        for child in body.iterchildren():
            tag = str(child.tag)
            if tag == f"{namespace}p":
                text = "".join(node.text or "" for node in child.iter(f"{namespace}t")).strip()
                if text:
                    style_node = child.find(f"{namespace}pPr/{namespace}pStyle")
                    style_val = str(style_node.attrib.get(f"{namespace}val", "") or "") if style_node is not None else ""
                    heading = re.match(r"^(?:Heading|标题)\s*([1-6])$", style_val, re.I)
                    if heading is None and style_val.lower() in {f"{n}" for n in range(1, 7)} | {f"heading{n}" for n in range(1, 7)}:
                        level = style_val[-1]
                        text = "#" * int(level) + " " + text
                    lines.append(text)
            elif tag == f"{namespace}tbl":
                for row in child.iter(f"{namespace}tr"):
                    cells = []
                    for cell in row.findall(f"{namespace}tc"):
                        cell_text = " ".join(
                            "".join(n.text or "" for n in p.iter(f"{namespace}t")).strip()
                            for p in cell.findall(f"{namespace}p")
                        ).strip()
                        cells.append(cell_text)
                    if any(cells):
                        lines.append(" | ".join(cells))
        if any(line.strip() for line in lines):
            return lines
    except Exception:
        pass
    return _extract_docx_lines_via_python_docx(path)


def _extract_docx_lines_via_python_docx(path: Path) -> list[str]:
    from docx import Document  # type: ignore
    from docx.table import Table  # type: ignore
    from docx.text.paragraph import Paragraph  # type: ignore

    document = Document(str(path))
    lines: list[str] = []
    for child in document.element.body.iterchildren():
        tag = str(child.tag)
        if tag.endswith("}p"):
            paragraph = Paragraph(child, document)
            text = paragraph.text.strip()
            if text:
                style_name = str(getattr(getattr(paragraph, "style", None), "name", "") or "")
                heading = re.match(r"^(?:Heading|标题)\s*([1-6])$", style_name.strip(), re.I)
                if heading:
                    text = "#" * int(heading.group(1)) + " " + text
                lines.append(text)
        elif tag.endswith("}tbl"):
            table = Table(child, document)
            for row in table.rows:
                cells = [cell.text.replace("\n", " / ").strip() for cell in row.cells]
                if any(cells):
                    lines.append(" | ".join(cells))
    return lines


def _extract_pdf_lines_for_evidence(path: Path) -> list[str]:
    text = ""
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(str(path))
        text = "\n".join(page.extract_text() or "" for page in reader.pages).strip()
    except Exception:
        text = ""
    if not text:
        try:
            import fitz  # type: ignore

            with fitz.open(str(path)) as document:
                text = "\n".join(page.get_text() or "" for page in document).strip()
        except Exception as exc:
            raise ReviewError(f"PDF source text extraction failed: {exc}") from exc
    return [line for line in text.splitlines() if line.strip()]


def _source_text_from_run_index(
    run_dir: Path | None,
    normalized_path: str,
    snapshot_file: Path,
) -> list[str] | None:
    if run_dir is None:
        return None
    index_path = run_dir / "logs" / "source-text" / "index.json"
    if not index_path.is_file():
        return None
    try:
        index_data = read_json(index_path)
    except ReviewError:
        return None
    for item in index_data.get("items") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("source") or "").replace("\\", "/") != normalized_path:
            continue
        text_ref = str(item.get("text_ref") or "")
        if not text_ref or item.get("status") != "ok":
            return []
        candidate = (run_dir / text_ref).resolve()
        try:
            candidate.relative_to(run_dir.resolve())
        except ValueError:
            return []
        if not candidate.is_file():
            return []
        try:
            raw_text = candidate.read_text(encoding="utf-8")
        except OSError:
            return []
        body = raw_text.split("\n\n", 1)
        content = body[1] if len(body) == 2 and body[0].startswith("SOURCE:") else raw_text
        return [line for line in content.splitlines() if line.strip()]
    return None


def _read_document_evidence_lines(
    evidence_path: Path,
    *,
    normalized_path: str,
    run_dir: Path | None,
    evidence_prefix: str,
    errors: list[str],
) -> tuple[list[str], str] | None:
    suffix = evidence_path.suffix.lower()
    if suffix in EVIDENCE_BINARY_SOURCE_EXTENSIONS:
        from_index = _source_text_from_run_index(run_dir, normalized_path, evidence_path)
        if from_index is not None and from_index:
            return from_index, "extracted source text"
        try:
            lines = (
                _extract_docx_lines_for_evidence(evidence_path)
                if suffix == ".docx"
                else _extract_pdf_lines_for_evidence(evidence_path)
            )
        except Exception as exc:
            errors.append(
                f"{evidence_prefix}.ref: cannot extract text from {normalized_path} ({type(exc).__name__})"
            )
            return None
        if not lines:
            errors.append(
                f"{evidence_prefix}.ref: no extractable text in {normalized_path}; run source-text first"
            )
            return None
        return lines, "extracted source text"
    text = _read_snapshot_text(evidence_path, evidence_prefix, errors, label="document")
    if text is None:
        return None
    return text.splitlines(), "text"


def _select_document_evidence_region(
    lines: list[str],
    *,
    fragment: str,
    line_start: int | None,
    line_end: int | None,
) -> tuple[str, str | None, int, int]:
    total = len(lines)
    start_idx = 0
    end_idx = total
    if fragment:
        fragment_clean = fragment.strip()
        tc_id_match = re.search(r"\bTC-\d+\b", fragment_clean)
        heading_part = (
            fragment_clean[: tc_id_match.start()].strip(" ›-")
            if tc_id_match
            else fragment_clean
        )
        segments = [seg.strip() for seg in heading_part.split("›") if seg.strip()]
        current_range: tuple[int, int] = (0, total)
        matched_any = False
        for seg in segments:
            seg_norm = _normalize_quote_equivalence(
                re.sub(r"^\d+(?:\.\d+)*\.?\s*", "", seg)
            )
            found_range: tuple[int, int] | None = None
            for index in range(current_range[0], current_range[1]):
                raw_line = lines[index]
                heading_match = re.match(r"^\s{0,3}(#{1,6})\s+(.*)$", raw_line)
                if not heading_match:
                    continue
                level = len(heading_match.group(1))
                raw_title = heading_match.group(2).strip()
                title_norm = _normalize_quote_equivalence(
                    re.sub(r"^\d+(?:\.\d+)*\.?\s*", "", raw_title)
                )
                full_norm = _normalize_quote_equivalence(raw_title)
                raw_seg_norm = _normalize_quote_equivalence(seg)
                if (
                    title_norm == seg_norm
                    or full_norm == raw_seg_norm
                    or (len(seg_norm) >= 3 and seg_norm in title_norm)
                    or (len(raw_seg_norm) >= 3 and raw_seg_norm in full_norm)
                ):
                    seg_end = current_range[1]
                    for cursor in range(index + 1, current_range[1]):
                        next_heading = re.match(r"^\s{0,3}(#{1,6})\s", lines[cursor])
                        if next_heading and len(next_heading.group(1)) <= level:
                            seg_end = cursor
                            break
                    found_range = (index, seg_end)
                    break
            if found_range is None:
                break
            matched_any = True
            current_range = found_range
        if matched_any:
            start_idx, end_idx = current_range
            if tc_id_match:
                token = tc_id_match.group(0)
                for cursor in range(start_idx, end_idx):
                    if token in lines[cursor]:
                        start_idx, end_idx = cursor, min(total, cursor + 1)
                        break
        else:
            for index, raw_line in enumerate(lines):
                if fragment_clean in raw_line or _normalize_quote_equivalence(fragment_clean) in _normalize_quote_equivalence(raw_line):
                    start_idx, end_idx = index, total
                    break

    if line_start is not None and line_end is not None:
        if line_start < 1 or line_end < line_start or line_start > max(1, total):
            return "\n".join(lines), None, 1, total
        requested_start = max(1, line_start)
        requested_end = min(total, line_end)
        if fragment and not (start_idx + 1 <= requested_start <= max(start_idx + 1, end_idx)):
            window_start = max(1, requested_start - 3)
            window_end = min(total, requested_end + 3)
            return (
                "\n".join(lines[window_start - 1 : window_end]),
                None,
                window_start,
                window_end,
            )
        else:
            return (
                "\n".join(lines[requested_start - 1 : requested_end]),
                None,
                requested_start,
                requested_end,
            )
    if end_idx <= start_idx:
        return "", f"empty fragment #{fragment}", 1, total
    return "\n".join(lines[start_idx:end_idx]), None, start_idx + 1, end_idx


def _closest_quote_excerpt(selected: str, quote: str) -> str:
    lines = selected.splitlines()
    if not lines:
        return ""
    eq_lines = [_normalize_quote_equivalence(line) for line in lines]
    norm_q = _normalize_quote_equivalence(quote)
    for prefix_len in range(min(len(norm_q), 24), 3, -1):
        prefix = norm_q[:prefix_len]
        for index, line_eq in enumerate(eq_lines):
            pos = line_eq.find(prefix)
            if pos >= 0:
                snippet = " ".join(raw.strip() for raw in lines[index : index + 2] if raw.strip())
                return snippet[:180]
    norm_quote = _normalize_quote_equivalence(quote)
    probe = norm_quote if len(norm_quote) <= 30 else norm_quote[:15] + norm_quote[-10:]
    best_score = -1.0
    best_index = 0
    for index, raw_line in enumerate(lines):
        candidate = _normalize_quote_equivalence(raw_line)
        if not candidate:
            continue
        ratio = SequenceMatcher(None, probe, candidate[:120]).ratio()
        if ratio > best_score:
            best_score = ratio
            best_index = index
    snippet = " ".join(lines[max(0, best_index - 1) : best_index + 2]).strip()
    snippet = re.sub(r"\s+", " ", snippet)
    return snippet[:180]
def _read_snapshot_text(
    path: Path,
    evidence_prefix: str,
    errors: list[str],
    *,
    label: str,
) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        errors.append(
            f"{evidence_prefix}.ref: cannot read referenced {label} from snapshot "
            f"({type(exc).__name__})"
        )
        return None


def _validate_evidence_item(
    item: dict[str, Any],
    evidence_prefix: str,
    errors: list[str],
    *,
    manifest: dict[str, Any] | None,
    docs_index: dict[str, Any] | None,
    run_dir: Path | None = None,
    allowed_extra_doc_paths: set[str] | None = None,
) -> None:
    ref_value = item.get("ref")
    quote_value = item.get("quote")
    if not _is_nonempty_str(ref_value) or not _is_nonempty_str(quote_value):
        return
    ref = str(ref_value).strip()
    quote = str(quote_value).strip()

    code_match = EVIDENCE_CODE_REF_RE.fullmatch(ref)
    if code_match is not None:
        repo_name, ref_sha, rel_path, start_raw, end_raw = code_match.groups()
        start = int(start_raw)
        end = int(end_raw) if end_raw else start
        normalized_path = rel_path.replace("\\", "/")
        if not _check_relative_path(normalized_path):
            errors.append(
                f"{evidence_prefix}.ref: code evidence path must be a relative repository path"
            )
            return
        if start < 1 or end < start:
            errors.append(f"{evidence_prefix}.ref: invalid code line range")
            return
        if manifest is None:
            return
        repo = next(
            (
                candidate
                for candidate in manifest.get("repos") or []
                if isinstance(candidate, dict)
                and str(candidate.get("name") or "") == repo_name
            ),
            None,
        )
        if repo is None:
            errors.append(
                f"{evidence_prefix}.ref: repository {repo_name!r} is not in the run manifest"
            )
            return
        expected_sha = str(repo.get("snapshot_sha") or "").strip()
        if not expected_sha or not expected_sha.lower().startswith(ref_sha.lower()):
            errors.append(
                f"{evidence_prefix}.ref: snapshot SHA does not match repository {repo_name!r}"
            )
            return
        snapshot_raw = str(repo.get("snapshot_path") or "").strip()
        snapshot = Path(snapshot_raw).expanduser() if snapshot_raw else None
        if snapshot is None or not snapshot.is_dir():
            errors.append(
                f"{evidence_prefix}.ref: snapshot for repository {repo_name!r} is unavailable"
            )
            return
        try:
            evidence_path = resolve_snapshot_relative_path(
                snapshot,
                normalized_path,
                label="code evidence path",
            )
        except (ValueError, OSError) as exc:
            errors.append(f"{evidence_prefix}.ref: {exc}")
            return
        if not evidence_path.is_file():
            errors.append(
                f"{evidence_prefix}.ref: code evidence file not found: {normalized_path}"
            )
            return
        text = _read_snapshot_text(
            evidence_path,
            evidence_prefix,
            errors,
            label="code file",
        )
        if text is None:
            return
        lines = text.splitlines()
        if end > len(lines):
            errors.append(
                f"{evidence_prefix}.ref: line range {start}-{end} exceeds "
                f"{normalized_path} length {len(lines)}"
            )
            return
        selected = "\n".join(lines[start - 1 : end])
        normalized_quote = _normalize_quote_space(quote)
        equivalence_quote = _normalize_quote_equivalence(quote)
        if (
            not normalized_quote
            or (
                normalized_quote not in _normalize_quote_space(selected)
                and (
                    not equivalence_quote
                    or equivalence_quote not in _normalize_quote_equivalence(selected)
                )
            )
        ):
            closest = _closest_quote_excerpt(selected, quote)
            suffix = f"; closest match in range: \"{closest}\"" if closest else ""
            errors.append(
                f"{evidence_prefix}.quote: does not appear verbatim (continuous substring, no ellipsis or paraphrase) in {normalized_path}:{start}-{end}{suffix}"
            )
        return

    if "@" in ref:
        errors.append(
            f"{evidence_prefix}.ref: malformed code evidence reference; expected "
            "<repo>@<snapshot-sha>:<repo-relative-path>:<line[-end]>"
        )
        return

    if "#" in ref and not ref.split("#", 1)[1].strip():
        errors.append(
            f"{evidence_prefix}.ref: document fragment after '#' must be non-empty"
        )
        return
    path_part, fragment, line_start, line_end = _parse_document_ref(ref)
    normalized_path = path_part.strip().replace("\\", "/")
    if not _check_relative_path(normalized_path):
        errors.append(
            f"{evidence_prefix}.ref: document path must be a relative repository path"
        )
        return
    if docs_index is not None:
        allowed_paths = set(allowed_extra_doc_paths or set()) | {
            str(doc.get("path") or "").replace("\\", "/")
            for doc in [
                *(docs_index.get("documents") or []),
                *(docs_index.get("source_documents") or []),
            ]
            if isinstance(doc, dict) and doc.get("path")
        }
        if normalized_path not in allowed_paths:
            errors.append(
                f"{evidence_prefix}.ref: document path is not listed in docs-index: "
                f"{normalized_path}"
            )
            return
    if manifest is None:
        return
    snapshot = _document_snapshot_from_manifest(manifest)
    if snapshot is None:
        errors.append(
            f"{evidence_prefix}.ref: sekeuitest document snapshot is unavailable"
        )
        return
    try:
        evidence_path = resolve_snapshot_relative_path(
            snapshot,
            normalized_path,
            label="document evidence path",
        )
    except (ValueError, OSError) as exc:
        errors.append(f"{evidence_prefix}.ref: {exc}")
        return
    if not evidence_path.is_file():
        errors.append(
            f"{evidence_prefix}.ref: document evidence file not found: {normalized_path}"
        )
        return
    read_result = _read_document_evidence_lines(
        evidence_path,
        normalized_path=normalized_path,
        run_dir=run_dir,
        evidence_prefix=evidence_prefix,
        errors=errors,
    )
    if read_result is None:
        return
    lines, source_kind = read_result
    selected, _region_error, actual_start, actual_end = _select_document_evidence_region(
        lines,
        fragment=fragment,
        line_start=line_start,
        line_end=line_end,
    )

    def quote_in(candidate_text: str) -> bool:
        if not candidate_text:
            return False
        norm_text = _normalize_quote_space(candidate_text)
        norm_q = _normalize_quote_space(quote)
        if norm_q and norm_q in norm_text:
            return True
        eq_q = _normalize_quote_equivalence(quote)
        return bool(eq_q and eq_q in _normalize_quote_equivalence(candidate_text))

    matched = quote_in(selected)
    if not matched:
        full_text = "\n".join(lines)
        if quote_in(full_text):
            selected = full_text
            actual_start, actual_end = 1, len(lines)
            matched = True
    if not matched:
        closest = _closest_quote_excerpt(selected, quote)
        location = (
            f"{normalized_path}:{actual_start}-{actual_end}"
            if fragment or line_start is not None
            else normalized_path
        )
        suffix = f"; closest match at {location}: \"{closest}\"" if closest else ""
        errors.append(
            f"{evidence_prefix}.quote: does not appear verbatim (continuous substring, no ellipsis or paraphrase) in document {location}{suffix}"
        )


def _validate_issue_evidence(
    data: dict[str, Any],
    errors: list[str],
    *,
    manifest: dict[str, Any] | None,
    docs_index: dict[str, Any] | None,
    run_dir: Path | None = None,
    allowed_extra_doc_paths: set[str] | None = None,
) -> None:
    issues = data.get("issues")
    if not isinstance(issues, list):
        return
    for issue_index, issue in enumerate(issues):
        if not isinstance(issue, dict):
            continue
        evidence = issue.get("evidence")
        if not isinstance(evidence, list):
            continue
        for evidence_index, item in enumerate(evidence):
            if not isinstance(item, dict):
                continue
            _validate_evidence_item(
                item,
                f"issues[{issue_index}].evidence[{evidence_index}]",
                errors,
                manifest=manifest,
                docs_index=docs_index,
                run_dir=run_dir,
                allowed_extra_doc_paths=allowed_extra_doc_paths,
            )


def _validate_execution_extension(
    extension: Any,
    path: str,
    errors: list[str],
    *,
    data_value: Any,
    data_path: str,
    allow_module_outcomes: bool = False,
) -> None:
    if not isinstance(extension, dict):
        errors.append(f"{path}: must be an object")
        return
    extra = sorted(set(extension) - V6_EXTENSION_KEYS)
    if extra:
        errors.append(f"{path}: unexpected fields: {', '.join(extra)}")
    requested = extension.get("requested")
    if not isinstance(requested, bool):
        errors.append(f"{path}.requested: must be boolean")
        requested = False
    if not _is_nonempty_str(extension.get("requestSource")):
        errors.append(f"{path}.requestSource: must be a non-empty string")
    status = extension.get("status")
    if status not in V6_EXECUTION_STATES:
        errors.append(f"{path}.status: must be one of {sorted(V6_EXECUTION_STATES)}")
    if "message" in extension and not isinstance(extension.get("message"), str):
        errors.append(f"{path}.message: must be a string when present")
    if "progress" in extension:
        progress = extension.get("progress")
        if not isinstance(progress, dict):
            errors.append(f"{path}.progress: must be an object when present")
        else:
            extra_progress = sorted(set(progress) - {"completed", "total"})
            if extra_progress:
                errors.append(
                    f"{path}.progress: unexpected fields: {', '.join(extra_progress)}"
                )
            completed = progress.get("completed")
            total = progress.get("total")
            if not _is_int(completed) or completed < 0:
                errors.append(f"{path}.progress.completed: must be a non-negative integer")
            if not _is_int(total) or total < 0:
                errors.append(f"{path}.progress.total: must be a non-negative integer")
            if (
                _is_int(completed)
                and _is_int(total)
                and completed > total
            ):
                errors.append(f"{path}.progress: completed cannot exceed total")
    if "evidence" in extension:
        evidence = extension.get("evidence")
        if not isinstance(evidence, dict):
            errors.append(f"{path}.evidence: must be an object when present")
        else:
            extra_evidence = sorted(set(evidence) - {"summary", "evidencePath"})
            if extra_evidence:
                errors.append(
                    f"{path}.evidence: unexpected fields: {', '.join(extra_evidence)}"
                )
            summary = evidence.get("summary")
            if not _is_nonempty_str(summary) or len(str(summary)) > 800:
                errors.append(
                    f"{path}.evidence.summary: must be a non-empty string up to 800 characters"
                )
            if "evidencePath" in evidence:
                evidence_path = evidence.get("evidencePath")
                kind = path.rsplit(".", 1)[-1]
                expected_prefix = f".data/evidence/{kind}/"
                if not _check_evidence_path(evidence_path, kind):
                    errors.append(
                        f"{path}.evidence.evidencePath: must be under {expected_prefix}"
                    )
        if status not in {"PARTIAL", "FAILED", "BLOCKED"}:
            errors.append(
                f"{path}.evidence: only PARTIAL, FAILED or BLOCKED may carry evidence"
            )
    if not requested and status != "SKIPPED_BY_USER":
        errors.append(f"{path}.status: unrequested execution must be SKIPPED_BY_USER")
    if requested and status == "SKIPPED_BY_USER":
        errors.append(f"{path}.status: requested execution cannot be SKIPPED_BY_USER")
    if status == "COMPLETED" and data_value is None:
        errors.append(f"{path}.status: COMPLETED requires {data_path}")
    if status != "COMPLETED" and data_value is not None:
        errors.append(f"{path}.status: only COMPLETED may carry {data_path}")
    if "moduleOutcomes" in extension:
        if not (allow_module_outcomes and status in {"PARTIAL", "FAILED"}):
            errors.append(
                f"{path}.moduleOutcomes: only PARTIAL or FAILED UT extensions may carry moduleOutcomes"
            )
        else:
            _validate_module_outcomes(
                extension.get("moduleOutcomes"),
                f"{path}.moduleOutcomes",
                errors,
            )


def _validate_ut_reference(
    reference: Any,
    path: str,
    errors: list[str],
    *,
    expected_scope_key: Any,
    module_names: set[str],
) -> None:
    if reference is None:
        return
    if not isinstance(reference, dict):
        errors.append(f"{path}: must be an object or null")
        return
    if set(reference) != {"run", "finishedAt", "scopeKey", "main", "modules"}:
        errors.append(
            f"{path}: fields must be run, finishedAt, scopeKey, main, modules"
        )
    if not _is_nonempty_str(reference.get("run")):
        errors.append(f"{path}.run: must be a non-empty string")
    if not isinstance(reference.get("finishedAt"), str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", str(reference.get("finishedAt") or "")
    ):
        errors.append(f"{path}.finishedAt: must match YYYY-MM-DD HH:mm")
    if reference.get("scopeKey") != expected_scope_key:
        errors.append(f"{path}.scopeKey: must match the current statistical scope")
    main = reference.get("main")
    if not isinstance(main, dict) or set(main) != {"lineRate", "branchRate"}:
        errors.append(f"{path}.main: fields must be lineRate, branchRate")
    else:
        for key in ("lineRate", "branchRate"):
            value = main.get(key)
            if value is not None and not _is_rate(value):
                errors.append(f"{path}.main.{key}: must be null or a number between 0 and 100")
    modules = reference.get("modules")
    if not isinstance(modules, dict) or set(modules) != module_names:
        errors.append(f"{path}.modules: keys must match current UT modules")
    else:
        for name, rates in modules.items():
            if not isinstance(rates, dict) or set(rates) != {
                "actualLineRate",
                "actualBranchRate",
            }:
                errors.append(
                    f"{path}.modules.{name}: fields must be actualLineRate, actualBranchRate"
                )
                continue
            for key in ("actualLineRate", "actualBranchRate"):
                value = rates.get(key)
                if value is not None and not _is_rate(value):
                    errors.append(
                        f"{path}.modules.{name}.{key}: must be null or a number between 0 and 100"
                    )


def _validate_ut_data(
    data: Any,
    errors: list[str],
) -> None:
    if not isinstance(data, dict):
        errors.append("utData: must be an object when UT execution is COMPLETED")
        return
    expected_keys = {
        "runId",
        "finishedAt",
        "scopeKey",
        "comparison",
        "aggregate",
        "modules",
    }
    if set(data) != expected_keys:
        errors.append(
            "utData: fields must be runId, finishedAt, scopeKey, comparison, aggregate, modules"
        )
    if not _is_nonempty_str(data.get("runId")):
        errors.append("utData.runId: must be a non-empty string")
    if not isinstance(data.get("finishedAt"), str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", str(data.get("finishedAt") or "")
    ):
        errors.append("utData.finishedAt: must match YYYY-MM-DD HH:mm")
    scope_key = data.get("scopeKey")
    if not isinstance(scope_key, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", scope_key):
        errors.append("utData.scopeKey: must be a sha256 canonical scope hash")

    modules = data.get("modules")
    if not isinstance(modules, list) or not modules:
        errors.append("utData.modules: must be a non-empty array")
        modules = []
    module_names: set[str] = set()
    test_totals = {"total": 0, "passed": 0, "failed": 0}
    duration_total = 0
    duration_ok = True
    for index, module in enumerate(modules):
        prefix = f"utData.modules[{index}]"
        if not isinstance(module, dict):
            errors.append(f"{prefix}: must be an object")
            duration_ok = False
            continue
        required_keys = {
            "name",
            "sublabel",
            "status",
            "record",
            "evidencePath",
            "actual",
            "tests",
            "failures",
        }
        module_keys = set(module)
        if not (required_keys <= module_keys <= required_keys | {"changed"}):
            errors.append(
                f"{prefix}: fields must be name, sublabel, status, record, "
                "evidencePath, actual, tests, failures with optional changed"
            )
        name = module.get("name")
        module_identity_valid = False
        if not _is_nonempty_str(name):
            errors.append(f"{prefix}.name: must be a non-empty string")
        elif name in module_names:
            errors.append(f"utData.modules: duplicate module {name}")
        else:
            module_names.add(str(name))
            module_identity_valid = True
        if not isinstance(module.get("sublabel"), str):
            errors.append(f"{prefix}.sublabel: must be a string")
        if module.get("status") != "COMPLETED":
            errors.append(f"{prefix}.status: COMPLETED UT data may only contain COMPLETED modules")
        for field in ("record", "failures"):
            if not isinstance(module.get(field), str):
                errors.append(f"{prefix}.{field}: must be a string")
        if not _is_nonempty_str(module.get("record")):
            errors.append(f"{prefix}.record: must be a non-empty string")
        evidence_path = module.get("evidencePath")
        if not _check_evidence_path(evidence_path, "ut"):
            errors.append(f"{prefix}.evidencePath: must be under .data/evidence/ut/")

        actual = module.get("actual")
        if not isinstance(actual, dict) or set(actual) != {
            "lineCovered",
            "lineTotal",
            "lineRate",
            "branchCovered",
            "branchTotal",
            "branchRate",
        }:
            errors.append(
                f"{prefix}.actual: fields must be line/branch covered, total and rate"
            )
        else:
            _validate_rate(
                errors,
                f"{prefix}.actual.line",
                actual.get("lineRate"),
                actual.get("lineCovered"),
                actual.get("lineTotal"),
            )
            _validate_rate(
                errors,
                f"{prefix}.actual.branch",
                actual.get("branchRate"),
                actual.get("branchCovered"),
                actual.get("branchTotal"),
            )

        changed = module.get("changed")
        if changed is not None:
            if not isinstance(changed, dict) or set(changed) != {
                "lineCovered",
                "lineTotal",
                "lineRate",
                "branchCovered",
                "branchTotal",
                "branchRate",
            }:
                errors.append(
                    f"{prefix}.changed: fields must be line/branch covered, total and rate"
                )
            else:
                _validate_rate(
                    errors,
                    f"{prefix}.changed.line",
                    changed.get("lineRate"),
                    changed.get("lineCovered"),
                    changed.get("lineTotal"),
                )
                _validate_rate(
                    errors,
                    f"{prefix}.changed.branch",
                    changed.get("branchRate"),
                    changed.get("branchCovered"),
                    changed.get("branchTotal"),
                )

        tests = module.get("tests")
        if not isinstance(tests, dict) or set(tests) != {
            "total",
            "passed",
            "failed",
            "duration",
        }:
            errors.append(f"{prefix}.tests: fields must be total, passed, failed, duration")
            duration_ok = False
        else:
            total = tests.get("total")
            passed = tests.get("passed")
            failed = tests.get("failed")
            for key, value in (("total", total), ("passed", passed), ("failed", failed)):
                if not _is_int(value) or value < 0:
                    errors.append(f"{prefix}.tests.{key}: must be a non-negative integer")
            if _is_int(total) and _is_int(passed) and _is_int(failed):
                if passed + failed != total:
                    errors.append(f"{prefix}.tests: passed + failed must equal total")
                if module_identity_valid:
                    test_totals["total"] += total
                    test_totals["passed"] += passed
                    test_totals["failed"] += failed
            seconds = _duration_seconds(tests.get("duration"))
            if seconds is None:
                errors.append(f"{prefix}.tests.duration: must match MM:SS or HH:MM:SS")
                duration_ok = False
            else:
                duration_total += seconds

    aggregate = data.get("aggregate")
    aggregate_duration = None
    if not isinstance(aggregate, dict) or set(aggregate) != {
        "lineCovered",
        "lineTotal",
        "lineRate",
        "branchCovered",
        "branchTotal",
        "branchRate",
        "testsTotal",
        "testsPassed",
        "testsFailed",
        "duration",
    }:
        errors.append(
            "utData.aggregate: fields must be line/branch coverage, test totals and duration"
        )
    else:
        _validate_rate(
            errors,
            "utData.aggregate.line",
            aggregate.get("lineRate"),
            aggregate.get("lineCovered"),
            aggregate.get("lineTotal"),
        )
        _validate_rate(
            errors,
            "utData.aggregate.branch",
            aggregate.get("branchRate"),
            aggregate.get("branchCovered"),
            aggregate.get("branchTotal"),
        )
        for key, expected in (
            ("testsTotal", test_totals["total"]),
            ("testsPassed", test_totals["passed"]),
            ("testsFailed", test_totals["failed"]),
        ):
            value = aggregate.get(key)
            if not _is_int(value) or value < 0:
                errors.append(f"utData.aggregate.{key}: must be a non-negative integer")
            elif value != expected:
                errors.append(
                    f"utData.aggregate.{key}: must equal module total {expected}"
                )
        aggregate_duration = _duration_seconds(aggregate.get("duration"))
        if aggregate_duration is None:
            errors.append("utData.aggregate.duration: must match MM:SS or HH:MM:SS")
        elif duration_ok and aggregate_duration != duration_total:
            errors.append(
                "utData.aggregate.duration: must equal the sum of module durations"
            )

    comparison = data.get("comparison")
    if comparison is not None:
        if not isinstance(comparison, dict) or set(comparison) != {"baseline", "previous"}:
            errors.append("utData.comparison: fields must be baseline, previous")
        else:
            for key in ("baseline", "previous"):
                _validate_ut_reference(
                    comparison.get(key),
                    f"utData.comparison.{key}",
                    errors,
                    expected_scope_key=scope_key,
                    module_names=module_names,
                )

def _validate_tc_data(
    data: Any,
    errors: list[str],
    req_set: set[str],
) -> None:
    if not isinstance(data, dict):
        errors.append("tcData: must be an object when TC execution is COMPLETED")
        return
    expected_keys = {
        "stage4Docs",
        "plannedCases",
        "stage4Documents",
        "totalCases",
        "passed",
        "failed",
        "blocked",
        "notRun",
        "apiCapabilities",
        "createdObjects",
        "retainedObjects",
        "directWrites",
        "readOnlyAssertions",
        "screenshots",
        "browserLogs",
        "session",
        "objectPrefix",
        "evidencePath",
        "cases",
        "reusedObjects",
        "repairAttemptsTotal",
        "dbFallbackCases",
        "retriedCases",
    }
    optional_tc_top = {"reusedObjects", "repairAttemptsTotal", "dbFallbackCases", "retriedCases"}
    if set(data) - optional_tc_top != expected_keys - optional_tc_top or set(data) - expected_keys:
        errors.append(
            "tcData: fields must match the v6 TC execution contract"
        )
    for field in (
        "stage4Docs",
        "plannedCases",
        "totalCases",
        "passed",
        "failed",
        "blocked",
        "notRun",
        "apiCapabilities",
        "createdObjects",
        "retainedObjects",
        "directWrites",
        "readOnlyAssertions",
        "screenshots",
        "browserLogs",
        "reusedObjects",
        "repairAttemptsTotal",
        "dbFallbackCases",
        "retriedCases",
    ):
        if field in optional_tc_top and field not in data:
            continue
        value = data.get(field)
        if not _is_int(value) or value < 0:
            errors.append(f"tcData.{field}: must be a non-negative integer")
    if not _is_nonempty_str(data.get("session")):
        errors.append("tcData.session: must be a non-empty string")
    prefix = data.get("objectPrefix")
    if not isinstance(prefix, str) or not re.fullmatch(r"RV6-[A-Za-z0-9._-]+-$", prefix):
        errors.append("tcData.objectPrefix: must match RV6-<run-id>-")
    evidence_path = data.get("evidencePath")
    if not _check_evidence_path(evidence_path, "tc"):
        errors.append("tcData.evidencePath: must be under .data/evidence/tc/")
    if data.get("directWrites") != 0:
        errors.append("tcData.directWrites: must be 0; test data may only be created through APIs")
    if (
        _is_int(data.get("createdObjects"))
        and _is_int(data.get("retainedObjects"))
        and data["retainedObjects"] > data["createdObjects"]
    ):
        errors.append("tcData.retainedObjects: cannot exceed createdObjects")

    docs = data.get("stage4Documents")
    docs_total = 0
    stage4_doc_paths: set[str] = set()
    if not isinstance(docs, list) or not docs:
        errors.append("tcData.stage4Documents: must be a non-empty array")
        docs = []
    else:
        seen_paths: set[str] = set()
        for index, doc in enumerate(docs):
            doc_prefix = f"tcData.stage4Documents[{index}]"
            if not isinstance(doc, dict) or set(doc) != {"name", "path", "caseCount"}:
                errors.append(f"{doc_prefix}: fields must be name, path, caseCount")
                continue
            if not _is_nonempty_str(doc.get("name")):
                errors.append(f"{doc_prefix}.name: must be a non-empty string")
            path = doc.get("path")
            if not _is_nonempty_str(path) or not _check_relative_path(str(path)):
                errors.append(f"{doc_prefix}.path: must be a relative repository path")
            elif path in seen_paths:
                errors.append(f"{doc_prefix}.path: duplicate stage4 document")
            else:
                seen_paths.add(str(path))
                stage4_doc_paths.add(str(path))
            count = doc.get("caseCount")
            if not _is_int(count) or count < 0:
                errors.append(f"{doc_prefix}.caseCount: must be a non-negative integer")
            else:
                docs_total += count
    if _is_int(data.get("stage4Docs")) and data.get("stage4Docs") != len(docs):
        errors.append("tcData.stage4Docs: must equal stage4Documents length")
    if _is_int(data.get("plannedCases")) and data.get("plannedCases") != docs_total:
        errors.append("tcData.plannedCases: must equal the sum of stage4 document case counts")
    if (
        _is_int(data.get("totalCases"))
        and _is_int(data.get("plannedCases"))
        and data.get("totalCases") != data.get("plannedCases")
    ):
        errors.append("tcData.totalCases: must equal plannedCases; all stage4 cases must execute")

    cases = data.get("cases")
    if not isinstance(cases, list):
        errors.append("tcData.cases: must be an array")
        cases = []
    if _is_int(data.get("totalCases")) and len(cases) != data.get("totalCases"):
        errors.append("tcData.cases: length must equal totalCases")
    status_counts = {status: 0 for status in V6_TC_STATUSES}
    seen_case_keys: set[tuple[str, str]] = set()
    for index, case in enumerate(cases):
        prefix = f"tcData.cases[{index}]"
        if not isinstance(case, dict):
            errors.append(f"{prefix}: must be an object")
            continue
        required = V6_TC_CASE_KEYS - {
            "note",
            "screenshots",
            "createdObjects",
            "reusedObjects",
            "repairAttempts",
            "attempts",
            "dbFallbackUsed",
            "dbFallbackReasons",
            "blockerChain",
        }
        missing = sorted(required - set(case))
        extra = sorted(set(case) - V6_TC_CASE_KEYS)
        if missing:
            errors.append(f"{prefix}: missing fields: {', '.join(missing)}")
        if extra:
            errors.append(f"{prefix}: unexpected fields: {', '.join(extra)}")
        case_id = case.get("id")
        document_path = case.get("documentPath")
        document_path_ok = (
            _is_nonempty_str(document_path)
            and _check_relative_path(str(document_path))
        )
        if not document_path_ok:
            errors.append(
                f"{prefix}.documentPath: must be a relative repository path"
            )
        elif stage4_doc_paths and str(document_path) not in stage4_doc_paths:
            errors.append(
                f"{prefix}.documentPath: must match a stage4Documents path"
            )
        if not isinstance(case_id, str) or not re.fullmatch(r"TC-\d{3,}", case_id):
            errors.append(f"{prefix}.id: must match TC-NNN")
        elif document_path_ok:
            case_key = (str(document_path), case_id)
            if case_key in seen_case_keys:
                errors.append(
                    f"{prefix}.id: duplicate {case_id} in {document_path}"
                )
            else:
                seen_case_keys.add(case_key)
        if case.get("priority") not in {"P0", "P1", "P2", "P3"}:
            errors.append(f"{prefix}.priority: must be P0-P3")
        for field in ("title", "data", "duration", "evidence"):
            if not _is_nonempty_str(case.get(field)):
                errors.append(f"{prefix}.{field}: must be a non-empty string")
        if "note" in case and not isinstance(case.get("note"), str):
            errors.append(f"{prefix}.note: must be a string when present")
        if "screenshots" in case:
            shots = case.get("screenshots")
            if not isinstance(shots, list) or any(
                not isinstance(item, str) or not TC_SCREENSHOT_REL_PATTERN.fullmatch(item)
                for item in shots
            ):
                errors.append(
                    f"{prefix}.screenshots: must be an array of TC-evidence/<dir>/<file>.png paths"
                )
        for int_opt in ("createdObjects", "reusedObjects", "repairAttempts", "attempts"):
            if int_opt in case and (not _is_int(case.get(int_opt)) or case.get(int_opt) < 0):
                errors.append(f"{prefix}.{int_opt}: must be a non-negative integer")
        if "dbFallbackUsed" in case and not isinstance(case.get("dbFallbackUsed"), bool):
            errors.append(f"{prefix}.dbFallbackUsed: must be a boolean")
        if "dbFallbackReasons" in case:
            reasons_list = case.get("dbFallbackReasons")
            if not isinstance(reasons_list, list) or any(
                not isinstance(item, str) or not item.strip() for item in reasons_list
            ):
                errors.append(f"{prefix}.dbFallbackReasons: must be an array of non-empty strings")
        if "blockerChain" in case and not isinstance(case.get("blockerChain"), list):
            errors.append(f"{prefix}.blockerChain: must be an array")
        requirements = case.get("requirements")
        if not isinstance(requirements, list) or not requirements:
            errors.append(f"{prefix}.requirements: must be a non-empty array")
        else:
            normalized = _sort_requirements(requirements)
            if list(requirements) != normalized:
                errors.append(f"{prefix}.requirements: must be deduplicated ascending strings")
            if not set(normalized).intersection(req_set):
                errors.append(
                    f"{prefix}.requirements: must intersect target requirements"
                )
        status = case.get("status")
        if status not in V6_TC_STATUSES:
            errors.append(f"{prefix}.status: must be one of {sorted(V6_TC_STATUSES)}")
        else:
            status_counts[status] += 1
    for field, key in (
        ("passed", "passed"),
        ("failed", "failed"),
        ("blocked", "blocked"),
        ("notRun", "not_run"),
    ):
        if _is_int(data.get(field)) and data.get(field) != status_counts[key]:
            errors.append(f"tcData.{field}: must equal case count {status_counts[key]}")
    count_sum = sum(status_counts.values())
    if _is_int(data.get("totalCases")) and count_sum != data.get("totalCases"):
        errors.append("tcData: passed + failed + blocked + notRun must equal totalCases")


def _document_snapshot_from_manifest(
    manifest: dict[str, Any] | None,
) -> Path | None:
    if not isinstance(manifest, dict):
        return None
    repos = [repo for repo in manifest.get("repos") or [] if isinstance(repo, dict)]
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


def _stage4_error_summary(errors: list[Any]) -> str:
    parts: list[str] = []
    for item in errors[:8]:
        if isinstance(item, dict):
            path = str(item.get("path") or "").strip()
            message = str(item.get("message") or "").strip()
            if path and message:
                parts.append(f"{path}: {message}")
            elif message or path:
                parts.append(message or path)
        elif str(item).strip():
            parts.append(str(item).strip())
    if len(errors) > 8:
        parts.append(f"另外 {len(errors) - 8} 项")
    return "；".join(parts) or "未知阶段四文档错误"


def _validate_tc_against_plan(
    data: dict[str, Any],
    errors: list[str],
    *,
    manifest: dict[str, Any] | None,
    tc_plan: dict[str, Any] | None,
) -> None:
    tc_data = data.get("tcData")
    if not isinstance(tc_data, dict) or tc_plan is None:
        return
    if not isinstance(tc_plan, dict):
        errors.append("tc-plan: must be an object when tcData is present")
        return

    meta = data["meta"]
    req_ids = [str(item["id"]) for item in meta["requirements"]]
    if manifest is not None:
        run_id = str(manifest.get("run_id") or "").strip()
        if not run_id or str(tc_plan.get("runId") or "").strip() != run_id:
            errors.append("tc-plan.runId: does not match run manifest run_id")
    if tc_plan.get("requirementKey") != meta.get("requirementKey"):
        errors.append("tc-plan.requirementKey: does not match report requirementKey")
    if tc_plan.get("objectPrefix") != tc_data.get("objectPrefix"):
        errors.append("tc-plan.objectPrefix: does not match tcData.objectPrefix")
    if tc_plan.get("session") != tc_data.get("session"):
        errors.append("tc-plan.session: does not match tcData.session")

    plan_docs_raw = tc_plan.get("documents")
    if not isinstance(plan_docs_raw, list) or not plan_docs_raw:
        errors.append("tc-plan.documents: must be a non-empty array")
        plan_docs: list[dict[str, Any]] = []
    else:
        plan_docs = []
        for index, doc in enumerate(plan_docs_raw):
            if not isinstance(doc, dict):
                errors.append(f"tc-plan.documents[{index}]: must be an object")
                continue
            plan_docs.append(doc)

    actual_docs = tc_data.get("stage4Documents")
    actual_doc_rows = (
        [
            {
                "name": doc.get("name"),
                "path": doc.get("path"),
                "caseCount": doc.get("caseCount"),
            }
            for doc in actual_docs
            if isinstance(doc, dict)
        ]
        if isinstance(actual_docs, list)
        else []
    )
    plan_doc_rows = [
        {
            "name": doc.get("name"),
            "path": doc.get("path"),
            "caseCount": doc.get("caseCount"),
        }
        for doc in plan_docs
    ]
    if plan_doc_rows != actual_doc_rows:
        errors.append(
            "tcData.stage4Documents: does not match tc-plan documents in order"
        )

    plan_cases_raw = tc_plan.get("cases")
    if not isinstance(plan_cases_raw, list):
        errors.append("tc-plan.cases: must be an array")
        plan_cases: list[dict[str, Any]] = []
    else:
        plan_cases = []
        for index, case in enumerate(plan_cases_raw):
            if not isinstance(case, dict):
                errors.append(f"tc-plan.cases[{index}]: must be an object")
                continue
            plan_cases.append(case)

    actual_cases = tc_data.get("cases")
    actual_case_rows = (
        [
            {
                "id": case.get("id"),
                "documentPath": case.get("documentPath"),
                "priority": case.get("priority"),
                "title": case.get("title"),
                "requirements": case.get("requirements"),
            }
            for case in actual_cases
            if isinstance(case, dict)
        ]
        if isinstance(actual_cases, list)
        else []
    )
    plan_case_rows = [
        {
            "id": case.get("id"),
            "documentPath": case.get("documentPath"),
            "priority": case.get("priority"),
            "title": case.get("title"),
            "requirements": case.get("requirements"),
        }
        for case in plan_cases
    ]
    if plan_case_rows != actual_case_rows:
        errors.append(
            "tcData.cases: does not match tc-plan documentPath, ids, order, "
            "priority, title and requirements"
        )

    if manifest is None:
        return
    snapshot = _document_snapshot_from_manifest(manifest)
    if snapshot is None:
        errors.append(
            "tc-plan: sekeuitest document snapshot is unavailable for stage-4 validation"
        )
        return
    doc_inputs = [
        {"path": doc.get("path")}
        for doc in plan_docs
        if isinstance(doc.get("path"), str) and str(doc.get("path")).strip()
    ]
    if not doc_inputs:
        return
    try:
        parsed = parse_stage4_documents(snapshot, doc_inputs, req_ids)
    except (OSError, ValueError) as exc:
        errors.append(
            f"tc-plan: stage-4 document validation failed: {type(exc).__name__}"
        )
        return
    if not parsed.get("valid"):
        errors.append(
            "tc-plan: stage-4 document validation failed: "
            + _stage4_error_summary(list(parsed.get("errors") or []))
        )

    parsed_docs_by_path = {
        str(doc.get("path") or "").replace("\\", "/"): doc
        for doc in parsed.get("documents") or []
        if isinstance(doc, dict)
    }
    for index, plan_doc in enumerate(plan_docs):
        raw_path = str(plan_doc.get("path") or "").replace("\\", "/")
        parsed_doc = parsed_docs_by_path.get(raw_path)
        if parsed_doc is None:
            continue
        mismatched = [
            field
            for field in ("name", "sha256", "caseCount")
            if plan_doc.get(field) != parsed_doc.get(field)
        ]
        if mismatched:
            errors.append(
                f"tc-plan.documents[{index}]: {', '.join(mismatched)} "
                "does not match the current stage-4 document"
            )

    parsed_cases_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for case in parsed.get("cases") or []:
        if not isinstance(case, dict):
            continue
        document_path = str(case.get("documentPath") or "").replace("\\", "/")
        parsed_cases_by_key[
            (document_path, str(case.get("id") or ""))
        ] = case
    for index, plan_case in enumerate(plan_cases):
        case_id = str(plan_case.get("id") or "")
        case_document_path = str(plan_case.get("documentPath") or "").replace(
            "\\", "/"
        )
        source_case = parsed_cases_by_key.get((case_document_path, case_id))
        if source_case is None:
            continue
        mismatched = [
            field
            for field in (
                "priority",
                "title",
                "requirements",
                "documentPath",
                "sourceDigest",
            )
            if plan_case.get(field) != source_case.get(field)
        ]
        if mismatched:
            errors.append(
                f"tc-plan.cases[{index}]: {case_id} {', '.join(mismatched)} "
                "does not match the current stage-4 document"
            )

    for issue in validate_compiled_plan(tc_plan, parsed):
        errors.append(f"tc-plan: {issue}")


def _validate_v6_extensions(data: dict[str, Any], errors: list[str], req_set: set[str]) -> None:
    execution = data.get("execution")
    if not isinstance(execution, dict):
        errors.append("execution: must be an object")
        execution = {}
    extra_execution = sorted(set(execution) - {"ut", "tc"})
    if extra_execution:
        errors.append(f"execution: unexpected fields: {', '.join(extra_execution)}")
    _validate_execution_extension(
        execution.get("ut"),
        "execution.ut",
        errors,
        data_value=data.get("utData"),
        data_path="utData",
        allow_module_outcomes=True,
    )
    _validate_execution_extension(
        execution.get("tc"),
        "execution.tc",
        errors,
        data_value=data.get("tcData"),
        data_path="tcData",
    )
    if data.get("utData") is not None:
        _validate_ut_data(data.get("utData"), errors)
    if data.get("tcData") is not None:
        _validate_tc_data(data.get("tcData"), errors, req_set)


def _validate_module_outcomes(
    value: Any,
    path: str,
    errors: list[str],
) -> None:
    if not isinstance(value, list):
        errors.append(f"{path}: must be an array")
        return
    seen: set[str] = set()
    for index, item in enumerate(value):
        prefix = f"{path}[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{prefix}: must be an object")
            continue
        allowed_keys = {"name", "status", "category", "evidencePath", "actual", "tests", "message"}
        allowed_keys.add("referenceActual")
        allowed_keys.update({"sublabel", "record", "changed", "failures"})
        extra = sorted(set(item) - allowed_keys)
        if extra:
            errors.append(f"{prefix}: unexpected fields: {', '.join(extra)}")
        for text_key in ("sublabel", "record", "failures"):
            if text_key in item and not isinstance(item.get(text_key), str):
                errors.append(f"{prefix}.{text_key}: must be a string")
        if "changed" in item:
            changed_value = item.get("changed")
            if changed_value is not None and not isinstance(changed_value, dict):
                errors.append(f"{prefix}.changed: must be an object or null")
            elif item.get("status") == "FAILED" and changed_value is not None:
                errors.append(f"{prefix}.changed: only completed modules may carry changed coverage")
        name = item.get("name")
        if not _is_nonempty_str(name):
            errors.append(f"{prefix}.name: must be a non-empty string")
        elif name in seen:
            errors.append(f"{path}: duplicate module {name}")
        else:
            seen.add(str(name))
        status = item.get("status")
        if status not in {"COMPLETED", "FAILED"}:
            errors.append(f"{prefix}.status: must be COMPLETED or FAILED")
        category = item.get("category")
        if status == "COMPLETED" and category != "COMPLETED":
            errors.append(f"{prefix}.category: must be COMPLETED for completed modules")
        if status == "FAILED" and category not in UT_FAILURE_CATEGORIES:
            errors.append(f"{prefix}.category: invalid failure category")
        evidence_path = item.get("evidencePath")
        if evidence_path != "" and not _check_evidence_path(evidence_path, "ut"):
            errors.append(f"{prefix}.evidencePath: must be empty or under .data/evidence/ut/")
        if status == "FAILED":
            if item.get("actual") is not None:
                errors.append(f"{prefix}: failed modules must have null actual")
            ref_actual = item.get("referenceActual")
            if ref_actual is not None:
                if not isinstance(ref_actual, dict):
                    errors.append(f"{prefix}.referenceActual: must be an object or null")
                else:
                    ref_keys = {"lineCovered", "lineTotal", "lineRate", "branchCovered", "branchTotal", "branchRate"}
                    if set(ref_actual) != ref_keys:
                        errors.append(f"{prefix}.referenceActual: fields must be {sorted(ref_keys)}")
                    else:
                        _validate_rate(
                            errors,
                            f"{prefix}.referenceActual.lineRate",
                            ref_actual.get("lineRate"),
                            ref_actual.get("lineCovered"),
                            ref_actual.get("lineTotal"),
                            allow_null_when_empty=True,
                        )
                        _validate_rate(
                            errors,
                            f"{prefix}.referenceActual.branchRate",
                            ref_actual.get("branchRate"),
                            ref_actual.get("branchCovered"),
                            ref_actual.get("branchTotal"),
                            allow_null_when_empty=True,
                        )
            tests_value = item.get("tests")
            if tests_value is not None and (
                not isinstance(tests_value, dict)
                or any(
                    not isinstance(tests_value.get(key), int) or tests_value[key] < 0
                    for key in ("total", "passed", "failed")
                )
                or not isinstance(tests_value.get("duration"), str)
            ):
                errors.append(f"{prefix}.tests: must be null or a valid test count summary")
            if not isinstance(item.get("message"), str) or not item.get("message"):
                errors.append(f"{prefix}.message: failed modules require a non-empty message")
        else:
            if not isinstance(item.get("actual"), dict) or not isinstance(item.get("tests"), dict):
                errors.append(f"{prefix}: completed modules require object actual and tests")
            if not isinstance(item.get("message"), str):
                errors.append(f"{prefix}.message: must be a string")
        if status == "COMPLETED" and item.get("referenceActual") is not None:
            errors.append(f"{prefix}.referenceActual: only failed modules may carry referenceActual")


def validate_report_data(
    data: Any,
    manifest: dict[str, Any] | None = None,
    change_set: dict[str, Any] | None = None,
    docs_index: dict[str, Any] | None = None,
    tc_plan: dict[str, Any] | None = None,
    *,
    run_dir: Path | None = None,
    extra_allowed_doc_paths: set[str] | None = None,
) -> list[str]:
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["report-data: root must be an object"]
    extra_top = sorted(set(data) - FIXED_TOP_KEYS - OPTIONAL_TOP_KEYS)
    missing_top = sorted(FIXED_TOP_KEYS - set(data))
    if extra_top:
        errors.append(f"report-data: unexpected top-level fields: {', '.join(extra_top)}")
    if missing_top:
        errors.append(f"report-data: missing top-level fields: {', '.join(missing_top)}")
    if "timings" in data:
        timings = data.get("timings")
        if not isinstance(timings, dict):
            errors.append("report-data.timings: must be an object")
        else:
            extra_timings = sorted(set(timings) - set(TIMING_KEYS))
            missing_timings = sorted(set(TIMING_KEYS) - set(timings))
            if extra_timings:
                errors.append(
                    f"report-data.timings: unexpected fields: {', '.join(extra_timings)}"
                )
            if missing_timings:
                errors.append(
                    f"report-data.timings: missing fields: {', '.join(missing_timings)}"
                )
            for key in TIMING_KEYS:
                value = timings.get(key)
                if value is not None and (not _is_int(value) or value < 0):
                    errors.append(
                        f"report-data.timings.{key}: must be a non-negative integer or null"
                    )

    meta = data.get("meta")
    if not isinstance(meta, dict):
        errors.append("report-data.meta: must be an object")
        meta = {}
    else:
        extra_meta = sorted(set(meta) - FIXED_META_KEYS)
        if extra_meta:
            errors.append(f"report-data.meta: unexpected fields: {', '.join(extra_meta)}")

    requirements = meta.get("requirements")
    req_ids: list[str] = []
    if not isinstance(requirements, list) or not requirements:
        errors.append("meta.requirements: must be a non-empty array")
    else:
        seen_ids: set[str] = set()
        for index, item in enumerate(requirements):
            if not isinstance(item, dict):
                errors.append(f"meta.requirements[{index}]: must be an object")
                continue
            extra_requirement_fields = sorted(set(item) - {"id", "title"})
            if extra_requirement_fields:
                errors.append(
                    f"meta.requirements[{index}]: unexpected fields: "
                    f"{', '.join(extra_requirement_fields)}"
                )
            req_id = str(item.get("id") or "")
            title = item.get("title")
            if not req_id.isdigit():
                errors.append(f"meta.requirements[{index}].id: must be a numeric string")
            if not _is_nonempty_str(title):
                errors.append(f"meta.requirements[{index}].title: must be non-empty string")
            if req_id in seen_ids:
                errors.append(f"meta.requirements: duplicate id {req_id}")
            seen_ids.add(req_id)
            if req_id.isdigit():
                req_ids.append(str(int(req_id)))
        if req_ids != sorted(set(req_ids), key=int):
            errors.append("meta.requirements: ids must be unique and ascending numerically")
    req_set = set(req_ids)

    expected_key = "-".join(req_ids)
    if meta.get("requirementKey") != expected_key:
        errors.append(
            f"meta.requirementKey: expected {expected_key!r}, got {meta.get('requirementKey')!r}"
        )

    owners = meta.get("requirementOwners")
    if not isinstance(owners, dict):
        errors.append("meta.requirementOwners: must be an object")
    else:
        if set(owners) != req_set:
            errors.append("meta.requirementOwners: keys must match requirement ids")
        for key, value in owners.items():
            if not _is_nonempty_str(value):
                errors.append(f"meta.requirementOwners.{key}: must be non-empty string")

    code_stats = meta.get("requirementCode")
    if not isinstance(code_stats, dict):
        errors.append("meta.requirementCode: must be an object")
    else:
        if set(code_stats) != req_set:
            errors.append("meta.requirementCode: keys must match requirement ids")
        for key, value in code_stats.items():
            if not isinstance(value, dict):
                errors.append(f"meta.requirementCode.{key}: must be an object")
                continue
            extra = sorted(set(value) - {"commits", "files", "committers", "repos"})
            if extra:
                errors.append(f"meta.requirementCode.{key}: unexpected fields: {', '.join(extra)}")
            if not _is_int(value.get("commits")) or value.get("commits") < 0:
                errors.append(f"meta.requirementCode.{key}.commits: must be non-negative integer")
            if not _is_int(value.get("files")) or value.get("files") < 0:
                errors.append(f"meta.requirementCode.{key}.files: must be non-negative integer")
            committers = value.get("committers")
            if not isinstance(committers, list) or not all(
                _is_nonempty_str(item) for item in committers
            ):
                errors.append(f"meta.requirementCode.{key}.committers: must be a string array")
            repos = value.get("repos")
            if not isinstance(repos, list) or not all(_is_nonempty_str(item) for item in repos):
                errors.append(f"meta.requirementCode.{key}.repos: must be a string array")

    if not isinstance(meta.get("reviewTime"), str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", str(meta.get("reviewTime") or "")
    ):
        errors.append("meta.reviewTime: must match YYYY-MM-DD HH:mm")
    if not _is_nonempty_str(meta.get("timezone")):
        errors.append("meta.timezone: must be non-empty string")
    if not _is_int(meta.get("commits")) or meta.get("commits") < 0:
        errors.append("meta.commits: must be non-negative integer")
    if not _is_int(meta.get("files")) or meta.get("files") < 0:
        errors.append("meta.files: must be non-negative integer")
    if meta.get("scopeNote") != SCOPE_NOTE:
        errors.append("meta.scopeNote: must equal the fixed scope note")
    if "reportTag" in meta and not isinstance(meta.get("reportTag"), str):
        errors.append("meta.reportTag: must be string when present")
    if "footerNote" in meta and not isinstance(meta.get("footerNote"), str):
        errors.append("meta.footerNote: must be string when present")

    repos = meta.get("repos")
    repo_names: set[str] = set()
    if not isinstance(repos, list) or not repos:
        errors.append("meta.repos: must be a non-empty array")
    else:
        for index, repo in enumerate(repos):
            if not isinstance(repo, dict):
                errors.append(f"meta.repos[{index}]: must be an object")
                continue
            if set(repo) != {"name", "sha", "changed"}:
                errors.append(f"meta.repos[{index}]: fields must be name, sha, changed")
            name = repo.get("name")
            sha = repo.get("sha")
            changed = repo.get("changed")
            if not _is_nonempty_str(name):
                errors.append(f"meta.repos[{index}].name: must be non-empty string")
            elif name in repo_names:
                errors.append(f"meta.repos: duplicate repository {name}")
            else:
                repo_names.add(name)
            if not isinstance(sha, str):
                errors.append(f"meta.repos[{index}].sha: must be string")
            if not isinstance(changed, bool):
                errors.append(f"meta.repos[{index}].changed: must be boolean")

    documents = data.get("documents")
    source_documents = data.get("sourceDocuments")
    doc_paths: list[str] = []
    if not isinstance(documents, list):
        errors.append("documents: must be an array")
        documents = []
    else:
        last_sort_key: tuple[int, str] | None = None
        for index, doc in enumerate(documents):
            if not isinstance(doc, dict):
                errors.append(f"documents[{index}]: must be an object")
                continue
            if set(doc) != {"stage", "name", "path", "requirements"}:
                errors.append(
                    f"documents[{index}]: fields must be stage, name, path, requirements"
                )
            stage = doc.get("stage")
            if stage not in STAGES:
                errors.append(f"documents[{index}].stage: must be one of stages 1-4")
            name = doc.get("name")
            path = doc.get("path")
            if not _is_nonempty_str(name):
                errors.append(f"documents[{index}].name: must be non-empty string")
            if not _is_nonempty_str(path) or not _check_relative_path(str(path)):
                errors.append(f"documents[{index}].path: must be a relative repository path")
            else:
                doc_paths.append(str(path))
            reqs = doc.get("requirements")
            if not isinstance(reqs, list) or not reqs:
                errors.append(f"documents[{index}].requirements: must be non-empty array")
            else:
                normalized = _sort_requirements(reqs)
                if list(reqs) != normalized:
                    errors.append(
                        f"documents[{index}].requirements: must be deduplicated ascending strings"
                    )
                if not set(normalized).intersection(req_set):
                    errors.append(
                        f"documents[{index}].requirements: must intersect target requirements"
                    )
            if stage in STAGE_ORDER and _is_nonempty_str(path):
                sort_key = (STAGE_ORDER[stage], str(path))
                if last_sort_key is not None and sort_key < last_sort_key:
                    errors.append("documents: must be sorted by stage then path")
                last_sort_key = sort_key

    if not isinstance(source_documents, list):
        errors.append("sourceDocuments: must be an array")
        source_documents = []
    else:
        last_source_path = ""
        for index, doc in enumerate(source_documents):
            if not isinstance(doc, dict):
                errors.append(f"sourceDocuments[{index}]: must be an object")
                continue
            if set(doc) != {"name", "path", "requirements"}:
                errors.append(f"sourceDocuments[{index}]: fields must be name, path, requirements")
            if not _is_nonempty_str(doc.get("name")):
                errors.append(f"sourceDocuments[{index}].name: must be non-empty string")
            path = doc.get("path")
            if not _is_nonempty_str(path) or not _check_relative_path(str(path)):
                errors.append(f"sourceDocuments[{index}].path: must be a relative repository path")
            elif str(path) < last_source_path:
                errors.append("sourceDocuments: must be sorted by path")
            else:
                last_source_path = str(path)
            reqs = doc.get("requirements")
            if not isinstance(reqs, list) or not reqs:
                errors.append(f"sourceDocuments[{index}].requirements: must be non-empty array")
            else:
                normalized = _sort_requirements(reqs)
                if list(reqs) != normalized:
                    errors.append(
                        f"sourceDocuments[{index}].requirements: must be deduplicated ascending strings"
                    )
                if not set(normalized).intersection(req_set):
                    errors.append(
                        f"sourceDocuments[{index}].requirements: must intersect target requirements"
                    )

    source_docs = meta.get("sourceDocs")
    expected_source_names = [doc.get("name") for doc in source_documents if isinstance(doc, dict)]
    if not isinstance(source_docs, list) or source_docs != expected_source_names:
        errors.append("meta.sourceDocs: must match sourceDocuments[].name in order")

    scope_groups = meta.get("scopeGroups")
    expected_groups = _derive_scope_groups(documents)
    if not isinstance(scope_groups, list):
        errors.append("meta.scopeGroups: must be an array")
    else:
        if scope_groups != expected_groups:
            errors.append(
                f"meta.scopeGroups: must match document paths; expected {expected_groups!r}"
            )
        for index, group in enumerate(scope_groups):
            if not isinstance(group, dict) or set(group) != {"end", "modules"}:
                errors.append(f"meta.scopeGroups[{index}]: fields must be end, modules")

    issues = data.get("issues")
    if not isinstance(issues, list):
        errors.append("issues: must be an array")
        issues = []
    seen_doc_ids: set[str] = set()
    seen_code_ids: set[str] = set()
    for index, issue in enumerate(issues):
        prefix = f"issues[{index}]"
        if not isinstance(issue, dict):
            errors.append(f"{prefix}: must be an object")
            continue
        area = issue.get("area")
        if area not in {"doc", "code"}:
            errors.append(f"{prefix}.area: must be doc or code")
            continue
        allowed_keys = DOC_ISSUE_KEYS if area == "doc" else CODE_ISSUE_KEYS
        missing = sorted(
            (allowed_keys - {"relatedPerspectives"}) - set(issue)
        )
        extra = sorted(set(issue) - allowed_keys)
        forbidden = sorted(set(issue) & FORBIDDEN_ISSUE_KEYS)
        if missing:
            errors.append(f"{prefix}: missing fields: {', '.join(missing)}")
        if extra:
            errors.append(f"{prefix}: unexpected fields: {', '.join(extra)}")
        if forbidden:
            errors.append(f"{prefix}: forbidden v4 fields: {', '.join(forbidden)}")

        issue_id = str(issue.get("id") or "")
        expected_prefix = "DOC-" if area == "doc" else "CODE-"
        if not re.fullmatch(rf"{expected_prefix}\d{{2,}}", issue_id):
            errors.append(f"{prefix}.id: must look like {expected_prefix}NN")
        elif area == "doc":
            if issue_id in seen_doc_ids:
                errors.append(f"{prefix}.id: duplicate {issue_id}")
            seen_doc_ids.add(issue_id)
        else:
            if issue_id in seen_code_ids:
                errors.append(f"{prefix}.id: duplicate {issue_id}")
            seen_code_ids.add(issue_id)

        if issue.get("severity") not in SEVERITY_RANK:
            errors.append(f"{prefix}.severity: must be P0-P3")
        if not isinstance(issue.get("needsDecision"), bool):
            errors.append(f"{prefix}.needsDecision: must be boolean")
        issue_reqs = issue.get("requirements")
        if not isinstance(issue_reqs, list) or not issue_reqs:
            errors.append(f"{prefix}.requirements: must be non-empty array")
        else:
            normalized = _sort_requirements(issue_reqs)
            if list(issue_reqs) != normalized:
                errors.append(f"{prefix}.requirements: must be deduplicated ascending strings")
            if not set(normalized).issubset(req_set):
                errors.append(f"{prefix}.requirements: contains unknown requirement")
        for field in ("title", "description", "impact", "recommendation", "fixPlan"):
            if not _is_nonempty_str(issue.get(field)):
                errors.append(f"{prefix}.{field}: must be non-empty string")
        acceptance = issue.get("acceptance")
        if (
            not isinstance(acceptance, list)
            or not acceptance
            or not all(_is_nonempty_str(item) for item in acceptance)
        ):
            errors.append(f"{prefix}.acceptance: must be a non-empty string array")
        if issue.get("recorder") not in ROLES:
            errors.append(f"{prefix}.recorder: must be Nova/Atlas/Bram/Iris")
        dimensions = issue.get("dimensions")
        vocab = DOC_DIMENSIONS if area == "doc" else CODE_DIMENSIONS
        if (
            not isinstance(dimensions, list)
            or not (1 <= len(dimensions) <= 2)
            or not all(isinstance(item, str) and item in vocab for item in dimensions)
            or len(set(dimensions)) != len(dimensions)
        ):
            errors.append(f"{prefix}.dimensions: must contain 1-2 unique values from area vocabulary")
        evidence = issue.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            errors.append(f"{prefix}.evidence: must contain at least one item")
        else:
            for ev_index, item in enumerate(evidence):
                if not isinstance(item, dict) or set(item) != {"ref", "quote"}:
                    errors.append(f"{prefix}.evidence[{ev_index}]: fields must be ref, quote")
                    continue
                if not _is_nonempty_str(item.get("ref")) or not _is_nonempty_str(item.get("quote")):
                    errors.append(f"{prefix}.evidence[{ev_index}]: ref and quote must be non-empty")

        if area == "doc":
            if issue.get("stage") not in DOC_STAGE_VALUES:
                errors.append(f"{prefix}.stage: invalid document stage")
            if issue.get("evidenceLevel") not in DECISION_VALUES:
                errors.append(f"{prefix}.evidenceLevel: must be E1-E4")
            for forbidden_key in ("perspective", "repo"):
                if forbidden_key in issue:
                    errors.append(f"{prefix}.{forbidden_key}: document issue must not carry code field")
            related = issue.get("relatedPerspectives")
            if related not in (None, []):
                errors.append(f"{prefix}.relatedPerspectives: document issue must not use code perspectives")
        else:
            if issue.get("perspective") not in PERSPECTIVES:
                errors.append(f"{prefix}.perspective: must be one of four code perspectives")
            if not _is_nonempty_str(issue.get("repo")):
                errors.append(f"{prefix}.repo: must be non-empty string")
            elif manifest is not None:
                repo_names = {
                    str(repo.get("name"))
                    for repo in manifest.get("repos") or []
                    if isinstance(repo, dict)
                }
                if issue.get("repo") not in repo_names:
                    errors.append(f"{prefix}.repo: {issue.get('repo')!r} is not a configured snapshot repo")
            for forbidden_key in ("stage", "evidenceLevel"):
                if forbidden_key in issue:
                    errors.append(f"{prefix}.{forbidden_key}: code issue must not carry document field")
            related = issue.get("relatedPerspectives", [])
            if not isinstance(related, list):
                errors.append(f"{prefix}.relatedPerspectives: must be an array")
            else:
                if len(set(related)) != len(related):
                    errors.append(f"{prefix}.relatedPerspectives: must not contain duplicates")
                if issue.get("perspective") in related:
                    errors.append(f"{prefix}.relatedPerspectives: must not include main perspective")
                if any(item not in PERSPECTIVES for item in related):
                    errors.append(f"{prefix}.relatedPerspectives: contains invalid perspective")
    _validate_v6_extensions(data, errors, req_set)
    if not errors:
        _validate_against_run_context(
            data,
            errors,
            manifest=manifest,
            change_set=change_set,
            docs_index=docs_index,
            tc_plan=tc_plan,
        )
    if isinstance(data.get("issues"), list):
        _validate_issue_evidence(
            data,
            errors,
            manifest=manifest,
            docs_index=docs_index,
            run_dir=run_dir,
            allowed_extra_doc_paths=extra_allowed_doc_paths,
        )
    _scan_sensitive(data, "report-data", errors)
    return errors


def _validate_against_run_context(
    data: dict[str, Any],
    errors: list[str],
    *,
    manifest: dict[str, Any] | None,
    change_set: dict[str, Any] | None,
    docs_index: dict[str, Any] | None,
    tc_plan: dict[str, Any] | None = None,
) -> None:
    meta = data["meta"]
    req_ids = [item["id"] for item in meta["requirements"]]
    if manifest is not None:
        manifest_reqs = manifest_requirements_local(manifest)
        if req_ids != manifest_reqs:
            errors.append("meta.requirements: does not match run manifest requirements")
        manifest_execution = manifest.get("execution")
        if isinstance(manifest_execution, dict):
            report_execution = data.get("execution") or {}
            for kind in ("ut", "tc"):
                expected = manifest_execution.get(kind)
                actual = report_execution.get(kind) if isinstance(report_execution, dict) else None
                if not isinstance(expected, dict) or not isinstance(actual, dict):
                    continue
                if actual.get("requested") != expected.get("requested"):
                    errors.append(
                        f"execution.{kind}.requested: does not match run manifest"
                    )
                if actual.get("requestSource") != expected.get("requestSource"):
                    errors.append(
                        f"execution.{kind}.requestSource: does not match run manifest"
                    )
                expected_status = expected.get("status")
                if (
                    expected_status not in (None, "", "PENDING")
                    and actual.get("status") != expected_status
                ):
                    errors.append(
                        f"execution.{kind}.status: does not match run manifest"
                    )
        manifest_repos = {
            str(repo.get("name")): str(repo.get("snapshot_sha") or "")
            for repo in manifest.get("repos") or []
            if isinstance(repo, dict)
        }
        for repo in meta["repos"]:
            expected_sha = manifest_repos.get(repo["name"])
            if expected_sha is None:
                errors.append(f"meta.repos: {repo['name']!r} is not in run manifest")
            elif repo["sha"] and not expected_sha.startswith(repo["sha"]):
                errors.append(f"meta.repos: {repo['name']} sha does not match snapshot")
        ut_data = data.get("utData")
        if isinstance(ut_data, dict):
            expected_run = str(manifest.get("run_id") or "")
            if expected_run and ut_data.get("runId") != expected_run:
                errors.append("utData.runId: does not match run manifest run_id")

    if change_set is not None:
        change_reqs = _sort_requirements(change_set.get("requirements") or [])
        if req_ids != change_reqs:
            errors.append("meta.requirements: does not match change-set requirements")
        repo_order = [
            str(name) for name in (change_set.get("repo_order") or [])
        ]
        if not repo_order and manifest is not None:
            repo_order = [
                str(repo.get("name"))
                for repo in manifest.get("repos") or []
                if isinstance(repo, dict) and repo.get("name")
            ]
        owners, stats, commits, files = compute_requirement_stats(
            change_set, req_ids, repo_order
        )
        if meta["requirementOwners"] != owners:
            errors.append("meta.requirementOwners: does not match commit authors")
        if meta["requirementCode"] != stats:
            errors.append("meta.requirementCode: does not match per-requirement commits/files")
        if meta["commits"] != commits:
            errors.append("meta.commits: does not match deduplicated included commits")
        if meta["files"] != files:
            errors.append("meta.files: does not match deduplicated changed files")
        changed = {
            str(commit.get("repo"))
            for commit in change_set.get("commits") or []
            if isinstance(commit, dict) and commit.get("repo")
        }
        for repo in meta["repos"]:
            expected_changed = repo["name"] in changed
            if repo["changed"] != expected_changed:
                errors.append(
                    f"meta.repos: changed flag for {repo['name']} does not match change-set"
                )

    if docs_index is not None:
        expected_docs = [
            {
                "stage": doc.get("stage"),
                "name": doc.get("name"),
                "path": doc.get("path"),
                "requirements": _sort_requirements(doc.get("requirements") or []),
            }
            for doc in docs_index.get("documents") or []
            if isinstance(doc, dict)
        ]
        expected_docs.sort(key=lambda item: (STAGE_ORDER.get(str(item["stage"]), 99), str(item["path"])))
        if data["documents"] != expected_docs:
            errors.append("documents: does not match docs-index stage documents")
        expected_sources = [
            {
                "name": doc.get("name"),
                "path": doc.get("path"),
                "requirements": _sort_requirements(doc.get("requirements") or []),
            }
            for doc in docs_index.get("source_documents") or []
            if isinstance(doc, dict)
        ]
        expected_sources.sort(key=lambda item: str(item["path"]))
        if data["sourceDocuments"] != expected_sources:
            errors.append("sourceDocuments: does not match docs-index source documents")
        tc_data = data.get("tcData")
        if isinstance(tc_data, dict):
            expected_stage4 = [
                {
                    "name": doc.get("name"),
                    "path": doc.get("path"),
                }
                for doc in docs_index.get("documents") or []
                if isinstance(doc, dict) and doc.get("stage") == STAGES[3]
            ]
            actual_stage4 = [
                {
                    "name": doc.get("name"),
                    "path": doc.get("path"),
                }
                for doc in tc_data.get("stage4Documents") or []
                if isinstance(doc, dict)
            ]
            if actual_stage4 != expected_stage4:
                errors.append(
                    "tcData.stage4Documents: does not match docs-index stage-4 documents"
                )
        ut_data = data.get("utData")
        if isinstance(ut_data, dict):
            modules = [
                str(module.get("name"))
                for module in ut_data.get("modules") or []
                if isinstance(module, dict) and module.get("name")
            ]
            expected_scope_key = compute_ut_scope_key(
                str(meta.get("requirementKey") or ""),
                docs_index.get("documents") or [],
                modules,
            )
            if ut_data.get("scopeKey") != expected_scope_key:
                errors.append(
                    "utData.scopeKey: does not match the statistical scope computed from docs-index and modules"
                )

    if isinstance(data.get("tcData"), dict) and tc_plan is not None:
        _validate_tc_against_plan(
            data,
            errors,
            manifest=manifest,
            tc_plan=tc_plan,
        )
def build_ai_prompt(issue: dict[str, Any]) -> str:
    opening = PROMPT_OPENING_DECISION if issue.get("needsDecision") else PROMPT_OPENING_FIX
    problem_lines = [f"- {issue.get('title', '')}。{issue.get('description', '')}"]
    for item in issue.get("evidence") or []:
        ref = str(item.get("ref") or "").strip()
        quote = str(item.get("quote") or "").strip()
        if ref or quote:
            separator = "：" if ref and quote else ""
            problem_lines.append(f"- {ref}{separator}{quote}")
    solution = str(issue.get("fixPlan") or "").strip() or "—"
    acceptance_items = issue.get("acceptance") or []
    acceptance = (
        "\n".join(f"- {str(item).strip()}" for item in acceptance_items)
        if acceptance_items
        else "- —"
    )
    return "\n\n".join(
        [
            opening,
            "现状问题",
            "\n".join(problem_lines),
            "处理方案",
            solution,
            "验收标准",
            acceptance,
        ]
    )


def _owner_tokens_for_requirements(
    requirements: list[str], meta: dict[str, Any]
) -> list[str]:
    owners = meta.get("requirementOwners") or {}
    tokens: list[str] = []
    for requirement in requirements:
        value = str(owners.get(requirement) or "未指定")
        for name in value.split("/"):
            trimmed = name.strip()
            if trimmed and trimmed not in tokens:
                tokens.append(trimmed)
    return tokens or ["未指定"]


def _issue_owner_values(issue: dict[str, Any], meta: dict[str, Any]) -> list[str]:
    return _owner_tokens_for_requirements(issue.get("requirements") or [], meta)


def _owner_label(issue: dict[str, Any], meta: dict[str, Any]) -> str:
    return " / ".join(_issue_owner_values(issue, meta))


def _owner_detail(issue: dict[str, Any], meta: dict[str, Any]) -> str:
    owners = meta.get("requirementOwners") or {}
    return " · ".join(
        f"{requirement} {owners.get(requirement) or '未指定'}"
        for requirement in issue.get("requirements") or []
    )


def _scope_summary(scope_groups: list[dict[str, Any]]) -> str:
    parts = []
    for group in scope_groups:
        modules = [str(item) for item in group.get("modules") or [] if item]
        module_text = "、".join(modules) if modules else "未指定模块"
        parts.append(f"{group.get('end') or '未指定端'} / {module_text}")
    return "；".join(parts) if parts else "未指定端 / 未指定模块"


def _table_cell(value: Any) -> str:
    text = str(value if value is not None else "")
    text = text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return text.replace("|", "\\|").strip()


def _markdown_code(value: Any) -> str:
    text = str(value if value is not None else "").replace("\n", " ").strip()
    return f"`{text}`"


def _requirement_ids_note(requirements: list[dict[str, Any]]) -> str:
    ids = [str(item["id"]) for item in requirements]
    if len(ids) <= 3:
        return " / ".join(ids)
    return f"{' / '.join(ids[:3])} 等 {len(ids)} 个"


def render_scope_summary(data: dict[str, Any]) -> str:
    return _scope_summary(data["meta"].get("scopeGroups") or [])


def _round_half_up_1(value: Any) -> Decimal | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    numeric = float(value)
    if not math.isfinite(numeric):
        return None
    rounded = Decimal(str(numeric)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return Decimal("0.0") if rounded == 0 else rounded


def _count_rate(covered: Any, total: Any) -> float | None:
    if (
        isinstance(covered, (int, float))
        and not isinstance(covered, bool)
        and isinstance(total, (int, float))
        and not isinstance(total, bool)
        and total > 0
    ):
        return float(covered) / float(total) * 100
    return None


def _rate_text(value: Any) -> str:
    if not _is_rate(value):
        return "—"
    rounded = _round_half_up_1(value)
    return "—" if rounded is None else f"{rounded:.1f}%"


def _ut_changed_rate_text(coverage: dict[str, Any] | None, prefix: str) -> str:
    if not isinstance(coverage, dict):
        return "—"
    rate = _count_rate(coverage.get(f"{prefix}Covered"), coverage.get(f"{prefix}Total"))
    text = _rate_text(rate)
    if text == "—" and coverage.get(f"{prefix}Total") != 0:
        return text
    covered = coverage.get(f"{prefix}Covered")
    total = coverage.get(f"{prefix}Total")
    if not _is_int(covered) or not _is_int(total):
        return "—"
    return f"{text}（{covered}/{total}）" if rate is not None else f"—（{covered}/{total}）"


def _delta_text(current: Any, base: Any) -> str:
    if not _is_rate(current) or not _is_rate(base):
        return "—"
    rounded = _round_half_up_1(float(current) - float(base))
    if rounded is None:
        return "—"
    if rounded == 0:
        return "0.0%"
    sign = "+" if rounded > 0 else ""
    return f"{sign}{rounded:.1f}%"


def _execution_status_label(status: Any) -> str:
    return {
        "COMPLETED": "已完成",
        "SKIPPED_BY_USER": "用户选择未执行",
        "PARTIAL": "部分完成",
        "FAILED": "执行失败",
        "BLOCKED": "执行阻断",
    }.get(str(status or ""), "状态待确认")


UT_FAILURE_CATEGORY_LABELS_MD = {
    "MISSING_TOOL": "测试命令缺失",
    "MISSING_DEPENDENCY": "测试依赖未就绪",
    "COMPILE_FAILED": "编译或依赖符号失败",
    "TIMED_OUT": "执行超时",
    "COMMAND_FAILED": "命令异常退出",
    "COVERAGE_REPORT_MISSING": "覆盖率报告未生成",
    "COVERAGE_REPORT_INVALID": "覆盖率报告不完整",
}


def _duration_text_from_seconds(total_seconds: int) -> str:
    total = max(0, int(total_seconds))
    if total >= 3600:
        return f"{total // 3600:02d}:{(total % 3600) // 60:02d}:{total % 60:02d}"
    return f"{total // 60:02d}:{total % 60:02d}"


def _markdown_module_outcomes_table(execution: dict[str, Any]) -> list[str]:
    raw_outcomes = execution.get("moduleOutcomes")
    if not isinstance(raw_outcomes, list) or not raw_outcomes:
        return []
    outcomes = [item for item in raw_outcomes if isinstance(item, dict)]
    if not outcomes:
        return []
    completed = sum(1 for item in outcomes if item.get("status") == "COMPLETED")
    tests_total = 0
    tests_failed = 0
    duration_total = 0
    duration_ok = True
    has_tests = False
    for item in outcomes:
        tests = item.get("tests") if isinstance(item.get("tests"), dict) else None
        if not tests:
            continue
        has_tests = True
        tests_total += int(tests.get("total") or 0)
        tests_failed += int(tests.get("failed") or 0)
        seconds = _duration_seconds(tests.get("duration"))
        if seconds is None:
            duration_ok = False
        else:
            duration_total += seconds
    duration_text = (
        _duration_text_from_seconds(duration_total)
        if has_tests and duration_ok
        else "—"
    )
    lines = [
        "### 执行范围与结果",
        "",
        "受影响模块的执行记录、单测结果、需求变更覆盖率与整模块覆盖率。"
        "本次未形成完整主口径指标，以下为已完成模块的实际结果与未完成模块的原因，不生成核心指标卡与覆盖率图表。",
        "",
        f"- **模块数**：{len(outcomes)} 个（已完成 {completed} 个）",
        f"- **单测数**：{tests_total} 项",
        f"- **失败数**：{tests_failed} 项",
        f"- **总耗时**：{duration_text}",
        "",
        "| 模块 / 仓库 | 执行记录 | 变更行 · 覆盖率 | 变更分支 · 覆盖率 | 整模块 · 行覆盖率 | 整模块 · 分支覆盖率 | 单测 | 通过 / 失败 | 耗时 | 状态 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |",
    ]
    failure_notes: list[str] = []
    unfinished_notes: list[str] = []
    has_reference_only = False
    for item in outcomes:
        name = str(item.get("name") or "—")
        status = str(item.get("status") or "")
        category = str(item.get("category") or "")
        is_completed = status == "COMPLETED"
        status_label = (
            "已完成"
            if is_completed
            else UT_FAILURE_CATEGORY_LABELS_MD.get(category, category or "失败")
        )
        sublabel = str(item.get("sublabel") or "").strip()
        module_cell = f"{name} / {sublabel}" if sublabel else name
        record = str(item.get("record") or "").strip()
        evidence_path = str(item.get("evidencePath") or "").strip()
        if record and evidence_path:
            record_cell = f"{record} · {evidence_path}"
        elif record:
            record_cell = record
        elif evidence_path:
            record_cell = evidence_path
        else:
            record_cell = "—"
        changed = item.get("changed") if isinstance(item.get("changed"), dict) else None
        changed_line = (
            _ut_changed_rate_text(changed, "line") if (changed and is_completed) else "—"
        )
        changed_branch = (
            _ut_changed_rate_text(changed, "branch") if (changed and is_completed) else "—"
        )
        actual = item.get("actual") if isinstance(item.get("actual"), dict) else None
        ref_actual = (
            item.get("referenceActual")
            if isinstance(item.get("referenceActual"), dict)
            else None
        )
        coverage = actual or ref_actual
        if coverage:
            mark = "*" if (not actual and ref_actual) else ""
            if mark:
                has_reference_only = True
            line_cell = (
                f"{_rate_text(_count_rate(coverage.get('lineCovered'), coverage.get('lineTotal')))}"
                f"（{coverage.get('lineCovered', 0)}/{coverage.get('lineTotal', 0)}）{mark}"
            )
            branch_cell = (
                f"{_rate_text(_count_rate(coverage.get('branchCovered'), coverage.get('branchTotal')))}"
                f"（{coverage.get('branchCovered', 0)}/{coverage.get('branchTotal', 0)}）{mark}"
            )
        else:
            line_cell = "—"
            branch_cell = "—"
        tests = item.get("tests") if isinstance(item.get("tests"), dict) else None
        if tests:
            tests_cell = str(tests.get("total", 0))
            pass_fail_cell = f"{tests.get('passed', 0)} / {tests.get('failed', 0)}"
            duration_cell = str(tests.get("duration") or "—")
        else:
            tests_cell = "—"
            pass_fail_cell = "—"
            duration_cell = "—"
        lines.append(
            "| "
            + " | ".join(
                [
                    _table_cell(module_cell),
                    _table_cell(record_cell),
                    changed_line,
                    changed_branch,
                    line_cell,
                    branch_cell,
                    tests_cell,
                    pass_fail_cell,
                    _table_cell(duration_cell),
                    _table_cell(status_label),
                ]
            )
            + " |"
        )
        note = str(item.get("failures") or "").strip()
        if note:
            failure_notes.append(note)
        elif tests and int(tests.get("failed") or 0) > 0:
            failure_notes.append(f"{tests.get('failed')} 项失败")
        if not is_completed:
            message = re.sub(r"\s+", " ", str(item.get("message") or "")).strip()
            unfinished_notes.append(
                f"{name}（{status_label}）" + (f"：{message}" if message else "")
            )
    lines.append("")
    if tests_failed:
        detail = "；".join(failure_notes)
        suffix = f"：{detail}" if detail else ""
        lines.append(f"单测失败 {tests_failed} 项{suffix}。")
    if unfinished_notes:
        lines.append(f"未完成模块 {len(unfinished_notes)} 个：{'；'.join(unfinished_notes)}。")
    if has_reference_only:
        lines.append(
            "* 带 `*` 的覆盖率来自失败现场参考重跑（隔离快照临时开启 `coverage.reportOnFailure=true`），不计入主口径指标，不生成基线/上次对比。"
        )
    lines.append("")
    return lines


def _execution_combo(execution: dict[str, Any]) -> str:
    parts = ["审查"]
    if bool((execution.get("ut") or {}).get("requested")):
        parts.append("UT")
    if bool((execution.get("tc") or {}).get("requested")):
        parts.append("TC")
    return " / ".join(parts)


def _markdown_extension_state(kind: str, execution: dict[str, Any]) -> list[str]:
    is_ut = kind == "ut"
    title = "UT 覆盖率" if is_ut else "TC 真实执行"
    status = _execution_status_label(execution.get("status"))
    lines = [
        f"本次未形成{title}指标，状态：**{status}**。",
        "",
        "| 项目 | 内容 |",
        "| --- | --- |",
        f"| 执行状态 | {status} |",
        f"| 是否请求 | {'是' if execution.get('requested') else '否'} |",
        f"| 请求来源 | {_table_cell(execution.get('requestSource') or '—')} |",
    ]
    progress = execution.get("progress")
    if isinstance(progress, dict):
        lines.append(
            f"| 执行进度 | {progress.get('completed', 0)} / {progress.get('total', 0)} |"
        )
    if execution.get("message"):
        lines.append(f"| 说明 | {_table_cell(execution['message'])} |")
    evidence = execution.get("evidence")
    if isinstance(evidence, dict) and evidence.get("summary"):
        lines.append(f"| 已保留证据 | {_table_cell(evidence['summary'])} |")
        if evidence.get("evidencePath"):
            lines.append(f"| 证据目录 | `{_table_cell(evidence['evidencePath'])}` |")
    lines.append("")
    if execution.get("status") == "SKIPPED_BY_USER":
        source = str(execution.get("requestSource") or "")
        if source == "config:enabledByDefault=false":
            config_key = "execution.ut" if is_ut else "execution.tc"
            lines.append(
                f"本次运行配置将 `{config_key}.enabledByDefault` 设为 `false`，未请求执行。"
            )
        elif source.startswith("command:"):
            flag = source.removeprefix("command:")
            lines.append(f"本次触发通过 `{flag}` 显式关闭该增量能力。")
        else:
            lines.append("本次运行未请求该增量能力。")
    else:
        lines.append("本次已请求执行，但未形成完整、可验证的指标；不生成空图，也不写成 0%。")
    lines.append("")
    if is_ut:
        lines.extend(_markdown_module_outcomes_table(execution))
    return lines


def _markdown_ut_section(data: dict[str, Any]) -> list[str]:
    lines = ["## 03 UT 覆盖率", ""]
    ut_seconds = _timing_seconds(data, "utSeconds")
    if ut_seconds is not None:
        lines.extend([f"耗时：{_chinese_duration_text(ut_seconds)}", ""])
    execution = data["execution"]["ut"]
    ut = data.get("utData")
    if execution["status"] != "COMPLETED" or not isinstance(ut, dict):
        lines.extend(_markdown_extension_state("ut", execution))
        return lines

    aggregate = ut["aggregate"]
    comparison = ut.get("comparison") if isinstance(ut.get("comparison"), dict) else {}
    baseline = comparison.get("baseline") if isinstance(comparison.get("baseline"), dict) else {}
    previous = comparison.get("previous") if isinstance(comparison.get("previous"), dict) else {}
    lines.extend(
        [
            "### 核心指标 · 需求变更",
            "",
            "| 指标 | 当前 | 较基线 | 较上次 | 覆盖明细 |",
            "| --- | ---: | ---: | ---: | --- |",
        ]
    )
    for label, prefix, unit in (
        ("变更行覆盖率", "line", "变更行"),
        ("变更分支覆盖率", "branch", "变更分支"),
    ):
        current_rate = _count_rate(
            aggregate.get(f"{prefix}Covered"),
            aggregate.get(f"{prefix}Total"),
        )
        base_rate = (baseline.get("main") or {}).get(f"{prefix}Rate")
        previous_rate = (previous.get("main") or {}).get(f"{prefix}Rate")
        lines.append(
            f"| {label} | {_rate_text(current_rate)} | "
            f"{_delta_text(current_rate, base_rate)} | "
            f"{_delta_text(current_rate, previous_rate)} | "
            f"{aggregate.get(f'{prefix}Covered', 0)} / "
            f"{aggregate.get(f'{prefix}Total', 0)} {unit}被覆盖 |"
        )
    lines.append("")
    if baseline or previous:
        lines.extend(
            [
                "> 较基线是指这批需求对比首次跑完的覆盖率。",
                "> 较上次是指这批需求对比上次跑完的覆盖率。",
                "",
            ]
        )

    modules = ut["modules"]
    lines.extend(
        [
            "### 执行范围与结果",
            "",
            "受影响模块的执行记录、单测结果、需求变更覆盖率与整模块覆盖率。",
            "",
            f"- **模块数**：{len(modules)} 个",
            f"- **单测数**：{aggregate['testsTotal']} 项",
            f"- **失败数**：{aggregate['testsFailed']} 项",
            f"- **总耗时**：{aggregate['duration']}",
            "",
            "| 模块 / 仓库 | 执行记录 | 变更行 · 覆盖率 | 变更分支 · 覆盖率 | 整模块 · 行覆盖率 | 整模块 · 分支覆盖率 | 单测 | 通过 / 失败 | 耗时 | 状态 |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |",
        ]
    )
    for module in modules:
        actual = module["actual"]
        changed = module.get("changed")
        tests = module["tests"]
        lines.append(
            "| "
            + " | ".join(
                [
                    _table_cell(
                        f"{module['name']} / {module.get('sublabel') or '—'}"
                    ),
                    _table_cell(
                        f"{module['record']} · {module['evidencePath']}"
                    ),
                    _ut_changed_rate_text(changed, "line"),
                    _ut_changed_rate_text(changed, "branch"),
                    _rate_text(
                        _count_rate(actual.get("lineCovered"), actual.get("lineTotal"))
                    ),
                    _rate_text(
                        _count_rate(
                            actual.get("branchCovered"), actual.get("branchTotal")
                        )
                    ),
                    str(tests["total"]),
                    f"{tests['passed']} / {tests['failed']}",
                    _table_cell(tests["duration"]),
                    "已完成",
                ]
            )
            + " |"
        )
    lines.append("")
    failed = [str(module.get("failures") or "").strip() for module in modules if module["tests"]["failed"]]
    failed = [item for item in failed if item]
    if aggregate["testsFailed"]:
        detail = "；".join(failed)
        suffix = f"：{detail}" if detail else ""
        lines.append(
            f"单测失败 {aggregate['testsFailed']} 项{suffix}。"
        )
        lines.append("")
    return lines


def _tc_case_owner_label(case: dict[str, Any], meta: dict[str, Any]) -> str:
    return " / ".join(_owner_tokens_for_requirements(case["requirements"], meta))


def _tc_document_short_name(document_path: Any) -> str:
    raw = str(document_path or "").replace("\\", "/")
    base = raw.rsplit("/", 1)[-1]
    name = re.sub(r"\.md$", "", base, flags=re.IGNORECASE)
    suffix_index = name.find("-阶段四-测试用例文档")
    if suffix_index >= 0:
        name = name[:suffix_index]
    return name or base or raw or "未标注文档"


def _md_tc_status_label(case: dict[str, Any], base_label: str) -> str:
    badges: list[str] = []
    if case.get("dbFallbackUsed") is True:
        badges.append("DB兜底")
    if int(case.get("repairAttempts") or 0) > 0:
        badges.append("已重跑")
    if not badges:
        return base_label
    return f"{base_label}（{'/'.join(badges)}）"


def _markdown_tc_extra_details(cases: list[dict[str, Any]]) -> list[str]:
    interesting = [
        c for c in cases
        if isinstance(c, dict) and (
            c.get("dbFallbackUsed") is True
            or int(c.get("repairAttempts") or 0) > 0
            or int(c.get("reusedObjects") or 0) > 0
            or bool(c.get("blockerChain"))
        )
    ]
    if not interesting:
        return []
    out = ["", "### 用例造数与兜底补充明细", ""]
    for case in interesting:
        tags: list[str] = []
        if case.get("dbFallbackUsed") is True:
            tags.append("**数据库只读兜底**")
        if int(case.get("repairAttempts") or 0) > 0:
            tags.append(f"已进行 {int(case.get('repairAttempts'))} 次业务造数修正重跑")
        tag_text = (" · " + "；".join(tags)) if tags else ""
        out.append(
            f"- **{_table_cell(case['id'])}**（{_table_cell(case.get('title') or '')}）{tag_text}："
            f"本条新建对象 {int(case.get('createdObjects') or 0)} 个 · 复用已有对象 {int(case.get('reusedObjects') or 0)} 个 · "
            f"业务修正次数 {int(case.get('repairAttempts') or 0)}"
        )
        reasons = [str(r).strip() for r in (case.get("dbFallbackReasons") or []) if str(r).strip()]
        for r in reasons[:5]:
            out.append(f"  - 数据库只读兜底原因：{_table_cell(r)}")
        chain = [item for item in (case.get("blockerChain") or []) if isinstance(item, dict)]
        for item in chain[:5]:
            where = " ".join(str(item.get(k) or "") for k in ("method", "path")).strip() or str(item.get("stage") or "前置")
            err = str(item.get("error") or "").strip()
            out.append(f"  - 断链位置 `{_table_cell(where)}`：{_table_cell(err[:260])}")
    return out


def _markdown_tc_section(data: dict[str, Any]) -> list[str]:
    lines = ["## 04 TC 真实执行", ""]
    tc_duration = _duration_suffix_text(_timing_seconds(data, "tcSeconds"))
    execution = data["execution"]["tc"]
    tc = data.get("tcData")
    if execution["status"] != "COMPLETED" or not isinstance(tc, dict):
        lines.extend(_markdown_extension_state("tc", execution))
        return lines
    if tc["totalCases"] == 0:
        lines.extend(
            [
                "本次未发现可执行用例，状态：**已完成**。" + tc_duration,
                "",
                f"阶段四文档 {tc['stage4Docs']} 份均通过规范校验，但用例数为 0；"
                "本次不生成通过率、图表或明细。",
                "",
            ]
        )
        return lines

    meta = data["meta"]
    rate = tc["passed"] / tc["totalCases"] * 100
    executed_total = int(tc["passed"]) + int(tc["failed"])
    executed_rate_text = (
        _rate_text(tc["passed"] / executed_total * 100) if executed_total > 0 else "-"
    )
    created = tc["createdObjects"]
    retained = tc["retainedObjects"]
    removed = max(0, created - retained)
    extra = [
        f"{tc['blocked']} 阻塞" if tc["blocked"] else "",
        f"{tc['notRun']} 未执行" if tc["notRun"] else "",
    ]
    extra = [item for item in extra if item]
    tc_cases = tc["cases"]
    tc_header = "| 用例 | 归属文档 | 需求 | 优先级 | 场景与结果说明 | 负责人 | 测试数据 | 状态 | 证据 |"
    tc_divider = "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"
    lines.extend(
        [
            "### 执行范围与结果",
            "",
            "阶段四文档全部用例由 ego-browser 真实执行；测试对象仅经业务 API 创建并保留。"
            + tc_duration,
            "",
            "| 项目 | 结果 |",
            "| --- | --- |",
            f"| 阶段四文档 | {tc['stage4Docs']} 份 · {tc['plannedCases']} 条用例 |",
            f"| 用例总数 | {tc['totalCases']} 条（无优先级筛选） |",
            f"| TC 通过率 | **{_rate_text(rate)}** · {tc['passed']} 通过 / {tc['failed']} 失败"
            f" / {tc['blocked']} 阻塞 / {tc['notRun']} 未执行"
            + " |",
            f"| 已执行通过率 | {executed_rate_text} · {tc['passed']} 通过 / "
            f"{executed_total} 已执行（不含阻塞与未执行） |",
            f"| API 造数 | {tc['apiCapabilities']} 个 API · 创建 {created} 个对象 · "
            f"保留 {retained} · 移除 {removed} · 直接写库 {tc['directWrites']} 次 |",
            f"| 执行证据 | {tc['screenshots']} 张截图 · {tc['readOnlyAssertions']} 次只读断言 |",
            f"| TaskSpace 会话 | `{_table_cell(tc['session'])}` |",
            f"| 测试数据前缀 | `{_table_cell(tc['objectPrefix'])}` |",
            f"| 证据目录 | `{_table_cell(tc['evidencePath'])}` |",
            f"| 造数与兜底补充 | 复用已有对象 {int(tc.get('reusedObjects') or 0)} 个 · "
            f"DB 只读兜底 {int(tc.get('dbFallbackCases') or sum(1 for c in tc_cases if c.get('dbFallbackUsed')))} 条 · "
            f"经历造数重跑 {int(tc.get('retriedCases') or sum(1 for c in tc_cases if int(c.get('repairAttempts') or 0) > 0))} 条 · "
            f"业务修正累计 {int(tc.get('repairAttemptsTotal') or 0)} 次 |",
            "",
            "### 用例执行明细",
            "",
            tc_header,
            tc_divider,
        ]
    )
    status_label = {
        "passed": "通过",
        "failed": "失败",
        "blocked": "阻塞",
        "not_run": "未执行",
    }
    default_notes = {
        "passed": "实际结果与阶段四预期一致",
        "failed": "实际结果与阶段四预期不一致",
        "blocked": "执行前置未满足，未形成有效断言",
        "not_run": "本次未进入执行",
    }
    for case in tc_cases:
        status = case["status"]
        note = case.get("note") or default_notes[status]
        row_cells = [
            _table_cell(case["id"]),
            _table_cell(_tc_document_short_name(case.get("documentPath"))),
            _table_cell(" / ".join(case["requirements"])),
            _table_cell(case["priority"]),
            _table_cell(f"{case['title']}；{note}"),
            _table_cell(_tc_case_owner_label(case, meta)),
            _table_cell(case["data"]),
            _md_tc_status_label(case, status_label[status]),
            _table_cell(_tc_screenshot_label_text(case)),
        ]
        lines.append("| " + " | ".join(row_cells) + " |")
    extra_detail_lines = _markdown_tc_extra_details(tc_cases)
    if extra_detail_lines:
        lines.extend(extra_detail_lines)
    lines.append("")
    return lines


def render_markdown(data: dict[str, Any]) -> str:
    meta = data["meta"]
    requirements = meta["requirements"]
    issues = _sort_issues(list(data["issues"]))
    documents = data["documents"]
    source_documents = data["sourceDocuments"]
    doc_issues = [issue for issue in issues if issue["area"] == "doc"]
    code_issues = [issue for issue in issues if issue["area"] == "code"]
    total_issues = len(issues)
    decision_count = sum(1 for issue in issues if issue.get("needsDecision"))
    changed_repos = sum(1 for repo in meta["repos"] if repo.get("changed"))
    total_doc_count = len(documents) + len(source_documents)
    stages_present = [
        stage for stage in STAGES if any(doc["stage"] == stage for doc in documents)
    ]
    ut_execution = data["execution"]["ut"]
    tc_execution = data["execution"]["tc"]
    if ut_execution["status"] == "COMPLETED" and isinstance(data.get("utData"), dict):
        ut_aggregate = data["utData"]["aggregate"]
        ut_summary = (
            f"变更行 {_rate_text(_count_rate(ut_aggregate.get('lineCovered'), ut_aggregate.get('lineTotal')))} · "
            f"变更分支 {_rate_text(_count_rate(ut_aggregate.get('branchCovered'), ut_aggregate.get('branchTotal')))}"
        )
        ut_note = (
            f"{len(data['utData']['modules'])} 个模块 · "
            f"{ut_aggregate['testsTotal']} 项单测 · {ut_aggregate['testsFailed']} 项失败 · "
            f"{ut_aggregate['duration']}"
        )
    else:
        ut_summary = "未生成指标"
        ut_note = _execution_status_label(ut_execution["status"])
    if tc_execution["status"] == "COMPLETED" and isinstance(data.get("tcData"), dict):
        tc = data["tcData"]
        if tc["totalCases"]:
            tc_rate = tc["passed"] / tc["totalCases"] * 100
            tc_summary = _rate_text(tc_rate)
            tc_note = (
                f"{tc['totalCases']} 条用例 · {tc['passed']} 通过 · "
                f"{tc['failed']} 失败"
            )
        else:
            tc_summary = "无可执行用例"
            tc_note = f"{tc['stage4Docs']} 份阶段四文档 · 0 条用例"
    else:
        tc_summary = "未生成指标"
        tc_note = _execution_status_label(tc_execution["status"])
    lines: list[str] = []
    lines.append(f"# {meta['requirementKey']} AI审查报告")
    lines.append("")
    execution_combo = _execution_combo(data["execution"])
    tag = meta.get("reportTag") or f"V6 · {execution_combo}"
    lines.append("> Cumora · 需求评审" + (f" · {tag}" if tag else ""))
    lines.append("")
    lines.append("| 项目 | 内容 |")
    lines.append("| --- | --- |")
    lines.append(f"| 端 / 模块 | {_table_cell(render_scope_summary(data))} |")
    lines.append(f"| 评审时间 | {_table_cell(meta['reviewTime'])} |")
    lines.append(
        f"| 评审耗时 | {_table_cell(_chinese_duration_text(_timing_seconds(data, 'totalSeconds')))} |"
    )
    lines.append(
        f"| 覆盖范围 | {total_doc_count} 份文档 · {changed_repos} 仓库 · "
        f"{meta['commits']} 提交 · {meta['files']} 文件 |"
    )
    lines.append(f"| 执行组合 | {execution_combo} |")
    lines.append("")
    lines.append("## 01 审查概览")
    lines.append("")
    lines.append("文档质量与代码质量评审的数据汇总，支持单需求与多需求自动适配。")
    lines.append("")
    lines.append("| 指标 | 数值 | 说明 |")
    lines.append("| --- | --- | --- |")
    lines.append(
        f"| 需求数量 | **{len(requirements)} 个** | {_table_cell(_requirement_ids_note(requirements))} |"
    )
    lines.append(
        f"| 评审问题 | **{total_issues} 项** | 文档质量 {len(doc_issues)} 项 · 代码质量 {len(code_issues)} 项 |"
    )
    lines.append(
        f"| 需人工决策 | **{decision_count} 项** | 需确认业务口径、归属或数据策略 |"
    )
    lines.append(
        f"| UT覆盖率 | **{_table_cell(ut_summary)}** | {_table_cell(ut_note)} |"
    )
    lines.append(
        f"| TC通过率 | **{_table_cell(tc_summary)}** | {_table_cell(tc_note)} |"
    )
    lines.append("")
    lines.append("### 严重度分布")
    lines.append("")

    is_multi = len(requirements) > 1
    if is_multi:
        lines.append(
            "按需求堆叠（主需求归属：跨需求问题计入其首个需求，保证图表总数与评审问题总数一致）。"
        )
        lines.append("")
        headers = ["严重度"] + [str(item["id"]) for item in requirements] + ["合计"]
        lines.append("| " + " | ".join(headers) + " |")
        lines.append(
            "| --- | " + " | ".join("---:" for _ in requirements) + " | ---: |"
        )
        for severity in SEVERITIES:
            row = [f"{severity} {SEVERITY_NAMES[severity]}"]
            for requirement in requirements:
                req_id = str(requirement["id"])
                count = sum(
                    1
                    for issue in issues
                    if issue["severity"] == severity
                    and str(issue["requirements"][0]) == req_id
                )
                row.append(str(count))
            total = sum(1 for issue in issues if issue["severity"] == severity)
            row.append(str(total))
            lines.append("| " + " | ".join(row) + " |")
        total_row = ["**合计**"]
        for requirement in requirements:
            req_id = str(requirement["id"])
            total_row.append(
                str(
                    sum(
                        1
                        for issue in issues
                        if str(issue["requirements"][0]) == req_id
                    )
                )
            )
        total_row.append(str(total_issues))
        lines.append("| " + " | ".join(total_row) + " |")
        lines.append("")
        for requirement in requirements:
            req_id = str(requirement["id"])
            count = sum(
                1 for issue in issues if str(issue["requirements"][0]) == req_id
            )
            lines.append(f"- {req_id}：{requirement['title']}（主需求归属 {count} 项）")
    else:
        lines.append("按严重度分布。")
        lines.append("")
        lines.append("| 严重度 | 问题数 | 占全部 |")
        lines.append("| --- | ---: | ---: |")
        for severity in SEVERITIES:
            count = sum(1 for issue in issues if issue["severity"] == severity)
            lines.append(
                f"| {severity} {SEVERITY_NAMES[severity]} | {count} | {_js_pct(count, total_issues)} |"
            )
        if requirements:
            requirement = requirements[0]
            lines.append("")
            lines.append(
                f"- {requirement['id']}：{requirement['title']}（主需求归属 {total_issues} 项）"
            )
    lines.append("")
    lines.append("### 评审区域构成")
    lines.append("")
    lines.append("| 评审区域 | 问题数 | 占全部 | P0 | P1 | P2 | P3 |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for area, label, area_issues in (
        ("doc", "文档质量", doc_issues),
        ("code", "代码质量", code_issues),
    ):
        counts = [
            sum(1 for issue in area_issues if issue["severity"] == severity)
            for severity in SEVERITIES
        ]
        lines.append(
            f"| {label} | {len(area_issues)} | {_js_pct(len(area_issues), total_issues)} | "
            + " | ".join(str(value) for value in counts)
            + " |"
        )
    lines.append("")
    lines.append("## 02 评审问题")
    lines.append("")
    lines.append(
        "统一列出文档与代码问题，按严重度从高到低分组；每个问题包含列表概览与完整详情。"
        + _duration_suffix_text(_timing_seconds(data, "issuesSeconds"))
    )
    lines.append("")

    if not issues:
        lines.append("当前未记录评审问题。")
        lines.append("")
    else:
        for severity in SEVERITIES:
            group = [issue for issue in issues if issue["severity"] == severity]
            if not group:
                continue
            lines.append(f"### {severity} {SEVERITY_NAMES[severity]}（{len(group)} 项）")
            lines.append("")
            lines.append("| 编号 | 需求 | 需人工决策 | 区域 / 类别 | 问题与影响 | 负责人 |")
            lines.append("| --- | --- | --- | --- | --- | --- |")
            for issue in group:
                if issue["area"] == "doc":
                    category = f"{issue['stage']} · {issue['evidenceLevel']}"
                else:
                    category = issue["perspective"]
                lines.append(
                    "| "
                    + " | ".join(
                        [
                            _table_cell(issue["id"]),
                            _table_cell(" / ".join(issue["requirements"])),
                            "是" if issue["needsDecision"] else "否",
                            _table_cell(f"{AREA_LABEL[issue['area']]} / {category}"),
                            _table_cell(
                                f"**{issue['title']}**；影响：{issue['impact']}"
                            ),
                            _table_cell(_owner_label(issue, meta)),
                        ]
                    )
                    + " |"
                )
            lines.append("")
        lines.append("### 问题详情")
        lines.append("")
        for severity in SEVERITIES:
            group = [issue for issue in issues if issue["severity"] == severity]
            if not group:
                continue
            lines.append(f"#### {severity} {SEVERITY_NAMES[severity]}")
            lines.append("")
            for issue in group:
                lines.extend(_markdown_issue_detail(issue, meta))
    lines.extend(_markdown_ut_section(data))
    lines.extend(_markdown_tc_section(data))
    lines.append("## 05 评审范围")
    lines.append("")
    lines.append("文档评审覆盖源需求与阶段一至四，代码评审按四个视角汇总。")
    lines.append("")
    lines.append("### 文档评审范围")
    lines.append("")
    doc_summary = f"{len(stages_present)} 个阶段 · {len(documents)} 份阶段文档"
    if source_documents:
        doc_summary += f" + {len(source_documents)} 份源需求"
    lines.append(doc_summary)
    lines.append("")
    if source_documents:
        lines.append("#### 源需求 · 输入文档")
        lines.append("")
        lines.append(f"源需求文档 · {len(source_documents)} 份")
        lines.append("")
        lines.append("| 文档 | 路径 | 需求 |")
        lines.append("| --- | --- | --- |")
        for doc in source_documents:
            lines.append(
                f"| {_table_cell(doc['name'])} | {_markdown_code(doc['path'])} | "
                f"{_table_cell(' / '.join(doc['requirements']))} |"
            )
        lines.append("")
    for stage in stages_present:
        stage_docs = [doc for doc in documents if doc["stage"] == stage]
        stage_issues = source_stage_issues(doc_issues, stage)
        stage_no, stage_name = stage.split("-", 1)
        lines.append(f"#### {stage_no} · {stage_name}")
        lines.append("")
        if len(stage_docs) > 1:
            mode = f"分需求文档 · {len(stage_docs)} 份"
        elif len(stage_docs[0]["requirements"]) > 1:
            mode = "共用文档 · 1 份"
        else:
            mode = "单需求文档"
        top = highest_severity(stage_issues)
        if stage_issues and top:
            issue_summary = (
                f"{len(stage_issues)} 项问题｜最高 {top} {SEVERITY_NAMES[top]}"
            )
        else:
            issue_summary = "未记录问题"
        lines.append(f"- **文档口径**：{mode}｜{issue_summary}")
        lines.append("")
        lines.append("| 文档 | 路径 | 需求 |")
        lines.append("| --- | --- | --- |")
        for doc in stage_docs:
            lines.append(
                f"| {_table_cell(doc['name'])} | {_markdown_code(doc['path'])} | "
                f"{_table_cell(' / '.join(doc['requirements']))} |"
            )
        lines.append("")
    lines.append("### 代码评审范围")
    lines.append("")
    lines.append(
        f"{changed_repos} / {len(meta['repos'])} 仓有变更 · {meta['commits']} 提交 · {meta['files']} 文件"
    )
    lines.append("")
    lines.append("#### 审查视角")
    lines.append("")
    lines.append("| 视角 | 问题数 | 占全部代码问题 | 最高严重度 | 严重度构成 |")
    lines.append("| --- | ---: | ---: | --- | --- |")
    for index, perspective in enumerate(PERSPECTIVES, start=1):
        view_issues = [
            issue for issue in code_issues if issue.get("perspective") == perspective
        ]
        top = highest_severity(view_issues)
        top_text = f"最高 {top} {SEVERITY_NAMES[top]}" if top else "—"
        breakdown_parts = []
        for severity in SEVERITIES:
            count = sum(1 for issue in view_issues if issue["severity"] == severity)
            if count:
                breakdown_parts.append(f"{severity} ×{count}")
        breakdown = " · ".join(breakdown_parts) if breakdown_parts else "未记录问题"
        lines.append(
            f"| {index} {perspective} | {len(view_issues)} 项问题 | "
            f"{_js_pct(len(view_issues), len(code_issues))} | {top_text} | {breakdown} |"
        )
    lines.append("")
    lines.append(
        f"> 占比 = 该视角问题数 / 全部代码质量问题数（{len(code_issues)} 项）。"
    )
    lines.append("")
    lines.append("#### 需求代码范围")
    lines.append("")
    lines.append(f"{len(requirements)} 个需求 · 按需求关联统计")
    lines.append("")
    lines.append("| 需求 | 提交 | 代码文件 | 提交人 | 涉及仓库 |")
    lines.append("| --- | ---: | ---: | --- | --- |")
    for requirement in requirements:
        req_id = str(requirement["id"])
        entry = (meta.get("requirementCode") or {}).get(req_id) or {}
        committers = entry.get("committers")
        if not isinstance(committers, list) or not committers:
            fallback = (meta.get("requirementOwners") or {}).get(req_id)
            committers = [fallback] if fallback else []
        committer_text = " / ".join(str(item) for item in committers) if committers else "未指定"
        repos = [
            _markdown_code(repo)
            for repo in (entry.get("repos") or [])
            if str(repo).strip()
        ]
        repo_text = "、".join(repos) if repos else "—"
        req_label = f"{req_id} · {requirement['title']}"
        lines.append(
            f"| {_table_cell(req_label)} | "
            f"{entry.get('commits', 0)} | {entry.get('files', 0)} | "
            f"{_table_cell(committer_text)} | {_table_cell(repo_text)} |"
        )
    lines.append("")
    lines.append(
        "> 按需求分别统计关联的提交数量、代码文件、提交人与仓库；"
        "同一提交同时服务多个需求时会在各需求下分别计入，因此各需求之和可能大于报告顶部去重后的总数。"
    )
    lines.append("")
    lines.append("#### 范围信息")
    lines.append("")
    lines.append("##### 评审判据")
    lines.append("")
    lines.append(
        f"- 提交代码：{changed_repos} 仓 · {meta['commits']} 提交 · {meta['files']} 文件"
    )
    lines.append(f"- 源需求：{len(source_documents)} 份")
    for stage in stages_present:
        stage_docs = [doc for doc in documents if doc["stage"] == stage]
        stage_no, stage_name = stage.split("-", 1)
        lines.append(f"- {stage_no} {stage_name}：{len(stage_docs)} 份")
    lines.append("")
    if source_documents:
        source_names = "、".join(doc["name"] for doc in source_documents)
        lines.append(
            f"源需求文档：{source_names}；阶段一至阶段四文档明细见“文档评审范围”。"
        )
    else:
        lines.append("未提供源需求文档；阶段一至阶段四文档明细见左侧“文档评审范围”。")
    lines.append("")
    lines.append("##### 仓库与快照")
    lines.append("")
    changed_list = []
    unchanged_list = []
    for repo in meta["repos"]:
        repo_label = f"{repo['name']}@{repo['sha']}"
        if repo.get("changed"):
            changed_list.append(_markdown_code(repo_label))
        else:
            unchanged_list.append(_markdown_code(repo_label))
    lines.append(f"- **有变更**：{'、'.join(changed_list) if changed_list else '—'}")
    lines.append(f"- **未变更基线**：{'、'.join(unchanged_list) if unchanged_list else '—'}")
    lines.append("")
    lines.append("##### 覆盖范围")
    lines.append("")
    lines.append(meta["scopeNote"])
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("Cumora 需求审查 · v6 固定报告模板")
    lines.append("")
    lines.append(meta.get("footerNote") or "本报告仅呈现审查数据，最终处置由人工判断。")
    return "\n".join(lines).rstrip() + "\n"


def _markdown_issue_detail(issue: dict[str, Any], meta: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    severity = issue["severity"]
    decision_tag = "需人工决策：是" if issue["needsDecision"] else "无需人工决策"
    lines.append(f"##### {issue['id']} · {issue['title']}")
    lines.append("")
    lines.append(
        f"- **标签**：{severity} {SEVERITY_NAMES[severity]} · {decision_tag} · "
        f"{AREA_LABEL[issue['area']]} · {issue['id']}"
    )
    lines.append(f"- **涉及需求**：{' / '.join(issue['requirements'])}")
    lines.append(f"- **负责人**：{_owner_detail(issue, meta)}")
    lines.append(f"- **评审区域**：{AREA_LABEL[issue['area']]}")
    if issue["area"] == "doc":
        lines.append(f"- **文档阶段**：{issue['stage']}")
    else:
        lines.append(f"- **审查视角**：{issue['perspective']}")
    lines.append(
        f"- **审查维度**：{' / '.join(issue.get('dimensions') or []) or '—'}"
    )
    related = issue.get("relatedPerspectives") or []
    if related:
        lines.append(f"- **关联视角**：{' / '.join(related)}")
    if issue["area"] == "doc":
        lines.append(f"- **证据等级**：{issue['evidenceLevel']}")
    else:
        lines.append(f"- **涉及仓库**：{_markdown_code(issue['repo'])}")
    lines.append(f"- **评审角色**：{issue['recorder']}")
    lines.append(f"- **问题描述**：{issue['description']}")
    lines.append(f"- **影响**：{issue['impact']}")
    lines.append(f"- **建议动作**：{issue['recommendation']}")
    lines.append("- **证据与引用**：")
    for item in issue.get("evidence") or []:
        ref = _markdown_code(item["ref"])
        lines.append(f"  - {ref}：“{item['quote']}”")
    lines.append("")
    prompt_title = (
        "AI 决策辅助修复提示词" if issue["needsDecision"] else "AI 修复提示词"
    )
    lines.append(f"###### {prompt_title}")
    lines.append("")
    lines.append("```text")
    lines.append(build_ai_prompt(issue))
    lines.append("```")
    lines.append("")
    return lines


def render_html(data: dict[str, Any], *, data_dir_name: str = "") -> str:
    template_path = TEMPLATE_DIR / "report.template.html"
    css_path = TEMPLATE_DIR / "report.v6.css"
    js_path = TEMPLATE_DIR / "report.v6.js"
    for asset in (template_path, css_path, js_path):
        if not asset.is_file():
            raise ReviewError(f"HTML template asset not found: {asset}")
    template = template_path.read_text(encoding="utf-8")
    marker = "__REPORT_DATA__"
    if template.count(marker) != 1:
        raise ReviewError("HTML template must contain exactly one __REPORT_DATA__ placeholder")
    for asset_marker in ("/* __V6_CSS__ */", "/* __V6_JS__ */"):
        if template.count(asset_marker) != 1:
            raise ReviewError(
                f"HTML template must contain exactly one {asset_marker} placeholder"
            )
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    html = template
    html = html.replace(
        "/* __V6_CSS__ */",
        css_path.read_text(encoding="utf-8").strip(),
        1,
    )
    html = html.replace(
        "/* __V6_JS__ */",
        f"const TC_DATA_DIR_NAME = {json.dumps(str(data_dir_name), ensure_ascii=False)};\n"
        + js_path.read_text(encoding="utf-8").strip(),
        1,
    )
    html = html.replace(marker, payload, 1)
    return html


def validate_and_render_report(
    data: dict[str, Any],
    *,
    manifest: dict[str, Any] | None = None,
    change_set: dict[str, Any] | None = None,
    docs_index: dict[str, Any] | None = None,
    tc_plan: dict[str, Any] | None = None,
    run_dir: Path | None = None,
    extra_allowed_doc_paths: set[str] | None = None,
) -> tuple[str, str]:
    errors = validate_report_data(
        data,
        manifest=manifest,
        change_set=change_set,
        docs_index=docs_index,
        tc_plan=tc_plan,
        run_dir=run_dir,
        extra_allowed_doc_paths=extra_allowed_doc_paths,
    )
    if errors:
        raise ReviewError("report-data validation failed: " + "; ".join(errors))
    return render_html(data), render_markdown(data)
