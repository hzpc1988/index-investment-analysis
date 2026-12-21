# -*- coding: utf-8 -*-
"""v465 HTTP hardening 回归测试。

覆盖两块：
1) ``p1a_trace``：3xx 重定向链（逐跳 URL/status/Location + final_url）、
   大响应流式落盘/增量 sha256、``HTTPError`` body 行为不变、
   ``attempt_index`` 语义不变 + 跨进程稳定的 ``logical_request_id``。
2) 静态 CI 门禁：仓库根运行时代码只允许 stdlib ``urllib`` 作为 HTTP 客户端；
   ``requests`` / ``httpx`` / ``urllib3`` / ``aiohttp`` 的 import 或调用直接失败；
   ``p1a_trace.install_from_env`` 的 urlopen wrapper 必须存在且真的装上。
"""
from __future__ import annotations

import ast
import concurrent.futures
import email.message
import gzip
import hashlib
import http.server
import io
import json
import os
import pathlib
import socket
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import urllib.response

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import p1a_trace  # noqa: E402

FORBIDDEN_HTTP_CLIENTS = ("requests", "httpx", "urllib3", "aiohttp")


# ---------------------------------------------------------------------------
# 通用基座
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _trace_env_guard(monkeypatch):
    p1a_trace.uninstall()
    for name in ("IIA_P1A_TRACE_DIR", "IIA_P1A_TRACE_SECRETS", "LIXINGER_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    yield
    p1a_trace.uninstall()


@pytest.fixture
def trace_dir(tmp_path):
    return tmp_path / "trace"


@pytest.fixture
def installed(monkeypatch, trace_dir):
    monkeypatch.setenv("IIA_P1A_TRACE_DIR", str(trace_dir))
    assert p1a_trace.install_from_env() is True
    return trace_dir


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fake_secret(tag: str) -> str:
    """测试用假凭据：运行时拼接，源码里不出现完整的敏感赋值字面量。"""
    return tag + "-" + "SECRET" + "-" + "0123456789"


def _records(trace: pathlib.Path) -> list[dict]:
    out: list[dict] = []
    for p in sorted(pathlib.Path(trace).glob("transactions-*.jsonl")):
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
    return out


def _all_files_bytes(trace: pathlib.Path) -> bytes:
    chunks: list[bytes] = []
    for p in sorted(pathlib.Path(trace).rglob("*")):
        if p.is_file():
            chunks.append(p.read_bytes())
    return b"\n".join(chunks)


def _hdrs(items: dict | None = None) -> email.message.Message:
    msg = email.message.Message()
    for k, v in (items or {}).items():
        msg[k] = v
    return msg


def _addinfourl(url: str, body: bytes, status: int = 200, headers: dict | None = None):
    return urllib.response.addinfourl(io.BytesIO(body), _hdrs(headers), url, status)


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.requests: list[dict] = []
        self.lock = threading.Lock()
        self.route = None


class _Handler(http.server.BaseHTTPRequestHandler):
    def _handle(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        req = {
            "method": self.command,
            "path": parsed.path,
            "query": urllib.parse.parse_qs(parsed.query),
            "headers": {k: v for k, v in self.headers.items()},
            "body": body,
        }
        with self.server.lock:
            self.server.requests.append(req)
        try:
            status, headers, payload = self.server.route(req)
        except Exception as exc:  # noqa: BLE001
            status, headers, payload = 500, {"Content-Type": "text/plain"}, f"route error: {exc}".encode()
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        if "Content-Length" not in (headers or {}):
            self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if payload:
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    do_GET = _handle
    do_POST = _handle

    def log_message(self, *args):  # noqa: D401
        pass


@pytest.fixture
def http_server():
    servers: list[_Server] = []

    def start(route):
        srv = _Server(("127.0.0.1", 0), _Handler)
        srv.route = route
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        servers.append(srv)
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"

    yield start
    for srv in servers:
        try:
            srv.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            srv.server_close()
        except Exception:  # noqa: BLE001
            pass


def _dead_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


# ---------------------------------------------------------------------------
# 1) 重定向链
# ---------------------------------------------------------------------------

def test_v465_redirect_chain_multihop_records_each_hop_and_final_url(installed, http_server):
    redirect_token = _fake_secret("REDIR")
    final_body = json.dumps({"code": 1, "data": [{"stockCode": "510300"}]}).encode("utf-8")
    first_location = f"/middle?fundCode=510300&token={redirect_token}&pageIndex=3"

    def route(req):
        if req["path"] == "/start":
            return 302, {"Location": first_location}, b""
        if req["path"] == "/middle":
            return 301, {"Location": "/final?from=middle"}, b""
        if req["path"] == "/final":
            return 200, {"Content-Type": "application/json", "Retry-After": "2"}, final_body
        return 404, {}, b""

    srv, base = http_server(route)
    url = base + "/start"
    with urllib.request.urlopen(url, timeout=10) as resp:
        # 调用者拿到最终响应：geturl() 是最终落点、body 是最终 body。
        assert resp.status == 200 and resp.getcode() == 200
        assert resp.geturl() == base + "/final?from=middle"
        assert resp.read() == final_body
        assert resp.headers.get("Retry-After") == "2"
    assert [r["path"] for r in srv.requests] == ["/start", "/middle", "/final"]
    # 重定向请求原样发出：中间 URL 的 query（含 token）没有被记录器改写。
    assert srv.requests[1]["query"]["token"] == [redirect_token]
    assert srv.requests[1]["query"]["fundCode"] == ["510300"]

    rec = _records(installed)[0]
    assert rec["endpoint"] == url  # 外层事务的 endpoint 仍是初始请求
    assert rec["http_status"] == 200 and rec["business_status"] == "ok"
    assert rec["response_content_type"].startswith("application/json")
    assert rec["redirect_count"] == 2 == len(rec["redirect_chain"])
    hop1, hop2 = rec["redirect_chain"]
    assert hop1 == {
        "hop": 1,
        "url": url,
        "status": 302,
        "location": "/middle?fundCode=510300&token=REDACTED&pageIndex=3",
        "next_url": base + "/middle?fundCode=510300&token=REDACTED&pageIndex=3",
    }
    assert hop2 == {
        "hop": 2,
        "url": base + "/middle?fundCode=510300&token=REDACTED&pageIndex=3",
        "status": 301,
        "location": "/final?from=middle",
        "next_url": base + "/final?from=middle",
    }
    assert rec["final_url"] == base + "/final?from=middle"
    assert rec["raw_response_sha256"] == _sha(final_body)
    assert rec["raw_response_bytes"] == len(final_body)
    assert (installed / rec["raw_path"]).read_bytes() == final_body
    # 重定向链里的敏感 query 值不得落盘。
    line_text = next(installed.glob("transactions-*.jsonl")).read_text(encoding="utf-8")
    assert redirect_token not in line_text
    assert redirect_token.encode() not in _all_files_bytes(installed)
    idx = p1a_trace.finalize_trace(installed)
    assert idx["transactions"][0]["redirect_count"] == 2
    assert idx["transactions"][0]["final_url"] == base + "/final?from=middle"
    v = p1a_trace.verify_trace(installed, idx, secrets=[redirect_token])
    assert v["ok"] is True, v["errors"]


def test_v465_redirect_to_http_error_keeps_chain_and_error_body(installed, http_server):
    token = _fake_secret("ERRRED")
    err_body = json.dumps({"error": {"message": "forbidden for redirected request"}}).encode("utf-8")

    def route(req):
        if req["path"] == "/err-start":
            return 303, {"Location": "/err-target?token=" + token}, b""
        if req["path"] == "/err-target":
            return 403, {"Content-Type": "application/json", "Retry-After": "7"}, err_body
        return 404, {}, b""

    _srv, base = http_server(route)
    with pytest.raises(urllib.error.HTTPError) as ei:
        urllib.request.urlopen(base + "/err-start", timeout=10)
    err = ei.value
    assert err.code == 403 and err.reason == "Forbidden"
    assert err.geturl() == base + "/err-target?token=" + token
    assert err.headers.get("Retry-After") == "7"
    assert err.read() == err_body  # 重定向后的 HTTPError body 仍可读且是 wire bytes
    assert err.read() == b""
    err.close()

    rec = _records(installed)[0]
    assert rec["http_status"] == 403 and rec["business_status"] == "http_403"
    assert rec["error_type"] == "HTTPError"
    assert "forbidden for redirected request" in rec["error_message_redacted"]
    assert rec["redirect_count"] == 1
    hop = rec["redirect_chain"][0]
    assert hop["hop"] == 1 and hop["status"] == 303
    assert hop["url"] == base + "/err-start"
    assert hop["location"] == "/err-target?token=REDACTED"
    assert hop["next_url"] == base + "/err-target?token=REDACTED"
    assert rec["final_url"] == base + "/err-target?token=REDACTED"
    assert rec["raw_response_sha256"] == _sha(err_body)
    assert (installed / rec["raw_path"]).read_bytes() == err_body
    line_text = next(installed.glob("transactions-*.jsonl")).read_text(encoding="utf-8")
    assert token not in line_text
    idx = p1a_trace.finalize_trace(installed)
    assert p1a_trace.verify_trace(installed, idx, secrets=[token])["ok"] is True


def test_v465_redirect_without_location_is_recorded_and_raises_http_error(installed, http_server):
    body = b"no location here"
    _srv, base = http_server(lambda req: (302, {"Content-Type": "text/plain"}, body))
    with pytest.raises(urllib.error.HTTPError) as ei:
        urllib.request.urlopen(base + "/noloc", timeout=10)
    err = ei.value
    assert err.code == 302
    assert err.read() == body
    err.close()

    rec = _records(installed)[0]
    assert rec["http_status"] == 302 and rec["business_status"] == "http_302"
    assert rec["error_type"] == "HTTPError"
    assert rec["redirect_count"] == 1
    assert rec["redirect_chain"] == [{
        "hop": 1, "url": base + "/noloc", "status": 302,
        "location": "", "next_url": "",
    }]
    assert rec["final_url"] == base + "/noloc"
    assert rec["raw_response_sha256"] == _sha(body)
    assert (installed / rec["raw_path"]).read_bytes() == body
    idx = p1a_trace.finalize_trace(installed)
    assert p1a_trace.verify_trace(installed, idx)["ok"] is True


def test_v465_redirect_loop_is_recorded_until_stdlib_aborts(installed, http_server):
    srv, base = http_server(lambda req: (302, {"Location": "/loop"}, b""))

    with pytest.raises(urllib.error.HTTPError) as ei:
        urllib.request.urlopen(base + "/loop", timeout=10)
    err = ei.value
    assert err.code == 302
    assert "redirect" in str(err).lower() or "loop" in str(err).lower()
    assert err.geturl() == base + "/loop"
    err.close()

    rec = _records(installed)[0]
    chain = rec["redirect_chain"]
    assert rec["http_status"] == 302
    assert rec["redirect_count"] == len(chain) >= 4
    assert all(h["status"] == 302 and h["location"] == "/loop"
               and h["next_url"] == base + "/loop" and h["url"] == base + "/loop"
               for h in chain)
    assert [h["hop"] for h in chain] == list(range(1, len(chain) + 1))
    assert rec["final_url"] == base + "/loop"
    # stdlib 自己在重定向循环中止：只发一轮有限请求，不无限重试。
    assert 4 <= len(srv.requests) <= 12
    idx = p1a_trace.finalize_trace(installed)
    assert p1a_trace.verify_trace(installed, idx)["ok"] is True


def test_v465_network_error_after_redirect_records_chain_and_last_url(installed, http_server):
    dead = f"http://127.0.0.1:{_dead_port()}/unreachable"

    def route(req):
        return 307, {"Location": dead}, b""

    _srv, base = http_server(route)
    with pytest.raises((urllib.error.URLError, OSError)):
        urllib.request.urlopen(base + "/net-start", timeout=5)

    rec = _records(installed)[0]
    assert rec["http_status"] is None
    assert rec["business_status"] == "network_error"
    assert rec["redirect_count"] == 1
    assert rec["redirect_chain"] == [{
        "hop": 1, "url": base + "/net-start", "status": 307,
        "location": dead, "next_url": dead,
    }]
    assert rec["final_url"] == dead
    assert rec["raw_response_bytes"] == 0
    assert rec["raw_response_sha256"] == _sha(b"")
    idx = p1a_trace.finalize_trace(installed)
    assert idx["failed"] == 1
    assert p1a_trace.verify_trace(installed, idx)["ok"] is True


def test_v465_no_redirect_records_empty_chain_and_redacted_final_url(installed, http_server):
    token = _fake_secret("FINALQ")
    body = b'{"code":1,"data":[]}'

    def route(req):
        return 200, {"Content-Type": "application/json"}, body

    _srv, base = http_server(route)
    url = base + "/echo?pageIndex=2&token=" + token
    with urllib.request.urlopen(url, timeout=10) as resp:
        assert resp.geturl() == url  # 调用者仍看到原始（未脱敏）geturl
        assert resp.read() == body

    rec = _records(installed)[0]
    assert rec["redirect_chain"] == [] and rec["redirect_count"] == 0
    assert rec["endpoint"] == base + "/echo"
    assert rec["final_url"] == base + "/echo?pageIndex=2&token=REDACTED"
    assert rec["query_redacted"] == "pageIndex=2&token=REDACTED"
    assert rec["http_status"] == 200 and rec["business_status"] == "ok"
    line_text = next(installed.glob("transactions-*.jsonl")).read_text(encoding="utf-8")
    assert token not in line_text
    idx = p1a_trace.finalize_trace(installed)
    assert p1a_trace.verify_trace(installed, idx, secrets=[token])["ok"] is True


def test_v465_redirect_chains_are_isolated_across_threads(installed, http_server):
    def route(req):
        path = req["path"]
        if path.startswith("/r/") and path.endswith("/hop1"):
            rid = path.split("/")[2]
            return 302, {"Location": f"/r/{rid}/final"}, b""
        if path.startswith("/r/") and path.endswith("/final"):
            rid = path.split("/")[2]
            return 200, {"Content-Type": "application/json"}, json.dumps({"rid": rid}).encode()
        if path == "/same/hop1":
            return 302, {"Location": "/same/final"}, b""
        if path == "/same/final":
            return 200, {"Content-Type": "application/json"}, b'{"code":1,"same":true}'
        return 404, {}, b""

    _srv, base = http_server(route)

    def one(i: int) -> int:
        with urllib.request.urlopen(base + f"/r/{i}/hop1", timeout=10) as r:
            assert r.geturl() == base + f"/r/{i}/final"
            obj = json.loads(r.read())
        assert obj["rid"] == str(i)
        return i

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        assert sorted(pool.map(one, range(12))) == list(range(12))
    recs = _records(installed)
    assert len(recs) == 12
    for rec in recs:
        path = urllib.parse.urlsplit(rec["final_url"]).path  # /r/<i>/final
        rid = path.split("/")[2]
        assert rec["redirect_count"] == 1
        hop = rec["redirect_chain"][0]
        assert hop["url"] == base + f"/r/{rid}/hop1"
        assert hop["next_url"] == base + f"/r/{rid}/final"
        assert hop["location"] == f"/r/{rid}/final"
        assert rec["attempt_index"] == 1

    # 并发相同逻辑请求（带重定向）：attempt 仍是线程安全的 1..6，链不串台。
    def same(_: int) -> int:
        with urllib.request.urlopen(base + "/same/hop1", timeout=10) as r:
            assert json.loads(r.read())["same"] is True
            return r.status

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        assert list(pool.map(same, range(6))) == [200] * 6
    all_recs = _records(installed)
    same_batch = [r for r in all_recs if r["final_url"] == base + "/same/final"]
    assert len(same_batch) == 6
    assert sorted(r["attempt_index"] for r in same_batch) == list(range(1, 7))
    assert len({r["request_fingerprint_sha256"] for r in same_batch}) == 1
    assert len({r["logical_request_id"] for r in same_batch}) == 1
    assert all(r["redirect_count"] == 1 and r["redirect_chain"][0]["status"] == 302
               for r in same_batch)
    assert [r["is_retry"] for r in sorted(same_batch, key=lambda r: r["attempt_index"])] == \
        [False] + [True] * 5
    idx = p1a_trace.finalize_trace(installed)
    assert p1a_trace.verify_trace(installed, idx)["ok"] is True


# ---------------------------------------------------------------------------
# 2) 大响应流式落盘 / 增量 sha256
# ---------------------------------------------------------------------------

def test_v465_large_response_streams_to_disk_with_incremental_sha(installed, http_server, monkeypatch):
    monkeypatch.setattr(p1a_trace, "_SPOOL_MAX_MEMORY", 64 * 1024)
    monkeypatch.setattr(p1a_trace, "_INSPECT_BODY_LIMIT", 256 * 1024)
    payload = bytes(range(256)) * (1024 * 3 + 7)  # ~786 KiB 二进制，非 JSON
    _srv, base = http_server(lambda req: (200, {"Content-Type": "application/octet-stream"}, payload))

    def _no_materialize(self):  # 大响应无脱敏触发时不允许整体 materialize
        raise AssertionError("large clean body must be streamed, not materialized")

    monkeypatch.setattr(p1a_trace._CapturedBody, "materialize", _no_materialize)

    with urllib.request.urlopen(base + "/blob", timeout=15) as resp:
        assert resp.status == 200 and resp.geturl() == base + "/blob"
        # spool 已滚到磁盘临时文件（不再是 BytesIO）
        assert getattr(resp._buffer, "_rolled", False) is True
        # read/peek/read1/readinto/readinto1 在滚盘后的 spool 上行为不变
        assert resp.peek(8) == payload[:8]
        assert resp.read1(16) == payload[:16]
        got = bytearray(payload[:16])
        buf = bytearray(16)
        assert resp.readinto(buf) == 16
        got.extend(buf)
        buf2 = bytearray(8)
        assert resp.readinto1(buf2) == 8
        got.extend(buf2)
        while True:
            chunk = resp.read(65537)
            if not chunk:
                break
            got.extend(chunk)
        assert bytes(got) == payload
        assert _sha(bytes(got)) == _sha(payload)
        assert resp.read() == b"" and resp.closed is False
    assert resp.closed is True

    rec = _records(installed)[0]
    assert rec["raw_response_bytes"] == len(payload) == rec["raw_stored_bytes"]
    assert rec["raw_response_sha256"] == _sha(payload)
    assert rec["raw_stored_sha256"] == rec["raw_response_sha256"]
    assert rec["raw_redacted"] is False
    assert rec["raw_path"] and (installed / rec["raw_path"]).read_bytes() == payload
    assert rec["business_inspection"] == "skipped_large_body"
    assert rec["http_status"] == 200 and rec["business_status"] == "ok"
    idx = p1a_trace.finalize_trace(installed)
    assert p1a_trace.verify_trace(installed, idx)["ok"] is True


def test_v465_large_http_error_body_stays_readable_from_spool(installed, http_server, monkeypatch):
    monkeypatch.setattr(p1a_trace, "_SPOOL_MAX_MEMORY", 64 * 1024)
    monkeypatch.setattr(p1a_trace, "_INSPECT_BODY_LIMIT", 256 * 1024)
    err_body = (b"error-detail-" + bytes(range(256))) * 1100  # > 256 KiB
    _srv, base = http_server(lambda req: (503, {"Content-Type": "text/plain",
                                               "Retry-After": "1"}, err_body))
    with pytest.raises(urllib.error.HTTPError) as ei:
        urllib.request.urlopen(base + "/big-error", timeout=15)
    err = ei.value
    assert err.code == 503 and err.reason == "Service Unavailable"
    assert err.geturl() == base + "/big-error"
    assert err.headers.get("Retry-After") == "1"
    got = bytearray()
    while True:
        chunk = err.read(65537)
        if not chunk:
            break
        got.extend(chunk)
    assert bytes(got) == err_body
    assert err.read() == b""
    err.close()

    rec = _records(installed)[0]
    assert rec["http_status"] == 503 and rec["business_status"] == "http_503"
    assert rec["raw_response_sha256"] == _sha(err_body)
    assert rec["raw_response_bytes"] == len(err_body)
    assert rec["raw_redacted"] is False
    assert (installed / rec["raw_path"]).read_bytes() == err_body
    assert rec["business_inspection"] == "skipped_large_body"
    idx = p1a_trace.finalize_trace(installed)
    v = p1a_trace.verify_trace(installed, idx)
    assert v["ok"] is True, v["errors"]


def test_v465_large_gzip_computes_decoded_hash_while_streaming(installed, http_server, monkeypatch):
    monkeypatch.setattr(p1a_trace, "_SPOOL_MAX_MEMORY", 64 * 1024)
    monkeypatch.setattr(p1a_trace, "_INSPECT_BODY_LIMIT", 256 * 1024)
    plain = b'{"code":1,"rows":[' + b'{"x":123,"name":"row"},' * 30000 + b'{}]}'
    assert len(plain) > 256 * 1024
    gz = gzip.compress(plain, mtime=0)
    headers = {"Content-Type": "application/json", "Content-Encoding": "gzip"}
    _srv, base = http_server(lambda req: (200, dict(headers), gz))

    def _no_materialize(self):
        raise AssertionError("large clean gzip body must not be materialized")

    monkeypatch.setattr(p1a_trace._CapturedBody, "materialize", _no_materialize)

    with urllib.request.urlopen(base + "/large-gz", timeout=15) as resp:
        wire = resp.read()
    assert wire == gz  # 调用者仍拿到原始 gzip wire bytes
    assert gzip.decompress(wire) == plain

    rec = _records(installed)[0]
    assert rec["raw_response_sha256"] == _sha(gz)
    assert rec["raw_response_bytes"] == len(gz)
    assert (installed / rec["raw_path"]).read_bytes() == gz
    assert rec["raw_stored_sha256"] == _sha(gz)
    assert rec["raw_decoded_sha256"] == _sha(plain)
    assert rec["decoded_response_bytes"] == len(plain)
    assert rec["raw_redacted"] is False
    assert rec["response_content_encoding"] == "gzip"
    assert rec["business_inspection"] == "skipped_large_body"
    idx = p1a_trace.finalize_trace(installed)
    v = p1a_trace.verify_trace(installed, idx)
    assert v["ok"] is True, v["errors"]


def test_v465_large_body_with_secret_echo_falls_back_to_redaction(installed, http_server, monkeypatch):
    monkeypatch.setattr(p1a_trace, "_SPOOL_MAX_MEMORY", 64 * 1024)
    monkeypatch.setattr(p1a_trace, "_INSPECT_BODY_LIMIT", 256 * 1024)
    secret = _fake_secret("LARGEFAIL")
    monkeypatch.setenv("IIA_P1A_TRACE_SECRETS", secret)
    plain = b"A" * 300000 + b" token=" + secret.encode() + b" " + b"B" * 300000
    gz = gzip.compress(plain, mtime=0)

    def route(req):
        if req["path"] == "/large-plain":
            return 200, {"Content-Type": "text/plain"}, plain
        if req["path"] == "/large-gz":
            return 200, {"Content-Type": "text/plain", "Content-Encoding": "gzip"}, gz
        return 404, {}, b""

    _srv, base = http_server(route)
    with urllib.request.urlopen(base + "/large-plain", timeout=15) as resp:
        caller_plain = resp.read()
    assert caller_plain == plain and secret.encode() in caller_plain  # 调用者行为不变
    with urllib.request.urlopen(base + "/large-gz", timeout=15) as resp:
        caller_gz = resp.read()
    assert caller_gz == gz

    recs = _records(installed)
    assert len(recs) == 2
    plain_rec, gz_rec = recs
    for rec, wire in ((plain_rec, plain), (gz_rec, gz)):
        assert rec["raw_redacted"] is True
        assert rec["raw_response_sha256"] == _sha(wire)  # 仍是 wire bytes 的哈希
        stored = (installed / rec["raw_path"]).read_bytes()
        assert stored != wire
        assert rec["raw_stored_sha256"] == _sha(stored)
        assert rec["raw_stored_bytes"] == len(stored)
        assert rec["raw_stored_sha256"] != rec["raw_response_sha256"]
        readable = gzip.decompress(stored) if rec["response_content_encoding"] == "gzip" else stored
        assert secret.encode() not in stored and secret.encode() not in readable
        assert b"REDACTED" in readable
        if rec["response_content_encoding"] == "gzip":
            assert rec["raw_decoded_sha256"] == _sha(readable)
            assert rec["decoded_response_bytes"] == len(readable)
        assert rec["business_inspection"] == "skipped_large_body"
    # 所有落盘文件（含 index 文本）不含明文 secret。
    assert secret.encode() not in _all_files_bytes(installed)
    idx = p1a_trace.finalize_trace(installed)
    v = p1a_trace.verify_trace(installed, idx, secrets=[secret])
    assert v["ok"] is True, v["errors"]
    assert v["redacted_raw_files"] == 2


# ---------------------------------------------------------------------------
# 3) attempt_index 语义 + 跨进程稳定 logical_request_id
# ---------------------------------------------------------------------------

def test_v465_logical_request_id_is_stable_across_processes(installed, trace_dir, http_server, tmp_path):
    def route(req):
        return 200, {"Content-Type": "application/json"}, b'{"code":1,"data":[]}'

    _srv, base = http_server(route)
    url = base + "/api/cn/fund/candlestick"
    parent_token = _fake_secret("LRIDP")
    child_token = _fake_secret("LRIDC")

    def post(token: str) -> None:
        payload = {"stockCode": "510300", "token": token}
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            assert r.status == 200 and json.loads(r.read())["code"] == 1

    post(parent_token)
    parent_rec = _records(trace_dir)[0]
    assert parent_rec["attempt_index"] == 1 and parent_rec["is_retry"] is False

    child_dir = tmp_path / "child-trace"
    child_code = "\n".join([
        "import json, sys, urllib.request",
        "import p1a_trace",
        "assert p1a_trace.install_from_env() is True",
        "url, token = sys.argv[1], sys.argv[2]",
        "for _ in range(2):",
        "    req = urllib.request.Request(url, data=json.dumps({'stockCode': '510300', 'token': token}).encode('utf-8'),",
        "        method='POST', headers={'Content-Type': 'application/json'})",
        "    with urllib.request.urlopen(req, timeout=15) as r:",
        "        assert r.status == 200 and json.loads(r.read())['code'] == 1",
    ])
    env = dict(os.environ)
    env["IIA_P1A_TRACE_DIR"] = str(child_dir)
    env["PYTHONUTF8"] = "1"
    env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.run([sys.executable, "-c", child_code, url, child_token],
                          cwd=str(REPO_ROOT), env=env, capture_output=True, timeout=90)
    assert proc.returncode == 0, (proc.returncode, proc.stdout[-500:], proc.stderr[-1000:])

    child_recs = _records(child_dir)
    assert len(child_recs) == 2
    # 新进程的 attempt_index 仍按单进程语义从 1 开始（v464 语义未变）。
    assert sorted(r["attempt_index"] for r in child_recs) == [1, 2]
    assert sorted(r["is_retry"] for r in child_recs) == [False, True]
    # logical_request_id 跨进程稳定：即使 token 轮换（脱敏后指纹相同）也一致。
    ids = {parent_rec["logical_request_id"], *(r["logical_request_id"] for r in child_recs)}
    fps = {parent_rec["request_fingerprint_sha256"], *(r["request_fingerprint_sha256"] for r in child_recs)}
    assert len(ids) == 1 and "" not in ids
    assert len(fps) == 1
    logical = ids.pop()
    assert logical == "lreq-" + parent_rec["request_fingerprint_sha256"]
    assert logical != parent_rec["txn_id"]
    # 不同 trace 目录的 child 记录也能通过最终校验。
    v_parent = p1a_trace.verify_trace(trace_dir, p1a_trace.finalize_trace(trace_dir))
    v_child = p1a_trace.verify_trace(child_dir, p1a_trace.finalize_trace(child_dir))
    assert v_parent["ok"] is True and v_child["ok"] is True


# ---------------------------------------------------------------------------
# 4) 静态 CI 门禁：只用 urllib；install_from_env wrapper 必须存在
# ---------------------------------------------------------------------------

def _module_root(name: str) -> str:
    return str(name or "").split(".", 1)[0]


def scan_http_client_violations(source: str, filename: str = "<string>") -> list[dict]:
    """AST 扫描：直接 import 或调用 requests/httpx/urllib3/aiohttp 即违规。

    字符串/注释/文档字符串里出现这些词不算（例如 bootstrap.py 的提示文字）。
    """
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as exc:
        return [{"file": filename, "line": exc.lineno or 0, "kind": "syntax_error",
                 "name": "", "detail": str(exc)}]
    violations: list[dict] = []
    aliases: dict[str, str] = {}

    def add(node: ast.AST, kind: str, name: str, detail: str = "") -> None:
        violations.append({"file": filename, "line": getattr(node, "lineno", 0),
                           "kind": kind, "name": name, "detail": detail})

    def root_name(expr: ast.AST) -> str:
        while isinstance(expr, ast.Attribute):
            expr = expr.value
        return expr.id if isinstance(expr, ast.Name) else ""

    def dotted(expr: ast.AST) -> str:
        if isinstance(expr, ast.Name):
            return expr.id
        if isinstance(expr, ast.Attribute):
            prefix = dotted(expr.value)
            return f"{prefix}.{expr.attr}" if prefix else expr.attr
        return ""

    class Visitor(ast.NodeVisitor):
        def visit_Import(self, node: ast.Import) -> None:
            for alias in node.names:
                root = _module_root(alias.name)
                if root in FORBIDDEN_HTTP_CLIENTS:
                    add(node, "import", alias.name)
                    aliases[alias.asname or root] = root
            self.generic_visit(node)

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            root = _module_root(node.module or "")
            if node.level == 0 and root in FORBIDDEN_HTTP_CLIENTS:
                add(node, "import_from", node.module or root)
                for alias in node.names:
                    if alias.name != "*":
                        aliases[alias.asname or alias.name] = root
            self.generic_visit(node)

        def visit_Call(self, node: ast.Call) -> None:
            fn = node.func
            arg0 = node.args[0] if node.args else None
            arg0_value = arg0.value if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str) else None
            if isinstance(fn, ast.Name) and fn.id == "__import__" and arg0_value:
                if _module_root(arg0_value) in FORBIDDEN_HTTP_CLIENTS:
                    add(node, "dynamic_import", arg0_value, "__import__")
            if isinstance(fn, (ast.Name, ast.Attribute)) and (
                    (isinstance(fn, ast.Name) and fn.id == "import_module")
                    or (isinstance(fn, ast.Attribute) and fn.attr == "import_module")):
                if arg0_value and _module_root(arg0_value) in FORBIDDEN_HTTP_CLIENTS:
                    add(node, "dynamic_import", arg0_value, "import_module")
            root = root_name(fn)
            if root in FORBIDDEN_HTTP_CLIENTS or root in aliases:
                add(node, "call", dotted(fn), aliases.get(root, root))
            self.generic_visit(node)

    Visitor().visit(tree)
    return violations


def _runtime_python_files(repo_root: pathlib.Path = REPO_ROOT) -> list[pathlib.Path]:
    """仓库根运行时代码：根目录 *.py + iia 包；不含 tests/stats、缓存、报告、*.md。"""
    root = pathlib.Path(repo_root)
    files = sorted(p for p in root.glob("*.py") if p.is_file())
    iia = root / "iia"
    if iia.is_dir():
        files.extend(sorted(p for p in iia.rglob("*.py")
                            if "__pycache__" not in p.parts))
    return files


def test_v465_static_gate_flags_forbidden_http_clients():
    bad_sources = {
        "import_requests.py": "import requests\n",
        "from_httpx.py": "from httpx import Client\n",
        "import_urllib3_alias.py": "import urllib3 as u3\n\nu3.PoolManager()\n",
        "aiohttp_client_session.py": (
            "import aiohttp\n\n"
            "async def f():\n"
            "    return aiohttp.ClientSession()\n"
        ),
        "call_requests_get.py": "requests.get('https://example.invalid')\n",
        "httpx_client_call.py": "import httpx\nhttpx.Client()\n",
        "dynamic_import_module.py": (
            "import importlib\n"
            "m = importlib.import_module('requests.sessions')\n"
        ),
        "dynamic_dunder_import.py": "m = __import__('httpx')\n",
        "from_import_call.py": (
            "from urllib3.util.retry import Retry\n"
            "Retry()\n"
        ),
        "from_requests_import_call.py": (
            "from requests import get as http_get\n"
            "http_get('https://example.invalid')\n"
        ),
    }
    for name, source in bad_sources.items():
        assert scan_http_client_violations(source, name), f"expected violation: {name}"

    good_sources = {
        "urllib_only.py": (
            "import urllib.request\n"
            "with urllib.request.urlopen('http://example.invalid') as r:\n"
            "    r.read()\n"
        ),
        "words_in_string_and_comment.py": (
            "# requests / httpx / urllib3 / aiohttp 只在注释里出现\n"
            "print('取数阶段再引入 requests（届时会提示）')\n"
        ),
        "relative_import.py": "from . import requests\n",
        "identifier_contains_name.py": "urllib3_word = 1\nprint(urllib3_word)\n",
    }
    for name, source in good_sources.items():
        assert scan_http_client_violations(source, name) == [], f"unexpected violation: {name}"


def test_v465_repo_runtime_uses_only_stdlib_urllib_for_http():
    files = _runtime_python_files(REPO_ROOT)
    names = {p.name for p in files}
    assert len(files) >= 90
    assert {"p1a_trace.py", "data_source.py", "screen.py", "atlas.py"} <= names
    # 测试/统计代码与文档不在扫描范围内（它们可以自由提及库名）。
    assert "test_v465_http_hardening.py" not in names

    violations: list[dict] = []
    imported_roots: set[str] = set()
    for path in files:
        text = path.read_text(encoding="utf-8")
        rel = str(path.relative_to(REPO_ROOT))
        violations.extend(scan_http_client_violations(text, rel))
        tree = ast.parse(text, filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_roots.add(_module_root(alias.name))
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                imported_roots.add(_module_root(node.module))
    assert violations == [], violations[:20]
    # 当前仓库运行时代码只引 stdlib urllib（及 stdlib http.client 等底层模块），
    # 没有任何被禁的第三方 HTTP 客户端；且确实在使用 urllib。
    assert not (imported_roots & set(FORBIDDEN_HTTP_CLIENTS))
    assert "urllib" in imported_roots
    p1a_source = (REPO_ROOT / "p1a_trace.py").read_text(encoding="utf-8")
    assert "import urllib.request" in p1a_source


def _find_toplevel_function(tree: ast.Module, name: str) -> ast.FunctionDef:
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"function not found: {name}")


def test_v465_install_from_env_ast_contract_has_urlopen_wrapper():
    source = (REPO_ROOT / "p1a_trace.py").read_text(encoding="utf-8")
    tree = ast.parse(source)

    install_fn = _find_toplevel_function(tree, "install_from_env")
    assigned_wrapper = False
    for node in ast.walk(install_fn):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if (isinstance(target, ast.Attribute) and target.attr == "urlopen"
                    and isinstance(target.value, ast.Attribute)
                    and target.value.attr == "request"
                    and isinstance(target.value.value, ast.Name)
                    and target.value.value.id == "urllib"
                    and isinstance(node.value, ast.Name) and node.value.id == "wrapper"):
                assigned_wrapper = True
    assert assigned_wrapper, "install_from_env must assign urllib.request.urlopen = wrapper"

    make_fn = _find_toplevel_function(tree, "_make_wrapper")
    wrapper_marker = False
    for node in ast.walk(make_fn):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if (isinstance(target, ast.Attribute)
                    and target.attr == "_iia_p1a_trace_wrapper"
                    and isinstance(node.value, ast.Constant) and node.value.value is True):
                wrapper_marker = True
    assert wrapper_marker, "_make_wrapper must mark the wrapper with _iia_p1a_trace_wrapper"


def test_v465_install_from_env_really_installs_urlopen_wrapper(monkeypatch, trace_dir):
    before = urllib.request.urlopen
    assert p1a_trace.is_installed() is False

    # env 为空：不包装
    monkeypatch.delenv("IIA_P1A_TRACE_DIR", raising=False)
    assert p1a_trace.install_from_env() is False
    assert urllib.request.urlopen is before

    monkeypatch.setenv("IIA_P1A_TRACE_DIR", str(trace_dir))
    assert p1a_trace.install_from_env() is True
    wrapper = urllib.request.urlopen
    assert wrapper is not before
    assert getattr(wrapper, "_iia_p1a_trace_wrapper", False) is True
    assert getattr(wrapper, "_iia_p1a_original", None) is before
    assert getattr(wrapper, "_iia_p1a_state", None) is not None
    assert p1a_trace.is_installed() is True
    # 幂等：重复安装复用同一个 wrapper
    assert p1a_trace.install_from_env() is True
    assert urllib.request.urlopen is wrapper

    assert p1a_trace.uninstall() is True
    assert urllib.request.urlopen is before
    assert p1a_trace.is_installed() is False
