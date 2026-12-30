"""The read-only HTTP API on 127.0.0.1 (API)."""

from __future__ import annotations

import json
import re
import socketserver
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from mirror import __version__
from mirror.core.context import Context
from mirror.core.disk import DiskMeter
from mirror.core.errors import ConfigError, MirrorError
from mirror.core.source import Source
from mirror.core.timeutil import utc_iso

BIND_ADDRESS = "127.0.0.1"
_PREFIX = "/api/v1/"
_RUN_ID = re.compile(r"(metadata-)?[0-9]{8}T[0-9]{6}Z(-[0-9]+)?")
_RUN_KINDS = ("sync", "metadata")
_MAX_DRAINED_BODY = 64 * 1024


@dataclass(frozen=True)
class ApiResult:
    status: int
    body: dict[str, Any]
    headers: Mapping[str, str] = field(default_factory=dict)


@dataclass
class ApiState:
    ctx: Context
    sources: Mapping[str, Source]
    configs: Mapping[str, Path]
    disk: DiskMeter
    started: datetime
    port: int
    scheduler_enabled: bool


def error(status: int, code: str, message: str) -> ApiResult:
    return ApiResult(status, {"error": {"code": code, "message": message}})


def handle(state: ApiState, method: str, target: str, host: str | None) -> ApiResult:
    """Route and answer one request. Reads only; starts no sync, `gh` or `git`."""
    allowed = (f"127.0.0.1:{state.port}", f"localhost:{state.port}")
    if host is None or host.lower() not in allowed:
        return error(403, "forbidden_host", f"the Host header must be {' or '.join(allowed)}")
    if method not in ("GET", "HEAD"):
        refused = error(405, "method_not_allowed", "only GET and HEAD are allowed")
        return ApiResult(refused.status, refused.body, {"Allow": "GET, HEAD"})
    path, _, query_text = target.partition("?")
    query = {k: v[-1] for k, v in parse_qs(query_text, keep_blank_values=True).items()}
    try:
        return _route(state, path, query)
    except ConfigError as exc:
        return error(409, "not_configured", str(exc))
    except MirrorError as exc:
        return error(500, "internal_error", str(exc))
    except Exception as exc:
        # The details stay in the daemon's log: a response must never carry anything unplanned.
        state.ctx.error(f"request {path}: {type(exc).__name__}: {exc}")
        return error(500, "internal_error", "internal error")


def _route(state: ApiState, path: str, query: dict[str, str]) -> ApiResult:
    parts = path[len(_PREFIX) :].split("/") if path.startswith(_PREFIX) else []
    if parts == ["status"]:
        from mirror.cli import all_status

        return ApiResult(200, all_status(state.ctx, state.configs, disk=state.disk))
    if parts == ["health"]:
        return _health(state)
    if parts == ["sources"]:
        return _sources(state)
    if len(parts) >= 3 and parts[0] == "sources":
        source = state.sources.get(parts[1])
        if source is None:
            return error(404, "not_found", f"unknown source: {parts[1]}")
        rest = parts[2:]
        if rest == ["status"]:
            return ApiResult(200, _source_status(state, source))
        if rest == ["runs"]:
            return _runs(state, source, query)
        if len(rest) == 2 and rest[0] == "runs":
            return _run(state, source, rest[1])
        if len(rest) == 1 and rest[0] in source.item_kinds:
            return _items(state, source, rest[0], query)
    return error(404, "not_found", f"unknown path: {path}")


def _health(state: ApiState) -> ApiResult:
    uptime = (state.ctx.clock.now() - state.started).total_seconds()
    return ApiResult(
        200,
        {
            "ok": True,
            "version": __version__,
            "pid": state.ctx.pid,
            "started": utc_iso(state.started),
            "uptime_seconds": round(max(0.0, uptime), 1),
            "scheduler": state.scheduler_enabled,
        },
    )


def _find_config(state: ApiState, source: Source) -> Path | None:
    return source.find_config(state.ctx, state.configs.get(source.name))


def _source_status(state: ApiState, source: Source) -> dict[str, Any]:
    return source.status(state.ctx, _find_config(state, source), disk=state.disk)


def _sources(state: ApiState) -> ApiResult:
    listed = []
    for name, source in sorted(state.sources.items()):
        status = _source_status(state, source)
        listed.append(
            {
                "name": name,
                "title": source.title,
                "configured": status.get("configured"),
                "config_path": status.get("config_path"),
                "config_error": status.get("config_error"),
                "status_url": f"{_PREFIX}sources/{name}/status",
            }
        )
    return ApiResult(200, {"sources": listed})


def _require_config(state: ApiState, source: Source) -> Path:
    path = _find_config(state, source)
    if path is None:
        raise ConfigError(f"{source.name} is not configured")
    return path


def _runs(state: ApiState, source: Source, query: dict[str, str]) -> ApiResult:
    text = query.get("limit", "20")
    limit = int(text) if re.fullmatch(r"[0-9]{1,9}", text) else 0
    if not 1 <= limit <= 200:
        return error(400, "bad_request", "limit must be an integer from 1 to 200")
    kind = query.get("kind")
    if kind is not None and kind not in _RUN_KINDS:
        return error(400, "bad_request", "kind must be sync or metadata")
    runs = source.list_runs(state.ctx, _require_config(state, source), limit=limit, kind=kind)
    return ApiResult(200, {"source": source.name, "count": len(runs), "runs": runs})


def _run(state: ApiState, source: Source, run_id: str) -> ApiResult:
    if _RUN_ID.fullmatch(run_id):
        record = source.get_run(state.ctx, _require_config(state, source), run_id)
        if record is not None:
            return ApiResult(200, record)
    return error(404, "not_found", f"unknown run id: {run_id}")


def _items(state: ApiState, source: Source, kind: str, query: dict[str, str]) -> ApiResult:
    path = _require_config(state, source)
    try:
        items = source.list_items(state.ctx, path, kind, query)
    except ValueError as exc:
        return error(400, "bad_request", str(exc))
    return ApiResult(200, {"source": source.name, "count": len(items), kind: items})


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # Without this a second daemon could share the port instead of failing (DMN-10).
    allow_reuse_port = False

    def __init__(self, state: ApiState) -> None:
        self.state = state
        super().__init__((BIND_ADDRESS, state.port), _Handler)

    def server_bind(self) -> None:
        # HTTPServer.server_bind looks up the host name, which can stall without a resolver.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if not isinstance(exc, OSError):  # a client that went away is not worth a line
            self.state.ctx.error(f"request failed: {type(exc).__name__}: {exc}")


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    server_version = f"mirror/{__version__}"
    sys_version = ""
    default_request_version = "HTTP/1.0"  # every answer has a status line and headers
    timeout = 30  # seconds; an idle client does not keep a thread for ever

    def __getattr__(self, name: str) -> Any:
        # Every method goes to handle(), which refuses all but GET and HEAD.
        if name.startswith("do_"):
            return self._respond
        raise AttributeError(name)

    def _respond(self) -> None:
        self._drain_body()
        hosts = self.headers.get_all("Host") or []
        host = hosts[0].strip() if len(hosts) == 1 else None
        self._write(handle(self.server.state, self.command, self.path, host))

    def _drain_body(self) -> None:
        # Closing a socket with unread data can reset it before the client has the answer.
        length = self.headers.get("Content-Length", "")
        if re.fullmatch(r"[0-9]{1,9}", length):
            self.rfile.read(min(int(length), _MAX_DRAINED_BODY))

    def _write(self, result: ApiResult) -> None:
        body = (json.dumps(result.body) + "\n").encode("utf-8")
        self.send_response(result.status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        for name, value in result.headers.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        # Requests that http.server itself rejects get a JSON body too (API-6).
        self.close_connection = True
        self._write(error(int(code), "bad_request", message or "bad request"))

    def log_message(self, format: str, *args: Any) -> None:
        pass


def make_server(state: ApiState) -> ThreadingHTTPServer:
    """Bind 127.0.0.1:state.port; port 0 picks a free one and updates state.port."""
    server = _Server(state)
    state.port = server.server_address[1]
    return server
