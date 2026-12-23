"""本地服务安全边界：Host/Origin 校验、进程级共享密钥鉴权与日志脱敏。"""

from __future__ import annotations

import logging
import re
import secrets
from urllib.parse import urlparse

from fastapi import Request, WebSocket

_ALLOWED_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1", "testserver"})
_LOCAL_ORIGIN_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})

_WS_AUTH_PREFIX = "uphone-auth."

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"((?:apiToken|token)=)([^&\s\"'<>]+)", re.IGNORECASE), r"\1***"),
    (re.compile(r"(X-(?:Uphone|Shutdown)-Token\s*[:=]\s*)([^\s,;\"']+)", re.IGNORECASE), r"\1***"),
    (re.compile(r"(\binput\s+text\s+)([^\s\"']+|\".*?\"|'.*?')", re.IGNORECASE), r"\1***"),
)


def validate_cors_origins(origins: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """禁止在开启凭据的本地服务中使用通配符 ``*`` 作为 CORS 白名单。"""
    cleaned: list[str] = []
    for raw in origins:
        item = str(raw).strip()
        if not item:
            continue
        if item == "*":
            raise ValueError("安全限制：UPHONE_CORS_ORIGINS 不允许包含通配符 '*'")
        cleaned.append(item)
    return tuple(cleaned)


def _parse_host_header(host_header: str | None) -> str:
    if not host_header:
        return ""
    raw = host_header.strip().lower()
    if not raw:
        return ""
    if raw.startswith("["):
        end = raw.find("]")
        return raw[1:end] if end > 1 else ""
    if ":" in raw:
        return raw.split(":", 1)[0]
    return raw


def is_allowed_host(host_header: str | None) -> bool:
    """仅允许本机回环 Host（防止公网域名 DNS Rebinding 访问本机端口）。"""
    host = _parse_host_header(host_header)
    return host in _ALLOWED_HOSTS


def is_allowed_origin(origin_header: str | None, cors_origins: tuple[str, ...] = ()) -> bool:
    """校验浏览器 Origin：无 Origin 的本地客户端放行；有 Origin 时仅允许本机回环或显式白名单。"""
    if not origin_header or not origin_header.strip():
        return True
    raw = origin_header.strip()
    if raw in cors_origins:
        return True
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    host = (parsed.hostname or "").lower()
    return host in _LOCAL_ORIGIN_HOSTS


def verify_api_token(provided: str | None, expected: str) -> bool:
    """常量时间比对进程级共享密钥；未配置密钥（开发/单测默认）时放行。"""
    if not expected:
        return True
    if not provided:
        return False
    return secrets.compare_digest(provided, expected)


def extract_http_api_token(request: Request) -> str | None:
    """提取 HTTP 主控鉴权密钥（优先 ``X-Uphone-Token``，截图标签允许 ``?apiToken=``）。"""
    header = request.headers.get("X-Uphone-Token", "").strip()
    if header:
        return header
    if request.method == "GET" and request.url.path.endswith("/screenshot"):
        query_token = request.query_params.get("apiToken", "").strip()
        if query_token:
            return query_token
    return None


def extract_ws_api_token(websocket: WebSocket) -> tuple[str | None, str | None]:
    """提取 WebSocket 主控鉴权密钥及需要回显的 ``Sec-WebSocket-Protocol``。"""
    header = websocket.headers.get("X-Uphone-Token", "").strip()
    if header:
        return header, None

    raw_proto = websocket.headers.get("sec-websocket-protocol", "")
    if raw_proto:
        for item in (part.strip() for part in raw_proto.split(",")):
            if item.startswith(_WS_AUTH_PREFIX) and len(item) > len(_WS_AUTH_PREFIX):
                return item[len(_WS_AUTH_PREFIX) :], item

    query_token = websocket.query_params.get("apiToken", "").strip()
    if query_token:
        return query_token, None
    return None, None


def redact_secrets(text: str) -> str:
    """脱敏日志或异常中的访问令牌与明文输入口令。"""
    result = text
    for pattern, repl in _SECRET_PATTERNS:
        result = pattern.sub(repl, result)
    return result


class SecretRedactingFilter(logging.Filter):
    """全局日志脱敏过滤器，确保 token/密码不写入 stdout 或 desktop.log。

    保留 ``record.args`` 结构（例如 Uvicorn ``AccessFormatter`` 所需的 5 元组），
    避免清空 ``args`` 触发 ``ValueError: not enough values to unpack``。
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if record.name == "uvicorn.access" and isinstance(record.args, tuple) and record.args:
                record.args = tuple(
                    redact_secrets(arg) if isinstance(arg, str) else arg for arg in record.args
                )
                return True
            rendered = record.getMessage()
            redacted = redact_secrets(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
        except Exception:
            pass
        return True
