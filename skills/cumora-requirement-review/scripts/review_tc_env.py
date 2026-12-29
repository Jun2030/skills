#!/usr/bin/env python3
"""Test-environment loading, secret redaction and read-only helpers for v6 TC."""

from __future__ import annotations

import json
import os
import re
import shutil
import ssl
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from review_common import resolve_profile_config_path


FORBIDDEN_SQL = re.compile(
    r"\b(?:INSERT|UPDATE|DELETE|REPLACE|ALTER|DROP|CREATE|TRUNCATE|GRANT|"
    r"REVOKE|CALL|EXECUTE|LOCK|UNLOCK|SLEEP|BENCHMARK|LOAD_FILE|OUTFILE|"
    r"DUMPFILE|HANDLER|DO|SET|USE)\b",
    re.IGNORECASE,
)
FORBIDDEN_SQL_FRAGMENTS = (
    "for update",
    "for share",
    "into outfile",
    "into dumpfile",
    "information_schema",
    "mysql.",
    "performance_schema",
    "sys.",
)
SAFE_TEST_HOST_SUFFIXES = (".test", ".localhost")
NAMED_TEST_HOST_SUFFIXES = (".irecircle.com", ".example", ".example.com")
DEFAULT_API_PATH_PREFIX = ""
CONFIG_SECRET_KEY_RE = re.compile(
    r"(?i)(?:^|[_-])(?:password|passwd|pwd|secret|token|"
    r"api[_-]?key|cookie|authorization|phone|mobile|telephone)(?:$|[_-])"
)


class TcEnvironmentError(RuntimeError):
    pass


@dataclass
class TcEnvironment:
    profile: str
    web_origin: str
    app_origin: str
    company_name: str
    user_phone: str = field(repr=False)
    user_password: str = field(repr=False)
    test_db: dict[str, Any] = field(repr=False)
    account_alias: str = "user"
    home_page: str = ""
    api_base: str = ""
    api_path_prefix: str = DEFAULT_API_PATH_PREFIX
    additional_secrets: tuple[str, ...] = field(default=(), repr=False)
    environment_warnings: tuple[str, ...] = field(default=(), repr=False)
    transfer_task: dict[str, Any] = field(default_factory=dict, repr=False)

    def secret_values(
        self,
        *,
        extra_secrets: Sequence[str] = (),
    ) -> tuple[str, ...]:
        values = [
            self.user_phone,
            self.user_password,
            _credential_from_mapping(self.test_db),
            *self.additional_secrets,
            *extra_secrets,
        ]
        return tuple(
            sorted(
                {str(value) for value in values if value},
                key=len,
                reverse=True,
            )
        )

    def redact(self, text: str, *, extra_secrets: Sequence[str] = ()) -> str:
        result = str(text)
        for secret in self.secret_values(extra_secrets=extra_secrets):
            result = result.replace(secret, "[REDACTED]")
        return result

    def browser_credentials(self) -> dict[str, str]:
        return {
            "phone": self.user_phone,
            "password": self.user_password,
            "companyName": self.company_name,
        }

    def browser_origins(self) -> dict[str, str]:
        return {
            "web": self.web_origin,
            "app": self.app_origin,
            "companyName": self.company_name,
        }

    def login_url(self) -> str:
        return f"{self.web_origin}/login"

    def home_url(self) -> str:
        home = self.home_page.strip()
        if not home:
            return f"{self.web_origin}/"
        if not home.startswith("/"):
            home = "/" + home
        return f"{self.web_origin}{home}"

    @property
    def app_base_url(self) -> str:
        return self.app_origin

    def api_base_url(self) -> str:
        if self.api_base.strip():
            return _normalize_api_base(self.api_base, label="api_base")
        prefix = _normalize_api_path_prefix(self.api_path_prefix)
        if not prefix:
            return self.web_origin.rstrip("/") + "/api"
        return _normalize_api_base(
            self.web_origin.rstrip("/") + prefix,
            label="v1web.base_url + api.base_path",
        )


def _credential_from_mapping(value: Mapping[str, Any] | None) -> str:
    if not isinstance(value, Mapping):
        return ""
    for key in ("password", "passwd", "pwd", "secret"):
        candidate = value.get(key)
        if isinstance(candidate, str) and candidate:
            return candidate
    for key, candidate in value.items():
        normalized = str(key).lower()
        if (
            isinstance(candidate, str)
            and candidate
            and ("pass" in normalized or "pwd" in normalized)
        ):
            return candidate
    return ""


def _collect_config_secrets(payload: Any) -> tuple[str, ...]:
    found: set[str] = set()

    def visit(value: Any) -> None:
        if isinstance(value, Mapping):
            for key, item in value.items():
                normalized_key = re.sub(
                    r"([a-z0-9])([A-Z])",
                    r"\1_\2",
                    str(key),
                )
                if CONFIG_SECRET_KEY_RE.search(normalized_key):
                    if isinstance(item, str) and item.strip():
                        found.add(item.strip())
                    elif isinstance(item, int) and not isinstance(item, bool):
                        found.add(str(item))
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(payload)
    return tuple(sorted(found, key=len, reverse=True))


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise TcEnvironmentError(f"缺少测试环境配置: {path}")
    text = path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore

        payload = yaml.safe_load(text)
    except Exception as exc:
        raise TcEnvironmentError(f"无法解析测试环境配置: {path}") from exc
    if not isinstance(payload, dict):
        raise TcEnvironmentError(f"测试环境配置顶层必须是对象: {path}")
    return payload


def _is_safe_test_origin(origin: str) -> bool:
    raw = str(origin or "")
    if not raw or "?" in raw or "#" in raw or "\\" in raw:
        return False
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in raw):
        return False
    try:
        parsed = urllib.parse.urlsplit(raw)
        host = (parsed.hostname or "").lower()
        parsed.port
    except ValueError:
        return False
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not host:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.path not in {"", "/"}:
        return False
    is_loopback = host in {"localhost", "127.0.0.1", "::1"} or host.endswith(
        ".localhost"
    )
    if is_loopback:
        return True
    if scheme != "https":
        return False
    if host.endswith(".test"):
        return True
    first_label = host.split(".", 1)[0]
    is_named_test = (
        first_label in {"test", "apptest"}
        or first_label.startswith(("test-", "apptest-"))
    )
    return is_named_test and host.endswith(NAMED_TEST_HOST_SUFFIXES)


def _normalize_test_origin(value: Any, *, label: str, required: bool) -> str:
    raw = str(value or "").strip()
    if not raw:
        if required:
            raise TcEnvironmentError(
                f"拒绝执行：{label} 不是受认可的测试环境地址。"
            )
        return ""
    if not _is_safe_test_origin(raw):
        raise TcEnvironmentError(
            f"拒绝执行：{label} 不是受认可的测试环境地址。"
        )
    parsed = urllib.parse.urlsplit(raw)
    return urllib.parse.urlunsplit(
        (parsed.scheme.lower(), parsed.netloc, "", "", "")
    )


def _is_safe_test_base_url(value: str) -> bool:
    raw = str(value or "")
    if (
        not raw
        or "?" in raw
        or "\\" in raw
        or raw.count("#") > 1
        or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in raw)
    ):
        return False
    head, sep, hash_prefix = raw.partition("#")
    try:
        parsed = urllib.parse.urlsplit(head)
        host = (parsed.hostname or "").lower()
        parsed.port
    except ValueError:
        return False
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not host:
        return False
    if (
        parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        return False
    if sep and hash_prefix and not hash_prefix.startswith("/"):
        return False
    try:
        for segment in (parsed.path or "", hash_prefix):
            _reject_path_traversal_only(segment, "test base_url")
    except TcEnvironmentError:
        return False
    origin = urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, "", "", "")
    )
    if not _is_safe_test_origin(origin):
        return False
    return True


def _reject_path_traversal_only(path: str, label: str) -> None:
    if not path:
        return
    if "//" in path or "\\" in path:
        raise TcEnvironmentError(f"拒绝执行：{label} 路径格式不安全。")
    decoded = path
    for _ in range(3):
        next_decoded = urllib.parse.unquote(decoded)
        if next_decoded == decoded:
            break
        decoded = next_decoded
    if "\\" in decoded or "//" in decoded:
        raise TcEnvironmentError(f"拒绝执行：{label} 路径格式不安全。")
    segments = decoded.split("/")
    if any(segment in {".", ".."} for segment in segments):
        raise TcEnvironmentError(f"拒绝执行：{label} 不允许路径穿越。")


def _normalize_test_base_url(value: Any, *, label: str, required: bool) -> str:
    raw = str(value or "").strip()
    if not raw:
        if required:
            raise TcEnvironmentError(
                f"拒绝执行：{label} 不是受认可的测试环境地址。"
            )
        return ""
    if not _is_safe_test_base_url(raw):
        raise TcEnvironmentError(
            f"拒绝执行：{label} 不是受认可的测试环境地址（仅允许已识别的测试域名、安全路径及 hash 路由前缀，禁止查询串与路径穿越）。"
        )
    head, sep, hash_prefix = raw.partition("#")
    parsed = urllib.parse.urlsplit(head)
    origin = urllib.parse.urlunsplit(
        (parsed.scheme.lower(), parsed.netloc, "", "", "")
    )
    clean_path = (parsed.path or "").rstrip("/")
    if not sep:
        return origin + clean_path if clean_path else origin
    clean_hash = hash_prefix.strip("/")
    prefix = origin + clean_path
    if clean_hash:
        return f"{prefix}/#/{clean_hash}"
    return f"{prefix}/#"


def join_test_base_url(base_url: str, path: str) -> str:
    base = str(base_url or "").strip()
    if not base:
        raise TcEnvironmentError("测试环境缺少可用 base_url")
    candidate = str(path or "").strip()
    if not candidate:
        return base
    if candidate.startswith("//") or "\\" in candidate:
        raise TcEnvironmentError(f"不安全的相对跳转地址: {candidate}")
    if "?" in candidate and "#" in base:
        raise TcEnvironmentError(f"不安全的相对跳转地址: {candidate}")
    _reject_path_traversal_only(candidate.lstrip("/"), "goto 相对地址")
    if "#" in candidate:
        raise TcEnvironmentError(f"goto 相对地址不允许自带 fragment: {candidate}")
    return base.rstrip("/") + "/" + candidate.lstrip("/")


def required_tc_app_for_documents(documents: Sequence[Any]) -> bool:
    for doc in documents or []:
        if not isinstance(doc, Mapping):
            continue
        raw_path = str(doc.get("path") or "").replace("\\", "/")
        parts = [part for part in raw_path.split("/") if part]
        if len(parts) >= 2 and parts[0] == "docs" and parts[1].startswith("mobile"):
            return True
    return False


def is_app_base_url(value: str) -> bool:
    return bool(value) and _is_safe_test_base_url(value)


def _reject_unsafe_path(path: str, label: str) -> None:
    if "\\" in path or "//" in path:
        raise TcEnvironmentError(f"拒绝执行：{label} 路径格式不安全。")
    decoded = path
    for _ in range(3):
        next_decoded = urllib.parse.unquote(decoded)
        if next_decoded == decoded:
            break
        decoded = next_decoded
    segments = decoded.split("/")
    if any(segment in {".", ".."} for segment in segments):
        raise TcEnvironmentError(f"拒绝执行：{label} 不允许路径穿越。")


def _normalize_api_base(value: str, *, label: str) -> str:
    raw = str(value or "").strip().rstrip("/")
    try:
        parsed = urllib.parse.urlsplit(raw)
        parsed_host = parsed.hostname
        parsed.port
    except ValueError as exc:
        raise TcEnvironmentError(
            f"拒绝执行：{label} 不是受认可的测试环境地址。"
        ) from exc
    if (
        not raw
        or any(char.isspace() or ord(char) < 32 for char in raw)
        or parsed.scheme.lower() not in {"http", "https"}
        or not parsed_host
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise TcEnvironmentError(f"拒绝执行：{label} 不是受认可的测试环境地址。")
    normalized_origin = urllib.parse.urlunsplit(
        (parsed.scheme.lower(), parsed.netloc, "", "", "")
    )
    if not _is_safe_test_origin(normalized_origin):
        raise TcEnvironmentError(f"拒绝执行：{label} 不是受认可的测试环境地址。")
    path = str(parsed.path or "")
    _reject_unsafe_path(path, label)
    path = path.rstrip("/")
    if not path.endswith("/api"):
        path += "/api"
    return normalized_origin + path


def _normalize_api_path_prefix(value: str) -> str:
    raw = str(DEFAULT_API_PATH_PREFIX if value is None else value).strip()
    if not raw:
        return ""
    if not raw.startswith("/"):
        raw = "/" + raw
    if any(char.isspace() or ord(char) < 32 for char in raw) or any(
        marker in raw for marker in ("?", "#")
    ):
        raise TcEnvironmentError("拒绝执行：api.base_path 路径格式不安全。")
    _reject_unsafe_path(raw, "api.base_path")
    normalized = re.sub(r"/+", "/", raw).rstrip("/")
    if not normalized:
        return ""
    if not re.fullmatch(r"/[A-Za-z0-9._~/-]+", normalized):
        raise TcEnvironmentError("拒绝执行：api.base_path 包含不允许的字符。")
    return normalized


def _validate_api_path(path: str) -> str:
    value = str(path or "")
    if (
        not value.startswith("/api/")
        or len(value) <= len("/api/")
        or any(char.isspace() or ord(char) < 32 for char in value)
        or any(marker in value for marker in ("?", "#"))
    ):
        raise TcEnvironmentError(f"API 路径必须位于 /api/ 且不含查询串: {value}")
    _reject_unsafe_path(value, "API 路径")
    return value


def _load_test_db_config(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise TcEnvironmentError(f"缺少测试库配置: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise TcEnvironmentError("无法解析测试库配置。") from exc
    if not isinstance(payload, dict):
        raise TcEnvironmentError("测试库配置顶层必须是对象。")
    if payload.get("environment") != "test":
        raise TcEnvironmentError("拒绝连接：测试库配置 environment 必须为 test。")
    if payload.get("driver") != "mysql":
        raise TcEnvironmentError("拒绝连接：测试库配置 driver 必须为 mysql。")
    if payload.get("readOnlyByDefault") is not True:
        raise TcEnvironmentError("拒绝连接：测试库配置必须启用 readOnlyByDefault。")
    return payload


def load_tc_environment(
    sekeuitest_snapshot: Path,
    test_db_path: Path,
    *,
    profile: str = "v1_test",
    require_app: bool = False,
    credentials_path: Path | str | None = None,
    profile_config_path: Path | str | None = None,
) -> TcEnvironment:
    profile = str(profile or "")
    try:
        if profile_config_path is not None and str(profile_config_path).strip():
            config_path = Path(profile_config_path).expanduser().resolve()
            if not config_path.is_file():
                raise TcEnvironmentError(f"缺少测试环境配置: {config_path}")
        else:
            config_path = resolve_profile_config_path(sekeuitest_snapshot, profile)
    except ValueError as exc:
        raise TcEnvironmentError(f"测试环境 profile 无效: {exc}") from exc
    payload = _load_yaml(config_path)
    web = payload.get("v1web") if isinstance(payload.get("v1web"), dict) else {}
    app = payload.get("v1app") if isinstance(payload.get("v1app"), dict) else {}
    web_base_value = web.get("base_url")
    app_base_value = app.get("base_url")
    web_label = f"{profile}.v1web.base_url"
    app_label = f"{profile}.v1app.base_url"
    api = payload.get("api") if isinstance(payload.get("api"), dict) else {}
    api_base = str(
        api.get("base_url")
        or web.get("api_base")
        or payload.get("api_base")
        or ""
    ).strip().rstrip("/")
    api_path_prefix = str(
        api.get("base_path")
        or web.get("api_base_path")
        or payload.get("api_base_path")
        or DEFAULT_API_PATH_PREFIX
    ).strip()
    if api_base:
        _normalize_api_base(api_base, label=f"{profile}.api_base")
    _normalize_api_path_prefix(api_path_prefix)
    user = payload.get("user") if isinstance(payload.get("user"), dict) else {}
    phone = str(user.get("user_phone") or user.get("phone") or "").strip()
    password = _credential_from_mapping(user)
    transfer_task = (
        dict(payload.get("transfer_task"))
        if isinstance(payload.get("transfer_task"), dict)
        else {}
    )
    company_name = str(web.get("company_name") or "").strip()
    additional_secrets = list(_collect_config_secrets(payload))
    if credentials_path:
        cred_file = Path(credentials_path).expanduser()
        if not cred_file.is_file():
            raise TcEnvironmentError(f"TC 私有凭据文件不存在: {cred_file}")
        if cred_file.is_file():
            try:
                cred_payload = json.loads(cred_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise TcEnvironmentError(
                    f"无法解析 TC 私有凭据文件: {cred_file.name}"
                ) from exc
            if not isinstance(cred_payload, dict):
                raise TcEnvironmentError("TC 私有凭据文件顶层必须是对象。")
            cred_profile = str(cred_payload.get("profile") or "").strip()
            if cred_profile and cred_profile != profile:
                raise TcEnvironmentError(
                    f"TC 私有凭据文件 profile={cred_profile} 与当前 profile={profile} 不一致。"
                )
            cred_user = (
                cred_payload.get("user")
                if isinstance(cred_payload.get("user"), dict)
                else {}
            )
            phone = str(
                cred_user.get("user_phone")
                or cred_user.get("phone")
                or phone
                or ""
            ).strip()
            password = _credential_from_mapping(cred_user) or password
            cred_web = (
                cred_payload.get("v1web")
                if isinstance(cred_payload.get("v1web"), dict)
                else {}
            )
            cred_web_base = str(cred_web.get("base_url") or "").strip()
            if cred_web_base:
                web_base_value = cred_web_base
                web_label = f"{profile}.v1web.base_url（凭据文件）"
            cred_app = (
                cred_payload.get("v1app")
                if isinstance(cred_payload.get("v1app"), dict)
                else {}
            )
            cred_app_base = str(cred_app.get("base_url") or "").strip()
            if cred_app_base:
                app_base_value = cred_app_base
                app_label = f"{profile}.v1app.base_url（凭据文件）"
            company_name = str(
                cred_payload.get("company_name")
                or cred_payload.get("companyName")
                or cred_web.get("company_name")
                or company_name
                or ""
            ).strip()
            if isinstance(cred_payload.get("transfer_task"), dict):
                transfer_task.update(cred_payload["transfer_task"])
            additional_secrets.extend(_collect_config_secrets(cred_payload))
    web_origin = _normalize_test_origin(
        web_base_value,
        label=web_label,
        required=True,
    )
    app_raw = str(app_base_value or "").strip()
    app_origin = ""
    env_warnings: list[str] = []
    if app_raw:
        try:
            app_origin = _normalize_test_base_url(
                app_raw,
                label=app_label,
                required=require_app,
            )
        except TcEnvironmentError as exc:
            if require_app:
                raise
            env_warnings.append(f"v1app.base_url 未启用（本次非 app 端不阻断）：{exc}")
    elif require_app:
        raise TcEnvironmentError(
            f"拒绝执行：{profile}.v1app.base_url 未配置，app 端 TC 无法执行。"
        )
    if not phone or not password:
        raise TcEnvironmentError("测试环境配置缺少 user 账号或凭据。")
    test_db = _load_test_db_config(test_db_path)
    return TcEnvironment(
        profile=profile,
        web_origin=web_origin,
        app_origin=app_origin,
        company_name=company_name,
        home_page=str(web.get("home_page") or "").strip(),
        api_base=api_base,
        api_path_prefix=api_path_prefix,
        user_phone=phone,
        user_password=password,
        test_db=test_db,
        account_alias="user",
        additional_secrets=tuple(dict.fromkeys(additional_secrets)),
        environment_warnings=tuple(env_warnings),
        transfer_task=transfer_task,
    )


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Surface redirect responses as HTTP errors instead of following them."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        _NoRedirectHandler(),
    )


def api_request(
    environment: TcEnvironment,
    token: str,
    *,
    method: str,
    path: str,
    body: Any = None,
    query: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: int = 30,
) -> dict[str, Any]:
    method = method.upper()
    if method not in {"GET", "POST", "PUT", "DELETE", "PATCH"}:
        raise TcEnvironmentError(f"不允许的 API 方法: {method}")
    safe_path = _validate_api_path(path)
    api_root = environment.api_base_url()
    url = api_root + safe_path[len("/api") :]
    parsed_url = urllib.parse.urlsplit(url)
    if not _is_safe_test_origin(
        urllib.parse.urlunsplit((parsed_url.scheme, parsed_url.netloc, "", "", ""))
    ):
        raise TcEnvironmentError("拒绝执行：API 请求地址不是受认可的测试环境。")
    if query:
        pairs: list[tuple[str, str]] = []
        for key, value in query.items():
            if value is None:
                continue
            if isinstance(value, (list, tuple)):
                for item in value:
                    if item is not None:
                        pairs.append((str(key), str(item)))
            else:
                pairs.append((str(key), str(value)))
        encoded = urllib.parse.urlencode(pairs)
        if encoded:
            url += ("&" if "?" in url else "?") + encoded
    request_headers = {"Accept": "application/json"}
    if token:
        request_headers["Authorization"] = token
    if headers:
        request_headers.update({str(k): str(v) for k, v in headers.items()})
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json; charset=utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers=request_headers,
        method=method,
    )
    try:
        with _opener().open(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
            status = response.status
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read().decode("utf-8", errors="replace")
            status = exc.code
        finally:
            exc.close()
    except (OSError, urllib.error.URLError) as exc:
        raise TcEnvironmentError(
            environment.redact(
                f"API 请求失败 {method} {safe_path}: {exc}",
                extra_secrets=[token],
            )
        ) from exc
    try:
        payload: Any = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        payload = {"raw": raw[:2000]}
    return {
        "status": status,
        "json": payload,
        "url": url,
    }


def validate_readonly_sql(sql: str) -> str:
    value = str(sql or "").strip()
    if value.endswith(";"):
        value = value[:-1].rstrip()
    if not value:
        raise TcEnvironmentError("数据库断言 SQL 不能为空。")
    if ";" in value:
        raise TcEnvironmentError("数据库断言只允许单条 SELECT 语句。")
    if "--" in value or "/*" in value or "#" in value:
        raise TcEnvironmentError("数据库断言 SQL 不允许注释。")
    if not re.match(r"^SELECT\b", value, re.IGNORECASE):
        raise TcEnvironmentError("数据库断言只允许 SELECT。")
    if FORBIDDEN_SQL.search(value) or any(
        fragment in value.lower() for fragment in FORBIDDEN_SQL_FRAGMENTS
    ):
        raise TcEnvironmentError("数据库断言 SQL 命中只读安全限制。")
    if re.search(r"\bUNION\b", value, re.IGNORECASE):
        raise TcEnvironmentError("数据库断言不允许 UNION。")
    if not re.search(r"\bLIMIT\s+\d+(?:\s*,\s*\d+)?\b", value, re.IGNORECASE):
        value += " LIMIT 20"
    return value


def run_readonly_query(
    environment: TcEnvironment,
    sql: str,
    *,
    timeout: int = 20,
) -> list[dict[str, str]]:
    safe_sql = validate_readonly_sql(sql)
    executable = shutil.which("mysql")
    if not executable:
        raise TcEnvironmentError("未找到 mysql CLI，无法执行只读数据库断言。")
    config = environment.test_db
    password = _credential_from_mapping(config)
    if not password:
        raise TcEnvironmentError("测试库配置缺少凭据。")
    command = [
        executable,
        "-h",
        str(config.get("host") or ""),
        "-P",
        str(config.get("port") or 3306),
        "-u",
        str(config.get("user") or ""),
        "--default-character-set=utf8mb4",
        "--batch",
        "--connect-timeout",
        str(config.get("connectTimeoutSec") or 8),
    ]
    if config.get("database"):
        command.append(str(config["database"]))
    script = (
        "SET SESSION TRANSACTION READ ONLY;"
        "START TRANSACTION READ ONLY;"
        f"{safe_sql};"
        "ROLLBACK;"
    )
    command.extend(["-e", script])
    child_env = dict(os.environ)
    child_env["MYSQL_PWD"] = password
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            env=child_env,
        )
    except subprocess.TimeoutExpired as exc:
        raise TcEnvironmentError("只读数据库断言执行超时。") from exc
    if completed.returncode != 0:
        detail = environment.redact(
            (completed.stderr or completed.stdout or "mysql query failed").strip()
        )
        raise TcEnvironmentError(f"只读数据库断言失败: {detail[:500]}")
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    if not lines:
        return []
    headers = lines[0].split("\t")
    rows: list[dict[str, str]] = []
    for line in lines[1:]:
        values = line.split("\t")
        row = {
            header: values[index] if index < len(values) else ""
            for index, header in enumerate(headers)
        }
        rows.append(row)
    return rows

