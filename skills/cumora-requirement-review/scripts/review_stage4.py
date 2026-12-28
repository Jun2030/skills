#!/usr/bin/env python3
"""Parse, validate and compile stage-four test-case documents for v6."""

from __future__ import annotations

import ast
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from review_common import parse_front_matter, resolve_snapshot_relative_path


VERSION_HEADERS = ["文档版本", "更新时间", "变更内容", "新增", "修改", "删除"]
CASE_HEADERS = [
    "用例编号",
    "功能模块",
    "所属需求",
    "用例标题",
    "优先级",
    "前置条件",
    "测试数据",
    "操作步骤",
    "预期结果",
]
VERSION_RE = re.compile(r"^V(\d+)\.(\d+)\.(\d+)$")
TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")
CASE_ID_RE = re.compile(r"^TC-\d{3,}$")
REQUIREMENTS_RE = re.compile(r"^\d+(?:、\d+)*$")
LIST_ITEM_RE = re.compile(r"^\d+\.\s+\S")
SEPARATOR_RE = re.compile(r"^:?-{3,}:?$")
ATX_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)(?:\s+#+)?\s*$")
FORBIDDEN_OVERRIDE_RE = re.compile(r"(?:归档校正|口径修正)")
FORBIDDEN_HEADING_RE = re.compile(r"(?:执行结果|截图|归档校正|口径修正)")


def _canonical_sha256(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def normalize_document_path(value: Any, *, label: str = "documentPath") -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 必须是非空相对路径")
    raw = value.strip()
    if "\x00" in raw or "//" in raw:
        raise ValueError(f"{label} 含无效路径字符")
    normalized = raw.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise ValueError(f"{label} 必须是相对仓库路径")
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"{label} 含无效路径片段")
    return normalized


def case_ref(document_path: str, case_id: str) -> str:
    return f"{case_id}（{document_path}）"


def _front_matter_line_offset(text: str) -> int:
    if not text.startswith("---"):
        return 0
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return 0
    end = next(
        (index for index in range(1, len(lines)) if lines[index].strip() == "---"),
        None,
    )
    return 0 if end is None else end + 1


def _is_forbidden_heading(title: str) -> bool:
    normalized = re.sub(r"\s+", "", title)
    if FORBIDDEN_HEADING_RE.search(normalized):
        return True
    return "日志" in normalized and normalized != "版本变更日志"


def _is_separator_row(cells: Sequence[str]) -> bool:
    return bool(cells) and all(SEPARATOR_RE.match(cell.strip()) for cell in cells)


def _split_table_row(line: str) -> list[str]:
    value = line.strip()
    if value.startswith("|"):
        value = value[1:]
    if value.endswith("|") and not value.endswith("\\|"):
        value = value[:-1]
    cells: list[str] = []
    current: list[str] = []
    escaped = False
    for char in value:
        if escaped:
            current.append(char)
            escaped = False
            continue
        if char == "\\":
            escaped = True
            current.append(char)
            continue
        if char == "|":
            cells.append("".join(current).strip())
            current = []
            continue
        current.append(char)
    if escaped:
        current.append("\\")
    cells.append("".join(current).strip())
    return [cell.replace("\\|", "|") for cell in cells]


def _section_lines(lines: Sequence[str], title: str) -> tuple[list[tuple[int, str]], int | None]:
    start: int | None = None
    collected: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        if line.strip() == f"## {title}":
            if start is not None:
                return collected, -1
            start = index
            continue
        if start is not None and re.match(r"^#{1,2}\s+", line):
            break
        if start is not None:
            collected.append((index + 1, line))
    return collected, start


def _parse_table(
    section: Sequence[tuple[int, str]],
    *,
    document_path: str,
    table_name: str,
) -> tuple[str, list[str], list[tuple[int, list[str]]], list[dict[str, Any]]]:
    errors: list[dict[str, Any]] = []
    table_lines = [
        (line_number, line)
        for line_number, line in section
        if line.strip().startswith("|")
    ]
    if len(table_lines) < 2:
        errors.append(
            {
                "code": "DOC_SCHEMA_INVALID",
                "path": document_path,
                "line": table_lines[0][0] if table_lines else None,
                "message": f"{table_name}缺少 Markdown 表格。",
            }
        )
        return "", [], [], errors
    header = _split_table_row(table_lines[0][1])
    separator = _split_table_row(table_lines[1][1])
    if len(header) != len(separator) or not _is_separator_row(separator):
        errors.append(
            {
                "code": "DOC_SCHEMA_INVALID",
                "path": document_path,
                "line": table_lines[1][0],
                "message": f"{table_name}表头分隔行无效。",
            }
        )
    rows: list[tuple[int, list[str]]] = []
    for line_number, line in table_lines[2:]:
        cells = _split_table_row(line)
        rows.append((line_number, cells))
    return "", header, rows, errors


def _validate_ordered_list(
    value: str,
    *,
    field: str,
    line_number: int,
    path: str,
    errors: list[dict[str, Any]],
) -> None:
    if re.search(r"<br\s*/?>", value, re.IGNORECASE):
        if re.search(r"<br\s*/?>", value, re.IGNORECASE):
            wrong = [
                item
                for item in re.findall(r"<br[^>]*>", value, re.IGNORECASE)
                if item != "<br>"
            ]
            if wrong:
                errors.append(
                    {
                        "code": "DOC_SCHEMA_INVALID",
                        "path": path,
                        "line": line_number,
                        "message": f"{field}只能使用小写 <br>。",
                    }
                )
    segments = value.split("<br>")
    while segments and not segments[0].strip():
        segments.pop(0)
    if not segments or any(not segment.strip() for segment in segments):
        errors.append(
            {
                "code": "DOC_SCHEMA_INVALID",
                "path": path,
                "line": line_number,
                "message": f"{field}必须使用非空的有序列表。",
            }
        )
        return
    for index, segment in enumerate(segments, start=1):
        expected_prefix = f"{index}. "
        if not LIST_ITEM_RE.match(segment.strip()) or not segment.strip().startswith(
            expected_prefix
        ):
            errors.append(
                {
                    "code": "DOC_SCHEMA_INVALID",
                    "path": path,
                    "line": line_number,
                    "message": f"{field}第 {index} 项必须以“{index}. ”开头。",
                }
            )


def _validate_test_data(
    value: str,
    *,
    line_number: int,
    path: str,
    errors: list[dict[str, Any]],
) -> None:
    if re.search(r"<br\s*/?>", value, re.IGNORECASE):
        wrong = [
            item
            for item in re.findall(r"<br[^>]*>", value, re.IGNORECASE)
            if item != "<br>"
        ]
        if wrong:
            errors.append(
                {
                    "code": "DOC_SCHEMA_INVALID",
                    "path": path,
                    "line": line_number,
                    "message": "测试数据只能使用小写 <br>。",
                }
            )
    segments = [segment.strip() for segment in value.split("<br>")]
    while segments and not segments[0]:
        segments.pop(0)
    if not segments or any(not segment for segment in segments):
        errors.append(
            {
                "code": "DOC_SCHEMA_INVALID",
                "path": path,
                "line": line_number,
                "message": "测试数据不能为空。",
            }
        )
        return
    for segment in segments:
        if not re.match(r"^[^：：\d][^：：]*[：：].+$", segment):
            errors.append(
                {
                    "code": "DOC_SCHEMA_INVALID",
                    "path": path,
                    "line": line_number,
                    "message": "测试数据必须按“字段：取值”书写，且不使用编号。",
                }
            )


def _parse_requirements(
    raw: str,
) -> tuple[list[str], str | None]:
    value = raw.strip()
    if not REQUIREMENTS_RE.fullmatch(value):
        return [], "所属需求必须是按数值升序、用顿号分隔的需求号。"
    values = value.split("、")
    numbers = [int(item) for item in values]
    if numbers != sorted(numbers) or len(numbers) != len(set(numbers)):
        return [], "所属需求必须去重并按数值升序排列。"
    return values, None


def _parse_version_rows(
    *,
    document_path: str,
    rows: Sequence[tuple[int, list[str]]],
    errors: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    versions: list[dict[str, Any]] = []
    semantic_versions: list[tuple[int, int, int]] = []
    for line_number, cells in rows:
        if len(cells) != len(VERSION_HEADERS):
            errors.append(
                {
                    "code": "DOC_SCHEMA_INVALID",
                    "path": document_path,
                    "line": line_number,
                    "message": f"版本变更日志应为 {len(VERSION_HEADERS)} 列，实际 {len(cells)} 列。",
                }
            )
            continue
        version, updated, summary, added, modified, deleted = cells
        match = VERSION_RE.fullmatch(version)
        if not match:
            errors.append(
                {
                    "code": "DOC_SCHEMA_INVALID",
                    "path": document_path,
                    "line": line_number,
                    "message": f"文档版本格式无效: {version!r}。",
                }
            )
        else:
            semantic_versions.append(tuple(int(part) for part in match.groups()))
        if not TIME_RE.fullmatch(updated):
            errors.append(
                {
                    "code": "DOC_SCHEMA_INVALID",
                    "path": document_path,
                    "line": line_number,
                    "message": f"更新时间格式无效: {updated!r}，应为 YYYY-MM-DD HH:mm。",
                }
            )
        if not summary.strip():
            errors.append(
                {
                    "code": "DOC_SCHEMA_INVALID",
                    "path": document_path,
                    "line": line_number,
                    "message": "版本变更内容不能为空。",
                }
            )
        counts: dict[str, int] = {}
        for label, value in (("新增", added), ("修改", modified), ("删除", deleted)):
            if not re.fullmatch(r"\d+", value.strip()):
                errors.append(
                    {
                        "code": "DOC_SCHEMA_INVALID",
                        "path": document_path,
                        "line": line_number,
                        "message": f"{label}必须是非负整数。",
                    }
                )
            else:
                counts[label] = int(value.strip())
        versions.append(
            {
                "version": version,
                "updated": updated,
                "summary": summary,
                "added": counts.get("新增"),
                "modified": counts.get("修改"),
                "deleted": counts.get("删除"),
            }
        )
    if not versions:
        errors.append(
            {
                "code": "DOC_SCHEMA_INVALID",
                "path": document_path,
                "line": None,
                "message": "版本变更日志没有有效版本行。",
            }
        )
        return versions
    if semantic_versions != sorted(semantic_versions, reverse=True):
        errors.append(
            {
                "code": "DOC_SCHEMA_INVALID",
                "path": document_path,
                "line": None,
                "message": "版本变更日志必须从新到旧排列。",
            }
        )
    if not semantic_versions:
        errors.append(
            {
                "code": "DOC_SCHEMA_INVALID",
                "path": document_path,
                "line": None,
                "message": "版本变更日志没有可识别的语义版本，无法校验 V1.0.0 首版。",
            }
        )
    elif semantic_versions[-1] != (1, 0, 0):
        errors.append(
            {
                "code": "DOC_SCHEMA_INVALID",
                "path": document_path,
                "line": None,
                "message": "版本变更日志的首版必须是 V1.0.0。",
            }
        )
    return versions


def parse_stage4_document(
    path: Path,
    *,
    relative_path: str,
    target_requirements: Sequence[str],
) -> dict[str, Any]:
    errors: list[dict[str, Any]] = []
    text = path.read_text(encoding="utf-8")
    metadata, body = parse_front_matter(text)
    body_offset = _front_matter_line_offset(text)
    if not metadata:
        errors.append(
            {
                "code": "DOC_SCHEMA_INVALID",
                "path": relative_path,
                "line": 1,
                "message": "缺少有效的 front-matter。",
            }
        )
    raw_requirements = metadata.get("requirements")
    if not isinstance(raw_requirements, list) or not raw_requirements:
        errors.append(
            {
                "code": "DOC_SCHEMA_INVALID",
                "path": relative_path,
                "line": None,
                "message": "front-matter requirements 必须是非空字符串数组。",
            }
        )
        document_requirements: list[str] = []
    else:
        document_requirements = [str(item).strip() for item in raw_requirements]
        if any(not item.isdigit() for item in document_requirements):
            errors.append(
                {
                    "code": "DOC_SCHEMA_INVALID",
                    "path": relative_path,
                    "line": None,
                    "message": "front-matter requirements 只能包含需求号。",
                }
            )
    lines = [""] * body_offset + body.splitlines()
    first_content = next(
        ((index + 1, line.strip()) for index, line in enumerate(lines) if line.strip()),
        (None, ""),
    )
    if first_content[1] != "# 阶段四-测试用例文档":
        errors.append(
            {
                "code": "DOC_SCHEMA_INVALID",
                "path": relative_path,
                "line": first_content[0],
                "message": "正文首个标题必须是“# 阶段四-测试用例文档”。",
            }
        )

    version_section, version_start = _section_lines(lines, "版本变更日志")
    if version_start == -1:
        errors.append(
            {
                "code": "DOC_SCHEMA_INVALID",
                "path": relative_path,
                "line": None,
                "message": "版本变更日志模块只能出现一次。",
            }
        )
    elif version_start is None:
        errors.append(
            {
                "code": "DOC_SCHEMA_INVALID",
                "path": relative_path,
                "line": None,
                "message": "缺少“## 版本变更日志”模块。",
            }
        )
    _, version_header, version_rows, table_errors = _parse_table(
        version_section,
        document_path=relative_path,
        table_name="版本变更日志",
    )
    errors.extend(table_errors)
    if version_header and version_header != VERSION_HEADERS:
        errors.append(
            {
                "code": "DOC_SCHEMA_INVALID",
                "path": relative_path,
                "line": None,
                "message": "版本变更日志表头必须严格为："
                + " | ".join(VERSION_HEADERS),
            }
        )
    versions = _parse_version_rows(
        document_path=relative_path,
        rows=version_rows,
        errors=errors,
    )

    cases_section, cases_start = _section_lines(lines, "用例清单")
    if cases_start == -1:
        errors.append(
            {
                "code": "DOC_SCHEMA_INVALID",
                "path": relative_path,
                "line": None,
                "message": "用例清单模块只能出现一次。",
            }
        )
    elif cases_start is None:
        errors.append(
            {
                "code": "DOC_SCHEMA_INVALID",
                "path": relative_path,
                "line": None,
                "message": "缺少“## 用例清单”模块。",
            }
        )
    _, case_header, case_rows, case_table_errors = _parse_table(
        cases_section,
        document_path=relative_path,
        table_name="用例清单",
    )
    errors.extend(case_table_errors)
    if case_header and case_header != CASE_HEADERS:
        errors.append(
            {
                "code": "DOC_SCHEMA_INVALID",
                "path": relative_path,
                "line": None,
                "message": "用例清单表头必须严格为："
                + " | ".join(CASE_HEADERS),
            }
        )
    forbidden_line: int | None = None
    for line_number, line in enumerate(lines, start=1):
        if FORBIDDEN_OVERRIDE_RE.search(line):
            forbidden_line = line_number
            break
        heading = ATX_HEADING_RE.match(line)
        if heading and _is_forbidden_heading(heading.group(1)):
            forbidden_line = line_number
            break
    if forbidden_line is not None:
        errors.append(
            {
                "code": "DOC_SCHEMA_INVALID",
                "path": relative_path,
                "line": forbidden_line,
                "message": "正文不得包含执行结果、截图、日志或归档校正/口径修正章节。",
            }
        )

    cases: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    target_set = {str(item) for item in target_requirements}
    case_requirement_union: set[str] = set()
    for line_number, cells in case_rows:
        if len(cells) != len(CASE_HEADERS):
            errors.append(
                {
                    "code": "DOC_SCHEMA_INVALID",
                    "path": relative_path,
                    "line": line_number,
                    "message": f"用例清单应为 9 列，实际 {len(cells)} 列。",
                }
            )
            continue
        (
            case_id,
            feature_module,
            requirement_text,
            title,
            priority,
            precondition,
            test_data,
            steps,
            expected,
        ) = cells
        row_errors_before = len(errors)
        if not CASE_ID_RE.fullmatch(case_id):
            errors.append(
                {
                    "code": "DOC_SCHEMA_INVALID",
                    "path": relative_path,
                    "line": line_number,
                    "message": f"用例编号必须符合 TC-NNN: {case_id!r}。",
                }
            )
        elif case_id in seen_ids:
            errors.append(
                {
                    "code": "DOC_SCHEMA_INVALID",
                    "path": relative_path,
                    "line": line_number,
                    "message": f"用例编号在文档内重复: {case_id}。",
                }
            )
        seen_ids.add(case_id)
        for label, value in (
            ("功能模块", feature_module),
            ("用例标题", title),
            ("前置条件", precondition),
            ("测试数据", test_data),
            ("操作步骤", steps),
            ("预期结果", expected),
        ):
            if not value.strip():
                errors.append(
                    {
                        "code": "DOC_SCHEMA_INVALID",
                        "path": relative_path,
                        "line": line_number,
                        "message": f"{label}不能为空。",
                    }
                )
        requirement_ids, requirement_error = _parse_requirements(requirement_text)
        case_requirement_union.update(requirement_ids)
        if requirement_error:
            errors.append(
                {
                    "code": "DOC_SCHEMA_INVALID",
                    "path": relative_path,
                    "line": line_number,
                    "message": requirement_error,
                }
            )
        elif not set(requirement_ids).intersection(target_set):
            errors.append(
                {
                    "code": "DOC_SCHEMA_INVALID",
                    "path": relative_path,
                    "line": line_number,
                    "message": "所属需求至少包含一个本次目标需求。",
                }
            )
        if priority not in {"P0", "P1", "P2"}:
            errors.append(
                {
                    "code": "DOC_SCHEMA_INVALID",
                    "path": relative_path,
                    "line": line_number,
                    "message": f"优先级只能为 P0、P1、P2: {priority!r}。",
                }
            )
        _validate_ordered_list(
            precondition,
            field="前置条件",
            line_number=line_number,
            path=relative_path,
            errors=errors,
        )
        _validate_test_data(
            test_data,
            line_number=line_number,
            path=relative_path,
            errors=errors,
        )
        _validate_ordered_list(
            steps,
            field="操作步骤",
            line_number=line_number,
            path=relative_path,
            errors=errors,
        )
        _validate_ordered_list(
            expected,
            field="预期结果",
            line_number=line_number,
            path=relative_path,
            errors=errors,
        )
        if len(errors) == row_errors_before:
            source_fields = {
                "id": case_id,
                "featureModule": feature_module,
                "requirements": requirement_ids,
                "title": title,
                "priority": priority,
                "precondition": precondition,
                "testData": test_data,
                "steps": steps,
                "expected": expected,
            }
            cases.append(
                {
                    **source_fields,
                    "documentPath": relative_path,
                    "documentSha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                    "sourceDigest": _canonical_sha256(source_fields),
                }
            )

    if cases and document_requirements:
        missing_document_requirements = sorted(
            set(document_requirements) - case_requirement_union,
            key=int,
        )
        if missing_document_requirements:
            errors.append(
                {
                    "code": "DOC_SCHEMA_INVALID",
                    "path": relative_path,
                    "line": None,
                    "message": (
                        "用例所属需求未覆盖文档 front-matter requirements: "
                        + "、".join(missing_document_requirements)
                    ),
                }
            )

    if len(versions) == 1 and len(case_rows) != (versions[0].get("added") or 0):
        errors.append(
            {
                "code": "DOC_SCHEMA_INVALID",
                "path": relative_path,
                "line": None,
                "message": "首版版本变更日志的“新增”数量必须等于用例数。",
            }
        )
    return {
        "path": relative_path,
        "name": path.name,
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "requirements": document_requirements,
        "versions": versions,
        "cases": cases,
        "caseCount": len(cases),
        "valid": not errors,
        "errors": errors,
    }


def parse_stage4_documents(
    sekeuitest_snapshot: Path,
    stage4_documents: Sequence[Mapping[str, Any]],
    target_requirements: Sequence[str],
) -> dict[str, Any]:
    documents: list[dict[str, Any]] = []
    cases: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for entry in stage4_documents:
        raw_path = entry.get("path")
        relative_path = str(raw_path or "")
        try:
            path = resolve_snapshot_relative_path(
                sekeuitest_snapshot,
                raw_path,
                label="stage4 document path",
            )
        except (ValueError, OSError) as exc:
            errors.append(
                {
                    "code": "DOC_SCHEMA_INVALID",
                    "path": relative_path,
                    "line": None,
                    "message": f"阶段四文档路径无效: {exc}",
                }
            )
            continue
        if not path.is_file():
            errors.append(
                {
                    "code": "DOC_SCHEMA_INVALID",
                    "path": relative_path,
                    "line": None,
                    "message": "阶段四文档不存在。",
                }
            )
            continue
        parsed = parse_stage4_document(
            path,
            relative_path=relative_path,
            target_requirements=target_requirements,
        )
        documents.append(parsed)
        errors.extend(parsed["errors"])
        cases.extend(parsed["cases"])
    return {
        "valid": not errors,
        "documents": documents,
        "cases": cases,
        "errors": errors,
    }


def _normalize_actions(payload: Any) -> dict[tuple[str, str], dict[str, Any]]:
    if not isinstance(payload, dict):
        raise ValueError("tc-actions 顶层必须是对象")
    if payload.get("schemaVersion") != "6.0":
        raise ValueError("tc-actions schemaVersion 必须为 6.0")
    items = payload.get("cases")
    if not isinstance(items, list):
        raise ValueError("tc-actions cases 必须是数组")
    allowed_case_keys = {
        "id",
        "documentPath",
        "blockedReason",
        "fixtures",
        "browser",
        "apiAssertions",
        "dbAssertions",
        "dataSummary",
        "note",
    }
    result: dict[tuple[str, str], dict[str, Any]] = {}
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"tc-actions cases[{index}] 必须是对象")
        unknown = sorted(
            str(key) for key in item if key not in allowed_case_keys
        )
        if unknown:
            raise ValueError(
                f"tc-actions cases[{index}] 含未声明字段: "
                + ", ".join(unknown)
            )
        case_id = item.get("id")
        if not isinstance(case_id, str) or not CASE_ID_RE.fullmatch(case_id):
            raise ValueError(
                f"tc-actions cases[{index}].id 必须是合法用例编号"
            )
        try:
            document_path = normalize_document_path(item.get("documentPath"))
        except ValueError as exc:
            raise ValueError(f"tc-actions cases[{index}].{exc}") from exc
        case_key = (document_path, case_id)
        if case_key in result:
            raise ValueError(
                f"tc-actions 用例编号重复: {case_ref(document_path, case_id)}"
            )
        for key in ("fixtures", "browser", "apiAssertions", "dbAssertions"):
            if key in item and not isinstance(item[key], list):
                raise ValueError(
                    f"tc-actions {case_id}.{key} 必须是数组"
                )
        for key in ("blockedReason", "dataSummary"):
            if key in item and not isinstance(item[key], str):
                raise ValueError(
                    f"tc-actions {case_id}.{key} 必须是字符串"
                )
        normalized = dict(item)
        normalized["documentPath"] = document_path
        result[case_key] = normalized
    return result


def build_actions_template(parsed: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "schemaVersion": "6.0",
        "cases": [
            {
                "id": case["id"],
                "documentPath": case["documentPath"],
                "blockedReason": "",
                "fixtures": [],
                "browser": [],
                "apiAssertions": [],
                "dbAssertions": [],
                "dataSummary": "",
            }
            for case in parsed.get("cases") or []
        ],
    }


def compile_tc_plan(
    *,
    parsed: Mapping[str, Any],
    actions_payload: Any,
    run_id: str,
    requirement_key_value: str,
    generated_at: str,
    object_prefix: str,
    session_name: str,
) -> dict[str, Any]:
    source_cases: dict[tuple[str, str], dict[str, Any]] = {}
    for case in parsed.get("cases") or []:
        if not isinstance(case, dict):
            continue
        document_path = normalize_document_path(
            case.get("documentPath"),
            label="阶段四用例 documentPath",
        )
        source_cases[(document_path, str(case["id"]))] = case
    action_map = _normalize_actions(actions_payload)
    missing = sorted(set(source_cases) - set(action_map))
    extra = sorted(set(action_map) - set(source_cases))
    errors: list[str] = []
    if missing:
        errors.append(
            "tc-actions 缺少用例: "
            + ", ".join(case_ref(doc, cid) for doc, cid in missing)
        )
    if extra:
        errors.append(
            "tc-actions 含未知用例: "
            + ", ".join(case_ref(doc, cid) for doc, cid in extra)
        )
    compiled_cases: list[dict[str, Any]] = []
    for (document_path, case_id), source in source_cases.items():
        action = action_map.get((document_path, case_id)) or {}
        browser = action.get("browser") or []
        api_assertions = action.get("apiAssertions") or []
        db_assertions = action.get("dbAssertions") or []
        blocked_reason = str(action.get("blockedReason") or "").strip()
        if not browser and not api_assertions and not db_assertions and not blocked_reason:
            errors.append(
                f"{case_ref(document_path, case_id)} 未提供 browser 动作，"
                "也未说明 blockedReason"
            )
        compiled_cases.append(
            {
                "id": case_id,
                "priority": source["priority"],
                "title": source["title"],
                "requirements": source["requirements"],
                "sourceDigest": source["sourceDigest"],
                "documentPath": document_path,
                "fixtures": list(action.get("fixtures") or []),
                "browser": list(browser),
                "apiAssertions": list(action.get("apiAssertions") or []),
                "dbAssertions": list(action.get("dbAssertions") or []),
                "blockedReason": blocked_reason,
                "dataSummary": str(action.get("dataSummary") or "").strip(),
                "note": str(action.get("note") or "").strip(),
            }
        )
    if errors:
        raise ValueError("；".join(errors))
    return {
        "schemaVersion": "6.0",
        "runId": run_id,
        "requirementKey": requirement_key_value,
        "generatedAt": generated_at,
        "objectPrefix": object_prefix,
        "session": session_name,
        "documents": [
            {
                "name": document["name"],
                "path": str(document["path"]).replace("\\", "/"),
                "sha256": document["sha256"],
                "caseCount": document["caseCount"],
            }
            for document in parsed.get("documents") or []
            if isinstance(document, dict)
        ],
        "cases": compiled_cases,
    }


def validate_compiled_plan(
    plan: Mapping[str, Any],
    parsed: Mapping[str, Any],
) -> list[str]:
    errors: list[str] = []
    if plan.get("schemaVersion") != "6.0":
        errors.append("tc-plan schemaVersion 必须为 6.0")
    documents = plan.get("documents")
    if not isinstance(documents, list) or not documents:
        errors.append("tc-plan 缺少 documents")
    else:
        by_path = {
            str(doc.get("path") or "").replace("\\", "/"): doc
            for doc in parsed.get("documents") or []
            if isinstance(doc, dict)
        }
        plan_paths: set[str] = set()
        for doc in documents:
            if not isinstance(doc, dict):
                errors.append("tc-plan documents 项必须是对象")
                continue
            plan_path = str(doc.get("path") or "").replace("\\", "/")
            if plan_path in plan_paths:
                errors.append(f"tc-plan documents 含重复文档: {plan_path}")
                continue
            plan_paths.add(plan_path)
            source = by_path.get(plan_path)
            if source is None:
                errors.append(f"tc-plan 引用了未知阶段四文档: {doc.get('path')}")
            elif (
                doc.get("sha256") != source.get("sha256")
                or doc.get("caseCount") != source.get("caseCount")
            ):
                errors.append(f"阶段四文档在编译后发生变化: {doc.get('path')}")
        for source_path in sorted(set(by_path) - plan_paths):
            errors.append(f"tc-plan 缺少阶段四文档: {source_path}")
    source_cases: dict[tuple[str, str], dict[str, Any]] = {}
    for case in parsed.get("cases") or []:
        if not isinstance(case, dict):
            continue
        document_path = normalize_document_path(
            case.get("documentPath"),
            label="阶段四用例 documentPath",
        )
        source_cases[(document_path, str(case["id"]))] = case
    plan_cases = plan.get("cases")
    if not isinstance(plan_cases, list):
        return errors + ["tc-plan cases 必须是数组"]
    plan_keys: list[tuple[str, str]] = []
    resolved_cases: list[tuple[tuple[str, str], dict[str, Any]]] = []
    for index, case in enumerate(plan_cases):
        if not isinstance(case, dict):
            errors.append(f"tc-plan cases[{index}] 必须是对象")
            continue
        case_id = str(case.get("id"))
        raw_document_path = case.get("documentPath")
        if not isinstance(raw_document_path, str) or not raw_document_path.strip():
            errors.append(f"{case_id} 缺少 documentPath")
            document_path = ""
        else:
            try:
                document_path = normalize_document_path(raw_document_path)
            except ValueError as exc:
                errors.append(f"{case_id} {exc}")
                document_path = str(raw_document_path).replace("\\", "/")
        key = (document_path, case_id)
        plan_keys.append(key)
        resolved_cases.append((key, case))
    if len(plan_keys) != len(set(plan_keys)):
        errors.append("tc-plan 同一文档内用例编号重复")
    if plan_keys != list(source_cases):
        errors.append("tc-plan 必须按文档顺序覆盖全部阶段四用例")
    for key, case in resolved_cases:
        document_path, case_id = key
        source = source_cases.get(key)
        if source is None:
            continue
        reference = case_ref(document_path, case_id)
        if case.get("sourceDigest") != source.get("sourceDigest"):
            errors.append(f"{reference} 来源步骤或预期在编译后发生变化")
        browser = case.get("browser")
        blocked_reason = str(case.get("blockedReason") or "").strip()
        if not isinstance(browser, list) or (not browser and not blocked_reason):
            errors.append(f"{reference} 缺少 browser 动作或 blockedReason")
        for field in ("fixtures", "apiAssertions", "dbAssertions"):
            if not isinstance(case.get(field), list):
                errors.append(f"{reference}.{field} 必须是数组")
    return errors


def load_json_file(path: Path) -> Any:
    value = path.read_text(encoding="utf-8-sig")
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        # Keep PowerShell single-quoted YAML/JSON convenience without weakening schema.
        try:
            return ast.literal_eval(value)
        except (ValueError, SyntaxError) as exc:
            raise ValueError(f"无法解析 JSON 文件 {path}: {exc}") from exc

