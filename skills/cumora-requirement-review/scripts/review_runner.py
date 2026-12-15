#!/usr/bin/env python3
"""Cumora requirement-review runner for spec v4."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

from review_common import (
    MINIMUM_CHECKS,
    REQUIRED_DOC_TYPES,
    ROLES,
    SCHEMA_VERSION,
    SEVERITY_ORDER,
    SPEC_VERSION,
    ReviewError,
    as_list,
    canonical_hash,
    compute_scope_input_hash,
    create_detached_worktree,
    doc_type_from_name,
    file_kind,
    git,
    git_bytes,
    git_object_sha,
    git_ok,
    human_state_hash,
    is_excluded_doc,
    load_config,
    load_run,
    logical_tree_sha,
    ls_remote_sha,
    manifest_requirements,
    normalized_requirements,
    normalize_requirements,
    now_iso,
    parse_front_matter,
    read_json,
    remove_worktree,
    requirement_key,
    requirement_regex,
    resolve_tc,
    run,
    save_run,
    sha256_file,
    strict_requirement_list,
    tool_info,
    compact_tools,
    upsert_tool_run,
    validate_schema,
    verify_remote_test_ref,
    which,
    write_json,
    write_text,
)
from review_coverage import cmd_coverage
from review_report import (
    acceptance_baseline_id,
    baseline_confirmation_errors,
    render_run,
    update_index,
    validate_run,
)


V4_REPOS = [
    "recircle-business-mobile",
    "recircle-platform-front",
    "recircle-platform",
    "recircle-workflow",
    "sekeuitest",
]
CASE_ID_PATTERN = re.compile(r"^(?=.*\d)(?!\d{4}-\d{2}-\d{2}$)[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)+$")
HEX40_PATTERN = re.compile(r"^[0-9a-f]{40}$")
ALLOWED_FINDING_KEYS = {
    "schema_version",
    "id",
    "fingerprint",
    "requirements",
    "scope",
    "layer",
    "severity",
    "verification",
    "lifecycle",
    "title",
    "root_cause_key",
    "ac_ids",
    "evidence",
    "impact",
    "recommendation",
    "owner",
    "owner_status",
    "confidence",
    "source_role",
    "source_roles",
    "source_finding_ids",
    "first_seen_run",
    "last_seen_run",
    "review",
}
ALLOWED_REVIEW_KEYS = {
    "status",
    "reviewer_kind",
    "reviewer",
    "reviewed_at",
    "rationale",
    "final_severity",
}
EVIDENCE_TYPES = {
    "code",
    "doc",
    "command",
    "screenshot",
    "page_text",
    "api_response",
    "coverage",
    "test",
}
FINDING_LAYERS = {"doc", "code", "chain", "module", "product", "test", "coverage"}
VERIFICATION_STATUSES = {"confirmed", "needs_confirmation", "not_verified"}
LIFECYCLE_STATES = {"active", "resolved", "accepted_risk", "dismissed"}
CHECK_META = {
    "AC-BASELINE": ("input", "Nova"),
    "DOC-SOURCE": ("doc", "Nova"),
    "CODE-CHANGE-SET": ("code", "Nova"),
    "CHAIN-CRITICAL": ("chain", "Atlas"),
    "SECURITY-CHANGED": ("code", "Atlas"),
    "TEST-DESIGN": ("test", "Nova"),
    "TC-CRITICAL": ("tc", "Nova"),
    "UT-COLLECT": ("coverage", "Atlas"),
    "P0P1-REVIEW": ("review", "Nova"),
}


def emit(data: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, (list, dict)):
                print(f"{key}: {json.dumps(value, ensure_ascii=False)}")
            else:
                print(f"{key}: {value}")
    else:
        print(data)


def _run_dir(value: str) -> Path:
    path = Path(value).expanduser().resolve()
    if not path.is_dir():
        raise ReviewError(f"run directory not found: {path}")
    return path


def _python_module_available(name: str) -> bool:
    try:
        __import__(name)
        return True
    except Exception:
        return False


def _repo_configs(config: dict[str, Any]) -> list[dict[str, Any]]:
    sekeuitest = config["sekeuitest"]
    result = [
        {
            "name": "sekeuitest",
            "kind": "docs",
            "path": sekeuitest["path"],
            "branch": sekeuitest.get("branch", "test"),
            "ut": False,
        }
    ]
    seen = {"sekeuitest"}
    for item in config.get("repos") or []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        name = str(item["name"])
        if name in seen:
            continue
        seen.add(name)
        row = dict(item)
        row["name"] = name
        row.setdefault("branch", "test")
        result.append(row)
    return result


def _snapshot_for(manifest: dict[str, Any], name: str) -> tuple[Path, str]:
    for item in manifest.get("repos") or []:
        if isinstance(item, dict) and item.get("name") == name:
            return Path(str(item.get("snapshot_path") or "")), str(item.get("snapshot_sha") or "")
    raise ReviewError(f"snapshot not found for repo: {name}")


def _snapshot_map(manifest: dict[str, Any]) -> dict[str, str]:
    return {
        str(item.get("name")): str(item.get("snapshot_sha") or "")
        for item in (manifest.get("repos") or [])
        if isinstance(item, dict) and item.get("name")
    }


def _compute_deployments(items: list[dict[str, Any]], snapshots: dict[str, str]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        repo = str(item.get("repo") or "").strip()
        component = str(item.get("component") or "").strip()
        if not repo and component:
            repo = component.split("/", 1)[0]
        repo = repo or component
        item["repo"] = repo
        item["component"] = component or repo
        actual = str(item.get("actual_commit") or "").strip().lower()
        snapshot = str(snapshots.get(repo) or "").strip().lower()
        verified_by = str(item.get("verified_by") or "").strip().lower()
        page_only = verified_by in {"page", "html", "ui", "页面", "page_text", "version_page"}
        match_basis = "none"
        matches = False
        if actual and snapshot and len(actual) >= 7 and (snapshot.startswith(actual) or actual == snapshot):
            matches = True
            match_basis = "actual_commit_match"
        elif (
            item.get("matches_snapshot") is True
            and not page_only
            and (verified_by or item.get("evidence_ref") or item.get("artifact_sha256"))
            and (item.get("evidence_ref") or item.get("artifact_sha256"))
        ):
            matches = True
            match_basis = "trusted_attestation"
        item["matches_snapshot"] = matches
        item["match_basis"] = match_basis
        if matches:
            item["stale_reason"] = ""
        elif not actual and not item.get("evidence_ref"):
            item["stale_reason"] = "缺少实际部署 commit 与可验证证据"
        elif page_only:
            item["stale_reason"] = "页面版本号不能作为部署版本依据"
        elif actual and snapshot and actual != snapshot:
            item["stale_reason"] = "实际部署 commit 与快照不一致"
        else:
            item["stale_reason"] = "无法证明部署产物来自本次快照"
        result.append(item)
    return result


def _tc_environment_from_config(config: dict[str, Any], snapshot: Path | None = None) -> dict[str, Any]:
    effective = dict(config)
    if snapshot is not None:
        sekeuitest_cfg = dict(config.get("sekeuitest") or {})
        sekeuitest_cfg["path"] = str(snapshot)
        effective["sekeuitest"] = sekeuitest_cfg
    tc = resolve_tc(effective)
    env_config_rel = ""
    configured_path = str(tc.get("env_config") or "")
    if configured_path:
        for root in (snapshot, Path(config["sekeuitest"]["path"])):
            if root is not None:
                try:
                    env_config_rel = Path(configured_path).resolve().relative_to(root.resolve()).as_posix()
                    break
                except ValueError:
                    continue
    return {
        "env": tc.get("env", ""),
        "env_config": env_config_rel,
        "tc_base_url": tc.get("base_url", ""),
        "mobile_base_url": tc.get("mobile_base_url", ""),
        "home_page": tc.get("home_page", ""),
        "mobile_home_page": tc.get("mobile_home_page", ""),
        "company_name": tc.get("company_name", ""),
        "env_seke": tc.get("env_seke", ""),
        "test_data_version": tc.get("test_data_version", ""),
        "account_refs": tc.get("account_refs", []),
        "account_config_present": bool(tc.get("account_config_present")),
        "write_allowed": bool(tc.get("write_allowed", False)),
        "raw_credentials_stored": False,
    }


def _docs_scope(root: Path, requirements: set[str]) -> tuple[str, str]:
    ends: set[str] = set()
    modules: set[str] = set()
    docs_root = root / "docs"
    if not docs_root.is_dir():
        return "unknown-end", "unknown-module"
    for path in sorted(docs_root.rglob("*.md")):
        rel = path.relative_to(docs_root)
        if is_excluded_doc(rel):
            continue
        try:
            data, _ = parse_front_matter(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        reqs, errors = strict_requirement_list(data.get("requirements"))
        if errors or not requirements.intersection(reqs):
            continue
        parts = rel.parts
        if len(parts) == 4 and parts[0] in {"web_ai", "mobile_ai"}:
            ends.add(parts[0])
            modules.add(parts[1])
    if len(ends) == 1:
        end = next(iter(ends))
    elif len(ends) > 1:
        end = "cross-end"
    else:
        end = "unknown-end"
    if len(modules) == 1:
        module = next(iter(modules))
    elif len(modules) > 1:
        module = "cross-module"
    else:
        module = "unknown-module"
    return end, module


def _refresh_input_hash(
    run_dir: Path,
    manifest: dict[str, Any],
    config: dict[str, Any],
    documents: list[dict[str, Any]] | None = None,
) -> str:
    value = compute_scope_input_hash(manifest, config, documents)
    manifest.setdefault("scope", {})["input_hash"] = value
    return value


def _ensure_review_coverage_skeleton(run_dir: Path, manifest: dict[str, Any]) -> None:
    path = run_dir / "review-coverage.json"
    if path.is_file():
        return
    zero_hash = "sha256:" + ("0" * 64)
    baseline_id = str(manifest.get("baseline_id") or zero_hash)
    change_set_hash = str(manifest.get("change_set_hash") or zero_hash)
    checks = []
    for check_id in MINIMUM_CHECKS:
        layer, owner = CHECK_META.get(check_id, ("input", "Nova"))
        checks.append(
            {
                "check_id": check_id,
                "layer": layer,
                "owner": owner,
                "required": True,
                "status": "not_checked",
                "evidence_refs": [],
                "finding_ids": [],
                "skip_reason": "尚未填写检查结果；执行后由负责人更新",
            }
        )
    data = {
        "schema_version": SCHEMA_VERSION,
        "run_id": manifest.get("run_id", ""),
        "baseline_id": baseline_id,
        "change_set_hash": change_set_hash,
        "checks": checks,
        "tool_runs": [
            {
                "tool": "ocr",
                "status": "skipped",
                "reason": "disabled_by_policy",
            }
        ],
    }
    write_json(path, data)


def _refresh_untouched_review_coverage(run_dir: Path, manifest: dict[str, Any]) -> None:
    path = run_dir / "review-coverage.json"
    if not path.is_file():
        return
    try:
        data = read_json(path)
    except ReviewError:
        return
    checks = data.get("checks") or []
    if not isinstance(checks, list) or not checks:
        return
    if not all(isinstance(item, dict) and item.get("status") == "not_checked" for item in checks):
        return
    if manifest.get("baseline_id"):
        data["baseline_id"] = manifest["baseline_id"]
    if manifest.get("change_set_hash"):
        data["change_set_hash"] = manifest["change_set_hash"]
    write_json(path, data)


def _active_run_for_key(config: dict[str, Any], req_key: str) -> str:
    sekeuitest = Path(config["sekeuitest"]["path"])
    report_root = sekeuitest / config["sekeuitest"].get("report_root", "docs/审查报告")
    if not report_root.is_dir():
        return ""
    # The temp run lives outside sekeuitest; inspect local temp roots for same key.
    temp_root = Path(config["temp_root"])
    if not temp_root.is_dir():
        return ""
    for candidate in sorted(temp_root.iterdir(), reverse=True):
        manifest_file = candidate / "run" / "run-manifest.json"
        if not manifest_file.is_file():
            continue
        try:
            data = read_json(manifest_file)
        except ReviewError:
            continue
        scope = data.get("scope") or {}
        if scope.get("requirement_key") == req_key and data.get("status") == "running":
            return str(data.get("run_id") or candidate.name)
    return ""


def _latest_runs_for_key(
    config: dict[str, Any],
    req_key: str,
) -> list[tuple[Path, dict[str, Any], bool]]:
    """Return same-requirement run candidates, newest first and deduplicated."""

    rows: dict[str, tuple[Path, dict[str, Any], bool]] = {}

    def consider(run_dir: Path, manifest: dict[str, Any], published: bool) -> None:
        scope = manifest.get("scope") or {}
        run_id = str(manifest.get("run_id") or run_dir.name)
        if not run_id or scope.get("requirement_key") != req_key:
            return
        existing = rows.get(run_id)
        if existing is None or (published and not existing[2]):
            rows[run_id] = (run_dir, manifest, published)

    temp_root = Path(config["temp_root"])
    if temp_root.is_dir():
        for candidate in sorted(temp_root.iterdir(), reverse=True):
            manifest_file = candidate / "run" / "run-manifest.json"
            if not manifest_file.is_file():
                continue
            try:
                data = read_json(manifest_file)
            except ReviewError:
                continue
            if isinstance(data, dict):
                consider(candidate / "run", data, False)

    seke = Path(config["sekeuitest"]["path"])
    report_root = seke / config["sekeuitest"].get("report_root", "docs/审查报告")
    if report_root.is_dir():
        for manifest_file in report_root.rglob("run-manifest.json"):
            try:
                data = read_json(manifest_file)
            except ReviewError:
                continue
            if isinstance(data, dict):
                consider(manifest_file.parent, data, True)

    return sorted(
        rows.values(),
        key=lambda row: (
            str(row[1].get("created_at") or ""),
            str(row[1].get("run_id") or row[0].name),
        ),
        reverse=True,
    )


def _find_reusable_run(
    config: dict[str, Any],
    *,
    requirements: list[str],
    req_key: str,
    end: str,
    module: str,
    repos_manifest: list[dict[str, Any]],
    deployments: list[dict[str, Any]],
    tc_env: dict[str, Any],
    agents: list[dict[str, Any]],
    tools: dict[str, Any],
) -> dict[str, Any] | None:
    """G-08: reuse only when verified inputs and human state are unchanged."""

    repo_logical = {
        str(item["name"]): str(item.get("logical_input_sha") or "")
        for item in repos_manifest
    }
    for run_dir, existing, published in _latest_runs_for_key(config, req_key):
        if existing.get("status") not in {"validated", "published"}:
            continue
        scope = existing.get("scope") or {}
        if scope.get("requirement_key") != req_key:
            continue
        if scope.get("end") != end or scope.get("module") != module:
            continue
        if manifest_requirements(existing) != requirements:
            continue
        existing_repo_logical = {
            str(item.get("name")): str(item.get("logical_input_sha") or "")
            for item in (existing.get("repos") or [])
            if isinstance(item, dict) and item.get("name")
        }
        if existing_repo_logical != repo_logical:
            continue
        existing_docs = existing.get("documents") or []
        docs_index_path = run_dir / "docs-index.json"
        if not docs_index_path.is_file():
            continue
        try:
            docs_index = read_json(docs_index_path)
        except ReviewError:
            continue
        if not isinstance(docs_index, dict):
            continue
        docs_status = str(docs_index.get("status") or "")
        if docs_status not in {"ok", "no_docs"} or existing.get("docs_status") != docs_status:
            continue
        if docs_status == "ok":
            indexed_docs = sorted(
                (str(item.get("path") or ""), str(item.get("sha256") or ""))
                for item in (docs_index.get("matched") or [])
                if isinstance(item, dict)
            )
            manifest_docs = sorted(
                (str(item.get("path") or ""), str(item.get("sha256") or ""))
                for item in existing_docs
                if isinstance(item, dict)
            )
            if not indexed_docs or indexed_docs != manifest_docs:
                continue
        elif existing_docs:
            continue
        preview = {
            "scope": {
                "requirements": requirements,
                "requirement_key": req_key,
                "end": end,
                "module": module,
            },
            "repos": repos_manifest,
            "documents": existing_docs,
            "deployments": deployments,
            "tc_environment": tc_env,
            "tools": tools,
            "agents": agents,
        }
        candidate_input_hash = compute_scope_input_hash(preview, config, existing_docs)
        if candidate_input_hash != str(scope.get("input_hash") or ""):
            continue
        change_set_hash = str(existing.get("change_set_hash") or "")
        change_set_path = run_dir / "change-set.json"
        if not change_set_hash or not change_set_path.is_file():
            continue
        try:
            if canonical_hash(read_json(change_set_path)) != change_set_hash:
                continue
        except ReviewError:
            continue
        acceptance_path = run_dir / "acceptance-points.json"
        if not acceptance_path.is_file():
            continue
        try:
            acceptance = read_json(acceptance_path)
        except ReviewError:
            continue
        if not isinstance(acceptance, dict):
            continue
        baseline_id = str(existing.get("baseline_id") or "")
        if not baseline_id or str(acceptance.get("baseline_id") or "") != baseline_id:
            continue
        stored_human_hash = str(
            ((existing.get("idempotency") or {}).get("human_state_hash") or "")
        )
        if not stored_human_hash or human_state_hash(run_dir) != stored_human_hash:
            continue
        return {
            "run_id": str(existing.get("run_id") or run_dir.name),
            "run_dir": run_dir,
            "manifest": existing,
            "published": published,
            "input_hash": candidate_input_hash,
            "change_set_hash": change_set_hash,
            "baseline_id": baseline_id,
            "human_state_hash": stored_human_hash,
        }
    return None


def cmd_doctor(args: argparse.Namespace) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    checks: dict[str, Any] = {}
    config = load_config(args.config)
    checks["config"] = config["_config_path"]
    checks["python"] = sys.version.split()[0]
    packages = {
        name: _python_module_available(name)
        for name in ("jsonschema", "yaml", "docx", "pypdf")
    }
    checks["python_packages"] = packages
    if not packages["jsonschema"]:
        errors.append("Python package 'jsonschema' is required for v4 validation")
    for name in ("yaml", "docx", "pypdf"):
        if not packages[name]:
            warnings.append(f"Python package '{name}' not available; related parsing falls back or degrades")

    tools = tool_info()
    checks["tools"] = tools
    if not tools.get("git", {}).get("path"):
        errors.append("git not found on PATH")
    for name in ("node", "pnpm", "java", "mvn"):
        if not tools.get(name, {}).get("path"):
            warnings.append(f"{name} not found on PATH; related UT collection may be unavailable")

    ocr_enabled = bool((config.get("code_review") or {}).get("ocr_enabled", False))
    ocr_available = bool(tools.get("ocr", {}).get("available"))
    checks["ocr_policy"] = {
        "enabled": ocr_enabled,
        "available": ocr_available,
        "status": "enabled" if ocr_enabled else "disabled_by_policy",
    }
    if ocr_enabled and not ocr_available:
        warnings.append("code_review.ocr_enabled=true but ocr is unavailable; Atlas must perform manual code review")
    if not tools.get("ego-browser", {}).get("available"):
        warnings.append("ego-browser not found; TC execution will be blocked/invalidated until configured")

    repo_configs = _repo_configs(config)
    checks["repos"] = []
    for repo_cfg in repo_configs:
        name = str(repo_cfg["name"])
        path = Path(repo_cfg["path"])
        branch = str(repo_cfg.get("branch") or "test")
        info: dict[str, Any] = {
            "name": name,
            "path": str(path),
            "branch": branch,
            "reachable": False,
        }
        if not (path / ".git").is_dir():
            errors.append(f"{name}: not a git repository: {path}")
            checks["repos"].append(info)
            continue
        remote = git(path, "remote", "get-url", "origin", check=False)
        if not remote:
            errors.append(f"{name}: git remote 'origin' not configured")
            checks["repos"].append(info)
            continue
        info["remote_url"] = remote
        try:
            remote_sha = ls_remote_sha(path, branch)
            info["reachable"] = True
            info["remote_sha"] = remote_sha
        except ReviewError as exc:
            errors.append(f"{name}: {exc}")
        local_head = git(path, "rev-parse", "HEAD", check=False)
        info["local_head"] = local_head
        info["cached_origin_branch"] = git(
            path, "rev-parse", f"refs/remotes/origin/{branch}", check=False
        )
        if name == "sekeuitest":
            current = git(path, "rev-parse", "--abbrev-ref", "HEAD", check=False)
            status = git(path, "status", "--porcelain", check=False)
            info["current_branch"] = current
            info["clean"] = not status
            if current != branch:
                warnings.append(
                    f"sekeuitest main worktree is on {current or 'unknown'}, expected {branch}; "
                    "review runs still use detached remote snapshots"
                )
            if status:
                warnings.append("sekeuitest main worktree has local changes; they are ignored by detached snapshots")
        checks["repos"].append(info)

    tc_env = _tc_environment_from_config(config)
    checks["tc"] = tc_env
    if not tc_env.get("tc_base_url") and not tc_env.get("mobile_base_url"):
        warnings.append("TC base URLs are empty; TC execution cannot be validated")
    if not tc_env.get("account_config_present"):
        warnings.append("TC account config not detected in sekeuitest config; login may block execution")
    deployments = _compute_deployments(
        (config.get("tc") or {}).get("deployments") or [],
        {
            str(item["name"]): str(item.get("remote_sha") or "")
            for item in checks["repos"]
        },
    )
    checks["deployments"] = deployments
    if not deployments:
        warnings.append(
            "tc.deployments is empty; TC results will be marked invalidated/unverified until deployment evidence is supplied"
        )
    elif any(not item.get("matches_snapshot") for item in deployments):
        warnings.append("one or more configured deployments do not match the remote snapshot SHA")

    return {"ok": not errors, "errors": errors, "warnings": warnings, "checks": checks}


def cmd_init_run(args: argparse.Namespace) -> dict[str, Any]:
    config = load_config(args.config)
    requirements = normalize_requirements(args.requirements)
    req_key = requirement_key(requirements)
    active = _active_run_for_key(config, req_key)
    if active:
        raise ReviewError(f"another run is already running for {req_key}: {active}")

    repo_configs = _repo_configs(config)
    repo_names = [str(item["name"]) for item in repo_configs]
    missing_default = [name for name in V4_REPOS if name not in repo_names]
    if missing_default:
        raise ReviewError("config is missing required repositories: " + ", ".join(missing_default))

    verified: list[dict[str, Any]] = []
    for repo_cfg in repo_configs:
        name = str(repo_cfg["name"])
        path = Path(repo_cfg["path"])
        branch = str(repo_cfg.get("branch") or "test")
        info = verify_remote_test_ref(path, branch)
        info.update(
            {
                "name": name,
                "kind": repo_cfg.get("kind", ""),
                "path": str(path),
                "branch": branch,
                "ref": f"refs/heads/{branch}",
            }
        )
        verified.append(info)

    sekeuitest_verified = next(item for item in verified if item["name"] == "sekeuitest")
    run_id = args.run_id or f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{sekeuitest_verified['snapshot_sha'][:7]}"
    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{7}", run_id):
        raise ReviewError(
            "run-id must look like YYYYMMDD-HHmmss-<7-char snapshot SHA>; "
            "use init-run without --run-id to generate it from the verified snapshot"
        )
    temp_root = Path(config["temp_root"]) / run_id
    if temp_root.exists():
        raise ReviewError(f"run worktree root already exists: {temp_root}")
    snapshots_root = temp_root / "repos"
    run_dir = temp_root / "run"
    snapshots_root.mkdir(parents=True, exist_ok=True)

    repos_manifest: list[dict[str, Any]] = []
    try:
        for item in verified:
            name = item["name"]
            snapshot = snapshots_root / name
            create_detached_worktree(Path(item["path"]), snapshot, item["snapshot_sha"])
            snapshot_head = git(snapshot, "rev-parse", "HEAD")
            if snapshot_head != item["snapshot_sha"]:
                raise ReviewError(f"snapshot SHA mismatch for {name}: {snapshot_head} != {item['snapshot_sha']}")
            dirty = git(snapshot, "status", "--porcelain", check=False)
            logical = (
                logical_tree_sha(
                    snapshot,
                    snapshot_head,
                    config["sekeuitest"].get("report_root", "docs/审查报告"),
                )
                if name == "sekeuitest"
                else snapshot_head
            )
            repos_manifest.append(
                {
                    "name": name,
                    "kind": item.get("kind", ""),
                    "path": item["path"],
                    "branch": item["branch"],
                    "ref": item["ref"],
                    "remote_url": item["remote_url"],
                    "local_ref_before": item["local_ref_before"],
                    "fetched_sha": item["fetched_sha"],
                    "ls_remote_sha": item["ls_remote_sha"],
                    "snapshot_sha": snapshot_head,
                    "logical_input_sha": logical,
                    "fetched_at": item["fetched_at"],
                    "snapshot_path": str(snapshot),
                    "clean": not dirty,
                }
            )
    except Exception:
        # Remove only worktrees created inside this run's temp root.
        for repo in repos_manifest:
            remove_worktree(Path(repo["path"]), Path(repo["snapshot_path"]))
        raise

    sekeuitest_snapshot = snapshots_root / "sekeuitest"
    end, module = _docs_scope(sekeuitest_snapshot, set(requirements))
    tc_env = _tc_environment_from_config(config, sekeuitest_snapshot)
    snapshots = {item["name"]: item["snapshot_sha"] for item in repos_manifest}
    deployments = _compute_deployments(
        (config.get("tc") or {}).get("deployments") or [],
        snapshots,
    )
    agents = []
    by_role = {
        str(item.get("role")): item
        for item in (config.get("agents") or [])
        if isinstance(item, dict) and item.get("role")
    }
    for role in ROLES:
        source = by_role.get(role, {})
        agents.append(
            {
                "role": role,
                "model": str(source.get("model") or ""),
                "prompt_version": "v4",
            }
        )
    tools_for_manifest = compact_tools(tool_info())
    reusable = _find_reusable_run(
        config,
        requirements=requirements,
        req_key=req_key,
        end=end,
        module=module,
        repos_manifest=repos_manifest,
        deployments=deployments,
        tc_env=tc_env,
        agents=agents,
        tools=tools_for_manifest,
    )
    if reusable:
        for repo in repos_manifest:
            remove_worktree(Path(repo["path"]), Path(repo["snapshot_path"]))
        if temp_root.exists():
            shutil.rmtree(temp_root, ignore_errors=True)
        reused_manifest = reusable["manifest"]
        return {
            "ok": True,
            "reused": True,
            "idempotent_reuse": True,
            "reuse_reason": "input_hash_change_set_baseline_and_human_state_unchanged",
            "run_id": reusable["run_id"],
            "run_dir": str(reusable["run_dir"]),
            "manifest": str(reusable["run_dir"] / "run-manifest.json"),
            "scope": reused_manifest.get("scope") or {},
            "input_hash": reusable["input_hash"],
            "change_set_hash": reusable["change_set_hash"],
            "baseline_id": reusable["baseline_id"],
        }

    for sub in (
        run_dir / "findings",
        run_dir / "coverage",
        run_dir / "tc" / "evidence",
        run_dir / "logs",
    ):
        sub.mkdir(parents=True, exist_ok=True)
    group_dir = (
        Path(config["sekeuitest"]["path"])
        / config["sekeuitest"].get("report_root", "docs/审查报告")
        / end
        / module
        / req_key
    )
    manifest: dict[str, Any] = {
        "run_id": run_id,
        "schema_version": SCHEMA_VERSION,
        "spec_version": SPEC_VERSION,
        "status": "running",
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "scope": {
            "requirements": requirements,
            "requirement_key": req_key,
            "end": end,
            "module": module,
            "input_hash": "",
        },
        "trigger": {
            "channel": args.channel or "cumora",
            "triggered_by": args.triggered_by or "",
            "message_id": args.message_id or "",
            "triggered_at": now_iso(),
        },
        "repos": repos_manifest,
        "documents": [],
        "deployments": deployments,
        "tc_environment": tc_env,
        "code_review_policy": {
            "ocr_enabled": bool((config.get("code_review") or {}).get("ocr_enabled", False)),
            "ocr_status": "enabled" if (config.get("code_review") or {}).get("ocr_enabled") else "disabled_by_policy",
        },
        "tools": tools_for_manifest,
        "agents": agents,
        "owners": config.get("owners") or [],
        "environment": {
            "tc": tc_env,
            "code_review": {
                "ocr_enabled": bool((config.get("code_review") or {}).get("ocr_enabled", False))
            },
        },
        "paths": {
            "run_dir": str(run_dir),
            "temp_root": str(temp_root),
            "group_dir": str(group_dir),
            "publish_worktree": str(temp_root / "publish" / "sekeuitest"),
        },
    }
    _refresh_input_hash(run_dir, manifest, config, [])
    write_json(run_dir / "run-manifest.json", manifest)
    _ensure_review_coverage_skeleton(run_dir, manifest)
    write_json(
        run_dir / "scan.json",
        {
            "status": "pending",
            "generated_at": now_iso(),
            "requirements": requirements,
            "repos": [],
            "summary": {},
        },
    )
    write_json(
        run_dir / "docs-index.json",
        {
            "status": "pending",
            "generated_at": now_iso(),
            "requirements": requirements,
            "matched": [],
            "orphans": [],
            "summary": {},
        },
    )
    acceptance = {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "requirements": requirements,
        "baseline_version": 1,
        "baseline_id": "sha256:" + ("0" * 64),
        "status": "pending_confirmation",
        "items": [],
        "coverage_gaps": [],
    }
    acceptance["baseline_id"] = acceptance_baseline_id(acceptance)
    write_json(run_dir / "acceptance-points.json", acceptance)
    for role in ROLES:
        write_json(run_dir / "findings" / f"{role.lower()}.json", [])
    write_json(
        run_dir / "tc" / "tc-results.json",
        {
            "schema_version": SCHEMA_VERSION,
            "run_id": run_id,
            "baseline_id": acceptance["baseline_id"],
            "environment_verified": False,
            "generated_at": now_iso(),
            "items": [],
        },
    )
    write_text(
        run_dir / "logs" / "README.md",
        "\n".join(
            [
                f"# Review run {run_id}",
                "",
                f"- requirement_key: {req_key}",
                f"- scope: {end} / {module}",
                f"- created_at: {manifest['created_at']}",
                "- 只读快照与运行目录位于 temp_root；发布由独立 publish worktree 完成。",
                "- 原始凭据不写入运行目录；证据需脱敏。",
                "",
            ]
        ),
    )
    return {
        "ok": True,
        "reused": False,
        "idempotent_reuse": False,
        "run_id": run_id,
        "run_dir": str(run_dir),
        "manifest": str(run_dir / "run-manifest.json"),
        "scope": manifest["scope"],
        "repos": [
            {
                "name": item["name"],
                "snapshot_sha": item["snapshot_sha"],
                "logical_input_sha": item["logical_input_sha"],
            }
            for item in repos_manifest
        ],
        "deployments": [
            {
                "component": item.get("component"),
                "repo": item.get("repo"),
                "matches_snapshot": item.get("matches_snapshot"),
                "stale_reason": item.get("stale_reason"),
            }
            for item in deployments
        ],
    }


def _extract_docx(path: Path) -> str:
    try:
        from docx import Document  # type: ignore
        from docx.table import Table  # type: ignore
        from docx.text.paragraph import Paragraph  # type: ignore
    except Exception as exc:
        raise ReviewError(f"python-docx is required for DOCX extraction: {exc}") from exc
    document = Document(str(path))
    chunks: list[str] = []
    body = document.element.body
    for child in body.iterchildren():
        tag = str(child.tag)
        if tag.endswith("}p"):
            paragraph = Paragraph(child, document)
            text = paragraph.text.strip()
            if text:
                style_name = str(getattr(getattr(paragraph, "style", None), "name", "") or "")
                heading = re.match(r"^(?:Heading|标题)\s*([1-6])$", style_name.strip(), re.I)
                if heading:
                    text = "#" * int(heading.group(1)) + " " + text
                chunks.append(text)
        elif tag.endswith("}tbl"):
            table = Table(child, document)
            for row in table.rows:
                cells = [cell.text.replace("\n", " / ").strip() for cell in row.cells]
                if any(cells):
                    chunks.append(" | ".join(cells))
    return "\n".join(chunks)


def _extract_pdf(path: Path) -> tuple[str, str]:
    text = ""
    errors: list[str] = []
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(str(path))
        parts = [page.extract_text() or "" for page in reader.pages]
        text = "\n".join(parts).strip()
    except Exception as exc:
        errors.append(f"pypdf: {exc}")
    if not text:
        try:
            import fitz  # type: ignore

            document = fitz.open(str(path))
            parts = [page.get_text() or "" for page in document]
            text = "\n".join(parts).strip()
        except Exception as exc:
            errors.append(f"fitz: {exc}")
    if text:
        return text, "ok"
    if errors:
        return "", "parse_failed: " + "; ".join(errors)
    return "", "no_text_or_scanned"


def _extract_source_text(snapshot: Path, rel_path: str) -> tuple[str, str]:
    path = (snapshot / rel_path).resolve()
    root = snapshot.resolve()
    if root not in path.parents and path != root:
        raise ReviewError(f"source path escapes snapshot: {rel_path}")
    if not path.is_file():
        return "", "missing"
    suffix = path.suffix.lower()
    if suffix == ".docx":
        try:
            return _extract_docx(path), "ok"
        except ReviewError as exc:
            return "", f"parse_failed: {exc}"
    if suffix == ".pdf":
        return _extract_pdf(path)
    if suffix in {".md", ".txt", ".rst", ".csv"}:
        try:
            return path.read_text(encoding="utf-8"), "ok"
        except UnicodeDecodeError:
            return path.read_text(encoding="utf-8-sig", errors="replace"), "ok"
    return "", "unsupported_format"


def cmd_source_text(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = _run_dir(args.run)
    manifest = load_run(run_dir)
    snapshot, _ = _snapshot_for(manifest, "sekeuitest")
    targets: list[str] = []
    if getattr(args, "path", None):
        targets = [str(item).replace("\\", "/") for item in args.path]
    elif (run_dir / "docs-index.json").is_file():
        docs = read_json(run_dir / "docs-index.json")
        for item in docs.get("source_inventory") or []:
            if isinstance(item, dict) and item.get("path"):
                targets.append(str(item["path"]))
        if not targets:
            for item in docs.get("matched") or []:
                if isinstance(item, dict):
                    targets.extend(str(src) for src in item.get("source") or [])
    if not targets:
        source_dir = snapshot / "docs" / "源需求"
        if source_dir.is_dir():
            targets = [
                path.relative_to(snapshot).as_posix()
                for path in sorted(source_dir.rglob("*"))
                if path.is_file() and path.name != ".gitkeep"
            ]
    targets = sorted(set(targets))
    output_dir = run_dir / "logs" / "source-text"
    output_dir.mkdir(parents=True, exist_ok=True)
    records = []
    combined: list[str] = []
    for index, rel_path in enumerate(targets, start=1):
        text, status = _extract_source_text(snapshot, rel_path)
        source_path = snapshot / rel_path
        digest = sha256_file(source_path) if source_path.is_file() else ""
        safe_name = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+", "_", Path(rel_path).stem)[:60]
        text_path = output_dir / f"{index:02d}-{safe_name}.txt"
        header = f"SOURCE: {rel_path}\nSHA256: {digest}\nSTATUS: {status}\n\n"
        write_text(text_path, header + text)
        combined.append(f"===== {rel_path} =====\n{header}{text}\n")
        records.append(
            {
                "source": rel_path,
                "status": status,
                "chars": len(text),
                "sha256": digest,
                "text_ref": text_path.relative_to(run_dir).as_posix(),
            }
        )
    index_data = {
        "schema_version": SCHEMA_VERSION,
        "run_id": manifest.get("run_id", ""),
        "generated_at": now_iso(),
        "items": records,
    }
    write_json(output_dir / "index.json", index_data)
    if getattr(args, "output", None):
        write_text(Path(args.output).expanduser().resolve(), "\n".join(combined))
    return {
        "ok": True,
        "run_id": manifest.get("run_id"),
        "source_text_index": str(output_dir / "index.json"),
        "items": records,
    }


def _parse_markdown_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if not stripped.startswith("|"):
        return []
    stripped = stripped.strip("|")
    return [cell.strip() for cell in stripped.split("|")]


def _is_table_separator(line: str) -> bool:
    cells = _parse_markdown_table_row(line)
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", cell.replace(" ", "")) for cell in cells)


def _requirements_from_text(text: str) -> list[str]:
    found = re.findall(r"#?(\d+)", text)
    return sorted({str(int(item)) for item in found}, key=int)


def _parse_case_requirements_block(lines: list[str], start: int, end: int) -> tuple[list[str], str]:
    requirements: list[str] = []
    priority = ""
    for line in lines[start:end]:
        match = re.match(r"^\s*requirements\s*:\s*(.+?)\s*$", line)
        if match and not requirements:
            raw_value = match.group(1)
            try:
                import yaml  # type: ignore

                parsed = yaml.safe_load(raw_value)
            except Exception:
                parsed = [item.strip(" '\"") for item in raw_value.strip("[]").split(",")]
            parsed_list, _errors = strict_requirement_list(parsed)
            requirements = parsed_list
        priority_match = re.match(r"^\s*priority\s*:\s*(P[0-3])\s*$", line, re.IGNORECASE)
        if priority_match and not priority:
            priority = priority_match.group(1).upper()
    return requirements, priority


def _parse_tc_cases(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    lines = text.splitlines()
    cases: dict[str, dict[str, Any]] = {}
    duplicate_ids: list[str] = []
    headings: list[tuple[int, int, str]] = []
    for index, line in enumerate(lines):
        match = re.match(r"^(#{2,6})\s+(.+?)\s*$", line)
        if match:
            headings.append((index, len(match.group(1)), match.group(2)))

    for offset, (line_index, _level, title) in enumerate(headings):
        id_match = re.match(
            r"^(?:[0-9]+[.)、]\s*)?([A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)+)(?=\s|$|[：:—-])",
            title.strip(),
        )
        if not id_match or not CASE_ID_PATTERN.match(id_match.group(1)):
            continue
        end_index = headings[offset + 1][0] if offset + 1 < len(headings) else len(lines)
        reqs, priority = _parse_case_requirements_block(lines, line_index + 1, end_index)
        if not reqs and not priority:
            continue
        case_id = id_match.group(1)
        if case_id in cases:
            duplicate_ids.append(case_id)
            continue
        cases[case_id] = {
            "case_id": case_id,
            "title": title[len(id_match.group(0)) :].strip(" -—:："),
            "requirements": reqs,
            "priority": priority,
        }

    table_lines: list[str] = []
    for index in range(len(lines) - 1):
        if lines[index].strip().startswith("|") and _is_table_separator(lines[index + 1]):
            table_lines = []
            cursor = index
            while cursor < len(lines) and lines[cursor].strip().startswith("|"):
                table_lines.append(lines[cursor])
                cursor += 1
            if len(table_lines) < 3:
                continue
            headers = _parse_markdown_table_row(table_lines[0])
            id_col = -1
            req_col = -1
            priority_col = -1
            title_col = -1
            for col, header in enumerate(headers):
                normalized = header.strip().lower()
                if id_col < 0 and (
                    "用例id" in normalized
                    or "用例编号" in normalized
                    or normalized in {"编号", "id"}
                ):
                    id_col = col
                if req_col < 0 and ("需求" in normalized or "requirement" in normalized):
                    req_col = col
                if priority_col < 0 and "优先级" in normalized:
                    priority_col = col
                if title_col < 0 and any(
                    token in normalized for token in ("场景", "验证点", "用例名称", "标题")
                ):
                    title_col = col
            if id_col >= 0:
                for row_line in table_lines[2:]:
                    cells = _parse_markdown_table_row(row_line)
                    if id_col >= len(cells):
                        continue
                    case_id = cells[id_col].strip().strip("`")
                    if not CASE_ID_PATTERN.match(case_id):
                        continue
                    reqs = (
                        _requirements_from_text(cells[req_col])
                        if 0 <= req_col < len(cells)
                        else []
                    )
                    priority = ""
                    if 0 <= priority_col < len(cells):
                        priority_match = re.search(r"P[0-3]", cells[priority_col], re.IGNORECASE)
                        if priority_match:
                            priority = priority_match.group(0).upper()
                    title = cells[title_col] if 0 <= title_col < len(cells) else ""
                    if case_id in cases:
                        if not cases[case_id].get("requirements") and reqs:
                            cases[case_id]["requirements"] = reqs
                        if not cases[case_id].get("priority") and priority:
                            cases[case_id]["priority"] = priority
                        continue
                    cases[case_id] = {
                        "case_id": case_id,
                        "title": title,
                        "requirements": reqs,
                        "priority": priority,
                    }
    return list(cases.values()), duplicate_ids


def _strict_front_matter_string_list(
    value: Any,
    field: str,
    errors: list[str],
    *,
    required: bool,
) -> list[str]:
    if value is None:
        if required:
            errors.append(f"{field} is required and must be a string array")
        return []
    if not isinstance(value, list):
        errors.append(f"{field} must be a string array")
        return []
    result: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            errors.append(f"{field}[{index}] must be a non-empty string")
            continue
        text = item.strip().replace("\\", "/")
        if field == "source" and (
            text.startswith("/")
            or re.match(r"^[A-Za-z]:/", text)
            or ".." in Path(text).parts
        ):
            errors.append(f"{field}[{index}] must be a relative path inside the repository")
            continue
        result.append(text)
    return result


def cmd_index_docs(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = _run_dir(args.run)
    manifest = load_run(run_dir)
    config = load_config(args.config)
    requirements = set(manifest_requirements(manifest))
    snapshot, snapshot_sha = _snapshot_for(manifest, "sekeuitest")
    docs_root = snapshot / "docs"
    if not docs_root.is_dir():
        raise ReviewError(f"docs directory not found in sekeuitest snapshot: {docs_root}")

    documents: list[dict[str, Any]] = []
    orphans: list[dict[str, Any]] = []
    nonconforming: list[dict[str, Any]] = []
    mismatch: list[dict[str, Any]] = []
    all_tc_cases: list[dict[str, Any]] = []
    unowned_cases: list[dict[str, Any]] = []
    duplicate_case_ids: list[dict[str, Any]] = []

    for path in sorted(docs_root.rglob("*.md")):
        rel_docs = path.relative_to(docs_root)
        if is_excluded_doc(rel_docs):
            continue
        rel_repo = path.relative_to(snapshot).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        data, _body = parse_front_matter(text)
        reqs, req_errors = strict_requirement_list(data.get("requirements"))
        front_matter_errors: list[str] = []
        sources = _strict_front_matter_string_list(
            data.get("source"), "source", front_matter_errors, required=True
        )
        menu = _strict_front_matter_string_list(
            data.get("menu"), "menu", front_matter_errors, required=False
        )
        doc_type = doc_type_from_name(path.name)
        blob_sha = git_object_sha(snapshot, snapshot_sha, rel_repo)
        item: dict[str, Any] = {
            "path": rel_repo,
            "doc_type": doc_type,
            "requirements": reqs,
            "requirements_raw": data.get("requirements"),
            "requirement_errors": req_errors,
            "front_matter_errors": front_matter_errors,
            "source": sources,
            "module": str(data.get("module") or "").strip(),
            "menu": menu,
            "owner": str(data.get("owner") or "").strip(),
            "updated": str(data.get("updated") or "").strip(),
            "blob_sha": blob_sha,
            "sha256": sha256_file(path),
        }
        leading = []
        for segment in path.name.split("-"):
            if segment.isdigit():
                leading.append(str(int(segment)))
            else:
                break
        if leading and reqs and sorted(set(leading), key=int) != reqs:
            mismatch.append({"path": rel_repo, "filename_requirements": leading, "front_matter": reqs})
            item["filename_requirement_mismatch"] = True
        parts = rel_docs.parts[:-1]
        if len(parts) != 3 or parts[0] not in {"web_ai", "mobile_ai"}:
            nonconforming.append({"path": rel_repo, "depth": len(parts), "parts": list(parts)})
        placeholders = bool(reqs) and all(value in {"0000", "0001"} for value in reqs)
        invalid_orphan = bool(req_errors) or not reqs or placeholders
        if invalid_orphan:
            orphans.append(item)
            continue
        if doc_type == "阶段四-测试用例文档":
            cases, duplicate_ids = _parse_tc_cases(text)
            if duplicate_ids:
                duplicate_case_ids.append({"path": rel_repo, "case_ids": sorted(set(duplicate_ids))})
            shared_document = len(reqs) > 1
            for case in cases:
                case["document"] = rel_repo
                if len(reqs) == 1 and not case["requirements"]:
                    case["requirements"] = list(reqs)
                if not case["requirements"]:
                    case["belongs_unknown"] = shared_document
                    if requirements.intersection(reqs):
                        unowned_cases.append(case)
                else:
                    case["belongs_unknown"] = False
                if set(case["requirements"]).intersection(requirements):
                    all_tc_cases.append(case)
            item["tc_cases"] = cases
        documents.append(item)

    matched = [
        item
        for item in documents
        if requirements.intersection(item.get("requirements") or [])
    ]
    for item in matched:
        checks = []
        for source in item.get("source") or []:
            source_path = snapshot / str(source)
            exists = source_path.is_file()
            checks.append(
                {
                    "path": source,
                    "exists": exists,
                    "sha256": sha256_file(source_path) if exists else "",
                    "blob_sha": git_object_sha(snapshot, snapshot_sha, str(source)) if exists else "",
                }
            )
        item["source_checks"] = checks
        item["source_sha256"] = next((entry["sha256"] for entry in checks if entry.get("sha256")), "")

    source_dir = docs_root / "源需求"
    source_inventory = []
    if source_dir.is_dir():
        for path in sorted(source_dir.rglob("*")):
            if path.is_file() and path.name != ".gitkeep":
                rel_repo = path.relative_to(snapshot).as_posix()
                source_inventory.append(
                    {
                        "path": rel_repo,
                        "sha256": sha256_file(path),
                        "blob_sha": git_object_sha(snapshot, snapshot_sha, rel_repo),
                    }
                )

    duplicate_groups = []
    for requirement in sorted(requirements, key=int):
        by_type: dict[str, list[str]] = {}
        for item in matched:
            if requirement in (item.get("requirements") or []):
                by_type.setdefault(item["doc_type"], []).append(item["path"])
        for doc_type, paths in by_type.items():
            if len(paths) > 1:
                duplicate_groups.append(
                    {"requirement": requirement, "doc_type": doc_type, "paths": sorted(paths)}
                )
    missing_types: dict[str, list[str]] = {}
    for requirement in sorted(requirements, key=int):
        present = {
            item["doc_type"]
            for item in matched
            if requirement in (item.get("requirements") or [])
        }
        missing_types[requirement] = [
            doc_type for doc_type in REQUIRED_DOC_TYPES if doc_type not in present
        ]
    duplicate_cases = []
    seen_case_docs: dict[str, list[str]] = {}
    for case in all_tc_cases:
        seen_case_docs.setdefault(case["case_id"], []).append(case["document"])
    for case_id, docs in sorted(seen_case_docs.items()):
        if len(set(docs)) > 1:
            duplicate_cases.append(
                {"case_id": case_id, "documents": sorted(set(docs))}
            )

    end, module = _docs_scope(snapshot, requirements)
    manifest.setdefault("scope", {})["end"] = end
    manifest["scope"]["module"] = module
    manifest_documents = []
    for item in matched:
        manifest_documents.append(
            {
                "path": item["path"],
                "doc_type": item["doc_type"],
                "blob_sha": item["blob_sha"],
                "sha256": item["sha256"],
                "requirements": item["requirements"],
                "source": item["source"],
                "source_sha256": item.get("source_sha256", ""),
                "source_checks": item.get("source_checks", []),
                "owner": item.get("owner", ""),
            }
        )
    manifest["documents"] = manifest_documents
    manifest["docs_status"] = "ok" if matched else "no_docs"
    manifest["paths"]["group_dir"] = str(
        Path(config["sekeuitest"]["path"])
        / config["sekeuitest"].get("report_root", "docs/审查报告")
        / end
        / module
        / manifest["scope"]["requirement_key"]
    )
    input_hash = _refresh_input_hash(run_dir, manifest, config, manifest_documents)
    summary = {
        "total_markdown": len(documents) + len(orphans),
        "documents_with_requirements": len(documents),
        "matched_documents": len(matched),
        "orphans": len(orphans),
        "nonconforming_paths": len(nonconforming),
        "filename_requirement_mismatches": len(mismatch),
        "front_matter_error_documents": sum(
            1 for item in documents if item.get("front_matter_errors")
        ),
        "duplicate_groups": len(duplicate_groups),
        "source_files": len(source_inventory),
        "missing_required_types": missing_types,
        "tc_cases_in_scope": len(all_tc_cases),
        "unowned_cases": len(unowned_cases),
        "duplicate_case_ids": len(duplicate_cases),
    }
    data = {
        "schema_version": SCHEMA_VERSION,
        "status": "ok" if matched else "no_docs",
        "generated_at": now_iso(),
        "input_hash": input_hash,
        "requirements": manifest_requirements(manifest),
        "matched": matched,
        "orphans": orphans,
        "nonconforming": nonconforming,
        "filename_requirement_mismatches": mismatch,
        "front_matter_errors": [
            {"path": item["path"], "errors": item["front_matter_errors"]}
            for item in documents
            if item.get("front_matter_errors")
        ],
        "duplicates": duplicate_groups,
        "source_inventory": source_inventory,
        "tc_cases": all_tc_cases,
        "unowned_cases": unowned_cases,
        "duplicate_case_ids": duplicate_cases + duplicate_case_ids,
        "summary": summary,
    }
    write_json(run_dir / "docs-index.json", data)
    save_run(run_dir, manifest)
    return {
        "ok": True,
        "run_id": manifest.get("run_id"),
        "docs_index": str(run_dir / "docs-index.json"),
        "scope": manifest["scope"],
        "summary": summary,
    }


def _parse_git_log(text: str) -> list[dict[str, Any]]:
    rows = []
    for line in text.splitlines():
        parts = line.split("\x1f")
        if len(parts) < 4 or not parts[0].strip():
            continue
        rows.append(
            {
                "sha": parts[0].strip(),
                "author": parts[1].strip(),
                "timestamp": int(parts[2]) if parts[2].strip().isdigit() else 0,
                "subject": parts[3].strip(),
            }
        )
    return rows


def _commit_files(snapshot: Path, commit_sha: str, merge: bool = False) -> list[str]:
    if merge:
        output = git(
            snapshot,
            "show",
            "--cc",
            "--name-only",
            "--format=",
            commit_sha,
            check=False,
        )
    else:
        output = git(
            snapshot,
            "diff-tree",
            "--no-commit-id",
            "--name-only",
            "-r",
            commit_sha,
            check=False,
        )
    return sorted(
        {
            line.strip().replace("\\", "/")
            for line in output.splitlines()
            if line.strip()
        }
    )


def _parse_repo_shas(values: Iterable[str] | None, repo: str) -> set[str]:
    result: set[str] = set()
    for raw in values or []:
        token = str(raw).strip()
        if not token:
            continue
        if ":" in token:
            owner, sha = token.split(":", 1)
            if owner == repo:
                result.add(sha)
        else:
            result.add(token)
    return result


def cmd_scan(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = _run_dir(args.run)
    manifest = load_run(run_dir)
    config = load_config(getattr(args, "config", None))
    requirements = manifest_requirements(manifest)
    req_set = set(requirements)
    snapshots = _snapshot_map(manifest)
    repos_manifest = manifest.get("repos") or []
    scan_repos: list[dict[str, Any]] = []
    change_commits: list[dict[str, Any]] = []
    file_map: dict[tuple[str, str], dict[str, Any]] = {}
    repo_included_files: dict[str, set[str]] = {}
    repo_baselines: dict[str, str] = {}
    confirmed_suspected_log: list[dict[str, Any]] = []
    confirmed_grep_log: list[dict[str, Any]] = []
    confirmed_merge_log: list[dict[str, Any]] = []
    errors: list[str] = []

    for repo in repos_manifest:
        name = str(repo.get("name") or "")
        snapshot = Path(str(repo.get("snapshot_path") or ""))
        snapshot_sha = str(repo.get("snapshot_sha") or "")
        repo_info: dict[str, Any] = {
            "name": name,
            "snapshot_sha": snapshot_sha,
            "remote_verified": bool(
                snapshot_sha
                and snapshot_sha == repo.get("fetched_sha")
                and snapshot_sha == repo.get("ls_remote_sha")
            ),
            "business_commits": [],
            "merge_commits": [],
            "suspicious_commits": [],
            "suspected_fix_candidates": [],
            "included_files": [],
            "excluded_files": [],
            "status": "pending",
            "errors": [],
        }
        if not snapshot.is_dir() or not snapshot_sha:
            repo_info["status"] = "snapshot_unverified"
            repo_info["errors"].append("snapshot missing or SHA not recorded")
            errors.append(f"{name}: snapshot missing")
            scan_repos.append(repo_info)
            continue

        by_hash: dict[str, dict[str, Any]] = {}
        merge_by_hash: dict[str, dict[str, Any]] = {}
        for requirement in requirements:
            pattern = requirement_regex(requirement)
            log = git(
                snapshot,
                "log",
                "--no-merges",
                "--extended-regexp",
                f"--grep={pattern}",
                "--format=%H%x1f%an%x1f%ct%x1f%s",
                check=False,
            )
            for row in _parse_git_log(log):
                by_hash[row["sha"]] = row
            merges = git(
                snapshot,
                "log",
                "--merges",
                "--extended-regexp",
                f"--grep={pattern}",
                "--format=%H%x1f%an%x1f%ct%x1f%s",
                check=False,
            )
            for row in _parse_git_log(merges):
                merge_by_hash[row["sha"]] = row

        confirmed_grep = _parse_repo_shas(getattr(args, "confirmed_grep", None), name)
        confirmed_suspected = _parse_repo_shas(getattr(args, "confirmed_suspected", None), name)
        confirmed_merge = _parse_repo_shas(getattr(args, "confirmed_merge", None), name)
        confirmed_grep_log.extend(
            {"repo": name, "sha": sha, "confirmed_at": now_iso()} for sha in sorted(confirmed_grep)
        )
        confirmed_suspected_log.extend(
            {"repo": name, "sha": sha, "confirmed_at": now_iso()}
            for sha in sorted(confirmed_suspected)
        )
        confirmed_merge_log.extend(
            {"repo": name, "sha": sha, "confirmed_at": now_iso()}
            for sha in sorted(confirmed_merge)
        )

        direct_commits: list[dict[str, Any]] = []
        suspicious_commits: list[dict[str, Any]] = []
        for row in sorted(by_hash.values(), key=lambda item: (item["timestamp"], item["sha"])):
            subject_matches = any(
                re.search(requirement_regex(req), row["subject"]) for req in requirements
            )
            if not subject_matches and row["sha"] not in confirmed_grep:
                row["reason"] = "requirement number appears only in commit body"
                suspicious_commits.append(row)
                continue
            files = _commit_files(snapshot, row["sha"], merge=False)
            if not files:
                continue
            parent = git(snapshot, "rev-parse", f"{row['sha']}^", check=False)
            direct_commits.append(
                {
                    "sha": row["sha"],
                    "source": "grep",
                    "repo": name,
                    "files": files,
                    "parent": parent,
                    "author": row["author"],
                    "subject": row["subject"],
                }
            )

        for sha in sorted(confirmed_grep):
            ok, _ = git_ok(snapshot, "cat-file", "-e", f"{sha}^{{commit}}")
            if not ok:
                repo_info["errors"].append(f"confirmed grep commit not found: {sha}")
                continue
            if any(item["sha"] == sha for item in direct_commits):
                continue
            files = _commit_files(snapshot, sha, merge=False)
            if not files:
                continue
            for row in suspicious_commits:
                if row["sha"] == sha:
                    row["confirmed"] = True
            direct_commits.append(
                {
                    "sha": sha,
                    "source": "grep",
                    "repo": name,
                    "files": files,
                    "parent": git(snapshot, "rev-parse", f"{sha}^", check=False),
                    "confirmed_by": str(getattr(args, "confirmed_by", "") or "trigger"),
                    "confirmed_at": now_iso(),
                }
            )

        for sha in sorted(confirmed_suspected):
            ok, _ = git_ok(snapshot, "cat-file", "-e", f"{sha}^{{commit}}")
            if not ok:
                repo_info["errors"].append(f"confirmed suspected commit not found: {sha}")
                continue
            if any(item["sha"] == sha for item in direct_commits):
                continue
            files = _commit_files(snapshot, sha, merge=False)
            if not files:
                continue
            direct_commits.append(
                {
                    "sha": sha,
                    "source": "confirmed_suspected_fix",
                    "repo": name,
                    "files": files,
                    "parent": git(snapshot, "rev-parse", f"{sha}^", check=False),
                    "confirmed_by": str(getattr(args, "confirmed_by", "") or "trigger"),
                    "confirmed_at": now_iso(),
                }
            )

        merge_commits_all: list[dict[str, Any]] = []
        merge_with_conflicts: list[dict[str, Any]] = []
        direct_files = {path for item in direct_commits for path in item["files"]}
        for row in sorted(merge_by_hash.values(), key=lambda item: (item["timestamp"], item["sha"])):
            files = _commit_files(snapshot, row["sha"], merge=True)
            confirmed = row["sha"] in confirmed_merge
            included_files = files if confirmed else [path for path in files if path in direct_files]
            excluded_files = [path for path in files if path not in included_files]
            entry = {
                "sha": row["sha"],
                "author": row["author"],
                "subject": row["subject"],
                "conflict_resolution_files": files,
                "included_conflict_files": included_files,
                "excluded_unconfirmed_files": excluded_files,
                "requires_relevance_confirmation": bool(excluded_files),
            }
            merge_commits_all.append(entry)
            if included_files:
                merge_entry = {
                    "sha": row["sha"],
                    "source": "merge_conflict_resolution",
                    "repo": name,
                    "files": included_files,
                    "author": row["author"],
                    "subject": row["subject"],
                }
                if confirmed:
                    merge_entry["confirmed_by"] = str(
                        getattr(args, "confirmed_by", "") or "trigger"
                    )
                    merge_entry["confirmed_at"] = now_iso()
                merge_with_conflicts.append(
                    merge_entry
                )

        decoys = sorted(
            [*direct_commits, *merge_with_conflicts],
            key=lambda item: (
                int(git(snapshot, "show", "-s", "--format=%ct", item["sha"], check=False) or 0),
                item["sha"],
            ),
        )
        baseline_parent = ""
        if decoys:
            earliest = decoys[0]
            baseline_parent = git(snapshot, "rev-parse", f"{earliest['sha']}^", check=False)
            repo_baselines[name] = baseline_parent

        # Suspected fix candidates: later commits touching already included files.
        included_now = {
            path for item in direct_commits for path in item["files"]
        } | {
            path for item in merge_with_conflicts for path in item["files"]
        }
        candidates: list[dict[str, Any]] = []
        if decoys and included_now:
            earliest_ts = min(
                int(git(snapshot, "show", "-s", "--format=%ct", item["sha"], check=False) or 0)
                for item in decoys
            )
            all_log = git(
                snapshot,
                "log",
                "--no-merges",
                "--format=%H%x1f%an%x1f%ct%x1f%s",
                check=False,
            )
            for row in _parse_git_log(all_log):
                if row["timestamp"] <= earliest_ts:
                    continue
                if row["sha"] in by_hash or any(row["sha"] == item["sha"] for item in direct_commits):
                    continue
                if any(re.search(requirement_regex(req), row["subject"]) for req in requirements):
                    continue
                touched = set(_commit_files(snapshot, row["sha"], merge=False))
                overlap = sorted(touched & included_now)
                if overlap:
                    candidates.append(
                        {
                            "sha": row["sha"],
                            "author": row["author"],
                            "timestamp": row["timestamp"],
                            "subject": row["subject"],
                            "overlap": overlap,
                        }
                    )
        candidates.sort(key=lambda item: (item["timestamp"], item["sha"]), reverse=True)

        included_commits = [*direct_commits, *merge_with_conflicts]
        for commit in included_commits:
            change_commits.append(commit)
            for path in commit["files"]:
                key = (name, path)
                row = file_map.setdefault(
                    key,
                    {
                        "repo": name,
                        "path": path,
                        "commits": [],
                        "reasons": [],
                    },
                )
                if commit["sha"] not in row["commits"]:
                    row["commits"].append(commit["sha"])
                row["reasons"].append(commit["source"])
                repo_included_files.setdefault(name, set()).add(path)

        repo_info.update(
            {
                "business_commits": direct_commits,
                "merge_commits": merge_commits_all,
                "suspicious_commits": suspicious_commits,
                "suspected_fix_candidates": candidates,
                "included_files": sorted(included_now),
                "status": "hit" if decoys else ("merge_only" if merge_commits_all else "not_found"),
            }
        )
        if repo_info["errors"]:
            errors.extend(f"{name}: {message}" for message in repo_info["errors"])
        scan_repos.append(repo_info)

    for token in getattr(args, "dependency", None) or []:
        repo_name, separator, raw_path = str(token).partition(":")
        if not separator or repo_name not in snapshots or not raw_path:
            raise ReviewError("--dependency must be <repo>:<path>")
        path = raw_path.replace("\\", "/")
        snapshot = Path(
            next(item["snapshot_path"] for item in repos_manifest if item["name"] == repo_name)
        )
        if not (snapshot / path).exists():
            raise ReviewError(f"dependency not found in snapshot: {repo_name}:{path}")
        key = (repo_name, path)
        row = file_map.setdefault(
            key, {"repo": repo_name, "path": path, "commits": [], "reasons": []}
        )
        row["reasons"].append("dependency")
        repo_included_files.setdefault(repo_name, set()).add(path)

    included_commits_total = [
        item
        for item in change_commits
        if item.get("files")
    ]
    if not included_commits_total:
        merge_count = sum(len(item["merge_commits"]) for item in scan_repos)
        summary = {
            "repos": len(scan_repos),
            "hit_repos": sum(1 for item in scan_repos if item["status"] == "hit"),
            "not_found_repos": sum(1 for item in scan_repos if item["status"] == "not_found"),
            "merge_only_repos": sum(1 for item in scan_repos if item["status"] == "merge_only"),
            "error_repos": sum(1 for item in scan_repos if item["status"] == "snapshot_unverified"),
            "business_commits": 0,
            "merge_commits": merge_count,
            "included_files": 0,
            "excluded_files": 0,
            "suspected_fix_candidates": sum(
                len(item["suspected_fix_candidates"]) for item in scan_repos
            ),
        }
        data = {
            "status": "merge_only" if merge_count else "not_found",
            "generated_at": now_iso(),
            "input_hash": manifest.get("scope", {}).get("input_hash", ""),
            "requirements": requirements,
            "repos": scan_repos,
            "confirmed_suspected_log": confirmed_suspected_log,
            "confirmed_grep_log": confirmed_grep_log,
            "confirmed_merge_log": confirmed_merge_log,
            "summary": summary,
            "errors": errors,
        }
        write_json(run_dir / "scan.json", data)
        manifest["scan_status"] = data["status"]
        save_run(run_dir, manifest)
        return {
            "ok": False,
            "status": data["status"],
            "run_id": manifest.get("run_id"),
            "scan": str(run_dir / "scan.json"),
            "summary": summary,
            "errors": errors or ["未在已核验的 test 快照中找到可纳入的需求提交"],
        }

    files_payload: list[dict[str, Any]] = []
    excluded_unrelated: list[dict[str, Any]] = []
    for (repo_name, path), row in sorted(file_map.items()):
        snapshot = Path(
            next(item["snapshot_path"] for item in repos_manifest if item["name"] == repo_name)
        )
        snapshot_sha = snapshots[repo_name]
        repo_kind = next(
            (item.get("kind", "") for item in repos_manifest if item["name"] == repo_name),
            "",
        )
        kind_value = file_kind(repo_kind, repo_name, path)
        exists = (snapshot / path).is_file()
        reverted = not exists
        baseline_parent = repo_baselines.get(repo_name, "")
        if exists and baseline_parent:
            diff = run(
                ["git", "-C", snapshot, "diff", "--quiet", baseline_parent, snapshot_sha, "--", path],
                check=False,
            )
            if diff.returncode == 0:
                reverted = True
        reasons = row["reasons"]
        if "direct_requirement_commit" in reasons or "grep" in reasons:
            inclusion_reason = "direct_requirement_commit"
        elif "confirmed_suspected_fix" in reasons:
            inclusion_reason = "confirmed_suspected_fix"
        elif "merge_conflict_resolution" in reasons:
            inclusion_reason = "merge_conflict_resolution"
        elif "dependency" in reasons:
            inclusion_reason = "dependency"
        else:
            inclusion_reason = "direct_requirement_commit"
        coverage_eligible = (
            kind_value == "production_source" and exists and not reverted
        )
        files_payload.append(
            {
                "repo": repo_name,
                "path": path,
                "kind": kind_value,
                "status": "included",
                "inclusion_reason": inclusion_reason,
                "commits": sorted(set(row["commits"])),
                "reverted": reverted,
                "coverage_eligible": coverage_eligible,
            }
        )

    for repo_name, baseline_parent in repo_baselines.items():
        if not baseline_parent:
            continue
        snapshot = Path(
            next(item["snapshot_path"] for item in repos_manifest if item["name"] == repo_name)
        )
        snapshot_sha = snapshots[repo_name]
        diff = git(
            snapshot,
            "diff",
            "--name-only",
            baseline_parent,
            snapshot_sha,
            "--",
            check=False,
        )
        included_set = repo_included_files.get(repo_name, set())
        for line in diff.splitlines():
            path = line.strip().replace("\\", "/")
            if path and path not in included_set:
                excluded_unrelated.append(
                    {"repo": repo_name, "path": path, "reason": "range_only"}
                )

    # Range context is explicitly informational and never used as scope.
    def _earliest_key(commit: dict[str, Any]) -> tuple[int, str]:
        repo_row = next(
            repo for repo in repos_manifest if repo.get("name") == commit.get("repo")
        )
        timestamp = git(
            Path(str(repo_row.get("snapshot_path") or "")),
            "show",
            "-s",
            "--format=%ct",
            str(commit.get("sha") or ""),
            check=False,
        )
        return (int(timestamp) if timestamp.isdigit() else 0, str(commit.get("sha") or ""))

    earliest_commit = min(included_commits_total, key=_earliest_key)
    earliest_repo_snapshot = Path(
        next(
            repo["snapshot_path"]
            for repo in repos_manifest
            if repo["name"] == earliest_commit["repo"]
        )
    )
    earliest_parent = git(
        earliest_repo_snapshot, "rev-parse", f"{earliest_commit['sha']}^", check=False
    )
    range_context = {
        "from": earliest_parent or earliest_commit["sha"],
        "to": snapshots[earliest_commit["repo"]],
        "used_as_scope": False,
    }
    change_set = {
        "schema_version": SCHEMA_VERSION,
        "requirements": requirements,
        "snapshot": {"run_id": manifest["run_id"], "repos": snapshots},
        "commits": change_commits,
        "files": files_payload,
        "excluded_unrelated": excluded_unrelated,
        "range_context": range_context,
    }
    schema_errors = validate_schema(change_set, "change-set.schema.json")
    if schema_errors:
        raise ReviewError("generated change-set.json is invalid: " + "; ".join(schema_errors))
    change_hash = canonical_hash(change_set)
    write_json(run_dir / "change-set.json", change_set)
    summary = {
        "repos": len(scan_repos),
        "hit_repos": sum(1 for item in scan_repos if item["status"] == "hit"),
        "not_found_repos": sum(1 for item in scan_repos if item["status"] == "not_found"),
        "merge_only_repos": sum(1 for item in scan_repos if item["status"] == "merge_only"),
        "error_repos": sum(1 for item in scan_repos if item["status"] == "snapshot_unverified"),
        "business_commits": sum(
            1 for item in change_commits if item.get("source") in {"grep", "confirmed_suspected_fix"}
        ),
        "merge_commits": sum(len(item["merge_commits"]) for item in scan_repos),
        "included_files": len(files_payload),
        "coverage_eligible_files": sum(1 for item in files_payload if item["coverage_eligible"]),
        "excluded_files": len(excluded_unrelated),
        "suspected_fix_candidates": sum(
            len(item["suspected_fix_candidates"]) for item in scan_repos
        ),
    }
    scan_data = {
        "status": "ok",
        "generated_at": now_iso(),
        "input_hash": manifest.get("scope", {}).get("input_hash", ""),
        "change_set_hash": change_hash,
        "requirements": requirements,
        "repos": scan_repos,
        "confirmed_suspected_log": confirmed_suspected_log,
        "confirmed_grep_log": confirmed_grep_log,
        "confirmed_merge_log": confirmed_merge_log,
        "summary": summary,
        "errors": errors,
    }
    write_json(run_dir / "scan.json", scan_data)
    manifest["scan_status"] = "ok"
    manifest["change_set_hash"] = change_hash
    _ensure_review_coverage_skeleton(run_dir, manifest)
    _refresh_untouched_review_coverage(run_dir, manifest)
    save_run(run_dir, manifest)
    return {
        "ok": True,
        "run_id": manifest.get("run_id"),
        "scan": str(run_dir / "scan.json"),
        "change_set": str(run_dir / "change-set.json"),
        "change_set_hash": change_hash,
        "summary": summary,
    }


def _acceptance_identity_without_version(acceptance: dict[str, Any]) -> str:
    copy = json.loads(json.dumps(acceptance, ensure_ascii=False))
    copy["baseline_version"] = 0
    return acceptance_baseline_id(copy)


def _latest_acceptance_archive(run_dir: Path) -> dict[str, Any] | None:
    archive_dir = run_dir / "logs" / "acceptance-versions"
    if not archive_dir.is_dir():
        return None
    candidates = sorted(archive_dir.glob("acceptance-v*.json"))
    for path in reversed(candidates):
        try:
            data = read_json(path)
            if isinstance(data, dict):
                return data
        except ReviewError:
            continue
    return None


def _invalidate_baseline_bound_results(
    run_dir: Path,
    manifest: dict[str, Any],
    previous_baseline_id: str,
    new_baseline_id: str,
) -> list[str]:
    """Invalidate UT/TC evidence tied to an older AC baseline."""

    invalidated: list[str] = []
    binding_path = run_dir / "coverage" / "baseline-binding.json"
    if binding_path.is_file():
        try:
            binding = read_json(binding_path)
        except ReviewError:
            binding = {}
        if isinstance(binding, dict):
            binding["stale"] = True
            binding["stale_reason"] = "baseline_changed"
            binding["previous_baseline_id"] = binding.get("baseline_id") or previous_baseline_id
            binding["baseline_id"] = new_baseline_id
            binding["invalidated_at"] = now_iso()
            write_json(binding_path, binding)
            invalidated.append("coverage")
    tc_path = run_dir / "tc" / "tc-results.json"
    if tc_path.is_file():
        try:
            tc_data = read_json(tc_path)
        except ReviewError:
            tc_data = None
        if isinstance(tc_data, dict) and (tc_data.get("items") or tc_data.get("results")):
            rows = tc_data.get("items") or tc_data.get("results") or []
            tc_data.setdefault("previous_baseline_id", tc_data.get("baseline_id") or previous_baseline_id)
            tc_data["baseline_id"] = new_baseline_id
            tc_data["baseline_invalidation_reason"] = "baseline_changed"
            tc_data["baseline_invalidated_at"] = now_iso()
            for row in rows:
                if isinstance(row, dict):
                    row["status"] = "invalidated"
                    row["invalidated_reason"] = "baseline_changed"
            write_json(tc_path, tc_data)
            invalidated.append("tc")
    coverage_path = run_dir / "review-coverage.json"
    if coverage_path.is_file():
        try:
            coverage = read_json(coverage_path)
        except ReviewError:
            coverage = None
        if isinstance(coverage, dict):
            coverage["baseline_id"] = new_baseline_id
            for check in coverage.get("checks") or []:
                if (
                    isinstance(check, dict)
                    and check.get("check_id") in {"AC-BASELINE", "TEST-DESIGN", "UT-COLLECT", "TC-CRITICAL"}
                ):
                    check["status"] = "not_checked"
                    check["evidence_refs"] = []
                    check["finding_ids"] = []
                    check["skip_reason"] = "AC baseline changed; rerun affected checks"
            for tool_run in coverage.get("tool_runs") or []:
                if isinstance(tool_run, dict) and str(tool_run.get("tool") or "").lower() == "ut":
                    tool_run["status"] = "not_run"
                    tool_run["reason"] = "AC baseline changed; old coverage results invalidated"
            write_json(coverage_path, coverage)
            invalidated.append("review-coverage")
    return invalidated


def cmd_baseline(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = _run_dir(args.run)
    manifest = load_run(run_dir)
    source_path = Path(args.file).expanduser().resolve() if getattr(args, "file", None) else run_dir / "acceptance-points.json"
    if not source_path.is_file():
        raise ReviewError(f"acceptance baseline file not found: {source_path}")
    acceptance = read_json(source_path)
    if not isinstance(acceptance, dict):
        raise ReviewError("acceptance-points.json must be an object")
    previous = _latest_acceptance_archive(run_dir)
    if previous is None and (run_dir / "acceptance-points.json").is_file():
        candidate = read_json(run_dir / "acceptance-points.json")
        if isinstance(candidate, dict) and candidate != acceptance:
            previous = candidate

    if previous:
        previous_version = int(previous.get("baseline_version") or 1)
        incoming_version = int(acceptance.get("baseline_version") or 1)
        identity_changed = _acceptance_identity_without_version(
            acceptance
        ) != _acceptance_identity_without_version(previous)
        if identity_changed and incoming_version <= previous_version:
            acceptance["baseline_version"] = previous_version + 1
        elif incoming_version < previous_version:
            acceptance["baseline_version"] = previous_version
    acceptance["schema_version"] = SCHEMA_VERSION
    acceptance["run_id"] = manifest.get("run_id", "")
    acceptance["requirements"] = manifest_requirements(manifest)
    acceptance.setdefault("baseline_version", 1)
    acceptance.setdefault("status", "pending_confirmation")
    acceptance.setdefault("items", [])
    acceptance.setdefault("coverage_gaps", [])
    acceptance["baseline_id"] = acceptance_baseline_id(acceptance)

    schema_errors = validate_schema(acceptance, "acceptance-points.schema.json")
    if schema_errors:
        write_json(run_dir / "logs" / "acceptance-rejected.json", acceptance)
        return {
            "ok": False,
            "errors": schema_errors,
            "rejected_candidate": str(run_dir / "logs" / "acceptance-rejected.json"),
        }
    if acceptance.get("status") == "confirmed":
        confirmation_errors = baseline_confirmation_errors(acceptance, manifest.get("owners"))
        if confirmation_errors:
            write_json(run_dir / "logs" / "acceptance-rejected.json", acceptance)
            return {
                "ok": False,
                "errors": confirmation_errors,
                "rejected_candidate": str(run_dir / "logs" / "acceptance-rejected.json"),
            }

    archive_dir = run_dir / "logs" / "acceptance-versions"
    archive_dir.mkdir(parents=True, exist_ok=True)
    if previous and isinstance(previous, dict):
        previous_version = int(previous.get("baseline_version") or 1)
        archive_file = archive_dir / f"acceptance-v{previous_version}.json"
        if not archive_file.exists():
            write_json(archive_file, previous)
    version = int(acceptance["baseline_version"])
    previous_manifest_baseline_id = str(manifest.get("baseline_id") or "")
    baseline_changed = bool(
        previous_manifest_baseline_id
        and previous_manifest_baseline_id != acceptance["baseline_id"]
    )
    if baseline_changed:
        for item in acceptance.get("items") or []:
            if not isinstance(item, dict):
                continue
            verification = item.get("verification")
            if isinstance(verification, dict) and verification.get("status") == "passed":
                verification["status"] = "unverified"
    write_json(archive_dir / f"acceptance-v{version}.json", acceptance)
    write_json(run_dir / "acceptance-points.json", acceptance)
    manifest["baseline_id"] = acceptance["baseline_id"]
    manifest["baseline_version"] = version
    manifest["baseline_status"] = acceptance["status"]
    _ensure_review_coverage_skeleton(run_dir, manifest)
    invalidated_results: list[str] = []
    if baseline_changed:
        invalidated_results = _invalidate_baseline_bound_results(
            run_dir,
            manifest,
            previous_manifest_baseline_id,
            acceptance["baseline_id"],
        )
    tc_path = run_dir / "tc" / "tc-results.json"
    if tc_path.is_file():
        try:
            tc_data = read_json(tc_path)
        except ReviewError:
            tc_data = None
        if isinstance(tc_data, dict):
            has_results = bool(tc_data.get("items") or tc_data.get("results"))
            if not has_results or not str(tc_data.get("baseline_id") or "").strip():
                tc_data["baseline_id"] = acceptance["baseline_id"]
                write_json(tc_path, tc_data)
    _refresh_untouched_review_coverage(run_dir, manifest)
    save_run(run_dir, manifest)
    return {
        "ok": True,
        "run_id": manifest.get("run_id"),
        "baseline_id": acceptance["baseline_id"],
        "baseline_version": version,
        "status": acceptance["status"],
        "items": len(acceptance.get("items") or []),
        "critical_items": sum(
            1
            for item in acceptance.get("items") or []
            if isinstance(item, dict) and item.get("critical") is True
        ),
        "baseline_changed": baseline_changed,
        "invalidated_results": invalidated_results,
    }


def _normalize_evidence(raw: Any, warnings: list[str], context: str) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    ref = str(raw.get("ref") or raw.get("file") or raw.get("path") or "").strip()
    evidence_type = str(raw.get("type") or "").strip()
    if evidence_type == "file":
        evidence_type = "code"
    if not evidence_type:
        if ref.lower().endswith((".md", ".docx", ".pdf")):
            evidence_type = "doc"
        elif ref.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
            evidence_type = "screenshot"
        else:
            evidence_type = "code"
        warnings.append(f"{context}: evidence type inferred as {evidence_type}")
    if evidence_type not in EVIDENCE_TYPES:
        raise ReviewError(f"{context}: unsupported evidence type: {evidence_type}")
    if not ref:
        raise ReviewError(f"{context}: evidence.ref is required")
    excerpt = raw.get("excerpt")
    if excerpt is None:
        excerpt = raw.get("quote", "")
    digest = raw.get("sha256")
    if isinstance(digest, str):
        digest = digest.strip()
        digest = digest.removeprefix("sha256:")
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            digest = None
    else:
        digest = None
    return {
        "type": evidence_type,
        "ref": ref,
        "excerpt": str(excerpt or ""),
        "sha256": digest,
        "redacted": bool(raw.get("redacted", False)),
    }


def _normalize_review(
    raw: Any,
    severity: str,
    context: str,
) -> dict[str, Any] | None:
    if raw is None:
        if severity in {"P0", "P1"}:
            return {
                "status": "pending",
                "reviewer_kind": None,
                "reviewer": None,
                "reviewed_at": None,
                "rationale": None,
                "final_severity": None,
            }
        return None
    if not isinstance(raw, dict):
        raise ReviewError(f"{context}: review must be an object or null")
    status = str(raw.get("status") or ("pending" if severity in {"P0", "P1"} else "")).strip()
    if severity not in {"P0", "P1"} and not status:
        return None
    if status not in {"pending", "approved", "severity_changed", "rejected"}:
        raise ReviewError(f"{context}: invalid review.status: {status}")
    review = {
        "status": status,
        "reviewer_kind": raw.get("reviewer_kind"),
        "reviewer": raw.get("reviewer"),
        "reviewed_at": raw.get("reviewed_at"),
        "rationale": raw.get("rationale"),
        "final_severity": raw.get("final_severity"),
    }
    if status == "pending":
        for key in ("reviewer_kind", "reviewer", "reviewed_at", "rationale", "final_severity"):
            review[key] = None
    return review


def _normalize_finding(
    raw: dict[str, Any],
    role: str,
    index: int,
    manifest: dict[str, Any],
    warnings: list[str],
) -> dict[str, Any]:
    context = f"{role}[{index}]"
    if not isinstance(raw, dict):
        raise ReviewError(f"{context}: finding must be an object")
    for required in ("title", "root_cause_key", "impact", "recommendation"):
        if not str(raw.get(required) or "").strip():
            raise ReviewError(f"{context}: missing required field {required}")
    severity = str(raw.get("severity") or "").upper()
    if severity not in SEVERITY_ORDER:
        raise ReviewError(f"{context}: invalid severity {severity!r}")
    layer = str(raw.get("layer") or "").strip()
    if layer not in FINDING_LAYERS:
        raise ReviewError(f"{context}: invalid layer {layer!r}")
    raw_reqs = raw.get("requirements")
    if raw_reqs is None and raw.get("requirement") is not None:
        raw_reqs = [raw.get("requirement")]
    requirements = normalized_requirements(raw_reqs) if raw_reqs is not None else []
    if not requirements and raw.get("scope") != "global":
        requirements = manifest_requirements(manifest)
    scope = str(raw.get("scope") or "").strip()
    if scope not in {"requirement", "cross_requirement", "global"}:
        scope = "global" if not requirements else (
            "cross_requirement" if len(requirements) > 1 else "requirement"
        )
    verification_raw = raw.get("verification")
    verification_status = ""
    if isinstance(verification_raw, dict):
        verification_status = str(verification_raw.get("status") or "")
    if not verification_status:
        legacy_status = str(raw.get("status") or "")
        if legacy_status in VERIFICATION_STATUSES:
            verification_status = legacy_status
    if verification_status not in VERIFICATION_STATUSES:
        verification_status = "needs_confirmation"
        warnings.append(f"{context}: verification.status defaulted to needs_confirmation")

    lifecycle_raw = raw.get("lifecycle")
    if isinstance(lifecycle_raw, dict):
        state = str(lifecycle_raw.get("state") or "active")
        if state not in LIFECYCLE_STATES:
            raise ReviewError(f"{context}: invalid lifecycle.state {state!r}")
        lifecycle: dict[str, Any] = {"state": state}
        if isinstance(lifecycle_raw.get("risk_acceptance"), dict):
            ra = lifecycle_raw["risk_acceptance"]
            lifecycle["risk_acceptance"] = {
                key: ra.get(key)
                for key in ("accepted_by", "accepted_at", "rationale", "review_due_at")
            }
        if isinstance(lifecycle_raw.get("resolution"), dict):
            resolution = lifecycle_raw["resolution"]
            lifecycle["resolution"] = {
                key: resolution.get(key)
                for key in ("resolved_at", "resolved_by", "evidence_refs", "verified_by", "verified_at")
            }
    else:
        lifecycle = {"state": "active"}

    raw_evidence = raw.get("evidence")
    if not isinstance(raw_evidence, list) or not raw_evidence:
        raise ReviewError(f"{context}: evidence must contain at least one item")
    evidence = []
    for evidence_index, item in enumerate(raw_evidence):
        normalized = _normalize_evidence(item, warnings, f"{context}.evidence[{evidence_index}]")
        if normalized:
            evidence.append(normalized)
    if not evidence:
        raise ReviewError(f"{context}: no valid evidence item")

    owner = str(raw.get("owner") or "待确认").strip() or "待确认"
    owner_status = str(raw.get("owner_status") or ("unassigned" if owner == "待确认" else "assigned"))
    if owner_status not in {"assigned", "unassigned"}:
        owner_status = "unassigned" if owner == "待确认" else "assigned"
    if owner == "待确认":
        owner_status = "unassigned"
    elif owner_status == "unassigned":
        owner_status = "assigned"

    confidence = str(raw.get("confidence") or "medium").lower()
    if confidence not in {"high", "medium", "low"}:
        raise ReviewError(f"{context}: invalid confidence {confidence!r}")

    source_role = str(raw.get("source_role") or role)
    if source_role not in ROLES:
        source_role = role
    source_roles = [
        str(item)
        for item in (raw.get("source_roles") or [])
        if str(item) in ROLES
    ]
    if source_role not in source_roles:
        source_roles.insert(0, source_role)
    source_roles = sorted(set(source_roles), key=lambda value: ROLES.index(value))

    raw_id = str(raw.get("id") or "").strip()
    raw_source_ids = [
        str(item) for item in (raw.get("source_finding_ids") or []) if str(item).strip()
    ]
    if raw_id and raw_id not in raw_source_ids:
        raw_source_ids.insert(0, raw_id)
    if not raw_source_ids:
        raw_source_ids = [f"{role}-{index + 1:03d}"]

    ac_ids = sorted(
        {
            str(item)
            for item in (raw.get("ac_ids") or [])
            if re.fullmatch(r"AC-\d+-\d{3}", str(item))
        }
    )
    normalized: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "id": "",
        "fingerprint": "",
        "requirements": requirements,
        "scope": scope,
        "layer": layer,
        "severity": severity,
        "verification": {"status": verification_status},
        "lifecycle": lifecycle,
        "title": str(raw["title"]).strip(),
        "root_cause_key": str(raw["root_cause_key"]).strip(),
        "ac_ids": ac_ids,
        "evidence": evidence,
        "impact": str(raw["impact"]).strip(),
        "recommendation": str(raw["recommendation"]).strip(),
        "owner": owner,
        "owner_status": owner_status,
        "confidence": confidence,
        "source_role": source_role,
        "source_roles": source_roles,
        "source_finding_ids": raw_source_ids,
        "first_seen_run": manifest.get("run_id", ""),
        "last_seen_run": manifest.get("run_id", ""),
        "review": _normalize_review(raw.get("review"), severity, context),
    }
    from review_common import finding_fingerprint, finding_id_from_fingerprint

    fingerprint = finding_fingerprint(normalized)
    normalized["fingerprint"] = fingerprint
    normalized["id"] = finding_id_from_fingerprint(fingerprint)
    return normalized


def _load_findings_file(path: Path, role: str) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    data = read_json(path)
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        items = data.get("findings")
        if isinstance(items, list):
            return [item for item in items if isinstance(item, dict)]
    raise ReviewError(f"{path} must be a JSON array or an object with findings[]")


def _history_first_seen(manifest: dict[str, Any], run_dir: Path) -> dict[str, str]:
    mapping: dict[str, str] = {}
    group_dir = Path(str((manifest.get("paths") or {}).get("group_dir") or ""))
    run_id = str(manifest.get("run_id") or "")
    current_merged = run_dir / "findings" / "merged.json"
    sources: list[Path] = []
    if group_dir.is_dir():
        for child in sorted(group_dir.iterdir()):
            if child.is_dir() and child.name != run_id:
                candidate = child / "findings" / "merged.json"
                if candidate.is_file():
                    sources.append(candidate)
    if current_merged.is_file():
        sources.append(current_merged)
    for source in sources:
        try:
            data = read_json(source)
        except ReviewError:
            continue
        items = data if isinstance(data, list) else (data.get("findings") if isinstance(data, dict) else [])
        for item in items or []:
            if not isinstance(item, dict):
                continue
            fp = str(item.get("fingerprint") or "")
            first = str(item.get("first_seen_run") or "")
            if fp and first and (fp not in mapping or first < mapping[fp]):
                mapping[fp] = first
    return mapping


def cmd_merge_findings(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = _run_dir(args.run)
    manifest = load_run(run_dir)
    warnings: list[str] = []
    per_role: list[tuple[str, dict[str, Any]]] = []
    for role in ROLES:
        path = run_dir / "findings" / f"{role.lower()}.json"
        raw_items = _load_findings_file(path, role)
        for index, raw in enumerate(raw_items):
            normalized = _normalize_finding(raw, role, index, manifest, warnings)
            per_role.append((role, normalized))

    history = _history_first_seen(manifest, run_dir)
    current_run = str(manifest.get("run_id") or "")
    grouped: dict[str, list[dict[str, Any]]] = {}
    for _role, item in per_role:
        grouped.setdefault(item["fingerprint"], []).append(item)

    merged: list[dict[str, Any]] = []
    severity_rank = {"high": 0, "medium": 1, "low": 2}
    verification_rank = {"confirmed": 0, "needs_confirmation": 1, "not_verified": 2}
    for fingerprint, items in grouped.items():
        items_sorted = sorted(
            items,
            key=lambda item: (
                SEVERITY_ORDER.get(item["severity"], 9),
                verification_rank.get(item["verification"]["status"], 9),
                severity_rank.get(item["confidence"], 9),
                ROLES.index(item["source_role"]),
            ),
        )
        base = json.loads(json.dumps(items_sorted[0], ensure_ascii=False))
        source_roles: set[str] = set()
        source_ids: list[str] = []
        ac_ids: set[str] = set()
        evidence: list[dict[str, Any]] = []
        seen_evidence: set[str] = set()
        first_seen_candidates: list[str] = []
        for item in items_sorted:
            source_roles.update(item.get("source_roles") or [item["source_role"]])
            for source_id in item.get("source_finding_ids") or []:
                if source_id not in source_ids:
                    source_ids.append(source_id)
            ac_ids.update(item.get("ac_ids") or [])
            for evidence_item in item.get("evidence") or []:
                key = json.dumps(evidence_item, ensure_ascii=False, sort_keys=True)
                if key not in seen_evidence:
                    seen_evidence.add(key)
                    evidence.append(evidence_item)
            first_seen_candidates.append(str(item.get("first_seen_run") or current_run))
            if item.get("owner") != "待确认" and base.get("owner") == "待确认":
                base["owner"] = item["owner"]
                base["owner_status"] = item.get("owner_status", "assigned")
        base["source_roles"] = sorted(source_roles, key=lambda value: ROLES.index(value))
        base["source_finding_ids"] = source_ids
        base["ac_ids"] = sorted(ac_ids)
        base["evidence"] = evidence
        if fingerprint in history:
            first_seen_candidates.append(history[fingerprint])
        base["first_seen_run"] = min(first_seen_candidates) if first_seen_candidates else current_run
        base["last_seen_run"] = current_run
        if base["severity"] not in {"P0", "P1"}:
            base["review"] = None
        else:
            review = base.get("review")
            if not isinstance(review, dict):
                base["review"] = {
                    "status": "pending",
                    "reviewer_kind": None,
                    "reviewer": None,
                    "reviewed_at": None,
                    "rationale": None,
                    "final_severity": None,
                }
            elif review.get("status") in {"approved", "severity_changed", "rejected"}:
                if review.get("reviewer") in base["source_roles"]:
                    warnings.append(
                        f"{base['id']}: reviewer was in source_roles; review reset to pending"
                    )
                    base["review"] = {
                        "status": "pending",
                        "reviewer_kind": None,
                        "reviewer": None,
                        "reviewed_at": None,
                        "rationale": None,
                        "final_severity": None,
                    }
        merged.append(base)

    errors: list[str] = []
    for index, item in enumerate(sorted(merged, key=lambda value: value["id"])):
        item_errors = validate_schema(item, "finding.schema.json")
        errors.extend(f"merged[{index}] {value}" for value in item_errors)
    if errors:
        write_json(
            run_dir / "logs" / "merge-errors.json",
            {"generated_at": now_iso(), "errors": errors, "warnings": warnings},
        )
        return {
            "ok": False,
            "errors": errors,
            "warnings": warnings,
            "merge_errors": str(run_dir / "logs" / "merge-errors.json"),
        }
    merged.sort(
        key=lambda item: (
            SEVERITY_ORDER.get(item["severity"], 9),
            item["id"],
        )
    )
    write_json(
        run_dir / "findings" / "merged.json",
        {
            "schema_version": SCHEMA_VERSION,
            "run_id": current_run,
            "generated_at": now_iso(),
            "findings": merged,
        },
    )
    from review_common import effective_severity, review_terminal

    reviews = []
    for item in merged:
        if item["severity"] in {"P0", "P1"}:
            review = item.get("review") or {}
            reviews.append(
                {
                    "finding_id": item["id"],
                    "fingerprint": item["fingerprint"],
                    "severity": item["severity"],
                    "effective_severity": effective_severity(item),
                    "source_roles": item["source_roles"],
                    "review": review,
                    "independent_review_complete": bool(review_terminal(item)),
                }
            )
    write_json(
        run_dir / "findings" / "review-log.json",
        {
            "schema_version": SCHEMA_VERSION,
            "run_id": current_run,
            "generated_at": now_iso(),
            "reviews": reviews,
            "warnings": warnings,
        },
    )
    return {
        "ok": True,
        "run_id": current_run,
        "findings": len(merged),
        "merged": str(run_dir / "findings" / "merged.json"),
        "p0": sum(1 for item in merged if item["severity"] == "P0"),
        "p1": sum(1 for item in merged if item["severity"] == "P1"),
        "pending_reviews": sum(
            1
            for item in merged
            if item["severity"] in {"P0", "P1"}
            and not (item.get("review") or {}).get("status") in {"approved", "severity_changed", "rejected"}
        ),
        "warnings": warnings,
    }


def cmd_tc_env(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = _run_dir(args.run)
    manifest = load_run(run_dir)
    config = load_config(getattr(args, "config", None))
    raw_deployments = (
        (config.get("tc") or {}).get("deployments")
        if getattr(args, "config", None)
        else manifest.get("deployments")
    )
    if not raw_deployments:
        raw_deployments = manifest.get("deployments") or []
    deployments = _compute_deployments(list(raw_deployments), _snapshot_map(manifest))
    issues: list[str] = []
    if not deployments:
        issues.append("missing_deployments")
    for item in deployments:
        if not item.get("matches_snapshot"):
            issues.append(
                f"{item.get('component') or item.get('repo')}: {item.get('stale_reason') or 'unmatched'}"
            )
    all_match = bool(deployments) and all(item.get("matches_snapshot") is True for item in deployments)
    env_check = {
        "schema_version": SCHEMA_VERSION,
        "run_id": manifest.get("run_id", ""),
        "checked_at": now_iso(),
        "tc_environment": manifest.get("tc_environment") or {},
        "snapshots": _snapshot_map(manifest),
        "deployments": deployments,
        "all_components_match": all_match,
        "can_validate_tc": all_match,
        "issues": issues,
        "rule": "TC passed 仅在每个受影响组件的实际部署版本等于对应快照或具有可信产物证据时成立",
    }
    write_json(run_dir / "tc" / "env-check.json", env_check)
    manifest["deployments"] = deployments
    manifest["tc_environment_verified"] = all_match
    upsert_tool_run(
        run_dir,
        {
            "tool": "tc-env",
            "status": "passed" if all_match else "failed",
            "reason": "; ".join(issues) if issues else "",
            "evidence_ref": "tc/env-check.json",
            "all_components_match": all_match,
            "issues": issues,
            "recorded_at": now_iso(),
        },
        identity=("tool",),
    )
    _refresh_input_hash(run_dir, manifest, config)
    save_run(run_dir, manifest)
    return {
        "ok": True,
        "run_id": manifest.get("run_id"),
        "env_check": str(run_dir / "tc" / "env-check.json"),
        "all_components_match": all_match,
        "can_validate_tc": all_match,
        "issues": issues,
    }


def _gitlab_web_base(config: dict[str, Any], remote_url: str) -> str:
    gitlab = config.get("gitlab") or {}
    configured = str(gitlab.get("web_url") or "").strip().rstrip("/")
    if configured:
        return configured
    remote = remote_url.strip()
    host = ""
    path = ""
    if remote.startswith("git@") and ":" in remote:
        host_port, path = remote.split(":", 1)
        host = host_port.removeprefix("git@")
    elif "://" in remote:
        parsed = urllib.parse.urlparse(remote)
        host = parsed.netloc.split("@")[-1]
        path = parsed.path.lstrip("/")
    if not host or not path:
        return ""
    path = path.removesuffix(".git").rstrip("/")
    scheme = str(gitlab.get("scheme") or "").strip()
    if not scheme:
        scheme = "http" if host.startswith(("192.168.", "10.", "127.")) or host.startswith("172.") else "https"
    return f"{scheme}://{host}/{path}"


def _check_http_url(url: str, timeout: int = 12) -> dict[str, Any]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, headers={"User-Agent": "cumora-review-link-check/1.0"})
    try:
        with opener.open(request, timeout=timeout) as response:
            final_url = response.geturl()
            status = int(getattr(response, "status", 200))
            login_redirect = any(token in final_url.lower() for token in ("sign_in", "login", "users/sign_in"))
            return {
                "verified": status == 200 and not login_redirect,
                "http_status": status,
                "final_url": final_url,
                "reason": "authentication_required" if login_redirect else ("" if status == 200 else f"http_{status}"),
            }
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {
            "verified": False,
            "http_status": None,
            "final_url": url,
            "reason": str(exc),
        }


def _verify_remote_commit(
    repo: Path,
    branch: str,
    expected_sha: str,
    rel_run: str,
) -> tuple[bool, str]:
    try:
        remote_sha = ls_remote_sha(repo, branch)
    except ReviewError as exc:
        return False, str(exc)
    if remote_sha != expected_sha:
        return False, f"remote SHA {remote_sha} != committed SHA {expected_sha}"
    for rel_file in ("report.md", "report.html", "report-model.json", "run-manifest.json"):
        ok, output = git_ok(repo, "cat-file", "-e", f"{remote_sha}:{rel_run}/{rel_file}")
        if not ok:
            return False, f"remote file not verified: {rel_run}/{rel_file}: {output}"
    return True, ""


def cmd_publish(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = _run_dir(args.run)
    config = load_config(getattr(args, "config", None))
    manifest = load_run(run_dir)
    if not args.dry_run and not args.yes and bool((config.get("publish") or {}).get("require_yes", True)):
        raise ReviewError("refusing to publish without --dry-run or --yes")

    validation = validate_run(run_dir, persist=not args.dry_run)
    if not validation["ok"]:
        return {
            "ok": False,
            "errors": validation["errors"],
            "warnings": validation["warnings"],
        }
    manifest = load_run(run_dir)
    sekeuitest = Path(config["sekeuitest"]["path"])
    branch = str((config.get("publish") or {}).get("branch") or config["sekeuitest"].get("branch") or "test")
    report_root = str(config["sekeuitest"].get("report_root") or "docs/审查报告").strip("/")
    scope = manifest.get("scope") or {}
    req_key = str(scope.get("requirement_key") or requirement_key(manifest_requirements(manifest)))
    end = str(scope.get("end") or "unknown-end")
    module = str(scope.get("module") or "unknown-module")
    run_id = str(manifest.get("run_id") or run_dir.name)
    rel_group = f"{report_root}/{end}/{module}/{req_key}"
    rel_run = f"{rel_group}/{run_id}"
    message = f"docs(review): add run {run_id}"
    if any(
        re.search(requirement_regex(req), message)
        for req in manifest_requirements(manifest)
    ):
        raise ReviewError("commit message must not contain requirement numbers")
    plan = {
        "run_id": run_id,
        "branch": branch,
        "run_path": rel_run,
        "index_path": f"{rel_group}/index.md",
        "commit_message": message,
        "push": not args.no_push,
        "retry_limit": 2,
    }
    publish_root = Path(
        str((manifest.get("paths") or {}).get("publish_worktree") or "")
        or str(Path(config["temp_root"]) / run_id / "publish" / "sekeuitest")
    )
    if args.dry_run:
        return {"ok": True, "dry_run": True, **plan, "worktree": str(publish_root)}

    last_error = ""
    attempts_used = 0
    commit_sha = ""
    for attempt in range(3):
        attempts_used = attempt + 1
        try:
            verified_ref = verify_remote_test_ref(sekeuitest, branch)
            latest_sha = verified_ref["snapshot_sha"]
            if publish_root.exists():
                remove_worktree(sekeuitest, publish_root)
            create_detached_worktree(sekeuitest, publish_root, latest_sha)
            destination = publish_root / rel_run
            if destination.exists():
                shutil.copytree(
                    run_dir,
                    destination,
                    dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
                )
            else:
                shutil.copytree(
                    run_dir,
                    destination,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
                )
            update_index(destination.parent)
            stage_paths = [rel_run, f"{rel_group}/index.md"]
            add = run(
                ["git", "-C", publish_root, "add", "--", *stage_paths],
                check=False,
            )
            if add.returncode != 0:
                raise ReviewError((add.stderr or add.stdout or "git add failed").strip())
            staged = git(publish_root, "diff", "--cached", "--name-only", check=False)
            staged_paths = [line.strip().replace("\\", "/") for line in staged.splitlines() if line.strip()]
            allowed_prefix = report_root + "/"
            outside = [path for path in staged_paths if not path.startswith(allowed_prefix)]
            unexpected = [
                path
                for path in staged_paths
                if path != f"{rel_group}/index.md" and not path.startswith(rel_run + "/")
            ]
            if outside or unexpected or not staged_paths:
                raise ReviewError(
                    "staged paths violate publish scope: "
                    + ", ".join(outside or unexpected or ["<empty>"])
                )
            commit = run(
                ["git", "-C", publish_root, "commit", "-m", message],
                check=False,
            )
            if commit.returncode != 0:
                raise ReviewError((commit.stderr or commit.stdout or "git commit failed").strip())
            commit_sha = git(publish_root, "rev-parse", "HEAD")
            if args.no_push:
                cleanup_ok, cleanup_error = remove_worktree(sekeuitest, publish_root)
                manifest["publish"] = {
                    "status": "local_only",
                    "branch": branch,
                    "commit": commit_sha,
                    "commit_message": message,
                    "run_path": rel_run,
                    "pushed": False,
                    "worktree": str(publish_root),
                    "worktree_cleaned": cleanup_ok,
                    "attempts": attempts_used,
                    "recorded_at": now_iso(),
                }
                save_run(run_dir, manifest)
                return {
                    "ok": True,
                    "dry_run": False,
                    "status": "local_only",
                    "commit": commit_sha,
                    **plan,
                    "publish_warning": cleanup_error,
                }
            push = run(
                ["git", "-C", publish_root, "push", "origin", f"HEAD:refs/heads/{branch}"],
                timeout=300,
                check=False,
            )
            if push.returncode != 0:
                detail = ((push.stderr or "") + "\n" + (push.stdout or "")).strip()
                last_error = detail
                remove_worktree(sekeuitest, publish_root)
                if attempt < 2 and re.search(r"rejected|non-fast-forward|fetch first|failed to push", detail, re.I):
                    continue
                break
            verified, verify_error = _verify_remote_commit(sekeuitest, branch, commit_sha, rel_run)
            if not verified:
                last_error = verify_error
                remove_worktree(sekeuitest, publish_root)
                break
            cleanup_ok, cleanup_error = remove_worktree(sekeuitest, publish_root)
            remote = git(sekeuitest, "remote", "get-url", "origin", check=False)
            web_base = _gitlab_web_base(config, remote)
            link_checks = []
            verified_links = []
            if web_base:
                for kind, rel_file, label in (
                    ("report_md", f"{rel_run}/report.md", "主报告 Markdown"),
                    ("report_html", f"{rel_run}/report.html", "完整 HTML（下载后打开）"),
                    ("report_model", f"{rel_run}/report-model.json", "报告数据模型"),
                ):
                    url = f"{web_base}/-/blob/{urllib.parse.quote(branch, safe='')}/{urllib.parse.quote(rel_file, safe='/')}"
                    check = _check_http_url(url)
                    record = {
                        "kind": kind,
                        "label": label,
                        "url": url,
                        "verified": bool(check.get("verified")),
                        "http_status": check.get("http_status"),
                        "reason": check.get("reason", ""),
                        "checked_at": now_iso(),
                    }
                    link_checks.append(record)
                    if record["verified"]:
                        verified_links.append(
                            {
                                "kind": kind,
                                "label": label,
                                "url": url,
                                "verified": True,
                                "checked_at": record["checked_at"],
                            }
                        )
            manifest["status"] = "published"
            manifest["links"] = verified_links
            manifest["publish"] = {
                "status": "published",
                "branch": branch,
                "commit": commit_sha,
                "remote_sha": commit_sha,
                "commit_message": message,
                "run_path": rel_run,
                "pushed": True,
                "verified": True,
                "published_at": now_iso(),
                "attempts": attempts_used,
                "worktree": str(publish_root),
                "worktree_cleaned": cleanup_ok,
                "cleanup_warning": cleanup_error,
                "link_checks": link_checks,
            }
            save_run(run_dir, manifest)
            return {
                "ok": True,
                "dry_run": False,
                "status": "published",
                "commit": commit_sha,
                "run_path": rel_run,
                "verified_links": verified_links,
                "link_checks": link_checks,
                "warnings": [cleanup_error] if cleanup_error else [],
                **plan,
            }
        except ReviewError as exc:
            last_error = str(exc)
            if publish_root.exists():
                remove_worktree(sekeuitest, publish_root)
            if attempt < 2 and re.search(r"rejected|non-fast-forward|fetch first", last_error, re.I):
                continue
            break

    manifest = load_run(run_dir)
    manifest["publish"] = {
        "status": "publish_pending",
        "branch": branch,
        "commit": commit_sha,
        "commit_message": message,
        "run_path": rel_run,
        "pushed": False,
        "verified": False,
        "attempts": attempts_used,
        "error": last_error[:4000],
        "recorded_at": now_iso(),
    }
    if manifest.get("status") == "published":
        manifest["status"] = "validated"
    save_run(run_dir, manifest)
    return {
        "ok": False,
        "status": "publish_pending",
        "errors": [last_error or "publish failed"],
        **plan,
    }


def cmd_render(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = _run_dir(args.run)
    manifest = load_run(run_dir)
    return render_run(run_dir, manifest)


def cmd_validate(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = _run_dir(args.run)
    result = validate_run(run_dir)
    return {"run_id": run_dir.name, **result}


def cmd_status(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = _run_dir(args.run)
    manifest = load_run(run_dir)
    scan = read_json(run_dir / "scan.json") if (run_dir / "scan.json").is_file() else {}
    docs = read_json(run_dir / "docs-index.json") if (run_dir / "docs-index.json").is_file() else {}
    model = read_json(run_dir / "report-model.json") if (run_dir / "report-model.json").is_file() else {}
    return {
        "run_id": manifest.get("run_id"),
        "status": manifest.get("status"),
        "scope": manifest.get("scope"),
        "baseline_id": manifest.get("baseline_id"),
        "change_set_hash": manifest.get("change_set_hash"),
        "run_dir": str(run_dir),
        "scan": scan.get("summary", {}),
        "docs": docs.get("summary", {}),
        "publish": manifest.get("publish"),
        "conclusion": (model.get("decision") or {}).get("conclusion", ""),
        "rule_id": (model.get("decision") or {}).get("rule_id", ""),
    }


def cmd_cleanup(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = _run_dir(args.run)
    manifest = load_run(run_dir)
    if not args.yes and not args.dry_run:
        raise ReviewError("refusing cleanup without --dry-run or --yes")
    actions: list[str] = []
    warnings: list[str] = []
    for repo in manifest.get("repos") or []:
        if not isinstance(repo, dict):
            continue
        snapshot = Path(str(repo.get("snapshot_path") or ""))
        if not str(snapshot) or not snapshot.exists():
            continue
        actions.append(f"remove worktree {snapshot}")
        if not args.dry_run:
            ok, detail = remove_worktree(Path(str(repo.get("path") or "")), snapshot)
            if not ok:
                warnings.append(f"failed to remove {snapshot}: {detail}")
    publish_root = Path(str((manifest.get("paths") or {}).get("publish_worktree") or ""))
    if str(publish_root) and publish_root.exists():
        actions.append(f"remove publish worktree {publish_root}")
        if not args.dry_run:
            sekeuitest_path = next(
                (
                    Path(str(item.get("path") or ""))
                    for item in (manifest.get("repos") or [])
                    if isinstance(item, dict) and item.get("name") == "sekeuitest"
                ),
                Path(),
            )
            ok, detail = remove_worktree(sekeuitest_path, publish_root)
            if not ok:
                warnings.append(f"failed to remove {publish_root}: {detail}")
    temp_root = Path(str((manifest.get("paths") or {}).get("temp_root") or ""))
    if temp_root.is_dir() and not args.dry_run:
        for candidate in (temp_root / "repos", temp_root / "publish"):
            if candidate.is_dir():
                try:
                    if not any(candidate.iterdir()):
                        candidate.rmdir()
                except OSError:
                    pass
        # prune stale worktree metadata in each repository
        for repo in manifest.get("repos") or []:
            if isinstance(repo, dict) and repo.get("path"):
                run(["git", "-C", Path(repo["path"]), "worktree", "prune"], check=False)
    if args.delete_run:
        resolved_run = run_dir.resolve()
        resolved_temp = temp_root.resolve() if str(temp_root) else Path()
        sekeuitest_root = Path(
            next(
                (
                    item.get("path", "")
                    for item in manifest.get("repos") or []
                    if isinstance(item, dict) and item.get("name") == "sekeuitest"
                ),
                "",
            )
        ).resolve()
        if not resolved_temp or (resolved_run != resolved_temp and resolved_temp not in resolved_run.parents):
            raise ReviewError("refusing delete-run: run directory is outside temp_root")
        if sekeuitest_root and (resolved_run == sekeuitest_root or sekeuitest_root in resolved_run.parents):
            raise ReviewError("refusing delete-run: run directory is inside sekeuitest")
        target_run_id = str(manifest.get("run_id") or run_dir.name)
        target_key = str((manifest.get("scope") or {}).get("requirement_key") or "")
        merged_path = resolved_run / "findings" / "merged.json"
        if merged_path.is_file():
            try:
                merged_data = read_json(merged_path)
            except ReviewError:
                merged_data = {}
            merged_rows = (
                merged_data.get("findings") or []
                if isinstance(merged_data, dict)
                else merged_data or []
            )
            has_p0 = False
            for finding in merged_rows:
                if not isinstance(finding, dict):
                    continue
                severity = str(finding.get("severity") or "")
                review = finding.get("review") if isinstance(finding.get("review"), dict) else {}
                if review.get("status") in {"approved", "severity_changed"}:
                    severity = str(review.get("final_severity") or severity)
                if severity == "P0":
                    has_p0 = True
                    break
            if has_p0:
                raise ReviewError(
                    "refusing delete-run: retention policy keeps every run containing a P0 finding"
                )
        if target_key:
            group_records: dict[str, dict[str, str]] = {}
            base_temp = resolved_temp.parent if resolved_temp.name == target_run_id else resolved_temp
            if base_temp.is_dir():
                for candidate in base_temp.iterdir():
                    manifest_file = candidate / "run" / "run-manifest.json"
                    if not manifest_file.is_file():
                        continue
                    try:
                        data = read_json(manifest_file)
                    except ReviewError:
                        continue
                    if not isinstance(data, dict):
                        continue
                    if str((data.get("scope") or {}).get("requirement_key") or "") != target_key:
                        continue
                    rid = str(data.get("run_id") or candidate.name)
                    group_records[rid] = {
                        "created_at": str(data.get("created_at") or ""),
                        "run_id": rid,
                    }
            group_dir = Path(str((manifest.get("paths") or {}).get("group_dir") or ""))
            if group_dir.is_dir():
                for candidate in group_dir.iterdir():
                    manifest_file = candidate / "run-manifest.json"
                    if not candidate.is_dir() or not manifest_file.is_file():
                        continue
                    try:
                        data = read_json(manifest_file)
                    except ReviewError:
                        continue
                    if not isinstance(data, dict):
                        continue
                    rid = str(data.get("run_id") or candidate.name)
                    group_records.setdefault(
                        rid,
                        {
                            "created_at": str(data.get("created_at") or ""),
                            "run_id": rid,
                        },
                    )
            ordered = sorted(
                group_records.values(),
                key=lambda row: (row.get("created_at", ""), row.get("run_id", "")),
                reverse=True,
            )
            protected_ids = {row["run_id"] for row in ordered[:10]}
            if target_run_id in protected_ids:
                raise ReviewError(
                    f"refusing delete-run: retention policy keeps the latest 10 runs for {target_key}"
                )
        actions.append(f"remove local run directory {resolved_run}")
        if not args.dry_run:
            shutil.rmtree(resolved_run)
            if temp_root.is_dir() and not any(temp_root.iterdir()):
                temp_root.rmdir()
    if not args.dry_run and not args.delete_run:
        manifest["cleanup"] = {"status": "ok" if not warnings else "partial", "cleaned_at": now_iso(), "warnings": warnings}
        save_run(run_dir, manifest)
    return {"ok": not warnings, "dry_run": bool(args.dry_run), "actions": actions, "warnings": warnings}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="check local prerequisites and remote reachability")
    doctor.add_argument("--config")
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(func=cmd_doctor)

    init = sub.add_parser("init-run", help="verify remote refs and create detached snapshots")
    init.add_argument("--requirements", nargs="+", required=True)
    init.add_argument("--run-id")
    init.add_argument("--triggered-by", default="")
    init.add_argument("--message-id", default="")
    init.add_argument("--channel", default="cumora")
    init.add_argument("--config")
    init.add_argument("--json", action="store_true")
    init.set_defaults(func=cmd_init_run)

    source = sub.add_parser("source-text", help="extract source requirement text without OCR")
    source.add_argument("--run", required=True)
    source.add_argument("--path", action="append", default=[])
    source.add_argument("--output")
    source.add_argument("--json", action="store_true")
    source.set_defaults(func=cmd_source_text)

    docs = sub.add_parser("index-docs", help="index requirement docs and TC ownership from snapshot")
    docs.add_argument("--run", required=True)
    docs.add_argument("--config")
    docs.add_argument("--json", action="store_true")
    docs.set_defaults(func=cmd_index_docs)

    scan = sub.add_parser("scan", help="scan verified snapshots and build change-set.json")
    scan.add_argument("--run", required=True)
    scan.add_argument("--config")
    scan.add_argument("--confirmed-suspected", action="append", default=[])
    scan.add_argument("--confirmed-grep", action="append", default=[])
    scan.add_argument("--confirmed-merge", action="append", default=[])
    scan.add_argument("--confirmed-by", default="")
    scan.add_argument("--dependency", action="append", default=[])
    scan.add_argument("--json", action="store_true")
    scan.set_defaults(func=cmd_scan)

    baseline = sub.add_parser("baseline", help="freeze or version acceptance-points.json")
    baseline.add_argument("--run", required=True)
    baseline.add_argument("--file")
    baseline.add_argument("--json", action="store_true")
    baseline.set_defaults(func=cmd_baseline)

    merge = sub.add_parser("merge-findings", help="normalize, deduplicate and review-check findings")
    merge.add_argument("--run", required=True)
    merge.add_argument("--json", action="store_true")
    merge.set_defaults(func=cmd_merge_findings)

    coverage = sub.add_parser("coverage", help="collect UT coverage under v4 scope rules")
    coverage.add_argument("--run", required=True)
    coverage.add_argument("--config")
    coverage.add_argument("--repo", action="append", default=[])
    coverage.add_argument("--test-file", action="append", default=[])
    coverage.add_argument("--no-run", action="store_true")
    coverage.add_argument("--json", action="store_true")
    coverage.set_defaults(func=cmd_coverage)

    tc_env = sub.add_parser("tc-env", help="verify deployment versions against snapshot SHAs")
    tc_env.add_argument("--run", required=True)
    tc_env.add_argument("--config")
    tc_env.add_argument("--json", action="store_true")
    tc_env.set_defaults(func=cmd_tc_env)

    render = sub.add_parser("render", help="render report-model.json/report.md/report.html")
    render.add_argument("--run", required=True)
    render.add_argument("--json", action="store_true")
    render.set_defaults(func=cmd_render)

    validate = sub.add_parser("validate", help="validate v4 contracts and semantic rules")
    validate.add_argument("--run", required=True)
    validate.add_argument("--json", action="store_true")
    validate.set_defaults(func=cmd_validate)

    publish = sub.add_parser("publish", help="publish run in an independent sekeuitest worktree")
    publish.add_argument("--run", required=True)
    publish.add_argument("--config")
    publish.add_argument("--dry-run", action="store_true")
    publish.add_argument("--yes", action="store_true")
    publish.add_argument("--no-push", action="store_true")
    publish.add_argument("--json", action="store_true")
    publish.set_defaults(func=cmd_publish)

    status = sub.add_parser("status", help="show run status")
    status.add_argument("--run", required=True)
    status.add_argument("--json", action="store_true")
    status.set_defaults(func=cmd_status)

    cleanup = sub.add_parser("cleanup", help="remove temporary snapshots and publish worktree")
    cleanup.add_argument("--run", required=True)
    cleanup.add_argument("--dry-run", action="store_true")
    cleanup.add_argument("--yes", action="store_true")
    cleanup.add_argument("--delete-run", action="store_true")
    cleanup.add_argument("--json", action="store_true")
    cleanup.set_defaults(func=cmd_cleanup)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = args.func(args)
    except ReviewError as exc:
        result = {"ok": False, "errors": [str(exc)]}
        emit(result, getattr(args, "json", False))
        return 2
    emit(result, getattr(args, "json", False))
    return 0 if result.get("ok", True) else 2


if __name__ == "__main__":
    raise SystemExit(main())
