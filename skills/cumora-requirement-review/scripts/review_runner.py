#!/usr/bin/env python3
"""Cumora requirement review runner (spec v5)."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

from review_common import (
    ROLES,
    SCHEMA_VERSION,
    SCOPE_NOTE,
    SPEC_VERSION,
    STAGES,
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
    now_iso,
    parse_front_matter,
    read_json,
    remove_worktree,
    requirement_key,
    requirement_regex,
    review_time_for_zone,
    run,
    run_dir_arg,
    save_run,
    sha256_file,
    strict_requirement_list,
    timestamp_for_zone,
    tool_info,
    verify_remote_test_ref,
    which,
    write_json,
    write_text,
)
from review_report import (
    _derive_scope_groups,
    _scope_bucket,
    _sort_requirements,
    build_report_data,
    render_html,
    render_markdown,
    validate_report_data,
)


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

    for filename in ("report.template.html", "report.template.md"):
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
            "v4 configuration fields are ignored by v5: " + ", ".join(sorted(set(deprecated)))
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


def cmd_init_run(args: argparse.Namespace) -> dict[str, Any]:
    config = load_config(args.config)
    requirements = normalize_requirements(args.requirements)
    req_key = requirement_key(requirements)
    timezone_name = str(config.get("timezone") or "Asia/Shanghai")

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
                "prompt_version": "v5",
            }
            for role in ROLES
        ],
        "paths": {
            "run_dir": str(run_dir),
            "temp_root": str(temp_root),
            "publish_worktree": str(temp_root / "publish" / "sekeuitest"),
        },
    }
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
        "repos": [
            {
                "name": item["name"],
                "branch": item["branch"],
                "snapshot_sha": item["snapshot_sha"],
            }
            for item in repos_manifest
        ],
    }


def cmd_scan(args: argparse.Namespace) -> dict[str, Any]:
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
        manifest["scan_status"] = "not_found"
        save_run(run_dir, manifest)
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
        path = raw_path.replace("\\", "/")
        if not separator or repo_name not in snapshots or not path:
            raise ReviewError("--dependency must be <business-repo>:<path>")
        repo_row = next(
            repo for repo in business_repos if repo.get("name") == repo_name
        )
        snapshot = Path(str(repo_row.get("snapshot_path") or ""))
        if not (snapshot / path).is_file():
            raise ReviewError(f"dependency not found in snapshot: {repo_name}:{path}")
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
    manifest["scan_status"] = "ok"
    manifest["change_set"] = str(run_dir / "change-set.json")
    save_run(run_dir, manifest)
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
    manifest["scope"]["end"] = end_bucket
    manifest["scope"]["module"] = module_bucket
    manifest["scope"]["scope_groups"] = scope_groups
    manifest["documents"] = documents_public
    manifest["source_documents"] = [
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
    manifest.setdefault("paths", {})["report_bucket"] = (
        f"{report_root}/{end_bucket}/{module_bucket}"
    )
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
    save_run(run_dir, manifest)
    return {
        "ok": True,
        "run_id": manifest.get("run_id"),
        "docs_index": str(run_dir / "docs-index.json"),
        "scope": manifest["scope"],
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


def _load_issues_input(path: Path) -> list[dict[str, Any]]:
    data = read_json(path)
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict) and isinstance(data.get("issues"), list):
        return [item for item in data["issues"] if isinstance(item, dict)]
    raise ReviewError("issues input must be a JSON array or an object with an 'issues' array")


def cmd_build_report(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = run_dir_arg(args.run)
    manifest = load_run(run_dir)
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
    review_time = getattr(args, "review_time", None) or review_time_for_zone(timezone_name)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", review_time):
        raise ReviewError("--review-time must match YYYY-MM-DD HH:mm")
    data = build_report_data(
        manifest,
        change_set,
        docs_index,
        raw_issues,
        timezone_name=timezone_name,
        review_time=review_time,
        report_tag=getattr(args, "report_tag", None),
        footer_note=getattr(args, "footer_note", None),
    )
    errors = validate_report_data(
        data, manifest=manifest, change_set=change_set, docs_index=docs_index
    )
    if errors:
        return {
            "ok": False,
            "status": "invalid",
            "errors": errors,
            "report_data": str(run_dir / "report-data.json"),
        }
    write_json(run_dir / "report-data.json", data)
    manifest["status"] = "report_data_ready"
    manifest["report_data"] = str(run_dir / "report-data.json")
    save_run(run_dir, manifest)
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
        },
    }


def cmd_validate(args: argparse.Namespace) -> dict[str, Any]:
    if getattr(args, "data", None):
        data_file = Path(args.data).expanduser().resolve()
        data = read_json(data_file)
        errors = validate_report_data(data)
        return {"ok": not errors, "errors": errors, "warnings": []}

    run_dir = run_dir_arg(args.run)
    data_file = run_dir / "report-data.json"
    if not data_file.is_file():
        raise ReviewError(f"report-data.json not found in run directory: {run_dir}")
    manifest = load_run(run_dir)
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
    errors = validate_report_data(
        data, manifest=manifest, change_set=change_set, docs_index=docs_index
    )
    return {
        "ok": not errors,
        "run_id": manifest.get("run_id"),
        "report_data": str(data_file),
        "errors": errors,
        "warnings": [],
    }


def _load_run_context(run_dir: Path) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    manifest = load_run(run_dir)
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
    errors = validate_report_data(
        data,
        manifest=manifest,
        change_set=change_set or None,
        docs_index=docs_index or None,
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
    html_text = render_html(data)
    md_text = render_markdown(data)
    write_text(html_path, html_text)
    write_json(data_file, data)
    write_text(md_path, md_text)

    scope_groups = data["meta"].get("scopeGroups") or []
    end_bucket, module_bucket = _scope_bucket(scope_groups)
    manifest["scope"]["end"] = end_bucket
    manifest["scope"]["module"] = module_bucket
    manifest["scope"]["scope_groups"] = scope_groups
    manifest["render"] = {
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
    if manifest.get("status") not in {"published", "published_html"}:
        manifest["status"] = "rendered"
    save_run(run_dir, manifest)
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
) -> tuple[bool, str]:
    try:
        remote_sha = ls_remote_sha(repo, branch)
    except ReviewError as exc:
        return False, str(exc)
    if remote_sha != expected_sha:
        return False, f"remote SHA {remote_sha} != published SHA {expected_sha}"
    for rel_path in rel_paths:
        ok, output = git_ok(repo, "cat-file", "-e", f"{remote_sha}:{rel_path}")
        if not ok:
            return False, f"remote file not verified: {rel_path}: {output}"
    return True, ""


def cmd_publish(args: argparse.Namespace) -> dict[str, Any]:
    run_dir = run_dir_arg(args.run)
    config = load_config(getattr(args, "config", None))
    manifest = load_run(run_dir)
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
    errors = validate_report_data(
        data, manifest=manifest, change_set=change_set, docs_index=docs_index
    )
    if errors:
        return {"ok": False, "errors": errors}

    render_info = manifest.get("render")
    if not isinstance(render_info, dict):
        raise ReviewError("report has not been rendered for this run")
    html_path = Path(str(render_info.get("html_file") or ""))
    data_file = Path(str(render_info.get("data_file") or ""))
    md_path = Path(str(render_info.get("markdown_file") or ""))
    if not html_path.is_file() or not data_file.is_file() or not md_path.is_file():
        raise ReviewError("rendered report artifacts are missing; run render again")
    if read_json(data_file) != data:
        raise ReviewError("rendered data copy differs from report-data.json; run render again")

    scope_groups = data["meta"].get("scopeGroups") or []
    end_bucket, module_bucket = _scope_bucket(scope_groups)
    req_key = data["meta"]["requirementKey"]
    timestamp = str(render_info.get("timestamp") or "")
    html_name = str(render_info.get("html_name") or f"{req_key}-{timestamp}-审查报告.html")
    data_dir_name = str(render_info.get("data_dir_name") or f"{req_key}-{timestamp}-data")
    report_root = str(config["sekeuitest"].get("report_root") or "docs/审查报告").strip("/")
    branch = str(
        (config.get("publish") or {}).get("branch")
        or config["sekeuitest"].get("branch")
        or "test"
    )
    rel_dir = f"{report_root}/{end_bucket}/{module_bucket}"
    rel_html = f"{rel_dir}/{html_name}"
    rel_data = f"{rel_dir}/{data_dir_name}/report-data.json"
    message = f"docs(review): add {timestamp}"
    for requirement in data["meta"]["requirements"]:
        if re.search(requirement_regex(str(requirement["id"])), message):
            raise ReviewError("commit message must not contain requirement numbers")
    publish_root = Path(
        str((manifest.get("paths") or {}).get("publish_worktree") or "")
        or str(Path(config["temp_root"]) / str(manifest.get("run_id")) / "publish" / "sekeuitest")
    )
    plan = {
        "run_id": manifest.get("run_id"),
        "requirement_key": req_key,
        "timestamp": timestamp,
        "branch": branch,
        "html_path": rel_html,
        "data_path": rel_data,
        "commit_message": message,
        "push": not args.no_push,
        "retry_limit": 2,
        "worktree": str(publish_root),
        "cumora_document": {
            "name": render_info.get("markdown_name") or f"{req_key}-审查报告.md",
            "local_path": str(md_path),
            "action": "create_or_update_current_document",
        },
    }
    if args.dry_run:
        return {"ok": True, "dry_run": True, **plan}

    sekeuitest = Path(config["sekeuitest"]["path"])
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
            add = run(
                ["git", "-C", publish_root, "add", "--", rel_html, rel_data],
                check=False,
            )
            if add.returncode != 0:
                raise ReviewError((add.stderr or add.stdout or "git add failed").strip())
            staged_paths = git_paths(
                publish_root, "diff", "--cached", "--name-only", "-z"
            )
            allowed_prefix = report_root + "/"
            if (
                staged_paths != sorted([rel_html, rel_data])
                or any(not path.startswith(allowed_prefix) for path in staged_paths)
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
                cleanup_ok, cleanup_error = remove_worktree(sekeuitest, publish_root)
                manifest["publish"] = {
                    "status": "local_only",
                    "branch": branch,
                    "commit": commit_sha,
                    "commit_message": message,
                    "html_path": rel_html,
                    "data_path": rel_data,
                    "pushed": False,
                    "verified": False,
                    "attempts": attempts_used,
                    "worktree_cleaned": cleanup_ok,
                    "cleanup_warning": cleanup_error,
                    "recorded_at": now_iso(),
                }
                save_run(run_dir, manifest)
                return {
                    "ok": True,
                    "dry_run": False,
                    "status": "local_only",
                    "commit": commit_sha,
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
            verified, verify_error = _verify_remote_files(
                sekeuitest, branch, commit_sha, [rel_html, rel_data]
            )
            if not verified:
                last_error = verify_error
                remove_worktree(sekeuitest, publish_root)
                break
            cleanup_ok, cleanup_error = remove_worktree(sekeuitest, publish_root)
            manifest["publish"] = {
                "status": "published",
                "branch": branch,
                "commit": commit_sha,
                "remote_sha": commit_sha,
                "commit_message": message,
                "html_path": rel_html,
                "data_path": rel_data,
                "pushed": True,
                "verified": True,
                "attempts": attempts_used,
                "worktree_cleaned": cleanup_ok,
                "cleanup_warning": cleanup_error,
                "published_at": now_iso(),
            }
            manifest["status"] = "published_html"
            save_run(run_dir, manifest)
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

    manifest = load_run(run_dir)
    manifest["publish"] = {
        "status": "publish_pending",
        "branch": branch,
        "commit": commit_sha,
        "commit_message": message,
        "html_path": rel_html,
        "data_path": rel_data,
        "pushed": False,
        "verified": False,
        "attempts": attempts_used,
        "error": last_error[:4000],
        "recorded_at": now_iso(),
    }
    save_run(run_dir, manifest)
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
    actions: list[str] = []
    warnings: list[str] = []
    for repo in manifest.get("repos") or []:
        if not isinstance(repo, dict):
            continue
        snapshot = Path(str(repo.get("snapshot_path") or ""))
        if not str(snapshot) or not snapshot.exists():
            continue
        actions.append(f"remove snapshot worktree {snapshot}")
        if not args.dry_run:
            ok, detail = remove_worktree(Path(str(repo.get("path") or "")), snapshot)
            if not ok:
                warnings.append(f"failed to remove {snapshot}: {detail}")
    publish_root = Path(str((manifest.get("paths") or {}).get("publish_worktree") or ""))
    if str(publish_root) and publish_root.exists():
        actions.append(f"remove publish worktree {publish_root}")
        if not args.dry_run:
            sekeuitest_path = Path(
                str(
                    next(
                        (
                            repo.get("path", "")
                            for repo in manifest.get("repos") or []
                            if isinstance(repo, dict) and repo.get("name") == "sekeuitest"
                        ),
                        "",
                    )
                )
            )
            ok, detail = remove_worktree(sekeuitest_path, publish_root)
            if not ok:
                warnings.append(f"failed to remove {publish_root}: {detail}")
    if not args.dry_run:
        for repo in manifest.get("repos") or []:
            if isinstance(repo, dict) and repo.get("path"):
                run(["git", "-C", Path(str(repo["path"])), "worktree", "prune"], check=False)
    if args.delete_run:
        temp_root = Path(str((manifest.get("paths") or {}).get("temp_root") or "")).resolve()
        resolved_run = run_dir.resolve()
        if not temp_root or (
            resolved_run != temp_root and temp_root not in resolved_run.parents
        ):
            raise ReviewError("refusing delete-run: run directory is outside temp_root")
        sekeuitest_root = Path(str(config_sekeuitest_path(manifest))).resolve()
        if sekeuitest_root and (
            resolved_run == sekeuitest_root or sekeuitest_root in resolved_run.parents
        ):
            raise ReviewError("refusing delete-run: run directory is inside sekeuitest")
        actions.append(f"remove local run directory {resolved_run}")
        if not args.dry_run:
            shutil.rmtree(resolved_run)
            if temp_root.is_dir() and not any(temp_root.iterdir()):
                temp_root.rmdir()
    elif not args.dry_run:
        manifest["cleanup"] = {
            "status": "ok" if not warnings else "partial",
            "cleaned_at": now_iso(),
            "warnings": warnings,
        }
        save_run(run_dir, manifest)
    return {
        "ok": not warnings,
        "dry_run": bool(args.dry_run),
        "actions": actions,
        "warnings": warnings,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="check v5 prerequisites and remote reachability")
    doctor.add_argument("--config")
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(func=cmd_doctor)

    init_run = sub.add_parser("init-run", help="verify remotes and create detached read-only snapshots")
    init_run.add_argument("--requirements", nargs="+", required=True)
    init_run.add_argument("--config")
    init_run.add_argument("--channel", default="cumora")
    init_run.add_argument("--triggered-by", default="")
    init_run.add_argument("--message-id", default="")
    init_run.add_argument("--run-id", default="")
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

    build_report = sub.add_parser("build-report", help="assemble validated report-data.json from merged issues")
    build_report.add_argument("--run", required=True)
    build_report.add_argument("--issues")
    build_report.add_argument("--review-time")
    build_report.add_argument("--report-tag")
    build_report.add_argument("--footer-note")
    build_report.add_argument("--json", action="store_true")
    build_report.set_defaults(func=cmd_build_report)

    validate = sub.add_parser("validate", help="validate report-data.json against v5 contracts")
    validate.add_argument("--run")
    validate.add_argument("--data")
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
        if getattr(args, "command", "") == "validate" and not getattr(args, "run", None) and not getattr(args, "data", None):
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
