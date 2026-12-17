#!/usr/bin/env python3
"""v5 report data validation and deterministic HTML/Markdown rendering."""

from __future__ import annotations

import json
import math
import re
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
    read_json,
)


SEVERITY_NAMES = {"P0": "严重", "P1": "较高", "P2": "一般", "P3": "建议"}
SEVERITY_RANK = SEVERITY_ORDER
AREA_LABEL = {"doc": "文档质量", "code": "代码质量"}
FIXED_TOP_KEYS = {"meta", "documents", "sourceDocuments", "issues"}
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
        r"(?i)\b(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token)"
        r"\s*[:=]\s*[\"']?[A-Za-z0-9._\-+/=]{8,}"
    ),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-+/=]{12,}"),
    re.compile(
        r"(?i)\b(?:mysql|postgresql|postgres|mongodb|redis|amqp|jdbc:[a-z]+)://[^\s\"']+"
    ),
    re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
]


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _js_pct(part: int, total: int) -> str:
    if not total:
        return "0%"
    return f"{int(math.floor(part / total * 100 + 0.5))}%"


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


def build_report_data(
    manifest: dict[str, Any],
    change_set: dict[str, Any],
    docs_index: dict[str, Any],
    raw_issues: list[dict[str, Any]],
    timezone_name: str,
    review_time: str,
    report_tag: str | None = None,
    footer_note: str | None = None,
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
    return {
        "meta": meta,
        "documents": documents,
        "sourceDocuments": source_documents,
        "issues": issues,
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
            _scan_sensitive(item, f"{path}.{key}", errors)


def validate_report_data(
    data: Any,
    manifest: dict[str, Any] | None = None,
    change_set: dict[str, Any] | None = None,
    docs_index: dict[str, Any] | None = None,
) -> list[str]:
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["report-data: root must be an object"]
    extra_top = sorted(set(data) - FIXED_TOP_KEYS)
    missing_top = sorted(FIXED_TOP_KEYS - set(data))
    if extra_top:
        errors.append(f"report-data: unexpected top-level fields: {', '.join(extra_top)}")
    if missing_top:
        errors.append(f"report-data: missing top-level fields: {', '.join(missing_top)}")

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
        errors.append("meta.scopeNote: must equal the fixed v5 scope note")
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
                if not set(normalized).issubset(req_set):
                    errors.append(f"documents[{index}].requirements: contains unknown requirement")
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
                if not set(normalized).issubset(req_set):
                    errors.append(
                        f"sourceDocuments[{index}].requirements: contains unknown requirement"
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
        _scan_sensitive(issue, prefix, errors)

    if not errors:
        _validate_against_run_context(
            data, errors, manifest=manifest, change_set=change_set, docs_index=docs_index
        )
    return errors


def _validate_against_run_context(
    data: dict[str, Any],
    errors: list[str],
    *,
    manifest: dict[str, Any] | None,
    change_set: dict[str, Any] | None,
    docs_index: dict[str, Any] | None,
) -> None:
    meta = data["meta"]
    req_ids = [item["id"] for item in meta["requirements"]]
    if manifest is not None:
        manifest_reqs = manifest_requirements_local(manifest)
        if req_ids != manifest_reqs:
            errors.append("meta.requirements: does not match run manifest requirements")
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


def _issue_owner_values(issue: dict[str, Any], meta: dict[str, Any]) -> list[str]:
    owners = meta.get("requirementOwners") or {}
    result: list[str] = []
    for requirement in issue.get("requirements") or []:
        value = str(owners.get(requirement) or "未指定")
        if value not in result:
            result.append(value)
    return result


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
    lines: list[str] = []
    lines.append(f"# {meta['requirementKey']} AI审查报告")
    lines.append("")
    tag = meta.get("reportTag") or ""
    lines.append("> Cumora · 需求评审" + (f" · {tag}" if tag else ""))
    lines.append("")
    lines.append("| 项目 | 内容 |")
    lines.append("| --- | --- |")
    lines.append(f"| 端 / 模块 | {_table_cell(render_scope_summary(data))} |")
    lines.append(f"| 评审时间 | {_table_cell(meta['reviewTime'])} |")
    lines.append(
        f"| 覆盖范围 | {total_doc_count} 份文档 · {changed_repos} 仓库 · "
        f"{meta['commits']} 提交 · {meta['files']} 文件 |"
    )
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
        f"| 评审文档 | **{total_doc_count} 份** | {len(stages_present)} 个阶段 · "
        f"{len(documents)} 份阶段文档 + {len(source_documents)} 份源需求 |"
    )
    lines.append(
        f"| 代码范围 | **{changed_repos}/{len(meta['repos'])} 仓有变更** | "
        f"{meta['commits']} 个提交 · {meta['files']} 个文件 |"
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
    lines.append("统一列出文档与代码问题，按严重度从高到低分组；每个问题包含列表概览与完整详情。")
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
    lines.append("## 03 评审范围")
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
    lines.append("Cumora 需求审查 · v5 固定报告模板")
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


def render_html(data: dict[str, Any]) -> str:
    template_path = TEMPLATE_DIR / "report.template.html"
    if not template_path.is_file():
        raise ReviewError(f"HTML template not found: {template_path}")
    template = template_path.read_text(encoding="utf-8")
    marker = "__REPORT_DATA__"
    if template.count(marker) != 1:
        raise ReviewError("HTML template must contain exactly one __REPORT_DATA__ placeholder")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return template.replace(marker, payload)


def validate_and_render_report(
    data: dict[str, Any],
    *,
    manifest: dict[str, Any] | None = None,
    change_set: dict[str, Any] | None = None,
    docs_index: dict[str, Any] | None = None,
) -> tuple[str, str]:
    errors = validate_report_data(
        data, manifest=manifest, change_set=change_set, docs_index=docs_index
    )
    if errors:
        raise ReviewError("report-data validation failed: " + "; ".join(errors))
    return render_html(data), render_markdown(data)
