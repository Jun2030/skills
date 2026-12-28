#!/usr/bin/env python3
"""Discover business HTTP APIs and apply deterministic fixture admission rules."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from review_tc_env import TcEnvironment


CREATE_TOKENS = frozenset({"add", "create", "save", "staging"})
READ_TOKENS = frozenset(
    {
        "get",
        "list",
        "page",
        "query",
        "find",
        "select",
        "detail",
        "info",
        "tree",
        "check",
        "count",
        "search",
        "precheck",
        "download",
        "export",
        "view",
        "preview",
        "summary",
        "statistics",
    }
)
HTTP_METHODS = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH"})

HARDCORE_AUTH_EXACT_SEGMENTS = frozenset(
    {
        "login",
        "logout",
        "signin",
        "signout",
        "register",
        "captcha",
        "sso",
        "oauth",
        "oauth2",
        "jwt",
        "token",
        "tokens",
        "refreshtoken",
        "accesstoken",
        "password",
        "passwd",
        "pwd",
        "resetpassword",
        "updatepassword",
        "changepassword",
        "forgetpassword",
        "auth",
        "authentication",
        "authorization",
        "smslogin",
        "phonelogin",
        "loginbycode",
        "gettoken",
        "chanjetauth",
        "wxauth",
    }
)
HARDCORE_ACCOUNT_SEGMENTS = frozenset(
    {
        "user",
        "users",
        "staff",
        "staffs",
        "role",
        "roles",
        "permission",
        "permissions",
        "privilege",
        "privileges",
        "menu",
        "menus",
        "tenant",
        "tenants",
        "organization",
        "organizations",
        "post",
        "posts",
        "button",
        "buttons",
        "apipermission",
        "apiresource",
        "api-resource",
        "api-permission",
        "rolepermission",
        "usertenant",
        "datarole",
        "datapermission",
        "dataroles",
        "datapermissions",
        "fieldroleaccess",
        "changetenant",
        "switchtenant",
        "currenttenant",
    }
)
HARDCORE_SYSTEM_SEGMENTS = frozenset(
    {
        "sql",
        "ddl",
        "dml",
        "executesql",
        "execsql",
        "runsql",
        "cleardata",
        "cleartable",
        "truncate",
        "truncatetable",
        "script",
        "scripts",
        "groovy",
        "xxljob",
        "xxl-job",
        "database",
        "datasource",
        "dbmanager",
        "sqlconsole",
    }
)
QUERY_ACTION_TOKENS = frozenset(
    {
        "page",
        "list",
        "query",
        "search",
        "detail",
        "get",
        "tree",
        "info",
        "select",
        "count",
        "find",
        "all",
        "byids",
        "getlist",
        "pagelist",
        "getinfo",
        "getbyid",
        "check",
        "precheck",
        "valid",
        "validate",
        "exist",
        "exists",
    }
)


def _is_query_like_request(method: str, path: str, method_name: str = "") -> bool:
    http_method = str(method or "POST").upper()
    if http_method in {"GET", "HEAD"}:
        return True
    lower_path = path.lower()
    last = lower_path.rstrip("/").rsplit("/", 1)[-1]
    last_tokens = _camel_tokens(last) | _camel_tokens(method_name)
    if last_tokens & {"page", "list", "query", "search", "tree", "count", "select", "find", "get", "detail", "info", "all"}:
        return True
    last_compact = re.sub(r"[^a-z0-9]", "", last.lower())
    return any(last_compact.startswith(token) for token in ("page", "list", "query", "get", "find", "select", "search", "count", "detail", "tree"))


AUTH_COMPACT_SEGMENTS = frozenset(
    {
        "login",
        "logout",
        "signin",
        "signout",
        "register",
        "captcha",
        "sso",
        "oauth",
        "oauth2",
        "token",
        "tokens",
        "refreshtoken",
        "accesstoken",
        "password",
        "passwd",
        "pwd",
        "password",
        "resetpassword",
        "updatepassword",
        "changepassword",
        "forgetpassword",
        "auth",
        "authentication",
        "tenantchange",
        "changetenant",
        "switchtenant",
    }
)
SYSTEM_COMPACT_SEGMENTS = frozenset(
    {
        "sql",
        "ddl",
        "dml",
        "executesql",
        "execsql",
        "runsql",
        "cleardata",
        "cleartable",
        "truncate",
        "truncatetable",
        "script",
        "scripts",
        "groovy",
        "xxljob",
        "sqlconsole",
        "dbsql",
        "sqlconsoleexecute",
    }
)
ACCOUNT_TOKEN_WORDS = frozenset(
    {
        "user",
        "users",
        "role",
        "roles",
        "permission",
        "permissions",
        "privilege",
        "privileges",
        "menu",
        "menus",
        "tenant",
        "tenants",
        "staff",
        "staffs",
        "button",
        "buttons",
        "datarole",
        "datapermission",
        "datapermissions",
    }
)
ACCOUNT_COMPACT_SEGMENTS = frozenset({"organization", "organizations", "changetenant", "switchtenant", "usertenant", "userrole", "userroles", "rolemenu", "rolemenue", "rolepermission"})


def hardline_block_reason(
    method: str,
    path: str,
    *,
    body: Any = None,
    query: Any = None,
    class_name: str = "",
    method_name: str = "",
) -> str | None:
    http_method = str(method or "POST").strip().upper()
    raw_path = str(path or "").strip()
    if http_method not in HTTP_METHODS:
        return f"HTTP_METHOD_FORBIDDEN:{http_method}"
    if not raw_path.startswith("/api/") or len(raw_path) <= len("/api/"):
        return "PATH_NOT_UNDER_API"
    if (
        ".." in raw_path
        or "${" in raw_path
        or "#{" in raw_path
        or "*" in raw_path
        or "?" in raw_path
        or "#" in raw_path
        or any(char.isspace() or ord(char) < 32 for char in raw_path)
    ):
        return "UNSAFE_ROUTE_PATH"

    raw_segments = [seg for seg in raw_path.split("/") if seg][1:]
    segments = [seg.lower() for seg in raw_segments]
    compact_segments = [re.sub(r"[-_]", "", seg) for seg in segments]
    path_tokens: set[str] = set()
    for seg in raw_segments:
        path_tokens |= _camel_tokens(seg)
    is_query = _is_query_like_request(http_method, raw_path, method_name)

    if any(seg in AUTH_COMPACT_SEGMENTS for seg in compact_segments):
        return "CREDENTIAL_OR_SESSION_ENDPOINT"
    if segments and segments[0] in {"auth", "oauth", "oauth2", "sso", "login"}:
        return "CREDENTIAL_OR_SESSION_ENDPOINT"
    if len(segments) > 1 and segments[0] in {"other", "system", "platform", "base"} and compact_segments[1] in AUTH_COMPACT_SEGMENTS:
        return "CREDENTIAL_OR_SESSION_ENDPOINT"
    if any(seg in SYSTEM_COMPACT_SEGMENTS for seg in compact_segments):
        return "SYSTEM_SQL_SCRIPT_ENDPOINT"

    class_compact = re.sub(r"[^a-z0-9]", "", class_name.lower())
    if not is_query and any(
        token in class_compact
        for token in (
            "xxljob",
            "sqlcontroller",
            "sqlconsole",
            "scriptcontroller",
            "groovy",
            "databasemanage",
            "databaseexecute",
            "usercontroller",
            "rolecontroller",
            "menucontroller",
            "tenantcontroller",
            "permissioncontroller",
            "privilegecontroller",
            "organizationcontroller",
        )
    ):
        return "HARDCORE_CONTROLLER_ENDPOINT"

    account_hit = bool(
        (path_tokens & ACCOUNT_TOKEN_WORDS)
        or (set(compact_segments) & ACCOUNT_COMPACT_SEGMENTS)
        or (set(compact_segments) & {"organization", "organizations", "post", "posts"})
        or (class_compact and any(t in class_compact for t in ("usercontroller", "rolecontroller", "menucontroller", "tenantcontroller", "permissioncontroller", "privilegecontroller", "organizationcontroller")))
    )
    if account_hit and not is_query:
        return "ACCOUNT_ROLE_PERMISSION_TENANT_WRITE_ENDPOINT"

    def _has_tenant_id(value: Any) -> bool:
        if isinstance(value, Mapping):
            for key, item in value.items():
                norm = re.sub(r"[\s_\-]", "", str(key)).lower()
                if norm == "tenantid":
                    if item not in (None, "", [], {}):
                        return True
                elif _has_tenant_id(item):
                    return True
        elif isinstance(value, (list, tuple)):
            return any(_has_tenant_id(item) for item in value)
        return False

    if _has_tenant_id(body) or _has_tenant_id(query):
        return "TENANT_ID_OVERRIDE_FORBIDDEN"
    return None


def classify_api_intent(method: str, path: str, method_name: str = "") -> str:
    http_method = str(method or "POST").upper()
    if http_method == "GET":
        return "query"
    lower_path = path.lower()
    last = lower_path.rstrip("/").rsplit("/", 1)[-1]
    tokens = _camel_tokens(last) | _camel_tokens(method_name)
    compact_last = re.sub(r"[^a-z0-9]", "", last)
    if http_method == "DELETE" or "delete" in tokens or "remove" in tokens or compact_last.startswith(("delete", "remove")):
        return "delete"
    if tokens & {"cancel", "invalid", "invalidate", "close", "unaudited", "void", "revoke", "withdraw"} or any(
        compact_last.startswith(token) for token in ("cancel", "invalid", "unaudited")
    ):
        return "cancel"
    if _is_query_like_request(http_method, path, method_name):
        return "query"
    if tokens & {"create", "add", "save", "insert", "new"} or compact_last.startswith(("create", "add", "save")):
        return "create"
    return "action"


def is_terminal_api(method: str, path: str, method_name: str = "") -> bool:
    return classify_api_intent(method, path, method_name) in {"delete", "cancel"}

ACCOUNT_AUTH_TOKENS = frozenset(
    {
        "auth",
        "authorization",
        "login",
        "logout",
        "register",
        "signup",
        "signin",
        "forget",
        "forgetpass",
        "resetpassword",
        "password",
        "passwd",
        "pwd",
        "sso",
        "oauth",
        "token",
        "tokens",
        "captcha",
        "sms",
        "smscode",
        "verifycode",
        "verificationcode",
        "user",
        "users",
        "staff",
        "staffs",
        "employee",
        "employees",
        "role",
        "roles",
        "menu",
        "menus",
        "privilege",
        "privileges",
        "permission",
        "permissions",
        "tenant",
        "tenants",
        "organization",
        "organizations",
        "account",
        "accounts",
        "customeraccount",
        "supplieraccount",
        "platformuser",
        "application",
        "applications",
        "apiresource",
        "apipermission",
        "cluster",
        "msgmodel",
        "msglog",
        "button",
        "post",
        "dict",
        "udfdict",
        "dictionary",
        "datarole",
        "datapermission",
        "fieldroleaccess",
    }
)
PRINT_TOKENS = frozenset(
    {
        "print",
        "prints",
        "printer",
        "printing",
        "reprint",
        "reprints",
    }
)
HIGH_SIDE_EFFECT_TOKENS = frozenset(
    {
        "trigger",
        "triggers",
        "sync",
        "resync",
        "import",
        "imports",
        "export",
        "exports",
        "batch",
        "bulk",
        "batchsave",
        "savebatch",
        "auto",
        "autosubmit",
        "execute",
        "exec",
        "init",
        "initialize",
        "reset",
        "clear",
        "generate",
        "generatecode",
        "send",
        "sends",
        "notify",
        "notification",
        "notifications",
        "push",
        "approve",
        "approval",
        "audit",
        "reject",
        "revoke",
        "unaudited",
        "complete",
        "finish",
        "close",
        "cancel",
        "void",
        "invalid",
        "invalidate",
        "withdraw",
        "switch",
        "start",
        "stop",
        "release",
        "occupy",
        "bind",
        "unbind",
        "mock",
        "callback",
        "webhook",
        "remote",
        "internal",
        "job",
        "xxl",
        "config",
        "retry",
        "rollback",
        "drop",
        "revise",
        "refund",
        "freeze",
        "unfreeze",
        "writeoff",
        "deduct",
        "consume",
        "effective",
    }
)
BLOCKED_NAMESPACE_PREFIXES = (
    ("api", "auth"),
    ("api", "wx", "auth"),
    ("api", "platform-auth"),
    ("api", "other", "auth"),
    ("api", "other", "tenant"),
    ("api", "other", "api", "account"),
    ("api", "user"),
    ("api", "wx", "user"),
    ("api", "customer", "account"),
    ("api", "supplier", "account"),
    ("api", "staff"),
    ("api", "staffbuyer"),
    ("api", "wx", "staff"),
    ("api", "role"),
    ("api", "wx", "role"),
    ("api", "customer-role"),
    ("api", "wx", "customer-role"),
    ("api", "supplier-role"),
    ("api", "wx", "supplier-role"),
    ("api", "menu"),
    ("api", "wx", "menu"),
    ("api", "button"),
    ("api", "wx", "button"),
    ("api", "tenant"),
    ("api", "wx", "tenant"),
    ("api", "organization"),
    ("api", "wx", "organization"),
    ("api", "post"),
    ("api", "wx", "post"),
    ("api", "cluster"),
    ("api", "wx", "cluster"),
    ("api", "application"),
    ("api", "application-bo"),
    ("api", "wx", "application"),
    ("api", "api-resource"),
    ("api", "api-permission"),
    ("api", "dict"),
    ("api", "wx", "dict"),
    ("api", "udfdict"),
    ("api", "wx", "udfdict"),
    ("api", "coderule"),
    ("api", "wx", "coderule"),
    ("api", "barcoderule"),
    ("api", "msgmodel"),
    ("api", "wx", "msgmodel"),
    ("api", "msglog"),
    ("api", "wx", "msglog"),
    ("api", "notice"),
    ("api", "wx", "notice"),
    ("api", "xxljob"),
    ("api", "datapermissions"),
    ("api", "datarole"),
    ("api", "field-role-access"),
    ("api", "query", "ai"),
    ("api", "mock"),
)
BLOCKED_CONTROLLER_NAMES = frozenset(
    {
        "NoticeController",
        "WXNoticeController",
        "PostController",
        "WXPostController",
        "UserController",
        "WXUserController",
        "PlatformUserController",
        "CustomerAccountController",
        "SupplierAccountController",
        "StaffController",
        "StaffBuyerController",
        "RoleController",
        "WXRoleController",
        "PrivilegeMenuController",
        "WXPrivilegeMenuController",
        "PrivilegeButtonController",
        "WXPrivilegeButtonController",
        "TenantController",
        "WXTenantController",
        "OrganizationController",
        "WXOrganizationController",
        "ClusterController",
        "WXClusterController",
        "ApplicationController",
        "WXApplicationController",
        "ApiResourceController",
        "ApiPermissionController",
        "DictController",
        "WXDictController",
        "UdfDictController",
        "WXUdfDictController",
        "CodeRuleController",
        "WXCodeRuleController",
        "BarcodeRuleController",
        "MsgModelController",
        "WXMsgModelController",
        "MsgLogController",
        "WXMsgLogController",
        "XxlJobController",
        "DataRoleRefController",
        "FieldRoleAccessController",
        "DataPermissionsController",
        "CustomerRoleController",
        "WXCustomerRoleController",
        "SupplierRoleController",
        "WXSupplierRoleController",
        "SSOController",
        "ImSsoTokenController",
        "LoginLogController",
        "WXLoginLogController",
        "ChanjetAuthController",
        "OtherApiAccountController",
        "StaffAuthorizedMenuController",
        "DataQueryTemplateController",
        "AiMockCallbackGrantController",
        "AiCallbackPermissionController",
        "AiMenuPermissionController",
    }
)
UNSUPPORTED_BODY_TYPES = frozenset(
    {
        "string",
        "object",
        "map",
        "hashmap",
        "linkedhashmap",
        "jsonobject",
        "jsonnode",
        "jsonarray",
        "multipartfile",
        "httpservletrequest",
        "httpservletresponse",
        "list",
        "set",
        "collection",
        "iterable",
        "arraylist",
        "linkedlist",
        "optional",
        "page",
        "ipage",
        "result",
        "actionresult",
        "validlist",
        "integer",
        "int",
        "long",
        "short",
        "byte",
        "char",
        "boolean",
        "double",
        "float",
        "date",
        "bigdecimal",
        "biginteger",
    }
)
CONTROLLER_ANNOTATION_RE = re.compile(
    r"@(?:[A-Za-z_][\w.]*\.)?(?:RestController|Controller)\b"
)
CONTROLLER_CLASS_RE = re.compile(
    r"\b(?:public\s+|protected\s+|private\s+)?"
    r"(?:abstract\s+|final\s+)?class\s+([A-Za-z_]\w*)"
)
EXTENDS_RE = re.compile(r"\bextends\s+([A-Za-z_][\w.]*)")
URL_LITERAL_RE = re.compile(r"""["'`](/api/[^"'`${}\r\n]+)["'`]""")
PRUNED_DIRS = frozenset(
    {
        ".git",
        "target",
        "build",
        "dist",
        "coverage",
        "node_modules",
        "vendor",
        "generated",
    }
)


def _walk_files(root: Path, suffixes: tuple[str, ...]) -> Iterable[Path]:
    if not root.is_dir():
        return
    for current, directories, files in os.walk(root):
        directories[:] = [
            name for name in directories if name not in PRUNED_DIRS
        ]
        current_path = Path(current)
        for filename in files:
            if filename.endswith(suffixes):
                yield current_path / filename


def _camel_tokens(value: str) -> set[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    parts = re.findall(r"[A-Za-z0-9]+", spaced.lower())
    return set(parts)


def _normalize_path(path: str) -> str:
    normalized = re.sub(r"/+", "/", "/" + str(path).strip()).rstrip("/")
    if not normalized.startswith("/api/"):
        normalized = "/api" + normalized
    return normalized or "/api"


def _join_path(prefix: str, method_path: str) -> str:
    parts = [
        part.strip("/")
        for part in (prefix, method_path)
        if part and part.strip("/")
    ]
    return "/".join(parts)


def _skip_quoted(text: str, index: int) -> int:
    quote = text[index]
    i = index + 1
    length = len(text)
    while i < length:
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == quote:
            return i + 1
        i += 1
    return length


def _mask_java_comments(text: str) -> str:
    chars = list(text)
    i = 0
    length = len(text)
    while i < length:
        char = text[i]
        if char in ("'", '"'):
            i = _skip_quoted(text, i)
            continue
        if char == "/" and i + 1 < length and text[i + 1] == "/":
            while i < length and text[i] not in "\r\n":
                chars[i] = " "
                i += 1
            continue
        if char == "/" and i + 1 < length and text[i + 1] == "*":
            chars[i] = " "
            chars[i + 1] = " "
            i += 2
            while i < length:
                if text[i] == "*" and i + 1 < length and text[i + 1] == "/":
                    chars[i] = " "
                    chars[i + 1] = " "
                    i += 2
                    break
                if text[i] not in "\r\n":
                    chars[i] = " "
                i += 1
            continue
        i += 1
    return "".join(chars)


def _find_matching(
    text: str,
    open_index: int,
    open_char: str,
    close_char: str,
) -> int:
    depth = 0
    i = open_index
    length = len(text)
    while i < length:
        char = text[i]
        if char in ("'", '"'):
            i = _skip_quoted(text, i)
            continue
        if char == open_char:
            depth += 1
        elif char == close_char:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _split_top_level(value: str, delimiter: str) -> list[str]:
    parts: list[str] = []
    start = 0
    depth = 0
    angle = 0
    bracket = 0
    i = 0
    length = len(value)
    while i < length:
        char = value[i]
        if char in ("'", '"'):
            i = _skip_quoted(value, i)
            continue
        if char in "({":
            depth += 1
        elif char in ")}":
            depth = max(0, depth - 1)
        elif char == "<":
            angle += 1
        elif char == ">":
            angle = max(0, angle - 1)
        elif char == "[":
            bracket += 1
        elif char == "]":
            bracket = max(0, bracket - 1)
        elif char == delimiter and depth == 0 and angle == 0 and bracket == 0:
            parts.append(value[start:i])
            start = i + 1
        i += 1
    parts.append(value[start:])
    return parts


def _parse_annotation_at(
    text: str,
    index: int,
) -> tuple[str, str, int] | None:
    if index >= len(text) or text[index] != "@":
        return None
    match = re.match(r"@([A-Za-z_][\w.]*)", text[index:])
    if not match:
        return None
    name = match.group(1).rsplit(".", 1)[-1]
    end = index + match.end()
    cursor = end
    while cursor < len(text) and text[cursor].isspace():
        cursor += 1
    args = ""
    if cursor < len(text) and text[cursor] == "(":
        close = _find_matching(text, cursor, "(", ")")
        if close < 0:
            return None
        args = text[cursor + 1 : close]
        end = close + 1
    return name, args, end


_JAVA_STRING_ESCAPES = {
    '"': '"',
    "'": "'",
    "\\": "\\",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "b": "\b",
    "f": "\f",
}


def _decode_java_string_literal(literal: str) -> str | None:
    if len(literal) < 2 or literal[0] != '"' or literal[-1] != '"':
        return None
    body = re.sub(
        r"\\u+([0-9a-fA-F]{4})",
        lambda match: chr(int(match.group(1), 16)),
        literal[1:-1],
    )
    pieces: list[str] = []
    index = 0
    while index < len(body):
        char = body[index]
        if char != "\\":
            pieces.append(char)
            index += 1
            continue
        if index + 1 >= len(body):
            return None
        escaped = body[index + 1]
        if escaped not in _JAVA_STRING_ESCAPES:
            return None
        pieces.append(_JAVA_STRING_ESCAPES[escaped])
        index += 2
    return "".join(pieces)


def _evaluate_java_string_concat(expression: str) -> tuple[str, bool]:
    text = expression.strip()
    while (
        text.startswith("(")
        and _find_matching(text, 0, "(", ")") == len(text) - 1
    ):
        text = text[1:-1].strip()
        if not text:
            return "*", False
    pieces: list[str] = []
    resolved = True
    for part in _split_top_level(text, "+"):
        term = part.strip()
        unwrapped = term
        while (
            unwrapped.startswith("(")
            and _find_matching(unwrapped, 0, "(", ")") == len(unwrapped) - 1
        ):
            unwrapped = unwrapped[1:-1].strip()
        if not unwrapped:
            resolved = False
            pieces.append("*")
            continue
        if (
            unwrapped.startswith('"')
            and _skip_quoted(unwrapped, 0) == len(unwrapped)
        ):
            decoded = _decode_java_string_literal(unwrapped)
            if decoded is not None:
                pieces.append(decoded)
                continue
        if unwrapped != term and len(_split_top_level(unwrapped, "+")) > 1:
            nested, nested_resolved = _evaluate_java_string_concat(unwrapped)
            pieces.append(nested)
            resolved = resolved and nested_resolved
            continue
        resolved = False
        pieces.append("*")
    return "".join(pieces), resolved


def _evaluate_java_string_list(expression: str) -> tuple[list[str], bool]:
    text = expression.strip()
    while (
        text.startswith("(")
        and _find_matching(text, 0, "(", ")") == len(text) - 1
    ):
        text = text[1:-1].strip()
    if not text:
        return ["*"], False
    if text.startswith("{"):
        if _find_matching(text, 0, "{", "}") != len(text) - 1:
            return ["*"], False
        inner = text[1:-1].strip()
        if not inner:
            return ["*"], False
        values: list[str] = []
        resolved = True
        for element in _split_top_level(inner, ","):
            value, item_resolved = _evaluate_java_string_concat(element)
            values.append(value)
            resolved = resolved and item_resolved
        return values, resolved
    value, resolved = _evaluate_java_string_concat(text)
    return [value], resolved


def _extract_mapping_paths(args: str) -> tuple[list[str], bool]:
    segments = (
        [segment.strip() for segment in _split_top_level(args, ",") if segment.strip()]
        if args.strip()
        else []
    )
    expressions: list[str] = []
    positional: str | None = None
    for segment in segments:
        if re.match(r"^[A-Za-z_]\w*\s*=", segment):
            key, _, value = segment.partition("=")
            if key.strip() in {"value", "path"}:
                expressions.append(value.strip())
        elif positional is None:
            positional = segment
    if not expressions and positional is not None:
        expressions.append(positional)
    if not expressions:
        return [""], False
    paths: list[str] = []
    unresolved = False
    for expression in expressions:
        values, resolved = _evaluate_java_string_list(expression)
        if not resolved:
            unresolved = True
        for value in values:
            if "${" in value or "#{" in value or "*" in value:
                unresolved = True
            paths.append(value)
    deduped = list(dict.fromkeys(paths))
    if not deduped:
        return [""], True
    return deduped, unresolved


def _mapping_spec(
    annotation_kind: str,
    args: str,
) -> tuple[list[str], list[str], bool]:
    direct = {
        "PostMapping": "POST",
        "GetMapping": "GET",
        "PutMapping": "PUT",
        "DeleteMapping": "DELETE",
        "PatchMapping": "PATCH",
    }
    if annotation_kind in direct:
        paths, unresolved = _extract_mapping_paths(args)
        return [direct[annotation_kind]], paths, unresolved
    if annotation_kind == "RequestMapping":
        methods: set[str] = set()
        segments = (
            [segment.strip() for segment in _split_top_level(args, ",") if segment.strip()]
            if args.strip()
            else []
        )
        for segment in segments:
            match = re.match(r"^([A-Za-z_]\w*)\s*=\s*(.*)$", segment, re.DOTALL)
            if match and match.group(1) == "method":
                methods.update(
                    re.findall(r"RequestMethod\s*\.\s*([A-Za-z]+)", match.group(2))
                )
        resolved_methods = [m.upper() for m in sorted(methods) if m.upper() in HTTP_METHODS]
        if not resolved_methods:
            resolved_methods = ["POST"]
    paths, unresolved = _extract_mapping_paths(args)
    return resolved_methods, paths, unresolved


def _class_mapping_info(clean: str, class_start: int) -> tuple[list[str], bool]:
    annotations: list[tuple[list[str], bool]] = []
    cursor = 0
    while cursor < class_start:
        index = clean.find("@", cursor, class_start)
        if index < 0:
            break
        annotation = _parse_annotation_at(clean, index)
        if not annotation:
            cursor = index + 1
            continue
        name, args, end = annotation
        if name == "RequestMapping":
            annotations.append(_extract_mapping_paths(args))
        cursor = max(end, index + 1)
    if not annotations:
        return [""], False
    return annotations[-1]


def _parse_method_after(
    clean: str,
    start: int,
    bound: int,
) -> tuple[str, str] | None:
    cursor = start
    while cursor < bound:
        if clean[cursor].isspace():
            cursor += 1
            continue
        if clean[cursor] == "@":
            annotation = _parse_annotation_at(clean, cursor)
            if annotation and annotation[2] > cursor:
                cursor = annotation[2]
                continue
            cursor += 1
            continue
        break
    scan_start = cursor
    limit = min(bound, cursor + 4000)
    while cursor < limit:
        char = clean[cursor]
        if char in ("'", '"'):
            cursor = _skip_quoted(clean, cursor)
            continue
        if char == "@":
            annotation = _parse_annotation_at(clean, cursor)
            if annotation and annotation[2] > cursor:
                cursor = annotation[2]
                continue
            cursor += 1
            continue
        if char in ";{}":
            return None
        if char == "(":
            left = cursor - 1
            while left >= scan_start and clean[left].isspace():
                left -= 1
            if left < scan_start or not (
                clean[left].isalnum() or clean[left] in "_$"
            ):
                cursor += 1
                continue
            name_start = left
            while name_start >= scan_start and (
                clean[name_start].isalnum() or clean[name_start] in "_$"
            ):
                name_start -= 1
            method_name = clean[name_start + 1 : left + 1]
            if not method_name or method_name[0].isdigit():
                cursor += 1
                continue
            close = _find_matching(clean, cursor, "(", ")")
            if close < 0:
                return None
            params = clean[cursor + 1 : close]
            tail = close + 1
            tail_limit = min(bound, close + 301)
            while tail < tail_limit:
                tail_char = clean[tail]
                if tail_char in ("'", '"'):
                    tail = _skip_quoted(clean, tail)
                    continue
                if tail_char == "{":
                    return method_name, params
                if tail_char == ";":
                    return None
                tail += 1
            return None
        cursor += 1
    return None


def _strip_param_annotations(segment: str) -> tuple[str, bool]:
    rest = segment.strip()
    has_request_body = False
    while rest.startswith("@"):
        annotation = _parse_annotation_at(rest, 0)
        if not annotation or annotation[2] <= 0:
            break
        name, _args, end = annotation
        if name == "RequestBody":
            has_request_body = True
        rest = rest[end:].lstrip()
    return rest, has_request_body


def _request_body_raw_types(params: str) -> list[str]:
    raw_types: list[str] = []
    for segment in _split_top_level(params, ","):
        if not segment.strip():
            continue
        rest, has_request_body = _strip_param_annotations(segment)
        if not has_request_body:
            continue
        rest = re.sub(r"^(?:final\s+)+", "", rest.strip())
        match = re.match(
            r"^(.*?)\s+([A-Za-z_$][\w$]*)$",
            rest,
            re.DOTALL,
        )
        if not match:
            raw_types.append("")
            continue
        raw_types.append(match.group(1).strip())
    return raw_types


def _request_param_fields(params: str) -> list[dict[str, str]]:
    fields: list[dict[str, str]] = []
    seen: set[str] = set()
    for segment in _split_top_level(params, ","):
        if "@RequestParam" not in segment and "RequestParam" not in segment:
            continue
        raw_name = ""
        for match in re.finditer(r"@RequestParam(?:\s*\(([^)]*)\))?", segment):
            args = match.group(1) or ""
            named = re.search(
                r'(?:name|value)\s*=\s*"([^"]+)"', args
            )
            if named:
                raw_name = named.group(1).strip()
            else:
                literal = re.search(r'"([^"]+)"', args)
                if literal:
                    raw_name = literal.group(1).strip()
        cleaned = re.sub(r"@[A-Za-z_$][\w$]*(?:\s*\([^)]*\))?", " ", segment)
        cleaned = re.sub(r"^(?:final\s+)+", "", cleaned.strip())
        m = re.match(r"^(.*?)\s+([A-Za-z_$][\w$]*)$", cleaned, re.DOTALL)
        if not m:
            continue
        type_name = m.group(1).strip()
        param_name = raw_name or m.group(2).strip()
        if param_name and param_name not in seen:
            seen.add(param_name)
            fields.append({"name": param_name, "type": type_name})
    return fields


def _normalize_body_type(raw_type: str) -> tuple[str, bool]:
    value = raw_type.strip()
    if not value:
        return "", True
    unsupported = False
    if "[" in value or "]" in value or "..." in value:
        unsupported = True
    if "<" in value or ">" in value:
        unsupported = True
    base = value.split("<", 1)[0].strip()
    base = base.split(".")[-1].strip()
    base = base.replace("$", ".")
    base = base.split(".")[-1]
    if base.endswith("[]"):
        base = base[:-2]
        unsupported = True
    if not base or not re.fullmatch(r"[A-Za-z_]\w*", base):
        return base or "", True
    if base.lower() in UNSUPPORTED_BODY_TYPES:
        unsupported = True
    return base, unsupported


def _find_top_level_brace(text: str, start: int) -> int:
    i = start
    length = len(text)
    while i < length:
        char = text[i]
        if char in ("'", '"'):
            i = _skip_quoted(text, i)
            continue
        if char == "{":
            return i
        if char in ";}":
            return -1
        i += 1
    return -1


def _find_top_level_char(text: str, target: str) -> int:
    depth = 0
    angle = 0
    bracket = 0
    i = 0
    length = len(text)
    while i < length:
        char = text[i]
        if char in ("'", '"'):
            i = _skip_quoted(text, i)
            continue
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif char == "<":
            angle += 1
        elif char == ">":
            angle = max(0, angle - 1)
        elif char == "[":
            bracket += 1
        elif char == "]":
            bracket = max(0, bracket - 1)
        elif (
            char == target
            and depth == 0
            and angle == 0
            and bracket == 0
        ):
            return i
        i += 1
    return -1


def _normalize_type_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _parse_field_declaration(segment: str) -> list[dict[str, str]]:
    text = segment.strip()
    if not text:
        return []
    while text.startswith("@"):
        annotation = _parse_annotation_at(text, 0)
        if not annotation or annotation[2] <= 0:
            break
        text = text[annotation[2] :].lstrip()
    equal_index = _find_top_level_char(text, "=")
    declaration = text if equal_index < 0 else text[:equal_index].strip()
    if not declaration:
        return []
    if any(token in declaration for token in "(){}"):
        return []
    modifiers: set[str] = set()
    while True:
        match = re.match(
            r"^(public|protected|private|static|final|transient|volatile|"
            r"abstract|native|synchronized)\b\s*",
            declaration,
        )
        if not match:
            break
        modifiers.add(match.group(1))
        declaration = declaration[match.end() :].lstrip()
    if "static" in modifiers or not declaration:
        return []
    parts = _split_top_level(declaration, ",")
    if not parts:
        return []
    first = parts[0].strip()
    while first.startswith("@"):
        annotation = _parse_annotation_at(first, 0)
        if not annotation or annotation[2] <= 0:
            break
        first = first[annotation[2] :].lstrip()
    first_match = re.match(r"^(.+?)\s+([A-Za-z_$][\w$]*)$", first, re.DOTALL)
    if not first_match:
        return []
    type_part = _normalize_type_text(first_match.group(1))
    if not type_part or "(" in type_part or ")" in type_part:
        return []
    names = [first_match.group(2)]
    for extra in parts[1:]:
        extra = extra.strip()
        if not extra:
            continue
        while extra.startswith("@"):
            annotation = _parse_annotation_at(extra, 0)
            if not annotation or annotation[2] <= 0:
                break
            extra = extra[annotation[2] :].lstrip()
        if re.fullmatch(r"[A-Za-z_$][\w$]*", extra):
            names.append(extra)
            continue
        extra_match = re.match(
            r"^(.+?)\s+([A-Za-z_$][\w$]*)$",
            extra,
            re.DOTALL,
        )
        if extra_match:
            type_part = _normalize_type_text(extra_match.group(1))
            names.append(extra_match.group(2))
    fields: list[dict[str, str]] = []
    for name in names:
        if name == "serialVersionUID":
            continue
        fields.append({"name": name, "type": type_part})
    return fields


def _extract_fields_from_body(
    clean: str,
    open_brace: int,
    close_brace: int,
) -> list[dict[str, str]]:
    fields: list[dict[str, str]] = []
    cursor = open_brace + 1
    while cursor < close_brace:
        char = clean[cursor]
        if char.isspace() or char == ";":
            cursor += 1
            continue
        if char == "@":
            annotation = _parse_annotation_at(clean, cursor)
            if annotation and annotation[2] > cursor:
                cursor = annotation[2]
                continue
            cursor += 1
            continue
        if char == "{":
            close = _find_matching(clean, cursor, "{", "}")
            cursor = close + 1 if close >= 0 else close_brace
            continue
        if char == "}":
            cursor += 1
            continue
        start = cursor
        scan = cursor
        paren = 0
        angle = 0
        bracket = 0
        stop = ""
        stop_index = scan
        while scan < close_brace:
            current = clean[scan]
            if current in ("'", '"'):
                scan = _skip_quoted(clean, scan)
                continue
            if current == "(":
                paren += 1
            elif current == ")":
                paren = max(0, paren - 1)
            elif current == "<":
                angle += 1
            elif current == ">":
                angle = max(0, angle - 1)
            elif current == "[":
                bracket += 1
            elif current == "]":
                bracket = max(0, bracket - 1)
            elif paren == 0 and angle == 0 and bracket == 0 and current in ";{}":
                stop = current
                stop_index = scan
                break
            scan += 1
        if not stop:
            break
        if stop == ";":
            fields.extend(_parse_field_declaration(clean[start:stop_index]))
            cursor = stop_index + 1
        elif stop == "{":
            close = _find_matching(clean, stop_index, "{", "}")
            cursor = close + 1 if close >= 0 else close_brace
        else:
            cursor = stop_index + 1
    return fields


def _parse_controller_annotations(
    text: str,
    *,
    repo_name: str,
    relative_path: str,
) -> list[dict[str, Any]]:
    clean = _mask_java_comments(text)
    class_match = CONTROLLER_CLASS_RE.search(clean)
    if not class_match:
        return []
    if not CONTROLLER_ANNOTATION_RE.search(clean[: class_match.start()]):
        return []
    class_name = class_match.group(1)
    prefix_paths, prefix_unresolved = _class_mapping_info(
        clean,
        class_match.start(),
    )
    class_brace = _find_top_level_brace(clean, class_match.end())
    if class_brace < 0:
        return []
    class_close = _find_matching(clean, class_brace, "{", "}")
    if class_close < 0:
        class_close = len(clean)
    candidates: list[dict[str, Any]] = []
    cursor = class_brace + 1
    depth = 1
    while cursor < class_close:
        char = clean[cursor]
        if char in ("'", '"'):
            cursor = _skip_quoted(clean, cursor)
            continue
        if char == "{":
            depth += 1
            cursor += 1
            continue
        if char == "}":
            depth -= 1
            cursor += 1
            continue
        if char == "@" and depth == 1:
            annotation = _parse_annotation_at(clean, cursor)
            if not annotation:
                cursor += 1
                continue
            name, args, annotation_end = annotation
            if name in {
                "PostMapping",
                "GetMapping",
                "PutMapping",
                "DeleteMapping",
                "PatchMapping",
                "RequestMapping",
            }:
                http_methods, paths, path_unresolved = _mapping_spec(name, args)
                method = _parse_method_after(
                    clean,
                    annotation_end,
                    class_close,
                )
                if method:
                    method_name, params = method
                    raw_types = _request_body_raw_types(params)
                    if len(raw_types) == 1:
                        body_type, body_unsupported = _normalize_body_type(
                            raw_types[0]
                        )
                    elif len(raw_types) > 1:
                        body_type, body_unsupported = "", True
                    else:
                        body_type, body_unsupported = "", False
                    param_fields = _request_param_fields(params)
                    line_number = text.count("\n", 0, cursor) + 1
                    for http_method in http_methods:
                        for prefix in prefix_paths or [""]:
                            for method_path in paths or [""]:
                                combined = _normalize_path(
                                    _join_path(prefix, method_path)
                                )
                                candidates.append(
                                    {
                                        "repo": repo_name,
                                        "sourcePath": relative_path,
                                        "line": line_number,
                                        "className": class_name,
                                        "methodName": method_name,
                                        "httpMethod": http_method,
                                        "path": combined,
                                        "bodyType": body_type if http_method != "GET" else "",
                                        "queryFields": param_fields,
                                        "_bodyUnsupported": body_unsupported and http_method != "GET",
                                        "_pathUnresolved": (
                                            prefix_unresolved or path_unresolved
                                        ),
                                    }
                                )
            cursor = max(annotation_end, cursor + 1)
            continue
        cursor += 1
    return candidates


def _index_java_types(snapshot: Path) -> dict[str, list[Path]]:
    index: dict[str, list[Path]] = {}
    for path in _walk_files(snapshot, (".java",)):
        if "/src/main/java/" not in path.as_posix():
            continue
        index.setdefault(path.stem, []).append(path)
    return index


def _extract_java_fields(
    snapshot: Path,
    type_name: str,
    type_index: Mapping[str, list[Path]],
    *,
    visited: set[str] | None = None,
) -> list[dict[str, str]]:
    simple = type_name.split("<", 1)[0].split(".")[-1].replace("$", ".")
    simple = simple.split(".")[-1].strip()
    if not simple or simple.lower() in UNSUPPORTED_BODY_TYPES:
        return []
    visited = visited or set()
    if simple in visited:
        return []
    visited.add(simple)
    paths = type_index.get(simple) or []
    if len(paths) != 1:
        return []
    text = paths[0].read_text(encoding="utf-8", errors="replace")
    clean = _mask_java_comments(text)
    class_match = re.search(
        r"\bclass\s+" + re.escape(simple) + r"\b",
        clean,
    )
    if not class_match:
        return []
    if re.match(r"\s*<", clean[class_match.end() :]):
        return []
    brace = _find_top_level_brace(clean, class_match.end())
    if brace < 0:
        return []
    close = _find_matching(clean, brace, "{", "}")
    if close < 0:
        return []
    header = clean[class_match.end() : brace]
    if re.search(
        r"\bimplements\b[\s\S]*\b(?:List|Set|Collection|Map|Iterable|Queue|Deque)\b",
        header,
    ):
        return []
    fields = _extract_fields_from_body(clean, brace, close)
    extends_match = EXTENDS_RE.search(header)
    if extends_match:
        parent = extends_match.group(1).split(".")[-1]
        if parent != "Object" and parent not in visited:
            parent_paths = type_index.get(parent) or []
            if len(parent_paths) != 1:
                return []
            existing = {field["name"] for field in fields}
            for item in _extract_java_fields(
                snapshot,
                parent,
                type_index,
                visited=visited,
            ):
                if item["name"] not in existing:
                    existing.add(item["name"])
                    fields.append(item)
    return fields


def _corroboration_sources(
    business_snapshots: Sequence[Path],
    sekeuitest_snapshot: Path,
) -> set[str]:
    paths: set[str] = set()
    for snapshot in business_snapshots:
        root = snapshot / "src"
        for path in _walk_files(root, (".js", ".jsx", ".ts", ".tsx", ".vue")):
            text = path.read_text(encoding="utf-8", errors="replace")
            for match in URL_LITERAL_RE.finditer(text):
                paths.add(_normalize_path(match.group(1)))
    for base_name in ("testcase_api_ai", "testcase_web_ai", "testcase_mobile_ai", "util"):
        root = sekeuitest_snapshot / base_name
        for path in _walk_files(root, (".py",)):
            text = path.read_text(encoding="utf-8", errors="replace")
            for match in URL_LITERAL_RE.finditer(text):
                paths.add(_normalize_path(match.group(1)))
    return paths


def _blocked_namespace(segments: Sequence[str]) -> bool:
    for prefix in BLOCKED_NAMESPACE_PREFIXES:
        if tuple(segments[: len(prefix)]) == prefix:
            return True
    return False


def _fields_unresolved(fields: Sequence[Mapping[str, str]]) -> bool:
    if not fields:
        return True
    for field in fields:
        if not isinstance(field, Mapping):
            return True
        name = str(field.get("name") or "").strip()
        type_name = str(field.get("type") or "").strip()
        if not name or not type_name:
            return True
        if re.search(r"(?:^|[<,\s])([A-Z])(?:[>,\s]|$)", type_name):
            return True
        base = type_name.split("<", 1)[0].split(".")[-1].strip().lower()
        if base in {
            "object",
            "map",
            "hashmap",
            "jsonobject",
            "jsonnode",
            "jsonarray",
        }:
            return True
    return False


def _classification(
    candidate: Mapping[str, Any],
    fields: Sequence[Mapping[str, str]],
    corroborated_paths: set[str],
) -> tuple[str, list[str]]:
    path = str(candidate.get("path") or "")
    method_http = str(candidate.get("httpMethod") or "POST").upper()
    method_name = str(candidate.get("methodName") or "")
    class_name = str(candidate.get("className") or "")
    intent = classify_api_intent(method_http, path, method_name)
    hardline_reason = hardline_block_reason(
        method_http,
        path,
        class_name=class_name,
        method_name=method_name,
    )
    reasons: list[str] = []
    if hardline_reason:
        reasons.append(hardline_reason)
    if (
        bool(candidate.get("_pathUnresolved"))
        or "${" in path
        or "#{" in path
        or "*" in path
    ):
        reasons.append("UNRESOLVED_ROUTE_PATH")
    return intent, list(dict.fromkeys(reasons))


def discover_api_capabilities(
    manifest: Mapping[str, Any],
    sekeuitest_snapshot: Path,
    environment: TcEnvironment,
) -> dict[str, Any]:
    business_repo_infos = [
        repo
        for repo in manifest.get("repos") or []
        if isinstance(repo, dict)
        and not repo.get("is_document_repo")
        and Path(str(repo.get("snapshot_path") or "")).is_dir()
    ]
    business_snapshots = [
        Path(str(repo["snapshot_path"])) for repo in business_repo_infos
    ]
    corroborated_paths = _corroboration_sources(
        business_snapshots,
        sekeuitest_snapshot,
    )
    type_indexes = {
        str(repo.get("name") or ""): _index_java_types(
            Path(str(repo["snapshot_path"]))
        )
        for repo in business_repo_infos
    }
    raw_candidates: list[dict[str, Any]] = []
    seen_candidates: set[tuple[Any, ...]] = set()
    for repo in business_repo_infos:
        repo_name = str(repo.get("name") or "")
        snapshot = Path(str(repo["snapshot_path"]))
        for path in _walk_files(snapshot, ("Controller.java",)):
            if "/src/main/java/" not in path.as_posix():
                continue
            relative = path.relative_to(snapshot).as_posix()
            text = path.read_text(encoding="utf-8", errors="replace")
            for candidate in _parse_controller_annotations(
                text,
                repo_name=repo_name,
                relative_path=relative,
            ):
                identity = (
                    candidate["repo"],
                    candidate["sourcePath"],
                    candidate["line"],
                    candidate["className"],
                    candidate["methodName"],
                    candidate["path"],
                    candidate["bodyType"],
                )
                if identity in seen_candidates:
                    continue
                seen_candidates.add(identity)
                raw_candidates.append(candidate)

    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for candidate in raw_candidates:
        grouped.setdefault(
            (candidate["httpMethod"], candidate["path"]),
            [],
        ).append(candidate)

    capabilities: list[dict[str, Any]] = []
    for (method, path), group in sorted(grouped.items()):
        candidate = group[0]
        snapshot = next(
            (
                Path(str(repo["snapshot_path"]))
                for repo in business_repo_infos
                if repo.get("name") == candidate["repo"]
            ),
            Path(),
        )
        fields = _extract_java_fields(
            snapshot,
            str(candidate.get("bodyType") or ""),
            type_indexes.get(candidate["repo"], {}),
        )
        query_fields = [
            dict(item)
            for item in candidate.get("queryFields") or []
            if isinstance(item, Mapping)
        ]
        intent, reasons = _classification(candidate, fields, corroborated_paths)
        reasons = list(dict.fromkeys(reasons))
        source = {
            "repo": candidate["repo"],
            "path": candidate["sourcePath"],
            "line": candidate["line"],
            "className": candidate["className"],
            "methodName": candidate["methodName"],
        }
        capability = {
            "id": f"{method} {path}",
            "method": method,
            "path": path,
            "intent": intent,
            "terminal": intent in {"cancel", "delete"},
            "allowed": not reasons,
            "reasons": reasons,
            "bodyType": candidate.get("bodyType") or "",
            "fields": fields,
            "queryFields": query_fields,
            "corroborated": path in corroborated_paths,
            "source": source,
        }
        capabilities.append(capability)

    allowed = [item for item in capabilities if item["allowed"]]
    binding = {
        "snapshotShas": {
            str(repo.get("name") or ""): str(repo.get("snapshot_sha") or "")
            for repo in manifest.get("repos") or []
            if isinstance(repo, dict) and str(repo.get("name") or "")
        },
        "profile": environment.profile,
        "webOrigin": environment.web_origin,
        "appOrigin": environment.app_origin,
        "companyName": environment.company_name,
    }
    return {
        "schemaVersion": "6.0",
        "profile": environment.profile,
        "environment": {
            "webOrigin": environment.web_origin,
            "appOrigin": environment.app_origin,
            "companyName": environment.company_name,
        },
        "binding": binding,
        "policy": "test-env-business-open-nonbusiness-hardline",
        "candidateCount": len(capabilities),
        "allowedCount": len(allowed),
        "allowed": allowed,
        "blocked": [item for item in capabilities if not item["allowed"]],
    }


def capability_index(manifest: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        str(item["id"]): dict(item)
        for item in manifest.get("allowed") or []
        if isinstance(item, dict) and item.get("id")
    }


def _canonical_allowed_entries(manifest: Mapping[str, Any]) -> list[str] | None:
    allowed = manifest.get("allowed")
    if not isinstance(allowed, list):
        return None
    entries: list[str] = []
    for item in allowed:
        if not isinstance(item, Mapping):
            return None
        entries.append(json.dumps(dict(item), ensure_ascii=False, sort_keys=True))
    return sorted(entries)


def verify_capability_manifest(
    stored: Mapping[str, Any],
    fresh: Mapping[str, Any],
) -> list[str]:
    if not isinstance(stored, Mapping) or not isinstance(fresh, Mapping):
        return ["TC_API_CAPABILITIES_INVALID：能力清单必须是对象。"]
    errors: list[str] = []
    if stored.get("binding") != fresh.get("binding"):
        errors.append(
            "TC_API_CAPABILITIES_STALE：能力清单绑定的快照或测试环境已变化，请重新运行 discover-api。"
        )
    stored_allowed = _canonical_allowed_entries(stored)
    fresh_allowed = _canonical_allowed_entries(fresh)
    stored_count = stored.get("allowedCount")
    fresh_count = fresh.get("allowedCount")
    counts_valid = (
        isinstance(stored_count, int)
        and not isinstance(stored_count, bool)
        and isinstance(fresh_count, int)
        and not isinstance(fresh_count, bool)
        and stored_allowed is not None
        and fresh_allowed is not None
        and stored_count == len(stored_allowed)
        and fresh_count == len(fresh_allowed)
    )
    if (
        stored_allowed is None
        or fresh_allowed is None
        or stored_allowed != fresh_allowed
        or not counts_valid
        or stored_count != fresh_count
    ):
        errors.append(
            "TC_API_CAPABILITIES_STALE：允许能力清单与重新计算结果不一致，请重新运行 discover-api。"
        )
    stored_blocked = stored.get("blocked")
    fresh_blocked = fresh.get("blocked")
    if isinstance(stored_blocked, list) and isinstance(fresh_blocked, list):
        stored_b = sorted(json.dumps(dict(x), ensure_ascii=False, sort_keys=True) for x in stored_blocked if isinstance(x, Mapping))
        fresh_b = sorted(json.dumps(dict(x), ensure_ascii=False, sort_keys=True) for x in fresh_blocked if isinstance(x, Mapping))
        if stored_b != fresh_b:
            errors.append(
                "TC_API_CAPABILITIES_STALE：禁用能力清单与重新计算结果不一致，请重新运行 discover-api。"
            )
    return errors


def summarize_capability_manifest(manifest: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "candidateCount": int(manifest.get("candidateCount") or 0),
        "allowedCount": int(manifest.get("allowedCount") or 0),
        "blockedCount": len(manifest.get("blocked") or []),
        "environment": manifest.get("environment") or {},
        "policy": manifest.get("policy"),
    }
