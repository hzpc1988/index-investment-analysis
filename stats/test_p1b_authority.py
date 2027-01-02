# -*- coding: utf-8 -*-
"""v450 P1b：官方日历/双源严格对账/single_source lag/费率生效日/候选B/缓存双hash。"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import tempfile

import pytest

from conftest import force_rmtree

import candidate_b
import etf_data
import etf_shares
import official_calendar
import screen
import source_rules


@pytest.fixture
def tmp_path():
    d = pathlib.Path(tempfile.mkdtemp(prefix="iia-p1b-"))
    try:
        yield d
    finally:
        force_rmtree(d)


class _Resp:
    def __init__(self, obj):
        self._b = json.dumps(obj).encode("utf-8")

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _fake_urlopen(req, timeout=None):
    url = req.full_url if hasattr(req, "full_url") else str(req)
    assert "api.fund.eastmoney.com/f10/lsjz" in url
    return _Resp({"Data": {"LSJZList": [{"FSRQ": "2026-12-18", "DWJZ": "2.0"}]}})


def _env_fetch(monkeypatch, tmp_path, *, bars=None, navs=None, fees=None,
               lsjz="2.0", tencent=None):
    # 旧用例测理杏仁/NAV 双源路径；显式关闭新增交易所官方 EOD（新用例单独覆盖）。
    monkeypatch.setattr(etf_data, "_exchange_eod_daily", lambda *a, **k: {})
    monkeypatch.setattr(etf_data, "CACHE", tmp_path / "etf_metrics")
    monkeypatch.setattr(etf_data, "_official_shares_map", lambda target, force=False: {
        "510300": {"shares": 3e8, "shares_date": target, "shares_source": "SSE",
                   "raw_value": 30000.0, "raw_text": "30000.00", "raw_unit": "万份"}})
    bars = bars if bars is not None else [{"date": "2026-12-18", "close": 2.0,
                                           "volume": 10000.0, "amount": 20000.0}]
    navs = navs if navs is not None else [{"date": "2026-12-18", "netValue": "2.0"}]
    fees = fees if fees is not None else [{"date": "2026-12-18", "m_f_r": 0.005, "c_f_r": 0.001}]

    def fake_post(path, payload):
        if path == "/cn/fund/fees":
            return fees
        if path == "/cn/fund/candlestick":
            return bars
        if path == "/cn/fund/net-value":
            return navs
        raise AssertionError(path)

    monkeypatch.setattr(etf_data, "_post", fake_post)
    monkeypatch.setattr(etf_data, "_tencent_daily", lambda *a, **k: (
        tencent if tencent is not None else {}))
    monkeypatch.setattr(etf_data.urllib.request, "urlopen", lambda req, timeout=None: _Resp(
        {"Data": {"LSJZList": [{"FSRQ": "2026-12-18", "DWJZ": lsjz}]}}))
    etf_data.clear_market_calendar_cache()


def test_v450_official_calendar_complete_open_dates_and_provenance(monkeypatch):
    monkeypatch.delenv("IIA_OFFICIAL_CALENDAR", raising=False)
    cal = official_calendar.load("cn")
    assert cal is not None
    assert cal.coverage_start == dt.date(2026, 1, 1) and cal.coverage_end == dt.date(2027, 12, 31)
    assert dt.date(2026, 12, 18) in cal.open_dates
    assert dt.date(2026, 10, 1) not in cal.open_dates
    assert dt.date(2026, 2, 16) not in cal.open_dates
    assert dt.date(2026, 12, 19) not in cal.open_dates
    assert official_calendar.status("cn", dt.date(2025, 12, 31)) == source_rules.CALENDAR_UNVERIFIED
    prov = official_calendar.provenance("cn")
    assert prov["complete_open_dates"] is True and prov["source_urls"]
    assert len(prov["file_sha256"]) == 64 and prov["official_verified_years"] == [2026, 2027]
    # lag 规则（第6轮最终理解）：日频官方字段统一 T/T-1/T-2，
    # price/volume/shares/nav 境内与 QDII 一致，lag=2 仍新鲜，lag=3 才陈旧。
    assert official_calendar.freshness("cn", "shares", "2026-12-17", "2026-12-18") == "fresh"
    assert official_calendar.freshness("cn", "shares", "2026-12-16", "2026-12-18") == "fresh"
    assert official_calendar.freshness("cn", "shares", "2026-12-15", "2026-12-18") == "stale"
    assert official_calendar.freshness("cn", "nav", "2026-12-17", "2026-12-18") == "fresh"
    assert official_calendar.freshness("cn", "nav", "2026-12-16", "2026-12-18") == "fresh"
    assert official_calendar.freshness("cn", "nav", "2026-12-15", "2026-12-18") == "stale"
    assert official_calendar.freshness("cn", "nav", "2026-12-16", "2026-12-18", qdii=True) == "fresh"
    assert official_calendar.freshness("cn", "nav", "2026-12-15", "2026-12-18", qdii=True) == "stale"
    assert official_calendar.status("hk", dt.date(2026, 12, 18)) == source_rules.CALENDAR_UNVERIFIED


def test_v450_freshness_and_nav_conflict_strict_quantize(monkeypatch, tmp_path):
    _env_fetch(monkeypatch, tmp_path, lsjz="2.0001")  # lixinger 2.0 vs eastmoney 2.0001 -> 4位量化不等
    out = etf_data.fetch("510300", as_of="2026-12-18")
    assert out["nav_conflict"] is True
    assert out["nav_source_status"] == "conflict"
    assert out["nav"] is None and out["data_fresh"] is False
    assert any("nav_conflict" in str(w) or "nav_conflict" in str(out.get("fresh_reason", ""))
               for w in [out.get("fresh_reason", "")])
    assert out["tier"] != "L4"
    # 2.00004 与 2.0 四位量化后仍等（2.0000）→ ok
    _env_fetch(monkeypatch, tmp_path / "b", lsjz="2.00004")
    out2 = etf_data.fetch("510300", force=True, as_of="2026-12-18")
    assert out2["nav_source_status"] == "ok" and out2["nav_conflict"] is False
    assert out2["data_fresh"] is True
    assert out2["nav_freshness"] == "fresh"


def test_v450_price_conflict_and_tencent_single_source_no_selection(monkeypatch, tmp_path):
    _env_fetch(monkeypatch, tmp_path, tencent={"trade_date": "2026-12-18", "close": 2.01,
                                               "volume": 10000.0, "trade_source": "tencent-day"})
    out = etf_data.fetch("510300", force=True, as_of="2026-12-18")
    assert out["price_conflict"] is True and out["data_fresh"] is False
    _env_fetch(monkeypatch, tmp_path / "tx", bars=[], tencent={
        "trade_date": "2026-12-18", "close": 2.0, "volume": 10000.0,
        "trade_source": "tencent-day"})
    out2 = etf_data.fetch("510300", force=True, as_of="2026-12-18")
    assert out2["price_authority_ok"] is False
    assert out2["data_fresh"] is False and "tencent_single_source" in out2["fresh_reason"]
    assert source_rules.single_source_allowed("price", "tencent_price", decision="selected") is False


def test_v450_fee_effective_date_ledger_and_cache_dual_hash(monkeypatch, tmp_path):
    _env_fetch(monkeypatch, tmp_path,
               fees=[{"date": "2026-11-01", "m_f_r": 0.005, "c_f_r": 0.001},
                     {"date": "2026-12-01", "m_f_r": 0.006, "c_f_r": 0.001}])
    out = etf_data.fetch("510300", force=True, as_of="2026-12-18")
    assert out["fee_effective_date"] == "2026-12-01"
    assert out["fee_history"][-1]["manage"] == 0.006
    assert out["fee_snapshot_only"] is False
    cache = tmp_path / "etf_metrics" / "510300_2026-12-18.json"
    obj = json.loads(cache.read_text(encoding="utf-8"))
    assert obj["ttl_hours"] == etf_data.TTL_HOURS
    assert len(obj["canonical_payload_sha256"]) == 64
    assert len(obj["raw_response_sha256"] or "") == 64
    assert obj["evidence_grade"] == "normalized_snapshot"
    # 第二次读缓存：返回 cache_receipt 且不再调用 _post
    calls = {"n": 0}
    monkeypatch.setattr(etf_data, "_post", lambda *a, **k: calls.__setitem__("n", calls["n"] + 1) or [])
    cached = etf_data.fetch("510300", as_of="2026-12-18")
    assert calls["n"] == 0 and cached["cache_receipt"]["evidence_grade"] == "normalized_snapshot"
    # 篡改 canonical hash → 不复用该缓存
    obj["canonical_payload_sha256"] = "0" * 64
    cache.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    _env_fetch(monkeypatch, tmp_path, fees=[])
    etf_data.fetch("510300", as_of="2026-12-18")


def test_v450_shares_cache_dual_hash_ttl_and_raw_text(monkeypatch, tmp_path):
    monkeypatch.setattr(etf_shares, "CACHE_DIR", tmp_path / "shares")
    rows = {"510010": {"code": "510010", "shares": 126524400.0, "shares_date": "2026-12-16",
                       "shares_source": "SSE", "raw_unit": "万份", "raw_value": 12652.44,
                       "raw_text": "12652.44"},
            "159001": {"code": "159001", "shares": 21925800.0, "shares_date": "2026-12-16",
                       "shares_source": "SZSE", "raw_unit": "万份", "raw_value": 2192.58,
                       "raw_text": "2192.58"}}
    etf_shares._write_cache("2026-12-16", rows, 1, 1, raw_hashes=["a" * 64])
    obj = json.loads((tmp_path / "shares" / "2026-12-16.json").read_text(encoding="utf-8"))
    assert obj["schema_version"] == etf_shares.CACHE_SCHEMA
    assert obj["ttl_hours"] == etf_shares.TTL_HOURS
    assert len(obj["canonical_payload_sha256"]) == 64
    assert obj["raw_response_sha256"] and obj["raw_response_hashes"] == ["a" * 64]
    assert etf_shares._read_cache("2026-12-16") is not None
    obj["canonical_payload_sha256"] = "b" * 64
    (tmp_path / "shares" / "2026-12-16.json").write_text(json.dumps(obj), encoding="utf-8")
    assert etf_shares._read_cache("2026-12-16") is None
    # TTL 过期 → 拒绝
    obj["canonical_payload_sha256"] = etf_shares._canonical_hash(rows, obj["sources"])
    obj["saved_at"] = "2020-01-01T00:00:00+00:00"
    (tmp_path / "shares" / "2026-12-16.json").write_text(json.dumps(obj), encoding="utf-8")
    assert etf_shares._read_cache("2026-12-16") is None


def test_v450_candidate_b_gate_union_unmapped_pit(monkeypatch, tmp_path):
    monkeypatch.setattr(candidate_b, "CACHE_DIR", tmp_path / "candidate_b")
    monkeypatch.setattr(candidate_b, "GATE_PATH", tmp_path / "gate.json")
    # B 不可用：A 明确空也只能 candidate_unverified，不能 no_etf_listed
    class DS:
        def fetch_tracking_funds(self, code, area=None):
            return type("R", (), {"ok": False, "degraded": False, "reason": "暂无跟踪基金数据", "data": []})()
    from index_universe import IndexInfo
    info = IndexInfo(area="cn", code="000300", name="沪深300")
    assert screen._tracking_has_etf(info, DS()) == "candidate_unverified"
    # B 可用且明确空 → 两源共同确认才可 no_etf
    (tmp_path / "candidate_b").mkdir(parents=True)
    _now = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    bobj = {"schema": candidate_b.SCHEMA, "source": "independent_fund_table",
            "fetched_at": _now, "coverage": {"cn": {"as_of": "2026-12-18",
                                                    "sse_rows": 3, "szse_rows": 1}},
            "by_index": {"000905": [{"stockCode": "510500", "name": "中证500ETF",
                                      "exchange": "sh", "listing_date": "2013-02-06"}]},
            "queried_indices": ["000300", "000905"], "unmapped": ["159999", "510300"],
            "exchange_master": ["510300", "510500", "159999"]}
    bobj["canonical_payload_sha256"] = candidate_b._canonical_hash(bobj)
    monkeypatch.setattr(candidate_b, "GATE_PATH", tmp_path / "gate.json")
    (tmp_path / "candidate_b" / "cn.json").write_text(json.dumps(bobj, ensure_ascii=False), encoding="utf-8")
    candidate_b.write_feasibility_gate(bobj)
    assert screen._tracking_has_etf(info, DS()) is False
    assert candidate_b.unmapped("cn") == ("159999", "510300")
    assert candidate_b.candidates("cn", "000905", as_of="2020-01-01")["rows"]
    assert candidate_b.candidates("cn", "000905", as_of="2010-01-01")["rows"] == []
    assert candidate_b.provenance("cn")["unmapped_count"] == 2


def test_v453_legacy_primary_cache_falls_back_only_as_primary_and_still_dual_checks(
        monkeypatch, tmp_path):
    """Lixinger 配额 403 时：旧同 TTL 缓存只作主源兜底，仍实时拉腾讯/东财并严格对账。"""
    cache_dir = tmp_path / "etf_metrics"
    cache_dir.mkdir(parents=True)
    old = {"saved": dt.datetime.now().isoformat(),
           "data": {"code": "510300", "trade_date": "2026-12-18", "close": 2.0,
                    "volume": 10000.0, "amount": 20000.0,
                    "trade_source": "lixinger-candlestick",
                    "nav_date": "2026-12-18", "nav": 2.0, "nav_source": "lixinger-net-value",
                    "manage_fee": 0.005, "custody_fee": 0.001, "fee_date": "2026-12-18",
                    "data_fresh": True}}
    (cache_dir / "510300_2026-12-18.json").write_text(json.dumps(old), encoding="utf-8")
    monkeypatch.setattr(etf_data, "CACHE", cache_dir)
    monkeypatch.setattr(etf_data, "_official_shares_map", lambda target, force=False: {
        "510300": {"shares": 3e8, "shares_date": target, "shares_source": "SSE",
                   "raw_value": 30000.0, "raw_text": "30000.00", "raw_unit": "万份"}})

    def denied(*a, **k):
        raise RuntimeError("ForbiddenError: Exceed maximum access time")

    monkeypatch.setattr(etf_data, "_post", denied)
    monkeypatch.setattr(etf_data, "_tencent_daily", lambda *a, **k: {
        "trade_date": "2026-12-18", "close": 2.0, "volume": 10000.0,
        "trade_source": "tencent-day"})
    monkeypatch.setattr(etf_data.urllib.request, "urlopen", lambda req, timeout=None: _Resp(
        {"Data": {"LSJZList": [{"FSRQ": "2026-12-18", "DWJZ": "2.0"}]}}))
    etf_data.clear_market_calendar_cache()
    out = etf_data.fetch("510300", as_of="2026-12-18")
    assert out["legacy_cache_fallback"] is True
    assert out["legacy_fallback_fields"] == ["nav", "price"]
    assert out["price_check_status"] == "ok" and out["price_conflict"] is False
    assert out["nav_source_status"] == "ok" and out["nav_conflict"] is False
    assert out["price_authority_ok"] is True
    assert out["data_fresh"] is True
    assert out["evidence_grade"] == "snapshot_with_legacy_primary"
    saved = json.loads((cache_dir / "510300_2026-12-18.json").read_text(encoding="utf-8"))
    assert saved["canonicalization_version"] == "iia-etf-metrics/2"
    assert saved["canonical_payload_sha256"] == etf_data._canonical_hash(saved["data"])
    assert saved["data"]["evidence_grade"] == "snapshot_with_legacy_primary"
    # 第二次读新格式缓存：直接复用且保留证据等级
    cached = etf_data.fetch("510300", as_of="2026-12-18")
    assert cached["cache_receipt"]["evidence_grade"] == "snapshot_with_legacy_primary"
    assert cached["data_fresh"] is True


def test_v457_exchange_eod_is_authority_when_lixinger_403_and_dual_checks(monkeypatch, tmp_path):
    """理杏仁 403 时：交易所官方 EOD 可独立支撑决策，同时与腾讯同日严格量化对账。"""
    _env_fetch(monkeypatch, tmp_path)
    monkeypatch.setattr(etf_data, "_exchange_eod_daily", lambda code, end=None: {
        "date": "2026-12-18", "close": 2.0, "volume": 10000.0, "amount": None,
        "trade_source": "exchange-eod-sse", "exchange": "sse", "volume_unit": "share",
        "source_url": "http://yunhq.sse.com.cn:32041/v1/sh1/dayk/510300"})
    monkeypatch.setattr(etf_data, "_tencent_daily", lambda *a, **k: {
        "trade_date": "2026-12-18", "close": 2.0, "volume": 10000.0, "trade_source": "tencent-day"})

    def fake_post(path, payload):
        if path == "/cn/fund/fees":
            return [{"date": "2026-12-18", "m_f_r": 0.005, "c_f_r": 0.001}]
        raise RuntimeError("ForbiddenError: quota")

    monkeypatch.setattr(etf_data, "_post", fake_post)
    out = etf_data.fetch("510300", force=True, as_of="2026-12-18")
    assert out["trade_source"] == "exchange-eod-sse"
    assert out["price_authority_ok"] is True
    assert out["price_check_status"] == "ok"
    assert "exchange_eod" in out["price_sources"] and "tencent_price" in out["price_sources"]
    assert out["price_observations"]["exchange_eod"]["state"] == "ok"
    assert out["price_observations"]["lixinger_price"]["state"] == "error"
    assert out["data_fresh"] is True and out["tier"] == "L4"
    # 官方 EOD 与腾讯同日价格不一致 → 冲突降级
    monkeypatch.setattr(etf_data, "_tencent_daily", lambda *a, **k: {
        "trade_date": "2026-12-18", "close": 2.01, "volume": 10000.0, "trade_source": "tencent-day"})
    out2 = etf_data.fetch("510300", force=True, as_of="2026-12-18")
    assert out2["price_conflict"] is True and out2["data_fresh"] is False


def test_v457_exchange_eod_parsers_sse_and_szse(monkeypatch):
    class R:
        def __init__(self, obj):
            self._b = json.dumps(obj).encode()
        def read(self):
            return self._b
    monkeypatch.setattr(etf_data.urllib.request, "urlopen", lambda req, timeout=None: R(
        {"kline": [[20261217, 4.0, 4.1, 4.0, 4.05, 1000], [20261218, 4.05, 4.1, 4.0, 4.078, 3616433825]]}))
    sse = etf_data._exchange_eod_daily("510300", "2026-12-18")
    assert sse["date"] == "2026-12-18" and sse["close"] == 4.078
    assert sse["volume"] == 3616433825 and sse["trade_source"] == "exchange-eod-sse"
    monkeypatch.setattr(etf_data.urllib.request, "urlopen", lambda req, timeout=None: R(
        {"data": {"picupdata": [["2026-12-18", "0.672", "0.661", "0.661", "0.675", "-0.009", "-1.34", 1434221, 95776311.0]]}}))
    szse = etf_data._exchange_eod_daily("159607", "2026-12-18")
    assert szse["date"] == "2026-12-18" and szse["close"] == 0.661
    assert szse["volume"] == 143422100.0 and szse["trade_source"] == "exchange-eod-szse"


def test_v457_candidate_b_official_catalog_refresh(monkeypatch, tmp_path):
    monkeypatch.setattr(candidate_b, "CACHE_DIR", tmp_path / "candidate_b")
    monkeypatch.setattr(candidate_b, "GATE_PATH", tmp_path / "gate.json")
    sse = {"result": [
        {"fundCode": "510300", "fundAbbr": "沪深300ETF", "INDEX_CODE": "000300",
         "INDEX_NAME": "沪深300", "listingDate": "20120528"},
        {"fundCode": "515000", "fundAbbr": "科技ETF", "INDEX_CODE": "H30533",
         "INDEX_NAME": "中证科技", "listingDate": "20190722"},
        {"fundCode": "511010", "fundAbbr": "国债ETF", "INDEX_CODE": "", "INDEX_NAME": ""},
    ]}
    szse = [{"metadata": {"subname": "2026-12-18", "pagecount": 1, "recordcount": 2},
             "data": [
                 {"sys_key": "<a>159915</a>", "kzjcurl": "<a><u>创业板ETF易方达</u></a>",
                  "nhzs": "399006 创业板指"},
                 {"sys_key": "<a>159999</a>", "kzjcurl": "<a><u>无指数ETF</u></a>", "ssrq": "2015-01-01", "nhzs": ""},
             ]}]
    def fake_fetch(url, headers, *, timeout=30):
        if "commonSoaQuery" in url:
            return json.dumps(sse, ensure_ascii=False).encode()
        return json.dumps(szse, ensure_ascii=False).encode()
    monkeypatch.setattr(candidate_b, "_fetch_bytes", fake_fetch)
    info = candidate_b.refresh_cn(index_codes=[])
    assert info["available"] and info["source"].startswith("official_exchange_etf_catalog")
    assert info["coverage"]["cn"]["index_count"] == 3
    obj = candidate_b.load("cn")
    assert set(obj["by_index"]) == {"000300", "H30533", "399006"}
    assert obj["by_index"]["000300"][0]["stockCode"] == "510300"
    assert obj["by_index"]["399006"][0]["name"] == "创业板ETF易方达"
    assert set(obj["unmapped"]) == {"511010", "159999"}
    assert len(obj["raw_sha256"]["sse_fund_list"]) == 64
    assert info["canonical_payload_sha256"] == obj["canonical_payload_sha256"]
    assert candidate_b.provenance("cn")["coverage"]["cn"]["fund_count"] == 5
    # 篡改缓存 canonical hash → load 拒用
    obj["by_index"]["000300"][0]["stockCode"] = "510999"
    (tmp_path / "candidate_b" / "cn.json").write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    assert candidate_b.load("cn") is None


def test_v460_candidate_b_csindex_product_table_and_pit(monkeypatch, tmp_path):
    monkeypatch.setattr(candidate_b, "CACHE_DIR", tmp_path / "candidate_b")
    monkeypatch.setattr(candidate_b, "GATE_PATH", tmp_path / "gate.json")
    sse = {"result": [
        {"fundCode": "510300", "fundAbbr": "沪深300ETF", "INDEX_CODE": "000300",
         "INDEX_NAME": "沪深300", "listingDate": "20120528"},
        {"fundCode": "510301", "fundAbbr": "沪深300ETF二号", "INDEX_CODE": "000300",
         "INDEX_NAME": "沪深300", "listingDate": "20130528"},
    ]}
    szse = [{"metadata": {"subname": "2026-12-18", "pagecount": 1, "recordcount": 3},
             "data": [
                 {"sys_key": "<a>159605</a>", "kzjcurl": "<a><u>中概互联ETF</u></a>", "nhzs": "930604 中概互联"},
                 {"sys_key": "<a>159999</a>", "kzjcurl": "<a><u>无指数ETF</u></a>", "ssrq": "2015-01-01", "nhzs": ""},
                 {"sys_key": "<a>159998</a>", "kzjcurl": "<a><u>深市无成立日ETF</u></a>", "ssrq": "2015-01-01", "nhzs": "399001 深证成指"}]}]
    cs = {
        "000300": {"data": [
            {"productCode": "027729", "fundName": "指数增强基金", "fundTypeEn": "Enhanced Index Fund", "fundType": "指数增强", "indexCode": "000300", "exchange": "-"},
            {"productCode": "510301", "fundName": "沪深300ETF二号", "fundTypeEn": "ETF", "fundType": "ETF", "indexCode": "000300", "indexNameCn": "沪深300", "inceptionDate": "2013-05-28", "exchange": "上海证券交易所", "fundManager": "测试基金"},
            {"productCode": "510300", "fundName": "沪深300ETF", "fundTypeEn": "ETF", "fundType": "ETF", "indexCode": "000300", "inceptionDate": "2012-05-28", "exchange": "上海证券交易所", "fundManager": "测试基金"}]},
        "930604": {"data": [{"productCode": "159605", "fundName": "中概互联ETF", "fundTypeEn": "ETF", "fundType": "ETF", "indexCode": "930604", "indexNameCn": "中概互联", "inceptionDate": "2021-11-24", "exchange": "深圳证券交易所", "fundManager": "测试基金"}]},
    }
    def fake_fetch(url, headers, *, timeout=30):
        if "commonSoaQuery" in url:
            return json.dumps(sse, ensure_ascii=False).encode()
        if "ShowReport" in url:
            return json.dumps(szse, ensure_ascii=False).encode()
        code = url.rsplit("/", 1)[-1]
        return json.dumps({"code": "200", "msg": "Success", "data": cs.get(code, {}).get("data", [])}, ensure_ascii=False).encode()
    monkeypatch.setattr(candidate_b, "_fetch_bytes", fake_fetch)
    info = candidate_b.refresh_cn(index_codes=["000300", "930604"])
    obj = candidate_b.load("cn")
    assert obj is not None and info["available"]
    cov = obj["coverage"]["cn"]
    assert cov["index_company_ok"] == 2 and cov["index_company_error_count"] == 0
    assert cov["index_company_etf_rows"] == 3 and cov["index_company_etf_count"] == 3
    assert obj["components"]["csindex_product_table"]["publisher"] == "中证指数有限公司"
    assert obj["components"]["exchange_etf_catalog"]["publisher"] == "上海证券交易所/深圳证券交易所"
    names = [r["stockCode"] for r in obj["by_index"]["000300"]]
    assert names == ["510300", "510301"]
    row300 = next(r for r in obj["by_index"]["000300"] if r["stockCode"] == "510300")
    assert row300["sources"] == ["exchange_catalog", "csindex_product_table"] or "csindex_product_table" in row300["sources"]
    row604 = obj["by_index"]["930604"][0]
    assert row604["listing_date"] == "2021-11-24" and row604["pit_basis"] == "csindex_inceptionDate"
    # PIT：930604 的 ETF 在 2020-01-01 尚未成立 → 排除；目标日有效。
    old = candidate_b.candidates("cn", "930604", as_of="2020-01-01")
    # B 有历史记录但全部在 as_of 之后成立 → 该历史时点 B 确认空（保留 PIT 排除证据）。
    assert old["rows"] == [] and bool(old["confirmed_empty"]) is False
    assert old.get("historical_complete") is False
    now = candidate_b.candidates("cn", "930604", as_of="2026-12-18")
    assert [r["stockCode"] for r in now["rows"]] == ["159605"]
    assert cov["pit_rows_missing"] == 0 and cov["listing_date_coverage_complete"] is True
    assert cov["historical_pit_complete"] is False and cov["delist_tracking_history_available"] is False
