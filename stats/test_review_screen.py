# -*- coding: utf-8 -*-
"""v393 代码评审修复回归（R-04~R-08 / M-04 / M-05）。

全部离线：不访问网络、不读凭据、不写仓库缓存/真实报告目录。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import shutil
import sys
import time
import uuid
from types import SimpleNamespace

import pytest

BASE = pathlib.Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))


@pytest.fixture()
def tmp():
    root = BASE / ".test_tmp"
    root.mkdir(exist_ok=True)
    d = root / uuid.uuid4().hex
    d.mkdir()
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ====================================================================== R-04


@pytest.mark.parametrize("tier", ["L4-ref", "L4-proxy", "L4-unverified",
                                  "L0", "L3.5", "L5-future", "", None])
def test_r04_non_l4_never_passes_via_size_fallback(tier):
    """单只非 L4 / 未知 tier，即使规模 10 亿也不得走“规模>2亿”兜底 pass。"""
    import screen
    r = screen._decide_etf([{"code": "x", "size": 10.0, "tier": tier}])
    assert r["status"] != "pass"
    assert r["status"] == "unjudged"
    assert r["reason"] == "etf_data_incomplete"
    assert r["etf"]["code"] == "x"


def test_r04_l4_only_explicit_whitelist_and_mixed_large_non_l4():
    import screen
    ok = screen._decide_etf([{"code": "x", "size": 3.0, "tier": "L4"}])
    assert ok["status"] == "pass" and ok["etf"]["code"] == "x"

    # 非 L4 大规模与 L4 小规模并存：只能放行 L4，不能选规模更大的非 L4。
    mixed = screen._decide_etf([
        {"code": "big", "size": 50.0, "tier": "L4-proxy"},
        {"code": "small", "size": 3.0, "tier": "L4"}])
    assert mixed["status"] == "pass"
    assert mixed["etf"]["code"] == "small"

    # 全部都是非 L4 且规模很大 -> 未判定，不得 pass。
    none_l4 = screen._decide_etf([
        {"code": "a", "size": 50.0, "tier": "L4-ref"},
        {"code": "b", "size": 30.0, "tier": "L4-unverified"}])
    assert none_l4["status"] == "unjudged"
    assert none_l4["reason"] == "etf_data_incomplete"

    # L4 但规模不足（手写矛盾记录）不得 pass。
    short = screen._decide_etf([{"code": "s", "size": 1.5, "tier": "L4"}])
    assert short["status"] == "reject" and short["reason"] == "size_below_2yi"


def test_r04_explicit_reject_tiers_still_reject():
    import screen
    assert screen._decide_etf([{"code": "x", "size": 10.0, "tier": "L2"}])["reason"] == "etf_premium_over_5"
    assert screen._decide_etf([{"code": "x", "size": 10.0, "tier": "L3"}])["reason"] == "size_below_2yi"
    assert screen._decide_etf([{"code": "x", "size": 10.0, "tier": "L1"}])["reason"] == "etf_not_tradable"


# ====================================================================== R-05


class _FakeResp:
    def __init__(self, payload):
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _setup_etf_env(monkeypatch, tmp, today, *, post_rows, live=None, lsjz_rows=None):
    """离线桩：替换 etf_data 的理杏仁 _post / Tencent 实时与东财 lsjz HTTP。"""
    import etf_data
    monkeypatch.setattr(etf_data, "CACHE", tmp / "etf_metrics")
    calls = []

    def fake_post(path, payload):
        calls.append((path, dict(payload)))
        if path == "/cn/fund/hot/f_as":
            return post_rows["f_as"]
        if path == "/cn/fund/fees":
            return post_rows["fees"]
        if path == "/cn/fund/candlestick":
            return post_rows["bars"]
        if path == "/cn/fund/net-value":
            return post_rows["navs"]
        raise AssertionError("unexpected path: " + path)

    monkeypatch.setattr(etf_data, "_post", fake_post)
    monkeypatch.setattr(etf_data, "_tencent_live",
                        lambda code: live if live is not None else (_ for _ in ()).throw(
                            AssertionError("postclose 不应读取实时快照")))
    monkeypatch.setattr(etf_data, "_tencent_daily",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("不应触发腾讯日线回退（本次有理杏仁日线）")))

    def fake_urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        assert "api.fund.eastmoney.com/f10/lsjz" in url
        rows = lsjz_rows if lsjz_rows is not None else []
        return _FakeResp({"Data": {"LSJZList": rows}})

    monkeypatch.setattr(etf_data.urllib.request, "urlopen", fake_urlopen)
    return calls


def test_r05_historical_as_of_truncates_all_sources(monkeypatch, tmp):
    import etf_data
    today = dt.date.today()
    as_of = today - dt.timedelta(days=45)
    bar_day = as_of - dt.timedelta(days=2)
    future_day = today
    post_rows = {
        "f_as": [
            {"fet_as": 9e8, "fet_as_d": future_day.isoformat()},
            {"fet_as": 2.5e8, "fet_as_d": bar_day.isoformat()},
        ],
        "fees": [
            {"date": future_day.isoformat(), "m_f_r": 0.009, "c_f_r": 0.002},
            {"date": bar_day.isoformat(), "m_f_r": 0.005, "c_f_r": 0.001},
        ],
        "bars": [
            {"date": bar_day.isoformat(), "close": 2.0, "volume": 1000, "amount": 2000},
            {"date": (as_of + dt.timedelta(days=1)).isoformat(), "close": 2.1,
             "volume": 1100, "amount": 2300},
            {"date": future_day.isoformat(), "close": 3.0, "volume": 1500, "amount": 4500},
        ],
        "navs": [
            {"date": bar_day.isoformat(), "netValue": 2.0},
            {"date": (as_of + dt.timedelta(days=1)).isoformat(), "netValue": 2.2},
            {"date": future_day.isoformat(), "netValue": 3.1},
        ],
    }
    calls = _setup_etf_env(monkeypatch, tmp, today, post_rows=post_rows, lsjz_rows=[
        {"FSRQ": future_day.isoformat(), "DWJZ": "3.1"},
        {"FSRQ": bar_day.isoformat(), "DWJZ": "2.0"},
    ])
    out = etf_data.fetch("510300", force=True, mode="postclose", as_of=as_of.isoformat())
    # 所有日期 <= as_of：绝不返回未来 trade_date/nav/fee/size。
    assert out["trade_date"] == bar_day.isoformat()
    assert out["nav_date"] == bar_day.isoformat()
    assert out["fee_date"] == bar_day.isoformat()
    assert out["size_date"] == bar_day.isoformat()
    assert out["close"] == 2.0 and out["nav"] == 2.0
    assert out["premium_basis"] == "same_day_nav"
    assert abs(out["premium_pct"]) < 1e-9
    assert out["tier"] == "L4"
    assert out["manage_fee"] == 0.005 and out["custody_fee"] == 0.001
    for k in ("trade_date", "nav_date", "fee_date", "size_date", "premium_date"):
        assert str(out.get(k) or "")[:10] <= as_of.isoformat(), k
    # 请求窗口的 endDate 也按 as_of 截断，而不是 today。
    for path, payload in calls:
        if path in ("/cn/fund/fees", "/cn/fund/candlestick", "/cn/fund/net-value"):
            assert payload["endDate"] <= as_of.isoformat(), (path, payload)
    # 缓存键绑定 as_of，不污染其它日期。
    assert (tmp / "etf_metrics" / f"510300_postclose_{as_of.isoformat()}.json").is_file()


def test_r05_same_day_postclose_never_uses_iopv(monkeypatch, tmp):
    import etf_data
    today = dt.date.today()
    day = today.isoformat()
    post_rows = {
        "f_as": [{"fet_as": 3e8, "fet_as_d": day}],
        "fees": [{"date": day, "m_f_r": 0.005, "c_f_r": 0.001}],
        "bars": [{"date": day, "close": 2.1, "volume": 10000, "amount": 21000}],
        "navs": [{"date": day, "netValue": 2.1}],
    }
    live = {"live_price": 2.333, "live_iopv": 2.1, "live_asof": today.strftime("%Y%m%d") + "150000",
            "live_premium_pct": 11.11, "live_size_yi": 99.0, "shares": 4.2e8}
    _setup_etf_env(monkeypatch, tmp, today, post_rows=post_rows, live=live,
                   lsjz_rows=[{"FSRQ": day, "DWJZ": "2.1"}])
    out = etf_data.fetch("510300", force=True, mode="postclose", as_of=day)
    assert out["premium_basis"] == "same_day_nav"
    assert abs(out["premium_pct"]) < 1e-9
    assert out["tier"] == "L4"
    assert out["size_yi"] == pytest.approx(3.0)
    assert "live_premium_pct" not in out


def test_r05_intraday_uses_same_day_iopv_but_tier_not_l4(monkeypatch, tmp):
    import etf_data
    today = dt.date.today()
    day = today.isoformat()
    post_rows = {
        "f_as": [{"fet_as": 3e8, "fet_as_d": day}],
        "fees": [{"date": day, "m_f_r": 0.005, "c_f_r": 0.001}],
        "bars": [{"date": day, "close": 2.1, "volume": 10000, "amount": 21000}],
        "navs": [{"date": day, "netValue": 2.1}],
    }
    live = {"live_price": 2.333, "live_iopv": 2.1, "live_asof": today.strftime("%Y%m%d") + "100000",
            "live_premium_pct": 11.11, "live_size_yi": 99.0, "shares": 4.2e8}
    _setup_etf_env(monkeypatch, tmp, today, post_rows=post_rows, live=live,
                   lsjz_rows=[{"FSRQ": day, "DWJZ": "2.1"}])
    out = etf_data.fetch("510300", force=True, mode="intraday", as_of=day)
    assert out["premium_basis"] == "iopv_live"
    assert out["premium_pct"] == pytest.approx(11.11)
    assert out["size_yi"] == pytest.approx(99.0)
    # tier 默认只认 same_day_nav：盘中 IOPV 不得默认变成 L4。
    assert out["tier"] != "L4"


def test_r05_intraday_historical_as_of_ignores_live(monkeypatch, tmp):
    import etf_data
    today = dt.date.today()
    hist = today - dt.timedelta(days=10)
    day = hist.isoformat()
    post_rows = {
        "f_as": [{"fet_as": 3e8, "fet_as_d": day}],
        "fees": [{"date": day, "m_f_r": 0.005, "c_f_r": 0.001}],
        "bars": [{"date": day, "close": 2.1, "volume": 10000, "amount": 21000}],
        "navs": [{"date": day, "netValue": 2.1}],
    }
    live = {"live_price": 2.5, "live_iopv": 2.1, "live_asof": today.strftime("%Y%m%d") + "100000",
            "live_premium_pct": 19.0, "live_size_yi": 99.0, "shares": 4.2e8}
    _setup_etf_env(monkeypatch, tmp, today, post_rows=post_rows, live=live,
                   lsjz_rows=[{"FSRQ": day, "DWJZ": "2.1"}])
    out = etf_data.fetch("510300", force=True, mode="intraday", as_of=day)
    assert out["premium_basis"] == "same_day_nav"
    assert out["size_yi"] == pytest.approx(3.0)
    assert out["tier"] == "L4"


def test_r05_tier_only_same_day_nav_is_l4():
    import etf_data
    base = {"trade_date": "2026-12-07", "volume": 1, "amount": 1,
            "premium_pct": 1.0, "size_yi": 3, "fee_complete": True}
    assert etf_data.tier({**base, "premium_basis": "same_day_nav"}) == "L4"
    assert etf_data.tier({**base, "premium_basis": "last_same_day_nav"}) == "L4-ref"
    assert etf_data.tier({**base, "premium_basis": "cross_day_proxy"}) == "L4-proxy"
    assert etf_data.tier({**base, "premium_basis": "iopv_live"}) == "L4-unverified"
    assert etf_data.tier(dict(base)) == "L4-unverified"


def test_r05_cross_day_bar_and_nav_is_proxy_not_l4(monkeypatch, tmp):
    import etf_data
    import screen
    today = dt.date.today()
    as_of = today - dt.timedelta(days=30)
    bar_day = as_of - dt.timedelta(days=1)
    nav_day = as_of - dt.timedelta(days=3)
    post_rows = {
        "f_as": [{"fet_as": 3e8, "fet_as_d": bar_day.isoformat()}],
        "fees": [{"date": bar_day.isoformat(), "m_f_r": 0.005, "c_f_r": 0.001}],
        "bars": [{"date": bar_day.isoformat(), "close": 2.0, "volume": 1000, "amount": 2000}],
        "navs": [{"date": nav_day.isoformat(), "netValue": 2.1}],
    }
    _setup_etf_env(monkeypatch, tmp, today, post_rows=post_rows,
                   lsjz_rows=[{"FSRQ": nav_day.isoformat(), "DWJZ": "2.1"}])
    out = etf_data.fetch("510300", force=True, mode="postclose", as_of=as_of.isoformat())
    assert out["trade_date"] == bar_day.isoformat()
    assert out["nav_date"] == nav_day.isoformat()
    assert out["premium_basis"] == "cross_day_proxy"
    assert out["tier"] == "L4-proxy"
    dec = screen._decide_etf([{"code": "510300", "size": out["size_yi"],
                               "tier": out["tier"]}])
    assert dec["status"] == "unjudged"


def test_r05_refresh_etf_sizes_fail_closed_bounds(monkeypatch):
    import screen
    today = dt.date.today()
    monkeypatch.delenv("IIA_DATA_END", raising=False)
    monkeypatch.delenv("IIA_DATA_END_CN", raising=False)
    monkeypatch.delenv("IIA_DATA_END_HK", raising=False)
    monkeypatch.delenv("IIA_DATA_END_US", raising=False)
    # 现时模式（base == today）仍走严格实时新鲜度校验；交易日历无数据时退回上一工作日。
    monkeypatch.setattr(screen, "RUN_END", today)
    monkeypatch.setattr(screen, "_market_trading_dates", lambda *a, **k: [])

    def mk():
        return screen.Row(area="cn", code="000300", name="沪深300", status="selected",
                          data_end=today.isoformat(), a_speed=0.01,
                          etf={"code": "510300", "size": 2.16, "date": "2025-01-01"})

    future = (today + dt.timedelta(days=2)).isoformat()
    old = (today - dt.timedelta(days=30)).isoformat()
    # 未来行情（晚于 RUN_END）：拒绝采用并清空规模。
    r = mk()
    monkeypatch.setattr(screen, "_latest_etf_sizes",
                        lambda codes: {"510300": {"size": 3.0, "date": future}})
    screen._refresh_etf_sizes([r])
    assert r.status == "unjudged" and "晚于截止日" in r.fail_reason
    assert r.etf["size"] is None and r.etf["size_stale"] is True and r.a_speed == 0.0

    # 批量行情整体为空：fail-closed，不保留旧规模。
    r = mk()
    monkeypatch.setattr(screen, "_latest_etf_sizes", lambda codes: {})
    screen._refresh_etf_sizes([r])
    assert r.status == "unjudged" and r.fail_reason == "ETF实时规模未取到"
    assert r.etf["size"] is None and r.etf["size_stale"] is True

    # 批量行情缺该 ETF 代码：fail-closed。
    r = mk()
    monkeypatch.setattr(screen, "_latest_etf_sizes",
                        lambda codes: {"159999": {"size": 3.0, "date": today.isoformat()}})
    screen._refresh_etf_sizes([r])
    assert r.status == "unjudged" and r.fail_reason == "ETF实时规模未取到"
    assert r.etf["size"] is None

    # 旧行情（早于上一工作日）：fail-closed。
    r = mk()
    monkeypatch.setattr(screen, "_latest_etf_sizes",
                        lambda codes: {"510300": {"size": 3.0, "date": old}})
    screen._refresh_etf_sizes([r])
    assert r.status == "unjudged" and "早于上一交易日" in r.fail_reason
    assert r.etf["size"] is None and r.etf["size_stale"] is True

    # 正常目标日行情：接受并更新。
    r = mk()
    monkeypatch.setattr(screen, "_latest_etf_sizes",
                        lambda codes: {"510300": {"size": 3.0, "date": today.isoformat()}})
    screen._refresh_etf_sizes([r])
    assert r.status == "selected" and r.etf["size"] == 3.0 and r.etf["size_stale"] is False


def test_r05_refresh_etf_sizes_skips_live_for_historical_asof(monkeypatch):
    """历史固定截止日不得用当前腾讯实时行情刷新/降级已按 as_of 验证的入选行。"""
    import screen
    monkeypatch.delenv("IIA_DATA_END", raising=False)
    monkeypatch.delenv("IIA_DATA_END_CN", raising=False)
    monkeypatch.setattr(screen, "RUN_END", dt.date(2026, 12, 8))
    monkeypatch.setattr(screen, "_latest_etf_sizes",
                        lambda codes: (_ for _ in ()).throw(
                            AssertionError("历史 as_of 不应拉取当前实时规模")))
    r = screen.Row(area="cn", code="000300", name="沪深300", status="selected",
                   data_end="2026-12-08", a_speed=0.01,
                   etf={"code": "510300", "size": 2.16, "date": "2026-12-08",
                        "fee_complete": True, "tier": "L4"})
    screen._refresh_etf_sizes([r])
    assert r.status == "selected"
    assert r.etf["size"] == 2.16 and r.etf["date"] == "2026-12-08"
    assert r.etf["size_refresh"] == "skipped-historical-asof"


def test_r05_full_main_historical_as_of_keeps_selected(monkeypatch, tmp):
    """历史截止日走完整 screen.main（含收尾刷新）后 selected 仍保持 selected。"""
    import screen
    import index_universe as iu
    import data_source
    as_of = dt.date(2026, 12, 8)
    for k in ("IIA_DATA_END", "IIA_DATA_END_CN", "IIA_DATA_END_HK", "IIA_DATA_END_US"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("IIA_ATLAS_CHILD", "1")
    monkeypatch.setenv("IIA_DATA_END", as_of.isoformat())
    monkeypatch.setattr(screen, "RUN_END", None)
    monkeypatch.setattr(screen, "CACHE_DIR", tmp / "screen_cache")
    monkeypatch.setattr(screen, "ETF_CACHE_DIR", tmp / "etf_cache")
    items = (_fake_universe_rows_indexinfo("cn", 520) +
             _fake_universe_rows_indexinfo("hk", 36) +
             _fake_universe_rows_indexinfo("us", 1))
    items[0] = iu.IndexInfo(area="cn", code="000300", name="沪深300")
    u = iu.Universe(items, "cache", area_status={"cn": "cache", "hk": "cache", "us": "cache"})
    monkeypatch.setattr(iu, "get_universe", lambda *a, **k: u)
    monkeypatch.setattr(screen, "_latest_etf_sizes",
                        lambda codes: (_ for _ in ()).throw(
                            AssertionError("历史 as_of 不应拉取当前实时规模")))
    monkeypatch.setattr(data_source, "DataSource", lambda *a, **k: SimpleNamespace())

    def fake_screen_one(info, ds):
        if info.code != "000300":
            return screen.Row(area=info.area, code=info.code, name=info.name,
                              status="rejected", fail_reason="stub")
        return screen.Row(area="cn", code="000300", name="沪深300", status="selected",
                          data_end=as_of.isoformat(), low_metrics=["PE"], a_speed=0.0,
                          etf={"code": "510300", "name": "沪深300ETF", "size": 2.16,
                               "date": as_of.isoformat(), "tier": "L4", "fee_complete": True})

    monkeypatch.setattr(screen, "screen_one", fake_screen_one)
    out = tmp / "out_hist_main"
    rc = screen.main(["--screen-only", "--codes", "000300", "--out", str(out)])
    assert rc == 0, rc
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    row = data["rows"][0]
    assert row["status"] == "selected"
    assert row["etf"]["size"] == 2.16 and row["etf"]["date"] == as_of.isoformat()
    assert row["etf"]["size_refresh"] == "skipped-historical-asof"
    assert data["counts"]["selected"] == 1 and data["counts"]["unjudged"] == 0


def test_r05_fetch_fund_info_ignores_future_quote_and_undated_fee_for_historical(monkeypatch):
    import screen
    monkeypatch.setattr(screen, "_read_etf_cache",
                        lambda code: (_ for _ in ()).throw(
                            AssertionError("历史 as_of 不得读取当前无日期费率的 ETF 信息缓存")))
    monkeypatch.setattr(screen, "_latest_etf_size",
                        lambda code: (_ for _ in ()).throw(
                            AssertionError("历史 as_of 不得读取当前实时规模")))
    rec = screen._fetch_fund_info("510300", as_of="2026-11-01")
    assert rec.get("size") is None
    assert not rec.get("fee_complete")
    assert rec.get("fee") is None


def test_r05_historical_as_of_cached_complete_fee_cannot_make_l4(monkeypatch):
    """复现：缓存当前 fee=0.9 完整 + 理杏仁 as_of 费用不完整 → 不得 pass/L4/0.9。"""
    import screen
    from index_universe import IndexInfo
    monkeypatch.delenv("IIA_ETF_MODE", raising=False)
    monkeypatch.setattr(screen, "RUN_END", dt.date(2026, 11, 1))
    monkeypatch.setattr(screen, "_read_etf_cache",
                        lambda code: {"size": 3.0, "date": "2026-12-15", "fee": 0.9,
                                      "fee_complete": True, "fee_source": "基金页面实际分项",
                                      "fee_parts": {"管理费率": 0.5, "托管费率": 0.1,
                                                    "销售服务费率": 0.2, "其他费用": 0.1}})
    monkeypatch.setattr(screen, "_latest_etf_size",
                        lambda code: {"size": 3.0, "date": "2026-12-15"})
    monkeypatch.setattr(screen.etf_data, "fetch", lambda *a, **k: {
        "size_yi": 3.0, "size_date": "2026-10-30",
        "trade_date": "2026-10-30", "volume": 10000, "amount": 21000.0,
        "close": 2.1, "nav": 2.1, "nav_date": "2026-10-30",
        "premium_pct": 0.0, "premium_basis": "same_day_nav",
        "premium_reason": "same_day", "premium_date": "2026-10-30",
        "manage_fee": None, "custody_fee": None, "sales_fee": None, "fee_date": "",
        "fee_complete": False, "tier": "L3.5",
    })
    info = IndexInfo(area="cn", code="000300", name="沪深300")
    ej = screen._etf_judge(info, _TrackDS())
    assert ej["status"] == "unjudged"
    assert ej["reason"] == "etf_data_incomplete"
    etf = ej["etf"]
    assert etf["fee_complete"] is False
    assert etf.get("fee") is None
    assert etf["tier"] == "L3.5" and etf["tier"] != "L4"
    assert screen._etf_fee_pct(etf) is None


def test_r05_read_etf_cache_strips_undated_fees_for_historical_asof(monkeypatch, tmp):
    import screen
    today = dt.date.today()
    hist = (today - dt.timedelta(days=10)).isoformat()
    monkeypatch.setattr(screen, "ETF_CACHE_DIR", tmp / "etf_cache")
    (tmp / "etf_cache").mkdir()
    rec = {"size": 3.0, "date": (today - dt.timedelta(days=12)).isoformat(),
           "fee": 0.9, "fee_complete": True,
           "fee_parts": {"管理费率": 0.5, "托管费率": 0.1},
           "fee_source": "基金页面实际分项", "fee_date": hist}
    (tmp / "etf_cache" / "510300.json").write_text(
        json.dumps({"saved": dt.datetime.now().isoformat(), "data": rec}), encoding="utf-8")
    stripped = screen._read_etf_cache("510300", as_of=hist)
    assert stripped["fee_complete"] is False
    assert stripped.get("fee") is None and "fee_parts" not in stripped
    live = screen._read_etf_cache("510300", as_of=today.isoformat())
    assert live["fee_complete"] is True and live["fee"] == 0.9


def test_previous_trading_day_handles_holiday_and_weekend(monkeypatch):
    import screen
    d = dt.date
    dates = [d(2026, 9, 29), d(2026, 9, 30), d(2026, 10, 8), d(2026, 10, 9)]
    # 周中假期：base=2026-10-07 不在交易序列，上一交易日应为 09-30（不是 10-06）。
    assert screen._previous_trading_day(d(2026, 10, 7), dates) == d(2026, 9, 30)
    # base 是交易日：取前一交易日。
    assert screen._previous_trading_day(d(2026, 10, 9), dates) == d(2026, 10, 8)
    # 周末（周一 base）→ 周五。
    assert screen._previous_trading_day(d(2026, 10, 12), dates) == d(2026, 10, 9)
    # 无日历时退回上一自然工作日（周日 → 周五）。
    assert screen._previous_trading_day(d(2026, 10, 11), []) == d(2026, 10, 9)


def test_market_trading_dates_reads_cached_daily(monkeypatch):
    import screen
    rows = [{"date": x} for x in ("2026-09-29", "2026-09-30", "2026-10-08", "2026-10-09")]
    monkeypatch.setattr(screen.data_source, "_read_cache",
                        lambda *a, **k: {"data": rows})
    got = screen._market_trading_dates("cn", "000300", dt.date(2026, 10, 7))
    assert [x.isoformat() for x in got] == ["2026-09-29", "2026-09-30"]
    monkeypatch.setattr(screen.data_source, "_read_cache", lambda *a, **k: None)
    assert screen._market_trading_dates("cn", "000300", dt.date(2026, 10, 7)) == []


def test_refresh_etf_sizes_uses_calendar_for_holiday_quote(monkeypatch):
    """周中假期最后交易日早于上一自然工作日，也不得误判为过期。"""
    import screen
    today = dt.date.today()
    last_trade = today - dt.timedelta(days=5)
    cal = [today - dt.timedelta(days=12), last_trade]
    monkeypatch.delenv("IIA_DATA_END", raising=False)
    monkeypatch.delenv("IIA_DATA_END_CN", raising=False)
    monkeypatch.setattr(screen, "RUN_END", today)
    monkeypatch.setattr(screen, "_market_trading_dates", lambda area, code, base: cal)

    def mk():
        return screen.Row(area="cn", code="000300", name="沪深300", status="selected",
                          data_end=today.isoformat(), a_speed=0.01,
                          etf={"code": "510300", "size": 2.16, "date": "2025-01-01"})

    r = mk()
    monkeypatch.setattr(screen, "_latest_etf_sizes",
                        lambda codes: {"510300": {"size": 3.0, "date": last_trade.isoformat()}})
    screen._refresh_etf_sizes([r])
    assert r.status == "selected"
    assert r.etf["size"] == 3.0 and r.etf["date"] == last_trade.isoformat()

    r2 = mk()
    older = (last_trade - dt.timedelta(days=1)).isoformat()
    monkeypatch.setattr(screen, "_latest_etf_sizes",
                        lambda codes: {"510300": {"size": 3.0, "date": older}})
    screen._refresh_etf_sizes([r2])
    assert r2.status == "unjudged" and "早于上一交易日" in r2.fail_reason


# ====================================================================== R-06


def _daily_ending(end: dt.date, n: int = 180):
    start = end - dt.timedelta(days=n - 1)
    return [SimpleNamespace(date=start + dt.timedelta(days=i),
                            pe=10 + i * 0.01, pb=1 + i * 0.001, ps=2 + i * 0.002)
            for i in range(n)]


def test_r06_screen_one_rejects_degraded_and_stale_daily(monkeypatch):
    import screen
    from index_universe import IndexInfo
    info = IndexInfo(area="cn", code="000300", name="沪深300")
    monkeypatch.setattr(screen, "RUN_END", dt.date(2026, 12, 15))
    monkeypatch.setattr(screen, "_tracking_has_etf", lambda info, ds: True)

    class DS:
        def __init__(self, daily, degraded=False):
            self.daily = daily
            self.degraded = degraded

        def fetch_fundamental(self, *a, **k):
            last = self.daily[-1].date.isoformat()
            return SimpleNamespace(ok=True, daily=self.daily, degraded=self.degraded,
                                   reason="401；已降级使用缓存" if self.degraded else "",
                                   data_through=self.daily[-1].date, data=[])

    # 降级日频：即使末日等于目标日，也不得计算统计。
    row = screen.screen_one(info, DS(_daily_ending(dt.date(2026, 12, 15)), degraded=True))
    assert row.status == "unjudged" and "降级" in row.fail_reason
    assert row.data_end == "2026-12-15"
    assert not row.current_pcts  # 未进入统计

    # 非降级但末日落后于目标截止日：旧快照不得当当日。
    row = screen.screen_one(info, DS(_daily_ending(dt.date(2026, 12, 1)), degraded=False))
    assert row.status == "unjudged" and "未更新至目标截止日" in row.fail_reason
    assert row.data_end == "2026-12-01"
    assert not row.current_pcts

    # 未来日频（晚于目标截止日）：同样拒绝。
    row = screen.screen_one(info, DS(_daily_ending(dt.date(2026, 12, 20)), degraded=False))
    assert row.status == "unjudged" and "晚于目标截止日" in row.fail_reason


def test_r06_screen_one_rejects_degraded_financials(monkeypatch):
    import screen
    from index_universe import IndexInfo
    from stats import criteria_cache
    info = IndexInfo(area="cn", code="000300", name="沪深300")
    monkeypatch.setattr(screen, "RUN_END", dt.date(2026, 12, 15))
    monkeypatch.setattr(screen, "_tracking_has_etf", lambda info, ds: True)

    class T:
        passed = True

    class DS:
        def fetch_fundamental(self, *a, **k):
            return SimpleNamespace(ok=True, daily=_daily_ending(dt.date(2026, 12, 15)),
                                   degraded=False, reason="", data=[])

        def fetch_fs(self, *a, **k):
            return SimpleNamespace(ok=True, fin=[object()], data=[], degraded=True,
                                   reason="401；已降级使用 2026-09-01 缓存", data_through=None)

    monkeypatch.setattr(screen, "_pcts", lambda daily, key: (
        {"PE": [0.2], "PB": [0.2], "PS": [0.5]}, {"PE": [True], "PB": [True], "PS": [True]},
        {"PE": 0.1, "PB": 0.1, "PS": 0.5}))
    monkeypatch.setattr(screen, "_gate_info", lambda seq: {"ready": True})
    monkeypatch.setattr(screen, "_etf_judge", lambda info, ds: {
        "status": "pass", "reason": "", "etfs": [{"code": "510300", "tier": "L4"}],
        "etf": {"code": "510300", "size": 3.0, "tier": "L4", "fee_complete": True,
                "manage_fee": 0.005, "custody_fee": 0.001}})
    monkeypatch.setattr(criteria_cache, "get_or_compute", lambda *a, **k: {
        m: {"c5": {}, "c4": {}, "_c5": T(), "_c4": T()} for m in ("PE", "PB", "PS")})
    row = screen.screen_one(info, DS())
    assert row.status == "unjudged"
    assert "财务使用降级缓存" in row.fail_reason
    assert row.data_end == "2026-12-15"


def test_r06_write_outputs_downgrades_lagging_and_reports_min_cutoff(monkeypatch, tmp):
    import screen
    monkeypatch.delenv("IIA_DATA_END", raising=False)
    monkeypatch.delenv("IIA_DATA_END_CN", raising=False)
    monkeypatch.setattr(screen, "RUN_END", dt.date(2026, 12, 15))
    old = screen.Row(area="cn", code="111111", name="老入选", status="selected",
                     data_end="2026-12-01", low_metrics=["PE"])
    fresh = screen.Row(area="cn", code="222222", name="新否决", status="rejected",
                       fail_reason="c3_not_low", data_end="2026-12-15")
    counts = screen.write_outputs([old, fresh], tmp / "out")
    assert counts["selected"] == 0 and counts["rejected"] == 1 and counts["unjudged"] == 1
    assert counts["judged"] == 1  # 落后入选行不再计入已判定
    assert old.status == "unjudged" and "落后" in old.fail_reason
    assert counts["data_end_by_area"]["cn"] == "2026-12-01"  # 最小截止日，不被 12-15 遮盖
    assert counts["data_end_max_by_area"]["cn"] == "2026-12-15"
    lag = counts["data_lag_rows"]
    assert len(lag) == 1 and lag[0]["code"] == "111111" and lag[0]["target"] == "2026-12-15"
    data = json.loads((tmp / "out" / "results.json").read_text(encoding="utf-8"))
    assert any(r["code"] == "111111" and r["status"] == "unjudged" for r in data["rows"])
    assert "数据截止落后" in (tmp / "out" / "report.md").read_text(encoding="utf-8")


# ====================================================================== R-07


def _write_screen_run(scr_dir: pathlib.Path, bid: str, iso: str):
    scr_dir.mkdir(parents=True, exist_ok=True)
    counts = {"total": 1, "selected": 1, "rejected": 0, "unjudged": 0,
              "size_unknown": 0, "judged": 1, "data_cutoff": iso,
              "data_end_by_area": {"cn": iso}, "counts_by_area": {"cn": 1}}
    (scr_dir / "results.json").write_text(json.dumps({
        "params": {}, "params_hash": "h", "build_id": bid, "counts": counts,
        "rows": [{"area": "cn", "code": "000300", "name": "沪深300", "status": "selected"}],
    }, ensure_ascii=False), encoding="utf-8")
    (scr_dir / "build_info.json").write_text(json.dumps({"build_id": bid}), encoding="utf-8")
    (scr_dir / f"选指报告_{iso}.html").write_text("<html><body>本次选指报告</body></html>",
                                                 encoding="utf-8")


def _write_dist_run(dist_dir: pathlib.Path, bid: str, iso: str):
    dist_dir.mkdir(parents=True, exist_ok=True)
    (dist_dir / "build_info.json").write_text(json.dumps({"build_id": bid}), encoding="utf-8")
    (dist_dir / f"估值分布_{iso}.html").write_text("<html><body>本次估值分布</body></html>",
                                                 encoding="utf-8")


def _atlas_env(monkeypatch, tmp, bid="bid-r07"):
    import atlas
    import snapshot
    monkeypatch.setattr(atlas, "BASE", tmp)
    (tmp / "VERSION").write_text("394", encoding="utf-8")
    monkeypatch.setattr(atlas.build_id, "compute", lambda *a, **k: bid)
    monkeypatch.setattr(snapshot, "detect_targets",
                        lambda *a, **k: {"cn": dt.date.today()})
    monkeypatch.setattr(snapshot, "warm_daily", lambda *a, **k: {})
    try:
        import hygiene
        monkeypatch.setattr(hygiene, "check",
                            lambda *a, **k: SimpleNamespace(errors=[]))
    except Exception:
        pass
    return atlas, bid


def test_r07_parallel_rc4_without_fresh_report_refuses_old_reports(monkeypatch, tmp, capsys):
    import datetime as _dt
    atlas, bid = _atlas_env(monkeypatch, tmp)
    today = _dt.date.today()
    iso = today.isoformat()
    dname = f"{today:%Y%m%d}"
    scr_dir = tmp / "reports_screen" / dname
    dist_dir = tmp / "reports_distribution" / dname
    # 同目录旧报告：旧 build_id + 旧 mtime。
    _write_screen_run(scr_dir, "old-build", iso)
    _write_dist_run(dist_dir, "old-build", iso)
    old_ts = time.time() - 3600
    for p in scr_dir.iterdir():
        os.utime(p, (old_ts, old_ts))
    for p in dist_dir.iterdir():
        os.utime(p, (old_ts, old_ts))
    monkeypatch.setattr(atlas, "_run_parallel", lambda *a, **k: (4, 0))
    out = tmp / "out-par-rc4"
    rc = atlas.main(["选指", "--out", str(out), "--refresh"])
    assert rc == 4  # 不得把 screen rc=4 当成功返回 0
    combined = out / f"估值分布与选指报告_{iso}.html"
    assert not combined.exists()  # 不得用旧报告/占位符生成合并页
    printed = capsys.readouterr()
    assert "报告缺失" not in printed.out
    assert "合并报告：" not in printed.out


def test_r07_parallel_rc4_with_fresh_complete_reports_writes_and_propagates(monkeypatch, tmp):
    import datetime as _dt
    atlas, bid = _atlas_env(monkeypatch, tmp)
    today = _dt.date.today()
    iso = today.isoformat()
    dname = f"{today:%Y%m%d}"
    scr_dir = tmp / "reports_screen" / dname
    dist_dir = tmp / "reports_distribution" / dname

    def fake_parallel(*a, **k):
        _write_screen_run(scr_dir, os.environ["IIA_BUILD_ID"], iso)
        _write_dist_run(dist_dir, os.environ["IIA_BUILD_ID"], iso)
        return (4, 0)

    monkeypatch.setattr(atlas, "_run_parallel", fake_parallel)
    out = tmp / "out-par-fresh"
    rc = atlas.main(["选指", "--out", str(out), "--refresh"])
    assert rc == 4
    combined = out / f"估值分布与选指报告_{iso}.html"
    assert combined.is_file()
    html = combined.read_text(encoding="utf-8")
    assert "本次选指报告" in html and "本次估值分布" in html
    assert "报告缺失" not in html


def test_r07_parallel_rc3_propagates_and_rc0_still_zero(monkeypatch, tmp):
    import datetime as _dt
    atlas, bid = _atlas_env(monkeypatch, tmp)
    today = _dt.date.today()
    iso = today.isoformat()
    dname = f"{today:%Y%m%d}"
    scr_dir = tmp / "reports_screen" / dname
    dist_dir = tmp / "reports_distribution" / dname

    def fake_parallel(*a, **k):
        _write_screen_run(scr_dir, os.environ["IIA_BUILD_ID"], iso)
        _write_dist_run(dist_dir, os.environ["IIA_BUILD_ID"], iso)
        return (3, 0)

    monkeypatch.setattr(atlas, "_run_parallel", fake_parallel)
    out = tmp / "out-par-3"
    assert atlas.main(["选指", "--out", str(out), "--refresh"]) == 3
    assert (out / f"估值分布与选指报告_{iso}.html").is_file()
    assert atlas.main(["选指", "--out", str(out), "--refresh"]) == 3

    # 去抖动：第三段验证“本轮 rc=0 但没有本次新产物”。上一轮 fake 子进程写入的
    # 产物可能距本次 main 开始不足 atlas._fresh_file 的 5ms 容差（Windows 上更不稳定），
    # 因此显式把上一轮产物 mtime 调旧，不依赖两轮调用之间的墙钟耗时。
    old_ts = time.time() - 3600
    for _d in (scr_dir, dist_dir):
        for _p in _d.iterdir():
            os.utime(_p, (old_ts, old_ts))

    monkeypatch.setattr(atlas, "_run_parallel", lambda *a, **k: (0, 0))
    out0 = tmp / "out-par-0"
    assert atlas.main(["选指", "--out", str(out0), "--refresh"]) == 1  # 无本次产物 -> 失败
    assert not (out0 / f"估值分布与选指报告_{iso}.html").exists()


def test_r07_sequential_propagates_rc3_and_aborts_on_missing_rc4(monkeypatch, tmp):
    import datetime as _dt
    import screen
    import distribution
    atlas, bid = _atlas_env(monkeypatch, tmp)
    today = _dt.date.today()
    iso = today.isoformat()
    dname = f"{today:%Y%m%d}"
    scr_dir = tmp / "reports_screen" / dname
    dist_dir = tmp / "reports_distribution" / dname
    monkeypatch.setenv("IIA_ATLAS_SEQUENTIAL", "1")
    called = {}

    def fake_screen(argv):
        called["screen"] = True
        _write_screen_run(scr_dir, os.environ["IIA_BUILD_ID"], iso)
        return 3

    def fake_dist(argv):
        called["dist"] = True
        _write_dist_run(dist_dir, os.environ["IIA_BUILD_ID"], iso)
        return 0

    monkeypatch.setattr(screen, "main", fake_screen)
    monkeypatch.setattr(distribution, "main", fake_dist)
    out = tmp / "out-seq-3"
    assert atlas.main(["选指", "--out", str(out), "--refresh"]) == 3
    assert called == {"screen": True, "dist": True}
    assert (out / f"估值分布与选指报告_{iso}.html").is_file()

    # 顺序分支：screen rc=4 未写报告 -> 不跑 distribution、不写合并页，返回 4。
    called.clear()
    scr2 = tmp / "reports_screen" / "never"
    shutil.rmtree(scr_dir, ignore_errors=True)
    shutil.rmtree(dist_dir, ignore_errors=True)
    monkeypatch.setattr(screen, "main", lambda argv: 4)
    monkeypatch.setattr(distribution, "main", fake_dist)
    out2 = tmp / "out-seq-4"
    assert atlas.main(["选指", "--out", str(out2), "--refresh"]) == 4
    assert called == {}
    assert not (out2 / f"估值分布与选指报告_{iso}.html").exists()


def test_r07_write_combined_refuses_missing_reports(tmp):
    import atlas
    with pytest.raises(FileNotFoundError):
        atlas._write_combined(tmp / "out", "选指", tmp / "scr", tmp / "dist")


# ====================================================================== R-08


def _fake_universe_rows(area: str, n: int):
    if area == "cn":
        return [{"stockCode": f"{600000 + i:06d}", "name": f"沪指数{i}"} for i in range(n)]
    if area == "hk":
        return [{"stockCode": f"HK{i:04d}", "name": f"港指数{i}"} for i in range(n)]
    return [{"stockCode": f".US{i:04d}", "name": f"美指数{i}"} for i in range(n)]


def _fake_universe_rows_indexinfo(area: str, n: int):
    import index_universe as iu
    return [iu.IndexInfo(area=area, code=r["stockCode"], name=r["name"])
            for r in _fake_universe_rows(area, n)]


def test_r08_partial_market_failure_not_marked_live(monkeypatch, tmp):
    import index_universe as iu
    import data_source as ds
    monkeypatch.setattr(iu, "CACHE_DIR", tmp / "universe")
    monkeypatch.setattr(iu.config, "read_token", lambda: "fake-token")
    cn_rows = _fake_universe_rows("cn", 520)

    def fake_req(url, payload):
        if url.endswith("cn/index"):
            return {"data": cn_rows}
        raise RuntimeError("503 限流")

    monkeypatch.setattr(ds, "_request_with_retry", fake_req)
    items, source, status, errors = iu.fetch_universe_detailed(force=True)
    assert source == "partial" and source != "live"
    assert len(items) == 520 and all(it.area == "cn" for it in items)
    assert status == {"cn": "live", "hk": "missing", "us": "missing"}
    assert "hk" in errors and "us" in errors
    u = iu.Universe(items, source, area_status=status, area_errors=errors)
    problems = iu.validate_full_universe(u)
    assert any("部分市场缺失" in p for p in problems)
    assert any("缺少市场 hk" in p for p in problems)
    assert any("缺少市场 us" in p for p in problems)
    # 普通 fetch_universe 入口也不得再返回 live。
    items2, source2 = iu.fetch_universe(force=True)
    assert source2 == "partial"


def test_r08_stale_cache_and_fallback_preserve_status(monkeypatch, tmp):
    import index_universe as iu
    import data_source as ds
    monkeypatch.setattr(iu, "CACHE_DIR", tmp / "universe")

    def boom(*a, **k):
        raise RuntimeError("401 Unauthorized")

    monkeypatch.setattr(ds, "_request_with_retry", boom)
    items, source = iu.fetch_universe(force=True)
    assert source == "fallback" and len(items) == 12
    u = iu.Universe(items, source)
    assert any("内置兜底" in p for p in iu.validate_full_universe(u))

    # 过期缓存的 hk + live cn/us：整体只能是 stale，不是 live。
    old = (dt.date.today() - dt.timedelta(days=30)).isoformat()
    (tmp / "universe").mkdir(parents=True, exist_ok=True)
    (tmp / "universe" / "hk.json").write_text(json.dumps({
        "fetched_at": old, "data": _fake_universe_rows("hk", 36)}), encoding="utf-8")

    def partial_req(url, payload):
        if url.endswith("cn/index"):
            return {"data": _fake_universe_rows("cn", 520)}
        if url.endswith("us/index"):
            return {"data": _fake_universe_rows("us", 1)}
        raise RuntimeError("hk timeout")

    monkeypatch.setattr(ds, "_request_with_retry", partial_req)
    items2, source2, status2, _errs = iu.fetch_universe_detailed(force=True)
    assert source2 == "stale" and source2 != "live"
    assert status2["hk"] == "stale" and status2["cn"] == "live" and status2["us"] == "live"
    u2 = iu.Universe(items2, source2, area_status=status2)
    assert any("过期缓存" in p for p in iu.validate_full_universe(u2))


def test_r08_full_coverage_cache_passes_validation(monkeypatch, tmp):
    import index_universe as iu
    rows = {}
    for area, n in (("cn", 520), ("hk", 36), ("us", 1)):
        rows[area] = _fake_universe_rows(area, n)
    for area, items in rows.items():
        (tmp / "universe").mkdir(parents=True, exist_ok=True)
        (tmp / "universe" / f"{area}.json").write_text(json.dumps({
            "fetched_at": dt.date.today().isoformat(), "data": items}), encoding="utf-8")
    monkeypatch.setattr(iu, "CACHE_DIR", tmp / "universe")
    items, source = iu.fetch_universe(force=False)
    assert source == "cache" and len(items) == 557
    assert iu.validate_full_universe(iu.Universe(items, source)) == []


def test_r08_truncated_or_duplicate_live_universe_rejected(monkeypatch, tmp):
    import index_universe as iu
    import data_source as ds
    # 1) live 但 cn 被截断到 300 条（旧下限 100 会放过）。
    cn = _fake_universe_rows_indexinfo("cn", 300)
    hk = _fake_universe_rows_indexinfo("hk", 36)
    us = _fake_universe_rows_indexinfo("us", 1)
    u = iu.Universe(cn + hk + us, "live",
                    area_status={"cn": "live", "hk": "live", "us": "live"})
    probs = iu.validate_full_universe(u)
    assert any("低于最低覆盖" in p and "市场 cn" in p for p in probs), probs

    # 2) 三市场接口都“成功”但 cn 截断：fetch 标记 live，仍须被批量入口校验拒绝。
    monkeypatch.setattr(iu, "CACHE_DIR", tmp / "universe")
    monkeypatch.setattr(iu.config, "read_token", lambda: "fake-token")

    def fake_req(url, payload):
        if url.endswith("cn/index"):
            return {"data": _fake_universe_rows("cn", 300)}
        if url.endswith("hk/index"):
            return {"data": _fake_universe_rows("hk", 36)}
        return {"data": _fake_universe_rows("us", 1)}

    monkeypatch.setattr(ds, "_request_with_retry", fake_req)
    items, source, status, _errors = iu.fetch_universe_detailed(force=True)
    assert source == "live" and status == {"cn": "live", "hk": "live", "us": "live"}
    u_live = iu.Universe(items, source, area_status=status)
    probs_live = iu.validate_full_universe(u_live)
    assert any("低于最低覆盖" in p and "市场 cn" in p for p in probs_live), probs_live

    # 3) 数量够但同市场代码重复（重复项顶替了唯一项）→ 拒绝。
    cn_full = _fake_universe_rows_indexinfo("cn", 520)
    cn_full[-1] = iu.IndexInfo(area="cn", code=cn_full[0].code, name="重复代码")
    u_dup = iu.Universe(cn_full + _fake_universe_rows_indexinfo("hk", 36) +
                        _fake_universe_rows_indexinfo("us", 1), "live",
                        area_status={"cn": "live", "hk": "live", "us": "live"})
    probs_dup = iu.validate_full_universe(u_dup)
    assert any("重复代码" in p and "市场 cn" in p for p in probs_dup), probs_dup

    # 4) 正常全量 520/36/1 通过。
    u_ok = iu.Universe(_fake_universe_rows_indexinfo("cn", 520) +
                       _fake_universe_rows_indexinfo("hk", 36) + us, "live",
                       area_status={"cn": "live", "hk": "live", "us": "live"})
    assert iu.validate_full_universe(u_ok) == []


def test_r08_screen_and_distribution_refuse_incomplete_full_market(monkeypatch, tmp):
    import screen
    import distribution
    import index_universe as iu
    import data_source
    fallback = iu.Universe(
        [iu.IndexInfo(area=a, code=c, name=n) for n, (a, c) in iu.CORE_FALLBACK.items()],
        "fallback", area_status={"cn": "missing", "hk": "missing", "us": "missing"})
    monkeypatch.setattr(iu, "get_universe", lambda *a, **k: fallback)
    monkeypatch.setattr(data_source, "DataSource",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应进入取数")))
    monkeypatch.setenv("IIA_ATLAS_CHILD", "1")

    s_out = tmp / "screen_out"
    rc = screen.main(["--screen-only", "--out", str(s_out)])
    assert rc == 1
    assert not (s_out / "results.json").exists()
    assert not list(s_out.glob("*.html"))

    d_out = tmp / "dist_out"
    rc = distribution.main(["--distribution-only", "--out", str(d_out)])
    assert rc == 1
    assert not list(d_out.glob("*.html"))


def test_r08_targeted_single_index_still_uses_fallback(monkeypatch, tmp):
    import screen
    import distribution
    import index_universe as iu
    import data_source
    fallback = iu.Universe(
        [iu.IndexInfo(area=a, code=c, name=n) for n, (a, c) in iu.CORE_FALLBACK.items()],
        "fallback", area_status={"cn": "missing", "hk": "missing", "us": "missing"})
    monkeypatch.setattr(iu, "get_universe", lambda *a, **k: fallback)
    monkeypatch.setenv("IIA_ATLAS_CHILD", "1")
    monkeypatch.setattr(screen, "CACHE_DIR", tmp / "screen_cache")
    monkeypatch.setattr(screen, "ETF_CACHE_DIR", tmp / "etf_cache")
    monkeypatch.setattr(screen, "RUN_END", None)

    class FakeDS:
        def __init__(self, *a, **k):
            pass

    monkeypatch.setattr(data_source, "DataSource", FakeDS)
    monkeypatch.setattr(screen, "screen_one",
                        lambda info, ds: screen.Row(area=info.area, code=info.code,
                                                    name=info.name, status="rejected",
                                                    fail_reason="stub_reject"))
    s_out = tmp / "screen_single"
    rc = screen.main(["--screen-only", "--codes", "000300", "--out", str(s_out)])
    assert rc in (0, 3)
    assert (s_out / "results.json").is_file()

    # 估值分布单指数/调试查询同样可用退回清单（--codes 跑通并输出报告）。
    today = dt.date.today()

    def fake_load_one(info, ds, raw_ds=None):
        return ([today], {"PE": [0.1], "PB": [0.2], "PS": [0.5]},
                {"PE": [True], "PB": [True], "PS": [True]},
                {"PE": [10.0], "PB": [1.0], "PS": [2.0]})

    monkeypatch.setattr(distribution, "load_one", fake_load_one)
    d_out = tmp / "dist_single"
    rc2 = distribution.main(["--distribution-only", "--codes", "000300", "--out", str(d_out)])
    assert rc2 == 0, rc2
    assert list(d_out.glob("估值分布_*.html"))


# ====================================================================== M-04


def _fin_pt(period, visible, value):
    return SimpleNamespace(period=period, visible_from=visible,
                           np_ttm=value, equity=value, revenue_ttm=value)


def test_m04_orders_by_period_not_disclosure_date():
    import screen
    fin = [
        _fin_pt(dt.date(2025, 12, 31), dt.date(2026, 4, 29), 100.0),  # 年报后披露
        _fin_pt(dt.date(2026, 3, 31), dt.date(2026, 4, 28), 120.0),   # 一季报先披露
    ]
    got = screen.c5_financial_growth(fin, ["PE"], as_of=dt.date(2026, 6, 30))
    assert got["passed"] is True and got["status"] == "pass"
    assert got["periods"] == ["2025-12-31", "2026-03-31"]
    assert "+20.00%" in got["detail"]


def test_m04_same_period_restatement_deduped_to_earliest_version():
    import screen
    only_same = [
        _fin_pt(dt.date(2026, 9, 30), dt.date(2026, 10, 25), 100.0),
        _fin_pt(dt.date(2026, 9, 30), dt.date(2026, 11, 20), 200.0),
    ]
    got = screen.c5_financial_growth(only_same, ["PE"], as_of=dt.date(2026, 12, 1))
    assert got["status"] == "unjudged" and got["passed"] is False
    assert "不足两期" in got["reason"] or "不足两期" in got["detail"]

    with_prev = [
        _fin_pt(dt.date(2026, 6, 30), dt.date(2026, 8, 20), 90.0),
        _fin_pt(dt.date(2026, 9, 30), dt.date(2026, 10, 25), 100.0),
        _fin_pt(dt.date(2026, 9, 30), dt.date(2026, 11, 20), 200.0),
    ]
    got2 = screen.c5_financial_growth(with_prev, ["PE"], as_of=dt.date(2026, 12, 1))
    assert got2["passed"] is True
    assert got2["periods"] == ["2026-06-30", "2026-09-30"]
    # 取最早可见版本 100（+11.11%），不是重述后的 200（+122%）。
    assert "+11.11%" in got2["detail"]


def test_m04_missing_quarter_is_unjudged_not_passed():
    import screen
    fin = [
        _fin_pt(dt.date(2025, 9, 30), dt.date(2025, 10, 30), 100.0),
        _fin_pt(dt.date(2026, 3, 31), dt.date(2026, 4, 30), 200.0),  # 缺 2025-12-31
    ]
    got = screen.c5_financial_growth(fin, ["PE"], as_of=dt.date(2026, 6, 30))
    assert got["status"] == "unjudged" and got["passed"] is False
    assert got["reason"] == "财务报告期不相邻"
    assert "不相邻" in got["detail"]
    assert got["periods"] == ["2025-09-30", "2026-03-31"]


def test_m04_streak_uses_cleaned_period_sequence():
    import screen
    fin = [
        _fin_pt(dt.date(2026, 3, 31), dt.date(2026, 4, 25), 100.0),
        _fin_pt(dt.date(2026, 6, 30), dt.date(2026, 8, 20), 110.0),
        _fin_pt(dt.date(2026, 6, 30), dt.date(2026, 8, 28), 130.0),  # 重述，不参与
        _fin_pt(dt.date(2026, 9, 30), dt.date(2026, 10, 25), 120.0),
    ]
    got = screen.c5_financial_growth(fin, ["PE"], as_of=dt.date(2026, 12, 1))
    assert got["passed"] is True
    assert got["streaks"]["PE"] == 2
    assert "连涨2季" in got["detail"]


# ====================================================================== M-05


class _TrackDS:
    def fetch_tracking_funds(self, code, area=None):
        return SimpleNamespace(ok=True, reason="", data=[
            {"stockCode": "510300", "exchange": "sh", "name": "沪深300ETF",
             "shortName": "300ETF"}])


def _etf_fetch_result(*, fee_complete, manage=None, custody=None, fee=None):
    return {
        "size_yi": 3.0, "size_date": "2026-12-15",
        "trade_date": "2026-12-15", "volume": 10000, "amount": 21000.0,
        "close": 2.1, "nav": 2.1, "nav_date": "2026-12-15",
        "premium_pct": 0.0, "premium_basis": "same_day_nav",
        "premium_reason": "same_day", "premium_date": "2026-12-15",
        "manage_fee": manage, "custody_fee": custody, "sales_fee": None,
        "fee_complete": fee_complete, "tier": "L4" if fee_complete else "L3.5",
    }


def test_m05_lixinger_complete_fees_survive_eastmoney_failure(monkeypatch):
    import screen
    from index_universe import IndexInfo
    monkeypatch.delenv("IIA_ETF_MODE", raising=False)
    monkeypatch.setattr(screen, "RUN_END", dt.date(2026, 12, 15))
    monkeypatch.setattr(screen.etf_data, "fetch",
                        lambda *a, **k: _etf_fetch_result(
                            fee_complete=True, manage=0.005, custody=0.001))
    # 东财抓取只返回规模（fee_complete 缺失），甚至带着“分项未解析”的汇总 fee。
    monkeypatch.setattr(screen, "_fetch_fund_info",
                        lambda code, as_of=None: {"size": 3.0, "date": "2026-12-15",
                                                  "fee": 0.9, "fee_complete": False})
    info = IndexInfo(area="cn", code="000300", name="沪深300")
    ej = screen._etf_judge(info, _TrackDS())
    assert ej["status"] == "pass", ej
    etf = ej["etf"]
    assert etf["fee_complete"] is True
    assert etf["manage_fee"] == 0.005 and etf["custody_fee"] == 0.001
    assert etf.get("fee") is None  # 不采用东财“分项未解析”的汇总
    assert etf["tier"] == "L4"
    # screen_one 的管托兜底可达：0.005+0.001 = 0.6%。
    fee_pct = screen._etf_fee_pct(etf)
    assert fee_pct == pytest.approx(0.6)
    assert etf["fee"] == pytest.approx(0.6)
    assert "理杏仁" in etf["fee_source"]


def test_m05_both_fee_sources_missing_stays_incomplete(monkeypatch):
    import screen
    from index_universe import IndexInfo
    monkeypatch.delenv("IIA_ETF_MODE", raising=False)
    monkeypatch.setattr(screen, "RUN_END", dt.date(2026, 12, 15))
    monkeypatch.setattr(screen.etf_data, "fetch",
                        lambda *a, **k: _etf_fetch_result(fee_complete=False))
    # 兼容旧签名（只接收 code）的测试桩/调用方。
    monkeypatch.setattr(screen, "_fetch_fund_info",
                        lambda code: {"size": 3.0, "date": "2026-12-15"})
    info = IndexInfo(area="cn", code="000300", name="沪深300")
    ej = screen._etf_judge(info, _TrackDS())
    assert ej["status"] == "unjudged"
    assert ej["reason"] == "etf_data_incomplete"
    etf = ej["etf"]
    assert etf["fee_complete"] is False
    assert etf.get("fee") is None
    assert etf["tier"] == "L3.5"
    assert screen._etf_fee_pct(etf) is None


def test_m05_both_complete_prefers_eastmoney_full_fee_parts(monkeypatch):
    """两边完整时优先东财最全分项求和（含销售服务费/其他费用），不被0.60%管托低估。"""
    import screen
    from index_universe import IndexInfo
    monkeypatch.delenv("IIA_ETF_MODE", raising=False)
    today = dt.date.today()
    monkeypatch.setattr(screen, "RUN_END", today)
    monkeypatch.setattr(screen.etf_data, "fetch",
                        lambda *a, **k: _etf_fetch_result(
                            fee_complete=True, manage=0.005, custody=0.001))
    parts = {"管理费率": 0.5, "托管费率": 0.1, "销售服务费率": 0.2, "其他费用": 0.05}
    got = {"size": 3.0, "date": today.isoformat(), "fee": 0.85,
           "fee_parts": parts, "fee_complete": True, "fee_source": "基金概况页实际分项"}
    monkeypatch.setattr(screen, "_fetch_fund_info", lambda code, as_of=None: got)
    info = IndexInfo(area="cn", code="000300", name="沪深300")
    ej = screen._etf_judge(info, _TrackDS())
    assert ej["status"] == "pass", ej
    etf = ej["etf"]
    assert etf["fee_complete"] is True
    assert etf["fee"] == pytest.approx(0.85)
    assert etf["fee_parts"]["销售服务费率"] == pytest.approx(0.2)
    assert etf["fee_parts"]["其他费用"] == pytest.approx(0.05)
    assert etf["fee_source"] == "基金概况页实际分项"
    assert etf["fee_date"] and str(etf["fee_date"])[:10] <= today.isoformat()
    assert etf["tier"] == "L4"
    assert screen._etf_fee_pct(etf) == pytest.approx(0.85)
    assert etf["fee"] == pytest.approx(0.85)
    assert etf["fee"] != pytest.approx(0.6)

    # 东财只给完整 fee（无分项）时同样优先采用完整汇总，而不是管理+托管兜底。
    monkeypatch.setattr(screen, "_fetch_fund_info",
                        lambda code, as_of=None: {
                            "size": 3.0, "date": today.isoformat(), "fee": 0.88,
                            "fee_complete": True, "fee_source": "基金接口汇总"})
    ej2 = screen._etf_judge(info, _TrackDS())
    etf2 = ej2["etf"]
    assert ej2["status"] == "pass"
    assert etf2["fee"] == pytest.approx(0.88)
    assert etf2["fee_source"] == "基金接口汇总"
    assert screen._etf_fee_pct(etf2) == pytest.approx(0.88)


def test_m05_historical_manage_custody_fallback_marks_missing_components():
    import screen
    etf = {"fee_complete": True, "fee": None, "manage_fee": 0.005,
           "custody_fee": 0.001, "fee_date": "2026-10-30"}
    fee = screen._etf_fee_pct(etf)
    assert fee == pytest.approx(0.6)
    assert "理杏仁" in etf["fee_source"]
    assert "销售服务费" in etf["fee_missing_components"]
    assert "未取得" in etf["fee_note"]
