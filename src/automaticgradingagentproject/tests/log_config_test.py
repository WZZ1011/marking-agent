import asyncio
import io
import json
import logging
import re
from datetime import datetime

import pytest

from automaticgradingagentproject.core import log_config
from automaticgradingagentproject.core.log_config import (
    AccessLogMiddleware,
    RequestIdMiddleware,
    bind_request_id,
    reset_request_id,
    setup_logging,
)

_LOGGER_NAMES = (
    "automaticgradingagentproject",
    "uvicorn.access",
    "httpx",
    "httpcore",
    "openai",
    "sqlalchemy",
)


@pytest.fixture(autouse=True)
def _restore_logging():
    loggers = [logging.getLogger()] + [
        logging.getLogger(name) for name in _LOGGER_NAMES
    ]
    snapshot = [
        (logger, logger.level, logger.propagate, logger.disabled, list(logger.handlers))
        for logger in loggers
    ]
    yield
    for logger, level, propagate, disabled, handlers in snapshot:
        logger.setLevel(level)
        logger.propagate = propagate
        logger.disabled = disabled
        logger.handlers = handlers


def _http_scope(
    headers: list[tuple[bytes, bytes]] | None = None,
    *,
    method: str = "GET",
    path: str = "/",
    query_string: bytes = b"",
    client: tuple[str, int] = ("127.0.0.1", 12345),
) -> dict:
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("latin-1"),
        "query_string": query_string,
        "root_path": "",
        "headers": headers or [],
        "client": client,
        "server": ("testserver", 80),
    }


async def _call_middleware(
    logger: logging.Logger, headers: list[tuple[bytes, bytes]]
) -> dict[str, str]:
    async def inner_app(scope, receive, send):
        logger.info("inside request")
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/plain")],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    messages: list[dict] = []

    async def send(message: dict):
        messages.append(message)

    middleware = RequestIdMiddleware(inner_app)
    await middleware(_http_scope(headers), receive, send)

    start = next(m for m in messages if m["type"] == "http.response.start")
    return {
        key.decode("latin-1").lower(): value.decode("latin-1")
        for key, value in start["headers"]
    }


async def _call_access_chain(
    inner_app,
    headers: list[tuple[bytes, bytes]] | None = None,
    **scope_kwargs,
) -> dict[str, str]:
    messages: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict):
        messages.append(message)

    middleware = RequestIdMiddleware(AccessLogMiddleware(inner_app))
    await middleware(_http_scope(headers, **scope_kwargs), receive, send)

    start = next(m for m in messages if m["type"] == "http.response.start")
    return {
        key.decode("latin-1").lower(): value.decode("latin-1")
        for key, value in start["headers"]
    }


@pytest.mark.parametrize(
    ("env_name", "bad_value"),
    [
        ("LOG_LEVEL", "TRACE"),
        ("LOG_LEVEL", ""),
        ("LOG_FORMAT", "yaml"),
        ("LOG_FORMAT", ""),
    ],
)
def test_setup_logging_rejects_invalid_env(monkeypatch, env_name, bad_value):
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    monkeypatch.setenv("LOG_FORMAT", "text")
    monkeypatch.setenv(env_name, bad_value)

    with pytest.raises(ValueError) as exc_info:
        setup_logging()

    message = str(exc_info.value)
    assert env_name in message
    assert repr(bad_value) in message


def test_setup_logging_accepts_normalized_values(monkeypatch, capsys):
    monkeypatch.setenv("LOG_LEVEL", " debug ")
    monkeypatch.setenv("LOG_FORMAT", " JSON ")
    setup_logging()

    logging.getLogger("automaticgradingagentproject.tests.normalized").debug("调试")
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]

    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["level"] == "DEBUG"
    assert entry["msg"] == "调试"


def test_json_output_fields_extras_and_exception(monkeypatch, capsys):
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("LOG_FORMAT", "json")
    setup_logging()
    logger = logging.getLogger("automaticgradingagentproject.tests.log_config")

    token = bind_request_id("req-json")
    try:
        logger.info(
            "hello",
            extra={
                "biz_id": 7,
                "level": "FAKE",
                "logger": "fake",
                "ts": "fake",
                "request_id": "forged",
            },
        )
    finally:
        reset_request_id(token)

    try:
        raise RuntimeError("boom")
    except RuntimeError:
        logger.exception("失败")

    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 2

    first = json.loads(lines[0])
    assert first["level"] == "INFO"
    assert first["logger"] == "automaticgradingagentproject.tests.log_config"
    assert first["request_id"] == "req-json"
    assert first["msg"] == "hello"
    assert first["biz_id"] == 7
    parsed_ts = datetime.fromisoformat(first["ts"])
    assert parsed_ts.tzinfo is not None
    assert "." in first["ts"]
    for key in ("levelname", "pathname", "args", "created", "name", "taskName"):
        assert key not in first

    second = json.loads(lines[1])
    assert second["request_id"] == "-"
    assert "RuntimeError: boom" in second["exc"]


def test_json_output_includes_stack_info(monkeypatch, capsys):
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    monkeypatch.setenv("LOG_FORMAT", "json")
    setup_logging()

    logging.getLogger("automaticgradingagentproject.tests.stack").info(
        "stack", stack_info=True
    )
    entry = json.loads(capsys.readouterr().out.strip())

    assert "Stack (most recent call last)" in entry["stack"]


def test_text_output_uses_request_id_and_setup_is_repeatable(monkeypatch, capsys):
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    monkeypatch.setenv("LOG_FORMAT", "text")
    setup_logging()
    setup_logging()
    logger = logging.getLogger("automaticgradingagentproject.tests.text")

    logger.info("before")
    token = bind_request_id("req-123")
    try:
        logger.info("during")
    finally:
        reset_request_id(token)
    logger.info("after")

    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 3
    assert "before" in lines[0] and "[-]" in lines[0]
    assert "during" in lines[1] and "[req-123]" in lines[1]
    assert "after" in lines[2] and "[-]" in lines[2]


def test_request_id_middleware_reuses_valid_header_and_generates_for_invalid(
    monkeypatch, capsys
):
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    monkeypatch.setenv("LOG_FORMAT", "text")
    setup_logging()
    logger = logging.getLogger("automaticgradingagentproject.tests.middleware")

    response_headers = asyncio.run(
        _call_middleware(logger, [(b"x-request-id", b"client-123")])
    )
    assert response_headers["x-request-id"] == "client-123"
    logger.info("outside")
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 2
    assert "inside request" in lines[0] and "[client-123]" in lines[0]
    assert "outside" in lines[1] and "[-]" in lines[1]

    response_headers = asyncio.run(
        _call_middleware(logger, [(b"x-request-id", b"bad id")])
    )
    generated = response_headers["x-request-id"]
    assert re.fullmatch(r"[0-9a-f]{32}", generated)
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    assert "inside request" in lines[0] and f"[{generated}]" in lines[0]

    logger.info("after invalid")
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    assert "[-]" in lines[0]


def test_request_id_middleware_passes_through_non_http_scope():
    called: list[str] = []

    async def inner_app(scope, receive, send):
        called.append(scope["type"])

    async def receive():
        return {"type": "lifespan.startup"}

    async def send(message):
        raise AssertionError(f"不应发送消息：{message}")

    middleware = RequestIdMiddleware(inner_app)
    asyncio.run(
        middleware({"type": "lifespan", "asgi": {"version": "3.0"}}, receive, send)
    )

    assert called == ["lifespan"]


def test_access_log_middleware_json_fields_and_request_id(monkeypatch, capsys):
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    monkeypatch.setenv("LOG_FORMAT", "json")
    setup_logging()
    ticks = iter([10.0, 10.5])
    monkeypatch.setattr(log_config.time, "perf_counter", lambda: next(ticks))

    async def inner_app(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 201,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": b"{}"})

    response_headers = asyncio.run(
        _call_access_chain(
            inner_app,
            headers=[(b"x-request-id", b"client-123")],
            method="POST",
            path="/marking/export_results",
            query_string=b"token=secret",
            client=("10.0.0.1", 54321),
        )
    )

    assert response_headers["x-request-id"] == "client-123"
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    assert "token=secret" not in lines[0]
    entry = json.loads(lines[0])
    assert entry["level"] == "INFO"
    assert entry["logger"] == "automaticgradingagentproject.access"
    assert entry["request_id"] == "client-123"
    assert entry["msg"] == "10.0.0.1 POST /marking/export_results 201 500.00ms"
    assert entry["method"] == "POST"
    assert entry["path"] == "/marking/export_results"
    assert entry["status"] == 201
    assert entry["duration_ms"] == 500.0
    assert entry["client_ip"] == "10.0.0.1"
    assert "query" not in entry


def test_access_log_middleware_exception_logs_error_and_reraises(monkeypatch, capsys):
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    monkeypatch.setenv("LOG_FORMAT", "json")
    setup_logging()
    ticks = iter([20.0, 20.25])
    monkeypatch.setattr(log_config.time, "perf_counter", lambda: next(ticks))

    async def inner_app(scope, receive, send):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(
            _call_access_chain(
                inner_app,
                headers=[(b"x-request-id", b"req-err")],
                method="POST",
                path="/agent/one_click_marking",
            )
        )

    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["level"] == "ERROR"
    assert entry["logger"] == "automaticgradingagentproject.access"
    assert entry["request_id"] == "req-err"
    assert entry["status"] == 500
    assert entry["duration_ms"] == 250.0
    assert entry["method"] == "POST"
    assert entry["path"] == "/agent/one_click_marking"
    assert "RuntimeError: boom" in entry["exc"]


def test_access_log_middleware_text_format_and_non_http_passthrough(
    monkeypatch, capsys
):
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    monkeypatch.setenv("LOG_FORMAT", "text")
    setup_logging()
    ticks = iter([30.0, 30.5])
    monkeypatch.setattr(log_config.time, "perf_counter", lambda: next(ticks))

    async def inner_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    asyncio.run(
        _call_access_chain(
            inner_app,
            headers=[(b"x-request-id", b"req-1")],
            path="/ping",
        )
    )

    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    assert (
        "INFO automaticgradingagentproject.access [req-1] "
        "127.0.0.1 GET /ping 200 500.00ms" in lines[0]
    )

    called: list[str] = []

    async def lifespan_app(scope, receive, send):
        called.append(scope["type"])

    async def receive():
        return {"type": "lifespan.startup"}

    async def send(message):
        raise AssertionError(f"不应发送消息：{message}")

    asyncio.run(
        RequestIdMiddleware(AccessLogMiddleware(lifespan_app))(
            {"type": "lifespan", "asgi": {"version": "3.0"}}, receive, send
        )
    )

    assert called == ["lifespan"]
    assert capsys.readouterr().out == ""


def test_setup_logging_silences_uvicorn_access(monkeypatch, capsys):
    uvicorn_access = logging.getLogger("uvicorn.access")
    captured = io.StringIO()
    uvicorn_access.handlers = [logging.StreamHandler(captured)]
    uvicorn_access.setLevel(logging.INFO)
    uvicorn_access.propagate = False

    monkeypatch.setenv("LOG_LEVEL", "INFO")
    monkeypatch.setenv("LOG_FORMAT", "text")
    setup_logging()

    uvicorn_access.info('127.0.0.1:12345 - "GET /docs HTTP/1.1" 200')

    assert captured.getvalue() == ""
    assert capsys.readouterr().out == ""
    assert uvicorn_access.level == logging.WARNING
    assert uvicorn_access.handlers == []
    assert uvicorn_access.propagate is False
