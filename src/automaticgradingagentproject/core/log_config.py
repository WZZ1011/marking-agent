"""应用统一日志配置：环境变量校验、文本/JSON 输出与 request_id 上下文。"""

import json
import logging
import logging.config
import os
import time
from contextvars import ContextVar, Token
from datetime import datetime
from uuid import uuid4

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
_FORMATS = {"text", "json"}
_REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID_MAX_LENGTH = 64
_REQUEST_ID_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
)

_request_id_var: ContextVar[str] = ContextVar("request_id", default="-")
_ACCESS_LOGGER_NAME = "automaticgradingagentproject.access"
_access_logger = logging.getLogger(_ACCESS_LOGGER_NAME)


def bind_request_id(request_id: str | None = None) -> Token[str]:
    """绑定当前上下文的 request_id；未提供时生成新的 UUID 十六进制串。"""
    return _request_id_var.set(request_id or uuid4().hex)


def reset_request_id(token: Token[str]) -> None:
    _request_id_var.reset(token)


def _is_valid_request_id(value: str) -> bool:
    """只接受短 ASCII 标识，避免换行等字符注入日志或响应头。"""
    return bool(value) and len(value) <= _REQUEST_ID_MAX_LENGTH and all(
        ch in _REQUEST_ID_CHARS for ch in value
    )


class RequestIdFilter(logging.Filter):
    """给每条日志注入当前上下文的 request_id，默认 '-'。"""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = _request_id_var.get()
        return True


class JsonFormatter(logging.Formatter):
    _STD = set(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {
        "message",
        "asctime",
        "request_id",
    }

    def format(self, record: logging.LogRecord) -> str:
        # 先放 extra 字段，再用固定字段覆盖，禁止 extra 篡改核心字段。
        data = {k: v for k, v in record.__dict__.items() if k not in self._STD}
        ts = datetime.fromtimestamp(record.created).astimezone().isoformat(
            timespec="milliseconds"
        )
        data.update(
            {
                "ts": ts,
                "level": record.levelname,
                "logger": record.name,
                "request_id": getattr(record, "request_id", _request_id_var.get()),
                "msg": record.getMessage(),
            }
        )
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        if record.stack_info:
            data["stack"] = self.formatStack(record.stack_info)
        return json.dumps(data, ensure_ascii=False, default=str)


class RequestIdMiddleware:
    """纯 ASGI 中间件（不继承 BaseHTTPMiddleware）：绑定 request_id 并写入响应头。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = (Headers(scope=scope).get(_REQUEST_ID_HEADER) or "").strip()
        request_id = incoming if _is_valid_request_id(incoming) else uuid4().hex
        token = bind_request_id(request_id)

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[_REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            reset_request_id(token)


class AccessLogMiddleware:
    """纯 ASGI 访问日志中间件：必须位于 RequestIdMiddleware 内层才能带上 request_id。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        status_code = 500
        method = scope.get("method", "-")
        path = scope.get("path", "-")
        client = scope.get("client")
        client_ip = client[0] if client else "-"

        async def send_with_status(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        def _emit(level: int, exc_info: bool = False) -> None:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            _access_logger.log(
                level,
                "%s %s %s %s %.2fms",
                client_ip,
                method,
                path,
                status_code,
                duration_ms,
                extra={
                    "method": method,
                    "path": path,
                    "status": status_code,
                    "duration_ms": duration_ms,
                    "client_ip": client_ip,
                },
                exc_info=exc_info,
            )

        try:
            await self.app(scope, receive, send_with_status)
        except Exception:
            _emit(logging.ERROR, exc_info=True)
            raise
        _emit(logging.INFO)


def setup_logging() -> None:
    raw_level = os.getenv("LOG_LEVEL", "INFO").strip().upper()
    if raw_level not in _LEVELS:
        raise ValueError(
            f"LOG_LEVEL 必须是 {sorted(_LEVELS)} 之一，当前值：{os.getenv('LOG_LEVEL')!r}"
        )
    fmt_name = os.getenv("LOG_FORMAT", "text").strip().lower()
    if fmt_name not in _FORMATS:
        raise ValueError(
            f"LOG_FORMAT 必须是 text/json，当前值：{os.getenv('LOG_FORMAT')!r}"
        )

    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "filters": {"req": {"()": RequestIdFilter}},
            "formatters": {
                "text": {
                    "format": "%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s"
                },
                "json": {"()": JsonFormatter},
            },
            "handlers": {
                "out": {
                    "class": "logging.StreamHandler",
                    "stream": "ext://sys.stdout",
                    "formatter": fmt_name,
                    "filters": ["req"],
                }
            },
            "root": {"level": "WARNING", "handlers": ["out"]},
            "loggers": {
                "automaticgradingagentproject": {
                    "level": raw_level,
                    "handlers": ["out"],
                    "propagate": False,
                },
                "uvicorn.access": {
                    "level": "WARNING",
                    "handlers": [],
                    "propagate": False,
                },
                "httpx": {"level": "WARNING"},
                "httpcore": {"level": "WARNING"},
                "openai": {"level": "WARNING"},
                "sqlalchemy": {"level": "WARNING"},
            },
        }
    )
