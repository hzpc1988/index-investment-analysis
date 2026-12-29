# -*- coding: utf-8 -*-
"""v483：深交所 HTTPS 被源端零字节关闭时，仅回退到同域官方 HTTP 入口并如实记录。

实测（2026-12-29）：www.szse.cn:443 TLS 握手成功（证书 *.szse.cn 有效）后服务端对
任意请求零字节关闭，Python/OpenSSL、curl/Schannel、Node（HTTP/1.1 与 HTTP/2）均
复现；同域官方 HTTP 入口 http://www.szse.cn/api/report/ShowReport/data 返回最新目录。
本文件锁定：只在传输层失败时回退、证书/HTTP 状态错误不回退、transport 进快照与 gate。
"""
from __future__ import annotations

import http.client
import json
import ssl

import pytest

import candidate_b


def _resp(obj):
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


SSE = {"result": [
    {"fundCode": "510300", "fundAbbr": "沪深300ETF", "INDEX_CODE": "000300",
     "INDEX_NAME": "沪深300", "listingDate": "20120528"},
    {"fundCode": "510301", "fundAbbr": "沪深300ETF二号", "INDEX_CODE": "000300",
     "INDEX_NAME": "沪深300", "listingDate": "20130528"},
]}
SZSE_ETF = [{"metadata": {"subname": "2026-12-29", "pagecount": 1, "recordcount": 2},
             "data": [
                 {"sys_key": "<a>159915</a>", "kzjcurl": "<a><u>创业板ETF易方达</u></a>",
                  "nhzs": "399006 创业板指"},
                 {"sys_key": "<a>159999</a>", "kzjcurl": "<a><u>无指数ETF</u></a>", "nhzs": ""},
             ]}]
SZSE_LF = [{"metadata": {"subname": "2026-12-29", "pagecount": 1, "recordcount": 2},
            "data": [
                {"sys_key": "<a>159915</a>", "ssrq": "2011-09-20"},
                {"sys_key": "<a>159999</a>", "ssrq": "2015-01-01"},
            ]}]


def _remote_disconnected():
    return candidate_b.CandidateBFetchError(
        "candidate B fetch failed: RemoteDisconnected: Remote end closed connection without response",
        http.client.RemoteDisconnected("Remote end closed connection without response"))


def _raise(exc):
    raise exc


def _setup(monkeypatch, tmp_path, *, szse_https):
    monkeypatch.setattr(candidate_b, "CACHE_DIR", tmp_path / "candidate_b")
    monkeypatch.setattr(candidate_b, "GATE_PATH", tmp_path / "gate.json")
    calls: list[str] = []

    def fake_fetch(url, headers, *, timeout=30):
        calls.append(url)
        if "commonSoaQuery" in url:
            return _resp(SSE)
        if url.startswith(candidate_b.SZSE_URL):
            return szse_https(url)
        if url.startswith(candidate_b.SZSE_HTTP_URL):
            return _resp(SZSE_LF if "CATALOGID=1000_lf" in url else SZSE_ETF)
        raise AssertionError(url)

    monkeypatch.setattr(candidate_b, "_fetch_bytes", fake_fetch)
    return calls


def test_v483_szse_https_transport_failure_falls_back_to_official_http(monkeypatch, tmp_path):
    calls = _setup(monkeypatch, tmp_path, szse_https=lambda url: _raise(_remote_disconnected()))
    info = candidate_b.refresh_cn(index_codes=[], timeout=5)
    obj = candidate_b.load("cn")
    assert obj is not None and info["available"]
    cov = obj["coverage"]["cn"]
    assert cov["szse_transport"] == "http"
    assert cov["szse_endpoints"] == [candidate_b.SZSE_HTTP_URL]
    assert "RemoteDisconnected" in cov["szse_https_fallback_reason"]
    assert obj["components"]["exchange_etf_catalog"]["transport"]["szse"] == "http"
    assert obj["source_urls"] == [candidate_b.SSE_URL, candidate_b.SZSE_HTTP_URL,
                                  candidate_b.CSINDEX_BASE + "/index-list/queryByIndexCode/{index_code}"]
    # 交易所目录本身仍完整：深市 ETF 已映射、上市日由 1000_lf 补齐
    assert obj["by_index"]["399006"][0]["stockCode"] == "159915"
    assert obj["by_index"]["399006"][0]["listing_date"] == "2011-09-20"
    assert obj["by_index"]["399006"][0]["pit_basis"] == "szse_ssrq"
    assert cov["pit_rows_missing"] == 0 and cov["listing_date_coverage_complete"] is True
    # gate 与快照同源对齐，并如实记录传输方式
    gate = json.loads((tmp_path / "gate.json").read_text(encoding="utf-8"))
    ex = gate["sources"]["exchange_etf_catalog"]
    assert ex["endpoints"] == [candidate_b.SSE_URL, candidate_b.SZSE_HTTP_URL]
    assert ex["transport"]["sse"] == "https" and ex["transport"]["szse"] == "http"
    assert "RemoteDisconnected" in ex["coverage"]["szse_https_fallback_reason"]
    assert gate["canonical_payload_sha256"] == obj["canonical_payload_sha256"] == info["canonical_payload_sha256"]
    assert gate["snapshot_fetched_at"] == obj["fetched_at"]
    # HTTPS 只探测/尝试一次（首页失败后整轮记住 HTTP）；之后两目录均走 HTTP
    assert sum(1 for u in calls if u.startswith(candidate_b.SZSE_URL)) == 1
    assert sum(1 for u in calls if u.startswith(candidate_b.SZSE_HTTP_URL)) == 2


def test_v483_szse_https_success_keeps_https_and_never_uses_http(monkeypatch, tmp_path):
    calls = _setup(monkeypatch, tmp_path, szse_https=lambda url: _resp(
        SZSE_LF if "CATALOGID=1000_lf" in url else SZSE_ETF))
    candidate_b.refresh_cn(index_codes=[], timeout=5)
    obj = candidate_b.load("cn")
    assert obj is not None
    cov = obj["coverage"]["cn"]
    assert cov["szse_transport"] == "https"
    assert cov["szse_endpoints"] == [candidate_b.SZSE_URL]
    assert cov["szse_https_fallback_reason"] == ""
    assert obj["components"]["exchange_etf_catalog"]["transport"]["szse"] == "https"
    assert all(u.startswith(candidate_b.SZSE_URL) for u in calls if "ShowReport" in u)
    assert not any(u.startswith(candidate_b.SZSE_HTTP_URL) for u in calls)


def test_v483_szse_http_status_error_does_not_downgrade(monkeypatch, tmp_path):
    import urllib.error

    def https_503(url):
        raise candidate_b.CandidateBFetchError(
            "candidate B fetch failed: HTTPError: HTTP Error 503",
            urllib.error.HTTPError(url, 503, "Service Unavailable", {}, None))

    calls = _setup(monkeypatch, tmp_path, szse_https=https_503)
    with pytest.raises(RuntimeError, match="candidate B fetch failed"):
        candidate_b.refresh_cn(index_codes=[], timeout=5)
    assert not any(u.startswith(candidate_b.SZSE_HTTP_URL) for u in calls)
    assert not (tmp_path / "gate.json").exists()


def test_v483_szse_certificate_failure_does_not_downgrade(monkeypatch, tmp_path):
    def https_bad_cert(url):
        raise candidate_b.CandidateBFetchError(
            "candidate B fetch failed: SSLCertVerificationError: certificate verify failed",
            ssl.SSLCertVerificationError("certificate verify failed"))

    calls = _setup(monkeypatch, tmp_path, szse_https=https_bad_cert)
    with pytest.raises(RuntimeError, match="candidate B fetch failed"):
        candidate_b.refresh_cn(index_codes=[], timeout=5)
    assert not any(u.startswith(candidate_b.SZSE_HTTP_URL) for u in calls)


def test_v483_fallback_classifier_is_conservative():
    assert candidate_b._szse_https_fallback_allowed(_remote_disconnected()) is True
    assert candidate_b._szse_https_fallback_allowed(
        candidate_b.CandidateBFetchError("x", ConnectionResetError("reset"))) is True
    assert candidate_b._szse_https_fallback_allowed(
        candidate_b.CandidateBFetchError("x", TimeoutError("timed out"))) is True
    assert candidate_b._szse_https_fallback_allowed(
        candidate_b.CandidateBFetchError("x", ssl.SSLCertVerificationError("bad cert"))) is False
    assert candidate_b._szse_https_fallback_allowed(
        candidate_b.CandidateBFetchError("x", ValueError("bad json"))) is False


def test_v483_szse_http_url_still_traces_as_candidate_b_szse():
    """P1a raw 回执按 host+path 归类（不看 scheme），HTTP 入口不得丢回执归属。"""
    import p1a_trace

    for catalog in ("fund_etf", "1000_lf"):
        url = (candidate_b.SZSE_HTTP_URL
               + f"?SHOWTYPE=JSON&CATALOGID={catalog}&TABKEY=tab1&PAGENO=1")
        assert p1a_trace.infer_source(url) == "candidate_b_szse"
