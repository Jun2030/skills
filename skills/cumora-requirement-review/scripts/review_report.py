#!/usr/bin/env python3
"""Decision, rendering, and validation helpers for spec v4."""

from __future__ import annotations

import html
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from review_common import (
    MINIMUM_CHECKS,
    ROLES,
    RULE_CONCLUSIONS,
    SCHEMA_VERSION,
    SEVERITY_ORDER,
    SPEC_VERSION,
    UT_REPOS,
    VERDICTS,
    ReviewError,
    canonical_hash,
    effective_severity,
    finding_active,
    finding_fingerprint,
    finding_id_from_fingerprint,
    human_state_hash,
    load_run,
    manifest_requirements,
    now_iso,
    read_json,
    requirement_key,
    review_terminal,
    save_run,
    sha256_file,
    validate_schema,
    write_json,
    write_text,
)


def _read_optional_json(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return read_json(path)
    except ReviewError:
        return None


def finding_sort_key(finding: dict[str, Any]) -> tuple[int, str]:
    return (SEVERITY_ORDER.get(effective_severity(finding), 9), str(finding.get("id", "")))


def verification_label(finding: dict[str, Any]) -> str:
    verification = finding.get("verification") or {}
    return {
        "confirmed": "已确认",
        "needs_confirmation": "待确认",
        "not_verified": "未验证",
    }.get(str(verification.get("status") or ""), "未验证")


def review_label(finding: dict[str, Any]) -> str:
    review = finding.get("review")
    if not isinstance(review, dict):
        return "不适用"
    return {
        "pending": "待复核",
        "approved": "已复核通过",
        "severity_changed": "复核改级",
        "rejected": "复核驳回",
    }.get(str(review.get("status") or ""), "不适用")


def lifecycle_label(finding: dict[str, Any]) -> str:
    lifecycle = finding.get("lifecycle") or {}
    return {
        "active": "仍存在",
        "resolved": "已修复",
        "accepted_risk": "已接受风险",
        "dismissed": "已驳回",
    }.get(str(lifecycle.get("state") or "active"), "仍存在")


def finding_status_line(finding: dict[str, Any]) -> str:
    labels = [
        effective_severity(finding),
        verification_label(finding),
        review_label(finding),
        lifecycle_label(finding),
    ]
    return " · ".join(labels)


def _condition_complete(condition: Any) -> bool:
    if not isinstance(condition, dict):
        return False
    for key in ("condition_id", "owner", "due_at", "exit_criteria", "state"):
        if not str(condition.get(key) or "").strip():
            return False
    finding_ids = condition.get("finding_ids") or []
    ac_ids = condition.get("ac_ids") or []
    if not finding_ids and not ac_ids:
        return False
    if condition.get("state") == "waived":
        if not str(condition.get("waived_by") or "").strip():
            return False
        if not str(condition.get("waiver_rationale") or "").strip():
            return False
    return True


def _condition_covers(
    conditions: list[dict[str, Any]],
    finding_id: str | None = None,
    ac_id: str | None = None,
) -> bool:
    for condition in conditions:
        if not _condition_complete(condition):
            continue
        if finding_id and finding_id in (condition.get("finding_ids") or []):
            return True
        if ac_id and ac_id in (condition.get("ac_ids") or []):
            return True
    return False


def _coverage_checks_ok(review_coverage: dict[str, Any] | None) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if not isinstance(review_coverage, dict):
        return False, ["review-coverage.json 缺失"]
    checks = review_coverage.get("checks")
    if not isinstance(checks, list) or not checks:
        return False, ["review-coverage.json 没有检查项"]
    by_id = {
        str(item.get("check_id")): item
        for item in checks
        if isinstance(item, dict) and item.get("check_id")
    }
    for check_id in MINIMUM_CHECKS:
        item = by_id.get(check_id)
        if not item:
            reasons.append(f"缺少最低必查项 {check_id}")
            continue
        if item.get("status") == "not_checked":
            reasons.append(f"必查项 {check_id} 为 not_checked")
    for item in checks:
        if item.get("required") is True and item.get("status") == "not_checked":
            reasons.append(f"必查项 {item.get('check_id')} 为 not_checked")
    return not reasons, reasons


def _critical_ac_gaps(acceptance: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(acceptance, dict):
        return []
    return [
        item
        for item in (acceptance.get("items") or [])
        if isinstance(item, dict)
        and item.get("critical") is True
        and item.get("status") != "superseded"
    ]


def compute_decision(
    *,
    findings: list[dict[str, Any]],
    acceptance: dict[str, Any] | None,
    review_coverage: dict[str, Any] | None,
    coverage_summary: dict[str, Any] | None,
    tc_results: dict[str, Any] | None,
    docs_index: dict[str, Any] | None,
    manifest: dict[str, Any],
    existing_decision: dict[str, Any] | None = None,
    coverage_stale: bool = False,
) -> dict[str, Any]:
    existing = existing_decision or {}
    conditions = list(existing.get("conditions") or [])
    human_decisions = list(existing.get("human_decisions") or [])
    max_unknowns = list(existing.get("max_unknowns") or [])
    blocking: list[str] = []
    unknowns: list[str] = []
    r1_reasons: list[str] = []
    r2_reasons: list[str] = []

    active_findings = [item for item in findings if isinstance(item, dict) and finding_active(item)]
    for finding in active_findings:
        severity = effective_severity(finding)
        verification = finding.get("verification") or {}
        confirmed = verification.get("status") == "confirmed"
        terminal = review_terminal(finding)
        review = finding.get("review") if isinstance(finding.get("review"), dict) else {}
        review_status = review.get("status") if review else None
        fid = str(finding.get("id") or "")
        if severity in {"P0", "P1"}:
            if not terminal or review_status == "pending":
                r2_reasons.append(f"{severity} finding {fid} 尚未完成独立复核")
                unknowns.append(f"{fid} 等待独立复核")
            if terminal and review_status in {"approved", "severity_changed"} and not confirmed:
                r2_reasons.append(f"{severity} finding {fid} 已有复核但证据状态不是 confirmed")
            if (
                severity == "P0"
                and confirmed
                and terminal
                and review_status in {"approved", "severity_changed"}
            ):
                r1_reasons.append(f"已确认且复核完成的 P0 finding：{fid}")
                blocking.append(fid)

    critical_items = _critical_ac_gaps(acceptance)
    tc_status_by_id: dict[str, str] = {}
    tc_acs_by_id: dict[str, set[str]] = {}
    tc_environment_verified: bool | None = None
    if isinstance(tc_results, dict):
        if (
            str(tc_results.get("baseline_id") or "")
            and str(manifest.get("baseline_id") or "")
            and str(tc_results.get("baseline_id")) != str(manifest.get("baseline_id"))
        ):
            r2_reasons.append("tc-results.json 绑定旧 AC 基线，旧 TC 结果不可用于当前结论")
        raw_env_verified = tc_results.get("environment_verified")
        if isinstance(raw_env_verified, bool):
            tc_environment_verified = raw_env_verified
        for row in (tc_results.get("items") or tc_results.get("results") or []):
            if not isinstance(row, dict):
                continue
            case_id = str(
                row.get("case_id") or row.get("tc_id") or row.get("id") or ""
            ).strip()
            if not case_id:
                continue
            tc_status_by_id[case_id] = str(row.get("status") or "").strip()
            tc_acs_by_id[case_id] = {
                str(value) for value in (row.get("ac_ids") or []) if str(value).strip()
            }
    for item in critical_items:
        verification = item.get("verification") or {}
        status = verification.get("status")
        ac_id = str(item.get("id") or "")
        if status == "failed":
            r1_reasons.append(f"关键 AC 验证失败：{ac_id}")
            blocking.append(ac_id)
        elif status != "passed":
            r2_reasons.append(f"关键 AC 未验证通过：{ac_id} ({status or 'unverified'})")
            unknowns.append(f"{ac_id} 验证状态为 {status or 'unverified'}")
        else:
            tc_ids = [str(value) for value in (verification.get("tc_ids") or [])]
            for tc_id in tc_ids:
                tc_status = tc_status_by_id.get(tc_id)
                if tc_status is None:
                    r2_reasons.append(f"关键 AC {ac_id} 引用的用例 {tc_id} 没有本次执行记录")
                elif tc_status != "passed":
                    r2_reasons.append(f"关键 AC {ac_id} 的用例 {tc_id} 状态为 {tc_status}")
            if tc_ids and tc_environment_verified is False:
                r2_reasons.append(f"TC 环境部署版本未通过核验，关键 AC {ac_id} 不能视为已验证通过")
    for case_id, tc_status in tc_status_by_id.items():
        if tc_status in {"passed", "invalidated", "failed", "blocked", "not_run"}:
            affected_critical = {
                str(item.get("id"))
                for item in critical_items
                if str(item.get("id")) in tc_acs_by_id.get(case_id, set())
                and (item.get("verification") or {}).get("status") == "passed"
            }
            if affected_critical and tc_status != "passed":
                r2_reasons.append(
                    f"用例 {case_id} 状态为 {tc_status}，但关联关键 AC 仍标记 passed："
                    + ", ".join(sorted(affected_critical))
                )

    if not isinstance(acceptance, dict):
        r2_reasons.append("缺少 acceptance-points.json")
    elif acceptance.get("status") != "confirmed":
        r2_reasons.append(f"AC 基线未确认：{acceptance.get('status')}")
    elif not critical_items:
        r2_reasons.append("AC 基线没有关键 AC，不能视为 confirmed")
    else:
        for gap in acceptance.get("coverage_gaps") or []:
            if isinstance(gap, dict) and gap.get("critical") is True and gap.get("status") == "open":
                r2_reasons.append(f"存在未关闭的关键覆盖缺口：{gap.get('gap_id')}")

    if not isinstance(docs_index, dict) or not (docs_index.get("matched") or []):
        r2_reasons.append("未命中真实判据文档")

    checks_ok, check_reasons = _coverage_checks_ok(review_coverage)
    if not checks_ok:
        r2_reasons.extend(check_reasons)

    if isinstance(coverage_summary, dict):
        for item in coverage_summary.get("items") or []:
            if not isinstance(item, dict):
                continue
            if item.get("status") == "not_checked":
                r2_reasons.append(f"覆盖率未检查：{item.get('repo')} ({item.get('mode')})")
    else:
        r2_reasons.append("缺少 coverage/coverage-summary.json")
    if coverage_stale:
        r2_reasons.append("覆盖率结果绑定旧 AC 基线，需重跑 coverage")

    # R1: blocking P0 or failed critical AC.
    if r1_reasons:
        unknown_items = list(dict.fromkeys(max_unknowns + unknowns))
        return {
            "conclusion": RULE_CONCLUSIONS["R1_BLOCKING"],
            "rule_id": "R1_BLOCKING",
            "rationale": "；".join(dict.fromkeys(r1_reasons)),
            "blocking": list(dict.fromkeys(blocking)),
            "conditions": conditions,
            "human_decisions": human_decisions,
            "max_unknowns": unknown_items,
        }

    # R2: unresolved review, unconfirmed baseline/critical AC, or missing checks.
    if r2_reasons:
        unknown_items = list(dict.fromkeys(max_unknowns + unknowns + r2_reasons))
        return {
            "conclusion": RULE_CONCLUSIONS["R2_UNDETERMINED"],
            "rule_id": "R2_UNDETERMINED",
            "rationale": "；".join(dict.fromkeys(r2_reasons)),
            "blocking": list(dict.fromkeys(blocking)),
            "conditions": conditions,
            "human_decisions": human_decisions,
            "max_unknowns": unknown_items,
        }

    # R3: active/reviewed P1, required failed checks with P2/P3 impact, or non-critical gaps.
    confirmed_p1 = [
        item
        for item in active_findings
        if effective_severity(item) == "P1"
        and (item.get("verification") or {}).get("status") == "confirmed"
        and (item.get("review") or {}).get("status") in {"approved", "severity_changed"}
    ]
    required_failed_checks = []
    if isinstance(review_coverage, dict):
        required_failed_checks = [
            item
            for item in (review_coverage.get("checks") or [])
            if isinstance(item, dict)
            and item.get("required") is True
            and item.get("status") == "failed"
        ]
    noncritical_gaps = []
    if isinstance(acceptance, dict):
        for item in acceptance.get("items") or []:
            if not isinstance(item, dict):
                continue
            if item.get("critical") is True or item.get("status") == "superseded":
                continue
            verification = item.get("verification") or {}
            test_design = item.get("test_design") or {}
            if (
                verification.get("status") not in {"passed", "not_applicable"}
                or test_design.get("status") in {"missing", "partial", "not_checked"}
            ):
                noncritical_gaps.append(item)

    if confirmed_p1 or required_failed_checks or noncritical_gaps:
        missing_conditions: list[str] = []
        for item in confirmed_p1:
            if not _condition_covers(conditions, finding_id=str(item.get("id"))):
                missing_conditions.append(str(item.get("id")))
        for item in noncritical_gaps:
            if not _condition_covers(conditions, ac_id=str(item.get("id"))):
                missing_conditions.append(str(item.get("id")))
        for check in required_failed_checks:
            finding_ids = check.get("finding_ids") or []
            if finding_ids and not any(
                _condition_covers(conditions, finding_id=str(fid)) for fid in finding_ids
            ):
                missing_conditions.append(str(check.get("check_id")))
        incomplete_conditions = [
            str(item.get("condition_id") or "conditions")
            for item in conditions
            if not _condition_complete(item)
        ]
        if missing_conditions or incomplete_conditions:
            reason_parts = []
            if missing_conditions:
                reason_parts.append(
                    "放行条件未覆盖或缺失：" + ", ".join(dict.fromkeys(missing_conditions))
                )
            if incomplete_conditions:
                reason_parts.append(
                    "放行条件字段不完整：" + ", ".join(dict.fromkeys(incomplete_conditions))
                )
            reason_parts.append("R3 放行条件必须包含 owner、due_at、exit_criteria")
            unknown_items = list(dict.fromkeys(max_unknowns + unknowns + reason_parts))
            return {
                "conclusion": RULE_CONCLUSIONS["R2_UNDETERMINED"],
                "rule_id": "R2_UNDETERMINED",
                "rationale": "；".join(reason_parts),
                "blocking": list(dict.fromkeys(blocking)),
                "conditions": conditions,
                "human_decisions": human_decisions,
                "max_unknowns": unknown_items,
            }
        rationale = []
        if confirmed_p1:
            rationale.append(
                "仍有已确认、已复核的 P1：" + ", ".join(str(item.get("id")) for item in confirmed_p1)
            )
        if required_failed_checks:
            rationale.append(
                "必查项失败："
                + ", ".join(str(item.get("check_id")) for item in required_failed_checks)
            )
        if noncritical_gaps:
            rationale.append(
                "非关键 AC 缺口："
                + ", ".join(str(item.get("id")) for item in noncritical_gaps)
            )
        return {
            "conclusion": RULE_CONCLUSIONS["R3_CONDITIONAL"],
            "rule_id": "R3_CONDITIONAL",
            "rationale": "；".join(rationale),
            "blocking": [],
            "conditions": conditions,
            "human_decisions": human_decisions,
            "max_unknowns": list(dict.fromkeys(max_unknowns + unknowns)),
        }

    # R4: all critical ACs passed, no active P0/P1, all checks passed/not_applicable.
    open_conditions = [
        item for item in conditions if isinstance(item, dict) and item.get("state") == "open"
    ]
    if open_conditions:
        return {
            "conclusion": RULE_CONCLUSIONS["R3_CONDITIONAL"],
            "rule_id": "R3_CONDITIONAL",
            "rationale": "仍有未关闭的放行条件，需全部闭环后才能通过",
            "blocking": [],
            "conditions": conditions,
            "human_decisions": human_decisions,
            "max_unknowns": list(dict.fromkeys(max_unknowns + unknowns)),
        }
    return {
        "conclusion": RULE_CONCLUSIONS["R4_PASS"],
        "rule_id": "R4_PASS",
        "rationale": "所有关键 AC 已验证通过，无仍有效的 P0/P1，必查项无未检查项，放行条件已关闭",
        "blocking": [],
        "conditions": conditions,
        "human_decisions": human_decisions,
        "max_unknowns": list(dict.fromkeys(max_unknowns + unknowns)),
    }


def compute_diff(
    run_dir: Path,
    manifest: dict[str, Any],
    findings: list[dict[str, Any]],
) -> dict[str, Any]:
    current_run = str(manifest.get("run_id") or "")
    current_key = str((manifest.get("scope") or {}).get("requirement_key") or "")
    candidates: dict[str, dict[str, Any]] = {}

    def consider_findings(findings_path: Path, preferred: bool = False) -> None:
        if not findings_path.is_file():
            return
        run_root = findings_path.parent.parent
        previous_manifest = _read_optional_json(run_root / "run-manifest.json")
        if not isinstance(previous_manifest, dict):
            return
        previous_run_id = str(previous_manifest.get("run_id") or run_root.name)
        if not previous_run_id or previous_run_id == current_run:
            return
        previous_key = str((previous_manifest.get("scope") or {}).get("requirement_key") or "")
        if current_key and previous_key != current_key:
            return
        if previous_manifest.get("status") not in {"validated", "published"}:
            return
        row = {
            "path": findings_path,
            "run_id": previous_run_id,
            "created_at": str(previous_manifest.get("created_at") or ""),
            "preferred": preferred,
        }
        existing = candidates.get(previous_run_id)
        if existing is None or preferred or (
            not existing.get("preferred") and row["created_at"] > existing.get("created_at", "")
        ):
            candidates[previous_run_id] = row

    paths = manifest.get("paths") or {}
    temp_root = Path(str(paths.get("temp_root") or ""))
    temp_bases: set[Path] = set()
    if str(temp_root):
        temp_bases.add(temp_root)
        if temp_root.name == current_run:
            temp_bases.add(temp_root.parent)
    for base in temp_bases:
        if not base.is_dir():
            continue
        for candidate in base.glob("*/run/findings/merged.json"):
            consider_findings(candidate)

    docs_repos = [item for item in (manifest.get("repos") or []) if item.get("kind") == "docs"]
    report_roots: list[Path] = []
    if docs_repos:
        main_seke = Path(str(docs_repos[0].get("path") or ""))
        if main_seke.is_dir():
            report_roots.append(main_seke / "docs" / "审查报告")
    group_dir_raw = str(paths.get("group_dir") or "")
    if group_dir_raw:
        group_dir = Path(group_dir_raw)
        if len(group_dir.parents) >= 3:
            report_roots.append(group_dir.parents[2])
    seen_roots: set[Path] = set()
    for report_root in report_roots:
        try:
            resolved_root = report_root.resolve()
        except OSError:
            resolved_root = report_root
        if resolved_root in seen_roots or not report_root.is_dir():
            continue
        seen_roots.add(resolved_root)
        for candidate in report_root.rglob("findings/merged.json"):
            consider_findings(candidate, preferred=True)

    ordered = sorted(
        candidates.values(),
        key=lambda row: (row.get("created_at", ""), row.get("run_id", "")),
        reverse=True,
    )
    previous = ordered[0] if ordered else None
    previous_path = previous["path"] if previous else None
    if not previous_path:
        return {
            "previous_run": "",
            "new": [],
            "resolved": [],
            "regression": [],
            "still_present": [],
            "not_reevaluated": [],
        }
    prev_data = _read_optional_json(previous_path) or []
    if isinstance(prev_data, dict):
        prev_data = prev_data.get("findings") or []
    prev_by_fp = {
        str(item.get("fingerprint") or finding_fingerprint(item)): item
        for item in prev_data
        if isinstance(item, dict)
    }
    current_by_fp = {
        str(item.get("fingerprint") or finding_fingerprint(item)): item
        for item in findings
        if isinstance(item, dict)
    }
    new: list[str] = []
    resolved: list[str] = []
    regression: list[str] = []
    still_present: list[str] = []
    not_reevaluated: list[str] = []
    for fp, item in current_by_fp.items():
        fid = str(item.get("id") or finding_id_from_fingerprint(fp))
        prev = prev_by_fp.get(fp)
        lifecycle = (item.get("lifecycle") or {}).get("state", "active")
        if prev is None:
            new.append(fid)
            continue
        prev_lifecycle = (prev.get("lifecycle") or {}).get("state", "active")
        if lifecycle == "resolved":
            resolved.append(fid)
        elif prev_lifecycle in {"resolved", "dismissed"} and lifecycle in {"active", "accepted_risk"}:
            regression.append(fid)
        elif lifecycle in {"active", "accepted_risk"}:
            still_present.append(fid)
    for fp, item in prev_by_fp.items():
        if fp not in current_by_fp:
            not_reevaluated.append(str(item.get("id") or finding_id_from_fingerprint(fp)))
    return {
        "previous_run": previous["run_id"] if previous else "",
        "new": new,
        "resolved": resolved,
        "regression": regression,
        "still_present": still_present,
        "not_reevaluated": not_reevaluated,
    }


def compute_top_risks(
    findings: list[dict[str, Any]],
    acceptance: dict[str, Any] | None,
) -> tuple[list[str], list[str]]:
    critical_ac_ids = {
        str(item.get("id"))
        for item in (_critical_ac_gaps(acceptance))
        if item.get("id")
    }
    confidence_order = {"high": 0, "medium": 1, "low": 2}

    def risk_key(item: dict[str, Any]) -> tuple[Any, ...]:
        has_critical_ac = any(ac in critical_ac_ids for ac in (item.get("ac_ids") or []))
        return (
            SEVERITY_ORDER.get(effective_severity(item), 9),
            0 if has_critical_ac else 1,
            0 if review_terminal(item) else 1,
            confidence_order.get(str(item.get("confidence") or "low"), 2),
            str(item.get("first_seen_run") or ""),
            str(item.get("id") or ""),
        )

    confirmed_high = []
    pending_high = []
    for item in findings:
        if not isinstance(item, dict) or not finding_active(item):
            continue
        severity = effective_severity(item)
        if severity not in {"P0", "P1"}:
            continue
        verification = item.get("verification") or {}
        if verification.get("status") == "confirmed" and review_terminal(item):
            confirmed_high.append(item)
        else:
            pending_high.append(item)
    confirmed_high.sort(key=risk_key)
    pending_high.sort(key=risk_key)

    def format_risk(item: dict[str, Any]) -> str:
        return (
            f"{effective_severity(item)} · {verification_label(item)} · {review_label(item)} · "
            f"{item.get('id', '')} · {item.get('title', '')}"
        )

    return (
        [format_risk(item) for item in confirmed_high[:5]],
        [format_risk(item) for item in pending_high[:10]],
    )


def build_ac_matrix(
    acceptance: dict[str, Any] | None,
    findings: list[dict[str, Any]],
    existing: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    existing_by_id = {
        str(item.get("ac_id") or item.get("id") or ""): item
        for item in (existing or [])
        if isinstance(item, dict)
    }
    if not isinstance(acceptance, dict):
        return list(existing or [])
    by_ac: dict[str, list[str]] = {}
    for finding in findings:
        for ac_id in finding.get("ac_ids") or []:
            by_ac.setdefault(str(ac_id), []).append(str(finding.get("id") or ""))
    rows: list[dict[str, Any]] = []
    for item in acceptance.get("items") or []:
        if not isinstance(item, dict):
            continue
        ac_id = str(item.get("id") or "")
        row = dict(existing_by_id.get(ac_id) or {})
        row.update(
            {
                "ac_id": ac_id,
                "requirement": item.get("requirement", ""),
                "critical": bool(item.get("critical")),
                "text": item.get("text", ""),
                "origin": item.get("origin", ""),
                "status": item.get("status", ""),
                "confirmation": item.get("confirmation") or {},
                "test_design": item.get("test_design") or {},
                "verification": item.get("verification") or {},
                "finding_ids": sorted(set(by_ac.get(ac_id) or [])),
                "source_refs": item.get("source_refs") or [],
            }
        )
        rows.append(row)
    return rows


def _collect_limitations(
    existing: list[str],
    manifest: dict[str, Any],
    docs_index: dict[str, Any] | None,
    coverage_summary: dict[str, Any] | None,
    tc_results: dict[str, Any] | None,
) -> list[str]:
    items = [str(item) for item in existing if str(item).strip()]
    code_review = manifest.get("code_review") or {}
    if not code_review.get("ocr_enabled", False):
        items.append("代码层未启用 ocr review，由 Atlas 直接基于 change-set 与代码上下文审查。")
    if not isinstance(docs_index, dict) or not (docs_index.get("matched") or []):
        items.append("未命中真实判据文档，相关结论只能标为无法判定。")
    deployments = manifest.get("deployments") or []
    if not deployments or any(not item.get("matches_snapshot") for item in deployments):
        items.append("TC 运行时组件部署版本未全部证明与快照一致，相关 TC 结果应标 invalidated/unverified。")
    if isinstance(coverage_summary, dict):
        for item in coverage_summary.get("items") or []:
            if not isinstance(item, dict):
                continue
            for note in item.get("limitations") or []:
                text = f"覆盖率（{item.get('repo')}）：{note}"
                if text not in items:
                    items.append(text)
    if tc_results is None:
        items.append("缺少 tc/tc-results.json；TC-CRITICAL 需按未检查处理。")
    return list(dict.fromkeys(items))


def build_model(run_dir: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    model_path = run_dir / "report-model.json"
    existing = _read_optional_json(model_path)
    if not isinstance(existing, dict):
        existing = {}

    scan = _read_optional_json(run_dir / "scan.json") or {}
    docs_index = _read_optional_json(run_dir / "docs-index.json") or {}
    change_set = _read_optional_json(run_dir / "change-set.json") or {}
    acceptance = _read_optional_json(run_dir / "acceptance-points.json")
    review_coverage = _read_optional_json(run_dir / "review-coverage.json")
    coverage_summary = _read_optional_json(run_dir / "coverage" / "coverage-summary.json")
    coverage_binding = _read_optional_json(run_dir / "coverage" / "baseline-binding.json")
    tc_results = _read_optional_json(run_dir / "tc" / "tc-results.json")
    coverage_stale = bool(
        isinstance(coverage_binding, dict)
        and manifest.get("baseline_id")
        and (
            coverage_binding.get("stale") is True
            or (
                coverage_binding.get("baseline_id")
                and coverage_binding.get("baseline_id") != manifest.get("baseline_id")
            )
        )
    )
    merged = _read_optional_json(run_dir / "findings" / "merged.json")
    if isinstance(merged, list):
        findings = merged
    elif isinstance(merged, dict):
        findings = list(merged.get("findings") or [])
    else:
        findings = list(existing.get("findings") or [])

    decision = compute_decision(
        findings=findings,
        acceptance=acceptance if isinstance(acceptance, dict) else None,
        review_coverage=review_coverage if isinstance(review_coverage, dict) else None,
        coverage_summary=coverage_summary if isinstance(coverage_summary, dict) else None,
        tc_results=tc_results if isinstance(tc_results, dict) else None,
        docs_index=docs_index if isinstance(docs_index, dict) else None,
        manifest=manifest,
        existing_decision=existing.get("decision") if isinstance(existing.get("decision"), dict) else None,
        coverage_stale=coverage_stale,
    )
    top_risks, pending_high = compute_top_risks(findings, acceptance if isinstance(acceptance, dict) else None)
    ac_matrix = build_ac_matrix(
        acceptance if isinstance(acceptance, dict) else None,
        findings,
        existing.get("ac_matrix") if isinstance(existing.get("ac_matrix"), list) else None,
    )
    coverage_items = list(
        (coverage_summary or {}).get("items") or existing.get("coverage") or []
    )
    tc_items = list(
        (tc_results or {}).get("items")
        or (tc_results or {}).get("results")
        or existing.get("tc")
        or []
    )
    environment = {
        "spec_version": SPEC_VERSION,
        "repos": {
            item.get("name"): item.get("snapshot_sha", "")
            for item in (manifest.get("repos") or [])
            if isinstance(item, dict)
        },
        "deployments": manifest.get("deployments") or [],
        "tc_environment": manifest.get("tc_environment") or {},
        "tools": manifest.get("tools") or {},
        "agents": manifest.get("agents") or [],
    }
    limitations = _collect_limitations(
        existing.get("limitations") if isinstance(existing.get("limitations"), list) else [],
        manifest,
        docs_index if isinstance(docs_index, dict) else None,
        coverage_summary if isinstance(coverage_summary, dict) else None,
        tc_results,
    )
    links = manifest.get("links") if isinstance(manifest.get("links"), list) else existing.get("links") or []
    model = dict(existing)
    model.update(
        {
            "schema_version": SCHEMA_VERSION,
            "spec_version": SPEC_VERSION,
            "run_id": manifest.get("run_id", ""),
            "generated_at": now_iso(),
            "scope": manifest.get("scope") or {},
            "requirements": manifest_requirements(manifest),
            "decision": decision,
            "verdict": decision["conclusion"],
            "top_risks": top_risks,
            "pending_high_risks": pending_high,
            "ac_matrix": ac_matrix,
            "findings": sorted(findings, key=finding_sort_key),
            "diff": compute_diff(run_dir, manifest, findings),
            "coverage": coverage_items,
            "tc": tc_items,
            "environment": environment,
            "limitations": limitations,
            "links": links,
            "review_checks": list((review_coverage or {}).get("checks") or []),
            "tool_runs": list((review_coverage or {}).get("tool_runs") or []),
            "scan_summary": scan.get("summary") or {},
            "docs_summary": docs_index.get("summary") or {},
            "change_set_hash": manifest.get("change_set_hash") or (
                canonical_hash(change_set) if change_set else ""
            ),
            "baseline_id": manifest.get("baseline_id") or (acceptance or {}).get("baseline_id", ""),
        }
    )
    model.setdefault("deviations", existing.get("deviations") or [])
    return model


def md_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", "<br>").strip()


def md_table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(md_cell(cell) for cell in row) + " |")
    return "\n".join(lines)


def _metric_text(metric: Any) -> str:
    if not isinstance(metric, dict):
        return "N/A"
    if metric.get("pct") is None:
        return f"N/A ({metric.get('status', 'not_available')})"
    covered = metric.get("covered")
    total = metric.get("total")
    pct = metric.get("pct")
    return f"{pct}% ({covered}/{total})"


def _coverage_mode_label(mode: str) -> str:
    return {
        "changed-production-lines": "changed-production-lines（纳入变更行）",
        "changed-files-full": "changed-files-full（整文件）",
        "none": "none（无生产源码变更）",
    }.get(mode, mode)


def _finding_evidence_lines(finding: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    for ev in finding.get("evidence") or []:
        if not isinstance(ev, dict):
            continue
        ref = str(ev.get("ref") or "")
        excerpt = str(ev.get("excerpt") or "").strip()
        if excerpt:
            excerpt = re.sub(r"\s+", " ", excerpt)[:240]
            lines.append(f"{ref} — {excerpt}")
        elif ref:
            lines.append(ref)
    return lines


def render_markdown(model: dict[str, Any], run_dir: Path) -> str:
    scope = model.get("scope") or {}
    requirements = scope.get("requirements") or model.get("requirements") or []
    decision = model.get("decision") or {}
    findings = sorted(model.get("findings") or [], key=finding_sort_key)
    top_risks = model.get("top_risks") or []
    pending = model.get("pending_high_risks") or []
    conditions = decision.get("conditions") or []
    human_decisions = decision.get("human_decisions") or []
    max_unknowns = decision.get("max_unknowns") or []

    lines = [
        f"# {', '.join(requirements)} 需求审查报告",
        "",
        f"> run-id：`{model.get('run_id', '')}` · 生成时间：`{model.get('generated_at', '')}`",
        "",
        "## 1. 审查结论（AI 建议）",
        "",
        f"### **{decision.get('conclusion', '无法判定')}**",
        "",
        f"- **规则**：`{decision.get('rule_id', '')}`",
        f"- **理由**：{decision.get('rationale', '')}",
        f"- **阻断项**：{'; '.join(decision.get('blocking') or []) or '无'}",
        f"- **范围**：端 `{scope.get('end', '')}` · 模块 `{scope.get('module', '')}` · requirement_key `{scope.get('requirement_key', '')}`",
        f"- **基线**：`{model.get('baseline_id', '') or '未生成'}` · change-set：`{model.get('change_set_hash', '') or '未生成'}`",
        "",
    ]
    if conditions:
        lines += ["### 放行条件（全部闭环才可放行）", ""]
        for cond in conditions:
            if not isinstance(cond, dict):
                continue
            linked = list(cond.get("finding_ids") or []) + list(cond.get("ac_ids") or [])
            lines.append(
                f"- **{cond.get('condition_id', '')}** · `{cond.get('state', '')}` · "
                f"关联 {', '.join(str(item) for item in linked)} · "
                f"owner: {cond.get('owner', '')} · 期限: {cond.get('due_at', '')} · "
                f"验收: {cond.get('exit_criteria', '')}"
            )
        lines.append("")
    if human_decisions:
        lines += ["### 需要真人决定", ""]
        for item in human_decisions:
            if not isinstance(item, dict):
                continue
            lines.append(
                f"- **{item.get('decision_id', '')}** · {item.get('question', '')} · "
                f"建议：{item.get('recommendation', '')} · 决策人：{item.get('decider_role', '')} · "
                f"期限：{item.get('due_at', '')} · 状态：{item.get('status', '')}"
            )
        lines.append("")
    if max_unknowns:
        lines += ["### 最大未知", ""]
        lines += [f"- {item}" for item in max_unknowns]
        lines.append("")

    lines += [
        "## 2. 关键风险与需求追踪矩阵",
        "",
        "### Top 风险",
        "",
    ]
    if top_risks:
        lines += [f"- **{item}**" if isinstance(item, str) else f"- {item}" for item in top_risks]
    else:
        lines.append("无已确认且完成复核的 P0/P1；待复核高风险见下方单独列表。")
    if pending:
        lines += ["", "### 待复核高风险（不计入已确认 Top）", ""]
        lines += [f"- {item}" for item in pending]
    lines += ["", "### 需求追踪矩阵（AC → 设计 → 执行 → 验证）", ""]
    matrix = model.get("ac_matrix") or []
    if matrix:
        rows = []
        for row in matrix:
            test_design = row.get("test_design") or {}
            verification = row.get("verification") or {}
            rows.append(
                [
                    row.get("ac_id", row.get("ac", "")),
                    "是" if row.get("critical") else "否",
                    row.get("text", row.get("description", "")),
                    test_design.get("status", row.get("test_design_status", "")),
                    ", ".join(test_design.get("tc_ids") or []),
                    verification.get("status", row.get("verification_status", "")),
                    ", ".join(verification.get("tc_ids") or []),
                    ", ".join(verification.get("finding_ids") or row.get("finding_ids") or []),
                    "; ".join(
                        str(ref.get("path", "")) + "#" + str(ref.get("locator", ""))
                        for ref in (row.get("source_refs") or [])
                        if isinstance(ref, dict)
                    ),
                ]
            )
        lines.append(
            md_table(
                [
                    "AC ID",
                    "关键",
                    "验收点",
                    "设计覆盖",
                    "设计 TC",
                    "执行/验证",
                    "执行 TC",
                    "findings",
                    "来源",
                ],
                rows,
            )
        )
    else:
        lines.append("未生成 AC 基线；报告结论不得为通过或有条件通过。")
    lines.append("")

    lines += ["## 3. 关键发现", ""]
    if findings:
        lines.append(
            md_table(
                [
                    "ID",
                    "严重度/状态",
                    "层面",
                    "标题",
                    "负责人",
                    "影响",
                    "建议",
                    "证据",
                ],
                [
                    [
                        item.get("id", ""),
                        finding_status_line(item),
                        item.get("layer", ""),
                        item.get("title", ""),
                        f"{item.get('owner', '')} ({item.get('owner_status', '')})",
                        item.get("impact", ""),
                        item.get("recommendation", ""),
                        "; ".join(_finding_evidence_lines(item)),
                    ]
                    for item in findings
                ],
            )
        )
    else:
        lines.append("无 finding；但只有 `review-coverage.json` 的必查项有证据且为 passed 时，才可视为查过且通过。")
    lines.append("")

    lines += ["## 4. 分维度详情", ""]
    layer_labels = [
        ("doc", "文档质量"),
        ("code", "代码层"),
        ("chain", "链路层"),
        ("module", "模块交互层"),
        ("product", "产品维度层"),
        ("test", "测试质量"),
        ("coverage", "覆盖率"),
    ]
    checks = model.get("review_checks") or []
    for layer, label in layer_labels:
        subset = [item for item in findings if item.get("layer") == layer]
        lines += [f"### {label}", ""]
        if subset:
            lines.append(
                md_table(
                    ["ID", "严重度/状态", "标题", "负责人", "证据"],
                    [
                        [
                            item.get("id", ""),
                            finding_status_line(item),
                            item.get("title", ""),
                            item.get("owner", ""),
                            "; ".join(_finding_evidence_lines(item)),
                        ]
                        for item in subset
                    ],
                )
            )
        else:
            lines.append("无 findings。")
        layer_checks = [
            item
            for item in checks
            if isinstance(item, dict)
            and item.get("layer") in {layer, "input" if layer == "doc" else layer}
        ]
        if layer_checks:
            lines.append("")
            lines.append(
                md_table(
                    ["检查项", "负责人", "必需", "状态", "证据", "原因"],
                    [
                        [
                            item.get("check_id", ""),
                            item.get("owner", ""),
                            "是" if item.get("required") else "否",
                            item.get("status", ""),
                            "; ".join(item.get("evidence_refs") or []),
                            item.get("skip_reason") or "",
                        ]
                        for item in layer_checks
                    ],
                )
            )
        lines.append("")

    lines += ["## 5. UT 覆盖率", ""]
    coverage = model.get("coverage") or []
    if coverage:
        rows = []
        for item in coverage:
            line_metric = item.get("line") if isinstance(item.get("line"), dict) else {
                "pct": item.get("line_coverage"),
                "status": "not_available",
            }
            branch_metric = item.get("branch") if isinstance(item.get("branch"), dict) else {
                "pct": item.get("branch_coverage"),
                "status": "not_available",
            }
            rows.append(
                [
                    item.get("repo", ""),
                    _coverage_mode_label(str(item.get("mode") or item.get("scope") or "")),
                    item.get("change_set_hash", ""),
                    _metric_text(line_metric),
                    _metric_text(branch_metric),
                    item.get("status", ""),
                    "; ".join(item.get("limitations") or []),
                ]
            )
        lines.append(
            md_table(
                ["仓库", "口径", "范围锚点", "行覆盖率", "分支覆盖率", "状态", "限制/说明"],
                rows,
            )
        )
    else:
        lines.append("未生成 `coverage/coverage-summary.json`；报告不得把覆盖率写成通过。")
    lines += ["", "> 覆盖率是风险信号，不等于质量；不同仓库口径不合并。", ""]

    lines += ["## 6. TC 执行", ""]
    tc = model.get("tc") or []
    if tc:
        lines.append(
            md_table(
                ["用例", "AC", "优先级", "状态", "结果来源", "实际部署版本", "实测/缺陷", "备注"],
                [
                    [
                        item.get("id", item.get("case_id", "")),
                        ", ".join(item.get("ac_ids") or []) or item.get("ac", ""),
                        item.get("priority", ""),
                        item.get("status", ""),
                        item.get("result_source", ""),
                        item.get("deployment_version", ""),
                        item.get("actual", item.get("finding_id", "")),
                        item.get("note", item.get("notes", "")),
                    ]
                    for item in tc
                    if isinstance(item, dict)
                ],
            )
        )
    else:
        lines.append("未生成 `tc/tc-results.json`；TC-CRITICAL 按未检查或无效处理。")
    lines.append("")

    lines += ["## 7. 与上次审查的差异", ""]
    diff = model.get("diff") or {}
    if diff.get("previous_run"):
        labels = {
            "new": "本次新增",
            "resolved": "已修复",
            "regression": "回归",
            "still_present": "仍存在",
            "not_reevaluated": "本轮未重新评估",
        }
        for key, label in labels.items():
            values = diff.get(key) or []
            lines.append(f"- **{label}**：{', '.join(str(item) for item in values) or '无'}")
    else:
        lines.append("无历史运行可比较。")
    lines.append("")

    lines += ["## 8. 范围、版本与限制", ""]
    environment = model.get("environment") or {}
    repos = environment.get("repos") or {}
    if repos:
        lines.append("### 快照")
        lines.append("")
        lines.append(md_table(["仓库", "快照 SHA"], [[name, sha] for name, sha in repos.items()]))
        lines.append("")
    deployments = environment.get("deployments") or []
    lines += ["### 实际部署版本", ""]
    if deployments:
        lines.append(
            md_table(
                ["组件", "仓库", "实际 commit", "构建号", "匹配快照", "证据"],
                [
                    [
                        item.get("component", ""),
                        item.get("repo", ""),
                        item.get("actual_commit", ""),
                        item.get("build_id", ""),
                        "是" if item.get("matches_snapshot") else "否/未知",
                        item.get("evidence_ref", ""),
                    ]
                    for item in deployments
                    if isinstance(item, dict)
                ],
            )
        )
    else:
        lines.append("未配置或未采集到可验证的逐组件部署版本；TC 结果不可直接作为通过依据。")
    lines += ["", "### 限制与未验证项", ""]
    limitations = model.get("limitations") or []
    lines += [f"- {item}" for item in limitations] if limitations else ["- 无。"]
    lines.append("")

    lines += ["## 9. 执行偏差", ""]
    deviations = model.get("deviations") or []
    if deviations:
        for item in deviations:
            if isinstance(item, dict):
                lines.append(f"- **{item.get('type', '偏差')}**：{item.get('detail', '')}")
            else:
                lines.append(f"- {item}")
    else:
        lines.append("无。")
    lines.append("")

    lines += ["## 10. 附录", ""]
    for name in (
        "run-manifest.json",
        "scan.json",
        "docs-index.json",
        "change-set.json",
        "acceptance-points.json",
        "review-coverage.json",
        "findings/merged.json",
        "coverage/coverage-summary.json",
        "tc/tc-results.json",
    ):
        if (run_dir / name).exists():
            lines.append(f"- [{name}](./{name})")
    lines.append(f"- [report.html](./report.html)（在 GitLab 上通常需下载后打开）")
    links = model.get("links") or []
    if links:
        lines += ["", "### 已校验远端链接", ""]
        for link in links:
            if isinstance(link, dict) and link.get("url"):
                lines.append(f"- [{link.get('label', link.get('url'))}]({link.get('url')})")
    lines.append("")
    return "\n".join(lines)


def html_badge(severity: str = "", status: str = "") -> str:
    label = " ".join(part for part in (severity, status) if part)
    cls = {
        "P0": "p0",
        "P1": "p1",
        "P2": "p2",
        "P3": "p3",
    }.get(severity)
    if not cls:
        cls = {
            "passed": "ok",
            "confirmed": "ok",
            "approved": "ok",
            "failed": "p0",
            "pending": "warn",
            "needs_confirmation": "warn",
            "not_checked": "muted",
            "not_verified": "muted",
            "not_applicable": "muted",
            "invalidated": "warn",
        }.get(status, "muted")
    return f'<span class="badge {cls}">{html.escape(label)}</span>'


def html_table(headers: list[str], rows: list[list[Any]]) -> str:
    head = "".join(f"<th>{html.escape(str(item))}</th>" for item in headers)
    body = []
    for row in rows:
        cells = "".join(
            f"<td>{html.escape('' if cell is None else str(cell))}</td>" for cell in row
        )
        body.append(f"<tr>{cells}</tr>")
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def render_html(model: dict[str, Any], run_dir: Path) -> str:
    scope = model.get("scope") or {}
    requirements = scope.get("requirements") or model.get("requirements") or []
    decision = model.get("decision") or {}
    findings = sorted(model.get("findings") or [], key=finding_sort_key)
    conditions = decision.get("conditions") or []
    human_decisions = decision.get("human_decisions") or []
    max_unknowns = decision.get("max_unknowns") or []

    cards = [
        ("审查结论", decision.get("conclusion", "无法判定"), "verdict"),
        ("规则", decision.get("rule_id", ""), "plain"),
        ("阻断项", str(len(decision.get("blocking") or [])), "p0"),
        (
            "有效 P0/P1",
            str(
                sum(
                    1
                    for item in findings
                    if finding_active(item) and effective_severity(item) in {"P0", "P1"}
                )
            ),
            "p1",
        ),
        ("Findings", str(len(findings)), "plain"),
    ]
    cards_html = "".join(
        f'<div class="card {cls}"><div class="k">{html.escape(key)}</div>'
        f'<div class="v">{html.escape(str(value))}</div></div>'
        for key, value, cls in cards
    )
    conditions_html = ""
    if conditions:
        items = []
        for cond in conditions:
            if not isinstance(cond, dict):
                continue
            linked = ", ".join(
                str(item)
                for item in list(cond.get("finding_ids") or []) + list(cond.get("ac_ids") or [])
            )
            items.append(
                "<li><strong>{}</strong> · {} · 关联 {} · owner: {} · 期限: {} · 验收: {}</li>".format(
                    html.escape(str(cond.get("condition_id", ""))),
                    html.escape(str(cond.get("state", ""))),
                    html.escape(linked),
                    html.escape(str(cond.get("owner", ""))),
                    html.escape(str(cond.get("due_at", ""))),
                    html.escape(str(cond.get("exit_criteria", ""))),
                )
            )
        conditions_html = (
            '<div class="panel"><h2>放行条件（全部闭环才可放行）</h2><ul>'
            + "".join(items)
            + "</ul></div>"
        )
    humans_html = ""
    if human_decisions:
        items = []
        for item in human_decisions:
            if not isinstance(item, dict):
                continue
            items.append(
                "<li><strong>{}</strong> · {} · 建议：{} · 决策人：{} · 期限：{} · 状态：{}</li>".format(
                    html.escape(str(item.get("decision_id", ""))),
                    html.escape(str(item.get("question", ""))),
                    html.escape(str(item.get("recommendation", ""))),
                    html.escape(str(item.get("decider_role", ""))),
                    html.escape(str(item.get("due_at", ""))),
                    html.escape(str(item.get("status", ""))),
                )
            )
        humans_html = (
            '<div class="panel"><h2>需要真人决定</h2><ul>'
            + "".join(items)
            + "</ul></div>"
        )
    unknowns_html = ""
    if max_unknowns:
        unknowns_html = (
            '<div class="panel"><h2>最大未知</h2><ul>'
            + "".join(f"<li>{html.escape(str(item))}</li>" for item in max_unknowns)
            + "</ul></div>"
        )

    top_risks = model.get("top_risks") or []
    pending_risks = model.get("pending_high_risks") or []
    top_html = (
        "<ul>" + "".join(f"<li>{html.escape(str(item))}</li>" for item in top_risks) + "</ul>"
        if top_risks
        else "<p class='muted'>无已确认且完成复核的 P0/P1。</p>"
    )
    if pending_risks:
        top_html += "<h3>待复核高风险（不计入已确认 Top）</h3><ul>" + "".join(
            f"<li>{html.escape(str(item))}</li>" for item in pending_risks
        ) + "</ul>"

    matrix = model.get("ac_matrix") or []
    matrix_rows = []
    for row in matrix:
        test_design = row.get("test_design") or {}
        verification = row.get("verification") or {}
        matrix_rows.append(
            [
                row.get("ac_id", row.get("ac", "")),
                "是" if row.get("critical") else "否",
                row.get("text", row.get("description", "")),
                test_design.get("status", row.get("test_design_status", "")),
                ", ".join(test_design.get("tc_ids") or []),
                verification.get("status", row.get("verification_status", "")),
                ", ".join(verification.get("tc_ids") or []),
                ", ".join(verification.get("finding_ids") or row.get("finding_ids") or []),
            ]
        )
    matrix_html = (
        html_table(
            ["AC ID", "关键", "验收点", "设计覆盖", "设计 TC", "执行/验证", "执行 TC", "findings"],
            matrix_rows,
        )
        if matrix_rows
        else "<p class='muted'>未生成 AC 基线。</p>"
    )

    finding_parts = []
    for item in findings:
        evidence = "".join(
            f"<li><code>{html.escape(str(ev.get('ref', '')))}</code>"
            + (
                f"<br><span class='quote'>{html.escape(str(ev.get('excerpt', '')))}</span>"
                if ev.get("excerpt")
                else ""
            )
            + "</li>"
            for ev in (item.get("evidence") or [])
            if isinstance(ev, dict)
        )
        finding_parts.append(
            f"""
            <article class="finding {html.escape(effective_severity(item).lower())}">
              <div class="finding-head">
                <span class="fid">{html.escape(str(item.get('id', '')))}</span>
                {html_badge(effective_severity(item), '')}
                {html_badge('', str((item.get('verification') or {}).get('status', '')))}
                {html_badge('', str((item.get('review') or {}).get('status', '')))}
                <span class="layer">{html.escape(str(item.get('layer', '')))}</span>
              </div>
              <h3>{html.escape(str(item.get('title', '')))}</h3>
              <p><strong>状态：</strong>{html.escape(finding_status_line(item))}</p>
              <p><strong>影响：</strong>{html.escape(str(item.get('impact', '')))}</p>
              <p><strong>建议：</strong>{html.escape(str(item.get('recommendation', '')))}</p>
              <p><strong>负责人：</strong>{html.escape(str(item.get('owner', '')))} · <strong>置信度：</strong>{html.escape(str(item.get('confidence', '')))}</p>
              <details><summary>证据</summary><ul>{evidence}</ul></details>
            </article>
            """
        )
    findings_html = "".join(finding_parts) or (
        "<p class='muted'>无 finding；需核对 review-coverage 是否全部有证据。</p>"
    )

    coverage_rows = []
    for item in model.get("coverage") or []:
        line_metric = item.get("line") if isinstance(item.get("line"), dict) else {}
        branch_metric = item.get("branch") if isinstance(item.get("branch"), dict) else {}
        coverage_rows.append(
            [
                item.get("repo", ""),
                _coverage_mode_label(str(item.get("mode") or item.get("scope") or "")),
                _metric_text(line_metric),
                _metric_text(branch_metric),
                item.get("status", ""),
                "; ".join(item.get("limitations") or []),
            ]
        )
    coverage_html = (
        html_table(["仓库", "口径", "行覆盖率", "分支覆盖率", "状态", "限制"], coverage_rows)
        if coverage_rows
        else "<p class='muted'>未生成 coverage-summary。</p>"
    )
    tc_rows = []
    for item in model.get("tc") or []:
        if isinstance(item, dict):
            tc_rows.append(
                [
                    item.get("id", item.get("case_id", "")),
                    ", ".join(item.get("ac_ids") or []) or item.get("ac", ""),
                    item.get("priority", ""),
                    item.get("status", ""),
                    item.get("result_source", ""),
                    item.get("deployment_version", ""),
                    item.get("actual", item.get("finding_id", "")),
                ]
            )
    tc_html = (
        html_table(["用例", "AC", "优先级", "状态", "来源", "部署版本", "实测/缺陷"], tc_rows)
        if tc_rows
        else "<p class='muted'>未生成 tc-results。</p>"
    )
    checks_rows = [
        [
            item.get("check_id", ""),
            item.get("layer", ""),
            item.get("owner", ""),
            "是" if item.get("required") else "否",
            item.get("status", ""),
            "; ".join(item.get("evidence_refs") or []),
            item.get("skip_reason") or "",
        ]
        for item in (model.get("review_checks") or [])
        if isinstance(item, dict)
    ]
    checks_html = (
        html_table(["检查项", "层", "负责人", "必需", "状态", "证据", "原因"], checks_rows)
        if checks_rows
        else "<p class='muted'>未生成 review-coverage。</p>"
    )
    diff = model.get("diff") or {}
    diff_html = "<p class='muted'>无历史运行可比较。</p>"
    if diff.get("previous_run"):
        labels = {
            "new": "本次新增",
            "resolved": "已修复",
            "regression": "回归",
            "still_present": "仍存在",
            "not_reevaluated": "本轮未重新评估",
        }
        diff_html = "<ul>" + "".join(
            f"<li><strong>{label}</strong>：{html.escape(', '.join(str(x) for x in (diff.get(key) or [])) or '无')}</li>"
            for key, label in labels.items()
        ) + "</ul>"

    env = model.get("environment") or {}
    repos = env.get("repos") or {}
    env_rows = [[name, sha] for name, sha in repos.items()]
    env_html = (
        html_table(["仓库", "快照 SHA"], env_rows)
        if env_rows
        else "<p class='muted'>无快照信息。</p>"
    )
    deployments = env.get("deployments") or []
    deployment_rows = [
        [
            item.get("component", ""),
            item.get("repo", ""),
            item.get("actual_commit", ""),
            item.get("build_id", ""),
            "是" if item.get("matches_snapshot") else "否/未知",
            item.get("evidence_ref", ""),
        ]
        for item in deployments
        if isinstance(item, dict)
    ]
    deployments_html = (
        html_table(["组件", "仓库", "实际 commit", "构建号", "匹配快照", "证据"], deployment_rows)
        if deployment_rows
        else "<p class='muted'>未配置可验证的部署版本证据。</p>"
    )
    limitations = model.get("limitations") or []
    limitations_html = (
        "<ul>" + "".join(f"<li>{html.escape(str(item))}</li>" for item in limitations) + "</ul>"
        if limitations
        else "<p class='muted'>无。</p>"
    )
    deviations = model.get("deviations") or []
    deviations_html = (
        "<ul>"
        + "".join(
            f"<li><strong>{html.escape(str(item.get('type', '偏差') if isinstance(item, dict) else '偏差'))}</strong>："
            f"{html.escape(str(item.get('detail', '') if isinstance(item, dict) else item))}</li>"
            for item in deviations
        )
        + "</ul>"
        if deviations
        else "<p class='muted'>无。</p>"
    )
    links = model.get("links") or []
    links_html = (
        "<ul>"
        + "".join(
            f'<li><a href="{html.escape(str(item.get("url", "")), quote=True)}">'
            f'{html.escape(str(item.get("label", item.get("url", ""))))}</a></li>'
            for item in links
            if isinstance(item, dict) and item.get("url")
        )
        + "</ul>"
        if links
        else "<p class='muted'>尚无经校验的远端链接。</p>"
    )

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(', '.join(requirements))} 需求审查报告</title>
<style>
:root {{
  --bg:#f6f7f9; --panel:#fff; --text:#1f2933; --muted:#667085; --line:#d9dee7;
  --p0:#b42318; --p1:#b54708; --p2:#8a6d00; --ok:#067647; --warn:#b54708; --blue:#175cd3;
}}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--text); font:15px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif; }}
main {{ max-width:1180px; margin:0 auto; padding:32px 20px 64px; }}
h1 {{ margin:0 0 6px; font-size:30px; }}
h2 {{ margin-top:34px; padding-bottom:8px; border-bottom:1px solid var(--line); font-size:21px; }}
h3 {{ margin:18px 0 6px; font-size:17px; }}
.sub {{ color:var(--muted); margin-bottom:20px; }}
.cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(130px,1fr)); gap:12px; margin:18px 0; }}
.card {{ background:var(--panel); border:1px solid var(--line); border-radius:12px; padding:14px 16px; }}
.card .k {{ color:var(--muted); font-size:12px; letter-spacing:.04em; }}
.card .v {{ font-size:22px; font-weight:700; margin-top:4px; }}
.card.p0 .v {{ color:var(--p0); }} .card.p1 .v {{ color:var(--p1); }} .card.verdict .v {{ color:var(--blue); font-size:18px; }}
.panel {{ background:var(--panel); border:1px solid var(--line); border-radius:12px; padding:16px 20px; margin:14px 0; }}
.badge {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:12px; font-weight:700; margin-right:6px; }}
.badge.p0 {{ background:#fee4e2; color:var(--p0); }} .badge.p1 {{ background:#fef0c7; color:var(--p1); }}
.badge.p2 {{ background:#fef7c3; color:var(--p2); }} .badge.p3,.badge.muted {{ background:#eef2f6; color:var(--muted); }}
.badge.ok {{ background:#d1fadf; color:var(--ok); }} .badge.warn {{ background:#fef0c7; color:var(--warn); }}
.finding {{ border-left:4px solid var(--line); margin:12px 0; padding:12px 16px; background:var(--panel); border-radius:0 12px 12px 0; }}
.finding.p0 {{ border-left-color:var(--p0); }} .finding.p1 {{ border-left-color:var(--p1); }}
.finding.p2 {{ border-left-color:var(--p2); }} .finding.p3 {{ border-left-color:var(--muted); }}
.finding-head {{ display:flex; align-items:center; gap:4px; flex-wrap:wrap; }}
.fid {{ font-family:ui-monospace,SFMono-Regular,Consolas,monospace; font-weight:700; margin-right:6px; }}
.layer {{ color:var(--muted); font-size:12px; margin-left:auto; }}
table {{ width:100%; border-collapse:collapse; background:var(--panel); margin:12px 0; font-size:13px; }}
th,td {{ border:1px solid var(--line); padding:8px 10px; text-align:left; vertical-align:top; }}
th {{ background:#f1f3f6; }}
code {{ background:#eef2f6; padding:1px 5px; border-radius:4px; font-size:12px; }}
.quote {{ color:var(--muted); font-size:12px; }}
.muted {{ color:var(--muted); }}
details {{ margin-top:6px; }}
li {{ margin:4px 0; }}
@media print {{ body {{ background:#fff; }} main {{ max-width:none; padding:0; }} .card,.panel,.finding,table {{ break-inside:avoid; }} }}
</style>
</head>
<body>
<main>
  <h1>{html.escape(', '.join(requirements))} 需求审查报告</h1>
  <div class="sub">run-id: {html.escape(str(model.get('run_id', '')))} · 生成时间: {html.escape(str(model.get('generated_at', '')))} · 端: {html.escape(str(scope.get('end', '')))} · 模块: {html.escape(str(scope.get('module', '')))}</div>
  <section class="cards">{cards_html}</section>
  <section class="panel"><h2>审查结论（AI 建议）</h2><p><strong>{html.escape(str(decision.get('conclusion', '')))}</strong> · <code>{html.escape(str(decision.get('rule_id', '')))}</code></p><p>{html.escape(str(decision.get('rationale', '')))}</p><p><strong>阻断项：</strong>{html.escape(', '.join(str(x) for x in (decision.get('blocking') or [])) or '无')}</p></section>
  {conditions_html}
  {humans_html}
  {unknowns_html}
  <h2>关键风险</h2><div class="panel">{top_html}</div>
  <h2>需求追踪矩阵</h2>{matrix_html}
  <h2>关键发现</h2>{findings_html}
  <h2>检查回执</h2>{checks_html}
  <h2>UT 覆盖率</h2>{coverage_html}
  <p class="muted">覆盖率是风险信号，不等于质量；不同仓库口径不合并。</p>
  <h2>TC 执行</h2>{tc_html}
  <h2>与上次审查的差异</h2><div class="panel">{diff_html}</div>
  <h2>范围、版本与限制</h2><div class="panel"><h3>快照</h3>{env_html}<h3>实际部署版本</h3>{deployments_html}<h3>限制与未验证项</h3>{limitations_html}</div>
  <h2>执行偏差</h2><div class="panel">{deviations_html}</div>
  <h2>远端链接</h2><div class="panel">{links_html}</div>
</main>
</body>
</html>
"""


def update_index(group_dir: Path) -> None:
    rows = []
    for run_dir in sorted(group_dir.iterdir(), reverse=True) if group_dir.is_dir() else []:
        if not run_dir.is_dir():
            continue
        model_path = run_dir / "report-model.json"
        if not model_path.is_file():
            continue
        try:
            model = read_json(model_path)
        except ReviewError:
            continue
        decision = model.get("decision") or {}
        findings = model.get("findings") or []
        effective_p0 = sum(
            1
            for item in findings
            if isinstance(item, dict)
            and finding_active(item)
            and effective_severity(item) == "P0"
        )
        effective_p1 = sum(
            1
            for item in findings
            if isinstance(item, dict)
            and finding_active(item)
            and effective_severity(item) == "P1"
        )
        scope = model.get("scope") or {}
        rows.append(
            [
                run_dir.name,
                model.get("generated_at", ""),
                decision.get("conclusion", "无法判定"),
                effective_p0,
                effective_p1,
                scope.get("requirement_key", ""),
                f"[report.md](./{run_dir.name}/report.md)",
                f"[report.html](./{run_dir.name}/report.html)（下载后打开）",
            ]
        )
    if not rows:
        return
    lines = [
        "# 审查报告索引",
        "",
        md_table(
            ["run-id", "生成时间", "AI 结论", "有效 P0", "有效 P1", "requirement_key", "Markdown", "HTML"],
            rows,
        ),
        "",
    ]
    write_text(group_dir / "index.md", "\n".join(lines))


def acceptance_baseline_id(acceptance: dict[str, Any]) -> str:
    frozen_items = []
    for item in acceptance.get("items") or []:
        if not isinstance(item, dict):
            continue
        frozen_items.append(
            {
                key: item.get(key)
                for key in (
                    "id",
                    "requirement",
                    "text",
                    "critical",
                    "category",
                    "origin",
                    "status",
                    "extracted_by",
                    "source_refs",
                    "confirmation",
                    "supersedes",
                    "superseded_by",
                )
            }
        )
    frozen_gaps = []
    for gap in acceptance.get("coverage_gaps") or []:
        if not isinstance(gap, dict):
            continue
        frozen_gaps.append(
            {
                key: gap.get(key)
                for key in (
                    "gap_id",
                    "source_ref",
                    "reason",
                    "impact",
                    "critical",
                    "confirmed_by",
                    "confirmed_at",
                    "evidence_ref",
                )
            }
        )
    payload = {
        "schema_version": acceptance.get("schema_version"),
        "requirements": acceptance.get("requirements") or [],
        "baseline_version": acceptance.get("baseline_version"),
        "status": acceptance.get("status"),
        "items": frozen_items,
        "coverage_gaps": frozen_gaps,
    }
    return canonical_hash(payload)


def _configured_owner_names(owners: Any, requirements: list[str] | None = None) -> set[str]:
    names: set[str] = set()

    def collect(value: Any) -> None:
        if isinstance(value, str):
            text = value.strip()
            if text:
                names.add(text)
        elif isinstance(value, list):
            for item in value:
                collect(item)
        elif isinstance(value, dict):
            for item in value.values():
                collect(item)

    if isinstance(owners, dict):
        reqs = {str(item) for item in (requirements or [])}
        scoped = [owners.get(req) for req in reqs if req in owners]
        if scoped:
            collect(scoped)
        else:
            collect(owners)
    else:
        collect(owners)
    return names


def baseline_confirmation_errors(
    acceptance: dict[str, Any],
    owners: Any = None,
) -> list[str]:
    errors: list[str] = []
    allowed_owners = _configured_owner_names(
        owners, [str(item) for item in (acceptance.get("requirements") or [])]
    )
    items = [
        item
        for item in (acceptance.get("items") or [])
        if isinstance(item, dict) and item.get("status") != "superseded"
    ]
    critical = [item for item in items if item.get("critical") is True]
    if not critical:
        errors.append("AC 基线没有关键 AC，不能标为 confirmed")
    for item in items:
        ac_id = str(item.get("id") or "")
        confirmation = item.get("confirmation") or {}
        if confirmation.get("status") != "confirmed":
            errors.append(f"AC {ac_id} 尚未确认")
            continue
        for key in ("by", "confirmed_at", "evidence_ref"):
            if not str(confirmation.get(key) or "").strip():
                errors.append(f"AC {ac_id} 的 confirmation.{key} 为空")
        if item.get("critical") is True:
            if confirmation.get("by_kind") != "human":
                errors.append(f"关键 AC {ac_id} 必须由真人确认")
            elif allowed_owners and str(confirmation.get("by") or "").strip() not in allowed_owners:
                errors.append(f"关键 AC {ac_id} 的确认人不是配置的需求/测试 owner")
        else:
            if confirmation.get("by_kind") == "agent" and confirmation.get("by") == item.get("extracted_by"):
                errors.append(f"非关键 AC {ac_id} 的复核者不能是提取者")
            elif confirmation.get("by") == item.get("extracted_by"):
                errors.append(f"非关键 AC {ac_id} 的确认者不能是提取者")
    for gap in acceptance.get("coverage_gaps") or []:
        if not isinstance(gap, dict):
            continue
        if gap.get("critical") is True and gap.get("status") == "open":
            errors.append(f"关键覆盖缺口未关闭：{gap.get('gap_id')}")
        for key in ("confirmed_by", "confirmed_at", "evidence_ref"):
            if not str(gap.get(key) or "").strip():
                errors.append(f"覆盖缺口 {gap.get('gap_id')} 缺少 {key}")
    return errors


def _validate_findings(
    findings: list[dict[str, Any]],
    manifest: dict[str, Any],
    acceptance: dict[str, Any] | None,
    errors: list[str],
    warnings: list[str],
) -> None:
    seen_fps: set[str] = set()
    valid_ac_ids = {
        str(item.get("id"))
        for item in ((acceptance or {}).get("items") or [])
        if isinstance(item, dict) and item.get("id")
    }
    for index, item in enumerate(findings):
        if not isinstance(item, dict):
            errors.append(f"finding[{index}] is not an object")
            continue
        prefix = f"finding[{index}]"
        errors.extend(validate_schema(item, "finding.schema.json"))
        fp = finding_fingerprint(item)
        expected_id = finding_id_from_fingerprint(fp)
        if item.get("fingerprint") != fp:
            errors.append(f"{prefix} fingerprint does not match formula")
        if item.get("id") != expected_id:
            errors.append(f"{prefix} id must be {expected_id}")
        if fp in seen_fps:
            errors.append(f"{prefix} duplicate fingerprint {fp}")
        seen_fps.add(fp)
        source_roles = item.get("source_roles") or []
        if item.get("source_role") not in source_roles:
            errors.append(f"{prefix} source_role must be present in source_roles")
        if not all(role in ROLES for role in source_roles):
            errors.append(f"{prefix} source_roles contains an unknown role")
        if item.get("owner_status") == "unassigned" and item.get("owner") != "待确认":
            errors.append(f"{prefix} owner_status=unassigned requires owner='待确认'")
        if item.get("owner_status") == "assigned" and item.get("owner") == "待确认":
            errors.append(f"{prefix} owner='待确认' requires owner_status=unassigned")
        if acceptance and valid_ac_ids:
            unknown_acs = [ac for ac in (item.get("ac_ids") or []) if ac not in valid_ac_ids]
            if unknown_acs:
                errors.append(f"{prefix} references unknown AC ids: {unknown_acs}")
        verification = item.get("verification") or {}
        lifecycle = item.get("lifecycle") or {}
        review = item.get("review")
        severity = item.get("severity")
        if severity in {"P0", "P1"}:
            if not isinstance(review, dict):
                errors.append(f"{prefix} P0/P1 requires review object")
            else:
                status = review.get("status")
                if status == "pending" and review.get("final_severity") is not None:
                    errors.append(f"{prefix} pending review requires final_severity=null")
                if status == "approved" and review.get("final_severity") != severity:
                    errors.append(f"{prefix} approved review final_severity must equal severity")
                if status == "severity_changed" and review.get("final_severity") == severity:
                    errors.append(f"{prefix} severity_changed final_severity must differ from severity")
                if status == "rejected" and lifecycle.get("state") != "dismissed":
                    errors.append(f"{prefix} rejected review requires lifecycle=dismissed")
                if status in {"approved", "severity_changed", "rejected"}:
                    if review.get("reviewer_kind") == "agent":
                        if review.get("reviewer") not in ROLES:
                            errors.append(f"{prefix} agent reviewer must be a named standard role")
                        if review.get("reviewer") in source_roles:
                            errors.append(f"{prefix} reviewer cannot be one of source_roles")
                    elif review.get("reviewer_kind") == "human":
                        if not str(review.get("reviewer") or "").strip():
                            errors.append(f"{prefix} human reviewer must be named")
                    else:
                        errors.append(f"{prefix} terminal review requires reviewer_kind")
        if lifecycle.get("state") == "dismissed" and not (
            isinstance(review, dict) and review.get("status") == "rejected"
        ):
            errors.append(f"{prefix} dismissed requires review.status=rejected")
        if lifecycle.get("state") == "resolved":
            if verification.get("status") != "confirmed":
                errors.append(f"{prefix} resolved requires verification.status=confirmed")
            resolution = lifecycle.get("resolution") or {}
            if not resolution.get("evidence_refs"):
                errors.append(f"{prefix} resolved requires resolution evidence_refs")
            if severity in {"P0", "P1"} and not (
                isinstance(review, dict)
                and review.get("status") in {"approved", "severity_changed"}
            ):
                errors.append(f"{prefix} resolved P0/P1 requires terminal approval review")
        if lifecycle.get("state") == "accepted_risk" and not lifecycle.get("risk_acceptance"):
            errors.append(f"{prefix} accepted_risk requires risk_acceptance")
    if not findings:
        warnings.append("no findings; verify review-coverage proves the checks actually ran")


def _validate_change_set(
    change_set: dict[str, Any],
    manifest: dict[str, Any],
    run_dir: Path,
    errors: list[str],
    warnings: list[str],
) -> None:
    errors.extend(validate_schema(change_set, "change-set.schema.json"))
    expected_hash = canonical_hash(change_set)
    if manifest.get("change_set_hash") and manifest.get("change_set_hash") != expected_hash:
        errors.append("run-manifest change_set_hash does not match change-set.json")
    if change_set.get("requirements") != manifest_requirements(manifest):
        errors.append("change-set requirements do not match manifest scope")
    repo_shas = {
        str(item.get("name")): str(item.get("snapshot_sha") or "")
        for item in (manifest.get("repos") or [])
        if isinstance(item, dict)
    }
    snapshot = change_set.get("snapshot") or {}
    for name, sha in (snapshot.get("repos") or {}).items():
        if name in repo_shas and repo_shas[name] and sha != repo_shas[name]:
            errors.append(f"change-set snapshot SHA mismatch for {name}")
    if not change_set.get("commits") and not change_set.get("files"):
        errors.append("change-set has no included commits or files")
    range_context = change_set.get("range_context")
    if isinstance(range_context, dict) and range_context.get("used_as_scope") is not False:
        errors.append("change-set range_context.used_as_scope must be false")
    included = [item for item in (change_set.get("files") or []) if item.get("status") == "included"]
    if not included:
        warnings.append("change-set has no included files")


def _validate_acceptance(
    acceptance: dict[str, Any],
    manifest: dict[str, Any],
    errors: list[str],
    warnings: list[str],
) -> None:
    errors.extend(validate_schema(acceptance, "acceptance-points.schema.json"))
    expected_id = acceptance_baseline_id(acceptance)
    if acceptance.get("baseline_id") != expected_id:
        errors.append(
            f"acceptance-points baseline_id is stale; expected {expected_id}, run baseline --run to freeze"
        )
    if manifest.get("baseline_id") and manifest.get("baseline_id") != expected_id:
        errors.append("run-manifest baseline_id does not match acceptance-points.json")
    if acceptance.get("requirements") != manifest_requirements(manifest):
        errors.append("acceptance-points requirements do not match manifest scope")
    if acceptance.get("status") == "confirmed":
        for message in baseline_confirmation_errors(acceptance, manifest.get("owners")):
            errors.append(message)
    elif acceptance.get("status") == "failed":
        warnings.append("AC baseline status is failed")
    else:
        warnings.append(f"AC baseline status is {acceptance.get('status')}")
    for item in acceptance.get("items") or []:
        if not isinstance(item, dict):
            continue
        verification = item.get("verification") or {}
        if verification.get("status") == "passed" and not (
            verification.get("tc_ids") or verification.get("finding_ids")
        ):
            errors.append(
                f"AC {item.get('id')} verification=passed requires tc_ids or finding_ids"
            )


def _validate_review_coverage(
    coverage: dict[str, Any],
    manifest: dict[str, Any],
    findings: list[dict[str, Any]],
    errors: list[str],
    warnings: list[str],
) -> None:
    errors.extend(validate_schema(coverage, "review-coverage.schema.json"))
    if manifest.get("baseline_id") and coverage.get("baseline_id") != manifest.get("baseline_id"):
        errors.append("review-coverage baseline_id does not match manifest baseline_id")
    expected_change_hash = manifest.get("change_set_hash") or ""
    if expected_change_hash and coverage.get("change_set_hash") != expected_change_hash:
        errors.append("review-coverage change_set_hash does not match manifest change_set_hash")
    checks = coverage.get("checks") or []
    by_id = {
        str(item.get("check_id")): item
        for item in checks
        if isinstance(item, dict) and item.get("check_id")
    }
    missing = [item for item in MINIMUM_CHECKS if item not in by_id]
    if missing:
        errors.append("review-coverage missing minimum checks: " + ", ".join(missing))
    for item in checks:
        if not isinstance(item, dict):
            continue
        if item.get("status") == "passed" and not item.get("evidence_refs"):
            errors.append(f"review-coverage check {item.get('check_id')} passed without evidence")
        if item.get("status") == "failed" and not item.get("finding_ids"):
            errors.append(f"review-coverage check {item.get('check_id')} failed without finding_ids")
        if item.get("status") in {"not_applicable", "not_checked"} and not item.get("skip_reason"):
            errors.append(f"review-coverage check {item.get('check_id')} needs skip_reason")
    active_unreviewed = [
        item
        for item in findings
        if isinstance(item, dict)
        and finding_active(item)
        and effective_severity(item) in {"P0", "P1"}
        and not review_terminal(item)
    ]
    p0p1 = by_id.get("P0P1-REVIEW")
    if p0p1 and p0p1.get("status") == "passed" and active_unreviewed:
        errors.append("P0P1-REVIEW cannot be passed while active P0/P1 is unreviewed")
    tool_runs = [
        item
        for item in (coverage.get("tool_runs") or [])
        if isinstance(item, dict)
    ]
    if not tool_runs:
        errors.append("review-coverage tool_runs is empty")
        return
    ut_runs = [
        item
        for item in tool_runs
        if str(item.get("tool") or "").strip().lower() in {"ut", "coverage"}
    ]
    tc_runs = [
        item
        for item in tool_runs
        if str(item.get("tool") or "").strip().lower() in {"tc", "tc-env", "ego-browser"}
    ]
    if not ut_runs:
        errors.append(
            "review-coverage tool_runs must record UT execution or an explicit not_run/skipped reason"
        )
    if not tc_runs:
        errors.append(
            "review-coverage tool_runs must record TC environment verification/execution"
        )
    for item in [*ut_runs, *tc_runs]:
        status = str(item.get("status") or "")
        if status in {"skipped", "not_run"} and not str(item.get("reason") or "").strip():
            errors.append(
                f"review-coverage tool_run {item.get('tool')} status={status} requires reason"
            )
        if status == "passed" and not (
            item.get("evidence_ref") or item.get("evidence_refs")
        ):
            errors.append(
                f"review-coverage tool_run {item.get('tool')} passed without evidence_ref"
            )


def _validate_coverage_summary(
    coverage: dict[str, Any],
    manifest: dict[str, Any],
    change_set: dict[str, Any] | None,
    run_dir: Path,
    errors: list[str],
    warnings: list[str],
) -> None:
    errors.extend(validate_schema(coverage, "coverage-summary.schema.json"))
    expected_change_hash = manifest.get("change_set_hash") or (
        canonical_hash(change_set) if change_set else ""
    )
    if expected_change_hash and coverage.get("change_set_hash") != expected_change_hash:
        errors.append("coverage-summary change_set_hash does not match manifest change_set_hash")
    items = coverage.get("items") or []
    by_repo: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        if isinstance(item, dict):
            by_repo.setdefault(str(item.get("repo")), []).append(item)
    for repo in UT_REPOS:
        repo_items = by_repo.get(repo) or []
        if len(repo_items) != 1:
            errors.append(f"coverage-summary must contain exactly one item for {repo}")
            continue
        item = repo_items[0]
        if item.get("status") == "NO_SOURCE_CHANGES" and item.get("mode") != "none":
            errors.append(f"{repo} NO_SOURCE_CHANGES requires mode=none")
        if item.get("mode") == "none" and item.get("status") != "NO_SOURCE_CHANGES":
            errors.append(f"{repo} mode=none requires status=NO_SOURCE_CHANGES")
        if repo == "recircle-platform" and item.get("mode") == "changed-production-lines":
            if not item.get("scope_filter_ref"):
                errors.append("backend coverage requires non-empty scope_filter_ref")
        if repo in {"recircle-platform-front", "recircle-business-mobile"}:
            if item.get("mode") == "changed-files-full" and item.get("status") == "NO_SOURCE_CHANGES":
                errors.append(f"{repo} changed-files-full cannot be NO_SOURCE_CHANGES")
        is_partial = item.get("status") == "PARTIAL"
        if bool(item.get("partial")) != is_partial:
            errors.append(f"{repo} status=PARTIAL and partial flag must match")
        for metric_name in ("line", "branch"):
            metric = item.get(metric_name) or {}
            if metric.get("pct") is None and metric.get("status") != "not_available":
                errors.append(f"{repo} {metric_name}.pct=null requires status=not_available")
            if metric.get("pct") is not None and metric.get("status") == "not_available":
                errors.append(f"{repo} {metric_name} has pct but status=not_available")
        raw_report = item.get("raw_report")
        if raw_report:
            report_path = run_dir / raw_report
            if not report_path.is_file():
                errors.append(f"{repo} raw_report not found: {raw_report}")
            elif item.get("report_sha256") and item.get("report_sha256") != sha256_file(report_path):
                errors.append(f"{repo} report_sha256 does not match {raw_report}")
        elif item.get("status") == "measured":
            errors.append(f"{repo} measured coverage requires raw_report")
    binding_path = run_dir / "coverage" / "baseline-binding.json"
    binding = _read_optional_json(binding_path)
    has_usable_results = any(
        isinstance(item, dict)
        and (
            item.get("status") not in {"not_checked", "NO_SOURCE_CHANGES"}
            or item.get("raw_report")
            or item.get("tests")
        )
        for item in items
    )
    if has_usable_results:
        if not isinstance(binding, dict):
            errors.append("coverage/baseline-binding.json missing; rerun coverage")
        else:
            if binding.get("stale") is True:
                errors.append("coverage baseline binding is stale; rerun coverage")
            if manifest.get("baseline_id") and binding.get("baseline_id") != manifest.get("baseline_id"):
                errors.append(
                    "coverage baseline_id does not match manifest baseline_id; rerun coverage"
                )
            if expected_change_hash and binding.get("change_set_hash") != expected_change_hash:
                errors.append("coverage baseline binding change_set_hash does not match manifest")
            summary_path = run_dir / "coverage" / "coverage-summary.json"
            if (
                summary_path.is_file()
                and binding.get("coverage_summary_sha256")
                and binding.get("coverage_summary_sha256") != sha256_file(summary_path)
            ):
                errors.append("coverage-summary.json changed after baseline binding; rerun coverage")


def _validate_report_model(
    model: dict[str, Any],
    manifest: dict[str, Any],
    run_dir: Path,
    findings: list[dict[str, Any]],
    acceptance: dict[str, Any] | None,
    review_coverage: dict[str, Any] | None,
    coverage_summary: dict[str, Any] | None,
    tc_results: dict[str, Any] | None,
    docs_index: dict[str, Any] | None,
    errors: list[str],
    warnings: list[str],
) -> None:
    errors.extend(validate_schema(model, "report-model.schema.json"))
    if model.get("run_id") != manifest.get("run_id"):
        errors.append("report-model run_id does not match manifest")
    decision = model.get("decision") or {}
    existing_decision = decision if isinstance(decision, dict) else None
    coverage_binding = _read_optional_json(run_dir / "coverage" / "baseline-binding.json")
    coverage_stale = bool(
        isinstance(coverage_binding, dict)
        and manifest.get("baseline_id")
        and (
            coverage_binding.get("stale") is True
            or (
                coverage_binding.get("baseline_id")
                and coverage_binding.get("baseline_id") != manifest.get("baseline_id")
            )
        )
    )
    expected = compute_decision(
        findings=findings,
        acceptance=acceptance,
        review_coverage=review_coverage,
        coverage_summary=coverage_summary,
        tc_results=tc_results,
        docs_index=docs_index,
        manifest=manifest,
        existing_decision=existing_decision,
        coverage_stale=coverage_stale,
    )
    if decision.get("conclusion") != expected.get("conclusion"):
        errors.append(
            f"report-model decision conclusion is inconsistent: got {decision.get('conclusion')!r}, "
            f"expected {expected.get('conclusion')!r}"
        )
    if decision.get("rule_id") != expected.get("rule_id"):
        errors.append(
            f"report-model decision rule_id is inconsistent: got {decision.get('rule_id')!r}, "
            f"expected {expected.get('rule_id')!r}"
        )
    expected_top, _ = compute_top_risks(findings, acceptance)
    if list(model.get("top_risks") or []) != expected_top:
        errors.append("report-model top_risks is stale or not sorted; rerun render")
    model_finding_ids = {
        str(item.get("id")) for item in (model.get("findings") or []) if isinstance(item, dict)
    }
    merged_ids = {str(item.get("id")) for item in findings if isinstance(item, dict)}
    if model_finding_ids != merged_ids:
        errors.append("report-model findings are out of sync with findings/merged.json")
    if acceptance:
        active_ac_ids = {
            str(item.get("id"))
            for item in (acceptance.get("items") or [])
            if isinstance(item, dict) and item.get("status") != "superseded"
        }
        matrix_ac_ids = {
            str(item.get("ac_id") or item.get("ac") or "")
            for item in (model.get("ac_matrix") or [])
            if isinstance(item, dict)
        }
        if active_ac_ids and not active_ac_ids.issubset(matrix_ac_ids):
            errors.append("report-model ac_matrix is missing active AC IDs")
    if decision.get("conclusion") == "有条件通过" and not decision.get("conditions"):
        errors.append("有条件通过 requires at least one release condition")
    report_md = run_dir / "report.md"
    report_html = run_dir / "report.html"
    if report_md.is_file():
        text = report_md.read_text(encoding="utf-8", errors="replace")
        if re.search(r"\]\((?:[A-Za-z]:[\\/]|file://)", text):
            errors.append("report.md contains local absolute file links")
        if re.search(r"(?i)(?:password|passwd|authorization|cookie|access_token|refresh_token)\s*[:=]\s*(?!\[?REDACTED)", text):
            errors.append("report.md may contain credential values")
        if re.search(r"(?<!\d)1[3-9]\d{9}(?!\d)", text):
            warnings.append("report.md contains an 11-digit value that may be a personal phone number")
    if report_html.is_file():
        text = report_html.read_text(encoding="utf-8", errors="replace")
        if "<!doctype html>" not in text.lower():
            errors.append("report.html is missing doctype")
        if re.search(r"(?i)(?:password|passwd|authorization|cookie|access_token|refresh_token)\s*[:=]\s*(?!\[?REDACTED)", text):
            errors.append("report.html may contain credential values")
    serialized = json.dumps(model, ensure_ascii=False)
    if re.search(r'"(?:password|user_phone|access_token|refresh_token|authorization|cookie)"\s*:', serialized):
        errors.append("report-model contains a credential or phone field")
    for link in model.get("links") or []:
        if not isinstance(link, dict):
            continue
        url = str(link.get("url") or "")
        if url and not url.startswith(("http://", "https://")):
            errors.append(f"report-model links must use http(s) URLs: {url}")
        if url.startswith("file://") or re.match(r"^[A-Za-z]:[\\/]", url):
            errors.append(f"report-model links must not be local paths: {url}")
    if not model.get("limitations"):
        warnings.append("report-model limitations is empty")


def validate_run(run_dir: Path, persist: bool = True) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    manifest_file = run_dir / "run-manifest.json"
    if not manifest_file.is_file():
        return {"ok": False, "errors": ["run-manifest.json missing"], "warnings": []}
    try:
        manifest = load_run(run_dir)
    except ReviewError as exc:
        return {"ok": False, "errors": [str(exc)], "warnings": []}
    required = (
        "scan.json",
        "docs-index.json",
        "change-set.json",
        "acceptance-points.json",
        "review-coverage.json",
        "findings/merged.json",
        "coverage/coverage-summary.json",
        "report-model.json",
        "report.md",
        "report.html",
    )
    for name in required:
        if not (run_dir / name).is_file():
            errors.append(f"{name} missing")
    if not (run_dir / "tc" / "tc-results.json").is_file():
        warnings.append("tc/tc-results.json missing; TC-CRITICAL must be not_checked/invalidated")
    if not manifest.get("scope") or not manifest["scope"].get("requirement_key"):
        errors.append("run-manifest missing scope.requirement_key")
    for repo in manifest.get("repos") or []:
        if not isinstance(repo, dict):
            continue
        for key in (
            "remote_url",
            "local_ref_before",
            "fetched_sha",
            "ls_remote_sha",
            "snapshot_sha",
            "logical_input_sha",
            "fetched_at",
        ):
            if key not in repo:
                errors.append(f"run-manifest repo {repo.get('name')} missing {key}")
        if repo.get("snapshot_sha") and repo.get("fetched_sha") and repo.get("ls_remote_sha"):
            if not (repo.get("snapshot_sha") == repo.get("fetched_sha") == repo.get("ls_remote_sha")):
                errors.append(f"run-manifest repo {repo.get('name')} SHA verification mismatch")
    artifacts: dict[str, Any] = {}
    for name in (
        "scan.json",
        "docs-index.json",
        "change-set.json",
        "acceptance-points.json",
        "review-coverage.json",
        "report-model.json",
        "coverage/coverage-summary.json",
        "tc/tc-results.json",
        "findings/merged.json",
    ):
        artifacts[name] = _read_optional_json(run_dir / name)
    findings = artifacts["findings/merged.json"]
    if isinstance(findings, dict):
        findings = findings.get("findings") or []
    if not isinstance(findings, list):
        if not (run_dir / "findings" / "merged.json").is_file():
            errors.append("findings/merged.json missing")
        findings = []
    if isinstance(artifacts["change-set.json"], dict):
        _validate_change_set(artifacts["change-set.json"], manifest, run_dir, errors, warnings)
    if isinstance(artifacts["acceptance-points.json"], dict):
        _validate_acceptance(
            artifacts["acceptance-points.json"], manifest, errors, warnings
        )
    tc_results = artifacts["tc/tc-results.json"]
    if isinstance(tc_results, dict):
        tc_rows = tc_results.get("items") or tc_results.get("results") or []
        if (
            tc_rows
            and manifest.get("baseline_id")
            and not str(tc_results.get("baseline_id") or "").strip()
        ):
            errors.append("tc-results.json with results must include baseline_id")
        if (
            str(tc_results.get("baseline_id") or "")
            and str(manifest.get("baseline_id") or "")
            and str(tc_results.get("baseline_id")) != str(manifest.get("baseline_id"))
        ):
            errors.append("tc-results.json baseline_id does not match manifest baseline_id; rerun TC")
        tc_status_by_id = {}
        for row in tc_results.get("items") or tc_results.get("results") or []:
            if not isinstance(row, dict):
                continue
            case_id = str(
                row.get("case_id") or row.get("tc_id") or row.get("id") or ""
            ).strip()
            if case_id:
                tc_status_by_id[case_id] = str(row.get("status") or "").strip()
        env_check = _read_optional_json(run_dir / "tc" / "env-check.json")
        if isinstance(env_check, dict) and env_check.get("can_validate_tc") is False:
            passed_cases = [
                case_id
                for case_id, status in tc_status_by_id.items()
                if status == "passed"
            ]
            if passed_cases:
                errors.append(
                    "tc-results.json contains passed cases while tc/env-check.json cannot validate deployments: "
                    + ", ".join(passed_cases[:10])
                )
        if tc_results.get("environment_verified") is False:
            passed_cases = [
                case_id
                for case_id, status in tc_status_by_id.items()
                if status == "passed"
            ]
            if passed_cases:
                errors.append(
                    "tc-results.json marks passed cases while environment_verified=false: "
                    + ", ".join(passed_cases[:10])
                )
        acceptance_data = artifacts["acceptance-points.json"]
        if isinstance(acceptance_data, dict):
            for item in acceptance_data.get("items") or []:
                if not isinstance(item, dict):
                    continue
                verification = item.get("verification") or {}
                if verification.get("status") != "passed":
                    continue
                for tc_id in verification.get("tc_ids") or []:
                    tc_status = tc_status_by_id.get(str(tc_id))
                    if tc_status is not None and tc_status != "passed":
                        errors.append(
                            f"AC {item.get('id')} verification=passed conflicts with TC {tc_id} status={tc_status}"
                        )
    if isinstance(artifacts["review-coverage.json"], dict):
        _validate_review_coverage(
            artifacts["review-coverage.json"], manifest, findings, errors, warnings
        )
    if isinstance(artifacts["coverage/coverage-summary.json"], dict):
        _validate_coverage_summary(
            artifacts["coverage/coverage-summary.json"],
            manifest,
            artifacts["change-set.json"],
            run_dir,
            errors,
            warnings,
        )
    _validate_findings(
        findings,
        manifest,
        artifacts["acceptance-points.json"],
        errors,
        warnings,
    )
    if isinstance(artifacts["report-model.json"], dict):
        _validate_report_model(
            artifacts["report-model.json"],
            manifest,
            run_dir,
            findings,
            artifacts["acceptance-points.json"],
            artifacts["review-coverage.json"],
            artifacts["coverage/coverage-summary.json"],
            artifacts["tc/tc-results.json"],
            artifacts["docs-index.json"],
            errors,
            warnings,
        )
    else:
        errors.append("report-model.json missing or invalid")
    result = {
        "ok": not errors,
        "errors": list(dict.fromkeys(errors)),
        "warnings": list(dict.fromkeys(warnings)),
        "run_id": manifest.get("run_id"),
        "findings": len(findings),
    }
    if persist:
        write_json(run_dir / "validation.json", result)
        manifest["validation"] = {
            "ok": result["ok"],
            "errors": result["errors"],
            "warnings": result["warnings"],
        }
        if result["ok"]:
            manifest["idempotency"] = {
                **(manifest.get("idempotency") or {}),
                "input_hash": (manifest.get("scope") or {}).get("input_hash", ""),
                "change_set_hash": manifest.get("change_set_hash", ""),
                "baseline_id": manifest.get("baseline_id", ""),
                "human_state_hash": human_state_hash(run_dir),
            }
        if manifest.get("status") != "published":
            manifest["status"] = "validated" if result["ok"] else "failed"
        save_run(run_dir, manifest)
    return result


def render_run(run_dir: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    model = build_model(run_dir, manifest)
    model_path = run_dir / "report-model.json"
    write_json(model_path, model)
    write_text(run_dir / "report.md", render_markdown(model, run_dir))
    write_text(run_dir / "report.html", render_html(model, run_dir))
    update_index(run_dir.parent)
    manifest["report_status"] = "rendered"
    manifest["baseline_id"] = model.get("baseline_id", "")
    manifest["change_set_hash"] = model.get("change_set_hash", "")
    save_run(run_dir, manifest)
    return {
        "ok": True,
        "run_id": manifest.get("run_id"),
        "conclusion": (model.get("decision") or {}).get("conclusion"),
        "rule_id": (model.get("decision") or {}).get("rule_id"),
        "report_md": str(run_dir / "report.md"),
        "report_html": str(run_dir / "report.html"),
        "report_model": str(model_path),
    }
