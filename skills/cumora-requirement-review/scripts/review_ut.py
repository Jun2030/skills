#!/usr/bin/env python3
"""Run full module unit tests and normalize line/branch coverage for v6."""

from __future__ import annotations

import json
import locale
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from review_common import (
    ReviewError,
    command_for_subprocess,
    review_time_for_zone,
    sha256_file,
    write_json,
)
from review_evidence import (
    redact_sensitive_text,
    redact_sensitive_value,
    sanitize_file_to,
)


SUPPORTED_CONTRACT = "recircle/unit-test-contract/v1"
PLACEHOLDER_RE = re.compile(r"\{(?:test_modules|test_classes|test_files|test_module)\}")
STYLE_SUFFIXES = frozenset({".css", ".less", ".sass", ".scss", ".styl", ".stylus"})
VUE_STYLE_START_RE = re.compile(r"^\s*<style(?:\s|>|$)", re.IGNORECASE)
VUE_STYLE_END_RE = re.compile(r"</style\s*>", re.IGNORECASE)

FAILURE_CATEGORY_LABELS = {
    "MISSING_TOOL": "测试命令缺失",
    "MISSING_DEPENDENCY": "测试依赖未就绪",
    "COMPILE_FAILED": "编译或依赖符号失败",
    "TIMED_OUT": "执行超时",
    "COMMAND_FAILED": "测试命令异常退出",
    "COVERAGE_REPORT_MISSING": "覆盖率报告未生成",
    "COVERAGE_REPORT_INVALID": "覆盖率报告不完整",
}


class UtExecutionError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        category: str = "COMMAND_FAILED",
        evidence_path: str = "",
        tests: Mapping[str, Any] | None = None,
        failures: str = "",
    ) -> None:
        super().__init__(message)
        self.category = category
        self.evidence_path = evidence_path
        self.tests = dict(tests) if tests else None
        self.failures = failures


@dataclass(frozen=True)
class UtTarget:
    name: str
    repo_name: str
    snapshot: Path
    kind: str
    module: str
    contract: dict[str, Any]
    changed_lines: dict[str, list[int]]


def _coerce_non_negative_int(
    value: Any,
    *,
    label: str,
    default: int | None = None,
) -> int:
    if value is None and default is not None:
        return default
    if isinstance(value, bool):
        raise UtExecutionError(f"{label} 必须是非负整数")
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, float):
        if value != value or value in {float("inf"), float("-inf")}:
            raise UtExecutionError(f"{label} 必须是非负整数")
        if not value.is_integer():
            raise UtExecutionError(f"{label} 必须是非负整数")
        parsed = int(value)
    elif isinstance(value, str) and re.fullmatch(r"\s*[0-9]+\s*", value):
        parsed = int(value)
    else:
        raise UtExecutionError(f"{label} 必须是非负整数")
    if parsed < 0:
        raise UtExecutionError(f"{label} 必须是非负整数")
    return parsed


def _duration_text(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    if total >= 3600:
        return f"{total // 3600:02d}:{(total % 3600) // 60:02d}:{total % 60:02d}"
    return f"{total // 60:02d}:{total % 60:02d}"


def _failed_tests_note(tests: Mapping[str, Any]) -> str:
    failed = int(tests.get("failed") or 0)
    if failed <= 0:
        return ""
    names = [
        str(name).split("#", 1)[-1]
        for name in (tests.get("failed_names") or [])
    ][:5]
    if not names:
        return f"{failed} 项失败"
    return (
        f"{failed} 项失败："
        + "、".join(names)
        + (" 等" if failed > len(names) else "")
    )


def _safe_name(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9._-]+", "-", value.replace("/", "-"))
    return normalized.strip("-")[:120] or "module"


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    pattern = pattern.replace("\\", "/")
    output = ["^"]
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "*":
            if index + 1 < len(pattern) and pattern[index + 1] == "*":
                index += 2
                if index < len(pattern) and pattern[index] == "/":
                    output.append("(?:.*/)?")
                    index += 1
                else:
                    output.append(".*")
                continue
            output.append("[^/]*")
        elif char == "?":
            output.append("[^/]")
        else:
            output.append(re.escape(char))
        index += 1
    output.append("$")
    return re.compile("".join(output))


def _path_matches(path: str, patterns: Iterable[str]) -> bool:
    normalized = path.replace("\\", "/").removeprefix("./")
    return any(_glob_to_regex(pattern).match(normalized) for pattern in patterns)


def _is_production_path(path: str, contract: Mapping[str, Any]) -> bool:
    source = contract.get("source") or {}
    include = source.get("include") or []
    exclude = source.get("exclude") or []
    return _path_matches(path, include) and not _path_matches(path, exclude)


def _is_web_test_path(relative_path: str) -> bool:
    normalized = relative_path.replace("\\", "/").removeprefix("./")
    if Path(normalized).suffix.lower() in STYLE_SUFFIXES:
        return False
    segments = [segment.lower() for segment in normalized.split("/")]
    if any(segment in {"test", "tests", "__test__", "__tests__"} for segment in segments[:-1]):
        return True
    name = segments[-1] if segments else ""
    return bool(re.search(r"\.(?:test|spec)\.[^/]+$", name))


def _load_contract(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise UtExecutionError(f"缺少单元测试契约: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        try:
            import yaml  # type: ignore
        except Exception as exc:
            raise UtExecutionError(
                f"单元测试契约不是 JSON，且当前环境缺少 PyYAML: {path}"
            ) from exc
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise UtExecutionError(f"无法解析单元测试契约: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise UtExecutionError(f"单元测试契约必须是对象: {path}")
    if data.get("contract_version") != SUPPORTED_CONTRACT:
        raise UtExecutionError(
            f"不支持的单元测试契约版本: {data.get('contract_version')!r}"
        )
    if not isinstance(data.get("modes", {}).get("evidence"), dict):
        raise UtExecutionError(f"单元测试契约缺少 modes.evidence: {path}")
    if data["modes"]["evidence"].get("collect_coverage") is not True:
        raise UtExecutionError(f"单元测试契约 evidence 模式未启用覆盖率: {path}")
    repository = data.get("repository") or {}
    if repository.get("kind") not in {"java", "web"}:
        raise UtExecutionError(
            f"不支持的仓库类型: {repository.get('kind')!r}"
        )
    for section in ("tests", "coverage"):
        report_files = (data.get(section) or {}).get("report_files")
        if not isinstance(report_files, list):
            raise UtExecutionError(
                f"单元测试契约 {section}.report_files 必须是数组: {path}"
            )
        for pattern in report_files:
            if not isinstance(pattern, str):
                raise UtExecutionError(
                    f"单元测试契约 {section}.report_files 项必须是字符串: {path}"
                )
            _validate_report_pattern(pattern)
    return data


def _vue_style_lines(snapshot: Path, relative_path: str) -> set[int]:
    if Path(relative_path).suffix.lower() != ".vue":
        return set()
    try:
        lines = (snapshot / relative_path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return set()
    excluded: set[int] = set()
    inside = False
    for number, line in enumerate(lines, start=1):
        if not inside and VUE_STYLE_START_RE.search(line):
            inside = True
        if inside:
            excluded.add(number)
            if VUE_STYLE_END_RE.search(line):
                inside = False
    return excluded


def _git_blame_changed_lines(
    snapshot: Path,
    commit_shas: set[str],
    paths: list[str],
) -> dict[str, list[int]]:
    changed: dict[str, list[int]] = {}
    for relative_path in sorted(paths):
        target = snapshot / relative_path
        if not target.is_file():
            continue
        result = subprocess.run(
            [
                "git",
                "-C",
                str(snapshot),
                "blame",
                "--line-porcelain",
                "HEAD",
                "--",
                relative_path,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise UtExecutionError(f"无法计算需求变更行: {relative_path}: {detail}")
        excluded = _vue_style_lines(snapshot, relative_path)
        line_numbers: set[int] = set()
        current_sha = ""
        current_line = 0
        for raw_line in result.stdout.splitlines():
            header = re.match(r"^([0-9a-f]{40})\s+\d+\s+(\d+)(?:\s+\d+)?$", raw_line)
            if header:
                current_sha = header.group(1)
                current_line = int(header.group(2))
                continue
            if raw_line.startswith("\t"):
                if (
                    current_sha in commit_shas
                    and current_line not in excluded
                    and raw_line[1:].strip()
                ):
                    line_numbers.add(current_line)
                current_line += 1
        if line_numbers:
            changed[relative_path] = sorted(line_numbers)
    return changed


def _java_module_for_path(relative_path: str) -> str | None:
    normalized = relative_path.replace("\\", "/")
    for root in ("src/main/java/", "src/test/java/"):
        if normalized.startswith(root):
            return "."
        marker = f"/{root}"
        if marker in normalized:
            return normalized.split(marker, 1)[0] or "."
    return None


def _is_java_test_path(relative_path: str) -> bool:
    normalized = relative_path.replace("\\", "/")
    return normalized.startswith("src/test/java/") or "/src/test/java/" in normalized


def _prepare_targets(
    manifest: Mapping[str, Any],
    change_set: Mapping[str, Any],
) -> list[UtTarget]:
    files_by_repo: dict[str, set[str]] = {}
    for item in change_set.get("files") or []:
        if not isinstance(item, dict):
            continue
        repo = str(item.get("repo") or "")
        path = str(item.get("path") or "").replace("\\", "/")
        if repo and path:
            files_by_repo.setdefault(repo, set()).add(path)

    commits_by_repo: dict[str, set[str]] = {}
    for item in change_set.get("commits") or []:
        if not isinstance(item, dict):
            continue
        repo = str(item.get("repo") or "")
        sha = str(item.get("sha") or "").strip().lower()
        if repo and re.fullmatch(r"[0-9a-f]{40}", sha):
            commits_by_repo.setdefault(repo, set()).add(sha)

    targets: list[UtTarget] = []
    for repo_info in manifest.get("repos") or []:
        if not isinstance(repo_info, dict) or repo_info.get("is_document_repo"):
            continue
        repo_name = str(repo_info.get("name") or "")
        snapshot = Path(str(repo_info.get("snapshot_path") or ""))
        if not repo_name or not snapshot.is_dir():
            raise UtExecutionError(f"业务仓快照缺失: {repo_name or '<unknown>'}")
        repo_files = files_by_repo.get(repo_name, set())
        if not repo_files:
            continue
        contract = _load_contract(snapshot / ".quality" / "unit-test.yaml")
        kind = str(contract["repository"]["kind"])
        production_paths = sorted(
            path
            for path in repo_files
            if _is_production_path(path, contract)
        )
        commit_shas = commits_by_repo.get(repo_name, set())
        changed_by_file = _git_blame_changed_lines(
            snapshot,
            commit_shas,
            production_paths,
        )
        if kind == "web":
            relevant_production = [
                path
                for path in production_paths
                if Path(path).suffix.lower() not in STYLE_SUFFIXES
            ]
            test_paths = [
                path for path in sorted(repo_files) if _is_web_test_path(path)
            ]
            deleted_production = [
                path
                for path in relevant_production
                if not (snapshot / path).is_file()
            ]
            changed = {
                path: lines
                for path, lines in changed_by_file.items()
                if lines and Path(path).suffix.lower() not in STYLE_SUFFIXES
            }
            if changed or deleted_production or test_paths:
                targets.append(
                    UtTarget(
                        name=repo_name,
                        repo_name=repo_name,
                        snapshot=snapshot,
                        kind=kind,
                        module=".",
                        contract=contract,
                        changed_lines=changed,
                    )
                )
            continue

        modules: dict[str, dict[str, list[int]]] = {}
        for path in production_paths:
            module = _java_module_for_path(path)
            if module is not None:
                modules.setdefault(module, {})
        for path in sorted(repo_files):
            if not _is_java_test_path(path):
                continue
            module = _java_module_for_path(path)
            if module is not None:
                modules.setdefault(module, {})
        for path, lines in changed_by_file.items():
            if not lines:
                continue
            module = _java_module_for_path(path)
            if module is None:
                continue
            modules.setdefault(module, {})[path] = lines
        for module, changed in sorted(modules.items()):
            display = repo_name if module == "." else f"{repo_name}/{module}"
            targets.append(
                UtTarget(
                    name=display,
                    repo_name=repo_name,
                    snapshot=snapshot,
                    kind=kind,
                    module=module,
                    contract=contract,
                    changed_lines=changed,
                )
            )
    return targets


def _expand_pattern(pattern: str, module: str) -> str:
    if module == ".":
        pattern = pattern.replace("{test_module}/", "")
    else:
        pattern = pattern.replace("{test_module}", module)
    return pattern


def _validate_report_pattern(pattern: str) -> str:
    raw = str(pattern or "").strip()
    normalized = raw.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if (
        not normalized
        or normalized.startswith("/")
        or re.match(r"^[A-Za-z]:", normalized)
        or "//" in normalized
    ):
        raise UtExecutionError(f"报告文件模式必须是快照内相对路径: {raw!r}")
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise UtExecutionError(f"报告文件模式不允许路径穿越: {raw!r}")
    return normalized


def _report_paths(snapshot: Path, patterns: Sequence[str]) -> list[Path]:
    root = snapshot.resolve()
    matched: set[Path] = set()
    for raw_pattern in patterns:
        pattern = _validate_report_pattern(raw_pattern)
        for candidate in snapshot.glob(pattern):
            if not candidate.is_file():
                continue
            try:
                resolved = candidate.resolve(strict=True)
                resolved.relative_to(root)
            except (OSError, ValueError) as exc:
                raise UtExecutionError(
                    f"报告文件路径越出仓库快照: {pattern}"
                ) from exc
            matched.add(resolved)
    return sorted(matched)


def _report_patterns(target: UtTarget, section: str) -> list[str]:
    patterns = (target.contract.get(section) or {}).get("report_files") or []
    return [
        _validate_report_pattern(_expand_pattern(str(pattern), target.module))
        for pattern in patterns
    ]


def _clean_stale_reports(target: UtTarget, patterns: Sequence[str]) -> None:
    for path in _report_paths(target.snapshot, patterns):
        path.unlink()
    if target.kind == "java":
        for module in ("." if target.module == "." else target.module,):
            jacoco_exec = (
                target.snapshot / "target" / "jacoco.exec"
                if module == "."
                else target.snapshot / module / "target" / "jacoco.exec"
            )
            if jacoco_exec.is_file():
                jacoco_exec.unlink()


def _full_test_command(target: UtTarget) -> list[str]:
    evidence = target.contract["modes"]["evidence"]
    original = [str(token) for token in evidence.get("command") or []]
    if not original:
        raise UtExecutionError(f"单元测试 evidence 命令为空: {target.name}")
    command: list[str] = []
    for token in original:
        if "{test_classes}" in token or "{test_files}" in token:
            continue
        if "{test_modules}" in token or "{test_module}" in token:
            if "{test_modules}" in token:
                replacement = "." if target.module == "." else target.module
                token = token.replace("{test_modules}", replacement)
            else:
                token = token.replace("{test_module}", target.module)
        if PLACEHOLDER_RE.search(token):
            raise UtExecutionError(
                f"evidence 命令仍含未展开占位符: {token}"
            )
        command.append(token)
    if target.kind == "java":
        failure_property = "-Dmaven.test.failure.ignore=true"
        if failure_property not in command:
            insert_at = next(
                (
                    index
                    for index, token in enumerate(command)
                    if token in {"test", "verify"} or token.startswith("org.jacoco:")
                ),
                len(command),
            )
            command.insert(insert_at, failure_property)
        if command and command[0].lower() in {"mvn", "mvn.cmd"} and os.name == "nt":
            command[0] = "mvn.cmd"
        if target.module != "." and not {"-am", "--also-make"}.intersection(command):
            if "-pl" in command:
                insert_at = command.index("-pl") + 2
            else:
                insert_at = next(
                    (
                        index
                        for index, token in enumerate(command)
                        if token in {"test", "verify"} or token.startswith("org.jacoco:")
                    ),
                    len(command),
                )
            command[insert_at:insert_at] = ["-am"]
    elif command and command[0].lower() in {"pnpm", "pnpm.cmd"} and os.name == "nt":
        command[0] = "pnpm.cmd"
    return command


_WEB_RUNNER_TOKENS = frozenset(
    {
        "run",
        "exec",
        "dlx",
        "test:unit",
        "test:unit:run",
        "test",
        "unit",
        "vitest",
        "vitest.mjs",
        "watch",
    }
)
_WEB_PNPM_VALUE_FLAGS = frozenset({"-c", "--dir", "-C", "--filter"})
_WEB_PNPM_FLAG_NAMES = frozenset(
    {token.lstrip("-").replace("-", "") for token in _WEB_PNPM_VALUE_FLAGS}
)


def _is_test_file_arg(token: str) -> bool:
    normalized = token.replace("\\", "/").lower()
    return bool(re.search(r"\.(?:test|spec)\.[cm]?[jt]sx?$", normalized))


def _web_runner_args_from_contract(target: UtTarget) -> list[str]:
    evidence = target.contract["modes"]["evidence"]
    raw = [
        str(token)
        for token in evidence.get("command") or []
        if str(token).strip() and not PLACEHOLDER_RE.search(str(token))
    ]
    if not raw:
        raise UtExecutionError(f"单元测试 evidence 命令为空: {target.name}")
    head = Path(raw[0]).name.lower()
    if head not in {"pnpm", "pnpm.cmd", "npm", "npm.cmd", "npx", "npx.cmd", "yarn", "yarn.cmd"}:
        args = list(raw)
        if Path(args[0]).name.lower() in {"node", "node.exe"} and len(args) > 1:
            args = args[1:]
        cleaned: list[str] = []
        for token in args:
            if token.startswith("-"):
                cleaned.append(token)
            elif Path(token).name.lower() in _WEB_RUNNER_TOKENS and not cleaned:
                continue
            elif not _is_test_file_arg(token):
                cleaned.append(token)
        return cleaned

    rest = raw[1:]
    args: list[str] = []
    index = 0
    while index < len(rest):
        token = rest[index]
        flag_name = token.split("=", 1)[0].lstrip("-").replace("-", "")
        if token.startswith("-") and "=" not in token and flag_name in _WEB_PNPM_FLAG_NAMES:
            index += 2
            continue
        if token == "--":
            index += 1
            continue
        if token.startswith("-"):
            args.append(token)
            index += 1
            continue
        if Path(token).name.lower() in _WEB_RUNNER_TOKENS:
            index += 1
            continue
        if _is_test_file_arg(token):
            index += 1
            continue
        args.append(token)
        index += 1
    return args


def _resolve_web_vitest_mjs(target: UtTarget) -> Path:
    local = target.snapshot / "node_modules" / "vitest" / "vitest.mjs"
    if local.is_file():
        return local.resolve()
    raise UtExecutionError(
        f"{target.name}: 快照 node_modules 中缺少 vitest 入口（node_modules/vitest/vitest.mjs），"
        "源仓库依赖未就绪或不完整",
        category="MISSING_DEPENDENCY",
    )


def _is_vitest_web_target(target: UtTarget) -> bool:
    if target.kind != "web":
        return False
    try:
        raw = [
            str(token).lower()
            for token in (target.contract.get("modes", {}).get("evidence", {}).get("command") or [])
        ]
    except AttributeError:
        raw = []
    if any("vitest" in token for token in raw):
        return True
    package_json = target.snapshot / "package.json"
    if package_json.is_file():
        try:
            scripts = json.loads(package_json.read_text(encoding="utf-8-sig")).get("scripts") or {}
        except (OSError, ValueError):
            scripts = {}
        for name in ("test:unit", "test"):
            if "vitest" in str(scripts.get(name) or "").lower():
                return True
    return (target.snapshot / "node_modules" / "vitest" / "vitest.mjs").is_file()


def _resolve_node_executable() -> str:
    resolved = shutil.which("node")
    return resolved or "node"


def _build_web_runtime_command(
    target: UtTarget,
    *,
    config_path: Path | None = None,
    force_report_on_failure: bool = False,
    junit_files: Sequence[Path] = (),
) -> list[str]:
    runner_args = _web_runner_args_from_contract(target)
    filtered_args: list[str] = []
    index = 0
    while index < len(runner_args):
        arg = runner_args[index]
        index += 1
        if arg in {"--run", "--watch", "-w"}:
            continue
        if force_report_on_failure and (
            arg == "--coverage" or arg == "--coverage=true"
        ):
            continue
        if force_report_on_failure and (
            arg == "--outputFile" or arg.startswith("--outputFile.")
        ):
            if "=" not in arg and index < len(runner_args) and not runner_args[index].startswith("-"):
                index += 1
            continue
        if force_report_on_failure and arg.startswith("--coverage.reportsDirectory"):
            if "=" not in arg and index < len(runner_args) and not runner_args[index].startswith("-"):
                index += 1
            continue
        filtered_args.append(arg)
    has_coverage_enabled = any(
        arg == "--coverage" or arg.startswith("--coverage.enabled")
        for arg in filtered_args
    )
    command = [
        _resolve_node_executable(),
        str(_resolve_web_vitest_mjs(target)),
        "run",
        *filtered_args,
    ]
    if not has_coverage_enabled:
        command.append("--coverage.enabled")
    if config_path is not None:
        command.extend(["-c", str(config_path.resolve())])
    if junit_files and not force_report_on_failure:
        command.extend(["--outputFile.junit", str(junit_files[0].resolve())])
    return command


def _write_web_reference_config(
    target: UtTarget,
    destination_dir: Path,
    *,
    reports_dir: Path,
    junit_files: Sequence[Path] = (),
) -> Path:
    candidates = [
        target.snapshot / "vitest.config.ts",
        target.snapshot / "vitest.config.mts",
        target.snapshot / "vitest.config.mjs",
        target.snapshot / "vitest.config.js",
        target.snapshot / "vite.config.ts",
        target.snapshot / "vite.config.mts",
        target.snapshot / "vite.config.mjs",
    ]
    base_config = next((path for path in candidates if path.is_file()), None)
    if base_config is None:
        raise UtExecutionError(
            f"{target.name}: 快照内未找到 vitest.config / vite.config，无法构造隔离参考配置",
            category="COVERAGE_REPORT_MISSING",
        )
    base_url = base_config.resolve().as_uri()
    cache_dir = (destination_dir / "cache").resolve().as_posix()
    wrapper_text = (
        f"import baseConfig from {json.dumps(base_url)}\n"
        "export default async function reviewReferenceConfig(env) {\n"
        "  const resolved = typeof baseConfig === 'function' ? await baseConfig(env) : await baseConfig\n"
        "  const base = resolved && typeof resolved === 'object' ? resolved : {}\n"
        "  const baseTest = base.test && typeof base.test === 'object' ? base.test : {}\n"
        "  const baseCoverage = baseTest.coverage && typeof baseTest.coverage === 'object' ? baseTest.coverage : {}\n"
        "  const baseCache = baseTest.cache && typeof baseTest.cache === 'object' ? baseTest.cache : {}\n"
        "  return {\n"
        "    ...base,\n"
        f"    cacheDir: {json.dumps(cache_dir)},\n"
        "    test: {\n"
        "      ...baseTest,\n"
        "      watch: false,\n"
        f"      cache: {{ ...baseCache, dir: {json.dumps(cache_dir + '/vitest')} }},\n"
        "      coverage: {\n"
        "        ...baseCoverage,\n"
        "        enabled: true,\n"
        "        reportOnFailure: true,\n"
        f"        reportsDirectory: {json.dumps(reports_dir.resolve().as_posix())},\n"
        "      },\n"
    )
    if junit_files:
        junit_path = json.dumps(junit_files[0].resolve().as_posix())
        wrapper_text += (
            "      reporters: Array.isArray(baseTest.reporters)\n"
            "        ? (baseTest.reporters.some((r) => (Array.isArray(r) ? r[0] : r) === 'junit') ? baseTest.reporters : [...baseTest.reporters, 'junit'])\n"
            "        : ['default', 'junit'],\n"
            "      outputFile: {\n"
            "        ...(baseTest.outputFile && typeof baseTest.outputFile === 'object' ? baseTest.outputFile : {}),\n"
            f"        junit: {junit_path},\n"
            "      },\n"
        )
    wrapper_text += "    },\n  }\n}\n"
    destination_dir.mkdir(parents=True, exist_ok=True)
    config_path = destination_dir / "review-ut-reference.vitest.config.mjs"
    config_path.write_text(wrapper_text, encoding="utf-8")
    return config_path


def _write_web_cache_guard_config(
    target: UtTarget,
    destination_dir: Path,
    *,
    cache_dir: Path,
) -> Path | None:
    candidates = [
        target.snapshot / "vitest.config.ts",
        target.snapshot / "vitest.config.mts",
        target.snapshot / "vitest.config.mjs",
        target.snapshot / "vitest.config.js",
        target.snapshot / "vite.config.ts",
        target.snapshot / "vite.config.mts",
        target.snapshot / "vite.config.mjs",
    ]
    base_config = next((path for path in candidates if path.is_file()), None)
    if base_config is None:
        return None
    base_url = base_config.resolve().as_uri()
    vite_cache_dir = cache_dir.resolve().as_posix()
    cache_guard_dir = (cache_dir / "vitest").resolve().as_posix()
    wrapper_text = (
        f"import baseConfig from {json.dumps(base_url)}\n"
        "export default async function reviewCacheGuardConfig(env) {\n"
        "  const resolved = typeof baseConfig === 'function' ? await baseConfig(env) : await baseConfig\n"
        "  const base = resolved && typeof resolved === 'object' ? resolved : {}\n"
        "  const baseTest = base.test && typeof base.test === 'object' ? base.test : {}\n"
        "  const cacheSetting = baseTest.cache === false ? false : { ...(baseTest.cache || {}), dir: "
        + json.dumps(cache_guard_dir)
        + " }\n"
        "  return {\n"
        "    ...base,\n"
        f"    cacheDir: {json.dumps(vite_cache_dir)},\n"
        "    test: {\n"
        "      ...baseTest,\n"
        "      cache: cacheSetting,\n"
        "    },\n"
        "  }\n"
        "}\n"
    )
    destination_dir.mkdir(parents=True, exist_ok=True)
    config_path = destination_dir / "review-ut-cache-guard.vitest.config.mjs"
    config_path.write_text(wrapper_text, encoding="utf-8")
    return config_path


def _test_environment(target: UtTarget) -> dict[str, str]:
    environment = dict(os.environ)
    environment.pop("QUALITY_CHANGED_SOURCE_FILES", None)
    if target.kind == "java":
        existing = environment.get("MAVEN_OPTS", "").strip()
        encoding_opt = "-Dfile.encoding=UTF-8"
        if encoding_opt not in existing:
            environment["MAVEN_OPTS"] = f"{existing} {encoding_opt}".strip()
    else:
        environment["CI"] = "true"
        environment["NODE_PATH"] = ""
        environment["npm_config_manage_package_manager_versions"] = "false"
    return environment


def _decode_output_bytes(raw: bytes) -> str:
    if not raw:
        return ""
    fallback_encoding = locale.getpreferredencoding(False) or "gbk"
    if fallback_encoding.lower() in {"utf-8", "utf8"}:
        fallback_encoding = "gbk"
    lines = raw.splitlines(keepends=True)
    decoded: list[str] = []
    for line in lines:
        try:
            decoded.append(line.decode("utf-8"))
        except UnicodeDecodeError:
            try:
                decoded.append(line.decode("gbk"))
            except UnicodeDecodeError:
                decoded.append(line.decode(fallback_encoding, errors="replace"))
    return "".join(decoded)


def _parse_junit(patterns: Sequence[str], snapshot: Path) -> dict[str, Any]:
    report_paths = _report_paths(snapshot, patterns)
    cases: list[tuple[str, str]] = []
    test_seconds = 0.0
    for report_path in report_paths:
        try:
            root = ET.parse(report_path).getroot()
        except (ET.ParseError, OSError) as exc:
            raise UtExecutionError(
                f"无法解析单测报告: {report_path}: {exc}"
            ) from exc
        for suite in root.iter("testsuite"):
            _validate_junit_suite_counts(suite, report_path)
        for case in root.iter("testcase"):
            classname = case.attrib.get("classname", "")
            name = case.attrib.get("name", "")
            case_id = f"{classname}#{name}"
            if case.find("failure") is not None:
                status = "failed"
            elif case.find("error") is not None:
                status = "error"
            elif case.find("skipped") is not None:
                status = "skipped"
            else:
                status = "passed"
            cases.append((case_id, status))
            try:
                test_seconds += float(case.attrib.get("time") or 0)
            except ValueError:
                pass
    passed = sum(status == "passed" for _, status in cases)
    failed_names = sorted(
        case_id
        for case_id, status in cases
        if status in {"failed", "error"}
    )
    skipped = sum(status == "skipped" for _, status in cases)
    return {
        "reports": report_paths,
        "total": passed + len(failed_names),
        "passed": passed,
        "failed": len(failed_names),
        "failed_names": failed_names,
        "skipped": skipped,
        "seconds": test_seconds,
    }


def _validate_junit_suite_counts(suite: ET.Element, report_path: Path) -> None:
    if suite.findall("testsuite"):
        return
    cases = suite.findall("testcase")
    declared_tests = suite.attrib.get("tests")
    if declared_tests is not None:
        try:
            expected_tests = int(declared_tests.strip())
        except (TypeError, ValueError) as exc:
            raise UtExecutionError(f"单测报告 tests 计数无效: {report_path}") from exc
        if expected_tests != len(cases):
            raise UtExecutionError(
                f"单测报告不完整（tests={expected_tests}，实际 {len(cases)} 条）: {report_path}"
            )
    actual_counts = {
        "failures": sum(1 for case in cases if case.find("failure") is not None),
        "errors": sum(1 for case in cases if case.find("error") is not None),
        "skipped": sum(1 for case in cases if case.find("skipped") is not None),
    }
    for attribute, actual in actual_counts.items():
        declared = suite.attrib.get(attribute)
        if declared is None:
            continue
        try:
            expected = int(declared.strip())
        except (TypeError, ValueError) as exc:
            raise UtExecutionError(
                f"单测报告 {attribute} 计数无效: {report_path}"
            ) from exc
        if expected != actual:
            raise UtExecutionError(
                f"单测报告 {attribute} 计数不一致（声明 {expected}，实际 {actual}）: {report_path}"
            )


def _counter_totals(root: ET.Element) -> tuple[dict[str, int], dict[str, int]]:
    direct = {
        node.attrib.get("type", ""): node
        for node in list(root)
        if node.tag == "counter"
    }
    result: dict[str, dict[str, int]] = {}
    for kind in ("LINE", "BRANCH"):
        node = direct.get(kind)
        if node is None:
            missed = covered = 0
            for source in root.iter("sourcefile"):
                for line in source.findall("line"):
                    if kind == "LINE":
                        covered_instructions = _coerce_non_negative_int(
                            line.attrib.get("ci", "0"),
                            label="JaCoCo LINE ci",
                        )
                        missed_instructions = _coerce_non_negative_int(
                            line.attrib.get("mi", "0"),
                            label="JaCoCo LINE mi",
                        )
                        if covered_instructions > 0:
                            covered += 1
                        elif missed_instructions > 0:
                            missed += 1
                    else:
                        missed += _coerce_non_negative_int(
                            line.attrib.get("mb", "0"),
                            label="JaCoCo BRANCH mb",
                        )
                        covered += _coerce_non_negative_int(
                            line.attrib.get("cb", "0"),
                            label="JaCoCo BRANCH cb",
                        )
            result[kind] = {"missed": missed, "covered": covered}
        else:
            result[kind] = {
                "missed": _coerce_non_negative_int(
                    node.attrib.get("missed", "0"),
                    label=f"JaCoCo {kind} missed",
                ),
                "covered": _coerce_non_negative_int(
                    node.attrib.get("covered", "0"),
                    label=f"JaCoCo {kind} covered",
                ),
            }
    return (
        {
            "lineCovered": result["LINE"]["covered"],
            "lineTotal": result["LINE"]["covered"] + result["LINE"]["missed"],
            "branchCovered": result["BRANCH"]["covered"],
            "branchTotal": result["BRANCH"]["covered"] + result["BRANCH"]["missed"],
        },
        result,
    )


def _parse_jacoco(
    target: UtTarget,
    report_patterns: Sequence[str],
) -> tuple[dict[str, int], dict[str, int], list[Path]]:
    report_paths = _report_paths(target.snapshot, report_patterns)
    if not report_paths:
        raise UtExecutionError(
            f"未生成 JaCoCo XML 覆盖率报告: {', '.join(report_patterns)}"
        )
    executable: dict[tuple[str, int], dict[str, int]] = {}
    reported_paths: set[str] = set()
    actual: dict[str, int] | None = None
    module_prefix = "" if target.module == "." else target.module
    for report_path in report_paths:
        try:
            root = ET.parse(report_path).getroot()
        except (ET.ParseError, OSError) as exc:
            raise UtExecutionError(
                f"无法解析 JaCoCo XML: {report_path}: {exc}"
            ) from exc
        counters, _ = _counter_totals(root)
        if actual is None:
            actual = counters
        else:
            for key in actual:
                actual[key] += counters[key]
        for package in root.iter("package"):
            package_name = package.attrib.get("name", "")
            for source in package.findall("sourcefile"):
                source_path = "/".join(
                    part
                    for part in (
                        module_prefix,
                        "src/main/java",
                        package_name,
                        source.attrib.get("name", ""),
                    )
                    if part
                )
                reported_paths.add(source_path)
                for line in source.findall("line"):
                    number = _coerce_non_negative_int(
                        line.attrib.get("nr", "0"),
                        label=f"JaCoCo line nr ({source_path})",
                    )
                    if number <= 0:
                        continue
                    ci = _coerce_non_negative_int(
                        line.attrib.get("ci", "0"),
                        label=f"JaCoCo ci ({source_path}:{number})",
                    )
                    mi = _coerce_non_negative_int(
                        line.attrib.get("mi", "0"),
                        label=f"JaCoCo mi ({source_path}:{number})",
                    )
                    cb = _coerce_non_negative_int(
                        line.attrib.get("cb", "0"),
                        label=f"JaCoCo cb ({source_path}:{number})",
                    )
                    mb = _coerce_non_negative_int(
                        line.attrib.get("mb", "0"),
                        label=f"JaCoCo mb ({source_path}:{number})",
                    )
                    executable[(source_path, number)] = {
                        "lineHit": ci + mi > 0,
                        "lineCovered": ci > 0,
                        "branchCovered": cb,
                        "branchTotal": cb + mb,
                    }
    missing_changed = sorted(
        path for path in target.changed_lines if path not in reported_paths
    )
    if missing_changed:
        raise UtExecutionError(
            "JaCoCo 报告遗漏含需求变更的生产文件，无法形成完整覆盖率: "
            + ", ".join(missing_changed[:10])
        )
    candidates = [
        (path, line)
        for path, lines in target.changed_lines.items()
        for line in lines
        if (path, line) in executable
    ]
    changed = {
        "lineCovered": sum(
            executable[(path, line)]["lineCovered"] for path, line in candidates
        ),
        "lineTotal": len(candidates),
        "branchCovered": sum(
            executable[(path, line)]["branchCovered"] for path, line in candidates
        ),
        "branchTotal": sum(
            executable[(path, line)]["branchTotal"] for path, line in candidates
        ),
    }
    assert actual is not None
    return changed, actual, report_paths


def _relative_coverage_path(raw_path: str, snapshot: Path) -> str | None:
    candidate = Path(raw_path)
    if candidate.is_absolute():
        try:
            return candidate.resolve().relative_to(snapshot.resolve()).as_posix()
        except ValueError:
            return None
    return candidate.as_posix().removeprefix("./")


def _parse_istanbul(
    target: UtTarget,
    report_patterns: Sequence[str],
) -> tuple[dict[str, int], dict[str, int], list[Path]]:
    report_paths = _report_paths(target.snapshot, report_patterns)
    if not report_paths:
        raise UtExecutionError(
            f"未生成 Istanbul JSON 覆盖率报告: {', '.join(report_patterns)}"
        )
    lines: dict[tuple[str, int], bool] = {}
    branches: dict[tuple[str, int, str, int], bool] = {}
    reported_paths: set[str] = set()
    for report_path in report_paths:
        try:
            payload = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise UtExecutionError(
                f"无法解析 Istanbul JSON: {report_path}: {exc}"
            ) from exc
        if not isinstance(payload, dict):
            raise UtExecutionError(f"Istanbul JSON 顶层必须是对象: {report_path}")
        for raw_path, file_data in payload.items():
            relative = _relative_coverage_path(str(raw_path), target.snapshot)
            if not relative or not _is_production_path(relative, target.contract):
                continue
            if not isinstance(file_data, dict):
                continue
            reported_paths.add(relative)
            statement_map = file_data.get("statementMap") or {}
            statement_hits = file_data.get("s") or {}
            if not isinstance(statement_map, dict) or not isinstance(statement_hits, dict):
                raise UtExecutionError(f"Istanbul statementMap/s 无效: {relative}")
            for statement_id, location in statement_map.items():
                if not isinstance(location, dict):
                    raise UtExecutionError(
                        f"Istanbul statementMap 位置无效: {relative}#{statement_id}"
                    )
                start = location.get("start")
                if not isinstance(start, dict):
                    raise UtExecutionError(
                        f"Istanbul statementMap start 无效: {relative}#{statement_id}"
                    )
                line = _coerce_non_negative_int(
                    start.get("line"),
                    label=f"Istanbul statementMap line ({relative}#{statement_id})",
                    default=0,
                )
                if line <= 0:
                    continue
                hit_count = _coerce_non_negative_int(
                    statement_hits.get(statement_id, 0),
                    label=f"Istanbul statement hit ({relative}#{statement_id})",
                )
                hit = hit_count > 0
                key = (relative, line)
                lines[key] = lines.get(key, False) or hit
            branch_map = file_data.get("branchMap") or {}
            branch_hits = file_data.get("b") or {}
            if not isinstance(branch_map, dict) or not isinstance(branch_hits, dict):
                raise UtExecutionError(f"Istanbul branchMap/b 无效: {relative}")
            for branch_id, entry in branch_map.items():
                if not isinstance(entry, dict):
                    raise UtExecutionError(
                        f"Istanbul branchMap 分支无效: {relative}#{branch_id}"
                    )
                anchor = entry.get("line")
                if anchor is None:
                    loc = entry.get("loc")
                    if not isinstance(loc, dict):
                        raise UtExecutionError(
                            f"Istanbul branchMap loc 无效: {relative}#{branch_id}"
                        )
                    start = loc.get("start")
                    if not isinstance(start, dict):
                        raise UtExecutionError(
                            f"Istanbul branchMap start 无效: {relative}#{branch_id}"
                        )
                    anchor = start.get("line")
                line = _coerce_non_negative_int(
                    anchor,
                    label=f"Istanbul branchMap line ({relative}#{branch_id})",
                    default=0,
                )
                if line <= 0:
                    continue
                hits = branch_hits.get(branch_id)
                if not isinstance(hits, list):
                    raise UtExecutionError(
                        f"Istanbul branch hits 无效: {relative}#{branch_id}"
                    )
                for branch_index, count in enumerate(hits):
                    key = (relative, line, str(branch_id), branch_index)
                    hit_count = _coerce_non_negative_int(
                        count,
                        label=(
                            "Istanbul branch hit "
                            f"({relative}#{branch_id}[{branch_index}])"
                        ),
                    )
                    branches[key] = branches.get(key, False) or hit_count > 0
    missing_changed = sorted(
        path for path in target.changed_lines if path not in reported_paths
    )
    if missing_changed:
        raise UtExecutionError(
            "Istanbul 报告遗漏含需求变更的生产文件，无法形成完整覆盖率: "
            + ", ".join(missing_changed[:10])
        )
    candidates = [
        (path, line)
        for path, numbers in target.changed_lines.items()
        for line in numbers
        if (path, line) in lines
    ]
    changed_lines_by_path = {
        path: set(numbers) for path, numbers in target.changed_lines.items()
    }
    changed_branch_values = [
        covered
        for (path, line, _, _), covered in branches.items()
        if line in changed_lines_by_path.get(path, set())
    ]
    changed = {
        "lineCovered": sum(lines[(path, line)] for path, line in candidates),
        "lineTotal": len(candidates),
        "branchCovered": sum(changed_branch_values),
        "branchTotal": len(changed_branch_values),
    }
    actual = {
        "lineCovered": sum(lines.values()),
        "lineTotal": len(lines),
        "branchCovered": sum(branches.values()),
        "branchTotal": len(branches),
    }
    return changed, actual, report_paths


def _rate(covered: int, total: int) -> float | None:
    if total <= 0:
        return None
    return round(covered * 100 / total, 2)


def _coverage_payload(counts: Mapping[str, Any]) -> dict[str, Any]:
    line_total = int(counts.get("lineTotal", 0))
    branch_total = int(counts.get("branchTotal", 0))
    line_covered = int(counts.get("lineCovered", 0))
    branch_covered = int(counts.get("branchCovered", 0))
    return {
        "lineCovered": line_covered,
        "lineTotal": line_total,
        "lineRate": _rate(line_covered, line_total),
        "branchCovered": branch_covered,
        "branchTotal": branch_total,
        "branchRate": _rate(branch_covered, branch_total),
    }


def _run_command(
    command: Sequence[str],
    *,
    cwd: Path,
    timeout: int,
    environment: dict[str, str],
) -> tuple[int, float, str, str, bool]:
    started = time.monotonic()
    timed_out = False
    try:
        process_command = command_for_subprocess(command)
        popen_options: dict[str, Any] = {}
        if os.name == "nt":
            popen_options["creationflags"] = getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0
            )
        else:
            popen_options["start_new_session"] = True
        process = subprocess.Popen(
            process_command,
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=environment,
            **popen_options,
        )
    except FileNotFoundError as exc:
        raise UtExecutionError(
            f"找不到测试命令: {command[0]}", category="MISSING_TOOL"
        ) from exc
    stdout_b = b""
    stderr_b = b""
    try:
        stdout_b, stderr_b = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        _terminate_process_tree(process)
        try:
            stdout_b, stderr_b = process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            _terminate_process_tree(process)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            stdout_b = stdout_b or _to_bytes(exc.stdout)
            stderr_b = stderr_b or _to_bytes(exc.stderr)
    return (
        124 if timed_out else int(process.returncode),
        time.monotonic() - started,
        _decode_output_bytes(stdout_b),
        _decode_output_bytes(stderr_b),
        timed_out,
    )


def _to_bytes(value: str | bytes | None) -> bytes:
    if isinstance(value, bytes):
        return value
    return (value or "").encode("utf-8")


_HIGH_SIGNAL_LOG_RE = re.compile(
    r"(?:is not recognized|not found in .+|Command failed with exit code|"
    r"找不到符号|程序包[^\s]+不存在|符号:|错误:\s*找不到|COMPILATION ERROR|"
    r"^\[ERROR\]\s+/.+\.java|"
    r"\bERR_MODULE_NOT_FOUND\b|\bMODULE_NOT_FOUND\b|\bERR_PNPM_RECURSIVE_EXEC_FIRST_FAIL\b|"
    r"suite crashed|Cannot find module|Failed to resolve)",
    re.IGNORECASE,
)
_NOISE_LOG_RE = re.compile(
    r"(?:^\s*\[Help \d+\]|cwiki\.apache\.org|Re-run Maven|To see the full stack trace|"
    r"^\[INFO\]\s*(?:BUILD|---|$))",
    re.IGNORECASE,
)


def _extract_failure_excerpt(stdout: str, stderr: str, limit: int = 3) -> str:
    combined = f"{stderr or ''}\n{stdout or ''}"
    lines = [
        re.sub(r"\s+", " ", line).strip()
        for line in combined.splitlines()
        if line.strip()
    ]
    meaningful = [line for line in lines if not _NOISE_LOG_RE.search(line)]
    scored: list[tuple[int, int, str]] = []
    for index, line in enumerate(meaningful):
        score = 0
        if _HIGH_SIGNAL_LOG_RE.search(line):
            score = 100
        elif re.search(r"^\[ERROR\]", line):
            score = 60
        elif re.search(r"(?:error|failed|exception|错误|失败)", line, re.IGNORECASE):
            score = 40
        if score:
            scored.append((-score, index, line))
    picked = [item[2] for item in sorted(scored)[:limit]]
    if not picked:
        picked = meaningful[-limit:] or lines[-limit:] or ["未生成有效单测报告"]
    excerpt = " | ".join(dict.fromkeys(picked))
    return excerpt[:400]


def _classify_failure(text: str, *, default: str = "COMMAND_FAILED") -> str:
    if re.search(
        r"is not recognized|Cannot find module|MODULE_NOT_FOUND|ERR_MODULE_NOT_FOUND|"
        r"找不到测试命令|vitest.*(?:不存在|缺失)",
        text,
        re.IGNORECASE,
    ):
        return "MISSING_DEPENDENCY"
    if re.search(
        r"COMPILATION ERROR|找不到符号|程序包[^\s]+不存在|错误:\s*找不到|Maven.*compile|maven-compiler-plugin",
        text,
        re.IGNORECASE,
    ):
        return "COMPILE_FAILED"
    return default


def _is_reparse_point(path: Path) -> bool:
    try:
        stat_result = path.lstat()
    except OSError:
        return False
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    attrs = getattr(stat_result, "st_file_attributes", 0)
    return path.is_symlink() or bool(attrs & reparse_flag)


def _remove_directory_link(link: Path) -> None:
    if not link.exists() and not os.path.lexists(link):
        return
    if not _is_reparse_point(link):
        raise ReviewError(f"refusing to remove non-link node_modules path: {link}")
    os.rmdir(link)


def _web_package_manager(target: UtTarget) -> str:
    command = _full_test_command(target)
    first = Path(command[0]).name.lower()
    for candidate in ("pnpm", "npm", "yarn"):
        if first.startswith(candidate):
            return candidate
    return "pnpm"


def _lockfile_names(pm: str) -> tuple[str, ...]:
    if pm == "pnpm":
        return ("pnpm-lock.yaml",)
    if pm == "npm":
        return ("package-lock.json", "npm-shrinkwrap.json")
    return ("yarn.lock",)


def _prepare_web_node_modules(
    target: UtTarget,
    source_repo_path: Path | None,
) -> tuple[Path | None, str]:
    link_path = target.snapshot / "node_modules"
    if link_path.exists() or os.path.lexists(link_path):
        return None, "快照已包含 node_modules，直接使用。"
    if source_repo_path is None:
        raise UtExecutionError(
            f"{target.name}: node_modules 不存在，且 manifest 未记录源仓库路径",
            category="MISSING_DEPENDENCY",
        )
    source_modules = source_repo_path / "node_modules"
    pm = _web_package_manager(target)
    lock_names = _lockfile_names(pm)
    source_locks = [name for name in lock_names if (source_repo_path / name).is_file()]
    snapshot_locks = [name for name in lock_names if (target.snapshot / name).is_file()]
    if not source_locks or sorted(source_locks) != sorted(snapshot_locks):
        raise UtExecutionError(
            f"{target.name}: 源仓库缺少匹配的锁文件（{', '.join(snapshot_locks or lock_names)}）",
            category="MISSING_DEPENDENCY",
        )
    for name in snapshot_locks:
        if sha256_file(target.snapshot / name) != sha256_file(source_repo_path / name):
            raise UtExecutionError(
                f"{target.name}: 源仓库 {name} 与快照不一致，拒绝复用其 node_modules",
                category="MISSING_DEPENDENCY",
            )
    bin_names = None
    package_json = target.snapshot / "package.json"
    if package_json.is_file():
        try:
            scripts = json.loads(package_json.read_text(encoding="utf-8-sig")).get("scripts") or {}
            test_unit_script = str(scripts.get("test:unit") or scripts.get("test") or "")
            if "vitest" in test_unit_script:
                bin_names = ["vitest.cmd", "vitest"]
        except (OSError, ValueError):
            pass
    if bin_names and not any((source_modules / ".bin" / name).exists() for name in bin_names):
        raise UtExecutionError(
            f"{target.name}: 源仓库 node_modules 不完整（缺少 {bin_names[0]}）",
            category="MISSING_DEPENDENCY",
        )
    try:
        if os.name == "nt":
            created = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link_path), str(source_modules)],
                capture_output=True,
                text=True,
                check=False,
            )
            if created.returncode != 0:
                raise OSError((created.stderr or created.stdout or "").strip())
        else:
            os.symlink(source_modules, link_path, target_is_directory=True)
    except OSError as exc:
        raise UtExecutionError(
            f"{target.name}: 创建 node_modules 只读链接失败: {exc}",
            category="MISSING_DEPENDENCY",
        ) from exc
    return link_path, f"复用源仓库依赖目录（{pm} 锁文件一致）"


def _rmtree_with_retry(path: Path | None) -> None:
    if path is None or not path.exists():
        return
    for attempt in range(5):
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return
        time.sleep(0.2 * (attempt + 1))


def _timeout_text(value: str | bytes | None) -> str:
    if isinstance(value, bytes):
        return _decode_output_bytes(value)
    return value or ""


def _terminate_process_tree(process: subprocess.Popen[Any]) -> None:
    if os.name == "nt":
        try:
            subprocess.run(
                [
                    "taskkill",
                    "/PID",
                    str(process.pid),
                    "/T",
                    "/F",
                ],
                capture_output=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass
    if process.poll() is None:
        try:
            process.kill()
        except OSError:
            pass


def _copy_evidence(
    *,
    run_dir: Path,
    run_id: str,
    target: UtTarget,
    reports: Sequence[Path],
    summary: dict[str, Any],
    log_text: str,
    command_record: dict[str, Any],
    extra_secrets: Sequence[str] = (),
) -> tuple[str, Path]:
    safe = _safe_name(target.name)
    relative = f".data/evidence/ut/{run_id}/{safe}/"
    evidence_dir = run_dir / "evidence" / "ut" / run_id / safe
    evidence_dir.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for source in reports:
        if not source.is_file():
            continue
        destination = evidence_dir / source.name
        suffix = 2
        while destination.exists():
            destination = evidence_dir / f"{source.stem}-{suffix}{source.suffix}"
            suffix += 1
        sanitize_file_to(source, destination, extra_secrets=extra_secrets)
        copied.append(destination.name)
    (evidence_dir / "run.log").write_text(
        redact_sensitive_text(log_text, extra_secrets=extra_secrets),
        encoding="utf-8",
    )
    write_json(
        evidence_dir / "command.json",
        redact_sensitive_value(command_record, extra_secrets=extra_secrets),
    )
    write_json(
        evidence_dir / "summary.json",
        redact_sensitive_value(summary, extra_secrets=extra_secrets),
    )
    return relative, evidence_dir


@dataclass
class _RunArtifacts:
    command: list[str]
    returncode: int
    elapsed: float
    stdout: str
    stderr: str
    timed_out: bool
    tests: dict[str, Any]
    junit_parse_error: str = ""
    dependency_note: str = ""

    def command_record(self, target: UtTarget) -> dict[str, Any]:
        record: dict[str, Any] = {
            "target": target.name,
            "repository": target.repo_name,
            "module": target.module,
            "command": self.command,
            "exitCode": self.returncode,
            "timedOut": self.timed_out,
            "elapsedSeconds": round(self.elapsed, 2),
        }
        if self.dependency_note:
            record["dependencyResolution"] = self.dependency_note
        if self.junit_parse_error:
            record["junitParseError"] = self.junit_parse_error
        return record

    def log_text(self) -> str:
        return (
            f"$ {' '.join(self.command)}\n"
            f"exit_code={self.returncode}\n"
            f"elapsed_seconds={self.elapsed:.2f}\n"
            f"timed_out={self.timed_out}\n\n"
            f"--- stdout ---\n{self.stdout}\n"
            f"--- stderr ---\n{self.stderr}\n"
        )


def _temp_root_of_artifacts(artifacts: _RunArtifacts | None) -> Path | None:
    if artifacts is None:
        return None
    for index, token in enumerate(artifacts.command):
        if token == "-c" and index + 1 < len(artifacts.command):
            parent = Path(artifacts.command[index + 1]).resolve().parent
            if (
                parent.name.startswith(("review-ut-ref-", "review-ut-cache-"))
                and parent.parent == Path(tempfile.gettempdir()).resolve()
            ):
                return parent
    return None


def _run_web_reference_coverage(
    target: UtTarget,
    *,
    timeout: int,
    environment: dict[str, str],
) -> tuple[_RunArtifacts | None, dict[str, int] | None, dict[str, int] | None, Path | None, str, Path | None]:
    config_tmp: Path | None = None
    snap_ref_root = Path(
        tempfile.mkdtemp(prefix=".ut-reference-", dir=str(target.snapshot))
    )
    try:
        config_tmp = Path(tempfile.mkdtemp(prefix="review-ut-ref-"))
        ref_junit_paths = [
            snap_ref_root / f"ref-junit-{index}.xml"
            for index in range(max(1, len(_report_patterns(target, "tests"))))
        ]
        config_path = _write_web_reference_config(
            target,
            config_tmp,
            reports_dir=snap_ref_root / "coverage",
            junit_files=ref_junit_paths,
        )
        command = _build_web_runtime_command(
            target,
            config_path=config_path,
            force_report_on_failure=True,
        )
        returncode, elapsed, stdout, stderr, timed_out = _run_command(
            command,
            cwd=target.snapshot,
            timeout=timeout,
            environment=environment,
        )
        parse_patterns = [
            p.relative_to(target.snapshot).as_posix() for p in ref_junit_paths if p.is_file()
        ]
        if not parse_patterns:
            parse_patterns = list(_report_patterns(target, "tests"))
        try:
            tests = _parse_junit(parse_patterns, target.snapshot)
            junit_parse_error = ""
        except UtExecutionError as exc:
            tests = _empty_junit_summary()
            junit_parse_error = str(exc)
        artifacts = _RunArtifacts(
            command=command,
            returncode=returncode,
            elapsed=elapsed,
            stdout=stdout,
            stderr=stderr,
            timed_out=timed_out,
            tests=tests,
            junit_parse_error=junit_parse_error,
        )
        if timed_out or int(tests["total"]) <= 0:
            note = f"参考重跑未取得有效单测结果（exit_code={returncode}）"
            if junit_parse_error:
                note += f"：{junit_parse_error}"
            _rmtree_with_retry(snap_ref_root / "coverage")
            return artifacts, None, None, None, note, snap_ref_root
        rel_cov = (snap_ref_root / "coverage" / "coverage-final.json").relative_to(
            target.snapshot
        ).as_posix()
        try:
            changed, actual, _coverage_reports = _parse_istanbul(
                target,
                [rel_cov],
            )
        except UtExecutionError as exc:
            _rmtree_with_retry(snap_ref_root / "coverage")
            return artifacts, None, None, None, str(exc), snap_ref_root
        note = "隔离快照临时开启 coverage.reportOnFailure=true 重跑"
        if int(actual.get("lineTotal") or 0) <= 0:
            note += "（未统计到可执行行）"
            _rmtree_with_retry(snap_ref_root / "coverage")
            return artifacts, None, None, None, note, snap_ref_root
        return artifacts, changed, actual, snap_ref_root / "coverage", note, snap_ref_root
    except (UtExecutionError, OSError, ReviewError) as exc:
        _rmtree_with_retry(snap_ref_root)
        _rmtree_with_retry(config_tmp)
        return None, None, None, None, str(exc), None


def _write_compact_istanbul_reference(
    source: Path,
    destination: Path,
    *,
    keep_paths: set[str],
    snapshot: Path,
    extra_secrets: Sequence[str],
) -> None:
    try:
        payload = json.loads(source.read_text(encoding="utf-8", errors="replace"))
    except ValueError:
        return
    if not isinstance(payload, dict) or not keep_paths:
        return
    filtered: dict[str, Any] = {}
    for raw_key, file_data in payload.items():
        rel = _relative_coverage_path(str(raw_key), snapshot)
        if rel in keep_paths and isinstance(file_data, dict):
            filtered[rel] = {
                key: file_data[key]
                for key in ("statementMap", "s", "branchMap", "b")
                if key in file_data
            }
    if not filtered:
        return
    write_json(destination, redact_sensitive_value(filtered, extra_secrets=extra_secrets))


def _coverage_provider_label(target: UtTarget) -> str:
    if target.kind != "web":
        return "JaCoCo"
    config_files = sorted(
        path
        for pattern in ("vitest.config.*", "vite.config.*")
        for path in target.snapshot.glob(pattern)
        if path.is_file()
    )
    for config_file in config_files:
        try:
            content = config_file.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if re.search(r"provider\s*:\s*['\"]istanbul['\"]", content):
            return "Istanbul"
    return "V8"


def _format_cov_rate(payload: Mapping[str, Any], *, branch: bool = False) -> str:
    if branch:
        covered, total, rate = (
            int(payload.get("branchCovered") or 0),
            int(payload.get("branchTotal") or 0),
            payload.get("branchRate"),
        )
    else:
        covered, total, rate = (
            int(payload.get("lineCovered") or 0),
            int(payload.get("lineTotal") or 0),
            payload.get("lineRate"),
        )
    rate_text = "—" if rate is None else f"{rate}%"
    return f"{rate_text}（{covered}/{total}）"


def _reference_summary_sentence(
    reference_actual: Mapping[str, Any] | None,
    reference_changed: Mapping[str, Any] | None,
    reference_note: str,
    target: UtTarget,
    *,
    tests_consistent: bool | None = None,
) -> str:
    if not reference_actual:
        return f"参考覆盖率重跑未产出可用指标（{reference_note or '未执行或执行失败'}）。" if reference_note else ""
    if int(reference_actual.get("lineTotal") or 0) <= 0:
        return f"参考覆盖率重跑未统计到可执行行（{reference_note}）。"
    provider_label = _coverage_provider_label(target)
    v8_note = (
        "V8 分支为块计数口径，非多出口分支；失败现场路径不完整，仅供参考"
        if provider_label == "V8"
        else "失败现场覆盖路径不完整，仅供参考"
    )
    line_part = f"整模块行 {_format_cov_rate(reference_actual)}"
    branch_part = (
        f"、分支 {_format_cov_rate(reference_actual, branch=True)}"
        if int(reference_actual.get("branchTotal") or 0) > 0
        else ""
    )
    changed_part = ""
    if reference_changed is not None and int(reference_changed.get("lineTotal") or 0) > 0:
        c_line = f"变更行 {_format_cov_rate(reference_changed)}"
        c_branch = (
            f"/分支 {_format_cov_rate(reference_changed, branch=True)}"
            if int(reference_changed.get("branchTotal") or 0) > 0
            else ""
        )
        changed_part = f"；变更范围：{c_line}{c_branch}"
    consistency_part = (
        ""
        if tests_consistent is not False
        else "；注意：参考重跑失败用例集合与原样不一致，指标偏差风险更高"
    )
    return (
        f"【失败现场参考】{line_part}{branch_part}{changed_part}（临时开 reportOnFailure 重跑，{v8_note}{consistency_part}）。"
    )


def _execute_target(
    target: UtTarget,
    *,
    run_dir: Path,
    run_id: str,
    timeout: int,
    extra_secrets: Sequence[str] = (),
    source_repo_path: Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    test_patterns = _report_patterns(target, "tests")
    coverage_patterns = _report_patterns(target, "coverage")
    _clean_stale_reports(target, [*test_patterns, *coverage_patterns])
    environment = _test_environment(target)
    created_link: Path | None = None
    dependency_note = ""
    original: _RunArtifacts | None = None
    vitest_web = _is_vitest_web_target(target)
    ref_art: _RunArtifacts | None = None
    ref_snap_root: Path | None = None
    original_stage_dir: Path | None = None
    cache_guard_tmp: Path | None = None
    try:
        if target.kind == "web":
            created_link, dependency_note = _prepare_web_node_modules(
                target, source_repo_path
            )
            if vitest_web:
                config_arg: Path | None = None
                if created_link is not None:
                    cache_guard_tmp = Path(tempfile.mkdtemp(prefix="review-ut-cache-"))
                    config_arg = _write_web_cache_guard_config(
                        target,
                        cache_guard_tmp,
                        cache_dir=cache_guard_tmp / "cache",
                    )
                    if config_arg is not None:
                        dependency_note = (
                            f"{dependency_note} 已通过临时缓存重定向配置隔离 Vitest 缓存，避免写入源仓 node_modules/.vitest。"
                        ).strip()
                    else:
                        _rmtree_with_retry(cache_guard_tmp)
                        cache_guard_tmp = None
                command = _build_web_runtime_command(target, config_path=config_arg)
            else:
                command = _full_test_command(target)
        else:
            command = _full_test_command(target)
        returncode, elapsed, stdout, stderr, timed_out = _run_command(
            command,
            cwd=target.snapshot,
            timeout=timeout,
            environment=environment,
        )
        try:
            tests = _parse_junit(test_patterns, target.snapshot)
            junit_parse_error = ""
        except UtExecutionError as exc:
            tests = _empty_junit_summary()
            junit_parse_error = str(exc)
        staged_tests = dict(tests)
        if tests["reports"]:
            safe = _safe_name(target.name)
            original_stage_dir = (
                run_dir
                / "evidence"
                / "ut"
                / run_id
                / ".staging"
                / f"{safe}-{int(time.time() * 1000)}"
            )
            staged_reports: list[Path] = []
            original_stage_dir.mkdir(parents=True, exist_ok=True)
            for index, source_report in enumerate(tests["reports"]):
                if source_report.is_file():
                    sub_dir = original_stage_dir / f"r{index}"
                    sub_dir.mkdir(parents=True, exist_ok=True)
                    dest_report = sub_dir / source_report.name
                    shutil.copyfile(source_report, dest_report)
                    staged_reports.append(dest_report)
            staged_tests["reports"] = staged_reports
        original = _RunArtifacts(
            command=list(command),
            returncode=returncode,
            elapsed=elapsed,
            stdout=stdout,
            stderr=stderr,
            timed_out=timed_out,
            tests=staged_tests,
            junit_parse_error=junit_parse_error,
            dependency_note=dependency_note,
        )
        tests = staged_tests

        ref_changed: dict[str, int] | None = None
        ref_actual: dict[str, int] | None = None
        ref_cov_dir: Path | None = None
        ref_note = ""
        ran_reference = False
        if (
            vitest_web
            and not timed_out
            and not _report_paths(target.snapshot, coverage_patterns)
        ):
            ran_reference = True
            (
                ref_art,
                ref_changed,
                ref_actual,
                ref_cov_dir,
                ref_note,
                ref_snap_root,
            ) = _run_web_reference_coverage(
                target,
                timeout=timeout,
                environment=environment,
            )
        reference_actual_payload = (
            _coverage_payload(ref_actual) if ref_actual is not None else None
        )
        reference_changed_payload = (
            _coverage_payload(ref_changed) if ref_changed is not None else None
        )
        reference_tests_consistent: bool | None = None
        if ref_art is not None and reference_actual_payload is not None:
            reference_tests_consistent = (
                set(ref_art.tests.get("failed_names") or [])
                == set(tests.get("failed_names") or [])
                and int(ref_art.tests.get("total") or 0) > 0
            )

        command_record = original.command_record(target)
        if target.kind == "web":
            command_record["coverageStrategy"] = (
                "original-then-isolated-reference"
                if ran_reference
                else "original"
            )
        log_text = original.log_text()
        if ref_art is not None:
            log_text += (
                f"\n\n=== reference coverage run summary ===\n"
                f"note: {ref_note}\n"
                f"command: {' '.join(ref_art.command)}\n"
                f"exit_code={ref_art.returncode} elapsed_seconds={ref_art.elapsed:.2f} "
                f"timed_out={ref_art.timed_out}\n"
                f"full reference log: reference/run.log\n"
            )
        tests = original.tests
        returncode = original.returncode
        elapsed = original.elapsed
        timed_out = original.timed_out
        stdout = original.stdout
        stderr = original.stderr

        def _write_reference_artifacts(ref_dir: Path) -> None:
            ref_dir.mkdir(parents=True, exist_ok=True)
            if ref_art is not None:
                (ref_dir / "run.log").write_text(
                    redact_sensitive_text(ref_art.log_text(), extra_secrets=extra_secrets),
                    encoding="utf-8",
                )
                write_json(
                    ref_dir / "command.json",
                    redact_sensitive_value(
                        ref_art.command_record(target),
                        extra_secrets=extra_secrets,
                    ),
                )
                ref_summary_tests: dict[str, Any] = {
                    "total": int(ref_art.tests.get("total") or 0),
                    "passed": int(ref_art.tests.get("passed") or 0),
                    "failed": int(ref_art.tests.get("failed") or 0),
                    "skipped": int(ref_art.tests.get("skipped") or 0),
                    "duration": _duration_text(float(ref_art.tests.get("seconds") or 0)),
                }
            if ref_cov_dir is not None:
                coverage_json = ref_cov_dir / "coverage-final.json"
                if coverage_json.is_file():
                    _write_compact_istanbul_reference(
                        coverage_json,
                        ref_dir / "coverage-final.json",
                        keep_paths=set(target.changed_lines),
                        snapshot=target.snapshot,
                        extra_secrets=extra_secrets,
                    )
            ref_summary_payload: dict[str, Any] = {
                "note": ref_note,
                "actual": reference_actual_payload,
                "changed": reference_changed_payload,
            }
            if ref_art is not None:
                ref_summary_payload["tests"] = ref_summary_tests
            if reference_tests_consistent is not None:
                ref_summary_payload["failedTestsMatchOriginal"] = reference_tests_consistent
            write_json(
                ref_dir / "summary.json",
                redact_sensitive_value(
                    ref_summary_payload,
                    extra_secrets=extra_secrets,
                ),
            )

        def persist_failure_evidence(
            status: str,
            failure_category: str,
            message: str,
            reports: Sequence[Path] = (),
        ) -> str:
            failure_note = _failed_tests_note(tests)
            summary_payload: dict[str, Any] = {
                "target": target.name,
                "status": status,
                "failureCategory": failure_category,
                "message": message,
            }
            if int(tests["total"]) > 0:
                summary_payload["tests"] = {
                    "total": tests["total"],
                    "passed": tests["passed"],
                    "failed": tests["failed"],
                    "skipped": tests["skipped"],
                    "duration": _duration_text(tests["seconds"] or elapsed),
                }
            if reference_actual_payload is not None:
                summary_payload["referenceActual"] = reference_actual_payload
            if reference_changed_payload is not None:
                summary_payload["referenceChanged"] = reference_changed_payload
            if reference_tests_consistent is not None:
                summary_payload["referenceFailedTestsMatchOriginal"] = reference_tests_consistent
            if failure_note:
                summary_payload["failures"] = failure_note
            evidence_path, evidence_dir = _copy_evidence(
                run_dir=run_dir,
                run_id=run_id,
                target=target,
                reports=list(reports),
                summary=summary_payload,
                log_text=log_text,
                command_record=command_record,
                extra_secrets=extra_secrets,
            )
            if ran_reference:
                _write_reference_artifacts(evidence_dir / "reference")
            return evidence_path

        def failure_test_counts() -> dict[str, Any] | None:
            if int(tests["total"]) <= 0:
                return None
            return {
                "total": int(tests["total"]),
                "passed": int(tests["passed"]),
                "failed": int(tests["failed"]),
                "duration": _duration_text(tests["seconds"] or elapsed),
            }

        return _classify_and_finish_target(
            target,
            tests=tests,
            elapsed=elapsed,
            stdout=stdout,
            stderr=stderr,
            returncode=returncode,
            timed_out=timed_out,
            timeout=timeout,
            command_record=command_record,
            log_text=log_text,
            test_patterns=test_patterns,
            coverage_patterns=coverage_patterns,
            run_dir=run_dir,
            run_id=run_id,
            extra_secrets=extra_secrets,
            persist_failure_evidence=persist_failure_evidence,
            failure_test_counts=failure_test_counts,
            reference_actual_payload=reference_actual_payload,
            reference_changed_payload=reference_changed_payload,
            reference_note=ref_note,
                reference_tests_consistent=reference_tests_consistent,
        )
    finally:
        for cleanup_dir in (
            _temp_root_of_artifacts(ref_art),
            ref_snap_root,
            original_stage_dir,
            cache_guard_tmp,
        ):
            if cleanup_dir is not None:
                _rmtree_with_retry(cleanup_dir)
        staging_root = run_dir / "evidence" / "ut" / run_id / ".staging"
        try:
            if staging_root.is_dir() and not any(staging_root.iterdir()):
                staging_root.rmdir()
        except OSError:
            pass
        if created_link is not None:
            _remove_directory_link(created_link)


def _classify_and_finish_target(
    target: UtTarget,
    *,
    tests: Mapping[str, Any],
    elapsed: float,
    stdout: str,
    stderr: str,
    returncode: int,
    timed_out: bool,
    timeout: int,
    command_record: Mapping[str, Any],
    log_text: str,
    test_patterns: Sequence[str],
    coverage_patterns: Sequence[str],
    run_dir: Path,
    run_id: str,
    extra_secrets: Sequence[str],
    persist_failure_evidence: Any,
    failure_test_counts: Any,
    reference_actual_payload: dict[str, Any] | None,
    reference_changed_payload: dict[str, Any] | None,
    reference_note: str,
    reference_tests_consistent: bool | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    failure_note = _failed_tests_note(tests)
    excerpt = _extract_failure_excerpt(stdout, stderr)
    junit_parse_error = str(command_record.get("junitParseError") or "")
    ref_sentence = _reference_summary_sentence(
        reference_actual_payload,
        reference_changed_payload,
        reference_note,
        target,
        tests_consistent=reference_tests_consistent,
    )
    if timed_out:
        message = f"全量单测超时（{timeout}s）。"
        evidence_path = persist_failure_evidence(
            "TIMED_OUT",
            "TIMED_OUT",
            message,
            tests["reports"],
        )
        raise UtExecutionError(
            redact_sensitive_text(
                f"全量单测超时（{timeout}s）；证据: {evidence_path}",
                extra_secrets=extra_secrets,
            ),
            category="TIMED_OUT",
            evidence_path=evidence_path,
            tests=failure_test_counts(),
        )
    if tests["total"] <= 0:
        category = _classify_failure(f"{excerpt}\n{stderr}", default="MISSING_DEPENDENCY")
        detail = junit_parse_error or excerpt
        evidence_message = (
            f"单测命令已运行但未取得有效单测结果（{FAILURE_CATEGORY_LABELS[category]}，"
            f"exit_code={returncode}）：{detail}"
        )
        evidence_path = persist_failure_evidence(
            "NO_TEST_REPORT",
            category,
            evidence_message,
            tests["reports"],
        )
        raise UtExecutionError(
            redact_sensitive_text(
                f"未取得有效单测结果（{FAILURE_CATEGORY_LABELS[category]}）：{detail}；证据: {evidence_path}",
                extra_secrets=extra_secrets,
            ),
            category=category,
            evidence_path=evidence_path,
            tests=failure_test_counts(),
        )
    if returncode != 0 and int(tests["failed"]) <= 0:
        category = _classify_failure(f"{excerpt}\n{stderr}")
        message = f"测试命令异常退出（exit_code={returncode}）且有效报告中未发现失败用例: {excerpt}"
        evidence_path = persist_failure_evidence(
            "COMMAND_FAILED",
            category,
            message,
            tests["reports"],
        )
        raise UtExecutionError(
            redact_sensitive_text(
                f"{message}；证据: {evidence_path}",
                extra_secrets=extra_secrets,
            ),
            category=category,
            evidence_path=evidence_path,
            tests=failure_test_counts(),
        )
    try:
        if target.kind == "java":
            changed, actual, coverage_reports = _parse_jacoco(
                target,
                coverage_patterns,
            )
        else:
            changed, actual, coverage_reports = _parse_istanbul(
                target,
                coverage_patterns,
            )
    except UtExecutionError as exc:
        exc_text = str(exc)
        existing_cov_files = _report_paths(target.snapshot, coverage_patterns)
        is_missing = "未生成" in exc_text and not existing_cov_files
        category = "COVERAGE_REPORT_MISSING" if is_missing else "COVERAGE_REPORT_INVALID"
        tests_sentence = (
            f"单测已完整执行 {tests['total']} 项（通过 {tests['passed']} 项、"
            f"失败 {tests['failed']} 项、跳过 {tests['skipped']} 项）"
        )
        if is_missing and int(tests["failed"]) > 0:
            reason_sentence = (
                f"；{exc}"
                "（通常因存在失败用例且 coverage.reportOnFailure 默认 false）"
            )
        else:
            reason_sentence = f"；{exc}（{FAILURE_CATEGORY_LABELS[category]}）"
        message = f"{tests_sentence}{reason_sentence}。{ref_sentence}".strip()
        evidence_path = persist_failure_evidence(
            category,
            category,
            message,
            tests["reports"],
        )
        raise UtExecutionError(
            redact_sensitive_text(
                f"{message}（证据: {evidence_path}）",
                extra_secrets=extra_secrets,
            ),
            category=category,
            evidence_path=evidence_path,
            tests=failure_test_counts(),
            failures=failure_note,
        ) from exc
    test_seconds = max(0, int(round(float(tests["seconds"] or elapsed))))
    failures = failure_note
    evidence_path, _ = _copy_evidence(
        run_dir=run_dir,
        run_id=run_id,
        target=target,
        reports=[*tests["reports"], *coverage_reports],
        summary={
            "target": target.name,
            "changed": _coverage_payload(changed),
            "actual": _coverage_payload(actual),
            "tests": {
                "total": tests["total"],
                "passed": tests["passed"],
                "failed": tests["failed"],
                "skipped": tests["skipped"],
                "duration": _duration_text(test_seconds),
            },
        },
        log_text=log_text,
        command_record=command_record,
        extra_secrets=extra_secrets,
    )
    module = {
        "name": target.name,
        "sublabel": f"{'Java' if target.kind == 'java' else 'Web'} · 全量单测",
        "status": "COMPLETED",
        "record": f"UT-{run_id}-{_safe_name(target.name)}",
        "evidencePath": evidence_path,
        "changed": _coverage_payload(changed),
        "actual": _coverage_payload(actual),
        "tests": {
            "total": tests["total"],
            "passed": tests["passed"],
            "failed": tests["failed"],
            "duration": _duration_text(test_seconds),
        },
        "failures": failures,
    }
    outcome: dict[str, Any] = {
        "name": target.name,
        "status": "COMPLETED",
        "category": "COMPLETED",
        "evidencePath": evidence_path,
        "actual": _coverage_payload(actual),
        "tests": dict(module["tests"]),
        "message": "",
    }
    detail = {
        "exitCode": returncode,
        "testsSkipped": tests["skipped"],
        "testSeconds": test_seconds,
        "command": command_record.get("command") or [],
        "outcome": outcome,
    }
    return module, changed, detail


def _empty_junit_summary() -> dict[str, Any]:
    return {
        "total": 0,
        "passed": 0,
        "failed": 0,
        "skipped": 0,
        "seconds": 0.0,
        "failed_names": [],
        "reports": [],
    }


def _source_repo_path_for(manifest: Mapping[str, Any], repo_name: str) -> Path | None:
    for repo in manifest.get("repos") or []:
        if isinstance(repo, Mapping) and str(repo.get("name") or "") == repo_name:
            raw = str(repo.get("path") or repo.get("repo_path") or "").strip()
            if raw:
                return Path(raw).expanduser()
    return None


def _module_outcome_from_completed(module: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "name": str(module.get("name") or ""),
        "status": "COMPLETED",
        "category": "COMPLETED",
        "evidencePath": str(module.get("evidencePath") or ""),
        "actual": module.get("actual"),
        "tests": module.get("tests"),
        "message": "",
    }


def run_ut_execution(
    run_dir: Path,
    manifest: Mapping[str, Any],
    change_set: Mapping[str, Any],
    *,
    timeout: int = 1800,
    extra_secrets: Sequence[str] = (),
) -> dict[str, Any]:
    run_id = str(manifest.get("run_id") or run_dir.name)
    timezone_name = str(manifest.get("timezone") or "Asia/Shanghai")
    finished_at = review_time_for_zone(timezone_name)
    try:
        targets = _prepare_targets(manifest, change_set)
    except UtExecutionError as exc:
        return {
            "status": "FAILED",
            "message": str(exc),
            "progress": {"completed": 0, "total": 0},
            "finishedAt": finished_at,
            "data": None,
        }
    if not targets:
        return {
            "status": "BLOCKED",
            "message": "NO_AFFECTED_PRODUCTION_MODULES：未识别到含需求变更的 UT 执行模块。",
            "progress": {"completed": 0, "total": 0},
            "finishedAt": finished_at,
            "data": None,
        }

    modules: list[dict[str, Any]] = []
    outcomes: list[dict[str, Any]] = []
    changed_totals = {
        "lineCovered": 0,
        "lineTotal": 0,
        "branchCovered": 0,
        "branchTotal": 0,
    }
    total_tests = total_passed = total_failed = 0
    total_seconds = 0
    errors: list[str] = []
    completed = 0
    for target in targets:
        source_repo_path = _source_repo_path_for(manifest, target.repo_name)
        try:
            module, changed, detail = _execute_target(
                target,
                run_dir=run_dir,
                run_id=run_id,
                timeout=timeout,
                extra_secrets=extra_secrets,
                source_repo_path=source_repo_path,
            )
        except (UtExecutionError, ReviewError, OSError) as exc:
            category = exc.category if isinstance(exc, UtExecutionError) else "COMMAND_FAILED"
            message = redact_sensitive_text(str(exc), extra_secrets=extra_secrets)
            # 附加 cause（如 _parse_istanbul 的具体原因）已在 message 中，不重复拼接超长尾部
            error_entry = f"{target.name} [{category}]：{message}"
            errors.append(error_entry)
            evidence_path_value = (
                exc.evidence_path if isinstance(exc, UtExecutionError) else ""
            )
            reference_actual_value = None
            if evidence_path_value:
                summary_file = (
                    run_dir
                    / "evidence"
                    / "ut"
                    / run_id
                    / _safe_name(target.name)
                    / "summary.json"
                )
                if summary_file.is_file():
                    try:
                        summary_payload = json.loads(
                            summary_file.read_text(encoding="utf-8")
                        )
                        if isinstance(summary_payload.get("referenceActual"), dict):
                            reference_actual_value = summary_payload["referenceActual"]
                    except (OSError, ValueError):
                        pass
            outcome_item: dict[str, Any] = {
                "name": target.name,
                "status": "FAILED",
                "category": category,
                "evidencePath": evidence_path_value,
                "actual": None,
                "tests": exc.tests if isinstance(exc, UtExecutionError) else None,
                "message": message,
            }
            if reference_actual_value is not None:
                outcome_item["referenceActual"] = reference_actual_value
            if (
                isinstance(exc, UtExecutionError)
                and exc.failures
                and outcome_item.get("tests")
            ):
                outcome_item["failures"] = exc.failures
            outcomes.append(outcome_item)
            continue
        completed += 1
        modules.append(module)
        outcomes.append(_module_outcome_from_completed(module))
        for key in changed_totals:
            changed_totals[key] += int(changed.get(key, 0))
        total_tests += module["tests"]["total"]
        total_passed += module["tests"]["passed"]
        total_failed += module["tests"]["failed"]
        total_seconds += int(detail["testSeconds"])

    if errors:
        status = "PARTIAL" if completed else "FAILED"
        partial_data = None
        if modules:
            partial_data = {
                "finishedAt": finished_at,
                "aggregate": {
                    **_coverage_payload(changed_totals),
                    "testsTotal": total_tests,
                    "testsPassed": total_passed,
                    "testsFailed": total_failed,
                    "duration": _duration_text(total_seconds),
                },
                "modules": modules,
                "errors": errors,
            }
        compact_outcomes = []
        for outcome in outcomes:
            item = {
                "name": outcome["name"],
                "status": outcome["status"],
                "category": outcome["category"],
                "evidencePath": outcome["evidencePath"],
                "tests": outcome["tests"],
                "actual": outcome["actual"],
                "message": outcome["message"],
            }
            if "referenceActual" in outcome:
                item["referenceActual"] = outcome["referenceActual"]
            if outcome.get("failures"):
                item["failures"] = outcome["failures"]
            compact_outcomes.append(item)
        return redact_sensitive_value(
            {
                "status": status,
                "message": "；".join(errors)[:4000],
                "progress": {"completed": completed, "total": len(targets)},
                "finishedAt": finished_at,
                "data": partial_data,
                "moduleOutcomes": compact_outcomes,
            },
            extra_secrets=extra_secrets,
        )

    main = _coverage_payload(changed_totals)
    aggregate = {
        **main,
        "testsTotal": total_tests,
        "testsPassed": total_passed,
        "testsFailed": total_failed,
        "duration": _duration_text(total_seconds),
    }
    return redact_sensitive_value(
        {
            "status": "COMPLETED",
            "message": "",
            "progress": {"completed": len(targets), "total": len(targets)},
            "finishedAt": finished_at,
            "data": {
                "finishedAt": finished_at,
                "aggregate": aggregate,
                "modules": modules,
            },
        },
        extra_secrets=extra_secrets,
    )

