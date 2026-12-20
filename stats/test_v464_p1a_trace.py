# -*- coding: utf-8 -*-
"""v464 P1a：p1a_trace 逐请求 HTTP 原始回执 recorder 回归测试。

覆盖：成功普通 JSON/gzip、HTTPError body 仍可读、重试 attempt 计数、脱敏、
raw hash、多线程/多进程并发追加、finalize / verify。
"""
from __future__ import annotations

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
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.response

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import p1a_trace  # noqa: E402


# ---------------------------------------------------------------------------
# 基座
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


def _records(trace_dir: pathlib.Path) -> list[dict]:
    out: list[dict] = []
    for p in sorted(pathlib.Path(trace_dir).glob("transactions-*.jsonl")):
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
    return out


def _all_files_bytes(trace_dir: pathlib.Path) -> bytes:
    chunks: list[bytes] = []
    for p in sorted(pathlib.Path(trace_dir).rglob("*")):
        if not p.is_file():
            continue
        raw = p.read_bytes()
        chunks.append(raw)
        if raw[:2] == b"\x1f\x8b":
            try:
                chunks.append(gzip.decompress(raw))
            except Exception:
                pass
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


def _json_route(obj: dict, *, status: int = 200, headers: dict | None = None,
                gzip_: bool = False):
    payload = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    hdrs = {"Content-Type": "application/json", **(headers or {})}
    if gzip_:
        payload = gzip.compress(payload)
        hdrs["Content-Encoding"] = "gzip"
    return lambda req: (status, hdrs, payload)


def _post_json(url: str, obj: dict, *, headers: dict | None = None, timeout: float = 10):
    req = urllib.request.Request(
        url, data=json.dumps(obj).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read()


# ---------------------------------------------------------------------------
# 1) 安装/卸载 幂等 + source / input_key / page 规则
# ---------------------------------------------------------------------------

def test_v464_install_and_uninstall_idempotent(monkeypatch, tmp_path, http_server):
    calls: list[str] = []

    def route(req):
        calls.append(req["path"])
        return 200, {"Content-Type": "application/json"}, b'{"code":1,"data":[]}'

    _srv, base = http_server(route)
    before = urllib.request.urlopen

    # env 为空：不包装
    monkeypatch.delenv("IIA_P1A_TRACE_DIR", raising=False)
    assert p1a_trace.install_from_env() is False
    assert urllib.request.urlopen is before
    assert p1a_trace.is_installed() is False

    d1 = tmp_path / "t1"
    monkeypatch.setenv("IIA_P1A_TRACE_DIR", str(d1))
    assert p1a_trace.install_from_env() is True
    wrapper = urllib.request.urlopen
    assert wrapper is not before and p1a_trace.is_installed() is True
    # 重复安装：同一包装对象，不叠加、不重置 attempt
    assert p1a_trace.install_from_env() is True
    assert urllib.request.urlopen is wrapper

    with urllib.request.urlopen(base + "/x", timeout=5) as r:
        assert r.read() == b'{"code":1,"data":[]}'
    assert len(_records(d1)) == 1
    assert _records(d1)[0]["attempt_index"] == 1
    assert p1a_trace.install_from_env() is True  # 幂等调用不得重置计数
    with urllib.request.urlopen(base + "/x", timeout=5) as r:
        r.read()
    recs = _records(d1)
    assert [x["attempt_index"] for x in recs] == [1, 2]
    assert [x["is_retry"] for x in recs] == [False, True]

    # env 清空：卸载回原 urlopen，不再记录
    monkeypatch.setenv("IIA_P1A_TRACE_DIR", "   ")
    assert p1a_trace.install_from_env() is False
    assert urllib.request.urlopen is before
    assert p1a_trace.is_installed() is False
    with urllib.request.urlopen(base + "/after-off", timeout=5) as r:
        r.read()
    assert len(_records(d1)) == 2
    # 关闭后再次打开（换目录）：新状态、attempt 从 1 起
    d2 = tmp_path / "t2"
    monkeypatch.setenv("IIA_P1A_TRACE_DIR", str(d2))
    assert p1a_trace.install_from_env() is True
    with urllib.request.urlopen(base + "/x", timeout=5) as r:
        r.read()
    recs2 = _records(d2)
    assert len(recs2) == 1 and recs2[0]["attempt_index"] == 1
    assert not list(d1.glob("transactions-*.jsonl"))[0].read_text(encoding="utf-8").count("after-off")
    # 手动卸载
    assert p1a_trace.uninstall() is True
    assert urllib.request.urlopen is before
    assert p1a_trace.uninstall() is False


@pytest.mark.parametrize("url,expected", [
    ("https://open.lixinger.com/api/cn/fund/candlestick", "lixinger_fund"),
    ("https://open.lixinger.com/api/cn/fund/fees", "lixinger_fund"),
    ("https://open.lixinger.com/api/cn/fund/net-value", "lixinger_fund"),
    ("https://open.lixinger.com/api/cn/index/fundamental", "lixinger_index"),
    ("https://open.lixinger.com/api/hk/index/fs/hybrid", "lixinger_fs"),
    ("https://open.lixinger.com/api/cn/index/tracking-fund", "lixinger_tracking"),
    ("https://open.lixinger.com/api/cn/index", "lixinger_meta"),
    ("https://open.lixinger.com/api/cn/index/constituents?date=latest", "lixinger_meta"),
    ("http://yunhq.sse.com.cn:32041/v1/sh1/dayk/510300?begin=0&end=100000", "sse_eod"),
    ("https://www.szse.cn/api/market/ssjjhq/getHistoryData?cycleType=32&marketId=1&code=510300", "szse_eod"),
    ("https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param=sh510300,day,2026-12-01,2026-12-18,30",
     "tencent_daily"),
    ("https://api.fund.eastmoney.com/f10/lsjz?fundCode=510300&pageIndex=1", "eastmoney_nav"),
    ("https://fundf10.eastmoney.com/jjfl_510300.html", "eastmoney_fee"),
    ("https://fundf10.eastmoney.com/jbgk_510300.html", "eastmoney_fee"),
    ("https://fund.eastmoney.com/510300.html", "eastmoney_fee"),
    ("https://query.sse.com.cn/commonQuery.do?sqlId=COMMON_SSE_ETF", "sse_shares"),
    ("https://query.sse.com.cn/commonSoaQuery.do?sqlId=FUND_LIST&fundType=00", "candidate_b_sse"),
    ("https://fund.szse.cn/api/report/ShowReport/data?SHOWTYPE=JSON&CATALOGID=1000_lf", "szse_shares"),
    ("https://www.szse.cn/api/report/ShowReport/data?SHOWTYPE=JSON&CATALOGID=fund_etf", "candidate_b_szse"),
    ("https://www.csindex.com.cn/csindex-home/index-list/queryByIndexCode/000300",
     "candidate_b_csindex"),
    ("https://example.com/foo/bar", "unknown"),
    ("not a url", "unknown"),
])
def test_v464_source_inference_table(url, expected):
    assert p1a_trace.infer_source(url) == expected
    if url != "not a url":
        assert p1a_trace.infer_source(urllib.request.Request(url)) == expected


@pytest.mark.parametrize("url,payload,expected", [
    ("https://open.lixinger.com/api/cn/index/fundamental",
     {"stockCodes": ["000300", "000905"], "stockCode": "510300"}, "000300"),
    ("https://open.lixinger.com/api/cn/index/fundamental",
     {"stockCodes": [], "stockCode": "510300", "code": "000905"}, "510300"),
    ("https://open.lixinger.com/api/cn/index/fundamental",
     {"stockCode": "510300", "code": "000905", "indexCode": "931152"}, "510300"),
    ("https://open.lixinger.com/api/cn/index/fundamental", {"code": "000905"}, "000905"),
    ("https://open.lixinger.com/api/cn/index/fundamental", {"indexCode": "931152"}, "931152"),
    ("https://open.lixinger.com/api/cn/index/fundamental?code=111111",
     {"stockCodes": ["000300"]}, "000300"),
    ("https://example.com/x?code=510300&other=1", None, "510300"),
    ("https://example.com/x?stockCode=159915", None, "159915"),
    ("https://example.com/x?indexCode=000300", None, "000300"),
    ("https://api.fund.eastmoney.com/f10/lsjz?fundCode=510300&pageIndex=1", None, "510300"),
    ("https://fund.szse.cn/api/report/ShowReport/data?SHOWTYPE=JSON&txtDm=159915", None, "159915"),
    ("https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param=sz159915,day,2026-01-01,2026-02-01,30",
     None, "159915"),
    ("https://www.csindex.com.cn/csindex-home/index-list/queryByIndexCode/000300", None, "000300"),
    ("http://yunhq.sse.com.cn:32041/v1/sh1/dayk/510300?begin=0", None, "510300"),
    ("https://fundf10.eastmoney.com/jjfl_510300.html", None, "510300"),
    ("https://example.com/foo/bar", None, "bar"),
    ("https://example.com/", None, ""),
    ("https://example.com", None, ""),
    ("https://example.com/x?code=510300", {"stockCode": "510300", "code": "000905"}, "510300"),
])
def test_v464_input_key_extraction(url, payload, expected):
    assert p1a_trace._extract_input_key(url, payload) == expected


def test_v464_page_extraction():
    assert p1a_trace._extract_page("pageIndex=3&pageSize=5", None) == 3
    assert p1a_trace._extract_page("PAGENO=2&SHOWTYPE=JSON", None) == 2
    assert p1a_trace._extract_page("pageHelp.pageNo=4&pageHelp.pageSize=100", None) == 4
    assert p1a_trace._extract_page("", {"page": 5}) == 5
    assert p1a_trace._extract_page("", {"pageHelp": {"pageNo": 6}}) == 6
    assert p1a_trace._extract_page("pageIndex=2", {"pageNum": 3}) == 3  # body 优先
    assert p1a_trace._extract_page("", {}) is None
    assert p1a_trace._extract_page("", None) is None


@pytest.mark.parametrize("obj,is_err,kind_prefix", [
    ({"code": 1, "data": []}, False, ""),
    ({"code": 0, "data": {}}, False, ""),
    ({"code": "200", "msg": "success", "data": []}, False, ""),
    ({"ErrCode": 0, "ErrMsg": "", "Success": True, "Data": {}}, False, ""),
    ({"error": {"name": "Unauthorized", "message": "bad"}}, True, "business_error:Unauthorized"),
    ({"code": 500, "msg": "boom"}, True, "business_code_500"),
    ({"Success": False, "message": "x"}, True, "business_error"),
    ({"status": "error"}, True, "business_error"),
    ({"error": "boom"}, True, "business_error"),
    ({"data": []}, False, ""),
])
def test_v464_json_business_status_rules(obj, is_err, kind_prefix):
    got_err, kind, _msg = p1a_trace._inspect_json_business(obj)
    assert got_err is is_err
    if is_err:
        assert kind.startswith(kind_prefix)
    else:
        assert kind == ""


# ---------------------------------------------------------------------------
# 2) 成功：普通 JSON / gzip、响应透明性
# ---------------------------------------------------------------------------

def test_v464_success_plain_json_transparency_and_record(installed, http_server):
    body = json.dumps({"code": 1, "data": [{"stockCode": "510300", "name": "沪深300ETF"}],
                       "marker": "UNIQUE-BODY-MARKER"},
                      ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8", "Retry-After": "5",
               "X-RateLimit-Remaining": "10", "X-RateLimit-Limit": "36"}

    def route(req):
        return 200, dict(headers), body

    srv, base = http_server(route)
    url = base + "/api/cn/fund/candlestick?pageIndex=2"
    token = _fake_secret("PLAIN")
    auth = _fake_secret("AUTH")
    payload = {"stockCode": "510300", "startDate": "2026-12-01",
               "endDate": "2026-12-18", "token": token}
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {auth}"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        assert resp.status == 200 and resp.code == 200 and resp.getcode() == 200
        assert resp.reason == "OK"
        assert resp.geturl() == url
        assert resp.headers.get("Retry-After") == "5"
        assert resp.info() is resp.headers
        assert resp.getheader("Content-Type", "").startswith("application/json")
        assert ("Retry-After", "5") in resp.getheaders()
        first = resp.read(7)
        rest = resp.read()
        assert first + rest == body
        assert resp.read() == b""
        assert resp.closed is False
    assert resp.closed is True
    with pytest.raises(ValueError):
        resp.read()
    # 调用者发出的请求原样到达服务器（记录器不改请求）
    assert len(srv.requests) == 1
    got_req = srv.requests[0]
    assert got_req["path"] == "/api/cn/fund/candlestick"
    assert json.loads(got_req["body"].decode()) == payload
    assert got_req["headers"].get("Authorization") == f"Bearer {auth}"

    recs = _records(installed)
    assert len(recs) == 1
    rec = recs[0]
    assert rec["ts_utc"] == rec["started_at"]
    assert rec["process_id"] == os.getpid()
    assert rec["thread_id"] == threading.get_ident()
    assert rec["attempt_index"] == 1 and rec["is_retry"] is False
    assert rec["source"] == "unknown"  # 127.0.0.1 不在来源表
    assert rec["input_key"] == "510300"
    assert rec["method"] == "POST"
    assert rec["endpoint"] == base + "/api/cn/fund/candlestick"
    assert rec["url_path"] == "/api/cn/fund/candlestick"
    assert rec["query_redacted"] == "pageIndex=2"
    assert rec["request_payload_redacted"] == {
        "stockCode": "510300", "startDate": "2026-12-01", "endDate": "2026-12-18"}
    assert len(rec["request_fingerprint_sha256"]) == 64
    assert rec["page"] == 2
    assert rec["http_status"] == 200
    assert rec["business_status"] == "ok"
    assert rec["error_type"] == "" and rec["error_message_redacted"] == ""
    assert rec["response_content_encoding"] == ""
    assert rec["response_content_type"].startswith("application/json")
    assert rec["raw_response_sha256"] == _sha(body)
    assert rec["raw_response_bytes"] == len(body)
    assert rec["raw_redacted"] is False
    assert rec["raw_stored_sha256"] == _sha(body)
    assert rec["raw_stored_bytes"] == len(body)
    assert rec["raw_path"] == f"raw/{rec['txn_id']}.bin"
    raw_file = installed / rec["raw_path"]
    assert raw_file.is_file() and raw_file.read_bytes() == body
    assert rec["raw_decoded_sha256"] == "" and rec["decoded_response_bytes"] is None
    assert rec["rate_limit_headers"] == {
        "Retry-After": "5", "X-RateLimit-Remaining": "10", "X-RateLimit-Limit": "36"}
    assert rec["parser_version"] == "p1a-trace/1"
    assert rec["unit_currency"] == ""
    assert rec["duration_ms"] >= 0
    # 结构化记录里无 token / Authorization 明文
    line_text = next(installed.glob("transactions-*.jsonl")).read_text(encoding="utf-8")
    assert token not in line_text and auth not in line_text
    assert "authorization" not in line_text.lower()
    # raw 响应里本来就没有 token；全文扫描也不应出现
    assert token.encode() not in _all_files_bytes(installed)
    assert auth.encode() not in _all_files_bytes(installed)
    # index 不重复内嵌响应体
    idx = p1a_trace.finalize_trace(installed)
    idx_text = (installed / "p1a_transactions.json").read_text(encoding="utf-8")
    assert "UNIQUE-BODY-MARKER" not in idx_text
    assert "raw_base64" not in idx_text
    assert idx["transactions"][0]["raw_response_bytes"] == len(body)
    assert idx["transactions"][0]["raw_path"] == rec["raw_path"]
    v = p1a_trace.verify_trace(installed, installed / "p1a_transactions.json")
    assert v["ok"] is True and v["errors"] == []


def test_v464_success_gzip_raw_bytes_and_decoded_hash(installed, http_server):
    plain = json.dumps({"code": 1, "data": [{"stockCode": "000300", "cp": 4000.5}]},
                       ensure_ascii=False).encode("utf-8")
    gz = gzip.compress(plain)
    headers = {"Content-Type": "application/json", "Content-Encoding": "gzip",
               "Retry-After": "3"}
    _srv, base = http_server(lambda req: (200, dict(headers), gz))
    gzip_token = _fake_secret("GZIP")
    status, raw = _post_json(base + "/api/cn/index/fundamental",
                             {"stockCodes": ["000300"], "token": gzip_token,
                              "startDate": "2026-12-01"})
    assert status == 200
    assert raw == gz
    assert gzip.decompress(raw) == plain
    rec = _records(installed)[0]
    assert rec["business_status"] == "ok"
    assert rec["response_content_encoding"] == "gzip"
    assert rec["raw_response_sha256"] == _sha(gz)  # 压缩原字节的哈希，不是解压后的
    assert rec["raw_response_bytes"] == len(gz)
    assert (installed / rec["raw_path"]).read_bytes() == gz
    assert rec["raw_decoded_sha256"] == _sha(plain)
    assert rec["decoded_response_bytes"] == len(plain)
    assert rec["raw_redacted"] is False
    assert rec["raw_stored_sha256"] == _sha(gz)
    assert rec["rate_limit_headers"] == {"Retry-After": "3"}
    idx = p1a_trace.finalize_trace(installed)
    assert p1a_trace.verify_trace(installed, idx)["ok"] is True


# ---------------------------------------------------------------------------
# 3) HTTPError / 业务错误 / 网络错误
# ---------------------------------------------------------------------------

def test_v464_http_error_body_preserved_and_recorded(installed, http_server):
    token = _fake_secret("ERR")
    plain_err = json.dumps({"error": {"name": "Forbidden", "message": f"denied for token {token}"}},
                           ensure_ascii=False).encode("utf-8")
    gz = gzip.compress(plain_err)
    headers = {"Content-Type": "application/json", "Content-Encoding": "gzip",
               "Retry-After": "7"}
    _srv, base = http_server(lambda req: (403, dict(headers), gz))
    url = base + "/api/cn/index/fundamental"
    payload = {"stockCodes": ["000300"], "token": token}
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as ei:
        urllib.request.urlopen(req, timeout=10)
    err = ei.value
    assert err.code == 403 and err.reason == "Forbidden" and err.msg == "Forbidden"
    assert err.geturl() == url and err.url == url
    assert err.headers.get("Retry-After") == "7"
    assert err.headers.get("Content-Encoding") == "gzip"
    body = err.read()
    assert body == gz  # 上层仍能读到原始 gzip body
    assert token in gzip.decompress(body).decode("utf-8")
    assert err.read() == b""  # 再读仍是 EOF（与普通 HTTPError 一致）
    err.close()

    rec = _records(installed)[0]
    assert rec["http_status"] == 403
    assert rec["business_status"] == "http_403"
    assert rec["error_type"] == "HTTPError"
    assert "denied" in rec["error_message_redacted"]
    assert token not in rec["error_message_redacted"]
    assert "REDACTED" in rec["error_message_redacted"]
    assert rec["attempt_index"] == 1 and rec["is_retry"] is False
    assert rec["response_content_encoding"] == "gzip"
    assert rec["raw_response_sha256"] == _sha(gz)  # wire bytes（含回显 token）
    assert rec["raw_response_bytes"] == len(gz)
    # 响应回显 token → 落盘 raw 是脱敏副本，不再是 wire bytes
    assert rec["raw_redacted"] is True
    stored = (installed / rec["raw_path"]).read_bytes()
    assert stored != gz
    assert rec["raw_stored_sha256"] == _sha(stored)
    assert rec["raw_stored_bytes"] == len(stored)
    assert rec["raw_response_sha256"] != rec["raw_stored_sha256"]
    stored_plain = gzip.decompress(stored)
    assert token.encode() not in stored and token.encode() not in stored_plain
    assert rec["raw_decoded_sha256"] == _sha(stored_plain)
    assert rec["decoded_response_bytes"] == len(stored_plain)
    assert rec["rate_limit_headers"] == {"Retry-After": "7"}
    # 调用者拿到的 body 仍含 token（行为不变），但 trace 文件绝不含明文
    assert token.encode() not in _all_files_bytes(installed)
    idx = p1a_trace.finalize_trace(installed)
    v = p1a_trace.verify_trace(installed, idx)
    assert v["ok"] is True, v["errors"]
    assert v["redacted_raw_files"] == 1


def test_v464_http_error_rate_limit_business_status(installed, http_server):
    plain = json.dumps({"error": {"name": "TooManyRequests", "message": "slow down"}}).encode()
    headers = {"Content-Type": "application/json", "Retry-After": "60",
               "X-RateLimit-Reset": "1234567890"}

    def route(req):
        if req["path"] == "/rate":
            return 429, dict(headers), plain
        return 404, {"Content-Type": "application/json"}, b'{"error":{"message":"missing"}}'

    _srv, base = http_server(route)
    for path, expected in (("/rate", 429), ("/missing", 404)):
        with pytest.raises(urllib.error.HTTPError) as ei:
            urllib.request.urlopen(base + path, timeout=10)
        assert ei.value.code == expected
        assert json.loads(ei.value.read())["error"]["message"]
    recs = _records(installed)
    assert [r["http_status"] for r in recs] == [429, 404]
    assert [r["business_status"] for r in recs] == ["http_429", "http_404"]
    assert recs[0]["rate_limit_headers"] == {"Retry-After": "60", "X-RateLimit-Reset": "1234567890"}
    assert recs[0]["raw_redacted"] is False
    assert recs[1]["error_message_redacted"] == "missing"
    assert recs[1]["raw_response_sha256"] == _sha(b'{"error":{"message":"missing"}}')


def test_v464_json_200_business_error_and_success_shapes(installed, http_server):
    err_body = json.dumps({"code": 0, "error": {"name": "Unauthorized", "message": "bad token"},
                           "data": None}).encode()
    tencent_body = b'{"code":0,"msg":"","data":{"sh510300":{"day":[]}}}'
    csindex_body = b'{"code":"200","msg":"success","data":[]}'

    def route(req):
        if req["path"] == "/err":
            return 200, {"Content-Type": "application/json"}, err_body
        if req["path"] == "/tx":
            return 200, {"Content-Type": "application/json"}, tencent_body
        return 200, {"Content-Type": "application/json"}, csindex_body

    _srv, base = http_server(route)
    # 调用者仍正常拿到 200 响应体
    with urllib.request.urlopen(base + "/err", timeout=10) as r:
        assert r.status == 200 and r.read() == err_body
    for path in ("/tx", "/cs"):
        with urllib.request.urlopen(base + path, timeout=10) as r:
            r.read()
    recs = _records(installed)
    assert recs[0]["http_status"] == 200
    assert recs[0]["business_status"] == "error"
    assert recs[0]["error_type"].startswith("business_error:")
    assert "bad token" in recs[0]["error_message_redacted"]
    assert recs[1]["business_status"] == "ok"
    assert recs[2]["business_status"] == "ok"
    for rec in recs:
        assert rec["raw_response_sha256"] == _sha((installed / rec["raw_path"]).read_bytes())


def test_v464_network_error_and_timeout_recorded(installed, http_server):
    # 1) 连接拒绝（取一个刚关闭的端口）
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    with pytest.raises(Exception) as ei:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/x", timeout=1.5)
    assert isinstance(ei.value, (urllib.error.URLError, OSError))

    # 2) 超时
    def slow_route(req):
        if req["path"] == "/slow":
            time.sleep(0.7)
        return 200, {"Content-Type": "application/json"}, b'{"code":1,"data":[]}'

    _srv, base = http_server(slow_route)
    with pytest.raises(Exception) as ei2:
        urllib.request.urlopen(base + "/slow", timeout=0.15)
    assert isinstance(ei2.value, (urllib.error.URLError, TimeoutError, OSError))

    recs = _records(installed)
    assert len(recs) == 2
    for rec in recs:
        assert rec["business_status"] == "network_error"
        assert rec["http_status"] is None
        assert rec["error_type"]
        assert rec["error_message_redacted"]
        assert rec["raw_path"] and (installed / rec["raw_path"]).is_file()
        assert (installed / rec["raw_path"]).read_bytes() == b""
        assert rec["raw_response_bytes"] == 0
        assert rec["raw_response_sha256"] == _sha(b"")
        assert rec["raw_decoded_sha256"] == "" and rec["decoded_response_bytes"] is None
        assert rec["attempt_index"] == 1 and rec["is_retry"] is False
    assert recs[1]["error_type"] in ("URLError", "TimeoutError")
    idx = p1a_trace.finalize_trace(installed)
    assert idx["failed"] == 2 and idx["missing_raw_count"] == 0
    assert idx["by_business_status"] == {"network_error": 2}
    assert p1a_trace.verify_trace(installed, idx)["ok"] is True


# ---------------------------------------------------------------------------
# 4) 重试计数 / 脱敏 / 回显
# ---------------------------------------------------------------------------

def test_v464_retry_attempts_and_token_rotation_fingerprint(installed, http_server):
    counter = {"n": 0}

    def route(req):
        counter["n"] += 1
        if counter["n"] <= 2:
            return 503, {"Content-Type": "application/json", "Retry-After": "1"}, \
                b'{"error":{"message":"busy"}}'
        return 200, {"Content-Type": "application/json"}, b'{"code":1,"data":[]}'

    _srv, base = http_server(route)
    url = base + "/api/cn/fund/candlestick"
    tokens = [_fake_secret("ROTATE1"), _fake_secret("ROTATE2"), _fake_secret("ROTATE3")]
    for i, tok in enumerate(tokens):
        body = {"stockCode": "510300", "startDate": "2026-12-01", "token": tok}
        try:
            _post_json(url, body)
        except urllib.error.HTTPError as exc:
            assert exc.code == 503 and json.loads(exc.read())["error"]["message"] == "busy"
            assert i < 2
    recs = _records(installed)
    assert len(recs) == 3
    assert [r["attempt_index"] for r in recs] == [1, 2, 3]
    assert [r["is_retry"] for r in recs] == [False, True, True]
    assert len({r["request_fingerprint_sha256"] for r in recs}) == 1
    assert all(r["request_payload_redacted"] == {"stockCode": "510300", "startDate": "2026-12-01"}
               for r in recs)
    assert [r["business_status"] for r in recs] == ["http_503", "http_503", "ok"]
    assert recs[0]["rate_limit_headers"] == {"Retry-After": "1"}
    line_text = next(installed.glob("transactions-*.jsonl")).read_text(encoding="utf-8")
    for tok in tokens:
        assert tok not in line_text
    # 不同请求体 / 不同 URL → 各自 attempt 1
    _post_json(url, {"stockCode": "159915", "startDate": "2026-12-01", "token": tokens[0]})
    _post_json(base + "/api/other", {"stockCode": "510300", "token": tokens[0]})
    recs = _records(installed)
    assert [r["attempt_index"] for r in recs[-2:]] == [1, 1]
    assert len({recs[-1]["request_fingerprint_sha256"], recs[-2]["request_fingerprint_sha256"],
                recs[0]["request_fingerprint_sha256"]}) == 3
    # token 只在 URL query 里轮换 → fingerprint 仍稳定，query 脱敏
    qsecrets = [_fake_secret("QROT1"), _fake_secret("QROT2")]
    for qsecret in qsecrets:
        qurl = (base + "/api/cn/fund/candlestick?fundCode=510300&token="
                + qsecret + "&pageIndex=2")
        with urllib.request.urlopen(qurl, timeout=10) as r:
            r.read()
    recs = _records(installed)[-2:]
    assert [r["attempt_index"] for r in recs] == [1, 2]
    assert recs[0]["request_fingerprint_sha256"] == recs[1]["request_fingerprint_sha256"]
    assert recs[0]["query_redacted"] == recs[1]["query_redacted"]
    assert recs[0]["query_redacted"] == "fundCode=510300&token=REDACTED&pageIndex=2"
    assert recs[0]["endpoint"] == base + "/api/cn/fund/candlestick"
    assert recs[0]["input_key"] == "510300" and recs[0]["page"] == 2
    line_text = next(installed.glob("transactions-*.jsonl")).read_text(encoding="utf-8")
    assert all(qsecret not in line_text for qsecret in qsecrets)


def test_v464_request_and_query_redaction_with_lixinger_source(monkeypatch, tmp_path):
    trace_dir = tmp_path / "trace"
    token = _fake_secret("LX")
    nested_token = _fake_secret("NESTED")
    auth = _fake_secret("AUTH")
    calls: list[dict] = []

    def fake_urlopen(url, data=None, timeout=None, **kwargs):
        req = url if isinstance(url, urllib.request.Request) else None
        full_url = req.full_url if req is not None else str(url)
        calls.append({"url": full_url, "data": req.data if req is not None else data,
                      "headers": dict(req.header_items()) if req is not None else {},
                      "timeout": timeout})
        body = gzip.compress(b'{"code":1,"data":[{"stockCode":"000300"}]}')
        return _addinfourl(full_url, body, 200,
                           {"Content-Type": "application/json", "Content-Encoding": "gzip"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("IIA_P1A_TRACE_DIR", str(trace_dir))
    assert p1a_trace.install_from_env() is True

    payload = {
        "token": token,
        "stockCodes": ["000300"],
        "startDate": "2026-12-01",
        "metricsList": ["cp", "pe_ttm.mcw"],
        "nested": {"access_token": nested_token, "keep": True},
        "authorization": f"Bearer {auth}",
        "callback": f"https://example.invalid/cb?token={token}&x=1",
        "note": f"Authorization: Bearer {auth}",
    }
    req = urllib.request.Request(
        "https://open.lixinger.com/api/cn/index/fundamental",
        data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {auth}"})
    with urllib.request.urlopen(req, timeout=17) as resp:
        assert resp.status == 200
        assert gzip.decompress(resp.read()) == b'{"code":1,"data":[{"stockCode":"000300"}]}'
    # 调用者实际发出的请求未变（token / Authorization 仍在 wire 上）
    assert calls[0]["timeout"] == 17
    assert json.loads(calls[0]["data"].decode())["token"] == token
    assert calls[0]["headers"].get("Authorization") == f"Bearer {auth}"

    rec = _records(trace_dir)[0]
    assert rec["source"] == "lixinger_index"
    assert rec["input_key"] == "000300"
    assert rec["endpoint"] == "https://open.lixinger.com/api/cn/index/fundamental"
    assert rec["url_path"] == "/api/cn/index/fundamental"
    assert rec["query_redacted"] == ""
    rp = rec["request_payload_redacted"]
    assert rp["stockCodes"] == ["000300"]
    assert rp["startDate"] == "2026-12-01" and rp["metricsList"] == ["cp", "pe_ttm.mcw"]
    assert rp["nested"] == {"keep": True}
    assert "token" not in rp and "authorization" not in rp
    assert rp["callback"] == "https://example.invalid/cb?token=REDACTED&x=1"
    assert rp["note"] == "[REDACTED_HEADER]"
    text = next(trace_dir.glob("transactions-*.jsonl")).read_text(encoding="utf-8")
    for secret in (token, nested_token, auth):
        assert secret not in text
    assert "authorization" not in text.lower()
    assert rec["business_status"] == "ok" and rec["raw_redacted"] is False
    assert p1a_trace.verify_trace(trace_dir, p1a_trace.finalize_trace(trace_dir))["ok"] is True

    # URL query 脱敏 + 来源 lixinger_fund + page 提取
    qsecret = _fake_secret("QUERY")
    qurl = ("https://open.lixinger.com/api/cn/fund/candlestick?"
            "fundCode=510300&token=" + qsecret + "&pageIndex=2")
    with urllib.request.urlopen(
            qurl, data=json.dumps({"stockCode": "510300", "token": token}).encode(),
            timeout=5) as resp:
        resp.read()
    rec2 = _records(trace_dir)[1]
    assert rec2["source"] == "lixinger_fund"
    assert rec2["endpoint"] == "https://open.lixinger.com/api/cn/fund/candlestick"
    assert rec2["url_path"] == "/api/cn/fund/candlestick"
    assert rec2["query_redacted"] == "fundCode=510300&token=REDACTED&pageIndex=2"
    assert rec2["input_key"] == "510300" and rec2["page"] == 2
    assert qsecret not in next(trace_dir.glob("transactions-*.jsonl")).read_text(encoding="utf-8")
    assert any(qsecret in c["url"] for c in calls)  # 发出的是原 URL（未改请求）


def test_v464_response_echo_token_is_sanitized_in_stored_raw(installed, http_server):
    token = _fake_secret("ECHO")
    plain = json.dumps({"code": 1, "echo": {"token": token},
                        "msg": f"token={token}&x=1", "data": [1, 2, 3]}).encode("utf-8")
    gz = gzip.compress(plain)
    headers = {"Content-Type": "application/json", "Content-Encoding": "gzip"}

    def route(req):
        req_obj = json.loads(req["body"].decode("utf-8"))
        assert req_obj["token"] == token  # 服务器确实收到了原 token
        return 200, dict(headers), gz

    _srv, base = http_server(route)
    body = {"stockCode": "510300", "token": token}
    status, raw = _post_json(base + "/echo", body)
    assert status == 200 and raw == gz  # 调用者拿到的仍是 wire 原字节
    assert token in gzip.decompress(raw).decode("utf-8")
    rec = _records(installed)[0]
    assert rec["business_status"] == "ok"
    assert rec["raw_response_sha256"] == _sha(gz)
    assert rec["raw_response_bytes"] == len(gz)
    assert rec["raw_redacted"] is True
    stored = (installed / rec["raw_path"]).read_bytes()
    assert stored != gz
    stored_plain = gzip.decompress(stored)
    assert stored_plain != plain
    assert token.encode() not in stored_plain and token.encode() not in stored
    assert rec["raw_stored_sha256"] == _sha(stored)
    assert rec["raw_stored_bytes"] == len(stored)
    assert rec["raw_decoded_sha256"] == _sha(stored_plain)
    assert rec["decoded_response_bytes"] == len(stored_plain)
    assert rec["raw_response_sha256"] != rec["raw_stored_sha256"]
    assert token.encode() not in _all_files_bytes(installed)
    idx = p1a_trace.finalize_trace(installed)
    v = p1a_trace.verify_trace(installed, idx)
    assert v["ok"] is True, v["errors"]
    assert v["token_leaks"] == [] and v["redacted_raw_files"] == 1
    assert token not in json.dumps(v)


def test_v464_response_echo_authorization_is_sanitized(installed, http_server):
    auth = _fake_secret("AUTHECHO")
    plain = (f"echo Authorization: Bearer {auth}\n"
             f'{{"authorization": "{auth}", "ok": true}}').encode("utf-8")

    def route(req):
        assert req["headers"].get("Authorization") == f"Bearer {auth}"
        return 200, {"Content-Type": "text/plain"}, plain

    _srv, base = http_server(route)
    req = urllib.request.Request(base + "/echo", headers={"Authorization": f"Bearer {auth}"})
    with urllib.request.urlopen(req, timeout=10) as r:
        got = r.read()
    assert got == plain  # 调用者拿到的仍是原响应
    rec = _records(installed)[0]
    assert rec["business_status"] == "ok" and rec["raw_redacted"] is True
    assert rec["raw_response_sha256"] == _sha(plain)
    stored = (installed / rec["raw_path"]).read_bytes()
    assert auth.encode() not in stored
    assert p1a_trace._AUTH_INLINE_RE.search(stored.decode("latin-1")) is None
    assert rec["raw_stored_sha256"] == _sha(stored)
    assert auth not in next(installed.glob("transactions-*.jsonl")).read_text(encoding="utf-8")
    assert auth.encode() not in _all_files_bytes(installed)
    idx = p1a_trace.finalize_trace(installed)
    v = p1a_trace.verify_trace(installed, idx)
    assert v["ok"] is True, v["errors"]
    assert v["token_leaks"] == []


# ---------------------------------------------------------------------------
# 5) 并发：线程 / 进程
# ---------------------------------------------------------------------------

def test_v464_multithread_append_and_attempt_ordering(installed, http_server):
    def route(req):
        obj = json.loads(req["body"].decode("utf-8"))
        return 200, {"Content-Type": "application/json"}, json.dumps(
            {"code": 1, "stockCode": obj.get("stockCode"), "seq": obj.get("seq")}).encode()

    _srv, base = http_server(route)
    url = base + "/api/cn/fund/candlestick"
    thread_token = _fake_secret("THREAD1")
    same_token = _fake_secret("THREAD2")

    def one(i: int) -> int:
        status, raw = _post_json(url, {"stockCode": f"{i % 7:06d}", "seq": i,
                                       "token": thread_token})
        assert status == 200 and json.loads(raw)["seq"] == i
        return i

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        assert sorted(pool.map(one, range(24))) == list(range(24))
    recs = _records(installed)
    assert len(recs) == 24
    assert all(r["attempt_index"] == 1 and r["is_retry"] is False for r in recs)
    assert len({r["txn_id"] for r in recs}) == 24
    assert len(list((installed / "raw").glob("*.bin"))) == 24

    # 并发相同逻辑请求：attempt 1..8 各一次（线程安全计数）
    def same(_: int) -> int:
        status, raw = _post_json(url, {"stockCode": "999999", "token": same_token})
        return status

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(same, range(8))) == [200] * 8
    recs = _records(installed)
    assert len(recs) == 32
    same_batch = recs[24:]
    assert sorted(r["attempt_index"] for r in same_batch) == list(range(1, 9))
    assert len({r["request_fingerprint_sha256"] for r in same_batch}) == 1
    assert [r["is_retry"] for r in sorted(same_batch, key=lambda r: r["attempt_index"])] == \
        [False] + [True] * 7
    for r in recs:
        assert (installed / r["raw_path"]).is_file()
        assert _sha((installed / r["raw_path"]).read_bytes()) == r["raw_response_sha256"]
    idx = p1a_trace.finalize_trace(installed)
    assert idx["total"] == 32 and idx["failed"] == 0
    v = p1a_trace.verify_trace(installed, idx)
    assert v["ok"] is True, v["errors"]
    assert v["checked_transactions"] == 32


def test_v464_multiprocess_per_pid_files(installed, http_server):
    def route(req):
        return 200, {"Content-Type": "application/json"}, b'{"code":1,"data":[]}'

    _srv, base = http_server(route)
    mp_token = _fake_secret("MP")
    child_code = "\n".join([
        "import json, sys, urllib.request",
        "import p1a_trace",
        "assert p1a_trace.install_from_env() is True",
        "base = sys.argv[1]",
        "tok = sys.argv[2]",
        "for i in range(2):",
        "    req = urllib.request.Request(base + '/api/cn/fund/candlestick',",
        "        data=json.dumps({'stockCode': '510300', 'token': tok}).encode(),",
        "        headers={'Content-Type': 'application/json'}, method='POST')",
        "    with urllib.request.urlopen(req, timeout=15) as r:",
        "        assert r.status == 200 and json.loads(r.read())['code'] == 1",
    ])
    env = dict(os.environ)
    env["IIA_P1A_TRACE_DIR"] = str(installed)
    env["PYTHONUTF8"] = "1"
    env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    procs = []
    for i in range(3):
        p = subprocess.Popen([sys.executable, "-c", child_code, base, mp_token], cwd=str(REPO_ROOT),
                             env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        procs.append(p)
    for p in procs:
        out, err = p.communicate(timeout=90)
        assert p.returncode == 0, (p.returncode, out[-500:], err[-1000:])
    files = sorted(installed.glob("transactions-*.jsonl"))
    assert len(files) == 3
    recs = _records(installed)
    assert len(recs) == 6
    assert len({r["process_id"] for r in recs}) == 3
    assert {p.name for p in files} == {f"transactions-{pid}.jsonl" for pid in {r["process_id"] for r in recs}}
    for p in files:
        file_recs = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert len(file_recs) == 2
        assert sorted(r["attempt_index"] for r in file_recs) == [1, 2]
        assert all(r["process_id"] == int(p.stem.split("-")[1]) for r in file_recs)
    assert len({r["request_fingerprint_sha256"] for r in recs}) == 1
    idx = p1a_trace.finalize_trace(installed)
    assert idx["total"] == 6 and idx["failed"] == 0
    assert [t["started_at"] for t in idx["transactions"]] == sorted(
        t["started_at"] for t in idx["transactions"])
    v = p1a_trace.verify_trace(installed, idx)
    assert v["ok"] is True, v["errors"]
    assert v["checked_transactions"] == 6 and v["raw_files_checked"] == 6
    assert mp_token not in _all_files_bytes(installed).decode("utf-8", "replace")
    assert mp_token not in "".join(
        p.read_text(encoding="utf-8") for p in installed.rglob("*.json*"))


# ---------------------------------------------------------------------------
# 6) finalize / verify
# ---------------------------------------------------------------------------

def test_v464_finalize_merges_sorts_summarizes_and_hashes(installed, http_server, tmp_path):
    def route(req):
        if req["path"] == "/ok":
            return 200, {"Content-Type": "application/json"}, b'{"code":1,"data":[{"x":1}]}'
        if req["path"] == "/biz":
            return 200, {"Content-Type": "application/json"}, b'{"code":0,"error":{"message":"e"}}'
        return 403, {"Content-Type": "application/json"}, b'{"error":{"message":"no"}}'

    _srv, base = http_server(route)
    finalize_tokens = [_fake_secret("FINALIZE1"), _fake_secret("FINALIZE2")]
    _post_json(base + "/ok", {"stockCode": "000300", "token": finalize_tokens[0]})
    _post_json(base + "/biz", {"stockCode": "000905", "token": finalize_tokens[1]})
    with pytest.raises(urllib.error.HTTPError):
        _post_json(base + "/no", {"stockCode": "931152"})
    recs = _records(installed)
    assert len(recs) == 3
    assert [r["business_status"] for r in recs] == ["ok", "error", "http_403"]

    # 模拟另一个进程留下的一条更早事务（缺 raw，用于统计 missing_raw）
    early = dict(recs[0])
    early.update({
        "txn_id": "synthetic-earlier-txn", "process_id": 424242,
        "started_at": "2000-01-01T00:00:00.000Z", "ts_utc": "2000-01-01T00:00:00.000Z",
        "ended_at": "2000-01-01T00:00:01.000Z", "source": "tencent_daily",
        "business_status": "ok", "http_status": 200, "raw_path": "", "raw_response_bytes": 0,
        "attempt_index": 1, "is_retry": False, "input_key": "510300",
    })
    other = installed / "transactions-424242.jsonl"
    other.write_text(json.dumps(early, ensure_ascii=False) + "\n", encoding="utf-8")

    index = p1a_trace.finalize_trace(installed)
    default_path = installed / "p1a_transactions.json"
    assert default_path.is_file()
    on_disk = json.loads(default_path.read_text(encoding="utf-8"))
    assert on_disk["canonical_hash"] == index["canonical_hash"]
    assert index["total"] == index["transaction_count"] == 4
    assert index["failed"] == index["failed_count"] == 2  # business error + http_403
    assert index["ok_count"] == 2
    assert index["by_source"] == {"tencent_daily": 1, "unknown": 3}
    assert index["source_counts"] == index["by_source"]
    assert index["missing_raw_count"] == 1 and index["missing_raw"] == ["synthetic-earlier-txn"]
    assert index["malformed_line_count"] == 0
    assert index["transaction_files"] == sorted(p.name for p in installed.glob("transactions-*.jsonl"))
    # 按 started_at 排序：合成的更早一条排第一
    txs = index["transactions"]
    assert txs[0]["txn_id"] == "synthetic-earlier-txn"
    assert [t["started_at"] for t in txs] == sorted(t["started_at"] for t in txs)
    assert len(txs) == 4
    expected_hash = _sha(json.dumps(txs, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode("utf-8"))
    assert index["canonical_hash"] == index["canonical_sha256"] == expected_hash
    # 每条摘要保留 lead 要求的字段，且带 raw_response_bytes
    for key in ("raw_path", "raw_response_sha256", "raw_response_bytes", "http_status",
                "business_status", "started_at", "ended_at", "rate_limit_headers",
                "attempt_index", "input_key", "source", "error_type",
                "request_fingerprint_sha256", "parser_version"):
        assert key in txs[1], key
    assert txs[1]["raw_path"].startswith("raw/") and not os.path.isabs(txs[1]["raw_path"])
    # 不内嵌 raw body / base64
    text = default_path.read_text(encoding="utf-8")
    assert "raw_base64" not in text and "base64" not in text
    assert "data\":[{\"x\":1}]" not in text
    # 自定义 out_path、幂等 canonical hash
    custom = tmp_path / "out" / "custom.json"
    index2 = p1a_trace.finalize_trace(installed, custom)
    assert custom.is_file() and index2["canonical_hash"] == expected_hash
    assert p1a_trace.finalize_trace(installed)["canonical_hash"] == expected_hash
    # 删除 raw → missing_raw_count 增加
    victim = txs[1]["txn_id"]
    (installed / txs[1]["raw_path"]).unlink()
    index3 = p1a_trace.finalize_trace(installed)
    assert index3["missing_raw_count"] == 2
    assert victim in index3["missing_raw"] and "synthetic-earlier-txn" in index3["missing_raw"]
    # malformed line 不静默消失
    bad = installed / "transactions-777777.jsonl"
    bad.write_text("{not json}\n", encoding="utf-8")
    index4 = p1a_trace.finalize_trace(installed)
    assert index4["malformed_line_count"] == 1 and index4["total"] == 4


def test_v464_verify_trace_clean_and_tamper_detection(installed, http_server, tmp_path, monkeypatch):
    def route(req):
        if req["path"] == "/ok":
            return 200, {"Content-Type": "application/json"}, b'{"code":1,"data":[]}'
        return 403, {"Content-Type": "application/json"}, b'{"error":{"message":"no"}}'

    _srv, base = http_server(route)
    verify_token = _fake_secret("VERIFY")
    _post_json(base + "/ok", {"stockCode": "000300", "token": verify_token})
    with pytest.raises(urllib.error.HTTPError):
        _post_json(base + "/no", {"stockCode": "000905"})
    index = p1a_trace.finalize_trace(installed)
    ipath = installed / "p1a_transactions.json"
    recs = _records(installed)
    assert len(recs) == 2

    # 干净 trace：路径 / dict / 默认路径三种调用
    v = p1a_trace.verify_trace(installed, ipath)
    assert v["ok"] is True and bool(v) is True and v["errors"] == []
    assert v["canonical_hash_ok"] is True
    assert v["checked_transactions"] == 2 and v["raw_files_checked"] == 2
    assert v["missing_raw"] == [] and v["hash_mismatches"] == [] and v["token_leaks"] == []
    assert p1a_trace.verify_trace(installed, index)["ok"] is True
    assert p1a_trace.verify_trace(installed)["ok"] is True
    assert bool(p1a_trace.verify_trace(tmp_path / "missing", index)) is False

    # 1) 改 raw 字节 → sha256 mismatch
    target = installed / recs[0]["raw_path"]
    original_raw = target.read_bytes()
    target.write_bytes(original_raw + b"x")
    bad = p1a_trace.verify_trace(installed, ipath)
    assert bad["ok"] is False and bool(bad) is False
    assert any(m["raw_path"] == recs[0]["raw_path"] for m in bad["hash_mismatches"])
    target.write_bytes(original_raw)

    # 2) 删 raw → missing
    target.unlink()
    bad = p1a_trace.verify_trace(installed, ipath)
    assert bad["ok"] is False and recs[0]["txn_id"] in bad["missing_raw"]
    target.write_bytes(original_raw)

    # 3) 改 index 里的交易字段但不改 canonical hash → mismatch
    tampered = json.loads(json.dumps(index))
    tampered["transactions"][0]["input_key"] = "tampered"
    bad = p1a_trace.verify_trace(installed, tampered)
    assert bad["ok"] is False
    assert bad["canonical_hash_ok"] is False and "canonical_hash_mismatch" in bad["errors"]

    # 4) 改 transaction log 但不重 finalize → 与 logs 交叉校验失败
    log_file = next(installed.glob("transactions-*.jsonl"))
    log_original = log_file.read_text(encoding="utf-8")
    changed = dict(recs[0])
    changed["input_key"] = "log-tampered"
    log_file.write_text(log_original.replace(json.dumps(recs[0], ensure_ascii=False, sort_keys=True,
                                                       separators=(",", ":")),
                                            json.dumps(changed, ensure_ascii=False, sort_keys=True,
                                                       separators=(",", ":")), 1), encoding="utf-8")
    bad = p1a_trace.verify_trace(installed, ipath)
    assert bad["ok"] is False
    assert "canonical_hash_mismatch_vs_transaction_logs" in bad["errors"]
    log_file.write_text(log_original, encoding="utf-8")

    # 5) summary 被改 → 计数不一致
    tampered = json.loads(json.dumps(index))
    tampered["total"] = 999
    bad = p1a_trace.verify_trace(installed, tampered)
    assert bad["ok"] is False and "summary_mismatch:total" in bad["errors"]

    # 6) 脱敏不彻底：request_payload 里残留 token 键（重算 canonical hash 也不行）
    tampered = json.loads(json.dumps(index))
    leak_value = _fake_secret("LEAK")
    tampered["transactions"][0]["request_payload_redacted"] = {
        "stockCode": "000300", "token": leak_value}
    tampered["canonical_hash"] = tampered["canonical_sha256"] = _sha(
        json.dumps(tampered["transactions"], ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode("utf-8"))
    bad = p1a_trace.verify_trace(installed, tampered)
    assert bad["ok"] is False
    assert any(x["rule"] == "payload_sensitive_key" for x in bad["token_leaks"])
    assert leak_value not in json.dumps(bad)

    # 7) error_message 里出现 Authorization 头 → 泄漏
    tampered = json.loads(json.dumps(index))
    auth_header_text = "Authorization" + ": Bearer " + "abcdefghijklmnop"
    tampered["transactions"][1]["error_message_redacted"] = auth_header_text
    tampered["canonical_hash"] = tampered["canonical_sha256"] = _sha(
        json.dumps(tampered["transactions"], ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode("utf-8"))
    bad = p1a_trace.verify_trace(installed, tampered)
    assert bad["ok"] is False
    assert any(x["rule"] == "authorization_header" for x in bad["token_leaks"])
    assert "abcdefghijklmnop" not in json.dumps(bad)

    # 8) raw 文件里出现已知秘密（env LIXINGER_TOKEN / secrets=）→ 检出且不回显
    env_secret = _fake_secret("ENV")
    monkeypatch.setenv("LIXINGER_TOKEN", env_secret)
    target.write_bytes(original_raw + b" " + env_secret.encode())
    bad = p1a_trace.verify_trace(installed, ipath)
    assert bad["ok"] is False
    assert any("known_secret" in x.get("rule", "") for x in bad["token_leaks"])
    assert env_secret not in json.dumps(bad)
    # 显式 secrets 参数同样生效（即使 env 未设置）
    monkeypatch.delenv("LIXINGER_TOKEN", raising=False)
    bad2 = p1a_trace.verify_trace(installed, ipath, secrets=[env_secret])
    assert bad2["ok"] is False and any("known_secret" in x.get("rule", "")
                                       for x in bad2["token_leaks"])
    target.write_bytes(original_raw)

    # 9) index hash 别名不一致
    tampered = json.loads(json.dumps(index))
    tampered["canonical_sha256"] = "0" * 64
    bad = p1a_trace.verify_trace(installed, tampered)
    assert bad["ok"] is False and "canonical_hash_alias_mismatch" in bad["errors"]
    # 恢复后干净
    assert p1a_trace.verify_trace(installed, ipath)["ok"] is True


def test_v464_finalize_and_verify_empty_trace(tmp_path):
    d = tmp_path / "empty"
    d.mkdir()
    idx = p1a_trace.finalize_trace(d)
    assert idx["total"] == 0 and idx["failed"] == 0 and idx["by_source"] == {}
    assert idx["canonical_hash"] == _sha(b"[]")
    assert (d / "p1a_transactions.json").is_file()
    v = p1a_trace.verify_trace(d, d / "p1a_transactions.json")
    assert v["ok"] is True and v["canonical_hash_ok"] is True
    assert any("no_transaction_logs" in w for w in v["warnings"])
