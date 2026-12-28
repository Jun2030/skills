#!/usr/bin/env python3
"""Redact and publish size-capped evidence produced by v6 executions."""

from __future__ import annotations

import codecs
import hashlib
import json
import os
import re
import shutil
import stat
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from review_common import resolve_profile_config_path


TEXT_SAMPLE_BYTES = 64 * 1024
TEXT_READ_CHUNK_BYTES = 1024 * 1024
STREAM_HOLD_CHARS = 8192
STREAM_HARD_BUFFER_CHARS = 4 * 1024 * 1024
REDACTION_OVERLAP_BYTES = 8192
TRUNCATION_MARKER = (
    "\n\n...[内容过大，发布包仅保留首尾片段；完整脱敏前原文请查看本地 run 证据]...\n\n"
)

TEXT_SUFFIXES = frozenset(
    {
        ".csv",
        ".html",
        ".json",
        ".jsonl",
        ".log",
        ".md",
        ".txt",
        ".xml",
        ".yaml",
        ".yml",
    }
)
BINARY_SUFFIXES = frozenset(
    {
        ".avi",
        ".bmp",
        ".docx",
        ".gif",
        ".gz",
        ".ico",
        ".jpeg",
        ".jpg",
        ".mov",
        ".mp3",
        ".mp4",
        ".pdf",
        ".png",
        ".tar",
        ".wav",
        ".webm",
        ".webp",
        ".woff",
        ".woff2",
        ".xlsx",
        ".zip",
    }
)
ASSIGNMENT_KEY_TOKEN = (
    r"(?:[A-Za-z0-9_.-]*?(?:"
    r"password|passwd|pwd|secret|token|cookie|authorization|"
    r"api[_-]?key|access[_-]?key|secret[_-]?key|private[_-]?key))"
)
QUOTED_KEY_TOKEN = ASSIGNMENT_KEY_TOKEN
SECRET_KEY_RE = re.compile(QUOTED_KEY_TOKEN, re.IGNORECASE)
QUOTED_ASSIGN_PATTERNS = (
    re.compile(
        rf"""(?ix)
        (?P<kq>["']?)
        (?P<key>{QUOTED_KEY_TOKEN})
        (?P=kq)
        (?P<sep>\s*[:=]\s*)
        (?P<q>")
        (?P<value>(?:\\.|[^"\\\r\n])*)
        (?P=q)
        """
    ),
    re.compile(
        rf"""(?ix)
        (?P<kq>["']?)
        (?P<key>{QUOTED_KEY_TOKEN})
        (?P=kq)
        (?P<sep>\s*[:=]\s*)
        (?P<q>')
        (?P<value>(?:\\.|[^'\\\r\n])*)
        (?P=q)
        """
    ),
)
BARE_ASSIGN_RE = re.compile(
    rf"""(?ix)
    (?P<kq>["']?)
    (?P<key>{ASSIGNMENT_KEY_TOKEN})
    (?P=kq)
    (?P<sep>\s*[:=]\s*)
    (?P<q>["']?)
    (?P<value>[^\s"',;}}{{]{{4,}})
    (?P=q)
    """
)
WINDOWS_QUOTED_PATH_PATTERNS = (
    re.compile(
        r"""(?i)(?P<q>")(?P<path>[A-Z]:[\\/][^"\r\n]*)(?P=q)"""
    ),
    re.compile(
        r"""(?i)(?P<q>')(?P<path>[A-Z]:[\\/][^'\r\n]*)(?P=q)"""
    ),
)
WINDOWS_ABSOLUTE_PATH_RE = re.compile(
    r"""(?i)(?<![A-Za-z0-9_])[A-Z]:[\\/]+(?:[^\\/\s"'<>|?*\r\n]+[\\/]+)*[^\\/\s"'<>|?*\r\n]*"""
)
POSIX_QUOTED_PATH_PATTERNS = (
    re.compile(
        r"""(?P<q>")(?P<path>/(?:Users|home|tmp|var|private|mnt|Volumes|opt|root|etc|usr|srv|workspace|workspaces)(?:/[^"\r\n]+)+)(?P=q)"""
    ),
    re.compile(
        r"""(?P<q>')(?P<path>/(?:Users|home|tmp|var|private|mnt|Volumes|opt|root|etc|usr|srv|workspace|workspaces)(?:/[^'\r\n]+)+)(?P=q)"""
    ),
)
POSIX_ABSOLUTE_PATH_RE = re.compile(
    r"""(?<![A-Za-z0-9_./\\~-])/(?:Users|home|tmp|var|private|mnt|Volumes|opt|root|etc|usr|srv|workspace|workspaces)(?:/[^\s"'<>|?*\r\n]+)+"""
)
REMAINING_SECRET_TEXT_PATTERNS = (
    (
        re.compile(
            r"(?i)\b(authorization)\s*[:=]\s*"
            r"(?:(?:bearer|basic|token)\s+)?[^\s\"',;}{]+"
        ),
        r"\1: [REDACTED]",
    ),
    (
        re.compile(r"(?i)\b(cookie)\s*[:=]\s*[^\r\n]+"),
        r"\1: [REDACTED]",
    ),
    (
        re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}"),
        r"\1 [REDACTED]",
    ),
    (
        re.compile(
            r"(?i)\b(mysql|postgresql|postgres|mongodb|redis|amqp)://"
            r"[^/\s\"']+(?:/[^\s\"']*)?"
        ),
        r"\1://[REDACTED]",
    ),
    (
        re.compile(r"(?i)\b(jdbc:[a-z0-9+.-]+://)[^\s\"']+"),
        r"\1[REDACTED]",
    ),
    (
        re.compile(r"(?i)\bfile:///[^\s\"'<>]+"),
        "file:///[LOCAL_PATH]",
    ),
    *(
        (pattern, r"\g<q>[LOCAL_PATH]\g<q>")
        for pattern in WINDOWS_QUOTED_PATH_PATTERNS
    ),
    (WINDOWS_ABSOLUTE_PATH_RE, "[LOCAL_PATH]"),
    *(
        (pattern, r"\g<q>[LOCAL_PATH]\g<q>")
        for pattern in POSIX_QUOTED_PATH_PATTERNS
    ),
    (POSIX_ABSOLUTE_PATH_RE, "[LOCAL_PATH]"),
    (
        re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
        "[REDACTED_PHONE]",
    ),
)
REDACTION_SPAN_PATTERNS = (
    tuple(pattern for pattern, _ in REMAINING_SECRET_TEXT_PATTERNS)
    + QUOTED_ASSIGN_PATTERNS
    + (BARE_ASSIGN_RE,)
)


def _redact_assignment(match: re.Match[str]) -> str:
    value = match.group("value")
    if not value or value == "[REDACTED]":
        return match.group(0)
    key_quote = match.group("kq") or ""
    value_quote = match.group("q") or ""
    return (
        f"{key_quote}{match.group('key')}{key_quote}"
        f"{match.group('sep')}{value_quote}[REDACTED]{value_quote}"
    )


def redact_sensitive_text(
    text: str,
    *,
    extra_secrets: Sequence[str] = (),
) -> str:
    """Remove common credentials, connection strings and phone numbers."""

    result = str(text)
    for secret in sorted(
        {str(value) for value in extra_secrets if value and len(str(value)) >= 4},
        key=len,
        reverse=True,
    ):
        result = result.replace(secret, "[REDACTED]")
    for pattern, replacement in REMAINING_SECRET_TEXT_PATTERNS:
        result = pattern.sub(replacement, result)
    for pattern in QUOTED_ASSIGN_PATTERNS:
        result = pattern.sub(_redact_assignment, result)
    result = BARE_ASSIGN_RE.sub(_redact_assignment, result)
    return result


def _is_sensitive_key(key: Any) -> bool:
    normalized = str(key).strip().lower()
    if not normalized:
        return False
    return bool(
        SECRET_KEY_RE.search(normalized)
        or normalized.endswith(("_phone", "_mobile", "_telephone"))
        or normalized in {"tel", "phone", "mobile", "telephone", "mobile_no", "phone_number"}
    )


def _redact_sensitive_field(value: Any, *, extra_secrets: Sequence[str]) -> Any:
    if isinstance(value, str):
        if not value:
            return value
        return "[REDACTED]"
    if isinstance(value, list):
        return [
            _redact_sensitive_field(item, extra_secrets=extra_secrets)
            for item in value
        ]
    if isinstance(value, dict):
        return {
            str(key): _redact_sensitive_field(item, extra_secrets=extra_secrets)
            for key, item in value.items()
        }
    return redact_sensitive_value(value, extra_secrets=extra_secrets)


def redact_sensitive_value(
    value: Any,
    *,
    extra_secrets: Sequence[str] = (),
) -> Any:
    if isinstance(value, str):
        return redact_sensitive_text(value, extra_secrets=extra_secrets)
    if isinstance(value, list):
        return [
            redact_sensitive_value(item, extra_secrets=extra_secrets)
            for item in value
        ]
    if isinstance(value, dict):
        return {
            str(key): (
                _redact_sensitive_field(item, extra_secrets=extra_secrets)
                if _is_sensitive_key(key)
                else redact_sensitive_value(item, extra_secrets=extra_secrets)
            )
            for key, item in value.items()
        }
    return value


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
    if os.name == "nt":
        try:
            info = os.lstat(path)
        except OSError:
            return False
        attributes = getattr(info, "st_file_attributes", 0)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if attributes & reparse_flag:
            return True
    return False


def _strip_leading_bom(text: str) -> str:
    return text[1:] if text.startswith("\ufeff") else text


def _looks_like_text(text: str) -> bool:
    if not text:
        return True
    bad = 0
    for char in text:
        codepoint = ord(char)
        if char in "\t\r\n":
            continue
        if codepoint < 32 or codepoint == 127:
            bad += 1
    return bad <= max(1, len(text) // 100)


def _decode_sample(sample: bytes, codec: str) -> str | None:
    try:
        decoder = codecs.getincrementaldecoder(codec)(errors="strict")
        text = decoder.decode(sample, final=False)
    except (LookupError, UnicodeDecodeError):
        return None
    text = _strip_leading_bom(text)
    return text if _looks_like_text(text) else None


def _detect_text_format_from_sample(
    sample: bytes,
    suffix: str,
) -> tuple[str, int] | None:
    if suffix in BINARY_SUFFIXES:
        return None
    if sample.startswith(b"\xef\xbb\xbf"):
        if _decode_sample(sample[3:], "utf-8") is not None:
            return ("utf-8", 1)
    if sample.startswith(b"\xff\xfe\x00\x00"):
        if _decode_sample(sample[4:], "utf-32-le") is not None:
            return ("utf-32-le", 4)
    if sample.startswith(b"\x00\x00\xfe\xff"):
        if _decode_sample(sample[4:], "utf-32-be") is not None:
            return ("utf-32-be", 4)
    if sample.startswith(b"\xff\xfe"):
        if _decode_sample(sample[2:], "utf-16-le") is not None:
            return ("utf-16-le", 2)
    if sample.startswith(b"\xfe\xff"):
        if _decode_sample(sample[2:], "utf-16-be") is not None:
            return ("utf-16-be", 2)

    zero_count = sample.count(0)
    if zero_count:
        le_utf32 = sample[2::4]
        be_utf32 = sample[0::4]
        if len(le_utf32) >= 2:
            le_ratio = (
                le_utf32.count(0) + sample[3::4].count(0)
            ) / (2 * len(le_utf32))
            if le_ratio >= 0.75 and _decode_sample(sample, "utf-32-le") is not None:
                return ("utf-32-le", 4)
        if len(be_utf32) >= 2:
            be_ratio = (
                be_utf32.count(0) + sample[1::4].count(0)
            ) / (2 * len(be_utf32))
            if be_ratio >= 0.75 and _decode_sample(sample, "utf-32-be") is not None:
                return ("utf-32-be", 4)
        odd_zeros = sample[1::2].count(0)
        even_zeros = sample[0::2].count(0)
        zero_slots = max(1, len(sample) // 2)
        if (
            odd_zeros >= max(2, zero_slots // 10)
            and odd_zeros > even_zeros * 2
            and _decode_sample(sample, "utf-16-le") is not None
        ):
            return ("utf-16-le", 2)
        if (
            even_zeros >= max(2, zero_slots // 10)
            and even_zeros > odd_zeros * 2
            and _decode_sample(sample, "utf-16-be") is not None
        ):
            return ("utf-16-be", 2)

    if _decode_sample(sample, "utf-8") is not None:
        return ("utf-8", 1)
    if suffix in TEXT_SUFFIXES:
        if len(sample) >= 4 and len(sample) % 2 == 0:
            for codec in ("utf-16-le", "utf-16-be"):
                if _decode_sample(sample, codec) is not None:
                    return (codec, 2)
        return ("utf-8", 1)
    return None


def _detect_text_format(path: Path) -> tuple[str, int] | None:
    suffix = path.suffix.lower()
    if suffix in BINARY_SUFFIXES:
        return None
    try:
        with path.open("rb") as handle:
            sample = handle.read(TEXT_SAMPLE_BYTES)
    except OSError:
        return None
    return _detect_text_format_from_sample(sample, suffix)


def _decode_file_bytes(raw: bytes, codec: str) -> str:
    return _strip_leading_bom(raw.decode(codec, errors="replace"))


def _utf8_prefix(encoded: bytes, max_bytes: int) -> bytes:
    if max_bytes <= 0:
        return b""
    if len(encoded) <= max_bytes:
        return encoded
    return encoded[:max_bytes].decode("utf-8", errors="ignore").encode("utf-8")


def _utf8_suffix(encoded: bytes, max_bytes: int) -> bytes:
    if max_bytes <= 0:
        return b""
    if len(encoded) <= max_bytes:
        return encoded
    return encoded[-max_bytes:].decode("utf-8", errors="ignore").encode("utf-8")


def _truncate_utf8_bytes(encoded: bytes, max_bytes: int) -> tuple[bytes, bool]:
    if len(encoded) <= max_bytes:
        return encoded, False
    marker_bytes = TRUNCATION_MARKER.encode("utf-8")
    if max_bytes <= len(marker_bytes):
        return marker_bytes[:max_bytes], True
    remaining = max_bytes - len(marker_bytes)
    head_size = remaining // 2
    tail_size = remaining - head_size
    head = _utf8_prefix(encoded, head_size)
    tail = _utf8_suffix(encoded, tail_size)
    return head + marker_bytes + tail, True


def _render_text_file(
    source: Path,
    *,
    text_format: tuple[str, int],
    source_size: int,
    max_bytes: int,
    extra_secrets: Sequence[str],
) -> tuple[bytes, bool]:
    codec, width = text_format
    marker_bytes = TRUNCATION_MARKER.encode("utf-8")
    if max_bytes <= len(marker_bytes):
        return marker_bytes[:max_bytes], True
    remaining = max(0, max_bytes - len(marker_bytes))
    head_target = remaining // 2
    tail_target = remaining - head_target
    head_budget = max(head_target + REDACTION_OVERLAP_BYTES, 1024) * width
    tail_budget = max(tail_target + REDACTION_OVERLAP_BYTES, 1024) * width

    with source.open("rb") as handle:
        if source_size <= head_budget + tail_budget:
            raw = handle.read(head_budget + tail_budget)
            text = _decode_file_bytes(raw, codec)
            redacted = redact_sensitive_text(text, extra_secrets=extra_secrets)
            return _truncate_utf8_bytes(redacted.encode("utf-8"), max_bytes)

        raw_head = handle.read(min(source_size, head_budget))
        offset = max(0, source_size - tail_budget)
        if width > 1:
            offset -= offset % width
        handle.seek(offset)
        raw_tail = handle.read(min(source_size - offset, tail_budget))

    head_text = _decode_file_bytes(raw_head, codec)
    tail_text = _decode_file_bytes(raw_tail, codec)
    head_redacted = redact_sensitive_text(
        head_text,
        extra_secrets=extra_secrets,
    )
    tail_redacted = redact_sensitive_text(
        tail_text,
        extra_secrets=extra_secrets,
    )
    head = _utf8_prefix(head_redacted.encode("utf-8"), head_target)
    tail = _utf8_suffix(tail_redacted.encode("utf-8"), tail_target)
    return head + marker_bytes + tail, True


def _separator_adjacent(text: str, cut: int) -> bool:
    index = cut - 1
    while index >= 0 and text[index] in " \t\r\n":
        index -= 1
    if index >= 0 and text[index] in ":=":
        return True
    index = cut
    limit = len(text)
    while index < limit and text[index] in " \t":
        index += 1
    return index < limit and text[index] in ":="


def _find_safe_stream_cut(text: str, limit: int) -> int:
    if limit <= 0:
        return 0
    quote = ""
    escaped = False
    last_safe = 0
    for index in range(limit):
        char = text[index]
        if char in "\r\n":
            quote = ""
            escaped = False
            if not _separator_adjacent(text, index + 1):
                last_safe = index + 1
            continue
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = ""
            continue
        if char in "\"'":
            quote = char
        elif char.isspace() or char in ",;{}[]":
            if not _separator_adjacent(text, index + 1):
                last_safe = index + 1
    if last_safe:
        return last_safe
    if not quote and limit > 0:
        previous = text[limit - 1]
        if (
            (previous.isspace() or previous in ",;{}[]")
            and not _separator_adjacent(text, limit)
        ):
            return limit
    for index in range(limit - 1, -1, -1):
        if text[index].isspace() and not _separator_adjacent(text, index + 1):
            return index + 1
    return 0


def _adjust_cut_for_redaction_spans(text: str, cut: int) -> int:
    lookahead = max(STREAM_HOLD_CHARS, 8192)
    while cut > 0:
        window = text[: min(len(text), cut + lookahead)]
        adjusted = cut
        for pattern in REDACTION_SPAN_PATTERNS:
            for match in pattern.finditer(window):
                start, end = match.span()
                if start >= adjusted:
                    break
                if end > adjusted:
                    adjusted = start
        if adjusted == cut:
            return cut
        cut = adjusted
    return 0


def _adjust_cut_for_exact_secrets(
    text: str,
    cut: int,
    extra_secrets: Sequence[str],
) -> int:
    secrets = sorted(
        {str(value) for value in extra_secrets if value and len(str(value)) >= 4},
        key=len,
        reverse=True,
    )
    changed = True
    while changed and cut > 0:
        changed = False
        for secret in secrets:
            max_prefix = min(len(secret) - 1, cut)
            for prefix_len in range(max_prefix, 0, -1):
                if text.endswith(secret[:prefix_len], 0, cut):
                    cut -= prefix_len
                    changed = True
                    break
            if cut <= 0:
                return 0
    return cut


def _stream_redact_text_to(
    source: Path,
    destination: Path,
    *,
    text_format: tuple[str, int],
    extra_secrets: Sequence[str],
) -> None:
    codec, _ = text_format
    decoder = codecs.getincrementaldecoder(codec)(errors="replace")
    buffer = ""
    at_start = True
    with source.open("rb") as reader, destination.open(
        "w",
        encoding="utf-8",
        newline="",
    ) as writer:
        while True:
            raw = reader.read(TEXT_READ_CHUNK_BYTES)
            if not raw:
                break
            text = decoder.decode(raw, final=False)
            if at_start and text:
                text = _strip_leading_bom(text)
                at_start = False
            buffer += text
            while len(buffer) > STREAM_HOLD_CHARS * 2:
                limit = len(buffer) - STREAM_HOLD_CHARS
                cut = _find_safe_stream_cut(buffer, limit)
                if cut <= 0:
                    if len(buffer) < STREAM_HARD_BUFFER_CHARS:
                        break
                    cut = limit
                while cut > 0:
                    adjusted = _adjust_cut_for_redaction_spans(buffer, cut)
                    adjusted = _adjust_cut_for_exact_secrets(
                        buffer,
                        adjusted,
                        extra_secrets,
                    )
                    if adjusted == cut:
                        break
                    cut = adjusted
                if cut <= 0:
                    if len(buffer) < STREAM_HARD_BUFFER_CHARS:
                        break
                    writer.write(
                        redact_sensitive_text(
                            buffer,
                            extra_secrets=extra_secrets,
                        )
                    )
                    buffer = ""
                    break
                writer.write(
                    redact_sensitive_text(
                        buffer[:cut],
                        extra_secrets=extra_secrets,
                    )
                )
                buffer = buffer[cut:]
        tail = decoder.decode(b"", final=True)
        if at_start and tail:
            tail = _strip_leading_bom(tail)
        buffer += tail
        if buffer:
            writer.write(
                redact_sensitive_text(
                    buffer,
                    extra_secrets=extra_secrets,
                )
            )


def sanitize_file_to(
    source: Path,
    destination: Path,
    *,
    extra_secrets: Sequence[str] = (),
) -> None:
    if _is_link_like(destination):
        raise ValueError(f"evidence destination is a link: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    text_format = _detect_text_format(source)
    if text_format is not None:
        _stream_redact_text_to(
            source,
            destination,
            text_format=text_format,
            extra_secrets=extra_secrets,
        )
    else:
        shutil.copyfile(source, destination)


def _collect_mapping_secrets(value: Any, output: set[str]) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized = str(key).lower()
            if isinstance(item, str) and len(item) >= 4:
                if SECRET_KEY_RE.search(normalized) or normalized.endswith("phone"):
                    output.add(item)
            _collect_mapping_secrets(item, output)
    elif isinstance(value, list):
        for item in value:
            _collect_mapping_secrets(item, output)


def collect_configured_secrets(
    *,
    sekeuitest_snapshot: Path | None = None,
    test_db_path: Path | None = None,
    profile: str = "v1_test",
    tc_credentials_path: Path | None = None,
) -> tuple[str, ...]:
    """Load candidate secret values in memory for exact-match redaction."""

    secrets: set[str] = set()
    if test_db_path and test_db_path.is_file():
        try:
            payload = json.loads(test_db_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = None
        _collect_mapping_secrets(payload, secrets)
    if sekeuitest_snapshot:
        try:
            config_path = resolve_profile_config_path(sekeuitest_snapshot, profile)
        except ValueError:
            config_path = None
        if config_path is not None and config_path.is_file():
            try:
                import yaml  # type: ignore

                payload = yaml.safe_load(config_path.read_text(encoding="utf-8"))
            except Exception:
                payload = None
            _collect_mapping_secrets(payload, secrets)
    if tc_credentials_path and Path(tc_credentials_path).is_file():
        try:
            payload = json.loads(
                Path(tc_credentials_path).read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            payload = None
        _collect_mapping_secrets(payload, secrets)
        if isinstance(payload, Mapping) and isinstance(payload.get("user"), Mapping):
            for key, item in payload["user"].items():
                norm = str(key).lower()
                if isinstance(item, str) and len(item) >= 4 and (
                    "phone" in norm or "user_" in norm or norm in ("password", "passwd", "pwd")
                ):
                    secrets.add(item)
    return tuple(sorted(secrets, key=len, reverse=True))


def _is_probably_text(path: Path) -> bool:
    return _detect_text_format(path) is not None


def _truncate_text(text: str, max_bytes: int) -> tuple[str, bool]:
    output, truncated = _truncate_utf8_bytes(text.encode("utf-8"), max_bytes)
    return output.decode("utf-8", errors="replace"), truncated


def _evidence_settings(config: Mapping[str, Any]) -> dict[str, int]:
    publish = config.get("publish") if isinstance(config.get("publish"), Mapping) else {}
    raw = publish.get("evidence") if isinstance(publish.get("evidence"), Mapping) else {}
    return {
        "max_file_bytes": max(1024, int(raw.get("maxFileBytes") or 5 * 1024 * 1024)),
        "max_total_bytes": max(1024, int(raw.get("maxTotalBytes") or 30 * 1024 * 1024)),
    }


def _safe_source_files(root: Path) -> list[tuple[Path, Path]]:
    if not root.is_dir() or _is_link_like(root):
        return []
    resolved_root = root.resolve()
    collected: list[tuple[Path, Path]] = []
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    path = Path(entry.path)
                    if _is_link_like(path):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(path)
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        resolved = path.resolve(strict=True)
                    except OSError:
                        continue
                    if resolved != resolved_root and resolved_root not in resolved.parents:
                        continue
                    collected.append((path, path.relative_to(root)))
        except OSError:
            continue
    return sorted(
        collected,
        key=lambda item: item[1].as_posix(),
    )


def _relative_files(root: Path) -> list[Path]:
    return [path for path, _ in _safe_source_files(root)]


def _assert_safe_destination_root(root: Path) -> None:
    if not str(root) or str(root) in {".", ""}:
        raise ValueError("evidence destination root is empty")
    if _is_link_like(root):
        raise ValueError(f"evidence destination root is a link: {root}")
    resolved = root.resolve()
    if resolved == Path(resolved.anchor) or resolved == Path.cwd().resolve():
        raise ValueError(f"evidence destination root is unsafe: {root}")


def _safe_target(root: Path, relative: Path) -> Path:
    relative_path = Path(relative)
    if relative_path.is_absolute() or ".." in relative_path.parts:
        raise ValueError(f"evidence path escapes destination: {relative}")
    if _is_link_like(root):
        raise ValueError(f"evidence destination root is a link: {root}")
    resolved_root = root.resolve()
    current = resolved_root
    for part in relative_path.parts:
        current = current / part
        if current.exists() and _is_link_like(current):
            raise ValueError(f"evidence target contains a link: {relative}")
    target = (resolved_root / relative_path).resolve()
    if target != resolved_root and resolved_root not in target.parents:
        raise ValueError(f"evidence path escapes destination: {relative}")
    return target


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(TEXT_READ_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def prepare_evidence_tree(
    *,
    run_dir: Path,
    destination_root: Path,
    config: Mapping[str, Any],
    extra_secrets: Sequence[str] = (),
) -> dict[str, Any]:
    """Copy evidence with redaction and deterministic byte caps.

    ``destination_root`` corresponds to ``<report-bucket>/.data/evidence``.
    Oversized text is truncated at the boundaries and oversized binaries are
    omitted. Every omission/truncation is recorded in ``evidence-index.json``.
    """

    source_root = run_dir / "evidence"
    _assert_safe_destination_root(destination_root)
    if destination_root.exists():
        if not destination_root.is_dir():
            raise ValueError(f"evidence destination root is not a directory: {destination_root}")
        shutil.rmtree(destination_root)
    destination_root.mkdir(parents=True, exist_ok=True)
    if _is_link_like(destination_root):
        raise ValueError(f"evidence destination root is a link: {destination_root}")
    settings = _evidence_settings(config)
    max_file_bytes = settings["max_file_bytes"]
    max_total_bytes = settings["max_total_bytes"]
    included: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    total_bytes = 0

    for source, relative in _safe_source_files(source_root):
        target = _safe_target(destination_root, relative)
        try:
            original_size = source.stat().st_size
        except OSError:
            continue
        text_format = _detect_text_format(source)
        if text_format is None and original_size > max_file_bytes:
            skipped.append(
                {
                    "path": relative.as_posix(),
                    "reason": "file_too_large",
                    "sourceBytes": original_size,
                }
            )
            continue
        if text_format is not None:
            try:
                output_bytes, truncated = _render_text_file(
                    source,
                    text_format=text_format,
                    source_size=original_size,
                    max_bytes=max_file_bytes,
                    extra_secrets=extra_secrets,
                )
            except OSError:
                continue
            if total_bytes + len(output_bytes) > max_total_bytes:
                skipped.append(
                    {
                        "path": relative.as_posix(),
                        "reason": "total_size_limit",
                        "sourceBytes": original_size,
                    }
                )
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target = _safe_target(destination_root, relative)
            target.write_bytes(output_bytes)
            entry = {
                "path": relative.as_posix(),
                "bytes": len(output_bytes),
                "sha256": hashlib.sha256(output_bytes).hexdigest(),
                "redacted": True,
                "truncated": truncated,
            }
        else:
            if total_bytes + original_size > max_total_bytes:
                skipped.append(
                    {
                        "path": relative.as_posix(),
                        "reason": "total_size_limit",
                        "sourceBytes": original_size,
                    }
                )
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target = _safe_target(destination_root, relative)
            shutil.copyfile(source, target)
            output_size = target.stat().st_size
            entry = {
                "path": relative.as_posix(),
                "bytes": output_size,
                "sha256": _sha256_file(target),
                "redacted": False,
                "truncated": False,
            }
        total_bytes += entry["bytes"]
        included.append(entry)

    index = {
        "schemaVersion": "6.0",
        "policy": "redact-and-size-cap",
        "limits": settings,
        "includedCount": len(included),
        "skippedCount": len(skipped),
        "publishedBytes": total_bytes,
        "included": included,
        "skipped": skipped,
    }
    index_target = _safe_target(destination_root, Path("evidence-index.json"))
    index_target.parent.mkdir(parents=True, exist_ok=True)
    index_target = _safe_target(destination_root, Path("evidence-index.json"))
    index_target.write_text(
        json.dumps(index, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return {
        **{key: index[key] for key in ("schemaVersion", "policy", "limits")},
        "includedCount": len(included),
        "skippedCount": len(skipped),
        "publishedBytes": total_bytes,
        "skipped": skipped,
        "files": [entry["path"] for entry in included],
    }


def iter_text_evidence(root: Path) -> Iterable[Path]:
    for path in _relative_files(root):
        if path.name == "evidence-index.json" or _is_probably_text(path):
            yield path


LIGHTWEIGHT_LOG_SUMMARY_BYTES = 2048
LIGHTWEIGHT_TOTAL_MAX_BYTES = 2 * 1024 * 1024
_COMMAND_SUMMARY_KEYS = (
    "target",
    "repository",
    "module",
    "command",
    "exitCode",
    "timedOut",
    "elapsedSeconds",
    "dependencyResolution",
    "coverageStrategy",
    "junitParseError",
)


def _read_json_object_for_summary(
    path: Path,
    *,
    extra_secrets: Sequence[str],
) -> dict[str, Any] | None:
    if not path.is_file() or _is_link_like(path):
        return None
    try:
        if path.stat().st_size > LIGHTWEIGHT_TOTAL_MAX_BYTES:
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(value, dict):
        return None
    return redact_sensitive_value(value, extra_secrets=extra_secrets)


def _log_digest_for_summary(
    path: Path,
    *,
    extra_secrets: Sequence[str],
    max_bytes: int = LIGHTWEIGHT_LOG_SUMMARY_BYTES,
) -> str:
    if not path.is_file() or _is_link_like(path):
        return ""
    text_format = _detect_text_format(path)
    if text_format is None:
        return ""
    try:
        source_size = path.stat().st_size
        rendered, _ = _render_text_file(
            path,
            text_format=text_format,
            source_size=source_size,
            max_bytes=max_bytes,
            extra_secrets=extra_secrets,
        )
    except OSError:
        return ""
    return rendered.decode("utf-8", errors="replace")


def _summarize_ut_evidence(
    ut_root: Path,
    *,
    extra_secrets: Sequence[str],
) -> dict[str, Any]:
    modules: list[dict[str, Any]] = []
    if not ut_root.is_dir() or _is_link_like(ut_root):
        return {"moduleCount": 0, "modules": modules}
    for entry in sorted(ut_root.iterdir(), key=lambda item: item.name):
        if (
            not entry.is_dir()
            or _is_link_like(entry)
            or entry.name.startswith(".")
        ):
            continue
        item: dict[str, Any] = {"module": entry.name}
        summary = _read_json_object_for_summary(
            entry / "summary.json",
            extra_secrets=extra_secrets,
        )
        if summary is not None:
            item["summary"] = summary
        command = _read_json_object_for_summary(
            entry / "command.json",
            extra_secrets=extra_secrets,
        )
        if command is not None:
            item["command"] = {
                key: command[key]
                for key in _COMMAND_SUMMARY_KEYS
                if key in command
            }
        reference = _read_json_object_for_summary(
            entry / "reference" / "summary.json",
            extra_secrets=extra_secrets,
        )
        if reference is not None:
            item["referenceSummary"] = reference
        log_digest = _log_digest_for_summary(
            entry / "run.log",
            extra_secrets=extra_secrets,
        )
        if log_digest:
            item["runLogDigest"] = log_digest
        modules.append(item)
    return {"moduleCount": len(modules), "modules": modules}


def _summarize_tc_evidence(
    tc_root: Path,
    *,
    extra_secrets: Sequence[str],
) -> dict[str, Any] | None:
    if not tc_root.is_dir() or _is_link_like(tc_root):
        return None
    cases: list[dict[str, Any]] = []
    for doc_dir in sorted(tc_root.iterdir(), key=lambda item: item.name):
        if (
            not doc_dir.is_dir()
            or _is_link_like(doc_dir)
            or doc_dir.name.startswith(".")
        ):
            continue
        for case_dir in sorted(doc_dir.iterdir(), key=lambda item: item.name):
            if not case_dir.is_dir() or _is_link_like(case_dir):
                continue
            screenshots = [
                path
                for path in case_dir.rglob("*")
                if path.is_file() and path.parent.name == "screenshots"
            ]
            api_entries = _read_log_entries_quiet(case_dir / "api.log")
            item: dict[str, Any] = {
                "case": f"{doc_dir.name}/{case_dir.name}",
                "screenshots": len(screenshots),
                "hasBrowserLog": (case_dir / "browser.log").is_file(),
                "apiEntries": len(api_entries),
                "dbLog": (case_dir / "db.log").is_file(),
            }
            assertion_count = sum(
                1 for entry in api_entries if entry.get("stage") == "assertion"
            )
            item["apiAssertions"] = assertion_count
            cases.append(item)
    result: dict[str, Any] = {
        "caseCount": len(cases),
        "cases": cases,
    }
    cleanup_digest = _log_digest_for_summary(
        tc_root / "cleanup-warnings.log",
        extra_secrets=extra_secrets,
    )
    if cleanup_digest:
        result["cleanupWarningsDigest"] = cleanup_digest
    return result


def _read_log_entries_quiet(path: Path) -> list[dict[str, Any]]:
    if not path.is_file() or _is_link_like(path):
        return []
    entries: list[dict[str, Any]] = []
    try:
        if path.stat().st_size > 8 * 1024 * 1024:
            return entries
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    value = json.loads(stripped)
                except json.JSONDecodeError:
                    continue
                if isinstance(value, dict):
                    entries.append(value)
    except OSError:
        return []
    return entries


def build_lightweight_evidence_summary(
    *,
    run_dir: Path,
    run_id: str,
    extra_secrets: Sequence[str] = (),
) -> dict[str, Any]:
    """Build a small JSON-only evidence summary for publishing.

    Raw XML, coverage JSON, `.staging`, screenshots, and full logs stay in the
    local run directory and are never copied into the report repository.
    """

    evidence_root = run_dir / "evidence"
    ut_summary = _summarize_ut_evidence(
        evidence_root / "ut" / run_id,
        extra_secrets=extra_secrets,
    )
    tc_summary = _summarize_tc_evidence(
        evidence_root / "tc" / run_id,
        extra_secrets=extra_secrets,
    )
    payload: dict[str, Any] = {
        "schemaVersion": "6.0",
        "kind": "lightweight-evidence-summary",
        "runId": run_id,
        "policy": "summary-json-only",
        "omitted": [
            "junit-and-coverage-xml",
            "coverage-json",
            ".staging",
            "screenshots",
            "full-logs",
        ],
        "ut": ut_summary,
    }
    if tc_summary is not None:
        payload["tc"] = tc_summary

    while (
        len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        > LIGHTWEIGHT_TOTAL_MAX_BYTES
    ):
        shrunk = False
        for module in payload.get("ut", {}).get("modules") or []:
            digest = module.get("runLogDigest")
            if isinstance(digest, str) and len(digest) > 200:
                module["runLogDigest"] = digest[: len(digest) // 2]
                shrunk = True
        if not shrunk:
            break
    payload = redact_sensitive_value(payload, extra_secrets=extra_secrets)
    return payload
