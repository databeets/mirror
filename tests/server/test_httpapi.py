from __future__ import annotations

import http.client
import json
import os
import socket
import threading

import pytest

from mirror import __version__
from mirror.core.disk import DiskReading
from mirror.server.httpapi import ApiState, handle, make_server

HOST = "127.0.0.1:4280"
BASE = "/api/v1/sources/fake"
RUNS = [
    {"id": "metadata-20261025T131640Z", "kind": "metadata", "started": "2026-10-25T13:16:40Z"},
    {"id": "20261025T131500Z", "kind": "sync", "started": "2026-10-25T13:15:00Z"},
]
ENDPOINTS = [
    "/api/v1/status",
    "/api/v1/health",
    "/api/v1/sources",
    f"{BASE}/status",
    f"{BASE}/runs",
    f"{BASE}/runs/20261025T131500Z",
    f"{BASE}/things",
]


class Disk:
    def __init__(self, clock):
        self.clock = clock

    def measure(self, key, paths):
        return DiskReading({str(paths[0]): 1024}, self.clock.now())


@pytest.fixture
def state(ctx, clock, source, registered):
    source.runs = list(RUNS)
    source.items = [{"key": "a/b"}]
    return ApiState(
        ctx=ctx,
        sources=registered,
        configs={},
        disk=Disk(clock),
        started=clock.now(),
        port=4280,
        scheduler_enabled=True,
    )


def get(state, target, method="GET", host=HOST):
    return handle(state, method, target, host)


def code(result):
    assert set(result.body) == {"error"}
    assert set(result.body["error"]) == {"code", "message"}
    return result.status, result.body["error"]["code"]


@pytest.mark.parametrize("host", [HOST, "localhost:4280", "LocalHost:4280"])
def test_api_2_allowed_hosts(state, host):
    assert get(state, "/api/v1/health", host=host).status == 200


@pytest.mark.parametrize(
    "host",
    [None, "", "127.0.0.1", "localhost", "127.0.0.1:4281", "evil.example", "evil.example:4280",
     "127.0.0.1.evil.example:4280", "[::1]:4280"],
)
def test_api_2_other_hosts_are_forbidden_before_anything_else(state, source, host):
    for method, target in (("GET", f"{BASE}/runs"), ("POST", "/nowhere")):
        assert code(get(state, target, method, host)) == (403, "forbidden_host")
    assert source.calls == []


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "OPTIONS", "TRACE", "get"])
def test_api_3_only_get_and_head(state, source, method):
    result = get(state, f"{BASE}/runs", method)
    assert code(result) == (405, "method_not_allowed")
    assert result.headers == {"Allow": "GET, HEAD"}
    assert source.calls == []


def test_api_4_requests_start_no_process_and_no_work(state, runner, ctx):
    before = sorted(ctx.home.rglob("*")) + sorted(ctx.cwd.rglob("*"))
    for target in ENDPOINTS:
        assert get(state, target).status == 200, target
    assert runner.calls == []
    assert sorted(ctx.home.rglob("*")) + sorted(ctx.cwd.rglob("*")) == before


def test_api_9_environment_values_are_not_served(state, ctx):
    ctx.environ = {"GH_TOKEN": "ghp_secretsecret"}
    for target in ENDPOINTS:
        assert "secret" not in json.dumps(get(state, target).body)


def test_api_10_status(state, clock):
    body = get(state, "/api/v1/status").body
    assert set(body) == {"generated_at", "version", "sources"}
    assert body["generated_at"] == "2026-10-25T13:15:00Z"
    assert body["version"] == __version__
    assert body["sources"]["fake"]["disk"] == {"bytes": 1024}


def test_api_11_health(state, clock):
    clock.advance(19301)
    state.scheduler_enabled = False
    assert get(state, "/api/v1/health").body == {
        "ok": True,
        "version": __version__,
        "pid": os.getpid(),
        "started": "2026-10-25T13:15:00Z",
        "uptime_seconds": 19301.0,
        "scheduler": False,
    }


def test_api_12_sources_in_name_order(state, add_source):
    other = add_source("aaa")
    other.config = None
    state.sources = {**state.sources, "aaa": other}
    listed = get(state, "/api/v1/sources").body["sources"]
    assert [item["name"] for item in listed] == ["aaa", "fake"]
    assert listed[0] == {
        "name": "aaa",
        "title": "The aaa source",
        "configured": False,
        "config_path": None,
        "config_error": None,
        "status_url": "/api/v1/sources/aaa/status",
    }
    assert listed[1]["configured"] is True
    assert listed[1]["config_path"].endswith("mirror-fake.toml")


def test_api_13_status_is_200_when_not_configured_or_broken(state, source):
    source.config_error = "bad file"
    result = get(state, f"{BASE}/status")
    assert (result.status, result.body["config_error"]) == (200, "bad file")
    source.config = None
    result = get(state, f"{BASE}/status")
    assert (result.status, result.body["configured"]) == (200, False)


def test_dmn_2_explicit_config_path_is_used(state, ctx):
    state.configs = {"fake": ctx.cwd / "explicit.toml"}
    assert get(state, f"{BASE}/status").body["config_path"].endswith("explicit.toml")


def test_api_14_runs(state, source):
    result = get(state, f"{BASE}/runs")
    assert result.body == {"source": "fake", "count": 2, "runs": RUNS}
    assert source.calls[-1][2:] == (20, None)
    result = get(state, f"{BASE}/runs?limit=1&kind=sync&unknown=1")
    assert result.body == {"source": "fake", "count": 1, "runs": [RUNS[1]]}
    assert source.calls[-1][2:] == (1, "sync")
    assert get(state, f"{BASE}/runs?limit=200").status == 200


@pytest.mark.parametrize(
    "query",
    ["limit=0", "limit=201", "limit=-1", "limit=1.5", "limit=", "limit=abc", "limit=%201",
     "limit=" + "9" * 5000, "kind=other", "kind="],
)
def test_api_14_invalid_query_values(state, query):
    assert code(get(state, f"{BASE}/runs?{query}")) == (400, "bad_request")


def test_api_15_one_run(state):
    assert get(state, f"{BASE}/runs/20261025T131500Z").body == RUNS[1]
    assert get(state, f"{BASE}/runs/metadata-20261025T131640Z").body == RUNS[0]


@pytest.mark.parametrize(
    "run_id",
    ["20260101T000000Z", "latest", "..", "%2e%2e%2fmanifest", "20261025T131500Z.json",
     "20261025T131500Z%0A", ""],
)
def test_api_15_unknown_or_malformed_ids_are_404(state, run_id):
    assert code(get(state, f"{BASE}/runs/{run_id}")) == (404, "not_found")


def test_api_16_items_and_filters(state, source):
    result = get(state, f"{BASE}/things?org=acme&status=dirty%2Cfailed")
    assert result.body == {"source": "fake", "count": 1, "things": [{"key": "a/b"}]}
    assert source.calls[-1][3] == {"org": "acme", "status": "dirty,failed"}
    assert code(get(state, f"{BASE}/things?status=bogus")) == (400, "bad_request")


@pytest.mark.parametrize(
    "target",
    ["/", "", "/api", "/api/v1", "/api/v1/", "/api/v2/health", "/api/v1/health/", "/api/v1/nope",
     "//api/v1/health", "http://127.0.0.1:4280/api/v1/health", "/api/v1/sources/",
     "/api/v1/sources/nope/status", "/api/v1/sources/fake", f"{BASE}/nope", f"{BASE}/status/",
     f"{BASE}/runs/", f"{BASE}/things/x"],
)
def test_api_7_api_8_unknown_paths(state, target):
    assert code(get(state, target)) == (404, "not_found")


@pytest.mark.parametrize("tail", ["runs", "runs/20261025T131500Z", "things"])
def test_api_7_not_configured(state, source, tail):
    source.config_error = "mirror-fake.toml: unknown key x"
    result = get(state, f"{BASE}/{tail}")
    assert code(result) == (409, "not_configured")
    assert "unknown key x" in result.body["error"]["message"]
    source.config = None
    assert code(get(state, f"{BASE}/{tail}")) == (409, "not_configured")


def test_api_7_internal_errors_do_not_leak_details(state, source, ctx):
    def explode(*args, **kwargs):
        raise RuntimeError("token=hunter2")

    source.status = explode
    result = get(state, f"{BASE}/status")
    assert code(result) == (500, "internal_error")
    assert "hunter2" not in result.body["error"]["message"]
    assert "hunter2" in ctx.stderr.getvalue()


def test_api_7_mirror_errors_keep_their_message(state, source):
    from mirror.core.errors import ManifestError

    def explode(*args):
        raise ManifestError("unreadable manifest: /m: bad")

    source.list_items = explode
    result = get(state, f"{BASE}/things")
    assert code(result) == (500, "internal_error")
    assert result.body["error"]["message"] == "unreadable manifest: /m: bad"


@pytest.fixture
def server(state):
    state.port = 0
    instance = make_server(state)
    thread = threading.Thread(target=instance.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    yield instance
    instance.shutdown()
    instance.server_close()


def request(state, method, target, headers=None, body=None):
    connection = http.client.HTTPConnection("127.0.0.1", state.port, timeout=10)
    try:
        connection.request(method, target, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


def check_headers(headers, body_length):
    assert headers["Content-Type"] == "application/json; charset=utf-8"
    assert headers["Cache-Control"] == "no-store"
    assert int(headers["Content-Length"]) == body_length
    assert not [name for name in headers if name.lower().startswith("access-control-")]


def test_api_1_binds_loopback_only(state, server):
    assert server.server_address[0] == "127.0.0.1"
    assert state.port == server.server_address[1] != 0


def test_api_6_get_and_head(state, server):
    status, headers, body = request(state, "GET", "/api/v1/health")
    assert status == 200 and body.endswith(b"}\n") and json.loads(body)["ok"]
    check_headers(headers, len(body))
    status, head, empty = request(state, "HEAD", "/api/v1/health")
    assert (status, empty) == (200, b"")
    check_headers(head, len(body))


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "OPTIONS", "BREW"])
def test_api_3_api_5_other_methods_over_the_wire(state, server, method):
    status, headers, body = request(
        state, method, "/api/v1/health", {"Origin": "http://evil.example"}, body=b"x" * 100
    )
    assert status == 405 and headers["Allow"] == "GET, HEAD"
    assert json.loads(body)["error"]["code"] == "method_not_allowed"
    check_headers(headers, len(body))


def test_api_5_no_cors_headers_for_a_cross_origin_get(state, server):
    status, headers, body = request(state, "GET", "/api/v1/status", {"Origin": "http://x.example"})
    assert status == 200
    check_headers(headers, len(body))


def test_api_2_host_check_over_the_wire(state, server):
    status, headers, body = request(state, "GET", "/api/v1/health", {"Host": "evil.example"})
    assert status == 403 and json.loads(body)["error"]["code"] == "forbidden_host"
    check_headers(headers, len(body))


def raw(state, data):
    with socket.create_connection(("127.0.0.1", state.port), timeout=10) as sock:
        sock.sendall(data)
        received = b""
        while chunk := sock.recv(4096):
            received += chunk
    return received


def test_api_2_missing_or_repeated_host_is_forbidden(state, server):
    assert b" 403 " in raw(state, b"GET /api/v1/health HTTP/1.0\r\n\r\n")
    host = f"Host: 127.0.0.1:{state.port}\r\n".encode()
    assert b" 403 " in raw(state, b"GET /api/v1/health HTTP/1.0\r\n" + host * 2 + b"\r\n")


def test_api_6_malformed_requests_get_json_too(state, server):
    answer = raw(state, b"GET / HTTP/9.9\r\n\r\n")
    assert b'"bad_request"' in answer and b"application/json" in answer


def test_requests_are_not_logged(state, server, ctx, capsys):
    request(state, "GET", "/api/v1/health")
    assert ctx.stdout.getvalue() == ctx.stderr.getvalue() == ""
    assert capsys.readouterr() == ("", "")


def test_api_10_real_registry(ctx, clock):
    """Against the real sources, without any config file (package A must be complete)."""
    pytest.importorskip("mirror.sources.github.source")
    from mirror.core.registry import all_sources

    real = ApiState(ctx, all_sources(), {}, Disk(clock), clock.now(), 4280, True)
    status = get(real, "/api/v1/status")
    assert status.status == 200
    assert status.body["sources"]["github"]["configured"] is False
    assert get(real, "/api/v1/sources").body["sources"][0]["title"] == "GitHub repositories"
    assert code(get(real, "/api/v1/sources/github/repositories")) == (409, "not_configured")
    assert code(get(real, "/api/v1/sources/github/runs")) == (409, "not_configured")
