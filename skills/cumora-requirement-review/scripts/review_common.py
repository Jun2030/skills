#!/usr/bin/env python3
"""Shared primitives for the Cumora requirement-review skill (spec v4)."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence


SKILL_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_DIR = SKILL_ROOT / "references" / "schemas"
DEFAULT_CONFIG = SKILL_ROOT / "config" / "review.config.example.json"
SPEC_VERSION = "4.0"
SCHEMA_VERSION = "1.0"

REQUIRED_DOC_TYPES = [
    "阶段一-需求澄清文档",
    "阶段二-UI文档",
    "阶段三-技术方案文档",
    "阶段四-测试用例文档",
]
ALL_DOC_TYPES = REQUIRED_DOC_TYPES + [
    "阶段五-实现交付文档",
    "阶段六-测试与修复报告",
    "阶段七-质量审查与验收报告",
]
SEVERITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
VERDICTS = {"通过", "有条件通过", "不通过", "无法判定"}
ROLES = ["Nova", "Atlas", "Bram", "Iris"]
ROLE_ORDER = {name: index for index, name in enumerate(ROLES)}
MINIMUM_CHECKS = [
    "AC-BASELINE",
    "DOC-SOURCE",
    "CODE-CHANGE-SET",
    "CHAIN-CRITICAL",
    "SECURITY-CHANGED",
    "TEST-DESIGN",
    "TC-CRITICAL",
    "UT-COLLECT",
    "P0P1-REVIEW",
]
RULE_CONCLUSIONS = {
    "R1_BLOCKING": "不通过",
    "R2_UNDETERMINED": "无法判定",
    "R3_CONDITIONAL": "有条件通过",
    "R4_PASS": "通过",
}
UT_REPOS = [
    "recircle-platform",
    "recircle-platform-front",
    "recircle-business-mobile",
]


class ReviewError(RuntimeError):
    pass


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ReviewError(f"missing file: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ReviewError(f"invalid JSON: {path}: {exc}") from exc


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def canonical_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hash_text(text: str) -> str:
    return hash_bytes(text.encode("utf-8"))


def canonical_hash(data: Any) -> str:
    return f"sha256:{hash_text(canonical_json(data))}"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run(
    args: Sequence[Any],
    cwd: Path | None = None,
    timeout: int = 180,
    check: bool = False,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    command = [str(item) for item in args]
    if command:
        executable = command[0]
        if not Path(executable).is_absolute() and not re.search(r"[\\/]", executable):
            resolved = shutil.which(executable)
            if resolved:
                command[0] = resolved
        resolved_executable = command[0]
        if os.name == "nt" and resolved_executable.lower().endswith((".cmd", ".bat")):
            comspec = os.environ.get("COMSPEC", "cmd.exe")
            command = [comspec, "/d", "/s", "/c", resolved_executable, *command[1:]]
    try:
        result = subprocess.run(
            command,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            env=env,
        )
    except FileNotFoundError as exc:
        raise ReviewError(f"command not found: {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ReviewError(f"command timed out after {timeout}s: {' '.join(command)}") from exc
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise ReviewError(f"command failed ({result.returncode}): {' '.join(command)}\n{detail}")
    return result


def git(repo: Path, *args: Any, check: bool = True, timeout: int = 180) -> str:
    result = run(["git", "-C", repo, *args], check=check, timeout=timeout)
    return (result.stdout or "").strip()


def git_ok(repo: Path, *args: Any) -> tuple[bool, str]:
    result = run(["git", "-C", repo, *args], check=False)
    output = (result.stdout or result.stderr or "").strip()
    return result.returncode == 0, output


def git_bytes(repo: Path, *args: Any) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(repo), *[str(item) for item in args]],
        capture_output=True,
        timeout=180,
        check=False,
    )
    if result.returncode != 0:
        raise ReviewError(
            f"git command failed: {' '.join(str(item) for item in args)}\n"
            + result.stderr.decode("utf-8", errors="replace")
        )
    return result.stdout


def git_show_text(repo: Path, ref: str, rel_path: str) -> str:
    return git_bytes(repo, "show", f"{ref}:{rel_path}").decode("utf-8", errors="replace")


def which(name: str) -> str:
    return shutil.which(name) or ""


def resolve_path(value: str, base: Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    return path.resolve()


def _load_yaml_or_json(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in {".yaml", ".yml"}:
        try:
            import yaml  # type: ignore
        except Exception as exc:
            raise ReviewError("PyYAML is required to read YAML config; use JSON instead") from exc
        return yaml.safe_load(text) or {}
    return json.loads(text)


def load_config(path: str | None) -> dict[str, Any]:
    candidates: list[Path] = []
    if path:
        candidates.append(Path(path).expanduser())
    if os.environ.get("REVIEW_CONFIG"):
        candidates.append(Path(os.environ["REVIEW_CONFIG"]).expanduser())
    candidates.extend(
        [
            SKILL_ROOT / "review.config.json",
            SKILL_ROOT / "review.config.yaml",
            DEFAULT_CONFIG,
        ]
    )
    config_path = next((item for item in candidates if item.is_file()), None)
    if not config_path:
        raise ReviewError(
            "review config not found; copy config/review.config.example.json to review.config.json"
        )
    try:
        config = _load_yaml_or_json(config_path)
    except json.JSONDecodeError as exc:
        raise ReviewError(f"invalid config JSON: {config_path}: {exc}") from exc
    if not isinstance(config, dict):
        raise ReviewError(f"config must be an object: {config_path}")

    base = config_path.resolve().parent
    config["_config_path"] = str(config_path.resolve())
    if os.environ.get("REVIEW_TEMP_ROOT"):
        config["temp_root"] = os.environ["REVIEW_TEMP_ROOT"]
    config["temp_root"] = str(resolve_path(config.get("temp_root", "review-worktrees"), base))

    sekeuitest = config.get("sekeuitest") or {}
    if os.environ.get("REVIEW_SEKEUITEST_PATH"):
        sekeuitest["path"] = os.environ["REVIEW_SEKEUITEST_PATH"]
    sekeuitest["path"] = str(resolve_path(sekeuitest.get("path", "../sekeuitest"), base))
    sekeuitest.setdefault("branch", os.environ.get("REVIEW_SEKEUITEST_BRANCH", "test"))
    sekeuitest.setdefault("report_root", "docs/审查报告")
    config["sekeuitest"] = sekeuitest

    for repo in config.get("repos") or []:
        repo["path"] = str(resolve_path(repo.get("path", repo.get("name", "")), base))
        repo.setdefault("branch", "test")

    tc = config.setdefault("tc", {})
    if os.environ.get("REVIEW_TC_ENV"):
        tc["env"] = os.environ["REVIEW_TC_ENV"]
    tc.setdefault("env", "v1_test")
    code_review = config.setdefault("code_review", {})
    code_review.setdefault("ocr_enabled", False)
    publish = config.setdefault("publish", {})
    publish.setdefault("branch", sekeuitest["branch"])
    publish.setdefault("require_yes", True)
    return config


def parse_simple_yaml(block: str) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for line in block.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            continue
        key, raw = stripped.split(":", 1)
        key = key.strip()
        raw = raw.strip()
        if not raw:
            data[key] = ""
            continue
        if raw == "[]":
            data[key] = []
            continue
        try:
            data[key] = ast.literal_eval(raw)
        except (ValueError, SyntaxError):
            data[key] = raw.strip("'\"")
    return data


def parse_front_matter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---"):
        return {}, text
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        return {}, text
    block = "\n".join(lines[1:end])
    try:
        import yaml  # type: ignore

        data = yaml.safe_load(block) or {}
    except Exception:
        data = parse_simple_yaml(block)
    if not isinstance(data, dict):
        data = {}
    return data, "\n".join(lines[end + 1 :])


def as_list(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()]


def normalized_requirements(value: Any) -> list[str]:
    result = []
    for item in as_list(value):
        item = item.strip().lstrip("#")
        if item.isdigit():
            result.append(str(int(item)))
    return sorted(set(result), key=int)


def strict_requirement_list(value: Any) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    if value is None:
        return [], ["requirements is required"]
    if not isinstance(value, list):
        return [], ["requirements must be a string array"]
    result: list[str] = []
    for item in value:
        if not isinstance(item, str):
            errors.append("requirements items must be strings, not numbers/objects")
            continue
        token = item.strip().lstrip("#")
        if not token.isdigit():
            errors.append(f"invalid requirement number in front-matter: {item!r}")
            continue
        result.append(str(int(token)))
    return sorted(set(result), key=int), errors


def normalize_requirements(values: Iterable[str]) -> list[str]:
    result: set[str] = set()
    for value in values:
        for token in re.split(r"[,，、\s]+", str(value)):
            token = token.strip().lstrip("#")
            if not token:
                continue
            if not token.isdigit():
                raise ReviewError(f"requirement number must be digits: {token}")
            result.add(str(int(token)))
    if not result:
        raise ReviewError("at least one requirement number is required")
    return sorted(result, key=int)


def requirement_key(requirements: Iterable[str]) -> str:
    return "-".join(sorted({str(int(item)) for item in requirements}, key=int))


def requirement_regex(requirement: str) -> str:
    return rf"(^|[^0-9!#])#?{re.escape(requirement)}([^0-9]|$)"


def _yaml_scalar(raw: str) -> str:
    value = raw.strip()
    if not value or value.startswith("#"):
        return ""
    if value[0] in {'"', "'"}:
        end = value.find(value[0], 1)
        return value[1:end] if end != -1 else value[1:]
    return re.split(r"\s+#", value, maxsplit=1)[0].strip()


def read_sekeuitest_tc_env(sekeuitest: Path, env_name: str) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", env_name):
        return {}
    path = sekeuitest / "config" / f"{env_name}.yml"
    if not path.is_file():
        return {}
    parsed: dict[str, Any] = {}
    try:
        import yaml  # type: ignore

        loaded = yaml.safe_load(path.read_text(encoding="utf-8", errors="replace"))
        if isinstance(loaded, dict):
            parsed = loaded
    except Exception:
        parsed = {}
    if not parsed:
        sections: dict[str, dict[str, str]] = {}
        current = ""
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not raw.strip() or raw.lstrip().startswith("#"):
                continue
            indent = len(raw) - len(raw.lstrip(" "))
            stripped = raw.strip()
            if indent == 0 and stripped.endswith(":"):
                current = stripped[:-1].strip().strip("\"'")
                sections.setdefault(current, {})
                continue
            if current and ":" in stripped:
                key, value = stripped.split(":", 1)
                sections[current][key.strip().strip("\"'")] = _yaml_scalar(value)
        parsed = sections

    def pick(*names: str) -> dict[str, Any]:
        for name in names:
            value = parsed.get(name)
            if isinstance(value, dict):
                return value
        return {}

    web = pick("v1web", "web")
    mobile = pick("v1app", "app")
    execution = pick("execution")
    user = pick("user")
    second_user = pick("second_user")
    account_present = any(
        key in section and section.get(key) not in (None, "")
        for section in (user, second_user)
        for key in ("user_phone", "password")
    )
    return {
        "env": env_name,
        "config_path": str(path),
        "web": {
            "base_url": str(web.get("base_url") or ""),
            "home_page": str(web.get("home_page") or ""),
            "company_name": str(web.get("company_name") or ""),
        },
        "mobile": {
            "base_url": str(mobile.get("base_url") or ""),
            "home_page": str(mobile.get("home_page") or ""),
        },
        "env_seke": str(execution.get("env_seke") or ""),
        "batch_id": str(execution.get("batch_id") or ""),
        "account_config_present": account_present,
    }


def _sanitize_account_refs(values: Any) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = []
    if not isinstance(values, list):
        return refs
    for item in values:
        if not isinstance(item, dict):
            continue
        refs.append(
            {
                "alias": str(item.get("alias") or ""),
                "role": str(item.get("role") or ""),
                "tenant_ref": str(item.get("tenant_ref") or ""),
                "write_allowed": bool(item.get("write_allowed", False)),
            }
        )
    return refs


def _sanitize_deployments(values: Any) -> list[dict[str, Any]]:
    deployments: list[dict[str, Any]] = []
    if not isinstance(values, list):
        return deployments
    for item in values:
        if not isinstance(item, dict):
            continue
        deployments.append(
            {
                "component": str(item.get("component") or ""),
                "repo": str(item.get("repo") or ""),
                "url": str(item.get("url") or ""),
                "actual_commit": str(item.get("actual_commit") or ""),
                "build_id": str(item.get("build_id") or ""),
                "artifact_sha256": str(item.get("artifact_sha256") or ""),
                "verified_by": str(item.get("verified_by") or ""),
                "evidence_ref": str(item.get("evidence_ref") or ""),
                "observed_at": str(item.get("observed_at") or ""),
                "matches_snapshot": item.get("matches_snapshot") is True,
            }
        )
    return deployments


def resolve_tc(config: dict[str, Any]) -> dict[str, Any]:
    tc = dict(config.get("tc") or {})
    env_name = str(tc.get("env") or "v1_test").strip()
    env = read_sekeuitest_tc_env(Path(config["sekeuitest"]["path"]), env_name)
    web = env.get("web") or {}
    mobile = env.get("mobile") or {}
    deployments = _sanitize_deployments(tc.get("deployments"))
    return {
        "env": env_name,
        "env_config": env.get("config_path", ""),
        "base_url": tc.get("base_url") or web.get("base_url", ""),
        "mobile_base_url": tc.get("mobile_base_url") or mobile.get("base_url", ""),
        "home_page": web.get("home_page", ""),
        "mobile_home_page": mobile.get("home_page", ""),
        "company_name": tc.get("company_name") or web.get("company_name", ""),
        "env_seke": env.get("env_seke", ""),
        "test_data_version": str(tc.get("test_data_version") or ""),
        "account_refs": _sanitize_account_refs(tc.get("account_refs")),
        "account_config_present": bool(env.get("account_config_present")),
        "deployments": deployments,
        "write_allowed": bool(tc.get("write_allowed", False)),
    }


def doc_type_from_name(name: str) -> str:
    for doc_type in ALL_DOC_TYPES:
        if doc_type in name:
            return doc_type
    return "未识别文档类型"


def is_excluded_doc(rel: Path) -> bool:
    return any(part in {"_meta", "审查报告", "源需求"} for part in rel.parts)


def file_kind(repo_kind: str, repo_name: str, path: str) -> str:
    p = path.replace("\\", "/")
    lower = p.lower()
    if lower.endswith((".md", ".txt", ".rst", ".adoc")):
        return "doc"
    if repo_name == "recircle-platform":
        if "/src/main/java/" in f"/{p}" and lower.endswith(".java"):
            return "production_source"
        if "/src/test/" in f"/{p}" or lower.endswith("test.java"):
            return "test"
    if repo_kind in {"front", "mobile"}:
        if p.startswith("src/") and lower.endswith((".js", ".jsx", ".ts", ".tsx", ".vue")):
            if re.search(r"(^|/)(__tests__|tests?)/|\.(test|spec)\.[^.]+$", p, re.IGNORECASE):
                return "test"
            return "production_source"
    if any(
        token in lower
        for token in (
            "/target/",
            "/dist/",
            "/node_modules/",
            "/coverage/",
            ".min.js",
            "/generated/",
        )
    ):
        return "generated"
    if lower.endswith(
        (".yml", ".yaml", ".json", ".xml", ".properties", ".env", ".ini", ".conf", ".toml")
    ):
        return "config"
    if re.search(r"\.(test|spec)\.[^.]+$", p, re.IGNORECASE):
        return "test"
    return "other"


def is_code_file(path: str, kind: str, repo_name: str = "") -> bool:
    return file_kind(kind, repo_name, path) == "production_source"


def changed_files_for_commit(worktree: Path, commit_hash: str) -> list[str]:
    output = git(
        worktree,
        "diff-tree",
        "--no-commit-id",
        "--name-only",
        "-r",
        commit_hash,
        check=False,
    )
    return [line.strip() for line in output.splitlines() if line.strip()]


def changed_files_with_status(worktree: Path, commit_hash: str) -> list[dict[str, str]]:
    output = git(
        worktree,
        "diff-tree",
        "--no-commit-id",
        "--name-status",
        "-r",
        "-M",
        commit_hash,
        check=False,
    )
    files: list[dict[str, str]] = []
    for line in output.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        status = parts[0].strip()
        path = parts[-1].strip().replace("\\", "/")
        if path:
            files.append({"path": path, "status": status})
    return files


def git_divergence(repo: Path, upstream: str = "origin/test") -> tuple[int, int, bool]:
    ok, output = git_ok(repo, "rev-list", "--left-right", "--count", f"HEAD...{upstream}")
    if not ok:
        return 0, 0, False
    parts = output.split()
    if len(parts) != 2:
        return 0, 0, False
    try:
        return int(parts[0]), int(parts[1]), True
    except ValueError:
        return 0, 0, False


def ls_remote_sha(repo: Path, branch: str) -> str:
    ref = f"refs/heads/{branch}"
    result = run(["git", "-C", repo, "ls-remote", "origin", ref], timeout=60, check=False)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise ReviewError(f"git ls-remote failed for {repo} ({ref}): {detail}")
    for line in (result.stdout or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == ref and re.fullmatch(r"[0-9a-f]{40}", parts[0]):
            return parts[0]
    raise ReviewError(f"remote branch not found: {repo} {ref}")


def verify_remote_test_ref(repo: Path, branch: str = "test") -> dict[str, Any]:
    if not (repo / ".git").is_dir():
        raise ReviewError(f"not a git repo: {repo}")
    remote = git(repo, "remote", "get-url", "origin", check=False)
    if not remote:
        raise ReviewError(f"git remote 'origin' not configured: {repo}")
    local_ref_before = git(repo, "rev-parse", f"refs/remotes/origin/{branch}", check=False)
    last_error = ""
    for attempt in range(2):
        before = ls_remote_sha(repo, branch)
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
            last_error = (fetch.stderr or fetch.stdout or "").strip()
            continue
        after = ls_remote_sha(repo, branch)
        fetched = git(repo, "rev-parse", f"refs/remotes/origin/{branch}", check=False)
        if before == after == fetched:
            return {
                "remote_url": remote,
                "ref": f"refs/heads/{branch}",
                "local_ref_before": local_ref_before,
                "ls_remote_sha": before,
                "fetched_sha": fetched,
                "snapshot_sha": fetched,
                "fetched_at": now_iso(),
            }
        last_error = f"remote moved during fetch (A={before}, B={after}, fetched={fetched})"
        if attempt == 0:
            continue
    raise ReviewError(f"无法确认远端 {repo} refs/heads/{branch}: {last_error}")


def create_detached_worktree(repo: Path, worktree: Path, sha: str) -> None:
    worktree.parent.mkdir(parents=True, exist_ok=True)
    if worktree.exists():
        raise ReviewError(f"worktree path already exists: {worktree}")
    result = run(
        [
            "git",
            "-C",
            repo,
            "-c",
            "core.longpaths=true",
            "worktree",
            "add",
            "--detach",
            str(worktree),
            sha,
        ],
        timeout=300,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise ReviewError(f"failed to create worktree {worktree}: {detail}")


def _rmtree_windows_extended(path: Path) -> None:
    raw = str(path.resolve())
    extended = raw if raw.startswith("\\\\?\\") else "\\\\?\\" + raw

    def clear_readonly(func: Any, target: str, exc: Any) -> None:
        try:
            os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
            func(target)
        except OSError:
            if isinstance(exc, BaseException):
                raise exc
            raise

    try:
        shutil.rmtree(extended, onexc=clear_readonly)
    except TypeError:
        shutil.rmtree(
            extended,
            onerror=lambda func, target, exc_info: clear_readonly(func, target, exc_info[1]),
        )


def remove_worktree(repo: Path, worktree: Path) -> tuple[bool, str]:
    if not worktree.exists():
        return True, ""
    result = run(
        [
            "git",
            "-C",
            repo,
            "-c",
            "core.longpaths=true",
            "worktree",
            "remove",
            "--force",
            str(worktree),
        ],
        timeout=180,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        if worktree.exists():
            try:
                _rmtree_windows_extended(worktree)
            except OSError as exc:
                return False, f"{detail}; fallback delete failed: {exc}"
        if worktree.exists():
            return False, detail
    return True, ""


def git_blob_sha(repo: Path, rel_path: str) -> str:
    result = run(["git", "-C", repo, "hash-object", "--", rel_path], check=False)
    if result.returncode == 0 and (result.stdout or "").strip():
        return (result.stdout or "").strip()
    return ""


def git_object_sha(repo: Path, commit_sha: str, rel_path: str) -> str:
    rel_path = rel_path.replace("\\", "/")
    result = run(
        ["git", "-C", repo, "rev-parse", f"{commit_sha}:{rel_path}"],
        check=False,
    )
    if result.returncode == 0 and (result.stdout or "").strip():
        return (result.stdout or "").strip()
    return ""


def logical_tree_sha(snapshot: Path, snapshot_sha: str, excluded_prefix: str = "docs/审查报告") -> str:
    """Hash the snapshot tree while excluding generated review reports."""

    raw = git_bytes(snapshot, "ls-tree", "-r", "-z", "--full-tree", snapshot_sha)
    excluded = excluded_prefix.rstrip("/") + "/"
    entries: list[tuple[bytes, dict[str, str]]] = []
    for record in raw.split(b"\0"):
        if not record or b"\t" not in record:
            continue
        meta, path_bytes = record.split(b"\t", 1)
        parts = meta.decode("utf-8", errors="replace").split()
        if len(parts) < 3:
            continue
        path = path_bytes.decode("utf-8", errors="replace").replace("\\", "/")
        if path == excluded_prefix or path.startswith(excluded):
            continue
        entries.append(
            (
                path.encode("utf-8"),
                {"path": path, "mode": parts[0], "blob": parts[2]},
            )
        )
    entries.sort(key=lambda item: item[0])
    return canonical_hash([item[1] for item in entries])


def compute_scope_input_hash(
    manifest: dict[str, Any],
    config: dict[str, Any] | None = None,
    documents: list[dict[str, Any]] | None = None,
) -> str:
    """Compute the v4 idempotency input hash from verified logical inputs."""

    scope = manifest.get("scope") or {}
    repos = {
        str(item.get("name")): str(item.get("logical_input_sha") or "")
        for item in (manifest.get("repos") or [])
        if isinstance(item, dict) and item.get("name")
    }
    doc_rows = []
    for item in documents if documents is not None else (manifest.get("documents") or []):
        if not isinstance(item, dict):
            continue
        doc_rows.append(
            {
                "path": item.get("path", ""),
                "blob_sha": item.get("blob_sha", ""),
                "requirements": sorted(item.get("requirements") or [], key=lambda value: int(value) if str(value).isdigit() else 0),
                "source": item.get("source") or [],
                "source_sha256": item.get("source_sha256") or "",
                "sha256": item.get("sha256", ""),
                "doc_type": item.get("doc_type", ""),
            }
        )
    doc_rows.sort(key=lambda item: item["path"])
    deployments = []
    for item in manifest.get("deployments") or []:
        if not isinstance(item, dict):
            continue
        deployments.append(
            {
                "component": item.get("component", ""),
                "repo": item.get("repo", ""),
                "actual_commit": item.get("actual_commit", ""),
                "build_id": item.get("build_id", ""),
                "artifact_sha256": item.get("artifact_sha256", ""),
            }
        )
    deployments.sort(key=lambda item: (item["repo"], item["component"]))
    tc_env = manifest.get("tc_environment") or {}
    safe_config: dict[str, Any] = {}
    if isinstance(config, dict):
        safe_config = {
            "code_review": {
                "ocr_enabled": bool((config.get("code_review") or {}).get("ocr_enabled", False))
            },
            "coverage_baseline": config.get("coverage_baseline") or {},
            "owners": config.get("owners") or [],
            "tc": {
                "env": (config.get("tc") or {}).get("env", ""),
                "base_url": (config.get("tc") or {}).get("base_url", ""),
                "mobile_base_url": (config.get("tc") or {}).get("mobile_base_url", ""),
                "write_allowed": bool((config.get("tc") or {}).get("write_allowed", False)),
            },
        }
    payload = {
        "requirement_key": scope.get("requirement_key", ""),
        "repos": repos,
        "documents": doc_rows,
        "deployments": deployments,
        "test_data_version": tc_env.get("test_data_version", ""),
        "tools": manifest.get("tools") or {},
        "agents": manifest.get("agents") or [],
        "config": safe_config,
    }
    return canonical_hash(payload)


def tool_info() -> dict[str, Any]:
    commands = {
        "python": [sys.executable, "--version"],
        "git": ["git", "--version"],
        "node": ["node", "--version"],
        "pnpm": ["pnpm", "--version"],
        "java": ["java", "-version"],
        "mvn": ["mvn", "-version"],
    }
    result: dict[str, Any] = {}
    for name, command in commands.items():
        path = sys.executable if name == "python" else which(name)
        info: dict[str, Any] = {"path": path or ""}
        if path:
            try:
                proc = run(command, timeout=30, check=False)
                info["version"] = ((proc.stdout or "") + (proc.stderr or "")).splitlines()[:2]
            except ReviewError as exc:
                info["error"] = str(exc)
        result[name] = info
    for name in ("ocr", "ego-browser"):
        path = which(name)
        result[name] = {"path": path or "", "available": bool(path)}
    cumora_path = which("cumora")
    result["cumora"] = {
        "path": cumora_path or "",
        "available": bool(cumora_path),
        "note": "Cumora CLI is normally provided inside the agent runtime; absence on the host PATH is not fatal.",
    }
    return result


def compact_tools(info: dict[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {}
    for name, item in info.items():
        if not isinstance(item, dict):
            continue
        compact[name] = item.get("path", "") or ",".join(item.get("version") or [])
    return compact


def load_schema(name: str) -> dict[str, Any]:
    path = SCHEMA_DIR / name
    if not path.is_file():
        raise ReviewError(f"schema not found: {path}")
    return read_json(path)


def validate_schema(data: Any, schema_name: str) -> list[str]:
    try:
        from jsonschema import Draft202012Validator  # type: ignore
    except Exception as exc:
        raise ReviewError(
            "jsonschema is required for v4 validation; install with: python -m pip install jsonschema"
        ) from exc
    validator = Draft202012Validator(load_schema(schema_name))
    errors = []
    for error in sorted(validator.iter_errors(data), key=lambda item: list(item.path)):
        location = "/".join(str(part) for part in error.path) or "<root>"
        errors.append(f"{schema_name}:{location}: {error.message}")
    return errors


def finding_payload_for_fingerprint(finding: dict[str, Any]) -> dict[str, Any]:
    raw_requirements = finding.get("requirements") or []
    requirements = sorted(str(item) for item in raw_requirements)
    return {
        "requirements": requirements,
        "layer": str(finding.get("layer") or ""),
        "root_cause_key": str(finding.get("root_cause_key") or ""),
    }


def finding_fingerprint(finding: dict[str, Any]) -> str:
    payload = finding_payload_for_fingerprint(finding)
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"sha256:{hash_text(text)}"


def finding_id_from_fingerprint(fingerprint: str) -> str:
    value = fingerprint.removeprefix("sha256:")
    return f"F-{value[:12]}"


def effective_severity(finding: dict[str, Any]) -> str:
    review = finding.get("review")
    if isinstance(review, dict) and review.get("status") in {"approved", "severity_changed"}:
        final_severity = review.get("final_severity")
        if final_severity in SEVERITY_ORDER:
            return str(final_severity)
    return str(finding.get("severity") or "P3")


def review_terminal(finding: dict[str, Any]) -> bool:
    review = finding.get("review")
    return isinstance(review, dict) and review.get("status") in {
        "approved",
        "severity_changed",
        "rejected",
    }


def finding_active(finding: dict[str, Any]) -> bool:
    lifecycle = finding.get("lifecycle")
    state = lifecycle.get("state") if isinstance(lifecycle, dict) else "active"
    return state in {"active", "accepted_risk"}


def run_dir_arg(value: str) -> Path:
    path = Path(value).expanduser().resolve()
    if not path.is_dir():
        raise ReviewError(f"run directory not found: {path}")
    return path


def manifest_path(run_dir: Path) -> Path:
    return run_dir / "run-manifest.json"


def load_run(run_dir: Path) -> dict[str, Any]:
    return read_json(manifest_path(run_dir))


def save_run(run_dir: Path, manifest: dict[str, Any]) -> None:
    manifest["updated_at"] = now_iso()
    write_json(manifest_path(run_dir), manifest)


def upsert_tool_run(
    run_dir: Path,
    entry: dict[str, Any],
    identity: tuple[str, ...] = ("tool", "repo"),
) -> bool:
    """Insert or replace a tool_runs entry in review-coverage.json."""

    path = run_dir / "review-coverage.json"
    if not path.is_file():
        return False
    try:
        data = read_json(path)
    except ReviewError:
        return False
    if not isinstance(data, dict):
        return False
    runs = data.get("tool_runs")
    if not isinstance(runs, list):
        runs = []
    normalized = dict(entry)
    normalized.setdefault("recorded_at", now_iso())
    key = tuple(str(normalized.get(field) or "") for field in identity)
    replaced = False
    updated: list[Any] = []
    for item in runs:
        if (
            isinstance(item, dict)
            and tuple(str(item.get(field) or "") for field in identity) == key
        ):
            if not replaced:
                updated.append(normalized)
                replaced = True
            continue
        updated.append(item)
    if not replaced:
        updated.append(normalized)
    data["tool_runs"] = updated
    write_json(path, data)
    return True


def human_state_hash(run_dir: Path) -> str:
    """Hash the human-controlled decisions that G-08 requires rechecking."""

    def _load(path: Path) -> Any:
        if not path.is_file():
            return None
        try:
            return read_json(path)
        except ReviewError:
            return None

    acceptance = _load(run_dir / "acceptance-points.json")
    acceptance = acceptance if isinstance(acceptance, dict) else {}
    merged_raw = _load(run_dir / "findings" / "merged.json")
    if isinstance(merged_raw, dict):
        findings = merged_raw.get("findings") or []
    elif isinstance(merged_raw, list):
        findings = merged_raw
    else:
        findings = []
    model = _load(run_dir / "report-model.json")
    model = model if isinstance(model, dict) else {}
    decision = model.get("decision") if isinstance(model.get("decision"), dict) else {}
    confirmations = []
    for item in acceptance.get("items") or []:
        if not isinstance(item, dict):
            continue
        confirmations.append(
            {
                "id": item.get("id", ""),
                "status": item.get("status", ""),
                "confirmation": item.get("confirmation") or {},
            }
        )
    confirmations.sort(key=lambda row: str(row.get("id") or ""))
    risk_acceptances = []
    for item in findings:
        if not isinstance(item, dict):
            continue
        lifecycle = item.get("lifecycle") if isinstance(item.get("lifecycle"), dict) else {}
        if lifecycle.get("state") == "accepted_risk" or lifecycle.get("risk_acceptance"):
            risk_acceptances.append(
                {
                    "id": item.get("id", ""),
                    "fingerprint": item.get("fingerprint", ""),
                    "state": lifecycle.get("state", ""),
                    "risk_acceptance": lifecycle.get("risk_acceptance") or {},
                }
            )
    risk_acceptances.sort(key=lambda row: str(row.get("id") or ""))
    gaps = []
    for gap in acceptance.get("coverage_gaps") or []:
        if not isinstance(gap, dict):
            continue
        gaps.append(
            {
                key: gap.get(key)
                for key in (
                    "gap_id",
                    "status",
                    "critical",
                    "confirmed_by",
                    "confirmed_at",
                    "evidence_ref",
                    "closed_at",
                    "closure_evidence_ref",
                )
            }
        )
    gaps.sort(key=lambda row: str(row.get("gap_id") or ""))
    conditions = []
    for condition in decision.get("conditions") or []:
        if not isinstance(condition, dict):
            continue
        conditions.append(
            {
                key: condition.get(key)
                for key in (
                    "condition_id",
                    "state",
                    "waived_by",
                    "waiver_rationale",
                    "owner",
                    "due_at",
                    "exit_criteria",
                )
            }
        )
    conditions.sort(key=lambda row: str(row.get("condition_id") or ""))
    payload = {
        "baseline_id": acceptance.get("baseline_id", ""),
        "baseline_status": acceptance.get("status", ""),
        "confirmations": confirmations,
        "coverage_gaps": gaps,
        "risk_acceptances": risk_acceptances,
        "human_decisions": decision.get("human_decisions") or [],
        "conditions": conditions,
    }
    return canonical_hash(payload)


def manifest_requirements(manifest: dict[str, Any]) -> list[str]:
    scope = manifest.get("scope") or {}
    requirements = scope.get("requirements")
    if isinstance(requirements, list) and requirements:
        return [str(item) for item in requirements]
    return [str(item) for item in (manifest.get("requirements") or [])]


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
