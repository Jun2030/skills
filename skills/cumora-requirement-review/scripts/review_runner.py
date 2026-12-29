#!/usr/bin/env python3
"""Cumora requirement review runner (spec v6)."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import time
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from review_api_caps import (
    discover_api_capabilities,
    summarize_capability_manifest,
    verify_capability_manifest,
)
from review_common import (
    ROLES,
    SCHEMA_VERSION,
    SCOPE_NOTE,
    SPEC_VERSION,
    STAGES,
    TC_EVIDENCE_DIR_NAME,
    TEMPLATE_DIR,
    ReviewError,
    changed_files_for_commit,
    create_detached_worktree,
    doc_stage_from_name,
    emit,
    git,
    git_ok,
    git_paths,
    is_excluded_doc,
    load_config,
    load_run,
    ls_remote_sha,
    manifest_requirements,
    normalize_requirements,
    now_local,
    now_iso,
    parse_front_matter,
    read_json,
    registered_linked_worktree,
    remove_worktree,
    requirement_key,
    requirement_regex,
    resolve_snapshot_relative_path,
    review_time_for_zone,
    run,
    run_dir_arg,
    save_run,
    sha256_file,
    strict_requirement_list,
    tc_evidence_case_dirname,
    tc_evidence_relative_path,
    timestamp_for_zone,
    tool_info,
    update_run_manifest,
    verify_remote_test_ref,
    which,
    write_json,
    write_text,
)
from review_evidence import (
    build_lightweight_evidence_summary,
    collect_configured_secrets,
    redact_sensitive_text,
    redact_sensitive_value,
)
from review_report import (
    TC_SCREENSHOT_REL_PATTERN,
    _derive_scope_groups,
    _scope_bucket,
    _sort_requirements,
    build_report_data,
    compute_ut_scope_key,
    render_html,
    render_markdown,
    _validate_issue_evidence,
    validate_report_data,
)
from review_stage4 import (
    build_actions_template,
    compile_tc_plan,
    load_json_file,
    parse_stage4_documents,
    validate_compiled_plan,
)
from review_tc_env import (
    TcEnvironmentError,
    load_tc_environment,
)
from review_tc_runner import (
    TcPlanError,
    execute_tc_plan,
    summarize_tc_evidence_root,
    load_tc_plan,
    read_tc_workers_log,
    run_requires_app,
    validate_plan,
    validate_compiled_plan_actions,
)
from review_ut import run_ut_execution


def _python_module_available(name: str) -> bool:
    try:
        __import__(name)
        return True
    except Exception:
        return False


def _business_repos(config: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        repo
        for repo in (config.get("repos") or [])
        if isinstance(repo, dict) and str(repo.get("name") or "") != "sekeuitest"
    ]


def _snapshot_repos(config: dict[str, Any]) -> list[dict[str, Any]]:
    repos = [dict(repo) for repo in _business_repos(config)]
    sekeuitest = dict(config.get("sekeuitest") or {})
    sekeuitest["name"] = "sekeuitest"
    sekeuitest["kind"] = "documentation"
    repos.append(sekeuitest)
    return repos


def _repo_by_name(manifest: dict[str, Any], name: str) -> dict[str, Any]:
    for repo in manifest.get("repos") or []:
        if isinstance(repo, dict) and repo.get("name") == name:
            return repo
    raise ReviewError(f"repository not found in run manifest: {name}")


def _snapshot_for(manifest: dict[str, Any], name: str) -> tuple[Path, str]:
    repo = _repo_by_name(manifest, name)
    path = Path(str(repo.get("snapshot_path") or ""))
    sha = str(repo.get("snapshot_sha") or "")
    if not path.is_dir() or not sha:
        raise ReviewError(f"snapshot missing for {name}")
    return path, sha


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
        return git_paths(
            snapshot,
            "show",
            "--cc",
            "--name-only",
            "--format=",
            "-z",
            commit_sha,
        )
    return git_paths(
        snapshot,
        "diff-tree",
        "--no-commit-id",
        "--name-only",
        "-r",
        "-z",
        commit_sha,
    )


def _parse_confirmed_tokens(
    values: Iterable[str] | None, repo: str
) -> dict[str, list[str] | None]:
    result: dict[str, list[str] | None] = {}
    for raw in values or []:
        token = str(raw).strip()
        if not token:
            continue
        explicit: list[str] | None = None
        if ":" in token:
            parts = token.split(":")
            if parts[0] == repo:
                parts = parts[1:]
            if len(parts) >= 2:
                sha = parts[0]
                if parts[1].strip():
                    explicit = sorted(
                        {
                            str(int(item.strip().lstrip("#")))
                            for item in re.split(r"[,，、\s]+", parts[1])
                            if item.strip().lstrip("#").isdigit()
                        },
                        key=int,
                    )
            else:
                sha = parts[0]
        else:
            sha = token
        if sha:
            result[sha] = explicit
    return result


def _requirement_matches(text: str, requirements: list[str]) -> list[str]:
    return [
        requirement
        for requirement in requirements
        if re.search(requirement_regex(requirement), text or "")
    ]


def _infer_requirements_from_files(
    files: list[str],
    commits: list[dict[str, Any]],
    requirements: list[str],
) -> list[str]:
    file_set = set(files)
    found: set[str] = set()
    for commit in commits:
        if not file_set.intersection(commit.get("files") or []):
            continue
        for requirement in commit.get("requirements") or []:
            if requirement in requirements:
                found.add(str(requirement))
    return sorted(found, key=int)


def _resolve_confirmed_requirements(
    explicit: list[str] | None,
    message: str,
    files: list[str],
    related_commits: list[dict[str, Any]],
    requirements: list[str],
) -> list[str]:
    if explicit is not None:
        unknown = sorted(set(explicit) - set(requirements), key=int)
        if unknown or not explicit:
            raise ReviewError(
                "confirmed requirement mapping must contain target requirement numbers: "
                + ",".join(explicit or ["<empty>"])
            )
        return explicit
    matched = _requirement_matches(message, requirements)
    if matched:
        return sorted(matched, key=int)
    inferred = _infer_requirements_from_files(files, related_commits, requirements)
    if inferred:
        return inferred
    return list(requirements)


def _commit_full_message(snapshot: Path, sha: str) -> str:
    return git(snapshot, "show", "-s", "--format=%B", sha, check=False)


def _commit_meta(snapshot: Path, sha: str, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    if fallback:
        return {
            "author": str(fallback.get("author") or ""),
            "timestamp": int(fallback.get("timestamp") or 0),
            "subject": str(fallback.get("subject") or ""),
        }
    raw = git(snapshot, "show", "-s", "--format=%an%x1f%ct%x1f%s", sha, check=False)
    # %an%x1f%ct%x1f%s has no sha column, parse directly.
    parts = raw.split("\x1f")
    if len(parts) >= 3:
        return {
            "author": parts[0].strip(),
            "timestamp": int(parts[1].strip()) if parts[1].strip().isdigit() else 0,
            "subject": parts[2].strip(),
        }
    return {"author": "", "timestamp": 0, "subject": ""}


def _execution_tool_info() -> dict[str, dict[str, Any]]:
    version_args = {
        "ego-browser": ["--version"],
        "node": ["--version"],
        "pnpm": ["--version"],
        "npm": ["--version"],
        "mvn": ["-version"],
        "mysql": ["--version"],
    }
    result: dict[str, dict[str, Any]] = {}
    for name in ("ego-browser", "node", "pnpm", "npm", "mvn", "mysql"):
        path = which(name)
        info: dict[str, Any] = {"path": path or ""}
        if path and name in version_args:
            try:
                proc = run([path, *version_args[name]], timeout=30, check=False)
                lines = ((proc.stdout or "") + "\n" + (proc.stderr or "")).splitlines()
                info["version"] = [line.strip() for line in lines if line.strip()][:2]
                info["returncode"] = proc.returncode
                info["ok"] = proc.returncode == 0
            except ReviewError as exc:
                info["error"] = str(exc)
                info["ok"] = False
        elif path:
            info["ok"] = True
        result[name] = info
    return result


def cmd_doctor(args: argparse.Namespace) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    checks: dict[str, Any] = {}
    config = load_config(args.config)
    checks["config"] = config["_config_path"]
    checks["python"] = sys.version.split()[0]
    if sys.version_info < (3, 10):
        errors.append("Python 3.10+ is required")
    packages = {
        name: _python_module_available(name)
        for name in ("yaml", "docx", "pypdf", "fitz")
    }
    checks["python_packages"] = packages
    if not packages["yaml"]:
        warnings.append("PyYAML not available; YAML front-matter/config parsing will use fallback")
    if not packages["docx"]:
        warnings.append("python-docx not available; DOCX source documents cannot be read")
    if not packages["pypdf"] and not packages["fitz"]:
        warnings.append("pypdf/fitz not available; PDF source documents cannot be read")

    tools = tool_info()
    checks["tools"] = tools
    if not tools.get("git", {}).get("path"):
        errors.append("git not found on PATH")
    else:
        try:
            git_probe = run(["git", "--version"], timeout=30, check=False)
            tools["git"]["returncode"] = git_probe.returncode
            tools["git"]["ok"] = git_probe.returncode == 0
            if git_probe.returncode != 0:
                errors.append("git is present on PATH but failed to run")
        except ReviewError as exc:
            tools["git"]["ok"] = False
            tools["git"]["error"] = str(exc)
            errors.append(f"git is present on PATH but failed to run: {exc}")
    execution_tools = _execution_tool_info()
    checks["execution_tools"] = execution_tools
    ut_config = _execution_config(config, "ut")
    tc_config = _execution_config(config, "tc")
    ut_default = bool(ut_config.get("enabledByDefault", True))
    tc_default = bool(tc_config.get("enabledByDefault", True))
    execution_request = build_execution_request(
        no_ut=bool(getattr(args, "no_ut", False)),
        no_tc=bool(getattr(args, "no_tc", False)),
        config=config,
    )
    checks["execution_request"] = execution_request
    checks["execution_config"] = {
        "ut": {
            "enabledByDefault": ut_default,
            "coverage": list(ut_config.get("coverage") or ["line", "branch"]),
            "timeoutSeconds": int(ut_config.get("timeoutSeconds") or 1800),
        },
        "tc": {
            "enabledByDefault": tc_default,
            "engine": str(tc_config.get("engine") or "ego-browser"),
            "profile": _tc_profile(config),
            "fixturePolicy": str(tc_config.get("fixturePolicy") or "api_only"),
            "retainCreatedData": bool(tc_config.get("retainCreatedData", True)),
            "runAllCases": bool(tc_config.get("runAllCases", True)),
        },
    }
    if execution_request["ut"]["requested"]:
        for name, reason in (
            ("node", "Web 单测与构建"),
            ("pnpm", "Web 单测与构建"),
            ("mvn", "Java 单测"),
        ):
            if not execution_tools.get(name, {}).get("path"):
                warnings.append(
                    f"{name} not found on PATH; affected repositories requiring {reason} cannot run UT"
                )
            elif execution_tools.get(name, {}).get("ok") is False:
                warnings.append(
                    f"{name} is present on PATH but failed to run; affected UT execution will be blocked"
                )
    if execution_request["tc"]["requested"]:
        if not execution_tools.get("ego-browser", {}).get("path"):
            warnings.append(
                "ego-browser not found on PATH; TC execution will be blocked"
            )
        elif execution_tools.get("ego-browser", {}).get("ok") is False:
            warnings.append(
                "ego-browser is present on PATH but failed to run; TC execution will be blocked"
            )
        if not execution_tools.get("mysql", {}).get("path"):
            warnings.append(
                "mysql CLI not found on PATH; read-only database assertions will be blocked"
            )
        elif execution_tools.get("mysql", {}).get("ok") is False:
            warnings.append(
                "mysql is present on PATH but failed to run; read-only database assertions will be blocked"
            )
        sekeuitest_path = Path(str((config.get("sekeuitest") or {}).get("path") or ""))
        try:
            environment = load_tc_environment(
                sekeuitest_path,
                _tc_test_db_path(config),
                profile=_tc_profile(config),
                credentials_path=_tc_credentials_path(config),
            )
            app_valid = True
            app_warning = ""
            try:
                load_tc_environment(
                    sekeuitest_path,
                    _tc_test_db_path(config),
                    profile=_tc_profile(config),
                    require_app=True,
                    credentials_path=_tc_credentials_path(config),
                )
            except TcEnvironmentError as app_exc:
                app_valid = False
                app_warning = str(app_exc)
            checks["tc_environment"] = {
                "valid": True,
                "appValid": app_valid,
                "blockingForTc": False,
                "blockingForAppTc": not app_valid,
                "profile": environment.profile,
                "webOrigin": environment.web_origin,
                "appOrigin": environment.app_origin,
                "companyName": environment.company_name,
            }
            if not app_valid:
                warnings.append(
                    f"TC app environment unavailable (only blocks app-end TC): {app_warning}"
                )
            for note in environment.environment_warnings:
                warnings.append(f"TC app environment note: {note}")
        except TcEnvironmentError as exc:
            warnings.append(f"TC test environment invalid: {exc}")
            warnings.append(
                "TC 环境校验未通过：若执行 TC（discover-api / execute-tc）将被 BLOCKED；可先用 --no-tc 跳过 TC 或先修复测试环境配置。"
            )
            checks["tc_environment"] = {
                "valid": False,
                "blockingForTc": True,
                "error": str(exc),
            }
    else:
        checks["tc_environment"] = {"skipped": True}

    for filename in (
        "report.template.html",
        "report.template.md",
        "report.v6.css",
        "report.v6.js",
    ):
        path = TEMPLATE_DIR / filename
        if not path.is_file():
            errors.append(f"fixed report template missing: {path}")
    checks["templates"] = str(TEMPLATE_DIR)

    deprecated = []
    for key in ("coverage_baseline", "quality_toolkit_root", "tc", "owners", "code_review"):
        if key in config:
            deprecated.append(key)
    for repo in config.get("repos") or []:
        if isinstance(repo, dict) and "ut" in repo:
            deprecated.append(f"repos[{repo.get('name')}].ut")
    if deprecated:
        warnings.append(
            "legacy configuration fields are ignored by v6: " + ", ".join(sorted(set(deprecated)))
        )

    checks["repos"] = []
    for repo_cfg in _snapshot_repos(config):
        name = str(repo_cfg.get("name") or "")
        path = Path(str(repo_cfg.get("path") or ""))
        branch = str(repo_cfg.get("branch") or "test")
        info: dict[str, Any] = {
            "name": name,
            "path": str(path),
            "branch": branch,
            "reachable": False,
        }
        inside_ok, inside_output = git_ok(path, "rev-parse", "--is-inside-work-tree")
        if not inside_ok or inside_output.lower() != "true":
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
        checks["repos"].append(info)
        if name == "sekeuitest":
            current = git(path, "rev-parse", "--abbrev-ref", "HEAD", check=False)
            status = git(path, "status", "--porcelain", check=False)
            if status:
                warnings.append(
                    "sekeuitest main worktree has local changes; detached snapshots ignore them"
                )
            info["current_branch"] = current
            info["clean"] = not status

    return {"ok": not errors, "errors": errors, "warnings": warnings, "checks": checks}


def build_execution_request(
    *,
    no_ut: bool = False,
    no_tc: bool = False,
    config: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    ut_default = (
        bool(_execution_config(config, "ut").get("enabledByDefault", True))
        if isinstance(config, dict)
        else True
    )
    tc_default = (
        bool(_execution_config(config, "tc").get("enabledByDefault", True))
        if isinstance(config, dict)
        else True
    )
    ut_requested = ut_default and not no_ut
    tc_requested = tc_default and not no_tc
    ut_source = (
        "default"
        if ut_requested
        else ("command:--no-ut" if no_ut else "config:enabledByDefault=false")
    )
    tc_source = (
        "default"
        if tc_requested
        else ("command:--no-tc" if no_tc else "config:enabledByDefault=false")
    )
    return {
        "ut": {
            "requested": ut_requested,
            "requestSource": ut_source,
            "status": "PENDING" if ut_requested else "SKIPPED_BY_USER",
        },
        "tc": {
            "requested": tc_requested,
            "requestSource": tc_source,
            "status": "PENDING" if tc_requested else "SKIPPED_BY_USER",
        },
    }


def _resolve_config_path(config: dict[str, Any], raw: str | Path) -> Path:
    path = Path(str(raw)).expanduser()
    if not path.is_absolute():
        config_base = Path(str(config.get("_config_path") or ".")).resolve().parent
        path = config_base / path
    return path.resolve()


def _execution_config(config: dict[str, Any], kind: str) -> dict[str, Any]:
    execution = config.get("execution")
    if not isinstance(execution, dict):
        return {}
    value = execution.get(kind)
    return dict(value) if isinstance(value, dict) else {}


def _tc_profile(config: dict[str, Any]) -> str:
    return str(_execution_config(config, "tc").get("profile") or "v1_test")


def _resolve_tc_profile_config_file(
    snapshot: Path,
    manifest: dict[str, Any] | None,
    config: dict[str, Any],
) -> Path:
    from review_common import resolve_profile_config_path

    profile = _tc_profile(config)
    candidates: list[Path] = []
    configured = str(
        _execution_config(config, "tc").get("profileConfigFile") or ""
    ).strip()
    if configured:
        candidates.append(_resolve_config_path(config, configured))
    try:
        candidates.append(resolve_profile_config_path(Path(snapshot), profile))
    except ValueError:
        pass
    try:
        repo = _repo_by_name(manifest or {}, "sekeuitest")
    except ReviewError:
        repo = {}
    for base in (
        str(repo.get("path") or "").strip(),
        str((config.get("sekeuitest") or {}).get("path") or "").strip(),
    ):
        if base:
            candidates.append(Path(base) / "config" / f"{profile}.yml")
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    try:
        return resolve_profile_config_path(Path(snapshot), profile)
    except ValueError as exc:
        raise ReviewError(str(exc)) from exc


def _tc_credentials_path(config: dict[str, Any]) -> Path | None:
    skill_config_dir = Path(__file__).resolve().parents[1] / "config"
    raw = str(_execution_config(config, "tc").get("credentialsFile") or "").strip()
    if raw:
        primary = _resolve_config_path(config, raw)
        candidates = [primary]
        rel = Path(raw)
        if not rel.is_absolute():
            candidates.append((skill_config_dir / rel).resolve())
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        return primary
    default_path = (skill_config_dir / "tc-credentials.json").resolve()
    return default_path if default_path.is_file() else None


def _extra_evidence_doc_paths(
    manifest: dict[str, Any] | None,
    config: dict[str, Any] | None = None,
) -> set[str]:
    paths = {
        "docs/_meta/STAGE4_TEST_CASE_SPEC.md",
        "docs/_meta/STAGE4_TEST_CASE_TEMPLATE.md",
    }
    candidates: list[str] = []
    if isinstance(manifest, dict):
        raw = manifest.get("stage4_spec_path")
        if isinstance(raw, str) and raw.strip():
            candidates.append(raw.strip())
    if isinstance(config, dict):
        raw_cfg = str(_execution_config(config, "tc").get("stage4Spec") or "").strip()
        if raw_cfg:
            candidates.append(raw_cfg)
    for raw_path in candidates:
        normalized = raw_path.replace("\\", "/").lstrip("./")
        if (
            normalized.startswith("docs/")
            and ".." not in normalized.split("/")
            and not normalized.startswith("docs/审查报告")
        ):
            paths.add(normalized)
    return paths


def _tc_test_db_path(config: dict[str, Any]) -> Path:
    raw = str(
        _execution_config(config, "tc").get("testDbConfig")
        or "~/.config/recircle/test-db.json"
    )
    return _resolve_config_path(config, raw)


def _tc_browser_profile(config: dict[str, Any]) -> str:
    return str(
        _execution_config(config, "tc").get("browserProfileId") or ""
    ).strip()


def _tc_browser_command(config: dict[str, Any]) -> list[str] | None:
    raw = _execution_config(config, "tc").get("browserCommand")
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        value = raw.strip()
        return [value] if value else None
    if (
        isinstance(raw, list)
        and raw
        and all(isinstance(item, str) and item.strip() for item in raw)
    ):
        return [str(item) for item in raw]
    raise ReviewError(
        "execution.tc.browserCommand must be a non-empty string or string array"
    )


def _tc_case_timeout(config: dict[str, Any], override: int | None = None) -> int:
    raw = override
    if raw is None:
        raw = _execution_config(config, "tc").get("caseTimeoutSeconds", 300)
    if isinstance(raw, bool) or not isinstance(raw, int) or not 10 <= raw <= 3600:
        raise ReviewError(
            "TC case timeout must be an integer between 10 and 3600 seconds"
        )
    return raw


def _collect_run_redaction_secrets(
    manifest: dict[str, Any],
    config: dict[str, Any],
) -> tuple[str, ...]:
    document_repo = next(
        (
            repo
            for repo in manifest.get("repos") or []
            if isinstance(repo, dict) and repo.get("is_document_repo")
        ),
        None,
    )
    snapshot = (
        Path(str(document_repo.get("snapshot_path") or ""))
        if isinstance(document_repo, dict) and document_repo.get("snapshot_path")
        else None
    )
    return collect_configured_secrets(
        sekeuitest_snapshot=snapshot,
        test_db_path=_tc_test_db_path(config),
        profile=_tc_profile(config),
        tc_credentials_path=_tc_credentials_path(config),
    )


_EXTENSION_STATUSES = {"COMPLETED", "PARTIAL", "FAILED", "BLOCKED"}


def _set_manifest_path(manifest: dict[str, Any], key: str, value: Any) -> None:
    paths = manifest.get("paths")
    if not isinstance(paths, dict):
        paths = {}
        manifest["paths"] = paths
    paths[key] = value


def _sync_manifest_in_place(
    target: Any,
    updated: dict[str, Any],
) -> None:
    if isinstance(target, dict) and target is not updated:
        target.clear()
        target.update(updated)


def _extension_manifest_state(
    kind: str,
    current: Mapping[str, Any],
    result: Mapping[str, Any],
    *,
    run_id: str,
    run_dir: Path,
) -> dict[str, Any]:
    status = str(result.get("status") or "").upper()
    requested = current.get("requested")
    requested = requested if isinstance(requested, bool) else True
    request_source = str(
        current.get("requestSource")
        or ("default" if requested else "unspecified")
    )
    state: dict[str, Any] = {
        "requested": requested,
        "requestSource": request_source,
        "status": status,
    }
    message = str(result.get("message") or "").strip()
    if message:
        state["message"] = message[:4000]
    progress = result.get("progress")
    if isinstance(progress, dict):
        completed = progress.get("completed")
        total = progress.get("total")
        if isinstance(completed, int) and isinstance(total, int):
            state["progress"] = {
                "completed": max(0, completed),
                "total": max(0, total),
            }
    evidence = result.get("evidence")
    if not isinstance(evidence, dict) and status != "COMPLETED":
        evidence_run_id = run_id or run_dir.name
        evidence = _partial_evidence_summary(
            kind,
            result.get("data"),
            result.get("progress"),
            run_id=evidence_run_id,
            message=str(result.get("message") or ""),
            module_outcomes=result.get("moduleOutcomes"),
        )
        if (
            isinstance(evidence, dict)
            and evidence.get("evidencePath")
            and not (run_dir / "evidence" / kind / evidence_run_id).is_dir()
        ):
            evidence.pop("evidencePath", None)
    if isinstance(evidence, dict) and evidence:
        state["evidence"] = evidence
    return state


def _persist_extension_result(
    run_dir: Path,
    manifest: dict[str, Any],
    kind: str,
    result: dict[str, Any],
    *,
    extra_secrets: Sequence[str] = (),
) -> Path:
    if kind not in {"ut", "tc"}:
        raise ReviewError(f"unsupported extension kind: {kind}")
    status = str(result.get("status") or "").upper()
    allowed = {"COMPLETED", "PARTIAL", "FAILED", "BLOCKED"}
    if status not in allowed:
        raise ReviewError(
            f"{kind} extension result status must be COMPLETED, PARTIAL, FAILED or BLOCKED"
        )
    sanitized = redact_sensitive_value(result, extra_secrets=extra_secrets)
    sanitized["status"] = status
    if status == "COMPLETED" and not isinstance(sanitized.get("data"), dict):
        raise ReviewError(f"{kind} COMPLETED result requires an object data payload")
    if status != "COMPLETED":
        evidence_run_id = str(manifest.get("run_id") or run_dir.name)
        evidence = _partial_evidence_summary(
            kind,
            sanitized.get("data"),
            sanitized.get("progress"),
            run_id=evidence_run_id,
            message=str(sanitized.get("message") or ""),
            module_outcomes=sanitized.get("moduleOutcomes"),
        )
        if (
            isinstance(evidence, dict)
            and evidence.get("evidencePath")
            and not (run_dir / "evidence" / kind / evidence_run_id).is_dir()
        ):
            evidence.pop("evidencePath", None)
        if evidence:
            sanitized["evidence"] = evidence
    path = run_dir / f"{kind}-result.json"
    write_json(path, sanitized)
    run_id = str(manifest.get("run_id") or run_dir.name)

    def _mutate(fresh: dict[str, Any]) -> None:
        execution = fresh.get("execution")
        if not isinstance(execution, dict):
            execution = {}
            fresh["execution"] = execution
        current = execution.get(kind)
        current = current if isinstance(current, dict) else {}
        execution[kind] = _extension_manifest_state(
            kind,
            current,
            sanitized,
            run_id=str(fresh.get("run_id") or run_id),
            run_dir=run_dir,
        )
        _set_manifest_path(fresh, f"{kind}_result", str(path))

    _sync_manifest_in_place(manifest, update_run_manifest(run_dir, _mutate))
    return path


def reconcile_execution_from_results(run_dir: Path) -> dict[str, Any]:
    run_dir = Path(run_dir)
    results: dict[str, dict[str, Any]] = {}
    for kind in ("ut", "tc"):
        result_file = run_dir / f"{kind}-result.json"
        if not result_file.is_file():
            continue
        payload = read_json(result_file)
        if isinstance(payload, dict):
            results[kind] = payload
    if not results:
        return load_run(run_dir)

    def _mutate(fresh: dict[str, Any]) -> None:
        execution = fresh.get("execution")
        if not isinstance(execution, dict):
            execution = {}
            fresh["execution"] = execution
        run_id = str(fresh.get("run_id") or run_dir.name)
        for kind, result in results.items():
            status = str(result.get("status") or "").upper()
            if status not in _EXTENSION_STATUSES:
                continue
            current = execution.get(kind)
            current = current if isinstance(current, dict) else {}
            if current.get("requested") is False:
                continue
            updated = dict(current)
            for key in ("message", "progress", "evidence"):
                updated.pop(key, None)
            updated.update(
                _extension_manifest_state(
                    kind,
                    current,
                    result,
                    run_id=run_id,
                    run_dir=run_dir,
                )
            )
            execution[kind] = updated
            _set_manifest_path(
                fresh,
                f"{kind}_result",
                str(run_dir / f"{kind}-result.json"),
            )

    return update_run_manifest(run_dir, _mutate)


def _partial_evidence_summary(
    kind: str,
    data: Any,
    progress: Any,
    *,
    run_id: str,
    message: str = "",
    module_outcomes: Any = None,
) -> dict[str, Any] | None:
    data = data if isinstance(data, dict) else {}
    progress = progress if isinstance(progress, dict) else {}
    completed = progress.get("completed")
    total = progress.get("total")
    completed = completed if isinstance(completed, int) and not isinstance(completed, bool) else 0
    total = total if isinstance(total, int) and not isinstance(total, bool) else 0

    def nonnegative_int(value: Any) -> int:
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
        return 0

    summary = ""
    evidence_path = ""
    if kind == "ut":
        modules = data.get("modules") if isinstance(data.get("modules"), list) else []
        records: list[dict[str, Any]] = []
        if isinstance(module_outcomes, list):
            for outcome in module_outcomes:
                if not isinstance(outcome, dict):
                    continue
                tests = (
                    outcome.get("tests")
                    if isinstance(outcome.get("tests"), dict)
                    else None
                )
                evidence_ref = str(outcome.get("evidencePath") or "").strip()
                if tests is None and not evidence_ref:
                    continue
                records.append(tests or {})
        if not records:
            records = [
                module.get("tests")
                if isinstance(module.get("tests"), dict)
                else {}
                for module in modules
                if isinstance(module, dict)
            ]
        if not records:
            if total <= 0 or not message.strip():
                return None
            summary = (
                f"已完成 0/{total} 个模块；未形成完整模块结果，"
                "已保留失败摘要与已生成的执行证据（如有）。"
            )
        else:
            tests_total = sum(
                nonnegative_int(tests.get("total")) for tests in records
            )
            tests_failed = sum(
                nonnegative_int(tests.get("failed")) for tests in records
            )
            summary = (
                f"已完成 {max(0, min(completed, total))}/{max(0, total)} 个模块；"
                f"已保留 {len(records)} 份模块执行记录、{tests_total} 项单测结果"
                f"（{tests_failed} 项失败）。"
            )
        if re.fullmatch(r"[A-Za-z0-9._-]+", run_id) and run_id not in {".", ".."}:
            evidence_path = f".data/evidence/ut/{run_id}/"
    elif kind == "tc":
        cases = data.get("cases") if isinstance(data.get("cases"), list) else []
        evidence_path = str(data.get("evidencePath") or "").replace("\\", "/")
        if not evidence_path.startswith(".data/evidence/tc/") or ".." in evidence_path:
            evidence_path = ""
        if not cases and not evidence_path:
            return None
        summary = (
            f"已完成 {max(0, min(completed, total))}/{max(0, total)} 条用例，"
            f"已保留 {len(cases)} 条逐项记录"
            f"（{nonnegative_int(data.get('passed'))} 通过、"
            f"{nonnegative_int(data.get('failed'))} 失败、"
            f"{nonnegative_int(data.get('blocked'))} 阻塞、"
            f"{nonnegative_int(data.get('notRun'))} 未执行）；"
            f"API 创建 {nonnegative_int(data.get('createdObjects'))} 个对象"
            f"（保留 {nonnegative_int(data.get('retainedObjects'))} 个），"
            f"{nonnegative_int(data.get('readOnlyAssertions'))} 次只读断言、"
            f"{nonnegative_int(data.get('screenshots'))} 张截图、"
            f"{nonnegative_int(data.get('browserLogs'))} 份浏览器日志。"
        )
    else:
        return None
    if not summary:
        return None
    evidence: dict[str, Any] = {"summary": summary[:800]}
    if evidence_path:
        evidence["evidencePath"] = evidence_path
    return evidence


def _require_requested(manifest: dict[str, Any], kind: str) -> bool:
    execution = manifest.get("execution")
    execution = execution if isinstance(execution, dict) else {}
    value = execution.get(kind)
    return bool(value.get("requested")) if isinstance(value, dict) else True


def _skipped_extension_message(manifest: dict[str, Any], kind: str) -> str:
    execution = manifest.get("execution")
    execution = execution if isinstance(execution, dict) else {}
    current = execution.get(kind)
    current = current if isinstance(current, dict) else {}
    source = str(current.get("requestSource") or "")
    is_ut = kind == "ut"
    flag = "--no-ut" if is_ut else "--no-tc"
    capability = "UT 覆盖率执行" if is_ut else "TC 主流程"
    if source == "config:enabledByDefault=false":
        key = "execution.ut.enabledByDefault" if is_ut else "execution.tc.enabledByDefault"
        return f"本次运行配置将 {key} 设为 false，未请求执行。"
    if source == f"command:{flag}":
        return f"用户通过 {flag} 显式跳过 {capability}。"
    return f"本次运行未请求 {capability}。"


def _stage4_documents(docs_index: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        dict(doc)
        for doc in docs_index.get("documents") or []
        if isinstance(doc, dict) and doc.get("stage") == STAGES[3] and doc.get("path")
    ]


def _validation_error_message(errors: Sequence[dict[str, Any]]) -> str:
    rendered: list[str] = []
    for error in errors[:12]:
        path = str(error.get("path") or "")
        line = error.get("line")
        location = f"{path}:{line}" if line else path
        message = str(error.get("message") or "").strip()
        if message:
            rendered.append(f"{location}: {message}" if location else message)
    suffix = f"；另有 {len(errors) - 12} 项" if len(errors) > 12 else ""
    return "DOC_SCHEMA_INVALID：" + "；".join(rendered) + suffix


def _write_tc_blocked(
    run_dir: Path,
    manifest: dict[str, Any],
    message: str,
    *,
    extra_secrets: Sequence[str] = (),
    progress: dict[str, int] | None = None,
) -> dict[str, Any]:
    result = {
        "status": "BLOCKED",
        "message": message[:4000],
        "progress": progress or {"completed": 0, "total": 0},
        "finishedAt": review_time_for_zone(str(manifest.get("timezone") or "Asia/Shanghai")),
        "data": None,
    }
    path = _persist_extension_result(
        run_dir,
        manifest,
        "tc",
        result,
        extra_secrets=extra_secrets,
    )
    return {
        "ok": True,
        "run_id": manifest.get("run_id"),
        "status": "BLOCKED",
        "message": result["message"],
        "tc_result": str(path),
    }


def cmd_init_run(args: argparse.Namespace) -> dict[str, Any]:
    config = load_config(args.config)
    requirements = normalize_requirements(args.requirements)
    req_key = requirement_key(requirements)
    timezone_name = str(config.get("timezone") or "Asia/Shanghai")
    execution = build_execution_request(
        no_ut=bool(getattr(args, "no_ut", False)),
        no_tc=bool(getattr(args, "no_tc", False)),
        config=config,
    )

    snapshot_specs = _snapshot_repos(config)
    verified: list[dict[str, Any]] = []
    for repo_cfg in snapshot_specs:
        name = str(repo_cfg["name"])
        path = Path(str(repo_cfg["path"]))
        branch = str(repo_cfg.get("branch") or "test")
        info = verify_remote_test_ref(path, branch)
        info.update(
            {
                "name": name,
                "kind": repo_cfg.get("kind", ""),
                "path": str(path),
                "branch": branch,
                "is_document_repo": name == "sekeuitest",
            }
        )
        verified.append(info)

    sekeuitest_verified = next(item for item in verified if item["name"] == "sekeuitest")
    default_run_id = (
        f"{timestamp_for_zone(timezone_name)}-{sekeuitest_verified['snapshot_sha'][:7]}"
    )
    run_id = args.run_id or default_run_id
    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{7}", run_id):
        raise ReviewError(
            "run-id must look like YYYYMMDD-HHmmss-<7-char snapshot SHA>"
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
                raise ReviewError(
                    f"snapshot SHA mismatch for {name}: {snapshot_head} != {item['snapshot_sha']}"
                )
            repos_manifest.append(
                {
                    "name": name,
                    "kind": item.get("kind", ""),
                    "path": item["path"],
                    "branch": item["branch"],
                    "ref": item["ref"],
                    "remote_url": item["remote_url"],
                    "ls_remote_sha": item["ls_remote_sha"],
                    "fetched_sha": item["fetched_sha"],
                    "snapshot_sha": snapshot_head,
                    "fetched_at": item["fetched_at"],
                    "snapshot_path": str(snapshot),
                    "is_document_repo": bool(item.get("is_document_repo")),
                }
            )
    except Exception:
        for repo in repos_manifest:
            remove_worktree(Path(repo["path"]), Path(repo["snapshot_path"]))
        raise

    for sub in (run_dir / "agents", run_dir / "logs", run_dir / "rendered"):
        sub.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {
        "run_id": run_id,
        "schema_version": SCHEMA_VERSION,
        "spec_version": SPEC_VERSION,
        "status": "running",
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "timezone": timezone_name,
        "sekeuitest": {
            "report_root": str(config["sekeuitest"].get("report_root") or "docs/审查报告"),
            "cumora_folder": str(config["sekeuitest"].get("cumora_folder") or "审查报告"),
        },
        "scope": {
            "requirements": requirements,
            "requirement_key": req_key,
            "end": "",
            "module": "",
            "scope_groups": [],
        },
        "trigger": {
            "channel": getattr(args, "channel", "") or "cumora",
            "triggered_by": getattr(args, "triggered_by", "") or "",
            "message_id": getattr(args, "message_id", "") or "",
            "triggered_at": now_iso(),
        },
        "execution": execution,
        "repos": repos_manifest,
        "documents": [],
        "source_documents": [],
        "agents": [
            {
                "role": role,
                "model": next(
                    (
                        str(item.get("model") or "")
                        for item in (config.get("agents") or [])
                        if isinstance(item, dict) and item.get("role") == role
                    ),
                    "",
                ),
                "prompt_version": "v6",
            }
            for role in ROLES
        ],
        "paths": {
            "run_dir": str(run_dir),
            "temp_root": str(temp_root),
            "publish_worktree": str(temp_root / "publish" / "sekeuitest"),
            "evidence_root": str(run_dir / "evidence"),
            "ut_result": str(run_dir / "ut-result.json"),
            "tc_result": str(run_dir / "tc-result.json"),
        },
    }
    (run_dir / "evidence" / "ut").mkdir(parents=True, exist_ok=True)
    (run_dir / "evidence" / "tc").mkdir(parents=True, exist_ok=True)
    write_json(run_dir / "run-manifest.json", manifest)
    write_json(
        run_dir / "scan.json",
        {"status": "pending", "generated_at": now_iso(), "requirements": requirements},
    )
    write_json(
        run_dir / "docs-index.json",
        {"status": "pending", "generated_at": now_iso(), "requirements": requirements},
    )
    write_text(
        run_dir / "logs" / "README.md",
        "\n".join(
            [
                f"# Review run {run_id}",
                "",
                f"- requirement_key: {req_key}",
                "- 只读快照位于 temp_root；发布由独立 publish worktree 完成。",
                "- 源需求正文解析结果位于 logs/source-text/。",
                "",
            ]
        ),
    )
    return {
        "ok": True,
        "run_id": run_id,
        "run_dir": str(run_dir),
        "manifest": str(run_dir / "run-manifest.json"),
        "scope": manifest["scope"],
        "execution": execution,
        "repos": [
            {
                "name": item["name"],
                "branch": item["branch"],
                "snapshot_sha": item["snapshot_sha"],
            }
            for item in repos_manifest
        ],
    }


def _write_scan_exception(
    run_dir: Path,
    manifest: dict[str, Any],
    exc: Exception,
) -> dict[str, Any]:
    errors = [
        f"扫描执行异常：{type(exc).__name__}: {exc}"[:4000]
    ]
    business_repos = [
        repo
        for repo in (manifest.get("repos") or [])
        if isinstance(repo, dict) and not repo.get("is_document_repo")
    ]
    summary = {
        "repos": len(business_repos),
        "hit_repos": 0,
        "not_found_repos": 0,
        "commits": 0,
        "files": 0,
        "suspicious_commits": 0,
        "merge_candidates": 0,
        "unconfirmed_merge_candidates": 0,
        "suspected_fix_candidates": 0,
    }
    write_json(
        run_dir / "scan.json",
        {
            "schema_version": SCHEMA_VERSION,
            "status": "failed",
            "generated_at": now_iso(),
            "requirements": manifest_requirements(manifest),
            "repos": [],
            "summary": summary,
            "errors": errors,
        },
    )
    def _mutate(fresh: dict[str, Any]) -> None:
        fresh["scan_status"] = "failed"
        fresh.pop("change_set", None)

    _sync_manifest_in_place(manifest, update_run_manifest(run_dir, _mutate))
    return {
        "ok": False,
        "status": "failed",
        "run_id": manifest.get("run_id"),
        "scan": str(run_dir / "scan.json"),
        "summary": summary,
        "errors": errors,
    }


def cmd_scan(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = run_dir_arg(args.run)
    manifest = load_run(run_dir)
    try:
        (run_dir / "change-set.json").unlink(missing_ok=True)
    except OSError:
        pass

    def _mark_failed(fresh: dict[str, Any]) -> None:
        fresh["scan_status"] = "failed"
        fresh.pop("change_set", None)

    update_run_manifest(run_dir, _mark_failed)
    try:
        return _cmd_scan(args)
    except Exception as exc:
        return _write_scan_exception(run_dir, manifest, exc)


def _cmd_scan(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = run_dir_arg(args.run)
    manifest = load_run(run_dir)
    requirements = manifest_requirements(manifest)
    req_set = set(requirements)
    business_repos = [
        repo
        for repo in (manifest.get("repos") or [])
        if isinstance(repo, dict) and not repo.get("is_document_repo")
    ]
    if not business_repos:
        raise ReviewError("run manifest has no business repositories")

    scan_repos: list[dict[str, Any]] = []
    change_commits: list[dict[str, Any]] = []
    all_suspicious: list[dict[str, Any]] = []
    all_suspected_candidates: list[dict[str, Any]] = []
    all_merge_candidates: list[dict[str, Any]] = []
    errors: list[str] = []

    for repo_info in business_repos:
        name = str(repo_info.get("name") or "")
        snapshot = Path(str(repo_info.get("snapshot_path") or ""))
        snapshot_sha = str(repo_info.get("snapshot_sha") or "")
        verified = bool(
            snapshot_sha
            and snapshot_sha == repo_info.get("fetched_sha")
            and snapshot_sha == repo_info.get("ls_remote_sha")
            and snapshot.is_dir()
        )
        repo_row: dict[str, Any] = {
            "name": name,
            "snapshot_sha": snapshot_sha,
            "remote_verified": verified,
            "status": "pending",
            "included_commits": [],
            "suspicious_commits": [],
            "merge_candidates": [],
            "suspected_fix_candidates": [],
            "errors": [],
        }
        if not verified:
            repo_row["status"] = "snapshot_unverified"
            repo_row["errors"].append("snapshot missing or SHA not verified")
            errors.append(f"{name}: snapshot missing or SHA not verified")
            scan_repos.append(repo_row)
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

        confirmed_grep = _parse_confirmed_tokens(getattr(args, "confirmed_grep", None), name)
        confirmed_suspected = _parse_confirmed_tokens(
            getattr(args, "confirmed_suspected", None), name
        )
        confirmed_merge = _parse_confirmed_tokens(getattr(args, "confirmed_merge", None), name)

        direct_commits: list[dict[str, Any]] = []
        suspicious_commits: list[dict[str, Any]] = []
        for row in sorted(by_hash.values(), key=lambda item: (item["timestamp"], item["sha"])):
            subject_matches = _requirement_matches(row["subject"], requirements)
            if not subject_matches and row["sha"] not in confirmed_grep:
                suspicious_commits.append(
                    {
                        "sha": row["sha"],
                        "author": row["author"],
                        "timestamp": row["timestamp"],
                        "subject": row["subject"],
                        "reason": "requirement number appears only outside subject",
                    }
                )
                continue
            source = "grep" if subject_matches else "confirmed_grep"
            if source == "confirmed_grep":
                full_message = _commit_full_message(snapshot, row["sha"])
                matched_reqs = _resolve_confirmed_requirements(
                    confirmed_grep.get(row["sha"]),
                    full_message,
                    [],
                    [],
                    requirements,
                )
            else:
                matched_reqs = subject_matches
            if not matched_reqs:
                matched_reqs = list(requirements)
            files = _commit_files(snapshot, row["sha"], merge=False)
            if not files:
                continue
            entry: dict[str, Any] = {
                "sha": row["sha"],
                "repo": name,
                "source": source,
                "files": files,
                "parent": git(snapshot, "rev-parse", f"{row['sha']}^", check=False),
                "author": row["author"],
                "subject": row["subject"],
                "timestamp": row["timestamp"],
                "requirements": sorted(matched_reqs, key=int),
            }
            if source == "confirmed_grep":
                entry["confirmed_by"] = str(
                    getattr(args, "confirmed_by", "") or "trigger"
                )
                entry["confirmed_at"] = now_iso()
            direct_commits.append(entry)

        pending_suspected: list[dict[str, Any]] = []
        for sha in sorted(confirmed_suspected):
            ok, _ = git_ok(snapshot, "cat-file", "-e", f"{sha}^{{commit}}")
            if not ok:
                repo_row["errors"].append(f"confirmed suspected commit not found: {sha}")
                continue
            if any(item["sha"] == sha for item in direct_commits):
                continue
            files = _commit_files(snapshot, sha, merge=False)
            if not files:
                continue
            meta = _commit_meta(snapshot, sha)
            full_message = _commit_full_message(snapshot, sha)
            pending_suspected.append(
                {
                    "sha": sha,
                    "repo": name,
                    "files": files,
                    "parent": git(snapshot, "rev-parse", f"{sha}^", check=False),
                    "author": meta["author"],
                    "subject": meta["subject"],
                    "timestamp": meta["timestamp"],
                    "message": full_message,
                    "explicit": confirmed_suspected.get(sha),
                }
            )

        included_merge: list[dict[str, Any]] = []
        for row in sorted(
            merge_by_hash.values(), key=lambda item: (item["timestamp"], item["sha"])
        ):
            files = _commit_files(snapshot, row["sha"], merge=True)
            confirmed = row["sha"] in confirmed_merge
            candidate = {
                "repo": name,
                "sha": row["sha"],
                "author": row["author"],
                "timestamp": row["timestamp"],
                "subject": row["subject"],
                "conflict_resolution_files": files,
                "confirmed": confirmed,
                "included": False,
            }
            if confirmed and files:
                matched_reqs = _resolve_confirmed_requirements(
                    confirmed_merge.get(row["sha"]),
                    _commit_full_message(snapshot, row["sha"]),
                    files,
                    direct_commits,
                    requirements,
                )
                included_merge.append(
                    {
                        "sha": row["sha"],
                        "repo": name,
                        "source": "merge_conflict_resolution",
                        "files": files,
                        "author": row["author"],
                        "subject": row["subject"],
                        "timestamp": row["timestamp"],
                        "requirements": sorted(matched_reqs, key=int),
                        "confirmed_by": str(
                            getattr(args, "confirmed_by", "") or "trigger"
                        ),
                        "confirmed_at": now_iso(),
                    }
                )
                candidate["included"] = True
            repo_row["merge_candidates"].append(candidate)
            all_merge_candidates.append(candidate)

        for item in pending_suspected:
            matched_reqs = _resolve_confirmed_requirements(
                item["explicit"],
                item["message"],
                item["files"],
                [*direct_commits, *included_merge],
                requirements,
            )
            direct_commits.append(
                {
                    "sha": item["sha"],
                    "repo": name,
                    "source": "confirmed_suspected_fix",
                    "files": item["files"],
                    "parent": item["parent"],
                    "author": item["author"],
                    "subject": item["subject"],
                    "timestamp": item["timestamp"],
                    "requirements": sorted(matched_reqs, key=int),
                    "confirmed_by": str(
                        getattr(args, "confirmed_by", "") or "trigger"
                    ),
                    "confirmed_at": now_iso(),
                }
            )

        included_repo = [*direct_commits, *included_merge]
        included_files = {
            path for commit in included_repo for path in (commit.get("files") or [])
        }
        candidate_entries: list[dict[str, Any]] = []
        if included_repo:
            earliest_ts = min(int(item.get("timestamp") or 0) for item in included_repo)
        else:
            earliest_ts = 0
        if included_files:
            all_log = git(
                snapshot,
                "log",
                "--no-merges",
                "--format=%H%x1f%an%x1f%ct%x1f%s",
                check=False,
            )
            included_shas = {item["sha"] for item in included_repo}
            for row in _parse_git_log(all_log):
                if row["timestamp"] <= earliest_ts or row["sha"] in included_shas:
                    continue
                if _requirement_matches(row["subject"], requirements):
                    continue
                touched = set(_commit_files(snapshot, row["sha"], merge=False))
                overlap = sorted(touched & included_files)
                if overlap:
                    candidate_entries.append(
                        {
                            "repo": name,
                            "sha": row["sha"],
                            "author": row["author"],
                            "timestamp": row["timestamp"],
                            "subject": row["subject"],
                            "overlap": overlap,
                        }
                    )
        candidate_entries.sort(
            key=lambda item: (item["timestamp"], item["sha"]), reverse=True
        )
        repo_row["suspected_fix_candidates"] = candidate_entries
        all_suspected_candidates.extend(candidate_entries)
        repo_row["suspicious_commits"] = suspicious_commits
        for row in suspicious_commits:
            all_suspicious.append({**row, "repo": name})
        repo_row["included_commits"] = included_repo
        repo_row["status"] = "hit" if included_repo else "not_found"
        if repo_row["errors"]:
            errors.extend(f"{name}: {message}" for message in repo_row["errors"])
        scan_repos.append(repo_row)
        change_commits.extend(included_repo)

    if errors:
        failed_summary = {
            "repos": len(business_repos),
            "hit_repos": sum(1 for repo in scan_repos if repo["status"] == "hit"),
            "not_found_repos": sum(
                1 for repo in scan_repos if repo["status"] == "not_found"
            ),
            "commits": len({str(item["sha"]) for item in change_commits}),
            "files": len(
                {
                    (str(item["repo"]), str(path))
                    for item in change_commits
                    for path in item.get("files") or []
                }
            ),
            "suspicious_commits": len(all_suspicious),
            "merge_candidates": len(all_merge_candidates),
            "unconfirmed_merge_candidates": sum(
                1 for item in all_merge_candidates if not item.get("included")
            ),
            "suspected_fix_candidates": len(all_suspected_candidates),
        }
        failed_scan = {
            "schema_version": SCHEMA_VERSION,
            "status": "failed",
            "generated_at": now_iso(),
            "requirements": requirements,
            "repos": scan_repos,
            "summary": failed_summary,
            "errors": errors,
        }
        write_json(run_dir / "scan.json", failed_scan)
        stale_change_set = run_dir / "change-set.json"
        try:
            stale_change_set.unlink(missing_ok=True)
        except OSError:
            pass
        def _mutate(fresh: dict[str, Any]) -> None:
            fresh["scan_status"] = "failed"
            fresh.pop("change_set", None)

        update_run_manifest(run_dir, _mutate)
        return {
            "ok": False,
            "status": "failed",
            "run_id": manifest.get("run_id"),
            "scan": str(run_dir / "scan.json"),
            "summary": failed_summary,
            "errors": errors,
        }

    change_commits.sort(
        key=lambda item: (
            int(item.get("timestamp") or 0),
            str(item.get("sha") or ""),
            str(item.get("repo") or ""),
        )
    )
    if not change_commits:
        data = {
            "schema_version": SCHEMA_VERSION,
            "status": "not_found",
            "generated_at": now_iso(),
            "requirements": requirements,
            "repos": scan_repos,
            "summary": {
                "changed_repos": 0,
                "commits": 0,
                "files": 0,
                "suspicious_commits": len(all_suspicious),
                "merge_candidates": len(all_merge_candidates),
                "suspected_fix_candidates": len(all_suspected_candidates),
            },
            "errors": errors,
        }
        write_json(run_dir / "scan.json", data)
        stale_change_set = run_dir / "change-set.json"
        try:
            stale_change_set.unlink(missing_ok=True)
        except OSError:
            pass
        def _mutate(fresh: dict[str, Any]) -> None:
            fresh["scan_status"] = "not_found"
            fresh.pop("change_set", None)

        update_run_manifest(run_dir, _mutate)
        return {
            "ok": False,
            "status": "not_found",
            "run_id": manifest.get("run_id"),
            "scan": str(run_dir / "scan.json"),
            "summary": data["summary"],
            "errors": errors
            or [
                "未在已核验的业务仓库快照中找到可纳入的关联提交；"
                "如存在待确认提交，请使用 --confirmed-* 确认后重试"
            ],
        }

    file_map: dict[tuple[str, str], dict[str, Any]] = {}
    for commit in change_commits:
        for path in commit.get("files") or []:
            key = (str(commit["repo"]), str(path))
            row = file_map.setdefault(
                key,
                {
                    "repo": key[0],
                    "path": key[1],
                    "commits": [],
                },
            )
            if commit["sha"] not in row["commits"]:
                row["commits"].append(commit["sha"])
    files_payload = [
        {
            "repo": repo_name,
            "path": path,
            "commits": sorted(row["commits"]),
        }
        for (repo_name, path), row in sorted(file_map.items())
    ]

    context_files: list[dict[str, str]] = []
    snapshots = {
        str(repo.get("name")): str(repo.get("snapshot_sha") or "")
        for repo in business_repos
    }
    for token in getattr(args, "dependency", None) or []:
        repo_name, separator, raw_path = str(token).partition(":")
        if not separator or repo_name not in snapshots or not raw_path:
            raise ReviewError("--dependency must be <business-repo>:<path>")
        repo_row = next(
            repo for repo in business_repos if repo.get("name") == repo_name
        )
        snapshot = Path(str(repo_row.get("snapshot_path") or ""))
        try:
            dependency_path = resolve_snapshot_relative_path(
                snapshot,
                raw_path,
                label="--dependency path",
            )
        except (ValueError, OSError) as exc:
            raise ReviewError(str(exc)) from exc
        if not dependency_path.is_file():
            path = raw_path
            raise ReviewError(f"dependency not found in snapshot: {repo_name}:{path}")
        path = dependency_path.relative_to(snapshot.resolve()).as_posix()
        context_files.append({"repo": repo_name, "path": path})

    repo_order = [str(repo.get("name")) for repo in business_repos]
    change_set = {
        "schema_version": SCHEMA_VERSION,
        "run_id": manifest["run_id"],
        "requirements": requirements,
        "repo_order": repo_order,
        "snapshot": {
            "repos": {
                str(repo.get("name")): str(repo.get("snapshot_sha") or "")
                for repo in manifest.get("repos") or []
                if isinstance(repo, dict)
            }
        },
        "commits": change_commits,
        "files": files_payload,
        "merge_candidates": all_merge_candidates,
        "suspicious_commits": all_suspicious,
        "suspected_fix_candidates": all_suspected_candidates,
        "context_files": context_files,
        "errors": errors,
    }
    write_json(run_dir / "change-set.json", change_set)
    unique_shas = {str(item["sha"]) for item in change_commits}
    unique_files = {(str(item["repo"]), str(path)) for item in change_commits for path in item["files"]}
    summary = {
        "repos": len(business_repos),
        "hit_repos": sum(1 for repo in scan_repos if repo["status"] == "hit"),
        "not_found_repos": sum(1 for repo in scan_repos if repo["status"] == "not_found"),
        "commits": len(unique_shas),
        "files": len(unique_files),
        "suspicious_commits": len(all_suspicious),
        "merge_candidates": len(all_merge_candidates),
        "unconfirmed_merge_candidates": sum(
            1 for item in all_merge_candidates if not item.get("included")
        ),
        "suspected_fix_candidates": len(all_suspected_candidates),
    }
    scan_data = {
        "schema_version": SCHEMA_VERSION,
        "status": "ok",
        "generated_at": now_iso(),
        "requirements": requirements,
        "repos": scan_repos,
        "summary": summary,
        "errors": errors,
    }
    write_json(run_dir / "scan.json", scan_data)
    def _mutate(fresh: dict[str, Any]) -> None:
        fresh["scan_status"] = "ok"
        fresh["change_set"] = str(run_dir / "change-set.json")

    _sync_manifest_in_place(manifest, update_run_manifest(run_dir, _mutate))
    return {
        "ok": True,
        "status": "ok",
        "run_id": manifest.get("run_id"),
        "scan": str(run_dir / "scan.json"),
        "change_set": str(run_dir / "change-set.json"),
        "summary": summary,
    }


def _extract_requirement_tokens(name: str) -> list[str]:
    leading: list[str] = []
    for segment in Path(name).stem.split("-"):
        if segment.isdigit():
            leading.append(str(int(segment)))
        else:
            break
    return leading


def _sanitize_title(raw: str, requirements: list[str]) -> str:
    text = re.sub(r"^#+\s*", "", raw.strip())
    req_alt = "|".join(re.escape(item) for item in requirements) if requirements else r"\d+"
    text = re.sub(
        rf"^(?:#?(?:{req_alt})(?:\s*[-—、/,，]\s*#?(?:{req_alt}))*\s*[-—:：|｜]*\s*)+",
        "",
        text,
    )
    text = re.sub(
        r"阶段[一二三四五1-5][\-—\s]*(?:需求澄清|UI设计|UI文档|技术方案|测试用例)(?:文档)?",
        "",
        text,
    )
    text = text.strip(" \t\r\n-—:：|｜·")
    if not text or text in {"需求澄清", "UI设计", "技术方案", "测试用例"}:
        return ""
    return text


def _title_hint_from_doc(front: dict[str, Any], body: str, requirements: list[str]) -> str:
    raw_title = str(front.get("title") or "").strip()
    if raw_title:
        cleaned = _sanitize_title(raw_title, requirements)
        if cleaned:
            return cleaned
    for line in body.splitlines():
        match = re.match(r"^#\s+(.+?)\s*$", line.strip())
        if match:
            cleaned = _sanitize_title(match.group(1), requirements)
            if cleaned:
                return cleaned
            break
    return ""


def _source_values(front: dict[str, Any]) -> tuple[list[str], list[str]]:
    raw = front.get("source")
    if raw is None:
        return [], []
    errors: list[str] = []
    if isinstance(raw, str):
        values = [raw.strip()] if raw.strip() else []
    elif isinstance(raw, list):
        values = []
        for index, item in enumerate(raw):
            if isinstance(item, str) and item.strip():
                values.append(item.strip())
            else:
                errors.append(f"source[{index}] must be a non-empty string")
    else:
        return [], ["source must be a string or string array"]
    return values, errors


def _resolve_source_path(snapshot: Path, doc_rel: str, raw: str) -> str | None:
    normalized = raw.replace("\\", "/").strip()
    if (
        not normalized
        or normalized.startswith("/")
        or re.match(r"^[A-Za-z]:", normalized)
    ):
        return None
    doc_path = Path(doc_rel)
    candidates: list[str] = []
    for candidate in (
        normalized,
        (doc_path.parent / normalized).as_posix(),
        f"docs/源需求/{normalized}",
        f"docs/源需求/{Path(normalized).name}",
    ):
        clean = candidate.replace("\\", "/").lstrip("./")
        if clean and clean not in candidates:
            candidates.append(clean)
    root = snapshot.resolve()
    for candidate in candidates:
        target = (snapshot / candidate).resolve()
        if root not in target.parents and target != root:
            continue
        if target.is_file():
            return target.relative_to(root).as_posix()
    return None


def cmd_index_docs(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = run_dir_arg(args.run)
    manifest = load_run(run_dir)
    requirements = manifest_requirements(manifest)
    req_set = set(requirements)
    snapshot, snapshot_sha = _snapshot_for(manifest, "sekeuitest")
    docs_root = snapshot / "docs"
    if not docs_root.is_dir():
        raise ReviewError(f"docs directory not found in sekeuitest snapshot: {docs_root}")

    documents: list[dict[str, Any]] = []
    anomalies: list[dict[str, Any]] = []
    for path in sorted(docs_root.rglob("*.md")):
        rel_docs = path.relative_to(docs_root)
        if is_excluded_doc(rel_docs):
            continue
        rel_repo = path.relative_to(snapshot).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        front, body = parse_front_matter(text)
        stage = doc_stage_from_name(path.name, front)
        reqs, req_errors = strict_requirement_list(front.get("requirements"))
        filename_reqs = _extract_requirement_tokens(path.name)
        filename_overlap = bool(set(filename_reqs) & req_set)
        if stage is None:
            if filename_overlap:
                anomalies.append(
                    {
                        "path": rel_repo,
                        "type": "stage_out_of_scope_or_unrecognized",
                        "filename_requirements": filename_reqs,
                        "requirements": reqs,
                        "errors": req_errors,
                    }
                )
            continue
        placeholders = bool(reqs) and all(value in {"0000", "0001"} for value in reqs)
        if req_errors or not reqs or placeholders:
            if filename_overlap or req_errors:
                anomalies.append(
                    {
                        "path": rel_repo,
                        "type": "invalid_front_matter_requirements",
                        "stage": stage,
                        "filename_requirements": filename_reqs,
                        "requirements_raw": front.get("requirements"),
                        "errors": req_errors
                        or (["placeholder requirements"] if placeholders else []),
                    }
                )
            continue
        if not req_set.intersection(reqs):
            continue
        source_values, source_errors = _source_values(front)
        if source_errors:
            raise ReviewError(
                f"invalid source reference in {rel_repo}: " + "; ".join(source_errors)
            )
        resolved_sources: list[str] = []
        unresolved_sources: list[str] = []
        for raw in source_values:
            resolved = _resolve_source_path(snapshot, rel_repo, raw)
            if resolved:
                if resolved not in resolved_sources:
                    resolved_sources.append(resolved)
            else:
                unresolved_sources.append(raw)
        if unresolved_sources:
            raise ReviewError(
                f"referenced source document not found or unreadable: {rel_repo}: "
                + ", ".join(unresolved_sources)
            )
        if filename_reqs and sorted(set(filename_reqs), key=int) != reqs:
            anomalies.append(
                {
                    "path": rel_repo,
                    "type": "filename_front_matter_mismatch",
                    "filename_requirements": filename_reqs,
                    "requirements": reqs,
                    "errors": [],
                }
            )
        title_hint = ""
        if stage == STAGES[0] and len(reqs) == 1:
            title_hint = _title_hint_from_doc(front, body, reqs)
        documents.append(
            {
                "stage": stage,
                "name": path.name,
                "path": rel_repo,
                "requirements": reqs,
                "title_hint": title_hint,
                "source_refs": resolved_sources,
                "blob_sha": git(snapshot, "rev-parse", f"{snapshot_sha}:{rel_repo}", check=False),
            }
        )

    if not documents:
        raise ReviewError(
            "no stage 1-4 documents matched target requirements in sekeuitest snapshot; abort without report"
        )
    documents.sort(key=lambda item: (STAGES.index(item["stage"]), item["path"]))

    source_map: dict[str, set[str]] = {}
    for doc in documents:
        for source_path in doc.get("source_refs") or []:
            source_map.setdefault(source_path, set()).update(doc["requirements"])
    source_documents = []
    for source_path in sorted(source_map):
        source_documents.append(
            {
                "name": Path(source_path).name,
                "path": source_path,
                "requirements": sorted(source_map[source_path], key=int),
                "sha256": sha256_file(snapshot / source_path),
            }
        )

    title_hints: dict[str, str] = {}
    for doc in documents:
        if doc["stage"] != STAGES[0] or len(doc["requirements"]) != 1:
            continue
        req = doc["requirements"][0]
        if req not in title_hints and doc.get("title_hint"):
            title_hints[req] = doc["title_hint"]

    documents_public = [
        {
            "stage": doc["stage"],
            "name": doc["name"],
            "path": doc["path"],
            "requirements": doc["requirements"],
        }
        for doc in documents
    ]
    scope_groups = _derive_scope_groups(documents_public)
    end_bucket, module_bucket = _scope_bucket(scope_groups)
    manifest_source_documents = [
        {
            "name": doc["name"],
            "path": doc["path"],
            "requirements": doc["requirements"],
        }
        for doc in source_documents
    ]
    report_root = str(
        (manifest.get("sekeuitest") or {}).get("report_root") or "docs/审查报告"
    )

    def _mutate(fresh: dict[str, Any]) -> None:
        scope = fresh.get("scope")
        if not isinstance(scope, dict):
            scope = {}
            fresh["scope"] = scope
        scope["end"] = end_bucket
        scope["module"] = module_bucket
        scope["scope_groups"] = scope_groups
        fresh["documents"] = documents_public
        fresh["source_documents"] = manifest_source_documents
        _set_manifest_path(
            fresh,
            "report_bucket",
            f"{report_root}/{end_bucket}/{module_bucket}",
        )

    update_run_manifest(run_dir, _mutate)
    summary = {
        "documents": len(documents),
        "source_documents": len(source_documents),
        "stages": len({doc["stage"] for doc in documents}),
        "end": end_bucket,
        "module": module_bucket,
        "scope_groups": scope_groups,
        "anomalies": len(anomalies),
    }
    data = {
        "schema_version": SCHEMA_VERSION,
        "status": "ok",
        "generated_at": now_iso(),
        "requirements": requirements,
        "documents": documents_public,
        "source_documents": [
            {
                "name": doc["name"],
                "path": doc["path"],
                "requirements": doc["requirements"],
                "sha256": doc["sha256"],
            }
            for doc in source_documents
        ],
        "scope_groups": scope_groups,
        "title_hints": title_hints,
        "anomalies": anomalies,
        "summary": summary,
    }
    write_json(run_dir / "docs-index.json", data)
    updated = update_run_manifest(run_dir, _mutate)
    return {
        "ok": True,
        "run_id": manifest.get("run_id"),
        "docs_index": str(run_dir / "docs-index.json"),
        "scope": updated["scope"],
        "summary": summary,
    }


def config_sekeuitest_path(manifest: dict[str, Any]) -> str:
    repo = _repo_by_name(manifest, "sekeuitest")
    path = str(repo.get("path") or "")
    return path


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
            text = _extract_docx(path)
            return (text, "ok") if text.strip() else ("", "no_text_or_scanned")
        except ReviewError as exc:
            return "", f"parse_failed: {exc}"
        except Exception as exc:
            return "", f"parse_failed: {exc}"
    if suffix == ".pdf":
        return _extract_pdf(path)
    if suffix in {".md", ".txt", ".rst", ".csv"}:
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        return (text, "ok") if text.strip() else ("", "empty")
    return "", "unsupported_format"


def cmd_source_text(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = run_dir_arg(args.run)
    manifest = load_run(run_dir)
    snapshot, _ = _snapshot_for(manifest, "sekeuitest")
    targets: list[str] = []
    if getattr(args, "path", None):
        targets = [str(item).replace("\\", "/") for item in args.path]
    elif (run_dir / "docs-index.json").is_file():
        docs = read_json(run_dir / "docs-index.json")
        for item in docs.get("source_documents") or []:
            if isinstance(item, dict) and item.get("path"):
                targets.append(str(item["path"]))
    targets = sorted(set(targets))
    output_dir = run_dir / "logs" / "source-text"
    output_dir.mkdir(parents=True, exist_ok=True)
    records = []
    combined: list[str] = []
    errors: list[str] = []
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
        if status != "ok":
            errors.append(f"source document unreadable ({status}): {rel_path}")
    index_data = {
        "schema_version": SCHEMA_VERSION,
        "run_id": manifest.get("run_id", ""),
        "generated_at": now_iso(),
        "items": records,
    }
    write_json(output_dir / "index.json", index_data)
    write_text(output_dir / "all-sources.txt", "\n".join(combined))
    if getattr(args, "output", None):
        write_text(Path(args.output).expanduser().resolve(), "\n".join(combined))
    return {
        "ok": not errors,
        "run_id": manifest.get("run_id"),
        "source_text_index": str(output_dir / "index.json"),
        "items": records,
        "errors": errors,
    }


def cmd_execute_ut(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = run_dir_arg(args.run)
    manifest = load_run(run_dir)
    if not _require_requested(manifest, "ut"):
        return {
            "ok": True,
            "run_id": manifest.get("run_id"),
            "status": "SKIPPED_BY_USER",
            "message": _skipped_extension_message(manifest, "ut"),
        }
    config = load_config(getattr(args, "config", None))
    change_set_path = run_dir / "change-set.json"
    if not change_set_path.is_file():
        raise ReviewError("change-set.json not found; run scan before execute-ut")
    change_set = read_json(change_set_path)
    timeout = getattr(args, "timeout", None)
    if timeout is None:
        timeout = _execution_config(config, "ut").get("timeoutSeconds", 1800)
    if not isinstance(timeout, int) or not 30 <= timeout <= 14400:
        raise ReviewError("UT timeout must be an integer between 30 and 14400 seconds")
    secrets = _collect_run_redaction_secrets(manifest, config)
    result = run_ut_execution(
        run_dir,
        manifest,
        change_set,
        timeout=timeout,
        extra_secrets=secrets,
    )
    result_path = _persist_extension_result(
        run_dir,
        manifest,
        "ut",
        result,
        extra_secrets=secrets,
    )
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    modules = data.get("modules") if isinstance(data.get("modules"), list) else []
    return {
        "ok": True,
        "run_id": manifest.get("run_id"),
        "status": result.get("status"),
        "message": result.get("message") or "",
        "progress": result.get("progress"),
        "modules": len(modules),
        "ut_result": str(result_path),
    }


def cmd_discover_api(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = run_dir_arg(args.run)
    manifest = load_run(run_dir)
    if not _require_requested(manifest, "tc"):
        return {
            "ok": True,
            "run_id": manifest.get("run_id"),
            "status": "SKIPPED_BY_USER",
            "message": _skipped_extension_message(manifest, "tc"),
        }
    config = load_config(getattr(args, "config", None))
    secrets = _collect_run_redaction_secrets(manifest, config)
    snapshot, _ = _snapshot_for(manifest, "sekeuitest")
    try:
        environment = load_tc_environment(
            snapshot,
            _tc_test_db_path(config),
            profile=_tc_profile(config),
            require_app=run_requires_app(run_dir),
            credentials_path=_tc_credentials_path(config),
            profile_config_path=_resolve_tc_profile_config_file(snapshot, manifest, config),
        )
    except TcEnvironmentError as exc:
        detail = redact_sensitive_text(str(exc), extra_secrets=secrets)
        return _write_tc_blocked(
            run_dir,
            manifest,
            f"TC_ENV_INVALID：{detail}",
            extra_secrets=secrets,
        )
    try:
        capability_manifest = discover_api_capabilities(manifest, snapshot, environment)
    except Exception as exc:
        detail = redact_sensitive_text(str(exc), extra_secrets=secrets)
        return _write_tc_blocked(
            run_dir,
            manifest,
            f"TC_API_DISCOVERY_FAILED：{type(exc).__name__}: {detail}",
            extra_secrets=secrets,
        )

    sanitized = redact_sensitive_value(capability_manifest, extra_secrets=secrets)
    output = run_dir / "api-capabilities.json"
    write_json(output, sanitized)
    update_run_manifest(
        run_dir,
        lambda fresh: _set_manifest_path(fresh, "api_capabilities", str(output)),
    )
    return {
        "ok": True,
        "run_id": manifest.get("run_id"),
        "status": "READY",
        "api_capabilities": str(output),
        "summary": summarize_capability_manifest(sanitized),
    }


_TC_PLAN_PATH_KEYS = ("tc_plan", "tc_plan_sha256", "tc_plan_generated_at")


def _clear_tc_plan_artifacts(
    run_dir: Path,
    manifest: dict[str, Any],
    *,
    remove_result: bool,
) -> None:
    try:
        (run_dir / "tc-plan.json").resolve().unlink(missing_ok=True)
    except OSError:
        pass
    paths = manifest.get("paths")
    if isinstance(paths, dict):
        for key in _TC_PLAN_PATH_KEYS:
            paths.pop(key, None)
    if remove_result:
        try:
            (run_dir / "tc-result.json").resolve().unlink(missing_ok=True)
        except OSError:
            pass
        if isinstance(paths, dict):
            paths.pop("tc_result", None)


def _reset_tc_plan_for_prepare(
    run_dir: Path,
    manifest: dict[str, Any],
    *,
    preserve_result: bool = False,
) -> None:
    def _mutate(fresh: dict[str, Any]) -> None:
        execution = fresh.get("execution")
        if not isinstance(execution, dict):
            execution = {}
            fresh["execution"] = execution
        current = (
            dict(execution.get("tc"))
            if isinstance(execution.get("tc"), dict)
            else {}
        )
        if preserve_result:
            result_file = run_dir / "tc-result.json"
            if result_file.is_file():
                backup_dir = run_dir / "logs"
                backup_dir.mkdir(parents=True, exist_ok=True)
                stamp = time.strftime("%Y%m%d-%H%M%S")
                shutil.copyfile(
                    result_file,
                    backup_dir / f"tc-result.before-prepare-retry-{stamp}.json",
                )
        else:
            _clear_tc_plan_artifacts(run_dir, fresh, remove_result=True)
            for key in ("message", "progress", "evidence"):
                current.pop(key, None)
        current["requested"] = True
        current["requestSource"] = str(current.get("requestSource") or "default")
        current["status"] = "PENDING"
        execution["tc"] = current

    _sync_manifest_in_place(manifest, update_run_manifest(run_dir, _mutate))


def _mark_tc_completed_with_message(run_dir: Path, message: str) -> None:
    def _mutate(fresh: dict[str, Any]) -> None:
        execution = fresh.get("execution")
        if not isinstance(execution, dict):
            execution = {}
            fresh["execution"] = execution
        tc_state = (
            dict(execution.get("tc"))
            if isinstance(execution.get("tc"), dict)
            else {}
        )
        tc_state["status"] = "COMPLETED"
        tc_state["message"] = str(message)[:4000]
        execution["tc"] = tc_state

    update_run_manifest(run_dir, _mutate)


def _block_tc_gate(
    run_dir: Path,
    manifest: dict[str, Any],
    message: str,
    secrets: Sequence[str],
) -> dict[str, Any]:
    def _mutate(fresh: dict[str, Any]) -> None:
        _clear_tc_plan_artifacts(run_dir, fresh, remove_result=True)

    update_run_manifest(run_dir, _mutate)
    return _write_tc_blocked(
        run_dir,
        manifest,
        message,
        extra_secrets=secrets,
    )


def _load_verified_tc_plan(
    run_dir: Path,
    manifest: dict[str, Any],
    *,
    allow_completed: bool = False,
) -> tuple[dict[str, Any] | None, str | None]:
    execution = manifest.get("execution")
    execution = execution if isinstance(execution, dict) else {}
    tc_state = execution.get("tc")
    tc_state = tc_state if isinstance(tc_state, dict) else {}
    current_status = str(tc_state.get("status") or "").strip().upper()
    allowed_statuses = {"PENDING", "COMPLETED"} if allow_completed else {"PENDING"}
    if current_status not in allowed_statuses:
        return None, (
            "TC_PLAN_INVALID：execution.tc.status 必须为 PENDING，"
            f"当前为 {current_status or 'missing'}。"
        )
    paths = manifest.get("paths")
    paths = paths if isinstance(paths, dict) else {}
    if not str(paths.get("tc_plan") or "").strip():
        return None, "TC_PLAN_INVALID：manifest 缺少 paths.tc_plan。"
    try:
        plan_path = _tc_plan_path_for_run(run_dir, manifest)
    except ReviewError as exc:
        return None, f"TC_PLAN_INVALID：{exc}"
    expected_sha = str(paths.get("tc_plan_sha256") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        return None, (
            "TC_PLAN_STALE：manifest 缺少有效的 paths.tc_plan_sha256，"
            "请重新运行 prepare-tc-plan。"
        )
    expected_generated = str(paths.get("tc_plan_generated_at") or "").strip()
    if not expected_generated:
        return None, (
            "TC_PLAN_STALE：manifest 缺少 paths.tc_plan_generated_at，"
            "请重新运行 prepare-tc-plan。"
        )
    if not plan_path.is_file():
        return None, "TC_PLAN_INVALID：tc-plan.json 不存在，请重新运行 prepare-tc-plan。"
    try:
        actual_sha = sha256_file(plan_path)
    except OSError as exc:
        return None, f"TC_PLAN_INVALID：无法读取 tc-plan.json：{type(exc).__name__}"
    if actual_sha != expected_sha:
        return None, (
            "TC_PLAN_STALE：tc-plan.json 摘要与 manifest 不一致，"
            "请重新运行 prepare-tc-plan。"
        )
    try:
        plan = load_tc_plan(run_dir, plan_path)
    except (TcPlanError, ValueError, OSError) as exc:
        return None, f"TC_PLAN_INVALID：{exc}"
    if str(plan.get("generatedAt") or "").strip() != expected_generated:
        return None, (
            "TC_PLAN_STALE：tc-plan.json generatedAt 与 manifest 不一致，"
            "请重新运行 prepare-tc-plan。"
        )
    return plan, None


def cmd_prepare_tc_plan(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = run_dir_arg(args.run)
    manifest = load_run(run_dir)
    if not _require_requested(manifest, "tc"):
        return {
            "ok": True,
            "run_id": manifest.get("run_id"),
            "status": "SKIPPED_BY_USER",
            "message": _skipped_extension_message(manifest, "tc"),
        }
    preserve_result = bool(getattr(args, "retry", False))
    if preserve_result:
        result_check = run_dir / "tc-result.json"
        if not result_check.is_file():
            return {
                "ok": False,
                "run_id": manifest.get("run_id"),
                "status": "BLOCKED",
                "message": "TC_PLAN_INVALID：--retry 需要先存在上一轮 tc-result.json。",
            }
    _reset_tc_plan_for_prepare(run_dir, manifest, preserve_result=preserve_result)

    def _block_prepare(
        run_dir: Path,
        manifest: dict[str, Any],
        message: str,
        *,
        extra_secrets: Sequence[str] = (),
    ) -> dict[str, Any]:
        if not preserve_result:
            return _write_tc_blocked(run_dir, manifest, message, extra_secrets=extra_secrets)
        # Preserve previous tc-result.json and keep manifest execution.tc COMPLETED
        _mark_tc_completed_with_message(run_dir, message)
        return {
            "ok": False,
            "run_id": manifest.get("run_id"),
            "status": "BLOCKED",
            "message": f"{str(message)[:3900]}（已保留上一轮 tc-result.json 未改动）",
        }

    config = load_config(getattr(args, "config", None))
    secrets = _collect_run_redaction_secrets(manifest, config)
    docs_path = run_dir / "docs-index.json"
    if not docs_path.is_file():
        return _block_prepare(
            run_dir,
            manifest,
            "TC_DOCS_INDEX_MISSING：docs-index.json 不存在，请先运行 index-docs。",
            extra_secrets=secrets,
        )
    docs_index = read_json(docs_path)
    if docs_index.get("status") != "ok":
        return _block_prepare(
            run_dir,
            manifest,
            "TC_DOCS_INDEX_INVALID：docs-index.json 状态不是 ok。",
            extra_secrets=secrets,
        )
    requirements = manifest_requirements(manifest)
    stage4_docs = _stage4_documents(docs_index)
    if not stage4_docs:
        return _block_prepare(
            run_dir,
            manifest,
            "STAGE4_DOC_NOT_FOUND：未定位到目标需求的阶段四测试用例文档。",
            extra_secrets=secrets,
        )

    snapshot, _ = _snapshot_for(manifest, "sekeuitest")
    parsed = parse_stage4_documents(snapshot, stage4_docs, requirements)
    write_json(
        run_dir / "stage4-validation.json",
        redact_sensitive_value(parsed, extra_secrets=secrets),
    )
    update_run_manifest(
        run_dir,
        lambda fresh: _set_manifest_path(
            fresh,
            "stage4_validation",
            str(run_dir / "stage4-validation.json"),
        ),
    )
    if not parsed.get("valid"):
        message = _validation_error_message(parsed.get("errors") or [])
        return _block_prepare(
            run_dir,
            manifest,
            message,
            extra_secrets=secrets,
        )

    template = build_actions_template(parsed)
    if getattr(args, "emit_actions_template", None):
        template_path = Path(args.emit_actions_template).expanduser().resolve()
        write_json(template_path, redact_sensitive_value(template, extra_secrets=secrets))
        update_run_manifest(
            run_dir,
            lambda fresh: _set_manifest_path(
                fresh, "tc_actions_template", str(template_path)
            ),
        )
        return {
            "ok": True,
            "run_id": manifest.get("run_id"),
            "status": "TEMPLATE_READY",
            "template": str(template_path),
            "caseCount": len(parsed.get("cases") or []),
        }

    actions_path = getattr(args, "actions", None)
    if not parsed.get("cases"):
        action_payload: Any = template
    elif not actions_path:
        raise ReviewError("--actions is required when stage-4 documents contain cases")
    else:
        try:
            action_payload = load_json_file(Path(actions_path).expanduser().resolve())
        except ValueError as exc:
            return _block_prepare(
                run_dir,
                manifest,
                f"TC_PLAN_INVALID：{redact_sensitive_text(str(exc), extra_secrets=secrets)}",
                extra_secrets=secrets,
            )

    run_id = str(manifest.get("run_id") or run_dir.name)
    try:
        plan = compile_tc_plan(
            parsed=parsed,
            actions_payload=action_payload,
            run_id=run_id,
            requirement_key_value="-".join(requirements),
            generated_at=now_iso(),
            object_prefix=f"RV6-{run_id}-",
            session_name=f"rv6-{run_id}",
        )
    except (TypeError, ValueError) as exc:
        return _block_prepare(
            run_dir,
            manifest,
            f"TC_PLAN_INVALID：{redact_sensitive_text(str(exc), extra_secrets=secrets)}",
            extra_secrets=secrets,
        )
    plan_errors = validate_compiled_plan(plan, parsed)
    if not plan_errors:
        plan_errors = validate_compiled_plan_actions(plan)
    if plan_errors:
        return _block_prepare(
            run_dir,
            manifest,
            "TC_PLAN_INVALID：" + "；".join(plan_errors),
            extra_secrets=secrets,
        )

    plan_path = run_dir / "tc-plan.json"
    write_json(plan_path, redact_sensitive_value(plan, extra_secrets=secrets))
    stale_result = run_dir / "tc-result.json"
    if stale_result.exists() and not preserve_result:
        stale_result.unlink()

    def _mutate_plan(fresh: dict[str, Any]) -> None:
        execution = fresh.get("execution")
        if not isinstance(execution, dict):
            execution = {}
            fresh["execution"] = execution
        current = execution.get("tc")
        current = current if isinstance(current, dict) else {}
        execution["tc"] = {
            "requested": True,
            "requestSource": str(current.get("requestSource") or "default"),
            "status": "PENDING",
        }
        _set_manifest_path(fresh, "tc_plan", str(plan_path))
        _set_manifest_path(fresh, "tc_plan_sha256", sha256_file(plan_path))
        _set_manifest_path(
            fresh, "tc_plan_generated_at", str(plan.get("generatedAt") or "")
        )

    update_run_manifest(run_dir, _mutate_plan)
    return {
        "ok": True,
        "run_id": run_id,
        "status": "READY",
        "tc_plan": str(plan_path),
        "stage4Docs": len(plan.get("documents") or []),
        "plannedCases": len(plan.get("cases") or []),
    }


def cmd_execute_tc(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = run_dir_arg(args.run)
    manifest = load_run(run_dir)
    if not _require_requested(manifest, "tc"):
        return {
            "ok": True,
            "run_id": manifest.get("run_id"),
            "status": "SKIPPED_BY_USER",
            "message": _skipped_extension_message(manifest, "tc"),
        }
    config = load_config(getattr(args, "config", None))
    secrets = _collect_run_redaction_secrets(manifest, config)
    retry_blocked = bool(getattr(args, "retry_blocked", False))

    def _block_execute_tc(run_dir: Path, manifest: dict[str, Any], message: str, secrets: Sequence[str]) -> dict[str, Any]:
        if retry_blocked:
            _mark_tc_completed_with_message(run_dir, message)
            return {
                "ok": False,
                "run_id": manifest.get("run_id"),
                "status": "BLOCKED",
                "message": f"{str(message)[:3900]}（已保留上一轮 tc-result.json 未改动）",
            }
        return _block_tc_gate(run_dir, manifest, message, secrets)

    workers_cap = getattr(args, "workers", None)
    if workers_cap is not None and (
        isinstance(workers_cap, bool)
        or not isinstance(workers_cap, int)
        or workers_cap < 1
    ):
        return _block_execute_tc(
            run_dir,
            manifest,
            "TC_WORKERS_INVALID：--workers 必须是大于等于 1 的整数。",
            secrets,
        )

    try:
        case_timeout = _tc_case_timeout(config, getattr(args, "timeout", None))
        browser_command = _tc_browser_command(config)
    except ReviewError as exc:
        return _block_execute_tc(
            run_dir,
            manifest,
            f"TC_CONFIG_INVALID：{redact_sensitive_text(str(exc), extra_secrets=secrets)}",
            secrets,
        )

    if retry_blocked and not (run_dir / "tc-result.json").is_file():
        return {
            "ok": False,
            "run_id": manifest.get("run_id"),
            "status": "BLOCKED",
            "message": "RETRY_BLOCKED_NO_RESULT：缺少上一轮 tc-result.json，不能执行 --retry-blocked。",
        }
    plan, plan_error = _load_verified_tc_plan(run_dir, manifest, allow_completed=retry_blocked)
    if plan_error:
        if retry_blocked:
            return {
                "ok": False,
                "run_id": manifest.get("run_id"),
                "status": "BLOCKED",
                "message": redact_sensitive_text(plan_error, extra_secrets=secrets),
            }
        return _block_execute_tc(
            run_dir,
            manifest,
            redact_sensitive_text(plan_error, extra_secrets=secrets),
            secrets,
        )
    assert plan is not None
    paths = manifest.get("paths") if isinstance(manifest.get("paths"), dict) else {}

    capabilities_path = Path(
        str(paths.get("api_capabilities") or run_dir / "api-capabilities.json")
    )
    if not capabilities_path.is_file() and retry_blocked:
        return {
            "ok": False,
            "run_id": manifest.get("run_id"),
            "status": "BLOCKED",
            "message": "TC_API_CAPABILITIES_MISSING：api-capabilities.json 不存在，请先运行 discover-api。",
        }
    if not capabilities_path.is_file():
        return _block_execute_tc(
            run_dir,
            manifest,
            "TC_API_CAPABILITIES_MISSING：api-capabilities.json 不存在，请先运行 discover-api。",
            secrets,
        )
    try:
        capabilities = read_json(capabilities_path)
    except ReviewError as exc:
        return _block_execute_tc(
            run_dir,
            manifest,
            f"TC_API_CAPABILITIES_INVALID：{redact_sensitive_text(str(exc), extra_secrets=secrets)}",
            secrets,
        )
    if not isinstance(capabilities, dict):
        return _block_execute_tc(
            run_dir,
            manifest,
            "TC_API_CAPABILITIES_INVALID：api-capabilities.json 顶层必须是对象。",
            secrets,
        )

    snapshot, _ = _snapshot_for(manifest, "sekeuitest")
    try:
        environment = load_tc_environment(
            snapshot,
            _tc_test_db_path(config),
            profile=_tc_profile(config),
            require_app=run_requires_app(run_dir),
            credentials_path=_tc_credentials_path(config),
            profile_config_path=_resolve_tc_profile_config_file(snapshot, manifest, config),
        )
    except TcEnvironmentError as exc:
        return _block_execute_tc(
            run_dir,
            manifest,
            f"TC_ENVIRONMENT_INVALID：{redact_sensitive_text(str(exc), extra_secrets=secrets)}",
            secrets,
        )
    try:
        fresh_capabilities = discover_api_capabilities(manifest, snapshot, environment)
    except Exception as exc:
        return _block_execute_tc(
            run_dir,
            manifest,
            redact_sensitive_text(
                "TC_API_CAPABILITIES_STALE：无法重新发现 API 能力："
                f"{type(exc).__name__}: {exc}",
                extra_secrets=secrets,
            ),
            secrets,
        )
    capability_errors = verify_capability_manifest(capabilities, fresh_capabilities)
    if capability_errors:
        return _block_execute_tc(
            run_dir,
            manifest,
            redact_sensitive_text("；".join(capability_errors), extra_secrets=secrets),
            secrets,
        )

    try:
        result = execute_tc_plan(
            run_dir,
            manifest,
            plan,
            capabilities,
            environment,
            browser_command=browser_command,
            browser_profile_id=_tc_browser_profile(config) or None,
            timeout_seconds=case_timeout,
            retry_blocked=retry_blocked,
            extra_secrets=secrets,
            max_workers=workers_cap,
        )
    except Exception as exc:
        result = {
            "status": "FAILED",
            "message": redact_sensitive_text(
                f"TC_EXECUTOR_ERROR：{type(exc).__name__}: {exc}",
                extra_secrets=secrets,
            ),
            "progress": {"completed": 0, "total": len(plan.get("cases") or [])},
            "finishedAt": review_time_for_zone(
                str(manifest.get("timezone") or "Asia/Shanghai")
            ),
            "data": None,
        }
    disk_result_path = run_dir / "tc-result.json"
    not_persisted = bool(result.pop("_notPersisted", False))
    if not_persisted:
        # Gate refusals from execute_tc_plan do not write tc-result.json; preserve previous complete result.
        _mark_tc_completed_with_message(run_dir, str(result.get("message") or ""))
        return {
            "ok": False,
            "run_id": manifest.get("run_id"),
            "status": result.get("status"),
            "message": f"{redact_sensitive_text(str(result.get('message') or ''), extra_secrets=secrets)[:3900]}（已保留上一轮 tc-result.json 未改动）",
            "progress": result.get("progress"),
            "tc_result": str(disk_result_path),
        }
    result_path = _persist_extension_result(
        run_dir,
        manifest,
        "tc",
        result,
        extra_secrets=secrets,
    )
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    output = {
        "ok": True,
        "run_id": manifest.get("run_id"),
        "status": result.get("status"),
        "message": redact_sensitive_text(
            str(result.get("message") or ""),
            extra_secrets=secrets,
        ),
        "progress": result.get("progress"),
        "totalCases": int(data.get("totalCases") or 0),
        "passed": int(data.get("passed") or 0),
        "failed": int(data.get("failed") or 0),
        "blocked": int(data.get("blocked") or 0),
        "notRun": int(data.get("notRun") or 0),
        "tc_result": str(result_path),
    }
    workers_log = read_tc_workers_log(run_dir)
    if workers_log is not None:
        output["workers"] = workers_log
    return output


def _load_issues_input(path: Path) -> list[dict[str, Any]]:
    data = read_json(path)
    raw_items: Any = None
    if isinstance(data, list):
        raw_items = data
    elif isinstance(data, dict) and isinstance(data.get("issues"), list):
        raw_items = data["issues"]
    if raw_items is None:
        raise ReviewError("issues input must be a JSON array or an object with an 'issues' array")
    for index, item in enumerate(raw_items):
        if not isinstance(item, dict):
            raise ReviewError(f"issues[{index}] must be a JSON object")
    return list(raw_items)


def _load_extension_result(
    run_dir: Path,
    kind: str,
    override: str | None = None,
) -> dict[str, Any] | None:
    canonical_path = (Path(run_dir).expanduser().resolve() / f"{kind}-result.json").resolve()
    if override:
        path = Path(override).expanduser().resolve()
        if path != canonical_path:
            raise ReviewError(
                f"{kind} result override must point to <run-dir>/{kind}-result.json: "
                f"{canonical_path}"
            )
    else:
        path = canonical_path
    if not path.is_file():
        if override:
            raise ReviewError(f"{kind} result file not found: {path}")
        return None
    raw = read_json(path)
    if not isinstance(raw, dict):
        raise ReviewError(f"{kind} result must be a JSON object: {path}")
    if "status" not in raw or "data" not in raw:
        raise ReviewError(
            f"{kind} result must be a wrapper object with status and data: {path}"
        )
    status_raw = raw.get("status")
    if not isinstance(status_raw, str) or not status_raw.strip():
        raise ReviewError(
            f"{kind} result status must be COMPLETED, PARTIAL, FAILED or BLOCKED"
        )
    status = status_raw.strip().upper()
    if status not in {"COMPLETED", "PARTIAL", "FAILED", "BLOCKED"}:
        raise ReviewError(
            f"{kind} result status must be COMPLETED, PARTIAL, FAILED or BLOCKED"
        )
    result = {
        "status": status,
        "message": str(raw.get("message") or ""),
        "progress": raw.get("progress"),
        "finishedAt": raw.get("finishedAt"),
        "data": raw.get("data"),
        "evidence": raw.get("evidence"),
        "path": str(path),
    }
    if kind == "ut" and status in {"PARTIAL", "FAILED"}:
        result_data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
        raw_outcomes = raw.get("moduleOutcomes")
        if isinstance(raw_outcomes, list) and raw_outcomes:
            result["moduleOutcomes"] = _enrich_ut_module_outcomes(
                raw_outcomes, result_data
            )
        else:
            derived: list[dict[str, Any]] = []
            for module in result_data.get("modules") or []:
                if not isinstance(module, dict):
                    continue
                derived.append(
                    {
                        "name": str(module.get("name") or ""),
                        "status": "COMPLETED",
                        "category": "COMPLETED",
                        "evidencePath": str(module.get("evidencePath") or ""),
                        "actual": module.get("actual"),
                        "tests": module.get("tests"),
                        "message": "",
                    }
                )
            if derived:
                result["moduleOutcomes"] = _enrich_ut_module_outcomes(
                    derived, result_data
                )
    if result["status"] == "COMPLETED" and not isinstance(result["data"], dict):
        raise ReviewError(f"{kind} result status COMPLETED requires an object data payload")
    return result


_UT_OUTCOME_DISPLAY_FIELDS = ("sublabel", "record", "changed", "failures")


def _enrich_ut_module_outcomes(
    outcomes: Any,
    result_data: Any,
) -> Any:
    if not isinstance(outcomes, list):
        return outcomes
    modules = result_data.get("modules") if isinstance(result_data, dict) else None
    by_name = {
        str(module.get("name")): module
        for module in (modules or [])
        if isinstance(module, dict) and module.get("name")
    }
    enriched: list[Any] = []
    for item in outcomes:
        if not isinstance(item, dict):
            enriched.append(item)
            continue
        copy_item = dict(item)
        if copy_item.get("status") == "COMPLETED":
            module = by_name.get(str(copy_item.get("name") or ""))
            if isinstance(module, dict):
                for key in _UT_OUTCOME_DISPLAY_FIELDS:
                    if key in copy_item:
                        continue
                    value = module.get(key)
                    if value is None or value == "" or value == []:
                        continue
                    copy_item[key] = value
        enriched.append(copy_item)
    return enriched


def _ut_scope_key(
    requirement_key_value: str,
    docs_index: dict[str, Any],
    ut_data: dict[str, Any],
) -> str:
    modules = [
        str(module.get("name") or "")
        for module in ut_data.get("modules") or []
        if isinstance(module, dict) and str(module.get("name") or "").strip()
    ]
    return compute_ut_scope_key(
        requirement_key_value,
        docs_index.get("documents") or [],
        modules,
    )


def _ut_history_reference(
    candidate: dict[str, Any],
    *,
    current_scope_key: str,
    current_modules: list[str],
) -> dict[str, Any] | None:
    if candidate.get("scopeKey") != current_scope_key:
        return None
    aggregate = candidate.get("aggregate")
    modules = candidate.get("modules")
    if not isinstance(aggregate, dict) or not isinstance(modules, dict):
        return None
    module_rates: dict[str, dict[str, Any]] = {}
    for name in current_modules:
        entry = modules.get(name)
        if not isinstance(entry, dict):
            return None
        module_rates[name] = {
            "actualLineRate": entry.get("actualLineRate"),
            "actualBranchRate": entry.get("actualBranchRate"),
        }
    return {
        "run": candidate["run"],
        "finishedAt": candidate["finishedAt"],
        "scopeKey": current_scope_key,
        "main": {
            "lineRate": aggregate.get("lineRate"),
            "branchRate": aggregate.get("branchRate"),
        },
        "modules": module_rates,
    }


def _load_ut_comparison(
    manifest: dict[str, Any],
    *,
    requirement_ids: list[str],
    current_run_id: str,
    current_scope_key: str,
    current_modules: list[str],
) -> dict[str, Any]:
    empty = {"baseline": None, "previous": None}
    document_repo = next(
        (
            repo
            for repo in manifest.get("repos") or []
            if isinstance(repo, dict) and repo.get("is_document_repo")
        ),
        None,
    )
    if not isinstance(document_repo, dict):
        return empty
    snapshot = Path(str(document_repo.get("snapshot_path") or ""))
    report_root = str(
        (manifest.get("sekeuitest") or {}).get("report_root") or "docs/审查报告"
    )
    try:
        root = resolve_snapshot_relative_path(
            snapshot,
            report_root,
            label="sekeuitest report_root",
        )
    except (ValueError, OSError):
        return empty
    if not root.is_dir():
        return empty

    current_run_aliases = {current_run_id, f"RV6-{current_run_id}"}
    candidates: dict[tuple[str, str], dict[str, Any]] = {}
    for path in root.rglob("*-data/report-data.json"):
        try:
            report = read_json(path)
        except ReviewError:
            continue
        if not isinstance(report, dict):
            continue
        meta = report.get("meta")
        execution = report.get("execution")
        ut_data = report.get("utData")
        if not isinstance(meta, dict) or not isinstance(execution, dict):
            continue
        ut_execution = execution.get("ut")
        if (
            not isinstance(ut_execution, dict)
            or ut_execution.get("requested") is not True
            or ut_execution.get("status") != "COMPLETED"
            or not isinstance(ut_data, dict)
        ):
            continue
        report_requirements = [
            str(item.get("id"))
            for item in meta.get("requirements") or []
            if isinstance(item, dict) and item.get("id")
        ]
        if report_requirements != requirement_ids:
            continue
        try:
            if validate_report_data(report):
                continue
        except (KeyError, TypeError, ValueError):
            continue
        run = str(ut_data.get("runId") or "").strip()
        if not run or run in current_run_aliases:
            continue
        finished = str(ut_data.get("finishedAt") or "").strip()
        scope_key = str(ut_data.get("scopeKey") or "").strip()
        if not finished or not scope_key:
            continue
        modules_by_name: dict[str, dict[str, Any]] = {}
        for module in ut_data.get("modules") or []:
            if not isinstance(module, dict) or not module.get("name"):
                continue
            actual = module.get("actual") if isinstance(module.get("actual"), dict) else {}
            modules_by_name[str(module["name"])] = {
                "actualLineRate": actual.get("lineRate"),
                "actualBranchRate": actual.get("branchRate"),
            }
        aggregate = ut_data.get("aggregate") if isinstance(ut_data.get("aggregate"), dict) else {}
        candidate = {
            "run": run,
            "finishedAt": finished,
            "scopeKey": scope_key,
            "aggregate": aggregate,
            "modules": modules_by_name,
            "path": str(path),
        }
        key = (run, scope_key)
        existing = candidates.get(key)
        if existing is None or (finished, str(path)) > (
            existing["finishedAt"],
            existing["path"],
        ):
            candidates[key] = candidate

    ordered = sorted(
        (
            candidate
            for candidate in candidates.values()
            if candidate.get("scopeKey") == current_scope_key
        ),
        key=lambda item: (item["finishedAt"], item["run"], item["path"]),
    )
    if not ordered:
        return empty
    baseline_candidate = ordered[0]
    previous_candidate = ordered[-1]
    return {
        "baseline": _ut_history_reference(
            baseline_candidate,
            current_scope_key=current_scope_key,
            current_modules=current_modules,
        ),
        "previous": _ut_history_reference(
            previous_candidate,
            current_scope_key=current_scope_key,
            current_modules=current_modules,
        ),
    }


def _prepare_extension_inputs(
    manifest: dict[str, Any],
    docs_index: dict[str, Any],
    requirements: list[str],
    *,
    result_override: dict[str, str | None],
    run_dir_override: Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]:
    raw_run_dir = str((manifest.get("paths") or {}).get("run_dir") or "").strip()
    run_dir = (
        run_dir_override.resolve()
        if run_dir_override is not None
        else (Path(raw_run_dir).expanduser().resolve() if raw_run_dir else None)
    )
    if run_dir is None:
        raise ReviewError(
            "run manifest missing paths.run_dir; cannot locate extension result"
        )
    manifest_execution = manifest.get("execution")
    manifest_execution = manifest_execution if isinstance(manifest_execution, dict) else {}
    final_execution: dict[str, Any] = {}
    prepared_data: dict[str, dict[str, Any] | None] = {"ut": None, "tc": None}
    req_key = "-".join(requirements)

    for kind in ("ut", "tc"):
        base = manifest_execution.get(kind)
        base = base if isinstance(base, dict) else {}
        requested = base.get("requested")
        requested = requested if isinstance(requested, bool) else True
        request_source = str(base.get("requestSource") or ("default" if requested else "unspecified"))
        if not requested:
            final_execution[kind] = {
                "requested": False,
                "requestSource": request_source,
                "status": "SKIPPED_BY_USER",
            }
            continue
        declared_raw = str(
            (manifest.get("paths") or {}).get(f"{kind}_result") or ""
        ).strip()
        if declared_raw:
            declared_path = Path(declared_raw).expanduser().resolve()
            canonical_result = (run_dir / f"{kind}-result.json").resolve()
            if declared_path != canonical_result:
                raise ReviewError(
                    f"paths.{kind}_result must point to <run-dir>/{kind}-result.json"
                )
        override = result_override.get(kind)
        result = _load_extension_result(
            run_dir,
            kind,
            override,
        )
        recorded_status = str(base.get("status") or "").strip().upper()
        if result is None:
            if recorded_status in {"COMPLETED", "PARTIAL", "FAILED"}:
                raise ReviewError(
                    f"{kind}-result.json is missing but manifest execution.{kind}.status "
                    f"is {recorded_status}"
                )
            if recorded_status not in {"", "PENDING", "BLOCKED"}:
                raise ReviewError(
                    f"manifest execution.{kind}.status is {recorded_status or 'missing'}; "
                    f"cannot build a report without {kind}-result.json"
                )
            extension = {
                "requested": True,
                "requestSource": request_source,
                "status": "BLOCKED",
                "message": (
                    f"未发现 {kind}-result.json，本次未形成"
                    f"{' UT 覆盖率' if kind == 'ut' else ' TC 执行结果'}。"
                ),
            }
            if isinstance(base.get("message"), str) and base["message"].strip():
                extension["message"] = base["message"].strip()
            if isinstance(base.get("progress"), dict):
                extension["progress"] = base["progress"]
            if isinstance(base.get("evidence"), dict):
                extension["evidence"] = base["evidence"]
            final_execution[kind] = extension
            continue
        status = result["status"]
        if recorded_status not in {"COMPLETED", "PARTIAL", "FAILED", "BLOCKED"}:
            raise ReviewError(
                f"manifest execution.{kind}.status is {recorded_status or 'missing'}; "
                f"refusing to consume {kind}-result.json without a recorded execution status"
            )
        if status != recorded_status:
            raise ReviewError(
                f"{kind} result status {status} does not match manifest "
                f"execution.{kind}.status {recorded_status}"
            )
        extension: dict[str, Any] = {
            "requested": True,
            "requestSource": request_source,
            "status": status,
        }
        if result.get("message"):
            extension["message"] = str(result["message"])
        if isinstance(result.get("progress"), dict):
            extension["progress"] = result["progress"]
        evidence = result.get("evidence")
        if not isinstance(evidence, dict) and status != "COMPLETED":
            evidence_run_id = str(manifest.get("run_id") or run_dir.name)
            evidence = _partial_evidence_summary(
                kind,
                result.get("data"),
                result.get("progress"),
                run_id=evidence_run_id,
                message=str(result.get("message") or ""),
                module_outcomes=result.get("moduleOutcomes"),
            )
            if (
                isinstance(evidence, dict)
                and evidence.get("evidencePath")
                and not (run_dir / "evidence" / kind / evidence_run_id).is_dir()
            ):
                evidence.pop("evidencePath", None)
        if isinstance(evidence, dict):
            extension["evidence"] = evidence
        if (
            kind == "ut"
            and status in {"PARTIAL", "FAILED"}
            and isinstance(result.get("moduleOutcomes"), list)
            and result["moduleOutcomes"]
        ):
            extension["moduleOutcomes"] = result["moduleOutcomes"]
        if status != "COMPLETED" or not isinstance(result.get("data"), dict):
            if status == "COMPLETED":
                extension["status"] = "BLOCKED"
                extension.setdefault("message", "执行结果缺少 data，未形成指标。")
            final_execution[kind] = extension
            continue

        data = dict(result["data"])
        if kind == "ut":
            manifest_run_id = str(manifest.get("run_id") or run_dir.name)
            existing_run_id = data.get("runId")
            if existing_run_id is not None and existing_run_id != "":
                if not isinstance(existing_run_id, str) or existing_run_id != manifest_run_id:
                    raise ReviewError(
                        f"ut result runId {existing_run_id!r} does not match "
                        f"manifest run_id {manifest_run_id!r}"
                    )
            data["runId"] = manifest_run_id
            if not data.get("finishedAt") and result.get("finishedAt"):
                data["finishedAt"] = result["finishedAt"]
            scope_key = _ut_scope_key(req_key, docs_index, data)
            data["scopeKey"] = scope_key
            module_names = [
                str(module.get("name"))
                for module in data.get("modules") or []
                if isinstance(module, dict) and module.get("name")
            ]
            data["comparison"] = _load_ut_comparison(
                manifest,
                requirement_ids=requirements,
                current_run_id=str(manifest.get("run_id") or ""),
                current_scope_key=scope_key,
                current_modules=module_names,
            )
        else:
            data.setdefault(
                "objectPrefix",
                f"RV6-{manifest.get('run_id') or run_dir.name}-",
            )
            if not data.get("evidencePath"):
                data["evidencePath"] = (
                    f".data/evidence/tc/"
                    f"{manifest.get('run_id') or run_dir.name}/"
                )
            if _normalize_tc_case_screenshots(run_dir, data):
                _persist_tc_data_screenshots(run_dir, data)
        prepared_data[kind] = data
        final_execution[kind] = extension

    return final_execution, prepared_data["ut"], prepared_data["tc"]


def _tc_doc_id_map(data: dict[str, Any]) -> dict[str, str]:
    doc_ids: dict[str, str] = {}
    for index, doc in enumerate(data.get("stage4Documents") or [], 1):
        if isinstance(doc, dict):
            doc_path = str(doc.get("path") or "").replace("\\", "/")
            if doc_path:
                doc_ids[doc_path] = f"d{index:02d}"
    return doc_ids


def _tc_case_screenshot_entries(
    case: dict[str, Any],
    dirname: str,
    *,
    evidence_root: Path | None,
    doc_id: str,
    case_id: str,
) -> list[str]:
    raw_shots = case.get("screenshots")
    shots: list[str] = []
    if isinstance(raw_shots, list):
        for item in raw_shots:
            if not isinstance(item, str):
                continue
            norm = item.replace("\\", "/")
            if TC_SCREENSHOT_REL_PATTERN.fullmatch(norm):
                shots.append(norm)
                continue
            if norm and "/" not in norm and "\\" not in norm and ".." not in norm:
                shots.append(tc_evidence_relative_path(dirname, norm))
        return sorted(set(shots))
    if evidence_root is None:
        return []
    shot_dir = evidence_root / doc_id / case_id / "screenshots"
    if not shot_dir.is_dir():
        return []
    return [
        tc_evidence_relative_path(dirname, path.name)
        for path in sorted(shot_dir.glob("*.png"), key=lambda item: item.name)
        if path.is_file() and path.stat().st_size > 0
    ]


def _normalize_tc_case_screenshots(run_dir: Path, data: dict[str, Any]) -> bool:
    evidence_root = _provenance_evidence_dir(run_dir, "tc", data.get("evidencePath"))
    doc_ids = _tc_doc_id_map(data)
    cases = data.get("cases") if isinstance(data.get("cases"), list) else []
    duplicate_ids: set[str] = set()
    seen_ids: set[str] = set()
    for case in cases:
        if isinstance(case, dict):
            cid = str(case.get("id") or "")
            if cid in seen_ids:
                duplicate_ids.add(cid)
            seen_ids.add(cid)
    changed = False
    for case in cases:
        if not isinstance(case, dict):
            continue
        doc_path = str(case.get("documentPath") or "").replace("\\", "/")
        case_id = str(case.get("id") or "")
        doc_id = doc_ids.get(doc_path, "d00")
        dirname = tc_evidence_case_dirname(case_id, doc_path, doc_ids, duplicate_ids)
        shots = _tc_case_screenshot_entries(
            case,
            dirname,
            evidence_root=evidence_root,
            doc_id=doc_id,
            case_id=case_id,
        )
        if evidence_root is not None:
            valid_shots = []
            for rel in shots:
                filename = rel.split("/")[-1]
                source = (
                    evidence_root / doc_id / case_id / "screenshots" / filename
                ).resolve()
                case_root = (
                    evidence_root / doc_id / case_id / "screenshots"
                ).resolve()
                if (
                    source.is_file()
                    and source.stat().st_size > 0
                    and (source == case_root or case_root in source.parents)
                ):
                    valid_shots.append(rel)
            shots = valid_shots
        evidence_text = f"{len(shots)} 张截图" if shots else "无执行证据"
        if case.get("screenshots") != shots or case.get("evidence") != evidence_text:
            case["screenshots"] = shots
            case["evidence"] = evidence_text
            changed = True
    return changed


def _persist_tc_data_screenshots(run_dir: Path, data: dict[str, Any]) -> None:
    result_path = run_dir / "tc-result.json"
    if not result_path.is_file():
        return
    wrapper = read_json(result_path)
    if not isinstance(wrapper, dict) or not isinstance(wrapper.get("data"), dict):
        return
    wrapper["data"]["cases"] = data.get("cases") or []
    write_json(result_path, wrapper)


def _tc_plan_path_for_run(run_dir: Path, manifest: dict[str, Any]) -> Path:
    raw = str((manifest.get("paths") or {}).get("tc_plan") or "").strip()
    canonical = (run_dir / "tc-plan.json").resolve()
    if raw and Path(raw).expanduser().resolve() != canonical:
        raise ReviewError(
            "paths.tc_plan must point to <run-dir>/tc-plan.json"
        )
    return canonical


def _load_tc_plan_for_report_validation(
    run_dir: Path,
    manifest: dict[str, Any],
) -> tuple[dict[str, Any] | None, list[str]]:
    try:
        plan_path = _tc_plan_path_for_run(run_dir, manifest)
        plan = load_tc_plan(run_dir, plan_path)
    except (ReviewError, TcPlanError, ValueError, OSError) as exc:
        return None, [str(exc)]
    try:
        errors = validate_plan(plan, manifest)
    except Exception as exc:
        return None, [
            f"TC_PLAN_VALIDATION_FAILED: {type(exc).__name__}: {exc}"
        ]
    return plan, errors


def _provenance_evidence_dir(run_dir: Path, kind: str, evidence_path: Any) -> Path | None:
    raw = str(evidence_path or "").replace("\\", "/")
    prefix = f".data/evidence/{kind}/"
    if not raw.startswith(prefix):
        return None
    relative = raw[len(prefix):].strip("/")
    parts = [part for part in relative.split("/") if part]
    if not parts or any(part in {".", ".."} for part in parts):
        return None
    root = (run_dir / "evidence" / kind).resolve()
    target = (root.joinpath(*parts)).resolve()
    if target != root and root not in target.parents:
        return None
    return target


def _load_completed_result_for_provenance(
    run_dir: Path,
    kind: str,
    errors: list[str],
) -> dict[str, Any] | None:
    path = run_dir / f"{kind}-result.json"
    if not path.is_file():
        errors.append(
            f"{kind}-result.json: missing; cannot verify {kind} data provenance"
        )
        return None
    try:
        raw = read_json(path)
    except ReviewError as exc:
        errors.append(f"{kind}-result.json: {exc}")
        return None
    if (
        not isinstance(raw, dict)
        or str(raw.get("status") or "").upper() != "COMPLETED"
        or not isinstance(raw.get("data"), dict)
    ):
        errors.append(
            f"{kind}-result.json: must be a COMPLETED wrapper with object data"
        )
        return None
    return raw


def _validate_ut_provenance(
    run_dir: Path,
    manifest: dict[str, Any],
    ut_data: dict[str, Any],
    errors: list[str],
) -> None:
    raw = _load_completed_result_for_provenance(run_dir, "ut", errors)
    if raw is None:
        return
    run_id = str(manifest.get("run_id") or run_dir.name)
    result_data = raw["data"]
    result_run_id = result_data.get("runId")
    if result_run_id not in (None, "") and result_run_id != run_id:
        errors.append("ut-result.json: runId does not match manifest run_id")
    expected_finished = result_data.get("finishedAt") or raw.get("finishedAt")
    if ut_data.get("finishedAt") != expected_finished:
        errors.append("utData.finishedAt: does not match ut-result.json")
    for field in ("aggregate", "modules"):
        if ut_data.get(field) != result_data.get(field):
            errors.append(f"utData.{field}: does not match ut-result.json")
    modules = ut_data.get("modules") if isinstance(ut_data.get("modules"), list) else []
    for index, module in enumerate(modules):
        if not isinstance(module, dict):
            continue
        evidence_path = module.get("evidencePath")
        module_dir = _provenance_evidence_dir(run_dir, "ut", evidence_path)
        if module_dir is None:
            errors.append(
                f"utData.modules[{index}].evidencePath: invalid evidence path"
            )
            continue
        raw_path = str(evidence_path or "").replace("\\", "/")
        parts = [
            part
            for part in raw_path[len(".data/evidence/ut/"):].strip("/").split("/")
            if part
        ]
        if len(parts) < 2 or parts[0] != run_id:
            errors.append(
                f"utData.modules[{index}].evidencePath: must be under "
                f".data/evidence/ut/{run_id}/"
            )
            continue
        if not module_dir.is_dir():
            errors.append(
                f"utData.modules[{index}].evidencePath: evidence directory not found: "
                f"{evidence_path}"
            )
            continue
        missing_files = [
            name
            for name in ("summary.json", "command.json", "run.log")
            if not (module_dir / name).is_file()
        ]
        if missing_files:
            errors.append(
                f"utData.modules[{index}].evidencePath: missing evidence files: "
                + ", ".join(missing_files)
            )
        summary_path = module_dir / "summary.json"
        if not summary_path.is_file():
            continue
        try:
            summary = read_json(summary_path)
        except ReviewError as exc:
            errors.append(f"utData.modules[{index}].summary.json: {exc}")
            continue
        if not isinstance(summary, dict):
            errors.append(f"utData.modules[{index}].summary.json: must be an object")
            continue
        if summary.get("actual") != module.get("actual"):
            errors.append(
                f"utData.modules[{index}].actual: does not match evidence summary.json"
            )
        if "changed" in module and summary.get("changed") != module.get("changed"):
            errors.append(
                f"utData.modules[{index}].changed: does not match evidence summary.json"
            )
        summary_tests = (
            summary.get("tests") if isinstance(summary.get("tests"), dict) else {}
        )
        module_tests = (
            module.get("tests") if isinstance(module.get("tests"), dict) else {}
        )
        for key in ("total", "passed", "failed", "duration"):
            if summary_tests.get(key) != module_tests.get(key):
                errors.append(
                    f"utData.modules[{index}].tests.{key}: "
                    "does not match evidence summary.json"
                )


def _read_evidence_log_lines(
    path: Path,
    label: str,
    errors: list[str],
) -> list[dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        errors.append(f"{label}: cannot read log: {exc}")
        return []
    entries: list[dict[str, Any]] = []
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"{label}: invalid JSON at line {line_number}: {exc}")
            return []
        if isinstance(value, dict):
            entries.append(value)
    return entries


def _validate_tc_provenance(
    run_dir: Path,
    manifest: dict[str, Any],
    tc_data: dict[str, Any],
    errors: list[str],
) -> None:
    raw = _load_completed_result_for_provenance(run_dir, "tc", errors)
    if raw is None:
        return
    run_id = str(manifest.get("run_id") or run_dir.name)
    expected = dict(raw["data"])
    expected.setdefault("objectPrefix", f"RV6-{run_id}-")
    if not expected.get("evidencePath"):
        expected["evidencePath"] = f".data/evidence/tc/{run_id}/"
    for key in sorted(set(tc_data) | set(expected)):
        if tc_data.get(key) != expected.get(key):
            errors.append(f"tcData.{key}: does not match tc-result.json")
    evidence_path = tc_data.get("evidencePath")
    evidence_root = _provenance_evidence_dir(run_dir, "tc", evidence_path)
    if evidence_root is None:
        errors.append("tcData.evidencePath: invalid evidence path")
        return
    raw_path = str(evidence_path or "").replace("\\", "/")
    parts = [
        part
        for part in raw_path[len(".data/evidence/tc/"):].strip("/").split("/")
        if part
    ]
    if not parts or parts[0] != run_id:
        errors.append(
            f"tcData.evidencePath: must be under .data/evidence/tc/{run_id}/"
        )
        return
    if not evidence_root.is_dir():
        errors.append(
            f"tcData.evidencePath: evidence directory not found: {evidence_path}"
        )
        return
    doc_ids: dict[str, str] = {}
    for index, doc in enumerate(tc_data.get("stage4Documents") or [], 1):
        if isinstance(doc, dict):
            doc_path = str(doc.get("path") or "").replace("\\", "/")
            if doc_path:
                doc_ids[doc_path] = f"d{index:02d}"
    duplicate_ids: set[str] = set()
    seen_ids: set[str] = set()
    for item in tc_data.get("cases") or []:
        if isinstance(item, dict):
            cid = str(item.get("id") or "")
            if cid in seen_ids:
                duplicate_ids.add(cid)
            seen_ids.add(cid)
    cases = tc_data.get("cases") if isinstance(tc_data.get("cases"), list) else []
    for index, case in enumerate(cases):
        if not isinstance(case, dict):
            continue
        evidence_text = str(case.get("evidence") or "")
        doc_path = str(case.get("documentPath") or "").replace("\\", "/")
        doc_id = doc_ids.get(doc_path, "")
        case_id = str(case.get("id") or "")
        raw_shots = case.get("screenshots")
        if isinstance(raw_shots, list):
            if not raw_shots and evidence_text == "无执行证据":
                continue
            if not doc_id or not case_id or not (evidence_root / doc_id / case_id).is_dir():
                errors.append(
                    f"tcData.cases[{index}].evidence: evidence directory not found "
                    f"for {case_id}"
                )
                continue
            case_dirname = tc_evidence_case_dirname(case_id, doc_path, doc_ids, duplicate_ids)
            for shot_rel in raw_shots:
                if (
                    not isinstance(shot_rel, str)
                    or not TC_SCREENSHOT_REL_PATTERN.fullmatch(shot_rel)
                ):
                    errors.append(
                        f"tcData.cases[{index}].screenshots: invalid path {shot_rel!r}"
                    )
                    continue
                filename = shot_rel.split("/")[-1]
                if shot_rel != tc_evidence_relative_path(case_dirname, filename):
                    errors.append(
                        f"tcData.cases[{index}].screenshots: path {shot_rel} does not match case directory {case_dirname}"
                    )
                    continue
                shot_source = (
                    evidence_root / doc_id / case_id / "screenshots" / filename
                ).resolve()
                shot_root = (
                    evidence_root / doc_id / case_id / "screenshots"
                ).resolve()
                if (
                    not shot_source.is_file()
                    or shot_source.stat().st_size <= 0
                    or (shot_source != shot_root and shot_root not in shot_source.parents)
                ):
                    errors.append(
                        f"tcData.cases[{index}].screenshots: source screenshot missing: {filename}"
                    )
            continue
        if not evidence_text or evidence_text == "无执行证据":
            continue
        if not doc_id or not case_id or not (evidence_root / doc_id / case_id).is_dir():
            errors.append(
                f"tcData.cases[{index}].evidence: evidence directory not found "
                f"for {case_id}"
            )
    screenshot_files = [
        path
        for path in evidence_root.rglob("*")
        if path.is_file()
        and path.parent.name == "screenshots"
        and path.stat().st_size > 0
    ]
    expected_screenshots = (
        tc_data.get("screenshots")
        if isinstance(tc_data.get("screenshots"), int)
        and not isinstance(tc_data.get("screenshots"), bool)
        else 0
    )
    if expected_screenshots != len(screenshot_files):
        errors.append(
            f"tcData.screenshots: {expected_screenshots} does not match "
            f"{len(screenshot_files)} screenshot files in evidence"
        )
    browser_log_files = sorted(evidence_root.rglob("browser.log"))
    expected_browser_logs = (
        tc_data.get("browserLogs")
        if isinstance(tc_data.get("browserLogs"), int)
        and not isinstance(tc_data.get("browserLogs"), bool)
        else 0
    )
    if expected_browser_logs != len(browser_log_files):
        errors.append(
            f"tcData.browserLogs: {expected_browser_logs} does not match "
            f"{len(browser_log_files)} browser.log files in evidence"
        )
    summary_counts = summarize_tc_evidence_root(evidence_root)
    created_objects = summary_counts["createdObjects"]
    assertion_entries = summary_counts["readOnlyAssertions"]
    expected_created = (
        tc_data.get("createdObjects")
        if isinstance(tc_data.get("createdObjects"), int)
        and not isinstance(tc_data.get("createdObjects"), bool)
        else 0
    )
    if expected_created != created_objects:
        errors.append(
            f"tcData.createdObjects: {expected_created} does not match "
            f"{created_objects} successful fixture entries in evidence logs"
        )
    expected_assertions = (
        tc_data.get("readOnlyAssertions")
        if isinstance(tc_data.get("readOnlyAssertions"), int)
        and not isinstance(tc_data.get("readOnlyAssertions"), bool)
        else 0
    )
    if expected_assertions != assertion_entries:
        errors.append(
            f"tcData.readOnlyAssertions: {expected_assertions} does not match "
            f"{assertion_entries} assertion entries in evidence logs"
        )


def _validate_partial_evidence_paths(
    run_dir: Path,
    manifest: dict[str, Any],
    execution: dict[str, Any],
    errors: list[str],
) -> None:
    run_id = str(manifest.get("run_id") or run_dir.name)
    for kind in ("ut", "tc"):
        extension = execution.get(kind)
        if not isinstance(extension, dict):
            continue
        if str(extension.get("status") or "") == "COMPLETED":
            continue
        evidence = extension.get("evidence")
        if not isinstance(evidence, dict) or not evidence.get("evidencePath"):
            continue
        evidence_path = evidence.get("evidencePath")
        target = _provenance_evidence_dir(run_dir, kind, evidence_path)
        if target is None:
            errors.append(
                f"execution.{kind}.evidence.evidencePath: invalid evidence path"
            )
            continue
        raw_path = str(evidence_path or "").replace("\\", "/")
        parts = [
            part
            for part in raw_path[len(f".data/evidence/{kind}/"):].strip("/").split("/")
            if part
        ]
        if not parts or parts[0] != run_id:
            errors.append(
                f"execution.{kind}.evidence.evidencePath: must be under "
                f".data/evidence/{kind}/{run_id}/"
            )
            continue
        if not target.is_dir():
            errors.append(
                f"execution.{kind}.evidence.evidencePath: evidence directory not found: "
                f"{evidence_path}"
            )


def _validate_extension_provenance(
    run_dir: Path,
    manifest: dict[str, Any],
    data: dict[str, Any],
) -> list[str]:
    errors: list[str] = []
    execution = (
        data.get("execution") if isinstance(data.get("execution"), dict) else {}
    )
    _validate_partial_evidence_paths(run_dir, manifest, execution, errors)
    ut_extension = execution.get("ut")
    if (
        isinstance(ut_extension, dict)
        and ut_extension.get("status") in {"PARTIAL", "FAILED"}
        and isinstance(ut_extension.get("moduleOutcomes"), list)
    ):
        result_path = run_dir / "ut-result.json"
        expected_outcomes: list[dict[str, Any]] | None = None
        if result_path.is_file():
            try:
                derived_outcomes = _load_extension_result(run_dir, "ut") or {}
                expected_outcomes = derived_outcomes.get("moduleOutcomes") or None
            except (ReviewError, OSError, ValueError):
                expected_outcomes = None
        if expected_outcomes is not None and ut_extension["moduleOutcomes"] != expected_outcomes:
            errors.append(
                "execution.ut.moduleOutcomes: does not match ut-result.json moduleOutcomes"
            )
        run_id = str(manifest.get("run_id") or run_dir.name)
        for index, item in enumerate(ut_extension["moduleOutcomes"]):
            if not isinstance(item, dict):
                continue
            evidence_path = str(item.get("evidencePath") or "")
            if not evidence_path:
                continue
            target_dir = _provenance_evidence_dir(run_dir, "ut", evidence_path)
            if target_dir is None or not target_dir.is_dir():
                errors.append(
                    f"execution.ut.moduleOutcomes[{index}].evidencePath: evidence directory not found"
                )
                continue
            parts = [part for part in evidence_path.split("/") if part]
            if len(parts) < 5 or parts[3] != run_id:
                errors.append(
                    f"execution.ut.moduleOutcomes[{index}].evidencePath: must be under .data/evidence/ut/{run_id}/"
                )
            summary_path = target_dir / "summary.json"
            if summary_path.is_file():
                try:
                    summary = read_json(summary_path)
                except ReviewError:
                    continue
                if isinstance(summary, dict):
                    if (
                        item.get("status") == "COMPLETED"
                        and summary.get("actual") != item.get("actual")
                    ):
                        errors.append(
                            f"execution.ut.moduleOutcomes[{index}].actual: does not match evidence summary.json"
                        )
                    if (
                        item.get("status") == "COMPLETED"
                        and item.get("changed") is not None
                        and summary.get("changed") != item.get("changed")
                    ):
                        errors.append(
                            f"execution.ut.moduleOutcomes[{index}].changed: does not match evidence summary.json"
                        )
                    summary_tests = summary.get("tests") if isinstance(summary.get("tests"), dict) else {}
                    outcome_tests = item.get("tests") if isinstance(item.get("tests"), dict) else {}
                    if summary_tests and isinstance(item.get("tests"), dict):
                        for key in ("total", "passed", "failed", "duration"):
                            if summary_tests.get(key) != outcome_tests.get(key):
                                errors.append(
                                    f"execution.ut.moduleOutcomes[{index}].tests.{key}: does not match evidence summary.json"
                                )
                    summary_failures = summary.get("failures")
                    if isinstance(summary_failures, str) and summary_failures:
                        if item.get("failures") != summary_failures:
                            errors.append(
                                f"execution.ut.moduleOutcomes[{index}].failures: does not match evidence summary.json"
                            )
                    summary_ref_actual = summary.get("referenceActual")
                    if summary_ref_actual is not None or item.get("referenceActual") is not None:
                        if summary_ref_actual != item.get("referenceActual"):
                            errors.append(
                                f"execution.ut.moduleOutcomes[{index}].referenceActual: does not match evidence summary.json"
                            )
    for kind, data_key in (("ut", "utData"), ("tc", "tcData")):
        extension = execution.get(kind)
        status = (
            str(extension.get("status") or "")
            if isinstance(extension, dict)
            else ""
        )
        payload = data.get(data_key)
        if status != "COMPLETED" or not isinstance(payload, dict):
            continue
        if kind == "ut":
            _validate_ut_provenance(run_dir, manifest, payload, errors)
        else:
            _validate_tc_provenance(run_dir, manifest, payload, errors)
    return errors


def _validate_report_with_run_context(
    run_dir: Path,
    manifest: dict[str, Any],
    change_set: dict[str, Any] | None,
    docs_index: dict[str, Any] | None,
    data: dict[str, Any],
    *,
    config: dict[str, Any] | None = None,
) -> list[str]:
    errors: list[str] = []
    tc_plan: dict[str, Any] | None = None
    if isinstance(data.get("tcData"), dict):
        if docs_index is None:
            errors.append(
                "TC_DOCS_INDEX_MISSING: docs-index.json is required to validate completed TC data"
            )
        tc_plan, plan_errors = _load_tc_plan_for_report_validation(run_dir, manifest)
        errors.extend(plan_errors)
    errors.extend(
        validate_report_data(
            data,
            manifest=manifest,
            change_set=change_set,
            docs_index=docs_index,
            tc_plan=tc_plan,
            run_dir=run_dir,
            extra_allowed_doc_paths=_extra_evidence_doc_paths(manifest, config),
        )
    )
    errors.extend(_validate_extension_provenance(run_dir, manifest, data))
    return errors


def cmd_build_report(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = run_dir_arg(args.run)
    manifest = reconcile_execution_from_results(run_dir)
    if manifest.get("scan_status") != "ok" or not (run_dir / "change-set.json").is_file():
        raise ReviewError("scan has not succeeded for this run; run scan first")
    change_set = read_json(run_dir / "change-set.json")
    docs_path = run_dir / "docs-index.json"
    if not docs_path.is_file():
        raise ReviewError("docs-index.json not found; run index-docs first")
    docs_index = read_json(docs_path)
    if docs_index.get("status") != "ok":
        raise ReviewError("docs-index status is not ok; run index-docs first")

    source_docs = docs_index.get("source_documents") or []
    if source_docs:
        source_index_path = run_dir / "logs" / "source-text" / "index.json"
        if not source_index_path.is_file():
            raise ReviewError(
                "source documents have not been read; run source-text before build-report"
            )
        source_index = read_json(source_index_path)
        failed = [
            item.get("source")
            for item in source_index.get("items") or []
            if isinstance(item, dict) and item.get("status") != "ok"
        ]
        if failed:
            raise ReviewError(
                "referenced source documents are unreadable: " + ", ".join(str(item) for item in failed)
            )
        indexed = {
            str(item.get("source"))
            for item in source_index.get("items") or []
            if isinstance(item, dict)
        }
        missing = [doc["path"] for doc in source_docs if doc["path"] not in indexed]
        if missing:
            raise ReviewError(
                "source-text index does not cover all referenced source documents: "
                + ", ".join(missing)
            )

    issues_path = (
        Path(args.issues).expanduser().resolve()
        if getattr(args, "issues", None)
        else run_dir / "merged-issues.json"
    )
    if not issues_path.is_file():
        raise ReviewError(
            f"merged issues file not found: {issues_path}; Nova must merge role outputs into merged-issues.json"
        )
    raw_issues = _load_issues_input(issues_path)
    timezone_name = str(
        manifest.get("timezone")
        or getattr(args, "timezone", "")
        or "Asia/Shanghai"
    )
    explicit_review_time = getattr(args, "review_time", None)
    if explicit_review_time:
        review_time = explicit_review_time
        review_finished_at = None
    else:
        review_moment = now_local(timezone_name)
        review_time = review_moment.strftime("%Y-%m-%d %H:%M")
        review_finished_at = review_moment.isoformat(timespec="seconds")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", review_time):
        raise ReviewError("--review-time must match YYYY-MM-DD HH:mm")
    requirements = manifest_requirements(manifest)
    final_execution, ut_data, tc_data = _prepare_extension_inputs(
        manifest,
        docs_index,
        requirements,
        result_override={
            "ut": getattr(args, "ut_result", None),
            "tc": getattr(args, "tc_result", None),
        },
        run_dir_override=run_dir,
    )
    data = build_report_data(
        manifest,
        change_set,
        docs_index,
        raw_issues,
        timezone_name=timezone_name,
        review_time=review_time,
        report_tag=getattr(args, "report_tag", None),
        footer_note=getattr(args, "footer_note", None),
        execution=final_execution,
        ut_data=ut_data,
        tc_data=tc_data,
        merged_issues_mtime=issues_path.stat().st_mtime,
        review_finished_at=review_finished_at,
    )
    errors = _validate_report_with_run_context(
        run_dir,
        manifest,
        change_set,
        docs_index,
        data,
        config=load_config(getattr(args, "config", None)),
    )
    if errors:
        return {
            "ok": False,
            "status": "invalid",
            "errors": errors,
            "report_data": str(run_dir / "report-data.json"),
        }
    write_json(run_dir / "report-data.json", data)

    def _mutate(fresh: dict[str, Any]) -> None:
        fresh["execution"] = data["execution"]
        fresh["status"] = "report_data_ready"
        fresh["report_data"] = str(run_dir / "report-data.json")

    update_run_manifest(run_dir, _mutate)
    return {
        "ok": True,
        "run_id": manifest.get("run_id"),
        "report_data": str(run_dir / "report-data.json"),
        "summary": {
            "requirement_key": data["meta"]["requirementKey"],
            "requirements": len(data["meta"]["requirements"]),
            "issues": len(data["issues"]),
            "doc_issues": sum(1 for issue in data["issues"] if issue["area"] == "doc"),
            "code_issues": sum(1 for issue in data["issues"] if issue["area"] == "code"),
            "needs_decision": sum(1 for issue in data["issues"] if issue["needsDecision"]),
            "documents": len(data["documents"]) + len(data["sourceDocuments"]),
            "commits": data["meta"]["commits"],
            "files": data["meta"]["files"],
            "ut_status": data["execution"]["ut"]["status"],
            "tc_status": data["execution"]["tc"]["status"],
        },
    }


def cmd_validate(args: argparse.Namespace) -> dict[str, Any]:
    if getattr(args, "issues", None):
        run_dir = run_dir_arg(args.run)
        manifest = reconcile_execution_from_results(run_dir)
        docs_index = (
            read_json(run_dir / "docs-index.json")
            if (run_dir / "docs-index.json").is_file()
            else None
        )
        issues_path = Path(args.issues).expanduser().resolve()
        raw_issues = _load_issues_input(issues_path)
        issues_data: list[dict[str, Any]] = []
        errors: list[str] = []
        for index, item in enumerate(raw_issues, 1):
            wrapped = dict(item)
            if not wrapped.get("id"):
                wrapped["id"] = f"ITEM-{index:03d}"
            evidence_items = wrapped.get("evidence")
            if not isinstance(evidence_items, list) or not evidence_items:
                errors.append(f"issues[{index - 1}].evidence: must be a non-empty array")
            else:
                for ev_index, ev in enumerate(evidence_items):
                    if not isinstance(ev, dict):
                        errors.append(f"issues[{index - 1}].evidence[{ev_index}]: must be an object")
                        continue
                    if not isinstance(ev.get("ref"), str) or not str(ev.get("ref") or "").strip():
                        errors.append(f"issues[{index - 1}].evidence[{ev_index}].ref: must be a non-empty string")
                    if not isinstance(ev.get("quote"), str) or not str(ev.get("quote") or "").strip():
                        errors.append(f"issues[{index - 1}].evidence[{ev_index}].quote: must be a non-empty string")
            issues_data.append(wrapped)
        doc_evidence_errors: list[str] = []
        _validate_issue_evidence(
            {"issues": issues_data},
            doc_evidence_errors,
            manifest=manifest,
            docs_index=docs_index,
            run_dir=run_dir,
            allowed_extra_doc_paths=_extra_evidence_doc_paths(
                manifest, load_config(getattr(args, "config", None))
            ),
        )
        errors.extend(doc_evidence_errors)
        schema_path = (
            Path(__file__).resolve().parents[1]
            / "references"
            / "schemas"
            / "role-output.schema.json"
        )
        try:
            from jsonschema import Draft202012Validator  # type: ignore
        except ImportError:
            Draft202012Validator = None  # type: ignore
        if Draft202012Validator is not None and schema_path.is_file():
            schema = json.loads(schema_path.read_text(encoding="utf-8"))
            issue_schema = schema["properties"]["issues"]["items"]
            validator = Draft202012Validator(issue_schema)
            for index, item in enumerate(issues_data):
                for error in sorted(validator.iter_errors(item), key=lambda e: list(e.path)):
                    location = ".".join(str(part) for part in error.absolute_path) or "<issue>"
                    errors.append(f"issues[{index}].{location}: schema violation ({error.validator})")
        return {
            "ok": not errors,
            "run_id": manifest.get("run_id"),
            "checkedIssues": len(issues_data),
            "errors": errors,
            "warnings": [],
        }

    if getattr(args, "data", None):
        data_file = Path(args.data).expanduser().resolve()
        data = read_json(data_file)
        errors = validate_report_data(data)
        return {"ok": not errors, "errors": errors, "warnings": []}

    run_dir = run_dir_arg(args.run)
    data_file = run_dir / "report-data.json"
    if not data_file.is_file():
        raise ReviewError(f"report-data.json not found in run directory: {run_dir}")
    manifest = reconcile_execution_from_results(run_dir)
    change_set = (
        read_json(run_dir / "change-set.json")
        if (run_dir / "change-set.json").is_file()
        else None
    )
    docs_index = (
        read_json(run_dir / "docs-index.json")
        if (run_dir / "docs-index.json").is_file()
        else None
    )
    data = read_json(data_file)
    errors = _validate_report_with_run_context(
        run_dir,
        manifest,
        change_set,
        docs_index,
        data,
        config=load_config(getattr(args, "config", None)),
    )
    return {
        "ok": not errors,
        "run_id": manifest.get("run_id"),
        "report_data": str(data_file),
        "errors": errors,
        "warnings": [],
    }


def _load_run_context(run_dir: Path) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    manifest = reconcile_execution_from_results(run_dir)
    change_set = (
        read_json(run_dir / "change-set.json")
        if (run_dir / "change-set.json").is_file()
        else {}
    )
    docs_index = (
        read_json(run_dir / "docs-index.json")
        if (run_dir / "docs-index.json").is_file()
        else {}
    )
    return manifest, change_set, docs_index


def cmd_render(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = run_dir_arg(args.run)
    manifest, change_set, docs_index = _load_run_context(run_dir)
    data_path = run_dir / "report-data.json"
    if not data_path.is_file():
        raise ReviewError("report-data.json not found; run build-report first")
    data = read_json(data_path)
    if _normalize_tc_case_screenshots(run_dir, data):
        write_json(data_path, data)
    errors = _validate_report_with_run_context(
        run_dir,
        manifest,
        change_set or None,
        docs_index or None,
        data,
        config=load_config(getattr(args, "config", None)),
    )
    if errors:
        return {"ok": False, "errors": errors}
    timezone_name = str(data["meta"].get("timezone") or manifest.get("timezone") or "Asia/Shanghai")
    timestamp = getattr(args, "timestamp", None) or timestamp_for_zone(timezone_name)
    if not re.fullmatch(r"\d{8}-\d{6}", timestamp):
        raise ReviewError("--timestamp must match YYYYMMDD-HHmmss")
    req_key = data["meta"]["requirementKey"]
    html_name = f"{req_key}-{timestamp}-审查报告.html"
    data_dir_name = f"{req_key}-{timestamp}-data"
    md_name = f"{req_key}-审查报告.md"
    rendered_dir = run_dir / "rendered"
    html_path = rendered_dir / html_name
    data_dir = rendered_dir / data_dir_name
    data_file = data_dir / "report-data.json"
    md_path = rendered_dir / md_name
    html_text = render_html(data, data_dir_name=data_dir_name)
    md_text = render_markdown(data)
    _copy_rendered_tc_screenshots(run_dir, data, data_dir)
    write_text(html_path, html_text)
    write_json(data_file, data)
    write_text(md_path, md_text)

    scope_groups = data["meta"].get("scopeGroups") or []
    end_bucket, module_bucket = _scope_bucket(scope_groups)
    render_state = {
        "timestamp": timestamp,
        "requirement_key": req_key,
        "end": end_bucket,
        "module": module_bucket,
        "html_file": str(html_path),
        "data_file": str(data_file),
        "markdown_file": str(md_path),
        "html_name": html_name,
        "data_dir_name": data_dir_name,
        "markdown_name": md_name,
        "rendered_at": now_iso(),
    }

    def _mutate(fresh: dict[str, Any]) -> None:
        scope = fresh.get("scope")
        if not isinstance(scope, dict):
            scope = {}
            fresh["scope"] = scope
        scope["end"] = end_bucket
        scope["module"] = module_bucket
        scope["scope_groups"] = scope_groups
        fresh["render"] = render_state
        if fresh.get("status") not in {"published", "published_html"}:
            fresh["status"] = "rendered"

    update_run_manifest(run_dir, _mutate)
    return {
        "ok": True,
        "run_id": manifest.get("run_id"),
        "timestamp": timestamp,
        "html": str(html_path),
        "data": str(data_file),
        "markdown": str(md_path),
        "end": end_bucket,
        "module": module_bucket,
        "cumora_document": {
            "name": md_name,
            "local_path": str(md_path),
            "action": "create_or_update_current_document",
        },
    }


def _verify_remote_files(
    repo: Path, branch: str, expected_sha: str, rel_paths: list[str]
) -> tuple[bool, str, str]:
    fetch = run(
        [
            "git",
            "-C",
            repo,
            "fetch",
            "origin",
            f"refs/heads/{branch}:refs/remotes/origin/{branch}",
        ],
        timeout=300,
        check=False,
    )
    if fetch.returncode != 0:
        detail = (fetch.stderr or fetch.stdout or "git fetch failed").strip()
        return False, detail, ""
    remote_head = git(repo, "rev-parse", f"refs/remotes/origin/{branch}", check=False)
    if not re.fullmatch(r"[0-9a-f]{40}", remote_head):
        return False, f"remote branch head is invalid: {remote_head}", ""
    ancestor_ok, ancestor_output = git_ok(
        repo, "merge-base", "--is-ancestor", expected_sha, remote_head
    )
    if not ancestor_ok:
        return (
            False,
            f"published SHA {expected_sha} is not reachable from remote branch {remote_head}: "
            f"{ancestor_output}",
            remote_head,
        )
    for rel_path in rel_paths:
        ok, output = git_ok(repo, "cat-file", "-e", f"{remote_head}:{rel_path}")
        if not ok:
            return (
                False,
                f"remote file not verified: {rel_path}: {output}",
                remote_head,
            )
    return True, "", remote_head


def _publish_evidence_enabled(config: dict[str, Any]) -> bool:
    return False


def _iter_tc_screenshot_refs(data: dict[str, Any]) -> list[tuple[str, str, str]]:
    tc_data = data.get("tcData")
    if not isinstance(tc_data, dict):
        return []
    doc_ids = _tc_doc_id_map(tc_data)
    refs: set[tuple[str, str, str]] = set()
    for case in tc_data.get("cases") or []:
        if not isinstance(case, dict):
            continue
        doc_path = str(case.get("documentPath") or "").replace("\\", "/")
        case_id = str(case.get("id") or "")
        doc_id = doc_ids.get(doc_path, "d00")
        _safe_path_component(doc_id, "TC doc_id")
        _safe_path_component(case_id, "TC case_id")
        for rel in case.get("screenshots") or []:
            if not isinstance(rel, str) or not TC_SCREENSHOT_REL_PATTERN.fullmatch(rel):
                raise ReviewError(f"invalid TC screenshot path in report-data: {rel!r}")
            for part in rel.split("/"):
                _safe_path_component(part, "TC screenshot path component")
            refs.add((doc_id, case_id, rel))
    return sorted(refs)


def _copy_rendered_tc_screenshots(
    run_dir: Path,
    data: dict[str, Any],
    data_dir: Path,
) -> None:
    refs = _iter_tc_screenshot_refs(data)
    evidence_dir = _path_within(
        data_dir / TC_EVIDENCE_DIR_NAME,
        data_dir,
        label="rendered TC-evidence directory",
    )
    if evidence_dir.exists():
        shutil.rmtree(evidence_dir)
    if not refs:
        return
    evidence_root = _provenance_evidence_dir(
        run_dir, "tc", (data.get("tcData") or {}).get("evidencePath")
    )
    if evidence_root is None or not evidence_root.is_dir():
        raise ReviewError("TC evidence directory not found; cannot copy screenshots")
    for doc_id, case_id, rel in refs:
        filename = rel.split("/")[-1]
        shot_root = evidence_root / doc_id / case_id / "screenshots"
        source = _path_within(
            shot_root / filename,
            shot_root,
            label="TC screenshot source",
        )
        if not source.is_file() or source.stat().st_size <= 0:
            raise ReviewError(f"TC screenshot missing or empty: {source}")
        dest = _path_within(
            data_dir / rel,
            data_dir,
            label="TC screenshot destination",
        )
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)


def _safe_path_component(value: Any, label: str) -> str:
    text = str(value or "").strip()
    if (
        not text
        or text in {".", ".."}
        or "/" in text
        or "\\" in text
        or "\x00" in text
        or any(char in '<>:"|?*\r\n\t' or ord(char) < 32 for char in text)
        or text.endswith((" ", "."))
        or Path(text).name != text
    ):
        raise ReviewError(f"{label} must be a safe single path component")
    return text


def _path_within(path: Path, root: Path, *, label: str) -> Path:
    resolved = path.expanduser().resolve()
    resolved_root = root.expanduser().resolve()
    if resolved != resolved_root and resolved_root not in resolved.parents:
        raise ReviewError(f"{label} escapes allowed directory: {resolved}")
    return resolved


def _validate_render_artifacts(
    run_dir: Path,
    manifest: dict[str, Any],
    render_info: dict[str, Any],
) -> tuple[Path, Path, Path, str, str, str, str, str]:
    run_id = str(manifest.get("run_id") or "").strip()
    if not run_id:
        raise ReviewError("run manifest is missing run_id")
    rendered_dir = (run_dir / "rendered").resolve()
    req_key = _safe_path_component(render_info.get("requirement_key"), "render requirement key")
    timestamp = str(render_info.get("timestamp") or "").strip()
    if not re.fullmatch(r"\d{8}-\d{6}", timestamp):
        raise ReviewError("render timestamp is invalid")
    html_name = _safe_path_component(
        render_info.get("html_name") or f"{req_key}-{timestamp}-审查报告.html",
        "render html_name",
    )
    data_dir_name = _safe_path_component(
        render_info.get("data_dir_name") or f"{req_key}-{timestamp}-data",
        "render data_dir_name",
    )
    markdown_name = _safe_path_component(
        render_info.get("markdown_name") or f"{req_key}-审查报告.md",
        "render markdown_name",
    )
    html_path = _path_within(
        Path(str(render_info.get("html_file") or "")),
        rendered_dir,
        label="render html_file",
    )
    data_file = _path_within(
        Path(str(render_info.get("data_file") or "")),
        rendered_dir,
        label="render data_file",
    )
    md_path = _path_within(
        Path(str(render_info.get("markdown_file") or "")),
        rendered_dir,
        label="render markdown_file",
    )
    if html_path != rendered_dir / html_name:
        raise ReviewError("render html_file does not match html_name")
    if data_file != rendered_dir / data_dir_name / "report-data.json":
        raise ReviewError("render data_file does not match data_dir_name")
    if md_path != rendered_dir / markdown_name:
        raise ReviewError("render markdown_file does not match markdown_name")
    if not html_path.is_file() or not data_file.is_file() or not md_path.is_file():
        raise ReviewError("rendered report artifacts are missing; run render again")
    return html_path, data_file, md_path, html_name, data_dir_name, markdown_name, req_key, timestamp


def _normalize_rendered_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _verify_rendered_content(
    html_path: Path,
    md_path: Path,
    data: dict[str, Any],
    *,
    data_dir_name: str = "",
) -> None:
    try:
        actual_html = html_path.read_text(encoding="utf-8")
        actual_markdown = md_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ReviewError(
            f"rendered report artifacts cannot be read: {type(exc).__name__}"
        ) from exc
    expected_html = render_html(data, data_dir_name=data_dir_name)
    if _normalize_rendered_newlines(actual_html) != _normalize_rendered_newlines(
        expected_html
    ):
        raise ReviewError(
            "rendered HTML is stale or does not match report-data.json; run render again"
        )
    expected_markdown = render_markdown(data)
    if _normalize_rendered_newlines(actual_markdown) != _normalize_rendered_newlines(
        expected_markdown
    ):
        raise ReviewError(
            "rendered Markdown is stale or does not match report-data.json; run render again"
        )


def _stage_publish_evidence_summary(
    *,
    run_dir: Path,
    run_id: str,
    publish_root: Path,
    summary_rel_path: str,
    extra_secrets: Sequence[str],
) -> tuple[dict[str, Any], int]:
    summary = build_lightweight_evidence_summary(
        run_dir=run_dir,
        run_id=run_id,
        extra_secrets=extra_secrets,
    )
    destination = _path_within(
        publish_root / summary_rel_path,
        publish_root,
        label="evidence summary destination",
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    write_json(destination, summary)
    return summary, destination.stat().st_size


def _git_add_paths(
    repo: Path,
    paths: Sequence[str],
) -> None:
    budget = 12000
    batch: list[str] = []
    size = 0

    def flush() -> None:
        if not batch:
            return
        command = ["git", "-C", repo, "add"]
        command.extend(["--", *batch])
        add = run(
            command,
            check=False,
        )
        if add.returncode != 0:
            raise ReviewError((add.stderr or add.stdout or "git add failed").strip())
        batch.clear()

    for raw_path in paths:
        path = str(raw_path)
        cost = len(path.encode("utf-16-le")) // 2 + 4
        if batch and size + cost > budget:
            flush()
            size = 0
        batch.append(path)
        size += cost
    flush()


def cmd_publish(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = run_dir_arg(args.run)
    config = load_config(getattr(args, "config", None))
    manifest = reconcile_execution_from_results(run_dir)

    def _record_publish(state: dict[str, Any], *, status: str = "") -> None:
        def _mutate(fresh: dict[str, Any]) -> None:
            fresh["publish"] = state
            if status:
                fresh["status"] = status

        update_run_manifest(run_dir, _mutate)

    if (
        not args.dry_run
        and not args.yes
        and bool((config.get("publish") or {}).get("require_yes", True))
    ):
        raise ReviewError("refusing to publish without --dry-run or --yes")
    if not (run_dir / "report-data.json").is_file():
        raise ReviewError("report-data.json not found; run build-report and render first")
    change_set = read_json(run_dir / "change-set.json") if (run_dir / "change-set.json").is_file() else None
    docs_index = read_json(run_dir / "docs-index.json") if (run_dir / "docs-index.json").is_file() else None
    data = read_json(run_dir / "report-data.json")
    errors = _validate_report_with_run_context(
        run_dir,
        manifest,
        change_set,
        docs_index,
        data,
        config=load_config(getattr(args, "config", None)),
    )
    if errors:
        return {"ok": False, "errors": errors}

    render_info = manifest.get("render")
    if not isinstance(render_info, dict):
        raise ReviewError("report has not been rendered for this run")
    (
        html_path,
        data_file,
        md_path,
        html_name,
        data_dir_name,
        markdown_name,
        req_key,
        timestamp,
    ) = _validate_render_artifacts(run_dir, manifest, render_info)
    if read_json(data_file) != data:
        raise ReviewError("rendered data copy differs from report-data.json; run render again")
    _verify_rendered_content(html_path, md_path, data, data_dir_name=data_dir_name)

    scope_groups = data["meta"].get("scopeGroups") or []
    end_bucket, module_bucket = _scope_bucket(scope_groups)
    end_bucket = _safe_path_component(end_bucket, "report end bucket")
    module_bucket = _safe_path_component(module_bucket, "report module bucket")
    raw_report_root = str(config["sekeuitest"].get("report_root") or "docs/审查报告")
    if (
        not raw_report_root.strip()
        or raw_report_root.startswith(("/", "\\"))
        or re.match(r"^[A-Za-z]:", raw_report_root)
    ):
        raise ReviewError("sekeuitest.report_root must be a relative path")
    report_root = raw_report_root.replace("\\", "/").strip("/")
    if not report_root or any(
        part in {"", ".", ".."} for part in report_root.split("/")
    ):
        raise ReviewError("sekeuitest.report_root must stay inside sekeuitest")
    for part in report_root.split("/"):
        _safe_path_component(part, "sekeuitest.report_root component")
    branch = str(
        (config.get("publish") or {}).get("branch")
        or config["sekeuitest"].get("branch")
        or "test"
    )
    rel_dir = f"{report_root}/{end_bucket}/{module_bucket}"
    rel_html = f"{rel_dir}/{html_name}"
    rel_data = f"{rel_dir}/{data_dir_name}/report-data.json"
    message = f"docs(review): #0000 add {timestamp}"
    for requirement in data["meta"]["requirements"]:
        if re.search(requirement_regex(str(requirement["id"])), message):
            raise ReviewError("commit message must not contain requirement numbers")
    run_id = _safe_path_component(manifest.get("run_id"), "run_id")
    temp_root = Path(str(config.get("temp_root") or "")).expanduser().resolve()
    if not str(config.get("temp_root") or "").strip() or temp_root == Path(temp_root.anchor):
        raise ReviewError("config.temp_root must be a safe non-empty directory")
    run_worktree_root = _path_within(
        temp_root / run_id,
        temp_root,
        label="run worktree root",
    )
    if run_worktree_root == temp_root:
        raise ReviewError("run worktree root must be inside config.temp_root")
    manifest_publish = str(
        (manifest.get("paths") or {}).get("publish_worktree") or ""
    ).strip()
    publish_root = _path_within(
        Path(manifest_publish)
        if manifest_publish
        else run_worktree_root / "publish" / "sekeuitest",
        run_worktree_root,
        label="publish worktree",
    )
    if publish_root == run_worktree_root:
        raise ReviewError("publish worktree must be inside the run worktree root")
    screenshot_refs = _iter_tc_screenshot_refs(data)
    screenshot_rel_paths = [
        f"{rel_dir}/{data_dir_name}/{rel}" for _, _, rel in screenshot_refs
    ]
    rendered_data_dir = (run_dir / "rendered" / data_dir_name).resolve()
    for rel_shot, rel_repo_path in zip(
        (item[2] for item in screenshot_refs), screenshot_rel_paths
    ):
        src_shot = _path_within(
            rendered_data_dir / rel_shot,
            rendered_data_dir,
            label="rendered TC screenshot",
        )
        if not src_shot.is_file() or src_shot.stat().st_size <= 0:
            raise ReviewError(f"rendered TC screenshot is missing; run render again: {src_shot}")
    add_paths = [rel_html, rel_data, *screenshot_rel_paths]
    plan = {
        "run_id": manifest.get("run_id"),
        "requirement_key": req_key,
        "timestamp": timestamp,
        "branch": branch,
        "html_path": rel_html,
        "data_path": rel_data,
        "screenshot_paths": screenshot_rel_paths,
        "screenshot_count": len(screenshot_rel_paths),
        "evidence_summary_path": None,
        "commit_message": message,
        "forcedAdd": False,
        "longPaths": False,
        "push": not args.no_push,
        "retry_limit": 2,
        "worktree": str(publish_root),
        "evidence": {
            "mode": "tc_screenshots",
            "path": f"{rel_dir}/{data_dir_name}/{TC_EVIDENCE_DIR_NAME}/",
            "screenshotCount": len(screenshot_rel_paths),
        },
        "cumora_document": {
            "name": markdown_name,
            "local_path": str(md_path),
            "action": "create_or_update_current_document",
        },
    }
    if args.dry_run:
        return {"ok": True, "dry_run": True, **plan}

    sekeuitest = Path(config["sekeuitest"]["path"]).expanduser().resolve()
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
            dest_html = publish_root / rel_html
            dest_data = publish_root / rel_data
            dest_html.parent.mkdir(parents=True, exist_ok=True)
            dest_data.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(html_path, dest_html)
            shutil.copyfile(data_file, dest_data)
            for rel_shot, rel_repo_path in zip(
                (item[2] for item in screenshot_refs), screenshot_rel_paths
            ):
                src_shot = _path_within(
                    rendered_data_dir / rel_shot,
                    rendered_data_dir,
                    label="rendered TC screenshot",
                )
                dest_shot = _path_within(
                    publish_root / rel_repo_path,
                    publish_root,
                    label="publish TC screenshot destination",
                )
                dest_shot.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src_shot, dest_shot)
            _git_add_paths(publish_root, add_paths)
            staged_paths = git_paths(
                publish_root, "diff", "--cached", "--name-only", "-z"
            )
            allowed_prefix = report_root + "/"
            expected_staged = sorted(add_paths)
            forbidden_staged = [
                path
                for path in staged_paths
                if ".data/" in f"/{path}"
                or "/.staging/" in f"/{path}"
                or path.endswith((".xml", ".log", ".jsonl", ".zip"))
                or (
                    path.endswith(".json")
                    and path != rel_data
                )
            ]
            if (
                staged_paths != expected_staged
                or any(not path.startswith(allowed_prefix) for path in staged_paths)
                or forbidden_staged
            ):
                raise ReviewError(
                    "staged paths violate publish scope: "
                    + ", ".join(staged_paths or ["<empty>"])
                )
            commit = run(
                ["git", "-C", publish_root, "commit", "-m", message],
                check=False,
            )
            if commit.returncode != 0:
                raise ReviewError((commit.stderr or commit.stdout or "git commit failed").strip())
            commit_sha = git(publish_root, "rev-parse", "HEAD")
            if args.no_push:
                local_ref = f"refs/cumora-review/{run_id}"
                git(sekeuitest, "update-ref", local_ref, commit_sha)
                cleanup_ok, cleanup_error = remove_worktree(sekeuitest, publish_root)
                _record_publish({
                    "status": "local_only",
                    "branch": branch,
                    "commit": commit_sha,
                    "local_ref": local_ref,
                    "commit_message": message,
                    "html_path": rel_html,
                    "data_path": rel_data,
                    "forcedAdd": False,
                    "longPaths": False,
                    "evidence": dict(plan["evidence"]),
                    "pushed": False,
                    "verified": False,
                    "attempts": attempts_used,
                    "worktree_cleaned": cleanup_ok,
                    "cleanup_warning": cleanup_error,
                    "recorded_at": now_iso(),
                })
                return {
                    "ok": True,
                    "dry_run": False,
                    "status": "local_only",
                    "commit": commit_sha,
                    "local_ref": local_ref,
                    **plan,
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
                if attempt < 2 and re.search(
                    r"rejected|non-fast-forward|fetch first|failed to push", detail, re.I
                ):
                    continue
                break
            verified, verify_error, remote_head = _verify_remote_files(
                sekeuitest, branch, commit_sha, expected_staged
            )
            if not verified:
                last_error = verify_error
                remove_worktree(sekeuitest, publish_root)
                break
            cleanup_ok, cleanup_error = remove_worktree(sekeuitest, publish_root)
            _record_publish({
                "status": "published",
                "branch": branch,
                "commit": commit_sha,
                "remote_sha": remote_head,
                "commit_message": message,
                "html_path": rel_html,
                "data_path": rel_data,
                "forcedAdd": False,
                "longPaths": False,
                "evidence": dict(plan["evidence"]),
                "pushed": True,
                "verified": True,
                "attempts": attempts_used,
                "worktree_cleaned": cleanup_ok,
                "cleanup_warning": cleanup_error,
                "published_at": now_iso(),
            }, status="published_html")
            return {
                "ok": True,
                "dry_run": False,
                "status": "published_html",
                "commit": commit_sha,
                "remote_verified": True,
                "warnings": [cleanup_error] if cleanup_error else [],
                **plan,
                "next_step": "Nova must create or update the Cumora current Markdown document from cumora_document.local_path and verify the write before reporting full completion.",
            }
        except ReviewError as exc:
            last_error = str(exc)
            if publish_root.exists():
                remove_worktree(sekeuitest, publish_root)
            if attempt < 2 and re.search(
                r"rejected|non-fast-forward|fetch first", last_error, re.I
            ):
                continue
            break

    _record_publish({
        "status": "publish_pending",
        "branch": branch,
        "commit": commit_sha,
        "commit_message": message,
        "html_path": rel_html,
        "data_path": rel_data,
        "forcedAdd": False,
        "longPaths": False,
        "pushed": False,
        "verified": False,
        "attempts": attempts_used,
        "error": last_error[:4000],
        "recorded_at": now_iso(),
    })
    return {
        "ok": False,
        "status": "publish_pending",
        "errors": [last_error or "publish failed"],
        **plan,
    }


def cmd_cleanup(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = run_dir_arg(args.run)
    manifest = load_run(run_dir)
    if not args.yes and not args.dry_run:
        raise ReviewError("refusing cleanup without --dry-run or --yes")
    raw_temp_root = str(
        (manifest.get("paths") or {}).get("temp_root") or ""
    ).strip()
    if not raw_temp_root:
        raise ReviewError(
            "refusing cleanup: run manifest is missing paths.temp_root"
        )
    temp_root_path = Path(raw_temp_root).expanduser()
    if not temp_root_path.is_absolute():
        raise ReviewError("refusing cleanup: paths.temp_root must be absolute")
    temp_root = temp_root_path.resolve()
    cwd = Path.cwd().resolve()
    if (
        temp_root == Path(temp_root.anchor)
        or temp_root == cwd
        or temp_root in cwd.parents
    ):
        raise ReviewError(
            "refusing cleanup: paths.temp_root is an unsafe directory"
        )
    actions: list[str] = []
    warnings: list[str] = []
    resolved_run_dir = run_dir.resolve()

    def reject_run_overlap(target: Path, label: str) -> None:
        if (
            target == resolved_run_dir
            or resolved_run_dir in target.parents
            or target in resolved_run_dir.parents
        ):
            raise ReviewError(
                f"refusing cleanup: {label} overlaps run directory"
            )

    planned_removals: list[tuple[str, Path, Path]] = []
    for repo in manifest.get("repos") or []:
        if not isinstance(repo, dict):
            continue
        raw_snapshot = str(repo.get("snapshot_path") or "").strip()
        if not raw_snapshot:
            continue
        snapshot = _path_within(
            Path(raw_snapshot),
            temp_root,
            label=f"snapshot worktree for {repo.get('name') or 'unknown repo'}",
        )
        if snapshot == temp_root:
            raise ReviewError("refusing cleanup: snapshot path equals temp_root")
        reject_run_overlap(snapshot, "snapshot worktree")
        if not snapshot.exists():
            continue
        repo_raw = str(repo.get("path") or "").strip()
        if not repo_raw:
            raise ReviewError(
                f"refusing cleanup: missing repository path for {snapshot}"
            )
        repo_root = Path(repo_raw).expanduser().resolve()
        if repo_root == Path(repo_root.anchor) or repo_root == cwd:
            raise ReviewError("refusing cleanup: repository path is unsafe")
        registered, detail = registered_linked_worktree(repo_root, snapshot)
        if not registered:
            raise ReviewError(
                f"refusing cleanup: snapshot worktree is not registered: "
                f"{snapshot}: {detail}"
            )
        planned_removals.append(("snapshot", repo_root, snapshot))
    raw_publish_root = str(
        (manifest.get("paths") or {}).get("publish_worktree") or ""
    ).strip()
    if raw_publish_root:
        publish_root = _path_within(
            Path(raw_publish_root),
            temp_root,
            label="publish worktree",
        )
        if publish_root == temp_root:
            raise ReviewError("refusing cleanup: publish path equals temp_root")
    else:
        publish_root = None
    if publish_root is not None:
        reject_run_overlap(publish_root, "publish worktree")
        if publish_root.exists():
            sekeuitest_raw = str(
                next(
                    (
                        repo.get("path", "")
                        for repo in manifest.get("repos") or []
                        if isinstance(repo, dict)
                        and repo.get("name") == "sekeuitest"
                    ),
                    "",
                )
            ).strip()
            if not sekeuitest_raw:
                raise ReviewError(
                    "refusing cleanup: sekeuitest repository path is missing"
                )
            sekeuitest_root = Path(sekeuitest_raw).expanduser().resolve()
            if (
                sekeuitest_root == Path(sekeuitest_root.anchor)
                or sekeuitest_root == cwd
            ):
                raise ReviewError(
                    "refusing cleanup: sekeuitest repository path is unsafe"
                )
            registered, detail = registered_linked_worktree(
                sekeuitest_root, publish_root
            )
            if not registered:
                raise ReviewError(
                    f"refusing cleanup: publish worktree is not registered: "
                    f"{publish_root}: {detail}"
                )
            planned_removals.append(
                ("publish", sekeuitest_root, publish_root)
            )
    for kind, repo_root, target in planned_removals:
        actions.append(f"remove {kind} worktree {target}")
        if not args.dry_run:
            ok, detail = remove_worktree(repo_root, target)
            if not ok:
                warnings.append(f"failed to remove {target}: {detail}")
    if not args.dry_run:
        for repo in manifest.get("repos") or []:
            if isinstance(repo, dict) and repo.get("path"):
                run(["git", "-C", Path(str(repo["path"])), "worktree", "prune"], check=False)
    if args.delete_run:
        resolved_run = run_dir.resolve()
        if resolved_run == temp_root or temp_root not in resolved_run.parents:
            raise ReviewError("refusing delete-run: run directory is outside temp_root")
        sekeuitest_raw = str(config_sekeuitest_path(manifest) or "").strip()
        if not sekeuitest_raw:
            raise ReviewError(
                "refusing delete-run: sekeuitest repository path is missing"
            )
        repository_roots = {
            Path(str(repo.get("path") or "")).expanduser().resolve()
            for repo in manifest.get("repos") or []
            if isinstance(repo, dict) and str(repo.get("path") or "").strip()
        }
        repository_roots.add(Path(sekeuitest_raw).expanduser().resolve())
        if any(
            resolved_run == repo_root or repo_root in resolved_run.parents
            for repo_root in repository_roots
        ):
            raise ReviewError("refusing delete-run: run directory is inside a repository")
        actions.append(f"remove local run directory {resolved_run}")
        if not args.dry_run:
            shutil.rmtree(resolved_run)
            if temp_root.is_dir() and not any(temp_root.iterdir()):
                temp_root.rmdir()
    elif not args.dry_run:
        cleanup_state = {
            "status": "ok" if not warnings else "partial",
            "cleaned_at": now_iso(),
            "warnings": warnings,
        }

        def _mutate(fresh: dict[str, Any]) -> None:
            fresh["cleanup"] = cleanup_state

        update_run_manifest(run_dir, _mutate)
    return {
        "ok": not warnings,
        "dry_run": bool(args.dry_run),
        "actions": actions,
        "warnings": warnings,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="check v6 prerequisites and remote reachability")
    doctor.add_argument("--config")
    doctor.add_argument("--no-ut", action="store_true", help="skip UT prerequisite checks")
    doctor.add_argument("--no-tc", action="store_true", help="skip TC prerequisite checks")
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(func=cmd_doctor)

    init_run = sub.add_parser("init-run", help="verify remotes and create detached read-only snapshots")
    init_run.add_argument("--requirements", nargs="+", required=True)
    init_run.add_argument("--config")
    init_run.add_argument("--channel", default="cumora")
    init_run.add_argument("--triggered-by", default="")
    init_run.add_argument("--message-id", default="")
    init_run.add_argument("--run-id", default="")
    init_run.add_argument("--no-ut", action="store_true", help="skip UT coverage explicitly")
    init_run.add_argument("--no-tc", action="store_true", help="skip TC browser execution explicitly")
    init_run.add_argument("--json", action="store_true")
    init_run.set_defaults(func=cmd_init_run)

    scan = sub.add_parser("scan", help="scan requirement commits in verified business snapshots")
    scan.add_argument("--run", required=True)
    scan.add_argument("--config")
    scan.add_argument("--confirmed-grep", action="append", default=[])
    scan.add_argument("--confirmed-suspected", action="append", default=[])
    scan.add_argument("--confirmed-merge", action="append", default=[])
    scan.add_argument("--confirmed-by", default="")
    scan.add_argument("--dependency", action="append", default=[])
    scan.add_argument("--json", action="store_true")
    scan.set_defaults(func=cmd_scan)

    index_docs = sub.add_parser("index-docs", help="locate source requirements and stage 1-4 documents")
    index_docs.add_argument("--run", required=True)
    index_docs.add_argument("--config")
    index_docs.add_argument("--json", action="store_true")
    index_docs.set_defaults(func=cmd_index_docs)

    source_text = sub.add_parser("source-text", help="extract readable text from referenced source documents")
    source_text.add_argument("--run", required=True)
    source_text.add_argument("--path", action="append", default=[])
    source_text.add_argument("--output")
    source_text.add_argument("--json", action="store_true")
    source_text.set_defaults(func=cmd_source_text)

    execute_ut = sub.add_parser(
        "execute-ut",
        help="run full-module unit tests and write normalized line/branch coverage",
    )
    execute_ut.add_argument("--run", required=True)
    execute_ut.add_argument("--config")
    execute_ut.add_argument("--timeout", type=int)
    execute_ut.add_argument("--json", action="store_true")
    execute_ut.set_defaults(func=cmd_execute_ut)

    discover_api = sub.add_parser(
        "discover-api",
        help="discover fail-closed API creation capabilities for TC fixtures",
    )
    discover_api.add_argument("--run", required=True)
    discover_api.add_argument("--config")
    discover_api.add_argument("--json", action="store_true")
    discover_api.set_defaults(func=cmd_discover_api)

    prepare_tc = sub.add_parser(
        "prepare-tc-plan",
        help="validate stage-4 documents and compile declarative TC actions",
    )
    prepare_tc.add_argument("--run", required=True)
    prepare_tc.add_argument("--config")
    prepare_tc_actions = prepare_tc.add_mutually_exclusive_group()
    prepare_tc_actions.add_argument("--actions", help="Nova-authored declarative tc-actions JSON")
    prepare_tc_actions.add_argument(
        "--emit-actions-template",
        help="write an empty actions template for every stage-4 case",
    )
    prepare_tc.add_argument(
        "--retry",
        action="store_true",
        help="compile updated tc-actions while preserving previous tc-result.json for --retry-blocked",
    )
    prepare_tc.add_argument("--json", action="store_true")
    prepare_tc.set_defaults(func=cmd_prepare_tc_plan)

    execute_tc = sub.add_parser(
        "execute-tc",
        help="execute the compiled stage-4 TC plan in an isolated ego-browser TaskSpace",
    )
    execute_tc.add_argument("--run", required=True)
    execute_tc.add_argument("--config")
    execute_tc.add_argument("--timeout", type=int, help="per-case timeout seconds")
    execute_tc.add_argument(
        "--retry-blocked",
        action="store_true",
        help="re-run blocked cases (at most 1 action-changing repair per case) and merge with previous results",
    )
    execute_tc.add_argument(
        "--workers",
        type=int,
        help="optional worker upper bound (cannot exceed safety preflight or resource budget)",
    )
    execute_tc.add_argument("--json", action="store_true")
    execute_tc.set_defaults(func=cmd_execute_tc)

    build_report = sub.add_parser("build-report", help="assemble validated report-data.json from merged issues")
    build_report.add_argument("--run", required=True)
    build_report.add_argument("--config")
    build_report.add_argument("--issues")
    build_report.add_argument("--review-time")
    build_report.add_argument("--report-tag")
    build_report.add_argument("--footer-note")
    build_report.add_argument(
        "--ut-result",
        help="optional path to the canonical <run-dir>/ut-result.json; external result paths are rejected",
    )
    build_report.add_argument(
        "--tc-result",
        help="optional path to the canonical <run-dir>/tc-result.json; external result paths are rejected",
    )
    build_report.add_argument("--json", action="store_true")
    build_report.set_defaults(func=cmd_build_report)

    validate = sub.add_parser("validate", help="validate report-data.json against v6 contracts")
    validate.add_argument("--run")
    validate.add_argument("--data")
    validate.add_argument("--issues")
    validate.add_argument("--config")
    validate.add_argument("--json", action="store_true")
    validate.set_defaults(func=cmd_validate)

    render = sub.add_parser("render", help="render fixed HTML and Markdown reports from report-data.json")
    render.add_argument("--run", required=True)
    render.add_argument("--timestamp")
    render.add_argument("--json", action="store_true")
    render.set_defaults(func=cmd_render)

    publish = sub.add_parser("publish", help="publish HTML and data to sekeuitest in an independent worktree")
    publish.add_argument("--run", required=True)
    publish.add_argument("--config")
    publish.add_argument("--dry-run", action="store_true")
    publish.add_argument("--yes", action="store_true")
    publish.add_argument("--no-push", action="store_true")
    publish.add_argument("--json", action="store_true")
    publish.set_defaults(func=cmd_publish)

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
        if getattr(args, "command", "") == "validate":
            if getattr(args, "issues", None) and not getattr(args, "run", None):
                raise ReviewError("validate --issues requires --run")
            if not any(getattr(args, key, None) for key in ("run", "data", "issues")):
                raise ReviewError("validate requires --run or --data")
        result = args.func(args)
    except ReviewError as exc:
        result = {"ok": False, "errors": [str(exc)]}
        emit(result, getattr(args, "json", False))
        return 2
    emit(result, getattr(args, "json", False))
    return 0 if result.get("ok", True) else 2


if __name__ == "__main__":
    raise SystemExit(main())
