#!/usr/bin/env python3
"""UT coverage collection and range filtering for Cumora review spec v4."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any

from review_common import (
    ReviewError,
    SKILL_ROOT,
    UT_REPOS,
    canonical_hash,
    git,
    load_config,
    load_run,
    now_iso,
    read_json,
    run,
    save_run,
    sha256_file,
    upsert_tool_run,
    write_json,
)


BACKEND_REPO = "recircle-platform"
FRONT_REPOS = ("recircle-platform-front", "recircle-business-mobile")
EMPTY_METRIC = {
    "covered": None,
    "total": None,
    "pct": None,
    "status": "not_available",
}


def _threshold_pct(pct: float, baseline: float) -> str:
    if pct >= baseline:
        return "green"
    if pct >= max(0.0, baseline - 20.0):
        return "yellow"
    return "red"


def _metric(covered: int | None, total: int | None, baseline: float) -> dict[str, Any]:
    if covered is None or total is None:
        return dict(EMPTY_METRIC)
    if total <= 0:
        return {"covered": 0, "total": 0, "pct": None, "status": "not_available"}
    pct = round(covered * 100.0 / total, 2)
    return {
        "covered": int(covered),
        "total": int(total),
        "pct": pct,
        "status": _threshold_pct(pct, baseline),
    }


def _iso_from_mtime(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")


def _repo_baseline(config: dict[str, Any], repo: str) -> float:
    raw = (config.get("coverage_baseline") or {}).get(repo, 80)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 80.0


def _empty_item(repo: str, change_set_hash: str, status: str, limitations: list[str]) -> dict[str, Any]:
    mode = "none" if status == "NO_SOURCE_CHANGES" else (
        "changed-production-lines" if repo == BACKEND_REPO else "changed-files-full"
    )
    return {
        "repo": repo,
        "mode": mode,
        "status": status,
        "change_set_hash": change_set_hash,
        "tests": None,
        "line": dict(EMPTY_METRIC),
        "branch": dict(EMPTY_METRIC),
        "raw_report": None,
        "report_sha256": None,
        "generated_at": None,
        "partial": False,
        "limitations": limitations,
        "tool_range_context": None,
        "scope_filter_ref": None,
    }


def _eligible_files(change_set: dict[str, Any], repo: str) -> list[str]:
    return sorted(
        {
            str(item.get("path") or "").replace("\\", "/")
            for item in (change_set.get("files") or [])
            if isinstance(item, dict)
            and item.get("repo") == repo
            and item.get("status") == "included"
            and item.get("reverted") is False
            and item.get("coverage_eligible") is True
            and item.get("kind") == "production_source"
            and item.get("path")
        }
    )


def _repo_snapshot(manifest: dict[str, Any], repo: str) -> tuple[Path, str]:
    for item in manifest.get("repos") or []:
        if isinstance(item, dict) and item.get("name") == repo:
            return Path(str(item.get("snapshot_path") or "")), str(item.get("snapshot_sha") or "")
    raise ReviewError(f"repository not found in manifest: {repo}")


def _repo_commits(change_set: dict[str, Any], repo: str) -> list[dict[str, Any]]:
    result = []
    for item in change_set.get("commits") or []:
        if not isinstance(item, dict):
            continue
        if item.get("repo") in (None, "", repo):
            result.append(item)
    return result


def _earliest_parent(snapshot: Path, commits: list[dict[str, Any]]) -> str | None:
    if not commits:
        return None
    rows: list[tuple[int, str]] = []
    for commit in commits:
        sha = str(commit.get("sha") or "")
        if not sha:
            continue
        value = git(snapshot, "show", "-s", "--format=%ct", sha, check=False)
        if value.isdigit():
            rows.append((int(value), sha))
    if not rows:
        return None
    rows.sort()
    earliest = rows[0][1]
    parent = git(snapshot, "rev-parse", f"{earliest}^", check=False)
    return parent or earliest


def _copy_raw(source: Path, destination: Path) -> str:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    return sha256_file(destination)


def _blame_candidate_lines(
    snapshot: Path,
    snapshot_sha: str,
    rel_path: str,
    commit_shas: set[str],
) -> list[int]:
    output = git(
        snapshot,
        "blame",
        "--line-porcelain",
        snapshot_sha,
        "--",
        rel_path,
        check=False,
    )
    lines: list[int] = []
    current_sha = ""
    current_line = 0
    for raw in output.splitlines():
        if raw.startswith("\t"):
            content = raw[1:]
            if current_sha in commit_shas and current_line > 0 and content.strip():
                lines.append(current_line)
            continue
        parts = raw.split()
        if len(parts) >= 3 and re.fullmatch(r"[0-9a-f]{40}", parts[0]) and parts[2].isdigit():
            current_sha = parts[0]
            current_line = int(parts[2])
    return sorted(set(lines))


def _parse_jacoco_report(
    xml_path: Path,
    module_rel: str,
) -> dict[tuple[str, int], bool]:
    try:
        root = ET.parse(xml_path).getroot()
    except (OSError, ET.ParseError):
        return {}
    lines: dict[tuple[str, int], bool] = {}
    for package in root.iter("package"):
        package_name = package.attrib.get("name", "")
        for sourcefile in package.findall("sourcefile"):
            relative = "/".join(
                part
                for part in (
                    module_rel,
                    "src/main/java",
                    package_name.replace("\\", "/"),
                    sourcefile.attrib.get("name", ""),
                )
                if part and part != "."
            )
            for line in sourcefile.findall("line"):
                number = line.attrib.get("nr", "")
                if not number.isdigit():
                    continue
                lines[(relative, int(number))] = int(line.attrib.get("ci", "0")) > 0
    return lines


def _collect_jacoco_reports(
    snapshot: Path,
    result_json: dict[str, Any],
    started_epoch: float,
) -> list[tuple[Path, str]]:
    reports: list[tuple[Path, str]] = []
    raw_reports = result_json.get("raw_reports") or []
    for item in raw_reports:
        if not isinstance(item, dict):
            continue
        raw_path = Path(str(item.get("path") or ""))
        if not raw_path.name.lower() == "jacoco.xml" or not raw_path.is_file():
            continue
        if raw_path.stat().st_mtime < started_epoch - 1:
            continue
        try:
            module_root = raw_path.parents[3]
            module_rel = module_root.relative_to(snapshot).as_posix()
        except (IndexError, ValueError):
            module_rel = "."
        reports.append((raw_path, module_rel))
    if not reports:
        for raw_path in sorted(snapshot.glob("**/target/site/jacoco/jacoco.xml")):
            if raw_path.stat().st_mtime < started_epoch - 1:
                continue
            try:
                module_rel = raw_path.parents[3].relative_to(snapshot).as_posix()
            except (IndexError, ValueError):
                module_rel = "."
            reports.append((raw_path, module_rel))
    return reports


def _backend_item(
    run_dir: Path,
    manifest: dict[str, Any],
    config: dict[str, Any],
    change_set: dict[str, Any],
    repo: str,
    change_set_hash: str,
    eligible: list[str],
    no_run: bool,
) -> dict[str, Any]:
    if not eligible:
        return _empty_item(repo, change_set_hash, "NO_SOURCE_CHANGES", ["无生产源码变更"])

    snapshot, snapshot_sha = _repo_snapshot(manifest, repo)
    commits = _repo_commits(change_set, repo)
    commit_shas = {str(item.get("sha") or "") for item in commits if item.get("sha")}
    target_ref = _earliest_parent(snapshot, commits)
    scope_path = run_dir / "coverage" / "platform-scope-filter.json"
    base_item = _empty_item(
        repo,
        change_set_hash,
        "not_checked",
        ["changed-production-lines：纳入变更集且快照仍存在的生产源码行"],
    )
    base_item["scope_filter_ref"] = "coverage/platform-scope-filter.json"

    if target_ref is None:
        scope = {
            "schema_version": "1.0",
            "repo": repo,
            "snapshot_sha": snapshot_sha,
            "change_set_hash": change_set_hash,
            "status": "not_checked",
            "reason": "无法确定最早纳入提交的父提交",
            "files": [],
            "totals": {"covered": None, "coverable": None, "pct": None},
        }
        write_json(scope_path, scope)
        base_item["limitations"].append("无法确定变更基线，未采用区间覆盖率")
        return base_item

    if no_run:
        scope = {
            "schema_version": "1.0",
            "repo": repo,
            "snapshot_sha": snapshot_sha,
            "change_set_hash": change_set_hash,
            "status": "not_checked",
            "reason": "no_run_requested",
            "target_ref": target_ref,
            "commit_set": sorted(commit_shas),
            "files": [],
            "totals": {"covered": None, "coverable": None, "pct": None},
        }
        write_json(scope_path, scope)
        base_item["limitations"] = ["未执行 UT（--no-run）"]
        return base_item

    changed_test_files = sorted(
        {
            str(item.get("path") or "").replace("\\", "/")
            for item in (change_set.get("files") or [])
            if isinstance(item, dict)
            and item.get("repo") == repo
            and item.get("kind") == "test"
            and item.get("status") == "included"
            and item.get("reverted") is False
            and item.get("path")
            and (snapshot / str(item.get("path"))).is_file()
        }
    )
    if not changed_test_files:
        scope = {
            "schema_version": "1.0",
            "repo": repo,
            "snapshot_sha": snapshot_sha,
            "change_set_hash": change_set_hash,
            "status": "not_checked",
            "reason": "no_related_tests_in_change_set",
            "target_ref": target_ref,
            "commit_set": sorted(commit_shas),
            "files": [],
            "totals": {"covered": None, "coverable": None, "pct": None},
        }
        write_json(scope_path, scope)
        base_item["limitations"] = ["无对应用例：change-set 中没有该仓的测试文件"]
        return base_item

    command = [
        sys.executable,
        str(SKILL_ROOT / "scripts" / "backend_quality_test.py"),
        "--repo",
        str(snapshot),
        "--",
        "evidence",
        "--target-ref",
        target_ref,
        *[
            item
            for test_file in changed_test_files
            for item in ("--test-file", test_file)
        ],
    ]
    started_epoch = datetime.now().timestamp()
    env = dict(os.environ)
    toolkit_root = str(config.get("quality_toolkit_root") or os.environ.get("SK_QUALITY_TOOLKIT_ROOT") or "")
    if not toolkit_root:
        main_repo = next(
            (
                Path(str(item.get("path") or ""))
                for item in (manifest.get("repos") or [])
                if isinstance(item, dict) and item.get("name") == repo
            ),
            Path(),
        )
        for candidate in (
            main_repo.parent / "sk-space-v1",
            main_repo.parent / "new-v1-space",
        ):
            if (candidate / "scripts" / "quality" / "validate_contract.py").is_file():
                toolkit_root = str(candidate)
                break
    if toolkit_root:
        env["SK_QUALITY_TOOLKIT_ROOT"] = str(toolkit_root)
    process = run(command, cwd=snapshot, timeout=2400, check=False, env=env)
    tool_detail = ((process.stdout or "") + "\n" + (process.stderr or "")).strip()
    write_text_file = run_dir / "coverage" / "platform-tool.log"
    write_text_file.parent.mkdir(parents=True, exist_ok=True)
    write_text_file.write_text(
        f"COMMAND: {json.dumps(command, ensure_ascii=False)}\n"
        f"EXIT: {process.returncode}\n"
        f"SK_QUALITY_TOOLKIT_ROOT: {toolkit_root}\n\n"
        f"{tool_detail}\n",
        encoding="utf-8",
    )

    result_path = snapshot / ".tmp" / "quality-test" / "result.json"
    result_json: dict[str, Any] = {}
    if result_path.is_file() and result_path.stat().st_mtime >= started_epoch - 1:
        try:
            loaded = read_json(result_path)
            if isinstance(loaded, dict):
                result_json = loaded
        except ReviewError:
            result_json = {}
    if result_json:
        _copy_raw(result_path, run_dir / "coverage" / "platform-summary.json")

    execution = result_json.get("execution") if isinstance(result_json.get("execution"), dict) else {}
    test_counts = execution.get("tests") if isinstance(execution.get("tests"), dict) else {}
    tests: dict[str, Any] | None = None
    if test_counts:
        total = int(test_counts.get("total") or 0)
        skipped = int(test_counts.get("skipped") or 0)
        tests = {
            "executed": max(0, total - skipped),
            "failed": int(test_counts.get("failed") or 0) + int(test_counts.get("errors") or 0),
            "command_exit": int(process.returncode),
        }

    raw_reports = _collect_jacoco_reports(snapshot, result_json, started_epoch)
    jacoco_lines: dict[tuple[str, int], bool] = {}
    raw_records = []
    for index, (report_path, module_rel) in enumerate(raw_reports):
        target_copy = (
            run_dir / "coverage" / "platform-jacoco.xml"
            if index == 0
            else run_dir / "coverage" / "jacoco" / f"module-{index + 1}.xml"
        )
        digest = _copy_raw(report_path, target_copy)
        raw_records.append(
            {
                "source_path": str(report_path),
                "module_rel": module_rel,
                "copy_ref": target_copy.relative_to(run_dir).as_posix(),
                "sha256": digest,
                "generated_at": _iso_from_mtime(report_path),
            }
        )
        jacoco_lines.update(_parse_jacoco_report(target_copy, module_rel))

    file_records = []
    total_covered = 0
    total_coverable = 0
    missing_files: list[str] = []
    for rel_path in eligible:
        candidate_lines = _blame_candidate_lines(snapshot, snapshot_sha, rel_path, commit_shas)
        executable_candidates = [
            line for line in candidate_lines if (rel_path, line) in jacoco_lines
        ]
        covered_lines = [
            line for line in executable_candidates if jacoco_lines[(rel_path, line)]
        ]
        present_in_jacoco = any(path == rel_path for path, _line in jacoco_lines)
        if candidate_lines and not present_in_jacoco:
            missing_files.append(rel_path)
        total_covered += len(covered_lines)
        total_coverable += len(executable_candidates)
        file_records.append(
            {
                "path": rel_path,
                "candidate_lines": candidate_lines,
                "coverable_lines": executable_candidates,
                "covered_lines": covered_lines,
                "present_in_jacoco": present_in_jacoco,
            }
        )

    raw_report_ref = "coverage/platform-jacoco.xml" if raw_records else None
    report_hash = raw_records[0]["sha256"] if raw_records else None
    generated_at = raw_records[0]["generated_at"] if raw_records else None
    limitations = ["changed-production-lines：仅统计纳入变更行与 JaCoCo 可执行行的交集"]
    status = "measured"
    partial = False
    if not raw_reports:
        status = "not_checked"
        limitations.append("本次命令未生成本次 JaCoCo XML 报告")
    elif total_coverable == 0:
        status = "NO_COVERABLE_LINES"
        limitations.append("纳入变更行中没有 JaCoCo 可执行行")
    else:
        if missing_files:
            status = "PARTIAL"
            partial = True
            limitations.append(
                "部分变更文件未出现在 JaCoCo 报告（可能未插桩或无可执行指令）："
                + ", ".join(missing_files[:10])
            )
        if (
            process.returncode != 0
            or (tests is not None and tests.get("failed", 0) > 0)
            or (tests is not None and tests.get("executed", 0) == 0)
        ):
            status = "PARTIAL"
            partial = True
            limitations.append("测试命令退出码非 0 或存在失败/未执行测试，覆盖率只能作诊断")

    line_metric = _metric(
        total_covered if status in {"measured", "PARTIAL"} else 0,
        total_coverable if status in {"measured", "PARTIAL"} else 0,
        _repo_baseline(config, repo),
    )
    if status == "not_checked":
        line_metric = dict(EMPTY_METRIC)
    pct = line_metric.get("pct")
    scope = {
        "schema_version": "1.0",
        "repo": repo,
        "snapshot_sha": snapshot_sha,
        "change_set_hash": change_set_hash,
        "status": status,
        "target_ref": target_ref,
        "command": command,
        "command_exit": int(process.returncode),
        "command_detail": tool_detail[-2000:],
        "started_at": datetime.fromtimestamp(started_epoch).astimezone().isoformat(timespec="seconds"),
        "generated_at": now_iso(),
        "commit_set": sorted(commit_shas),
        "files": file_records,
        "raw_reports": raw_records,
        "totals": {
            "covered": total_covered,
            "coverable": total_coverable,
            "pct": pct,
        },
    }
    write_json(scope_path, scope)

    range_context = result_json.get("coverage") if isinstance(result_json.get("coverage"), dict) else None
    return {
        "repo": repo,
        "mode": "changed-production-lines",
        "status": status,
        "change_set_hash": change_set_hash,
        "tests": tests,
        "line": line_metric,
        "branch": dict(EMPTY_METRIC),
        "raw_report": raw_report_ref,
        "report_sha256": report_hash,
        "generated_at": generated_at,
        "partial": partial,
        "limitations": limitations,
        "tool_range_context": range_context,
        "scope_filter_ref": "coverage/platform-scope-filter.json",
    }


def _ensure_node_modules(snapshot: Path, main_repo: Path) -> Path | None:
    link = snapshot / "node_modules"
    if link.exists():
        return None
    source = main_repo / "node_modules"
    if not source.is_dir():
        return None
    proc = run(
        ["cmd", "/c", "mklink", "/J", str(link), str(source)],
        timeout=60,
        check=False,
    )
    if proc.returncode == 0 and link.exists():
        return link
    return None


def _remove_node_modules_link(link: Path | None) -> None:
    if link is None or not link.exists():
        return
    try:
        os.rmdir(link)
    except OSError:
        pass


def _normalize_coverage_key(key: str, snapshot: Path) -> str:
    value = key.replace("\\", "/")
    snapshot_text = str(snapshot).replace("\\", "/").rstrip("/") + "/"
    if value.lower().startswith(snapshot_text.lower()):
        value = value[len(snapshot_text) :]
    else:
        match = re.search(r"(?:^|/)(src/.+)$", value, re.IGNORECASE)
        if match:
            value = match.group(1)
    return value.lstrip("./")


def _coverage_from_istanbul(
    raw: dict[str, Any],
    snapshot: Path,
    eligible: list[str],
) -> tuple[int, int, int, int, list[str], list[str]]:
    eligible_map = {item.casefold(): item for item in eligible}
    seen: set[str] = set()
    line_hits: dict[str, dict[int, int]] = {}
    branch_covered = 0
    branch_total = 0

    for raw_key, data in raw.items():
        if not isinstance(data, dict):
            continue
        rel = _normalize_coverage_key(str(raw_key), snapshot)
        canonical = eligible_map.get(rel.casefold())
        if not canonical:
            continue
        seen.add(canonical)
        statement_map = data.get("statementMap") or {}
        statement_counts = data.get("s") or {}
        per_file = line_hits.setdefault(canonical, {})
        if isinstance(statement_map, dict) and isinstance(statement_counts, dict):
            for statement_id, mapping in statement_map.items():
                if not isinstance(mapping, dict):
                    continue
                start = mapping.get("start") if isinstance(mapping.get("start"), dict) else {}
                line_number = start.get("line")
                if not isinstance(line_number, int):
                    continue
                count = int(statement_counts.get(statement_id, 0) or 0)
                per_file[line_number] = max(per_file.get(line_number, 0), count)
        branch_map = data.get("branchMap") or {}
        branch_counts = data.get("b") or {}
        if isinstance(branch_map, dict) and isinstance(branch_counts, dict):
            for branch_id, mapping in branch_map.items():
                if not isinstance(mapping, dict):
                    continue
                counts = branch_counts.get(branch_id)
                if isinstance(counts, list):
                    branch_total += len(counts)
                    branch_covered += sum(1 for count in counts if int(count or 0) > 0)

    total_lines = 0
    covered_lines = 0
    for per_file in line_hits.values():
        total_lines += len(per_file)
        covered_lines += sum(1 for count in per_file.values() if count > 0)
    missing = [item for item in eligible if item not in seen]
    return covered_lines, total_lines, branch_covered, branch_total, missing, sorted(seen)


def _junit_counts(snapshot: Path) -> dict[str, int] | None:
    path = snapshot / "reports" / "unit-tests" / "junit.xml"
    if not path.is_file():
        return None
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    suites = list(root.iter("testsuite"))
    if suites:
        total = sum(int(item.attrib.get("tests", "0") or 0) for item in suites)
        failed = sum(int(item.attrib.get("failures", "0") or 0) for item in suites)
        errors = sum(int(item.attrib.get("errors", "0") or 0) for item in suites)
        skipped = sum(int(item.attrib.get("skipped", "0") or 0) for item in suites)
        return {
            "executed": max(0, total - skipped),
            "failed": failed + errors,
        }
    cases = list(root.iter("testcase"))
    if not cases:
        return None
    failed = sum(
        1
        for case in cases
        if case.find("failure") is not None or case.find("error") is not None
    )
    skipped = sum(1 for case in cases if case.find("skipped") is not None)
    return {"executed": max(0, len(cases) - skipped), "failed": failed}


def _frontend_item(
    run_dir: Path,
    manifest: dict[str, Any],
    config: dict[str, Any],
    change_set: dict[str, Any],
    repo: str,
    change_set_hash: str,
    eligible: list[str],
    explicit_tests: list[str],
    no_run: bool,
) -> dict[str, Any]:
    if not eligible:
        return _empty_item(repo, change_set_hash, "NO_SOURCE_CHANGES", ["无生产源码变更"])

    snapshot, _snapshot_sha = _repo_snapshot(manifest, repo)
    base_item = _empty_item(
        repo,
        change_set_hash,
        "not_checked",
        ["整文件口径：含未改旧代码，不可视为变更行"],
    )
    changed_tests = sorted(
        {
            str(item.get("path") or "").replace("\\", "/")
            for item in (change_set.get("files") or [])
            if isinstance(item, dict)
            and item.get("repo") == repo
            and item.get("kind") == "test"
            and item.get("status") == "included"
            and item.get("reverted") is False
            and item.get("path")
            and (snapshot / str(item.get("path"))).is_file()
        }
    )
    explicit_existing = sorted(
        {
            item
            for item in explicit_tests
            if item and (snapshot / item).is_file()
        }
    )
    missing_explicit = sorted(
        {
            item
            for item in explicit_tests
            if item and not (snapshot / item).is_file()
        }
    )
    if missing_explicit:
        base_item["limitations"].append(
            "显式测试文件不存在：" + ", ".join(missing_explicit)
        )
    test_files = sorted(set(changed_tests) | set(explicit_existing))
    if no_run:
        base_item["limitations"].append("未执行 UT（--no-run）")
        return base_item
    if not test_files:
        base_item["limitations"].append("无对应用例：change-set 中没有可执行的测试文件")
        return base_item

    repo_config = next(
        (
            item
            for item in (config.get("repos") or [])
            if isinstance(item, dict) and item.get("name") == repo
        ),
        {},
    )
    main_repo = Path(str(repo_config.get("path") or ""))
    link = _ensure_node_modules(snapshot, main_repo)
    coverage_path = snapshot / "coverage" / "coverage-final.json"
    junit_path = snapshot / "reports" / "unit-tests" / "junit.xml"
    for stale in (coverage_path, junit_path):
        if stale.is_file():
            try:
                stale.unlink()
            except OSError:
                pass

    env = dict(os.environ)
    env["QUALITY_CHANGED_SOURCE_FILES"] = "\n".join(eligible)
    started_epoch = datetime.now().timestamp()
    process = None
    run_error = ""
    try:
        process = run(
            ["pnpm", "test:unit", "--run", *test_files, "--coverage"],
            cwd=snapshot,
            timeout=2400,
            check=False,
            env=env,
        )
    except ReviewError as exc:
        run_error = str(exc)
    finally:
        counts = _junit_counts(snapshot)
        command_exit = int(process.returncode) if process is not None else 2
        tests = (
            {
                "executed": int(counts["executed"]),
                "failed": int(counts["failed"]),
                "command_exit": command_exit,
            }
            if counts is not None
            else None
        )
        fresh_report = (
            coverage_path.is_file()
            and coverage_path.stat().st_mtime >= started_epoch - 1
        )
        parsed_ok = False
        parse_error = ""
        if fresh_report:
            raw_bytes_copy = run_dir / "coverage" / f"{'front' if repo == FRONT_REPOS[0] else 'mobile'}-coverage-final.json"
            raw_hash = _copy_raw(coverage_path, raw_bytes_copy)
            try:
                istanbul = read_json(coverage_path)
            except ReviewError as exc:
                istanbul = {}
                parse_error = str(exc)
            if isinstance(istanbul, dict):
                try:
                    covered_l, total_l, covered_b, total_b, missing, _seen = _coverage_from_istanbul(
                        istanbul, snapshot, eligible
                    )
                    parsed_ok = True
                except Exception as exc:
                    parse_error = str(exc)
            else:
                parse_error = parse_error or "coverage-final.json is not an object"
        else:
            raw_bytes_copy = None
            raw_hash = None
            covered_l = total_l = covered_b = total_b = 0
            missing = list(eligible)
        _remove_node_modules_link(link)

    if not fresh_report:
        base_item["tests"] = tests
        base_item["limitations"].append(
            "本次测试命令失败或未生成本次 coverage-final.json"
            + (f"：{run_error}" if run_error else "")
        )
        return base_item
    if not parsed_ok:
        base_item["tests"] = tests
        base_item["limitations"].append(
            "coverage-final.json 无法解析，未使用该报告" + (f"：{parse_error}" if parse_error else "")
        )
        return base_item

    baseline = _repo_baseline(config, repo)
    status = "measured"
    partial = False
    limitations = ["整文件口径：含未改旧代码，不可视为变更行"]
    eligible_seen = [item for item in eligible if item not in missing]
    if not eligible_seen:
        status = "not_checked"
        limitations.append("coverage-final.json 未包含任何纳入变更文件")
    elif total_l == 0:
        status = "NO_COVERABLE_LINES"
        limitations.append("纳入变更文件没有可统计语句")
    elif missing:
        status = "PARTIAL"
        partial = True
        limitations.append("部分纳入文件未出现在覆盖率报告：" + ", ".join(missing[:10]))
    if command_exit != 0 or (tests is not None and tests.get("failed", 0) > 0):
        if status == "measured":
            status = "PARTIAL"
            partial = True
        limitations.append("测试命令退出码非 0 或存在失败用例")

    line_metric = _metric(
        covered_l if status in {"measured", "PARTIAL"} else 0,
        total_l if status in {"measured", "PARTIAL"} else 0,
        baseline,
    )
    branch_metric = _metric(
        covered_b if status in {"measured", "PARTIAL"} else None,
        total_b if status in {"measured", "PARTIAL"} else None,
        baseline,
    )
    if status == "NO_COVERABLE_LINES":
        line_metric = {"covered": 0, "total": 0, "pct": None, "status": "not_available"}
    if status == "not_checked":
        line_metric = dict(EMPTY_METRIC)
        branch_metric = dict(EMPTY_METRIC)

    return {
        "repo": repo,
        "mode": "changed-files-full",
        "status": status,
        "change_set_hash": change_set_hash,
        "tests": tests,
        "line": line_metric,
        "branch": branch_metric,
        "raw_report": raw_bytes_copy.relative_to(run_dir).as_posix() if raw_bytes_copy else None,
        "report_sha256": raw_hash,
        "generated_at": _iso_from_mtime(coverage_path) if raw_hash else None,
        "partial": partial,
        "limitations": limitations,
        "tool_range_context": None,
        "scope_filter_ref": None,
    }


def cmd_coverage(args: Any) -> dict[str, Any]:
    run_dir = Path(args.run).expanduser().resolve()
    if not run_dir.is_dir():
        raise ReviewError(f"run directory not found: {run_dir}")
    manifest = load_run(run_dir)
    config = load_config(getattr(args, "config", None))
    change_set_path = run_dir / "change-set.json"
    if not change_set_path.is_file():
        raise ReviewError("change-set.json missing; run scan first")
    change_set = read_json(change_set_path)
    change_set_hash = canonical_hash(change_set)
    if manifest.get("change_set_hash") and manifest.get("change_set_hash") != change_set_hash:
        raise ReviewError("change-set.json changed after scan; re-run scan before coverage")

    requested = list(getattr(args, "repo", None) or [])
    unknown = [item for item in requested if item not in UT_REPOS]
    if unknown:
        raise ReviewError("unknown repo(s): " + ", ".join(unknown))
    selected = requested or list(UT_REPOS)
    explicit_tests: dict[str, list[str]] = {}
    for token in getattr(args, "test_file", None) or []:
        repo_name, separator, path = str(token).partition(":")
        if not separator or repo_name not in UT_REPOS or not path:
            raise ReviewError("--test-file must be <repo>:<path>")
        explicit_tests.setdefault(repo_name, []).append(path.replace("\\", "/"))

    summary_path = run_dir / "coverage" / "coverage-summary.json"
    existing: dict[str, dict[str, Any]] = {}
    if summary_path.is_file():
        try:
            loaded = read_json(summary_path)
            for item in loaded.get("items") or []:
                if isinstance(item, dict) and item.get("repo") in UT_REPOS:
                    existing[str(item["repo"])] = item
        except ReviewError:
            existing = {}

    items_by_repo = dict(existing)
    for repo in selected:
        eligible = _eligible_files(change_set, repo)
        if repo == BACKEND_REPO:
            item = _backend_item(
                run_dir,
                manifest,
                config,
                change_set,
                repo,
                change_set_hash,
                eligible,
                bool(getattr(args, "no_run", False)),
            )
        else:
            item = _frontend_item(
                run_dir,
                manifest,
                config,
                change_set,
                repo,
                change_set_hash,
                eligible,
                explicit_tests.get(repo, []),
                bool(getattr(args, "no_run", False)),
            )
        items_by_repo[repo] = item

    # Keep the schema contract: every UT repo always has exactly one item.
    for repo in UT_REPOS:
        if repo not in items_by_repo:
            items_by_repo[repo] = _empty_item(
                repo,
                change_set_hash,
                "not_checked",
                ["该仓尚未执行 coverage 采集"],
            )
    summary = {
        "schema_version": "1.0",
        "run_id": manifest.get("run_id", ""),
        "change_set_hash": change_set_hash,
        "items": [items_by_repo[repo] for repo in UT_REPOS],
    }
    write_json(summary_path, summary)
    binding = {
        "schema_version": "1.0",
        "run_id": manifest.get("run_id", ""),
        "baseline_id": manifest.get("baseline_id") or ("sha256:" + ("0" * 64)),
        "change_set_hash": change_set_hash,
        "coverage_summary_sha256": sha256_file(summary_path),
        "bound_at": now_iso(),
        "stale": False,
    }
    write_json(run_dir / "coverage" / "baseline-binding.json", binding)
    for item in summary["items"]:
        tests = item.get("tests") if isinstance(item.get("tests"), dict) else {}
        status = item.get("status")
        if status == "NO_SOURCE_CHANGES":
            tool_status = "skipped"
        elif status == "not_checked":
            tool_status = "not_run"
        elif status == "PARTIAL":
            tool_status = "partial"
        elif tests.get("failed", 0) > 0 or tests.get("command_exit", 1) != 0:
            tool_status = "failed"
        elif status in {"measured", "NO_COVERABLE_LINES"}:
            tool_status = "passed"
        else:
            tool_status = "failed"
        limitations = [str(value) for value in (item.get("limitations") or []) if str(value).strip()]
        reason = "; ".join(limitations) if tool_status != "passed" else ""
        if tool_status == "skipped" and not reason:
            reason = "NO_SOURCE_CHANGES"
        upsert_tool_run(
            run_dir,
            {
                "tool": "ut",
                "repo": item.get("repo", ""),
                "status": tool_status,
                "mode": item.get("mode", ""),
                "reason": reason,
                "evidence_ref": (
                    item.get("raw_report")
                    or "coverage/coverage-summary.json"
                ),
                "recorded_at": now_iso(),
            },
            identity=("tool", "repo"),
        )
    manifest["coverage_status"] = {
        item["repo"]: item["status"] for item in summary["items"]
    }
    save_run(run_dir, manifest)
    return {
        "ok": True,
        "run_id": manifest.get("run_id"),
        "coverage_summary": str(summary_path),
        "items": [
            {
                "repo": item["repo"],
                "mode": item["mode"],
                "status": item["status"],
                "line_pct": item["line"].get("pct"),
            }
            for item in summary["items"]
        ],
    }

