#!/usr/bin/env python3
"""Shared primitives for the Cumora requirement-review skill (spec v6)."""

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
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence


SKILL_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_DIR = SKILL_ROOT / "references" / "schemas"
TEMPLATE_DIR = SKILL_ROOT / "references" / "templates"
DEFAULT_CONFIG = SKILL_ROOT / "config" / "review.config.example.json"
SPEC_VERSION = "6.0"
SCHEMA_VERSION = "6.0"
TC_EVIDENCE_DIR_NAME = "TC-evidence"
TC_SCREENSHOT_REL_RE = re.compile(r"^TC-evidence/[^/\\]+/[^/\\]+\.png$")


def tc_evidence_case_dirname(
    case_id: str,
    document_path: str,
    doc_id_by_path: dict[str, str],
    duplicate_ids: set[str],
) -> str:
    norm_path = str(document_path or "").replace("\\", "/")
    case_id_clean = str(case_id or "").strip()
    if case_id_clean in duplicate_ids:
        doc_id = doc_id_by_path.get(norm_path, "d00")
        return f"{doc_id}-{case_id_clean}"
    return case_id_clean


def tc_evidence_relative_path(case_dirname: str, filename: str) -> str:
    return f"{TC_EVIDENCE_DIR_NAME}/{case_dirname}/{filename}"

STAGES = [
    "阶段一-需求澄清",
    "阶段二-UI设计",
    "阶段三-技术方案",
    "阶段四-测试用例",
]
STAGE_ORDER = {stage: index for index, stage in enumerate(STAGES)}
DOC_STAGE_VALUES = set(STAGES) | {"源需求", "跨阶段"}
SEVERITIES = ["P0", "P1", "P2", "P3"]
SEVERITY_ORDER = {value: index for index, value in enumerate(SEVERITIES)}
ROLES = ["Nova", "Atlas", "Bram", "Iris"]
PERSPECTIVES = ["代码实现", "接口与链路", "模块交互", "产品体验"]
DECISION_VALUES = {"E1", "E2", "E3", "E4"}
DOC_DIMENSIONS = {
    "需求完整性",
    "口径一致性",
    "可测试性",
    "异常与边界",
    "权限与数据",
    "非功能要求",
    "UI 与交互",
    "测试设计",
    "版本与追溯",
}
CODE_DIMENSIONS = {
    "正确性",
    "数据与精度",
    "并发与事务",
    "安全与权限",
    "性能与稳定性",
    "接口契约",
    "兼容与回滚",
    "异常态",
    "文案与交互",
    "可维护性",
    "可测试性",
}
SCOPE_NOTE = (
    "文档评审覆盖源需求与阶段一至阶段四；"
    "代码评审以提交代码、源需求与阶段一至阶段四文档为判据，"
    "按四个审查视角综合评估。"
)
PROMPT_OPENING_FIX = "请修复以下审查问题。先核对问题证据在当前代码或文档中仍然成立，再按处理方案修改："
PROMPT_OPENING_DECISION = "请先协助分析以下审查问题。在我明确确认处理方案前，不要修改任何文件："


class ReviewError(RuntimeError):
    pass


def get_timezone(name: str | None = None):
    tz_name = (name or "Asia/Shanghai").strip() or "Asia/Shanghai"
    try:
        from zoneinfo import ZoneInfo  # type: ignore

        return ZoneInfo(tz_name)
    except Exception:
        if tz_name == "Asia/Shanghai":
            return timezone(timedelta(hours=8))
        return timezone.utc


def now_local(tz_name: str | None = None) -> datetime:
    return datetime.now(get_timezone(tz_name)).replace(microsecond=0)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def timestamp_for_zone(tz_name: str | None = None, moment: datetime | None = None) -> str:
    value = moment.astimezone(get_timezone(tz_name)) if moment else now_local(tz_name)
    return value.strftime("%Y%m%d-%H%M%S")


def review_time_for_zone(tz_name: str | None = None, moment: datetime | None = None) -> str:
    value = moment.astimezone(get_timezone(tz_name)) if moment else now_local(tz_name)
    return value.strftime("%Y-%m-%d %H:%M")


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ReviewError(f"missing file: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ReviewError(f"invalid JSON: {path}: {exc}") from exc


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def canonical_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_hash(data: Any) -> str:
    return f"sha256:{hash_text(canonical_json(data))}"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def windows_batch_command_line(
    executable: str,
    args: Sequence[Any],
    *,
    comspec: str | None = None,
) -> str:
    inner = subprocess.list2cmdline([executable, *[str(item) for item in args]])
    shell = comspec or os.environ.get("COMSPEC", "cmd.exe")
    prefix = subprocess.list2cmdline([shell, "/d", "/s", "/c"])
    return f'{prefix} "{inner}"'


def command_for_subprocess(args: Sequence[Any]) -> list[str] | str:
    command = [str(item) for item in args]
    if not command:
        raise ReviewError("command args must not be empty")
    resolved_executable = command[0]
    if not Path(resolved_executable).is_absolute() and not re.search(
        r"[\\/]", resolved_executable
    ):
        resolved = shutil.which(resolved_executable)
        if resolved:
            command[0] = resolved
            resolved_executable = resolved
    if os.name == "nt" and resolved_executable.lower().endswith((".cmd", ".bat")):
        return windows_batch_command_line(resolved_executable, command[1:])
    if os.name == "nt" and resolved_executable.lower().endswith(".ps1"):
        shell = (
            shutil.which("pwsh")
            or shutil.which("powershell")
            or "powershell.exe"
        )
        return [
            shell,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            resolved_executable,
            *command[1:],
        ]
    return command


def run(
    args: Sequence[Any],
    cwd: Path | None = None,
    timeout: int = 180,
    check: bool = False,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    command = command_for_subprocess(args)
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
        display = command if isinstance(command, str) else command[0]
        raise ReviewError(f"command not found: {display}") from exc
    except subprocess.TimeoutExpired as exc:
        display = command if isinstance(command, str) else " ".join(command)
        raise ReviewError(f"command timed out after {timeout}s: {display}") from exc
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        display = command if isinstance(command, str) else " ".join(command)
        raise ReviewError(f"command failed ({result.returncode}): {display}\n{detail}")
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


def git_paths(repo: Path, *args: Any) -> list[str]:
    raw = git_bytes(
        repo, "-c", "core.quotepath=false", "-c", "core.longpaths=true", *args
    )
    paths = [
        part.decode("utf-8", errors="replace").replace("\\", "/")
        for part in raw.split(b"\0")
        if part
    ]
    return sorted(set(paths))


def git_show_text(repo: Path, ref: str, rel_path: str) -> str:
    return git_bytes(repo, "show", f"{ref}:{rel_path}").decode("utf-8", errors="replace")


def which(name: str) -> str:
    return shutil.which(name) or ""


def resolve_path(value: str, base: Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    return path.resolve()


def _is_link_like(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction):
        try:
            if is_junction():
                return True
        except OSError:
            return True
    return False


def resolve_snapshot_relative_path(
    snapshot: Path,
    relative_path: Any,
    *,
    label: str = "path",
) -> Path:
    """Resolve a strict relative path that stays inside a snapshot tree."""

    if not isinstance(relative_path, str) or not relative_path.strip():
        raise ValueError(f"{label} must be a non-empty relative path")
    raw = relative_path.strip()
    if "\x00" in raw or "\\" in raw or "//" in raw:
        raise ValueError(f"{label} contains unsafe characters")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ValueError(f"{label} must be relative to snapshot root")
    parts = raw.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"{label} contains invalid path segments")
    root = Path(snapshot).resolve()
    candidate = root.joinpath(*parts)
    current = root
    for part in parts:
        current = current / part
        if _is_link_like(current):
            raise ValueError(f"{label} traverses a link")
    resolved = candidate.resolve()
    if resolved != root and root not in resolved.parents:
        raise ValueError(f"{label} escapes snapshot root")
    return resolved


PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


def resolve_profile_config_path(snapshot: Path, profile: str) -> Path:
    name = str(profile or "")
    if not PROFILE_NAME_RE.fullmatch(name):
        raise ValueError("profile 名称只允许字母、数字、下划线和连字符")
    return resolve_snapshot_relative_path(
        snapshot,
        f"config/{name}.yml",
        label="TC profile config",
    )


def _load_yaml_or_json(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in {".yaml", ".yml"}:
        try:
            import yaml  # type: ignore
        except Exception as exc:
            raise ReviewError("PyYAML is required to read YAML config; use JSON instead") from exc
        return yaml.safe_load(text) or {}
    return json.loads(text)


def load_config(path: str | None = None) -> dict[str, Any]:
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
    config["temp_root"] = str(resolve_path(str(config.get("temp_root", "review-worktrees")), base))
    config.setdefault("timezone", "Asia/Shanghai")

    sekeuitest = dict(config.get("sekeuitest") or {})
    if os.environ.get("REVIEW_SEKEUITEST_PATH"):
        sekeuitest["path"] = os.environ["REVIEW_SEKEUITEST_PATH"]
    sekeuitest["path"] = str(resolve_path(str(sekeuitest.get("path", "../sekeuitest")), base))
    sekeuitest.setdefault("branch", os.environ.get("REVIEW_SEKEUITEST_BRANCH", "test"))
    sekeuitest.setdefault("report_root", "docs/审查报告")
    sekeuitest.setdefault("cumora_folder", "审查报告")
    config["sekeuitest"] = sekeuitest

    repos: list[dict[str, Any]] = []
    for raw in config.get("repos") or []:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        item["path"] = str(resolve_path(str(item.get("path", item.get("name", ""))), base))
        item.setdefault("branch", "test")
        repos.append(item)
    config["repos"] = repos
    publish = dict(config.get("publish") or {})
    publish.setdefault("branch", sekeuitest["branch"])
    publish.setdefault("require_yes", True)
    config["publish"] = publish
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


def doc_stage_from_name(name: str, front_matter: dict[str, Any] | None = None) -> str | None:
    haystacks = [name]
    if front_matter:
        for key in ("doc_type", "stage", "type"):
            value = front_matter.get(key)
            if value:
                haystacks.append(str(value))
    text = " ".join(haystacks)
    if re.search(r"阶段(?:五|六|七|5|6|7)", text):
        return None
    patterns = [
        (r"阶段(?:一|1)", STAGES[0]),
        (r"阶段(?:二|2)", STAGES[1]),
        (r"阶段(?:三|3)", STAGES[2]),
        (r"阶段(?:四|4)", STAGES[3]),
    ]
    for pattern, stage in patterns:
        if re.search(pattern, text):
            return stage
    return None


def is_excluded_doc(rel: Path) -> bool:
    return any(part in {"_meta", "审查报告", "源需求"} for part in rel.parts)


def changed_files_for_commit(worktree: Path, commit_hash: str) -> list[str]:
    return git_paths(
        worktree,
        "diff-tree",
        "--root",
        "--no-commit-id",
        "--name-only",
        "-r",
        "-z",
        commit_hash,
    )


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
    inside_ok, inside_detail = git_ok(repo, "rev-parse", "--is-inside-work-tree")
    if not inside_ok or inside_detail.strip().lower() != "true":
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


def _same_path(left: Path, right: Path) -> bool:
    try:
        return os.path.samefile(left, right)
    except OSError:
        pass
    try:
        left_resolved = str(left.expanduser().resolve())
        right_resolved = str(right.expanduser().resolve())
    except OSError:
        return False
    return os.path.normcase(left_resolved) == os.path.normcase(right_resolved)


def registered_linked_worktree(repo: Path, worktree: Path) -> tuple[bool, str]:
    repo_path = repo.expanduser().resolve()
    result = run(
        ["git", "-C", repo_path, "worktree", "list", "--porcelain", "-z"],
        timeout=60,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        return False, f"cannot enumerate worktrees: {detail or 'git worktree list failed'}"
    entries: list[Path] = []
    for field in (result.stdout or "").split("\x00"):
        if field.startswith("worktree "):
            raw = field[len("worktree ") :]
            if raw:
                entries.append(Path(raw))
    if not entries:
        return False, "repository has no registered worktrees"
    target = worktree.expanduser().resolve()
    if _same_path(target, repo_path) or _same_path(target, entries[0]):
        return False, "target is the repository main worktree"
    if not any(_same_path(target, entry) for entry in entries[1:]):
        return False, "target is not a registered linked worktree for this repository"
    return True, ""


def remove_worktree(repo: Path, worktree: Path) -> tuple[bool, str]:
    target = worktree.expanduser().resolve()
    if not target.exists():
        return True, ""
    registered, reason = registered_linked_worktree(repo, target)
    if not registered:
        return False, reason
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
            str(target),
        ],
        timeout=180,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        if target.exists():
            try:
                _rmtree_windows_extended(target)
            except OSError as exc:
                return False, f"{detail}; fallback delete failed: {exc}"
        if target.exists():
            return False, detail
    return True, ""


def run_dir_arg(value: str) -> Path:
    path = Path(value).expanduser().resolve()
    if not path.is_dir():
        raise ReviewError(f"run directory not found: {path}")
    return path


def manifest_path(run_dir: Path) -> Path:
    return run_dir / "run-manifest.json"


MANIFEST_LOCK_TIMEOUT_SECONDS = 20.0
MANIFEST_LOCK_POLL_SECONDS = 0.02


def manifest_lock_path(run_dir: Path) -> Path:
    return Path(run_dir) / "run-manifest.json.lock"


@contextmanager
def run_manifest_lock(
    run_dir: Path,
    *,
    timeout: float = MANIFEST_LOCK_TIMEOUT_SECONDS,
):
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    lock_path = manifest_lock_path(run_dir)
    handle = open(lock_path, "a+b")
    deadline = time.monotonic() + max(0.1, float(timeout))
    locked = False
    try:
        if os.name == "nt":
            import msvcrt  # type: ignore

            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise ReviewError(
                            f"timed out waiting for run manifest lock: {lock_path}"
                        ) from exc
                    time.sleep(MANIFEST_LOCK_POLL_SECONDS)
        else:
            import fcntl  # type: ignore

            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise ReviewError(
                            f"timed out waiting for run manifest lock: {lock_path}"
                        ) from exc
                    time.sleep(MANIFEST_LOCK_POLL_SECONDS)
        yield lock_path
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt  # type: ignore

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl  # type: ignore

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


def _atomic_write_json_file(path: Path, data: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(20):
            try:
                os.replace(tmp_name, path)
                break
            except PermissionError:
                if attempt >= 19:
                    raise
                time.sleep(0.02)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_run(run_dir: Path) -> dict[str, Any]:
    return read_json(manifest_path(run_dir))


def update_run_manifest(
    run_dir: Path,
    mutator: Callable[[dict[str, Any]], None],
    *,
    timeout: float = MANIFEST_LOCK_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    run_dir = Path(run_dir)
    with run_manifest_lock(run_dir, timeout=timeout):
        manifest = load_run(run_dir)
        if not isinstance(manifest, dict):
            raise ReviewError("run-manifest.json 顶层必须是对象")
        mutator(manifest)
        manifest["updated_at"] = now_iso()
        _atomic_write_json_file(manifest_path(run_dir), manifest)
        return manifest


def save_run(run_dir: Path, manifest: dict[str, Any]) -> None:
    run_dir = Path(run_dir)
    payload = dict(manifest)
    payload["updated_at"] = now_iso()
    with run_manifest_lock(run_dir):
        _atomic_write_json_file(manifest_path(run_dir), payload)


def manifest_requirements(manifest: dict[str, Any]) -> list[str]:
    scope = manifest.get("scope") or {}
    requirements = scope.get("requirements")
    if isinstance(requirements, list) and requirements:
        return [str(item) for item in requirements]
    return [str(item) for item in (manifest.get("requirements") or [])]


def tool_info() -> dict[str, Any]:
    commands = {
        "python": [sys.executable, "--version"],
        "git": ["git", "--version"],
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
    return result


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
