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


@pytest.fixture(autouse=True)
def _isolate_module_globals():
    """隔离模块级可变状态（探测未确认集合/目标表/份额与日历内存缓存），避免跨文件污染。"""
    import snapshot
    import screen
    import etf_data
    saved_unconf = set(snapshot.LAST_PROBE_UNCONFIRMED)
    snapshot.LAST_PROBE_UNCONFIRMED.clear()
    try:
        yield
    finally:
        snapshot.LAST_PROBE_UNCONFIRMED.clear()
        snapshot.LAST_PROBE_UNCONFIRMED.update(saved_unconf)
        etf_data._SHARES_MAP_CACHE.clear()
        etf_data.clear_market_calendar_cache()
        screen.AREA_TARGETS.clear()
        screen.DIRECT_TARGET_UNCONFIRMED.clear()


# ====================================================================== R-04


def _etf_dec(**kw):
    """v399：_decide_etf 只对明确新鲜且日期字段齐全的候选做定性。"""
    d = {"data_fresh": True, "trade_date": "2026-12-15",
         "shares_date": "2026-12-15", "nav_date": "2026-12-15"}
    d.update(kw)
    return d


@pytest.mark.parametrize("tier", ["L4-unverified", "L0", "L3.5",
                                  "L5-future", "", None])
def test_r04_non_l4_never_passes_via_size_fallback(tier):
    """单只非 L4 / 未知 tier，即使规模 10 亿也不得走“规模>2亿”兜底 pass。"""
    import screen
    r = screen._decide_etf([_etf_dec(code="x", size=10.0, tier=tier)])
    assert r["status"] != "pass"
    assert r["status"] == "unjudged"
    assert r["reason"] == "etf_data_incomplete"
    assert r["etf"]["code"] == "x"


def test_r04_only_max_size_l4_passes_and_large_non_l4_blocks():
    import screen
    ok = screen._decide_etf([_etf_dec(code="x", size=3.0, tier="L4")])
    assert ok["status"] == "pass" and ok["etf"]["code"] == "x"

    # v420：在已核实合格候选中选最大；更大候选资料不全只影响是否标记为绝对最大。
    mixed = screen._decide_etf([
        _etf_dec(code="big", size=50.0, tier="L4-unverified"),
        _etf_dec(code="small", size=3.0, tier="L4")])
    assert mixed["status"] == "pass" and mixed["etf"]["code"] == "small"
    assert mixed["size_max_proven"] is False and mixed["size_max_label"]

    # 全部都是非 L4 且规模很大 -> 未判定，不得 pass。
    none_l4 = screen._decide_etf([
        _etf_dec(code="a", size=50.0, tier="L4-unverified"),
        _etf_dec(code="b", size=30.0, tier="L3.5")])
    assert none_l4["status"] == "unjudged"
    assert none_l4["reason"] == "etf_data_incomplete"
    assert none_l4["etf"]["code"] == "a"

    # L4 但规模不足（手写矛盾记录）不得 pass。
    short = screen._decide_etf([_etf_dec(code="s", size=1.5, tier="L4")])
    assert short["status"] == "reject" and short["reason"] == "size_below_2yi"


def test_r04_explicit_reject_tiers_still_reject():
    import screen
    assert screen._decide_etf([_etf_dec(code="x", size=10.0, tier="L2")])["reason"] == "etf_premium_over_5"
    assert screen._decide_etf([_etf_dec(code="x", size=10.0, tier="L3")])["reason"] == "size_below_2yi"
    assert screen._decide_etf([_etf_dec(code="x", size=10.0, tier="L1")])["reason"] == "etf_not_tradable"


def test_v399_decide_only_max_size_candidate_determines():
    """v399：只取官方份额×官方净值估算规模最大的一只，较小候选完全不参与。"""
    import screen
    # 最大者新鲜 L4 → pass；较小候选 L3/缺日期/旧价格均不得阻断或改选。
    big_pass = screen._decide_etf([
        _etf_dec(code="510300", size=10.0, tier="L4"),
        _etf_dec(code="159915", size=3.0, tier="L3"),
        {"code": "512000", "size": 2.0},
        _etf_dec(code="512880", size=1.0, tier="L4", data_fresh=False,
                 fresh_reason="旧价格", trade_date="2026-12-10"),
    ])
    assert big_pass["status"] == "pass" and big_pass["etf"]["code"] == "510300"
    # 未知候选不阻断已核实合格候选；无法证明绝对最大时仍 pass 但必须标记。
    unknown = screen._decide_etf([
        _etf_dec(code="510300", size=10.0, tier="L4"),
        {"code": "999999", "size": None, "tier": "L0"}])
    assert unknown["status"] == "pass" and unknown["etf"]["code"] == "510300"
    assert unknown["size_max_proven"] is False and "未证实" in unknown["size_max_label"]
    # 最大者 L3（规模足够但被归 L3）→ 按最大者否决，不得改选较小 L4。
    big_l3 = screen._decide_etf([
        _etf_dec(code="510300", size=10.0, tier="L3"),
        _etf_dec(code="159915", size=1.5, tier="L4")])
    assert big_l3["status"] == "reject" and big_l3["reason"] == "size_below_2yi"
    assert big_l3["etf"]["code"] == "510300"
    # 最大候选价格旧、规模也小 → unjudged，绝不按规模否决，也不改判较小 L4。
    stale_big = screen._decide_etf([
        _etf_dec(code="510300", size=1.5, tier="L4", data_fresh=False,
                 fresh_reason="ETF数据不完整或日期不符：trade_date=2026-12-10",
                 trade_date="2026-12-10"),
        _etf_dec(code="159915", size=1.0, tier="L4")])
    assert stale_big["status"] == "unjudged" and stale_big["reason"] == "etf_price_stale"
    assert stale_big["etf"]["code"] == "510300"
    # 已核实合格候选里选规模最大（不合格候选即使同规模也不参与）。
    tie = screen._decide_etf([
        _etf_dec(code="510300", size=5.0, tier="L4"),
        _etf_dec(code="159915", size=5.0, tier="L3")])
    assert tie["etf"]["code"] == "510300"
    assert tie["status"] == "pass"
    # 最大候选 L4 滞后官方净值（12-15 vs 目标 12-16）仍 pass。
    lag_pass = screen._decide_etf([
        _etf_dec(code="513100", size=8.0, tier="L4", nav_date="2026-12-15",
                 premium_basis="official_nav_lagged", nav_date_relation="lagged"),
        _etf_dec(code="159941", size=2.0, tier="L1")])
    assert lag_pass["status"] == "pass" and lag_pass["etf"]["code"] == "513100"
    # 最大候选（新鲜）规模 <= 2 亿 → reject，即使 tier 自称 L4。
    below = screen._decide_etf([
        _etf_dec(code="510300", size=2.0, tier="L4"),
        _etf_dec(code="159915", size=0.2, tier="L3")])
    assert below["status"] == "reject" and below["reason"] == "size_below_2yi"
    assert below["etf"]["code"] == "510300"
    # 一只明确不合格、另一只资料不全（旧价格）：没有合格候选但仍有未核实候选 → 资料不全/未判定。
    case = screen._decide_etf([
        _etf_dec(code="512880", size=0.35, tier="L3"),
        _etf_dec(code="159995", size=0.2, tier="L4", data_fresh=False,
                 fresh_reason="旧价格", trade_date="2026-12-10")])
    assert case["status"] == "unjudged"
    # 无任何已知规模 → unjudged size_fetch_failed。
    none_known = screen._decide_etf([{"code": "510300", "size": None},
                                     {"code": "159915", "size": None}])
    assert none_known["status"] == "unjudged"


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


def _share_record(date, shares, *, source="SSE"):
    """官方日度总份额记录：shares 为份（raw_value 为万份）。"""
    return {"shares": float(shares), "shares_date": date, "shares_source": source,
            "raw_value": float(shares) / 10000.0, "raw_unit": "万份"}


def _setup_etf_env(monkeypatch, tmp, today, *, post_rows, shares=None, lsjz_rows=None):
    """离线桩：官方份额映射 + 理杏仁 fees/candlestick/net-value + 东财 lsjz。

    v399：不再有 mode / IOPV / 实时价 / 腾讯快照；理杏仁日线缺失时才会走
    腾讯历史日线，本文件的取数用例都提供理杏仁日线，触发腾讯回退即失败。
    """
    import etf_data
    monkeypatch.setattr(etf_data, "CACHE", tmp / "etf_metrics")
    monkeypatch.setattr(etf_data, "_SHARES_MAP_CACHE", {})
    calls = []

    def fake_post(path, payload):
        calls.append((path, dict(payload)))
        if path == "/cn/fund/fees":
            return post_rows["fees"]
        if path == "/cn/fund/candlestick":
            return post_rows["bars"]
        if path == "/cn/fund/net-value":
            return post_rows["navs"]
        raise AssertionError("unexpected path: " + path)

    monkeypatch.setattr(etf_data, "_post", fake_post)
    share_map = shares or {}
    # v457：旧用例只测理杏仁/腾讯路径，显式关闭新增交易所官方 EOD 实时请求。
    monkeypatch.setattr(etf_data, "_exchange_eod_daily", lambda *a, **k: {})
    monkeypatch.setattr(
        etf_data, "_official_shares_map",
        lambda target: {k: dict(v) for k, v in share_map.items()})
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
    # 固定为 as_of 当日（并由下方 pinned 日历视为交易日），不依赖 as_of 是星期几；
    # 否则 as_of=today-45 在周一会落到周日、bar_day 落到周六，被新鲜度逻辑正确判落后。
    bar_day = as_of
    future_day = today
    _pin_trading_days(monkeypatch, {"cn": [bar_day, future_day]})
    shares = 1.5e8
    post_rows = {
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
    ], shares={"510300": _share_record(bar_day.isoformat(), shares)})
    out = etf_data.fetch("510300", force=True, as_of=as_of.isoformat())
    # 所有日期 <= as_of：绝不返回未来 trade_date/nav/fee/shares。
    assert out["trade_date"] == bar_day.isoformat()
    assert out["nav_date"] == bar_day.isoformat()
    assert out["fee_date"] == bar_day.isoformat()
    assert out["shares_date"] == bar_day.isoformat()
    assert out["close"] == 2.0 and out["nav"] == 2.0
    assert out["size_yi"] == pytest.approx(shares * 2.0 / 1e8)
    assert out["premium_basis"] == "official_nav_same_day"
    assert abs(out["premium_pct"]) < 1e-9
    assert out["data_fresh"] is True and out["tier"] == "L4"
    assert out["manage_fee"] == 0.005 and out["custody_fee"] == 0.001
    for k in ("trade_date", "nav_date", "fee_date", "shares_date"):
        assert str(out.get(k) or "")[:10] <= as_of.isoformat(), k
    for k in ("size_date", "premium_date", "mode"):
        assert k not in out
    # 请求窗口的 endDate 也按 as_of 截断，而不是 today。
    for path, payload in calls:
        if path in ("/cn/fund/fees", "/cn/fund/candlestick", "/cn/fund/net-value"):
            assert payload["endDate"] <= as_of.isoformat(), (path, payload)
    # 缓存键绑定 as_of（不含旧 mode），不污染其它日期。
    assert (tmp / "etf_metrics" / f"510300_{as_of.isoformat()}.json").is_file()


def test_r05_same_day_close_uses_official_nav_no_iopv(monkeypatch, tmp):
    """v399：只有目标日已完成收盘价与官方净值；没有 mode / IOPV / 实时价。"""
    import etf_data
    today = dt.date.today()
    day = today.isoformat()
    _pin_trading_days(monkeypatch, {"cn": [today]})
    shares = 1.5e8
    post_rows = {
        "fees": [{"date": day, "m_f_r": 0.005, "c_f_r": 0.001}],
        "bars": [{"date": day, "close": 2.1, "volume": 10000, "amount": 21000}],
        "navs": [{"date": day, "netValue": 2.1}],
    }
    calls = _setup_etf_env(
        monkeypatch, tmp, today, post_rows=post_rows,
        shares={"510300": _share_record(day, shares)},
        lsjz_rows=[{"FSRQ": day, "DWJZ": "2.1"}])
    out = etf_data.fetch("510300", force=True, as_of=day)
    assert out["premium_basis"] == "official_nav_same_day"
    assert out["premium_reason"] == "official_nav"
    assert out["nav_date_relation"] == "same_day"
    assert out["nav_is_target_day"] is True
    assert abs(out["premium_pct"]) < 1e-9
    assert out["data_fresh"] is True and out["tier"] == "L4"
    assert out["size_yi"] == pytest.approx(shares * 2.1 / 1e8)
    for k in ("live_premium_pct", "live_price", "live_iopv", "live_size_yi",
              "live_asof", "iopv", "premium_date", "size_date", "mode"):
        assert k not in out, k
    # 只推理杏仁 fees/candlestick/net-value，绝不请求旧实时/份额快照端点。
    assert [p for p, _ in calls] == ["/cn/fund/fees", "/cn/fund/candlestick",
                                     "/cn/fund/net-value"]
    assert not hasattr(etf_data, "_tencent_live")
    with pytest.raises(TypeError):
        etf_data.fetch("510300", force=True, mode="intraday", as_of=day)


def test_r05_tier_only_official_nav_basis_is_l4():
    import etf_data
    base = {"trade_date": "2026-12-07", "volume": 1, "amount": 1,
            "premium_pct": 1.0, "size_yi": 3, "fee_complete": True}
    assert etf_data.tier({**base, "premium_basis": "official_nav_same_day"}) == "L4"
    assert etf_data.tier({**base, "premium_basis": "official_nav_lagged"}) == "L4"
    for old in ("last_same_day_nav", "cross_day_proxy", "iopv_live", "same_day_nav"):
        assert etf_data.tier({**base, "premium_basis": old}) == "L4-unverified", old
    assert etf_data.tier(dict(base)) == "L4-unverified"


def test_r05_lagged_official_nav_is_l4_and_pass(monkeypatch, tmp):
    """目标日 12-16 收盘 + 12-15 官方净值（QDII 滞后）→ L4 且可判定 pass。"""
    import etf_data
    import screen
    target = dt.date(2026, 12, 16)
    nav_day = dt.date(2026, 12, 15)
    _pin_trading_days(monkeypatch, {"cn": _weekdays(dt.date(2026, 12, 1), target)})
    shares = 1.5e8
    post_rows = {
        "fees": [{"date": target.isoformat(), "m_f_r": 0.005, "c_f_r": 0.001}],
        "bars": [{"date": target.isoformat(), "close": 2.05, "volume": 1000, "amount": 2050}],
        "navs": [{"date": nav_day.isoformat(), "netValue": 2.0}],
    }
    _setup_etf_env(
        monkeypatch, tmp, dt.date.today(), post_rows=post_rows,
        shares={"510300": _share_record(target.isoformat(), shares)},
        lsjz_rows=[{"FSRQ": nav_day.isoformat(), "DWJZ": "2.0"}])
    out = etf_data.fetch("510300", force=True, as_of=target.isoformat())
    assert out["trade_date"] == target.isoformat()
    assert out["nav_date"] == nav_day.isoformat()
    assert out["premium_basis"] == "official_nav_lagged"
    assert out["nav_date_relation"] == "lagged"
    assert out["data_fresh"] is True
    assert out["tier"] == "L4"
    dec = screen._decide_etf([{
        "code": "510300", "size": out["size_yi"], "tier": out["tier"],
        "data_fresh": out["data_fresh"],
        "fresh_reason": out.get("fresh_reason", ""),
        "trade_date": out["trade_date"], "nav_date": out["nav_date"],
        "shares_date": out["shares_date"]}])
    assert dec["status"] == "pass" and dec["etf"]["code"] == "510300"


def test_r05_no_removed_etf_size_refresh_paths():
    """v399：旧“收尾刷新实时规模/腾讯快照”路径与函数必须彻底不存在。"""
    import inspect
    import etf_data
    import screen
    for name in ("_refresh_etf_sizes", "_latest_etf_sizes", "_latest_etf_size",
                 "_persist_refreshed_rows"):
        assert not hasattr(screen, name), name
    for name in ("_tencent_live", "_tencent_snapshot"):
        assert not hasattr(etf_data, name), name
    src = inspect.getsource(screen)
    for old in ("_refresh_etf_sizes", "_latest_etf_sizes", "_latest_etf_size",
                "size_stale", "size_refresh", "etf_size_below"):
        assert old not in src, old
    # fetch 不再接受 mode。
    assert "mode" not in inspect.signature(etf_data.fetch).parameters


def test_r05_full_main_historical_as_of_keeps_selected(monkeypatch, tmp):
    """完整 screen.main 后 selected 仍 selected；官方份额日期/规模不被任何实时刷新改写。"""
    import screen
    import index_universe as iu
    import data_source
    as_of = dt.date(2026, 12, 8)
    _pin_trading_days(monkeypatch, {"cn": _weekdays(dt.date(2026, 11, 2), dt.date(2026, 12, 16))})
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
    monkeypatch.setattr(data_source, "DataSource", lambda *a, **k: SimpleNamespace())
    # v399：旧实时规模刷新函数已删除；收尾绝不能再拉取任何实时/腾讯价格。
    for name in ("_refresh_etf_sizes", "_latest_etf_sizes", "_latest_etf_size",
                 "_persist_refreshed_rows"):
        assert not hasattr(screen, name), name
    monkeypatch.setattr(screen.etf_data, "fetch",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("报告收尾不得再拉取实时/腾讯价格刷新规模")))
    official_etf = {
        "code": "510300", "name": "沪深300ETF", "size": 3.0, "size_yi": 3.0,
        "shares": 1.5e8, "shares_date": "2026-12-07", "shares_source": "SSE",
        "trade_date": as_of.isoformat(), "close": 2.05, "volume": 10000,
        "amount": 20500.0, "nav": 2.0, "nav_date": "2026-12-07",
        "nav_date_relation": "lagged", "nav_is_target_day": False,
        "premium_pct": 2.5, "premium_basis": "official_nav_lagged",
        "premium_reason": "official_nav", "tier": "L4", "fee_complete": True,
        "manage_fee": 0.005, "custody_fee": 0.001,
        "expected_trade_date": as_of.isoformat(), "data_fresh": True,
    }

    def fake_screen_one(info, ds):
        if info.code != "000300":
            return screen.Row(area=info.area, code=info.code, name=info.name,
                              status="rejected", fail_reason="stub")
        return screen.Row(area="cn", code="000300", name="沪深300", status="selected",
                          data_end=as_of.isoformat(), low_metrics=["PE"], a_speed=0.0,
                          etf=dict(official_etf))

    monkeypatch.setattr(screen, "screen_one", fake_screen_one)
    out = tmp / "out_hist_main"
    rc = screen.main(["--screen-only", "--codes", "000300", "--out", str(out)])
    assert rc == 0, rc
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    row = data["rows"][0]
    assert row["status"] == "selected"
    etf = row["etf"]
    # 官方份额日期/规模保留，未被 12-17（运行日）或任何实时价覆盖。
    assert etf["size"] == 3.0 and etf["size_yi"] == 3.0
    assert etf["shares_date"] == "2026-12-07"
    assert etf["nav_date"] == "2026-12-07" and etf["trade_date"] == as_of.isoformat()
    for k in ("size_refresh", "size_stale", "date"):
        assert k not in etf, k
    assert data["counts"]["selected"] == 1 and data["counts"]["unjudged"] == 0
    csv_text = (out / "selected.csv").read_text(encoding="utf-8-sig")
    assert "最新正式份额日期" in csv_text and "2026-12-07" in csv_text


def test_v399_outputs_label_official_dates_and_not_old_formula(monkeypatch, tmp):
    """selected.csv / report.md / HTML 都标注最新正式份额、最新官方净值、最新收盘价日期。"""
    import screen
    _pin_trading_days(monkeypatch, {"cn": _weekdays(dt.date(2026, 11, 2), dt.date(2026, 12, 18))})
    monkeypatch.setattr(screen, "RUN_END", None)
    monkeypatch.setattr(screen, "AREA_TARGETS", {})
    monkeypatch.setenv("IIA_DATA_END_CN", "2026-12-16")
    labels = ("最新正式份额日期", "最新官方净值日期", "最新收盘价日期")
    row = screen.Row(
        area="cn", code="000300", name="沪深300", status="selected",
        data_end="2026-12-16", low_metrics=["PE"],
        etf={"code": "510300", "name": "沪深300ETF", "size": 3.0, "size_yi": 3.0,
             "shares": 1.5e8, "shares_date": "2026-12-15", "shares_source": "SSE",
             "nav": 2.0, "nav_date": "2026-12-15", "nav_date_relation": "lagged",
             "nav_lag_days": 1, "nav_is_target_day": False,
             "trade_date": "2026-12-16", "close": 2.05, "volume": 10000,
             "premium_pct": 2.5, "premium_basis": "official_nav_lagged",
             "premium_reason": "official_nav",
             "expected_trade_date": "2026-12-16", "data_fresh": True,
             "tier": "L4", "fee_complete": True,
             "manage_fee": 0.005, "custody_fee": 0.001})
    out = tmp / "out_labels"
    counts = screen.write_outputs([row], out)
    assert counts["selected"] == 1 and counts["unjudged"] == 0
    csv_text = (out / "selected.csv").read_text(encoding="utf-8-sig")
    header = csv_text.splitlines()[0]
    for label in labels:
        assert label in header, label
    assert "2026-12-15" in csv_text and "2026-12-16" in csv_text
    md = (out / "report.md").read_text(encoding="utf-8")
    html = screen._report_path(out).read_text(encoding="utf-8")
    for label in labels:
        assert label in md, ("md", label)
        assert label in html, ("html", label)
    # 说明/公式旁注不再进入用户可见HTML/MD（字段标签与官方日期仍保留）。
    new_formula = "最新正式披露总份额×最新已公布官方单位净值"
    assert "基金净资产规模（估算）" not in md and new_formula not in md
    assert "基金净资产规模（估算）" not in html and new_formula not in html
    for name, text in (("selected.csv", csv_text), ("report.md", md), ("html", html)):
        assert "份额×收盘价" not in text, name
        assert "IOPV" not in text, name
    # results.json / HTML 不含旧实时/IOPV 字段；官方日期与规模原样保留。
    res = json.loads((out / "results.json").read_text(encoding="utf-8"))
    etf = res["rows"][0]["etf"]
    for k in ("live_price", "live_iopv", "live_premium_pct", "live_size_yi",
              "live_asof", "iopv", "premium_date", "size_date"):
        assert k not in etf, k
    assert res["rows"][0]["status"] == "selected"
    assert etf["shares_date"] == "2026-12-15" and etf["nav_date"] == "2026-12-15"
    assert etf["trade_date"] == "2026-12-16" and etf["size"] == 3.0
    for k in ("live_iopv", "live_price"):
        assert k not in html, k


def test_r05_fetch_fund_info_ignores_future_quote_and_undated_fee_for_historical(monkeypatch):
    import screen
    monkeypatch.setattr(screen, "_read_etf_cache",
                        lambda code: (_ for _ in ()).throw(
                            AssertionError("历史 as_of 不得读取当前无日期费率的 ETF 信息缓存")))
    monkeypatch.setattr(screen, "_http_text",
                        lambda url: (_ for _ in ()).throw(
                            AssertionError("历史 as_of 不得抓当前费率页面")))
    monkeypatch.setattr(screen, "_current_market_target",
                        lambda area: dt.date(2027, 1, 5))
    monkeypatch.setattr(screen.etf_data, "fetch",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("_fetch_fund_info 不得再抓规模/价格")))
    rec = screen._fetch_fund_info("510300", as_of="2026-11-01")
    assert rec.get("size") is None
    assert not rec.get("fee_complete")
    assert rec.get("fee") is None
    assert rec.get("source") == "historical-unavailable"


def test_r05_historical_as_of_cached_complete_fee_cannot_make_l4(monkeypatch):
    """复现：缓存当前 fee=0.9 完整 + 理杏仁 as_of 费用不完整 → 不得 pass/L4/0.9。"""
    import screen
    from index_universe import IndexInfo
    monkeypatch.setattr(screen, "RUN_END", dt.date(2026, 11, 1))
    monkeypatch.setattr(screen, "_read_etf_cache",
                        lambda code: (_ for _ in ()).throw(
                            AssertionError("历史 as_of 不得读取当前无日期费率的 ETF 信息缓存")))
    monkeypatch.setattr(screen, "_current_market_target",
                        lambda area: dt.date(2026, 12, 16))
    monkeypatch.setattr(screen.etf_data, "fetch", lambda *a, **k: {
        "shares": 1.5e8, "shares_date": "2026-10-30",
        "size_yi": 3.0,
        "size_source": "沪深交易所正式日度份额×最新官方单位净值（估算）",
        "size_label": "基金净资产规模（估算）",
        "trade_date": "2026-10-30", "volume": 10000, "amount": 21000.0,
        "close": 2.1, "nav": 2.0, "nav_date": "2026-10-30",
        "premium_pct": 0.0, "premium_basis": "official_nav_same_day",
        "premium_reason": "official_nav", "nav_date_relation": "same_day",
        "nav_lag_days": 0, "nav_is_target_day": True,
        "manage_fee": None, "custody_fee": None, "sales_fee": None, "fee_date": "",
        "fee_complete": False, "tier": "L3.5",
        "expected_trade_date": "2026-10-30", "data_fresh": True,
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


def _fresh_selected_row(target, *, etf=None):
    """新口径下足以被 resume 复用的 selected 行（价格/份额/净值日期齐全）。"""
    d = target.isoformat()
    etf_rec = {"code": "510300", "size": 3.0, "size_yi": 3.0,
               "trade_date": d, "shares_date": d, "nav_date": d,
               "expected_trade_date": d, "data_fresh": True, "tier": "L4",
               "premium_basis": "official_nav_same_day", "fee_complete": True}
    if etf:
        etf_rec.update(etf)
    return {"status": "selected", "data_end": d, "etf": etf_rec}


def test_row_cache_fresh_requires_official_dates():
    """v399 selected 缓存必须 data_fresh、无 fresh_reason 且价格/份额/净值日期齐全。"""
    import screen
    from index_universe import IndexInfo
    target = dt.date(2026, 12, 16)
    info = IndexInfo(area="cn", code="000300", name="沪深300")
    assert screen._row_cache_fresh(info, _fresh_selected_row(target), target) is True
    # 最新正式份额/最新官方净值允许早于目标日（但须保留真实日期）。
    assert screen._row_cache_fresh(
        info, _fresh_selected_row(target, etf={"shares_date": "2026-12-15",
                                               "nav_date": "2026-12-15"}), target) is True
    for key, value in (
            ("shares_date", ""), ("shares_date", "2026-12-17"),
            ("nav_date", ""), ("nav_date", "2026-12-17"),
            ("trade_date", "2026-12-15"),
            ("expected_trade_date", "2026-12-15"),
            ("data_fresh", False), ("fresh_reason", "ETF数据不完整或日期不符")):
        assert screen._row_cache_fresh(
            info, _fresh_selected_row(target, etf={key: value}), target) is False, (key, value)
    # 缺 etf / 日期整体落后的 selected 行不复用。
    assert screen._row_cache_fresh(info, {"status": "selected", "data_end": target.isoformat()}, target) is False
    stale_row = _fresh_selected_row(target)
    stale_row["data_end"] = "2026-12-15"
    assert screen._row_cache_fresh(info, stale_row, target) is False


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

    # 非降级但末日落后于指定历史交易日：旧快照不得当当日。
    row = screen.screen_one(info, DS(_daily_ending(dt.date(2026, 12, 1)), degraded=False))
    assert row.status == "unjudged" and "未更新至指定历史交易日" in row.fail_reason
    assert row.data_end == "2026-12-01"
    assert not row.current_pcts

    # 未来日频（晚于指定历史交易日）：同样拒绝。
    row = screen.screen_one(info, DS(_daily_ending(dt.date(2026, 12, 20)), degraded=False))
    assert row.status == "unjudged" and "晚于指定历史交易日" in row.fail_reason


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
    assert counts["conservative_data_end_by_area"]["cn"] == "2026-12-01"  # 最小截止日，不被 12-15 遮盖
    assert counts["raw_data_end_by_area"]["cn"] == "2026-12-15"
    for removed in ("latest_data_date_by_area", "data_end_by_area", "data_end_max_by_area"):
        assert removed not in counts
    lag = counts["data_lag_rows"]
    assert len(lag) == 1 and lag[0]["code"] == "111111" and lag[0]["target"] == "2026-12-15"
    data = json.loads((tmp / "out" / "results.json").read_text(encoding="utf-8"))
    assert any(r["code"] == "111111" and r["status"] == "unjudged" for r in data["rows"])
    assert "最新数据日期落后" in (tmp / "out" / "report.md").read_text(encoding="utf-8")


# ====================================================================== R-07


def _write_screen_run(scr_dir: pathlib.Path, bid: str, iso: str):
    scr_dir.mkdir(parents=True, exist_ok=True)
    counts = {"total": 1, "selected": 1, "rejected": 0, "unjudged": 0,
              "size_unknown": 0, "judged": 1, "data_cutoff": iso,
              "conservative_data_end_by_area": {"cn": iso}, "counts_by_area": {"cn": 1}}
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


def test_r07_parallel_rc3_with_unjudged_fresh_reports_writes_and_propagates(monkeypatch, tmp):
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
    out = tmp / "out-par-fresh"
    rc = atlas.main(["选指", "--out", str(out), "--refresh"])
    assert rc == 3
    combined = out / f"估值分布与选指报告_{iso}.html"
    # v471：有资料不全仍照常写合并页；资料不全单列，不按比例拒发。
    assert combined.exists()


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
    # 干净 CI 没有真实 token；明确给假 token，确保走已打桩的传输层而不是在
    # config.read_token() 里提前抛 TokenMissing（否则会误判为 missing/partial）。
    monkeypatch.setattr(iu.config, "read_token", lambda: "fake-token")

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
    # 1) M-06：旧 90% 边界 468/33/1 现在也不得通过（必须达到已知完整基线 520/36/1）。
    cn468 = _fake_universe_rows_indexinfo("cn", 468)
    hk33 = _fake_universe_rows_indexinfo("hk", 33)
    us = _fake_universe_rows_indexinfo("us", 1)
    u = iu.Universe(cn468 + hk33 + us, "live",
                    area_status={"cn": "live", "hk": "live", "us": "live"})
    probs = iu.validate_full_universe(u)
    assert any("低于完整覆盖基线" in p and "市场 cn" in p for p in probs), probs
    assert any("低于完整覆盖基线" in p and "市场 hk" in p for p in probs), probs

    # 2) 三市场接口都“成功”但清单截断：fetch 必须标 partial/short，不得标 live，
    #    且不得用截断结果覆盖已缓存的完整清单。
    monkeypatch.setattr(iu, "CACHE_DIR", tmp / "universe")
    monkeypatch.setattr(iu.config, "read_token", lambda: "fake-token")
    (tmp / "universe").mkdir(parents=True, exist_ok=True)
    full = {}
    for area, n in (("cn", 520), ("hk", 36), ("us", 1)):
        full[area] = _fake_universe_rows(area, n)
        (tmp / "universe" / f"{area}.json").write_text(json.dumps({
            "fetched_at": dt.date.today().isoformat(), "data": full[area]}), encoding="utf-8")

    def fake_req(url, payload):
        if url.endswith("cn/index"):
            return {"data": _fake_universe_rows("cn", 468)}
        if url.endswith("hk/index"):
            return {"data": _fake_universe_rows("hk", 33)}
        return {"data": _fake_universe_rows("us", 1)}

    monkeypatch.setattr(ds, "_request_with_retry", fake_req)
    items, source, status, _errors = iu.fetch_universe_detailed(force=True)
    assert source == "partial" and source != "live"
    assert status["cn"] == "short" and status["hk"] == "short"
    u_live = iu.Universe(items, source, area_status=status)
    probs_live = iu.validate_full_universe(u_live)
    assert any("低于完整覆盖基线" in p and "市场 cn" in p for p in probs_live), probs_live
    assert len(json.loads((tmp / "universe" / "cn.json").read_text(encoding="utf-8"))["data"]) == 520
    assert len(json.loads((tmp / "universe" / "hk.json").read_text(encoding="utf-8"))["data"]) == 36

    # 3) 520/32/1：hk 少 4 只也不得通过。
    u_hk = iu.Universe(_fake_universe_rows_indexinfo("cn", 520) +
                       _fake_universe_rows_indexinfo("hk", 32) + us, "live",
                       area_status={"cn": "live", "hk": "live", "us": "live"})
    probs_hk = iu.validate_full_universe(u_hk)
    assert any("低于完整覆盖基线" in p and "市场 hk" in p for p in probs_hk), probs_hk

    # 4) 数量够但同市场代码重复（重复项顶替了唯一项）→ 拒绝。
    cn_full = _fake_universe_rows_indexinfo("cn", 520)
    cn_full[-1] = iu.IndexInfo(area="cn", code=cn_full[0].code, name="重复代码")
    u_dup = iu.Universe(cn_full + _fake_universe_rows_indexinfo("hk", 36) +
                        _fake_universe_rows_indexinfo("us", 1), "live",
                        area_status={"cn": "live", "hk": "live", "us": "live"})
    probs_dup = iu.validate_full_universe(u_dup)
    assert any("重复代码" in p and "市场 cn" in p for p in probs_dup), probs_dup

    # 5) 正常全量 520/36/1 通过；合法增长到 521 也通过并更新完整基线。
    u_ok = iu.Universe(_fake_universe_rows_indexinfo("cn", 520) +
                       _fake_universe_rows_indexinfo("hk", 36) + us, "live",
                       area_status={"cn": "live", "hk": "live", "us": "live"})
    assert iu.validate_full_universe(u_ok) == []
    monkeypatch.setattr(ds, "_request_with_retry", lambda url, payload: {
        "data": (_fake_universe_rows("cn", 521) if url.endswith("cn/index")
                 else _fake_universe_rows("hk", 36) if url.endswith("hk/index")
                 else _fake_universe_rows("us", 1))})
    items_g, source_g, status_g, _e = iu.fetch_universe_detailed(force=True)
    assert source_g == "live" and len([it for it in items_g if it.area == "cn"]) == 521
    assert iu.validate_full_universe(
        iu.Universe(items_g, source_g, area_status=status_g)) == []
    # 基线已升到 521：下一次若退回 520 视为截断/不完整。
    u_back = iu.Universe(_fake_universe_rows_indexinfo("cn", 520) +
                         _fake_universe_rows_indexinfo("hk", 36) + us, "live",
                         area_status={"cn": "live", "hk": "live", "us": "live"})
    assert any("低于完整覆盖基线" in p and "市场 cn" in p
               for p in iu.validate_full_universe(u_back))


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
    import etf_data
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
    # 测试用“今天已完成”的假时钟；周末回退到最近工作日，避免跨午夜/周末运行失败。
    while today.weekday() >= 5:
        today -= dt.timedelta(days=1)
    clock = dt.datetime.combine(today, dt.time(16, 30))
    monkeypatch.setattr(etf_data, "_clock", lambda: clock)
    _pin_trading_days(monkeypatch, {"cn": _weekdays(today - dt.timedelta(days=40), today)})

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
    assert got["reason"] == "季度缺口待核查"
    assert "缺季度" in got["detail"]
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


def test_c5_verified_missing_quarter_uses_marked_actual_period_comparison():
    """缺季度只有经该指数定向理杏仁核查确认未披露，才按上一实际报告期比较并按规定标记。"""
    import screen
    from fs_gaps import GAP_MARKER
    fin = [
        SimpleNamespace(period=dt.date(2025, 12, 31), visible_from=dt.date(2026, 4, 25),
                        np_ttm=100.0, equity=200.0, revenue_ttm=300.0,
                        report_type="annual_report"),
        SimpleNamespace(period=dt.date(2026, 6, 30), visible_from=dt.date(2026, 8, 25),
                        np_ttm=120.0, equity=220.0, revenue_ttm=330.0,
                        report_type="interim_report"),
    ]
    seen = []
    def verify(periods):
        seen.append(list(periods))
        return {"verified": ["2026-03-31"], "unverified": [], "found": []}
    got = screen.c5_financial_growth(fin, ["PE", "PB", "PS"], as_of=dt.date(2026, 12, 17),
                                     verify_missing=verify)
    assert got["passed"] is True and got["status"] == "pass"
    assert seen == [["2026-03-31"]]
    assert got["periods"] == ["2025-12-31", "2026-06-30"]
    assert got["interval_quarters"] == 2 and got["missing_quarters"] == ["2026-03-31"]
    assert got["marker"] == GAP_MARKER
    assert got["detail"].startswith(GAP_MARKER)
    assert "2025-12-31" in got["detail"] and "2026-06-30" in got["detail"]
    assert "+20.00%" in got["detail"] and "净利润TTM" in got["detail"]
    assert "净资产：+10.00%" in got["detail"]
    assert "归母" not in got["detail"]
    assert "连涨" not in got["detail"]


def test_c5_unverified_or_fetched_missing_quarter_is_unjudged_not_marked():
    import screen
    fin = [
        SimpleNamespace(period=dt.date(2025, 12, 31), visible_from=dt.date(2026, 4, 25),
                        np_ttm=100.0, equity=200.0, revenue_ttm=300.0),
        SimpleNamespace(period=dt.date(2026, 6, 30), visible_from=dt.date(2026, 8, 25),
                        np_ttm=120.0, equity=220.0, revenue_ttm=330.0),
    ]
    # 没有核查/核查不通过：不能算跨期环比、不能标“未披露”。
    got = screen.c5_financial_growth(fin, ["PE"], as_of=dt.date(2026, 12, 17),
                                     verify_missing=lambda ps: {"verified": [], "unverified": [{"period": p} for p in ps]})
    assert got["status"] == "unjudged" and got["passed"] is False
    assert got["reason"] == "季度数据缺失未核实"
    assert got["marker"] == ""
    # 定向查到了记录（说明是取数缺口而非未披露）也不得冒充未披露。
    found = screen.c5_financial_growth(fin, ["PE"], as_of=dt.date(2026, 12, 17),
                                       verify_missing=lambda ps: {"verified": [], "found": [{"period": "2026-03-31"}]})
    assert found["status"] == "unjudged" and found["reason"] == "季度数据缺失未核实"


def test_c5_verified_gap_over_12_months_is_not_comparable():
    import screen
    fin = [
        SimpleNamespace(period=dt.date(2024, 6, 30), visible_from=dt.date(2024, 8, 25),
                        np_ttm=100.0, equity=200.0, revenue_ttm=300.0),
        SimpleNamespace(period=dt.date(2026, 6, 30), visible_from=dt.date(2026, 8, 25),
                        np_ttm=120.0, equity=220.0, revenue_ttm=330.0),
    ]
    called = []
    got = screen.c5_financial_growth(fin, ["PE"], as_of=dt.date(2026, 12, 17),
                                     verify_missing=lambda ps: called.append(ps) or {"verified": [d.isoformat() for d in ps]})
    assert got["status"] == "unjudged" and got["reason"] == "跨报告期超过12个月"
    assert called == []


def test_c5_unverified_gap_is_unjudged_not_quarterly_qoq():
    import screen
    fin = [
        _fin_pt(dt.date(2025, 3, 31), dt.date(2025, 4, 25), 100.0),
        _fin_pt(dt.date(2025, 6, 30), dt.date(2025, 8, 25), 110.0),
        _fin_pt(dt.date(2025, 12, 31), dt.date(2026, 4, 25), 120.0),
        _fin_pt(dt.date(2026, 6, 30), dt.date(2026, 8, 25), 130.0),
    ]
    got = screen.c5_financial_growth(fin, ["PE"], as_of=dt.date(2026, 12, 17))
    assert got["status"] == "unjudged"
    assert got["reason"] == "季度缺口待核查"
    assert got["marker"] == ""


def test_c5_missing_parent_equity_is_marked_without_comparison():
    import screen
    fin = [
        SimpleNamespace(period=dt.date(2025, 12, 31), visible_from=dt.date(2026, 4, 25),
                        np_ttm=100.0, equity=None, revenue_ttm=300.0),
        SimpleNamespace(period=dt.date(2026, 3, 31), visible_from=dt.date(2026, 4, 30),
                        np_ttm=90.0, equity=None, revenue_ttm=330.0),
    ]
    got = screen.c5_financial_growth(fin, ["PE", "PB"], as_of=dt.date(2026, 12, 17))
    assert got["status"] == "unjudged" and got["reason"] == "缺财报权益字段"
    assert got["parts"] == {"PB": "缺财报权益字段"}


# ====================================================================== M-05


class _TrackDS:
    def fetch_tracking_funds(self, code, area=None):
        return SimpleNamespace(ok=True, reason="", data=[
            {"stockCode": "510300", "exchange": "sh", "name": "沪深300ETF",
             "shortName": "300ETF"}])


def _etf_fetch_result(*, fee_complete, manage=None, custody=None, fee=None):
    return {
        "shares": 1.5e8, "shares_date": "2026-12-15", "shares_source": "SSE",
        "shares_raw_unit": "万份", "shares_raw_value": 15000.0,
        "size_yi": 3.0, "size_source": "沪深交易所正式日度份额×最新官方单位净值（估算）",
        "size_label": "基金净资产规模（估算）",
        "trade_date": "2026-12-15", "volume": 10000, "amount": 21000.0,
        "close": 2.0, "nav": 2.0, "nav_date": "2026-12-15",
        "premium_pct": 0.0, "premium_basis": "official_nav_same_day",
        "premium_reason": "official_nav", "nav_date_relation": "same_day",
        "nav_lag_days": 0, "nav_is_target_day": True,
        "manage_fee": manage, "custody_fee": custody, "sales_fee": None,
        "fee_complete": fee_complete, "tier": "L4" if fee_complete else "L3.5",
        "expected_trade_date": "2026-12-15", "data_fresh": True,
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
    # 深查末尾已按 v480 tie-break 需要提前用理杏仁管托兜底回填 0.6%；
    # 不采用东财“分项未解析”的 0.9% 汇总。
    assert etf.get("fee") == pytest.approx(0.6)
    assert "理杏仁" in etf["fee_source"]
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


# ===================================================== PR1 v394 residual round


def _weekdays(start: dt.date, end: dt.date, exclude=()):
    out, cur, ex = [], start, set(exclude)
    while cur <= end:
        if cur.weekday() < 5 and cur not in ex:
            out.append(cur)
        cur += dt.timedelta(days=1)
    return out


def _pin_trading_days(monkeypatch, calendars):
    """把 etf_data 的市场交易日历固定为测试给定序列（同时供 screen 复用）。"""
    import etf_data
    # 旧用例测供应商 bar/探针回退路径：显式关闭新的官方完整日历，避免覆盖测试日历。
    monkeypatch.setenv("IIA_OFFICIAL_CALENDAR", str(pathlib.Path(__file__).resolve().parent / "_no_official_calendar.json"))
    monkeypatch.setattr(
        etf_data, "market_trading_dates",
        lambda area, end=None, code=None: [
            d for d in calendars.get(area, []) if end is None or d <= end])
    etf_data.clear_market_calendar_cache()


def test_h03_stale_price_nav_premium_not_l4_or_pass(monkeypatch, tmp):
    import etf_data
    import screen
    stale_day = dt.date(2026, 12, 10)
    cal = _weekdays(dt.date(2026, 11, 2), dt.date(2026, 12, 16))
    _pin_trading_days(monkeypatch, {"cn": cal})
    post_rows = {
        "fees": [{"date": stale_day.isoformat(), "m_f_r": 0.005, "c_f_r": 0.001}],
        "bars": [{"date": stale_day.isoformat(), "close": 2.1, "volume": 10000, "amount": 21000}],
        "navs": [{"date": stale_day.isoformat(), "netValue": 2.1}],
    }
    _setup_etf_env(monkeypatch, tmp, dt.date.today(), post_rows=post_rows,
                   shares={"510300": _share_record("2026-12-16", 1.5e8)},
                   lsjz_rows=[{"FSRQ": stale_day.isoformat(), "DWJZ": "2.1"}])
    out = etf_data.fetch("510300", force=True, as_of="2026-12-16")
    # 12-16 目标日，价格/净值只到 12-10：即使净值同日、份额最新、费用齐全也不得 L4/pass。
    assert out["trade_date"] == out["nav_date"] == "2026-12-10"
    assert out["expected_trade_date"] == "2026-12-16"
    assert out["data_fresh"] is False
    assert "trade_date=2026-12-10" in out["fresh_reason"]
    assert out["tier"] != "L4"
    dec = screen._decide_etf([{
        "code": "510300", "size": out["size_yi"], "tier": out["tier"],
        "data_fresh": out["data_fresh"], "fresh_reason": out["fresh_reason"],
        "trade_date": out["trade_date"], "nav_date": out["nav_date"],
        "shares_date": out["shares_date"]}])
    assert dec["status"] == "unjudged"
    assert dec["reason"] == "etf_price_stale"
    assert "2026-12-10" in dec["note"] and "trade_date=" not in dec["note"]


def test_h03_fresh_target_day_is_l4_and_pass(monkeypatch, tmp):
    import etf_data
    import screen
    day = dt.date(2026, 12, 16)
    cal = _weekdays(dt.date(2026, 11, 2), dt.date(2026, 12, 18))
    _pin_trading_days(monkeypatch, {"cn": cal})
    post_rows = {
        "fees": [{"date": day.isoformat(), "m_f_r": 0.005, "c_f_r": 0.001}],
        "bars": [{"date": day.isoformat(), "close": 2.1, "volume": 10000, "amount": 21000}],
        "navs": [{"date": day.isoformat(), "netValue": 2.1}],
    }
    shares = 1.0e8
    _setup_etf_env(monkeypatch, tmp, dt.date.today(), post_rows=post_rows,
                   shares={"510300": _share_record(day.isoformat(), shares)},
                   lsjz_rows=[{"FSRQ": day.isoformat(), "DWJZ": "2.1"}])
    out = etf_data.fetch("510300", force=True, as_of="2026-12-16")
    assert out["expected_trade_date"] == "2026-12-16" and out["data_fresh"] is True
    assert out["size_yi"] == pytest.approx(shares * 2.1 / 1e8)
    assert out["premium_basis"] == "official_nav_same_day"
    assert out["tier"] == "L4"
    dec = screen._decide_etf([{
        "code": "510300", "size": out["size_yi"], "tier": out["tier"],
        "data_fresh": out["data_fresh"],
        "fresh_reason": out.get("fresh_reason", ""),
        "trade_date": out["trade_date"], "nav_date": out["nav_date"],
        "shares_date": out["shares_date"]}])
    assert dec["status"] == "pass"


@pytest.mark.parametrize("target,last_day", [
    ("2026-10-07", "2026-09-30"),   # 周中假期：回退到节前最后交易日
    ("2026-11-01", "2026-10-30"),   # 周日：回退到周五
])
def test_h03_non_trading_target_accepts_last_trading_day(monkeypatch, tmp, target, last_day):
    import etf_data
    cal = _weekdays(dt.date(2026, 9, 1), dt.date(2026, 12, 16),
                    exclude=_weekdays(dt.date(2026, 10, 1), dt.date(2026, 10, 7)))
    _pin_trading_days(monkeypatch, {"cn": cal})
    ld = dt.date.fromisoformat(last_day)
    post_rows = {
        "fees": [{"date": last_day, "m_f_r": 0.005, "c_f_r": 0.001}],
        "bars": [{"date": last_day, "close": 2.1, "volume": 10000, "amount": 21000}],
        "navs": [{"date": last_day, "netValue": 2.1}],
    }
    _setup_etf_env(monkeypatch, tmp, dt.date.today(), post_rows=post_rows,
                   shares={"510300": _share_record(last_day, 1.5e8)},
                   lsjz_rows=[{"FSRQ": last_day, "DWJZ": "2.1"}])
    out = etf_data.fetch("510300", force=True, as_of=target)
    assert ld.isoformat() == last_day
    assert out["expected_trade_date"] == last_day
    assert out["shares_date"] == last_day
    assert out["data_fresh"] is True
    assert out["tier"] == "L4"


def test_h03_stale_cache_not_returned_within_ttl(monkeypatch, tmp):
    import etf_data
    day = dt.date(2026, 12, 16)
    old_day = dt.date(2026, 12, 10)
    cal = _weekdays(dt.date(2026, 11, 2), dt.date(2026, 12, 18))
    _pin_trading_days(monkeypatch, {"cn": cal})
    post_rows = {
        "fees": [{"date": day.isoformat(), "m_f_r": 0.005, "c_f_r": 0.001}],
        "bars": [{"date": day.isoformat(), "close": 2.1, "volume": 10000, "amount": 21000}],
        "navs": [{"date": day.isoformat(), "netValue": 2.1}],
    }
    _setup_etf_env(monkeypatch, tmp, dt.date.today(), post_rows=post_rows,
                   shares={"510300": _share_record(day.isoformat(), 1.5e8)},
                   lsjz_rows=[{"FSRQ": day.isoformat(), "DWJZ": "2.1"}])
    # 写入一份 saved 仍是现在、TTL 内的“旧半缓存”（数据只到 12-10 且自称 L4）。
    stale = {"code": "510300", "as_of": "2026-12-16",
             "trade_date": old_day.isoformat(), "nav_date": old_day.isoformat(),
             "shares_date": old_day.isoformat(),
             "premium_basis": "official_nav_same_day",
             "premium_pct": 0.0, "close": 2.1, "nav": 2.1, "volume": 10000,
             "size_yi": 3.0, "fee_complete": True, "tier": "L4"}
    cache_file = (tmp / "etf_metrics" / "510300_2026-12-16.json")
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps({"saved": dt.datetime.now().isoformat(),
                                      "data": stale}), encoding="utf-8")
    out = etf_data.fetch("510300", force=False, as_of="2026-12-16")
    assert out["trade_date"] == "2026-12-16"
    assert out["shares_date"] == "2026-12-16"
    assert out["nav_date"] == "2026-12-16"
    assert out["data_fresh"] is True and out["tier"] == "L4"


def test_h04_load_one_rejects_degraded_and_stale(monkeypatch):
    import distribution
    from stats import distribution_cache
    from index_universe import IndexInfo
    monkeypatch.setattr(distribution_cache, "load", lambda *a, **k: None)
    monkeypatch.setattr(distribution_cache, "save", lambda *a, **k: None)
    monkeypatch.setenv("IIA_DATA_END_CN", "2026-12-10")
    cal = _weekdays(dt.date(2026, 10, 1), dt.date(2026, 12, 16))
    _pin_trading_days(monkeypatch, {"cn": cal})
    old_daily = [SimpleNamespace(date=dt.date(2026, 6, 1) + dt.timedelta(days=i),
                                 pe=10 + i * 0.01, pb=1 + i * 0.001,
                                 ps=2 + i * 0.001) for i in range(191)]
    # 旧日频末日到 12-04（超出目标 12-10 的 T/T-1/T-2 窗口）
    old_daily = [p for p in old_daily if p.date <= dt.date(2026, 12, 5)]
    info = IndexInfo(area="cn", code="000001", name="上证指数")

    class DS:
        def __init__(self, degraded):
            self.degraded = degraded

        def fetch_fundamental(self, *a, **k):
            return SimpleNamespace(ok=True, daily=old_daily, data=[],
                                   degraded=self.degraded,
                                   reason="401；已降级旧缓存" if self.degraded else "")

    with pytest.raises(RuntimeError) as ei:
        distribution.load_one(info, DS(True))
    assert "降级" in str(ei.value)
    with pytest.raises(RuntimeError) as ei2:
        distribution.load_one(info, DS(False))
    assert "未达最新交易日" in str(ei2.value)


def test_h04_distribution_main_degraded_primary_does_not_truncate_axis(monkeypatch, tmp):
    import distribution
    import data_source
    import index_universe as iu
    from stats import distribution_cache
    monkeypatch.setattr(distribution_cache, "load", lambda *a, **k: None)
    monkeypatch.setattr(distribution_cache, "save", lambda *a, **k: None)
    monkeypatch.setenv("IIA_ATLAS_CHILD", "1")
    monkeypatch.setenv("IIA_DATA_END_CN", "2026-12-10")
    cal = _weekdays(dt.date(2026, 6, 1), dt.date(2026, 12, 16))
    _pin_trading_days(monkeypatch, {"cn": cal})
    items = [iu.IndexInfo(area="cn", code="000001", name="上证指数"),
             iu.IndexInfo(area="cn", code="000300", name="沪深300")]
    monkeypatch.setattr(iu, "get_universe", lambda *a, **k: iu.Universe(
        items, "cache", area_status={"cn": "cache", "hk": "cache", "us": "cache"}))

    def mk_daily(end):
        start = end - dt.timedelta(days=260)
        return [SimpleNamespace(date=start + dt.timedelta(days=i),
                                pe=10 + (i % 40), pb=1 + (i % 40) * 0.1,
                                ps=2 + (i % 40) * 0.2) for i in range(261)]
    old_daily = mk_daily(dt.date(2026, 12, 8))
    new_daily = mk_daily(dt.date(2026, 12, 10))

    class FakeDS:
        def __init__(self, *a, **k):
            pass

        def fetch_fundamental(self, code, start, end, area=None, **k):
            if code == "000001":
                return SimpleNamespace(ok=True, daily=old_daily, data=[],
                                       degraded=True, reason="401；已降级使用旧缓存")
            return SimpleNamespace(ok=True, daily=new_daily, data=[],
                                   degraded=False, reason="")

    monkeypatch.setattr(data_source, "DataSource", FakeDS)
    out = tmp / "dist_h04"
    rc = distribution.main(["--distribution-only", "--codes", "000001,000300",
                            "--out", str(out), "--workers", "1"])
    assert rc == 0, rc
    failures = json.loads((out / "failures.json").read_text(encoding="utf-8"))
    assert len(failures) == 1 and failures[0]["code"] == "000001"
    assert "降级" in failures[0]["reason"]
    manifest = json.loads((out / "number_manifest.json").read_text(encoding="utf-8"))
    assert manifest["date"] == "2026-12-10"
    assert manifest["loaded"] == 1 and manifest["total"] == 2 and len(manifest["failures"]) == 1
    csv_lines = (out / "distribution_PE.csv").read_text(encoding="utf-8-sig").splitlines()
    assert csv_lines[-1].split(",")[0] == "2026-12-10"
    md = (out / "report.md").read_text(encoding="utf-8")
    assert "成功取数" not in md and "取数失败" not in md
    assert "2026-12-10" in md and "A股 2026-12-08" not in md
    html_files = list(out.glob("估值分布_*.html"))
    assert html_files and "2026-12-10" in html_files[0].read_text(encoding="utf-8")


@pytest.mark.parametrize("small_tier", ["L3", "L2", "L1"])
@pytest.mark.parametrize("big_tier", ["L4-unverified", "L3.5", "L0", None])
def test_m01_large_unresolved_candidate_not_vetoed_by_small_failed(small_tier, big_tier):
    import screen
    etfs = [_etf_dec(code="big", size=10.0, tier=big_tier),
            _etf_dec(code="small", size=1.0, tier=small_tier)]
    r = screen._decide_etf(etfs)
    assert r["status"] == "unjudged", r
    assert r["etf"]["code"] == "big"
    assert r["reason"] == "etf_data_incomplete"


def test_m01_definitive_failures_reject_with_consistent_etf():
    import screen
    r = screen._decide_etf([_etf_dec(code="big", size=10.0, tier="L1"),
                            _etf_dec(code="small", size=1.0, tier="L3")])
    assert r["status"] == "reject" and r["reason"] == "etf_not_tradable"
    assert r["etf"]["code"] == "big"
    r2 = screen._decide_etf([_etf_dec(code="big", size=10.0, tier="L2"),
                             _etf_dec(code="small", size=1.0, tier="L3")])
    assert r2["status"] == "reject" and r2["reason"] == "etf_premium_over_5"
    assert r2["etf"]["code"] == "big"
    r3 = screen._decide_etf([_etf_dec(code="small", size=1.0, tier="L3")])
    assert r3["status"] == "reject" and r3["reason"] == "size_below_2yi"
    assert r3["etf"]["code"] == "small"


def test_m02_cached_end_resolves_holiday_weekend_and_markets(monkeypatch):
    import screen
    from index_universe import IndexInfo
    cn_cal = _weekdays(dt.date(2026, 9, 1), dt.date(2026, 12, 16),
                       exclude=_weekdays(dt.date(2026, 10, 1), dt.date(2026, 10, 7)))
    _pin_trading_days(monkeypatch, {"cn": cn_cal})
    for _k in ("IIA_DATA_END", "IIA_DATA_END_CN", "IIA_DATA_END_HK", "IIA_DATA_END_US"):
        monkeypatch.delenv(_k, raising=False)
    cn_info = IndexInfo(area="cn", code="000300", name="沪深300")
    monkeypatch.setattr(screen, "RUN_END", dt.date(2026, 10, 7))
    assert screen._cached_end(cn_info) == dt.date(2026, 9, 30)
    monkeypatch.setattr(screen, "RUN_END", dt.date(2026, 11, 1))
    assert screen._cached_end(cn_info) == dt.date(2026, 10, 30)
    # 最新交易日按各市场当地日历日期（盘中可为当天、不要求已收盘），不再取缓存末日。
    import etf_data
    today = dt.date(2026, 12, 17)
    cal_cn = [d for d in cn_cal if d <= dt.date(2026, 12, 15)]
    cal_hk = _weekdays(dt.date(2026, 9, 1), dt.date(2026, 12, 15))
    cal_us = _weekdays(dt.date(2026, 9, 1), dt.date(2026, 12, 14))
    bjt = dt.timezone(dt.timedelta(hours=8))
    now_pre = dt.datetime(2026, 12, 17, 0, 43, tzinfo=bjt)  # 北京时间：A/HK 当地已到 12-17，US 当地 12-16
    assert etf_data.resolve_target_date("cn", None, today=today, dates=cal_cn, now=now_pre) == dt.date(2026, 12, 17)
    assert etf_data.resolve_target_date("hk", None, today=today, dates=cal_hk, now=now_pre) == dt.date(2026, 12, 17)
    assert etf_data.resolve_target_date("us", None, today=today, dates=cal_us, now=now_pre) == dt.date(2026, 12, 16)
    now_cn_close = dt.datetime(2026, 12, 17, 16, 0, tzinfo=bjt)  # US 当地也已是 12-17（当日可为最新交易日）
    assert etf_data.resolve_target_date("cn", None, today=today, dates=cal_cn, now=now_cn_close) == dt.date(2026, 12, 17)
    assert etf_data.resolve_target_date("us", None, today=today, dates=cal_us, now=now_cn_close) == dt.date(2026, 12, 17)
    # 周中假期（2026-10-07）：默认目标回退到节前最后交易日 09-30。
    assert etf_data.resolve_target_date(
        "cn", None, today=dt.date(2026, 10, 7),
        dates=[d for d in cn_cal if d <= dt.date(2026, 12, 15)],
        now=dt.datetime(2026, 10, 7, 10, 0, tzinfo=bjt)) == dt.date(2026, 9, 30)


def test_m02_screen_one_and_write_outputs_accept_holiday_target(monkeypatch, tmp):
    import screen
    from index_universe import IndexInfo
    from stats import criteria_cache
    cal = _weekdays(dt.date(2026, 4, 1), dt.date(2026, 12, 16),
                    exclude=_weekdays(dt.date(2026, 10, 1), dt.date(2026, 10, 7)))
    _pin_trading_days(monkeypatch, {"cn": cal})
    monkeypatch.delenv("IIA_DATA_END", raising=False)
    monkeypatch.delenv("IIA_DATA_END_CN", raising=False)
    monkeypatch.setattr(screen, "RUN_END", dt.date(2026, 10, 7))
    info = IndexInfo(area="cn", code="000300", name="沪深300")
    monkeypatch.setattr(screen, "_tracking_has_etf", lambda info, ds: True)
    monkeypatch.setattr(screen, "_pcts", lambda daily, key: (
        {"PE": [0.2], "PB": [0.2], "PS": [0.5]},
        {"PE": [True], "PB": [True], "PS": [True]},
        {"PE": 0.1, "PB": 0.1, "PS": 0.5}))
    monkeypatch.setattr(screen, "_gate_info", lambda seq: {"ready": True})
    monkeypatch.setattr(screen, "_etf_judge", lambda info, ds: {
        "status": "pass", "reason": "", "etfs": [{"code": "510300", "tier": "L4"}],
        "etf": {"code": "510300", "size": 3.0, "tier": "L4", "fee_complete": True,
                "manage_fee": 0.005, "custody_fee": 0.001, "data_fresh": True}})
    class T:
        passed = True
    monkeypatch.setattr(criteria_cache, "get_or_compute", lambda *a, **k: {
        m: {"c5": {}, "c4": {}, "_c5": T(), "_c4": T()} for m in ("PE", "PB", "PS")})
    monkeypatch.setattr(screen, "c5_financial_growth", lambda *a, **k: {
        "passed": True, "status": "pass", "reason": "", "detail": "ok",
        "metrics": ["PE", "PB"], "parts": {}, "streaks": {},
        "periods": ["2026-06-30", "2026-09-30"]})
    monkeypatch.setattr(screen, "_refresh_actual_attribution", lambda *a, **k: None)
    daily = [SimpleNamespace(date=dt.date(2026, 4, 1) + dt.timedelta(days=i),
                             pe=10, pb=1, ps=2) for i in range(183)]
    daily = [p for p in daily if p.date <= dt.date(2026, 9, 30)]
    class DS:
        def fetch_fundamental(self, *a, **k):
            return SimpleNamespace(ok=True, daily=daily, degraded=False, reason="", data=[])
        def fetch_fs(self, *a, **k):
            return SimpleNamespace(ok=True, fin=[object()], data=[], degraded=False, reason="")
    row = screen.screen_one(info, DS())
    assert row.status == "selected", (row.status, row.fail_reason)
    assert row.data_end == "2026-09-30"
    # write_outputs 同口径：RUN_END=10-07 解析为 09-30，不把合法行降为未判定。
    row2 = screen.Row(area="cn", code="000300", name="沪深300", status="selected",
                      data_end="2026-09-30", low_metrics=["PE"])
    counts = screen.write_outputs([row2], tmp / "out_holiday")
    assert counts["selected"] == 1 and counts["unjudged"] == 0
    assert counts["conservative_data_end_by_area"]["cn"] == "2026-09-30"


def test_m02_direct_main_uses_per_market_targets(monkeypatch, tmp):
    import screen
    import index_universe as iu
    import data_source
    import etf_data
    from zoneinfo import ZoneInfo
    today = dt.date(2026, 12, 31)
    week = _weekdays(today - dt.timedelta(days=40), today)
    # 2026-12-25：A股开市，港股/美股圣诞休市；用真实休市的市场日历。
    calendars = {"cn": week, "hk": [d for d in week if d != dt.date(2026, 12, 25)],
                 "us": [d for d in week if d != dt.date(2026, 12, 25)]}
    _pin_trading_days(monkeypatch, calendars)
    clock = dt.datetime.combine(today, dt.time(0, 43))
    monkeypatch.setattr(etf_data, "_clock",
                        lambda: clock)
    _real_resolve = etf_data.resolve_target_date
    def _resolve(area, requested=None, **kw):
        kw.setdefault("today", today)
        kw.setdefault("now", clock)
        return _real_resolve(area, requested, **kw)
    monkeypatch.setattr(etf_data, "resolve_target_date", _resolve)
    for _k in ("IIA_DATA_END", "IIA_DATA_END_CN", "IIA_DATA_END_HK", "IIA_DATA_END_US"):
        monkeypatch.delenv(_k, raising=False)
    monkeypatch.setenv("IIA_ATLAS_CHILD", "1")
    monkeypatch.setattr(screen, "RUN_END", None)
    monkeypatch.setattr(screen, "CACHE_DIR", tmp / "screen_cache")
    monkeypatch.setattr(screen, "ETF_CACHE_DIR", tmp / "etf_cache")
    items = [iu.IndexInfo(area="cn", code="000300", name="沪深300"),
             iu.IndexInfo(area="hk", code="HSI", name="恒生指数"),
             iu.IndexInfo(area="us", code=".INX", name="标普500")]
    monkeypatch.setattr(iu, "get_universe", lambda *a, **k: iu.Universe(
        items, "cache", area_status={"cn": "cache", "hk": "cache", "us": "cache"}))
    monkeypatch.setattr(data_source, "DataSource", lambda *a, **k: SimpleNamespace())
    seen = {}
    def fake_one(info, ds):
        seen[info.area] = screen._cached_end(info)
        return screen.Row(area=info.area, code=info.code, name=info.name,
                          status="rejected", fail_reason="stub")
    monkeypatch.setattr(screen, "screen_one", fake_one)
    # v399：不再有收尾实时规模刷新，多市场目标解析不受其影响。
    assert not hasattr(screen, "_latest_etf_sizes")
    assert not hasattr(screen, "_refresh_etf_sizes")
    rc = screen.main(["--screen-only", "--codes", "000300,HSI,.INX",
                      "--out", str(tmp / "out_direct")])
    assert rc == 0, rc
    assert screen.RUN_END is None
    # 各市场按当地日期取不晚于该日期的最新交易日（不要求已收盘，不因未收盘回退）。
    local_tz = clock.astimezone().tzinfo
    tzmap = {"cn": "Asia/Shanghai", "hk": "Asia/Hong_Kong", "us": "America/New_York"}
    for area in ("cn", "hk", "us"):
        aware = clock.replace(tzinfo=local_tz).astimezone(ZoneInfo(tzmap[area]))
        cand = aware.date()
        exp = max(d for d in calendars[area] if d <= cand)
        assert seen[area] == exp, (area, seen[area], exp, aware)


def _write_custom_screen_run(scr_dir, bid, iso, *, total, unjudged):
    scr_dir.mkdir(parents=True, exist_ok=True)
    rows = [{"area": "cn", "code": f"{i:06d}", "name": f"指数{i}", "status":
             ("unjudged" if i < unjudged else "selected")} for i in range(total)]
    counts = {"total": total, "selected": total - unjudged, "rejected": 0,
              "unjudged": unjudged, "size_unknown": 0, "judged": total - unjudged,
              "data_cutoff": iso, "conservative_data_end_by_area": {"cn": iso}, "counts_by_area": {"cn": total}}
    (scr_dir / "results.json").write_text(json.dumps({
        "params": {}, "params_hash": "h", "build_id": bid, "counts": counts,
        "rows": rows}, ensure_ascii=False), encoding="utf-8")
    (scr_dir / "build_info.json").write_text(json.dumps({"build_id": bid}), encoding="utf-8")
    (scr_dir / f"选指报告_{iso}.html").write_text("<html>选指</html>", encoding="utf-8")


def _setup_reuse_case(monkeypatch, tmp, *, total, unjudged, bid="bid-reuse"):
    import atlas, snapshot
    import report_identity, report_verify
    monkeypatch.setattr(atlas, "BASE", tmp)
    (tmp / "VERSION").write_text("394", encoding="utf-8")
    monkeypatch.setattr(atlas, "_cache_fingerprint", lambda: "fp-reuse")
    today = dt.date.today()
    iso = today.isoformat()
    dname = f"{today:%Y%m%d}"
    ident = report_identity.with_build_id(report_identity.build_identity(
        tmp, {"cn": today}, "fp-reuse"))
    scr = tmp / "reports_screen" / dname
    dist = tmp / "reports_distribution" / dname
    _write_custom_screen_run(scr, ident["build_id"], iso, total=total, unjudged=unjudged)
    _write_dist_run(dist, ident["build_id"], iso)
    out = tmp / "out_reuse"
    out.mkdir(parents=True, exist_ok=True)
    meta = {"version": "394", "build_id": ident["build_id"], "trigger": "选指",
            "fingerprint": "fp-reuse", "reuse_identity": ident,
            "conservative_data_end_by_area": {"cn": iso}}
    (out / ".atlas_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    (out / f"估值分布与选指报告_{iso}.html").write_text(
        "<html>已封存合并报告</html>", encoding="utf-8")
    monkeypatch.setattr(report_verify, "verify_sealed_light",
                        lambda *a, **k: {"ok": True, "integrity_ok": True,
                                         "anchor_state": "unanchored",
                                         "delivery_state": "sealed_unanchored"})
    def _clean_detect(*a, **k):
        snapshot.LAST_PROBE_UNCONFIRMED.clear()
        return {"cn": today}

    monkeypatch.setattr(snapshot, "detect_targets", _clean_detect)
    monkeypatch.setattr(snapshot, "warm_daily",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("复用不应预热")))
    return atlas, out


@pytest.mark.parametrize("total,unjudged,expected_rc", [
    # v471：取消按未判定比例拒发；有未判定即 3、全部判定才 0。
    (100, 10, 3), (100, 1, 3), (1000, 5, 3), (1000, 6, 3), (100, 0, 0)])
def test_m03_cache_reuse_propagates_screen_rc(monkeypatch, tmp, total, unjudged, expected_rc):
    atlas, out = _setup_reuse_case(monkeypatch, tmp, total=total, unjudged=unjudged)
    rc = atlas.main(["选指", "--out", str(out)])  # 不带 --refresh：走复用分支
    assert rc == expected_rc
    assert (out / f"估值分布与选指报告_{dt.date.today().isoformat()}.html").is_file()


def test_m04_fingerprint_tracks_etf_metrics_and_ttl(monkeypatch, tmp):
    import atlas
    import etf_data
    monkeypatch.setattr(atlas, "BASE", tmp)
    p = tmp / "cache" / "etf_metrics" / etf_data.CACHE.name / "510300_2026-12-16.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    body = {"tier": "L3.5", "size_yi": 3.0, "fee": 0.6,
            "trade_date": "2026-12-16", "data_fresh": True}
    p.write_text(json.dumps({"saved": dt.datetime.now().isoformat(), "data": body},
                            ensure_ascii=False), encoding="utf-8")
    fp1 = atlas._cache_fingerprint()
    body2 = {**body, "tier": "L4", "size_yi": 5.0}
    p.write_text(json.dumps({"saved": dt.datetime.now().isoformat(), "data": body2},
                            ensure_ascii=False), encoding="utf-8")
    fp2 = atlas._cache_fingerprint()
    assert fp2 != fp1
    # 仅 mtime 变化也不得复用
    old_ts = time.time() - 100
    os.utime(p, (old_ts, old_ts))
    fp3 = atlas._cache_fingerprint()
    assert fp3 != fp2
    # TTL 过期状态进入指纹（saved 超过 12h）
    p.write_text(json.dumps({"saved": (dt.datetime.now() - dt.timedelta(hours=13)).isoformat(),
                             "data": body2}, ensure_ascii=False), encoding="utf-8")
    fp4 = atlas._cache_fingerprint()
    assert fp4 != fp3
    assert atlas._etf_metrics_expired() is True


def test_m04_bid_recomputed_after_warm_and_reuse_next_run(monkeypatch, tmp):
    import atlas, snapshot
    import report_delivery, report_seal
    import report_verify
    today = dt.date.today()
    iso = today.isoformat()
    dname = f"{today:%Y%m%d}"
    monkeypatch.setattr(atlas, "BASE", tmp)
    (tmp / "VERSION").write_text("394", encoding="utf-8")
    # 隔离并发文档/代码编辑对真实 build_id.compute 的影响，确定性验证同源性。
    monkeypatch.setattr(atlas.build_id, "compute", lambda targets, fp, *a, **k: (
        "bid-" + str(fp)[:12] + "-" +
        ",".join(f"{k}:{v}" for k, v in sorted((targets or {}).items()))))
    monkeypatch.setattr(snapshot, "detect_targets", lambda *a, **k: {"cn": today})
    monkeypatch.setattr(report_verify, "verify_sealed_light",
                        lambda *a, **k: {"ok": True, "integrity_ok": True,
                                         "anchor_state": "unanchored",
                                         "delivery_state": "sealed_unanchored"})
    def warm(workers=8, targets=None):
        p = tmp / "cache" / "fundamental" / "cn"
        p.mkdir(parents=True, exist_ok=True)
        (p / "000300.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(snapshot, "warm_daily", warm)
    scr = tmp / "reports_screen" / dname
    dist = tmp / "reports_distribution" / dname
    calls = {"n": 0}
    def fake_parallel(*a, **k):
        calls["n"] += 1
        _write_screen_run(scr, os.environ["IIA_BUILD_ID"], iso)
        _write_dist_run(dist, os.environ["IIA_BUILD_ID"], iso)
        return (0, 0)
    monkeypatch.setattr(atlas, "_run_parallel", fake_parallel)
    # Cache-reuse orchestration test: child writers are stubbed.  Leave
    # report_delivery.finalize_generation_snapshot to the stats/conftest legacy
    # seal fixture, which writes a seal so the second run can prove reuse.
    # The real snapshot audit is covered by test_v480_atlas_delivery_isolation.
    monkeypatch.setattr(report_seal, "build_key_values", lambda *a, **k: {})
    # atlas 收尾的 hygiene.check 会对真实仓库已有 sealed 报告做在线锚核验
    # （external_anchor._gh → GitHub CLI）；这不属于本缓存复用编排用例，
    # 与同文件 _atlas_env 一样显式隔离；真实 hygiene/锚核验另有专项测试覆盖。
    import hygiene
    monkeypatch.setattr(hygiene, "check",
                        lambda *a, **k: SimpleNamespace(errors=[]))
    out = tmp / "out_m04"
    assert atlas.main(["选指", "--out", str(out)]) == 0
    meta = json.loads((out / ".atlas_meta.json").read_text(encoding="utf-8"))
    fp = atlas._cache_fingerprint()
    assert meta["fingerprint"] == fp
    assert meta["reuse_identity"]["schema"] == "iia-atlas-reuse-identity/2"
    assert "build_id" not in meta["reuse_identity"]
    bi = json.loads((out / "build_info.json").read_text(encoding="utf-8"))
    assert bi["build_id"] == meta["build_id"] and bi["cache_fingerprint"] == fp
    assert calls["n"] == 1
    # 第二次不加 --refresh 应真正命中复用，不重跑子进程。
    assert atlas.main(["选指", "--out", str(out)]) == 0
    assert calls["n"] == 1


def test_m05_degraded_tracking_is_unjudged_not_veto(monkeypatch):
    import screen
    from index_universe import IndexInfo
    info = IndexInfo(area="cn", code="000300", name="沪深300")

    class DS:
        def __init__(self, rows):
            self.rows = rows

        def fetch_tracking_funds(self, code, area=None):
            return SimpleNamespace(ok=True, degraded=True, from_cache=True,
                                   reason="TimeoutError: old cache", data=self.rows)

    rows_etf = [{"stockCode": "510300", "exchange": "sh",
                 "name": "沪深300ETF", "shortName": "300ETF"}]
    for rows in (rows_etf, []):
        assert screen._tracking_has_etf(info, DS(rows)) is None
        ej = screen._etf_judge(info, DS(rows))
        assert ej["status"] == "unjudged"
        assert ej["reason"] == "tracking_degraded"
    # screen_one 预检也不得把降级跟踪关系当无 ETF 否决。
    row = screen.screen_one(info, DS(rows_etf))
    assert row.status == "unjudged" and row.fail_reason == "跟踪基金取数失败"


def test_m06_snapshot_warm_and_detect_reject_incomplete_universe(monkeypatch):
    import snapshot
    import index_universe as iu
    fallback = iu.Universe(
        [iu.IndexInfo(area=a, code=c, name=n) for n, (a, c) in iu.CORE_FALLBACK.items()],
        "fallback", area_status={"cn": "missing", "hk": "missing", "us": "missing"})
    monkeypatch.setattr(iu, "get_universe", lambda *a, **k: fallback)
    called = []
    monkeypatch.setattr(snapshot, "_warm",
                        lambda *a, **k: called.append(a) or {"ok": 0, "failed": []})
    with pytest.raises(RuntimeError) as ei:
        snapshot.warm_daily(workers=1)
    assert "指数池不完整" in str(ei.value)
    assert not called
    with pytest.raises(RuntimeError):
        snapshot.detect_targets()


def test_m06_atlas_warm_failure_returns_nonzero_no_combined(monkeypatch, tmp):
    import atlas, snapshot
    today = dt.date.today()
    monkeypatch.setattr(atlas, "BASE", tmp)
    (tmp / "VERSION").write_text("394", encoding="utf-8")
    monkeypatch.setattr(snapshot, "detect_targets", lambda *a, **k: {"cn": today})
    monkeypatch.setattr(snapshot, "warm_daily",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("指数池不完整")))
    out = tmp / "out_warm_fail"
    rc = atlas.main(["选指", "--out", str(out), "--refresh"])
    assert rc == 1
    assert not list(out.glob("估值分布与选指报告_*.html"))


# ===================================================== residual2 (R1-R6)


def test_r1_older_official_shares_fresh_price_is_l4_and_pass(monkeypatch, tmp):
    """v399：最新正式份额可早于目标日（12-01）；只要价格=目标日收盘，仍可 L4/pass。"""
    import etf_data
    import screen
    target = dt.date(2026, 12, 16)
    older = dt.date(2026, 12, 1)
    _pin_trading_days(monkeypatch, {"cn": _weekdays(older, target)})
    shares = 1.5e8
    post_rows = {
        "fees": [{"date": target.isoformat(), "m_f_r": 0.005, "c_f_r": 0.001}],
        "bars": [{"date": target.isoformat(), "close": 2.05, "volume": 10000, "amount": 20500}],
        "navs": [{"date": target.isoformat(), "netValue": 2.0}],
    }
    _setup_etf_env(monkeypatch, tmp, dt.date.today(), post_rows=post_rows,
                   shares={"510300": _share_record(older.isoformat(), shares)},
                   lsjz_rows=[{"FSRQ": target.isoformat(), "DWJZ": "2.0"}])
    out = etf_data.fetch("510300", force=True, as_of="2026-12-16")
    assert out["trade_date"] == out["nav_date"] == "2026-12-16"
    assert out["shares_date"] == "2026-12-01"
    assert out["size_yi"] == pytest.approx(shares * 2.0 / 1e8)
    assert out["expected_trade_date"] == "2026-12-16"
    # v3.0 P1b：份额最多回退 1 个交易日；12-01 对 12-16 已超 lag → 不能 L4/pass。
    assert out["data_fresh"] is False and "shares_date=2026-12-01" in out["fresh_reason"]
    assert out["tier"] != "L4"
    dec = screen._decide_etf([{
        "code": "510300", "size": out["size_yi"], "tier": out["tier"],
        "data_fresh": out["data_fresh"], "fresh_reason": out.get("fresh_reason", ""),
        "trade_date": out["trade_date"], "nav_date": out["nav_date"],
        "shares_date": out["shares_date"]}])
    assert dec["status"] == "unjudged"


def test_r1_historical_asof_stale_price_is_unjudged(monkeypatch, tmp):
    import etf_data
    import screen
    target = dt.date(2026, 11, 20)
    stale = dt.date(2026, 11, 1)
    _pin_trading_days(monkeypatch, {"cn": [stale, target]})
    post_rows = {
        "fees": [{"date": stale.isoformat(), "m_f_r": 0.005, "c_f_r": 0.001}],
        "bars": [{"date": stale.isoformat(), "close": 2.1, "volume": 10000, "amount": 21000}],
        "navs": [{"date": stale.isoformat(), "netValue": 2.1}],
    }
    _setup_etf_env(monkeypatch, tmp, dt.date.today(), post_rows=post_rows,
                   shares={"510300": _share_record(stale.isoformat(), 1.5e8)},
                   lsjz_rows=[{"FSRQ": stale.isoformat(), "DWJZ": "2.1"}])
    out = etf_data.fetch("510300", force=True, as_of="2026-11-20")
    assert out["trade_date"] == "2026-11-01" and out["shares_date"] == "2026-11-01"
    assert out["expected_trade_date"] == "2026-11-20"
    assert out["data_fresh"] is False and out["tier"] != "L4"
    # 新规则：价格可在 T-1 窗口内回退（本测试日历只有 11-01 一个前序交易日），
    # 必须显式标实际数据日（T-1）；份额/净值滞后仍判未核实。
    assert out["price_fallback"] is True and out["price_fallback_label"] == "T-1"
    assert out["price_target_date"] == "2026-11-20" and out["price_actual_date"] == "2026-11-01"
    assert "shares_date=2026-11-01" in out["fresh_reason"]
    assert "nav_date=2026-11-01" in out["fresh_reason"]
    dec = screen._decide_etf([{
        "code": "510300", "size": out["size_yi"], "tier": out["tier"],
        "data_fresh": out["data_fresh"], "fresh_reason": out["fresh_reason"],
        "trade_date": out["trade_date"], "nav_date": out["nav_date"],
        "shares_date": out["shares_date"]}])
    assert dec["status"] == "unjudged" and dec["reason"] == "etf_price_stale"


def test_r1_auto_target_uses_official_dates_without_live_refresh(monkeypatch):
    """自动目标（盘中可为当天；最新交易日是日历事实）：官方滞后净值可 L4；旧价格只能 unjudged。"""
    import etf_data
    import screen
    from index_universe import IndexInfo
    today = dt.date.today()
    cal = _weekdays(today - dt.timedelta(days=30), today)
    target = max(cal)  # 最新交易日：不晚于当地日期的最近交易日，盘中可为当天
    _pin_trading_days(monkeypatch, {"cn": cal})
    monkeypatch.setattr(etf_data, "_clock",
                        lambda: dt.datetime.combine(today, dt.time(0, 43)))
    for _k in ("IIA_DATA_END", "IIA_DATA_END_CN"):
        monkeypatch.delenv(_k, raising=False)
    monkeypatch.setattr(screen, "RUN_END", None)
    info = IndexInfo(area="cn", code="000300", name="沪深300")
    assert screen._cached_end(info) == target
    base = {
        "trade_date": target.isoformat(),
        "nav_date": (target - dt.timedelta(days=1)).isoformat(),
        "shares_date": target.isoformat(), "volume": 10000, "size_yi": 3.0,
        "fee_complete": True, "premium_pct": 0.5,
        "premium_basis": "official_nav_lagged",
    }
    fresh = etf_data._apply_freshness(dict(base), target, area="cn", code="510300")
    assert fresh["data_fresh"] is True and fresh["tier"] == "L4"
    assert fresh["nav_date_relation"] == "lagged"
    dec = screen._decide_etf([{
        "code": "510300", "size": fresh["size_yi"], "tier": fresh["tier"],
        "data_fresh": fresh["data_fresh"],
        "fresh_reason": fresh.get("fresh_reason", ""),
        "trade_date": fresh["trade_date"], "nav_date": fresh["nav_date"],
        "shares_date": fresh["shares_date"]}])
    assert dec["status"] == "pass"
    # 最大候选停留在旧价格：unjudged，而不是按规模/旧价格否决。
    old_day = (target - dt.timedelta(days=2)).isoformat()
    stale = etf_data._apply_freshness(
        {**base, "trade_date": old_day, "nav_date": old_day, "shares_date": old_day},
        target, area="cn", code="510300")
    assert stale["data_fresh"] is False and stale["tier"] != "L4"
    dec2 = screen._decide_etf([{
        "code": "510300", "size": stale["size_yi"], "tier": stale["tier"],
        "data_fresh": stale["data_fresh"], "fresh_reason": stale["fresh_reason"],
        "trade_date": stale["trade_date"], "nav_date": stale["nav_date"],
        "shares_date": stale["shares_date"]}])
    assert dec2["status"] == "unjudged" and dec2["reason"] == "etf_price_stale"
    for name in ("_refresh_etf_sizes", "_latest_etf_sizes", "_latest_etf_size"):
        assert not hasattr(screen, name), name


def test_r2_default_target_beyond_cache_requests_new_day(monkeypatch):
    import etf_data
    import screen
    from index_universe import IndexInfo
    from stats import criteria_cache
    today = dt.date(2026, 12, 31)
    target = max(d for d in _weekdays(today - dt.timedelta(days=20), today) if d <= today)
    cal_end = max(d for d in _weekdays(today - dt.timedelta(days=30), target) if d <= target - dt.timedelta(days=5))
    cal = [d for d in _weekdays(today - dt.timedelta(days=40), today) if d <= cal_end]
    _pin_trading_days(monkeypatch, {"cn": cal})
    monkeypatch.setattr(etf_data, "_clock",
                        lambda: dt.datetime.combine(today, dt.time(0, 43)))
    _clock = dt.datetime.combine(today, dt.time(0, 43))
    _real_resolve = etf_data.resolve_target_date
    def _resolve(area, requested=None, **kw):
        kw.setdefault("today", today)
        kw.setdefault("now", _clock)
        return _real_resolve(area, requested, **kw)
    monkeypatch.setattr(etf_data, "resolve_target_date", _resolve)
    for _k in ("IIA_DATA_END", "IIA_DATA_END_CN"):
        monkeypatch.delenv(_k, raising=False)
    monkeypatch.setattr(screen, "RUN_END", None)
    info = IndexInfo(area="cn", code="000300", name="沪深300")
    assert screen._cached_end(info) == target
    assert target > cal_end  # 目标已经越过缓存末日，而不是等于缓存日历最后一天
    monkeypatch.setattr(screen, "_tracking_has_etf", lambda info, ds: True)

    class T:
        passed = True

    monkeypatch.setattr(screen, "_pcts", lambda daily, key: (
        {"PE": [0.2], "PB": [0.2], "PS": [0.5]},
        {"PE": [True], "PB": [True], "PS": [True]},
        {"PE": 0.1, "PB": 0.1, "PS": 0.5}))
    monkeypatch.setattr(screen, "_gate_info", lambda seq: {"ready": True})
    monkeypatch.setattr(screen, "_etf_judge", lambda info, ds: {
        "status": "pass", "reason": "", "etfs": [{"code": "510300", "tier": "L4"}],
        "etf": {"code": "510300", "size": 3.0, "tier": "L4", "fee_complete": True,
                "manage_fee": 0.005, "custody_fee": 0.001}})
    monkeypatch.setattr(criteria_cache, "get_or_compute", lambda *a, **k: {
        m: {"c5": {}, "c4": {}, "_c5": T(), "_c4": T()} for m in ("PE", "PB", "PS")})
    monkeypatch.setattr(screen, "c5_financial_growth", lambda *a, **k: {
        "passed": True, "status": "pass", "reason": "", "detail": "ok",
        "metrics": ["PE", "PB"], "parts": {}, "streaks": {},
        "periods": ["2026-06-30", "2026-09-30"]})
    monkeypatch.setattr(screen, "_refresh_actual_attribution", lambda *a, **k: None)

    class DS:
        def __init__(self, degraded):
            self.degraded = degraded
            self.ends = []

        def fetch_fundamental(self, code, start, end, area=None, **k):
            self.ends.append(end)
            last = cal_end if self.degraded else end
            daily = [SimpleNamespace(date=last - dt.timedelta(days=i),
                                     pe=10 + (i % 40), pb=1 + (i % 40) * 0.1,
                                     ps=2 + (i % 40) * 0.2) for i in range(180)][::-1]
            return SimpleNamespace(ok=True, daily=daily, degraded=self.degraded,
                                   reason="401；已降级旧缓存" if self.degraded else "", data=[])

        def fetch_fs(self, *a, **k):
            return SimpleNamespace(ok=True, fin=[object()], data=[],
                                   degraded=False, reason="")

    ok_ds = DS(False)
    row = screen.screen_one(info, ok_ds)
    assert ok_ds.ends == [target]  # 今日 > 缓存末日时请求了下一应有交易日
    assert row.status == "selected" and row.data_end == target.isoformat()
    bad_ds = DS(True)
    row2 = screen.screen_one(info, bad_ds)
    assert bad_ds.ends == [target]
    assert row2.status == "unjudged" and "降级" in row2.fail_reason


def test_r3_distribution_per_market_area_end_keeps_real_dates(monkeypatch, tmp):
    import distribution
    import data_source
    import index_universe as iu
    from stats import distribution_cache
    monkeypatch.setattr(distribution_cache, "load", lambda *a, **k: None)
    monkeypatch.setattr(distribution_cache, "save", lambda *a, **k: None)
    # 本用例聚焦显式历史模式下逐市场指定历史交易日与最新数据日期的区分。
    monkeypatch.setenv("IIA_ATLAS_CHILD", "1")
    monkeypatch.setenv("IIA_DATA_END_CN", "2026-12-16")
    monkeypatch.setenv("IIA_DATA_END_US", "2026-12-15")
    cn_cal = _weekdays(dt.date(2026, 6, 1), dt.date(2026, 12, 16))
    us_cal = _weekdays(dt.date(2026, 6, 1), dt.date(2026, 12, 15))
    _pin_trading_days(monkeypatch, {"cn": cn_cal, "us": us_cal})
    items = [iu.IndexInfo(area="cn", code="000001", name="上证指数"),
             iu.IndexInfo(area="us", code=".INX", name="标普500")]
    monkeypatch.setattr(iu, "get_universe", lambda *a, **k: iu.Universe(
        items, "cache", area_status={"cn": "cache", "hk": "cache", "us": "cache"}))

    def mk_daily(end):
        return [SimpleNamespace(date=end - dt.timedelta(days=260 - i),
                                pe=10 + (i % 40), pb=1 + (i % 40) * 0.1,
                                ps=2 + (i % 40) * 0.2) for i in range(261)]
    d_cn = mk_daily(dt.date(2026, 12, 16))
    d_us = mk_daily(dt.date(2026, 12, 15))

    class FakeDS:
        def __init__(self, *a, **k):
            pass

        def fetch_fundamental(self, code, start, end, area=None, **k):
            return SimpleNamespace(ok=True, daily=(d_cn if area == "cn" else d_us),
                                   data=[], degraded=False, reason="")

    monkeypatch.setattr(data_source, "DataSource", FakeDS)
    out = tmp / "dist_r3"
    rc = distribution.main(["--distribution-only", "--codes", "000001,.INX",
                            "--out", str(out), "--workers", "1"])
    assert rc == 0, rc
    failures = json.loads((out / "failures.json").read_text(encoding="utf-8"))
    assert failures == []
    manifest = json.loads((out / "number_manifest.json").read_text(encoding="utf-8"))
    assert manifest["date"] == "2026-12-16" and manifest["loaded"] == 2
    csv_lines = (out / "distribution_PE.csv").read_text(encoding="utf-8-sig").splitlines()
    assert csv_lines[-1].split(",")[0] == "2026-12-16"
    md = (out / "report.md").read_text(encoding="utf-8")
    assert "A股（1）指定历史交易日 2026-12-16" in md and "美股（1）指定历史交易日 2026-12-15" in md
    html_files = list(out.glob("估值分布_*.html"))
    assert html_files
    html = html_files[0].read_text(encoding="utf-8")
    assert "A股（1）指定历史交易日 2026-12-16" in html and "美股（1）指定历史交易日 2026-12-15" in html


def test_r4_resume_old_selected_invalidated_by_etf_metric_change(monkeypatch, tmp):
    import etf_data
    import screen
    import index_universe as iu
    import data_source
    today = dt.date.today()
    target = max(d for d in _weekdays(today - dt.timedelta(days=20), today) if d <= today)
    cal = _weekdays(today - dt.timedelta(days=40), target)
    _pin_trading_days(monkeypatch, {"cn": cal})
    monkeypatch.setattr(etf_data, "_clock",
                        lambda: dt.datetime.combine(today, dt.time(0, 43)))
    monkeypatch.setattr(etf_data, "CACHE", tmp / "etf_metrics")
    (tmp / "etf_metrics").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("IIA_ATLAS_CHILD", "1")
    for _k in ("IIA_DATA_END", "IIA_DATA_END_CN"):
        monkeypatch.delenv(_k, raising=False)
    monkeypatch.setattr(screen, "RUN_END", None)
    monkeypatch.setattr(screen, "CACHE_DIR", tmp / "screen_cache")
    monkeypatch.setattr(screen, "ETF_CACHE_DIR", tmp / "etf_cache")
    info = iu.IndexInfo(area="cn", code="000300", name="沪深300")
    monkeypatch.setattr(iu, "get_universe", lambda *a, **k: iu.Universe(
        [iu.IndexInfo(area="cn", code="000300", name="沪深300")], "cache",
        area_status={"cn": "cache", "hk": "cache", "us": "cache"}))
    monkeypatch.setattr(data_source, "DataSource", lambda *a, **k: SimpleNamespace())
    monkeypatch.setattr(data_source, "_cache_path",
                        lambda kind, area, code: tmp / "ds_cache" / kind / area / f"{code}.json")
    metric_file = tmp / "etf_metrics" / f"510300_{target.isoformat()}.json"
    metric_body = {"tier": "L4", "size_yi": 3.0, "trade_date": target.isoformat(),
                   "shares_date": target.isoformat(), "nav_date": target.isoformat(),
                   "data_fresh": True, "premium_basis": "official_nav_same_day"}
    metric_file.write_text(json.dumps({
        "saved": dt.datetime.now().isoformat(),
        "data": metric_body}), encoding="utf-8")
    old_row = screen.Row(
        area="cn", code="000300", name="沪深300", status="selected",
        data_end=target.isoformat(), a_speed=0.01, low_metrics=["PE"],
        etf={"code": "510300", "name": "300ETF", "size": 3.0, "size_yi": 3.0,
             "shares": 1.5e8, "shares_date": target.isoformat(),
             "trade_date": target.isoformat(), "nav_date": target.isoformat(),
             "expected_trade_date": target.isoformat(), "data_fresh": True,
             "premium_basis": "official_nav_same_day",
             "tier": "L4", "fee_complete": True, "manage_fee": 0.005,
             "custody_fee": 0.001})
    screen._write_cache(info, old_row)
    # ETF 指标缓存变化（内容/TTL 状态）：旧 resume 行缓存必须失效。
    metric_file.write_text(json.dumps({
        "saved": dt.datetime.now().isoformat(),
        "data": {**metric_body, "size_yi": 3.5, "tier": "L4"}}), encoding="utf-8")
    calls = {"screen_one": 0}
    fresh_etf = {"code": "510300", "name": "300ETF", "size": 3.5,
                 "size_yi": 3.5, "shares": 1.5e8, "shares_date": target.isoformat(),
                 "trade_date": target.isoformat(), "nav_date": target.isoformat(),
                 "expected_trade_date": target.isoformat(), "data_fresh": True,
                 "premium_basis": "official_nav_same_day",
                 "tier": "L4", "fee_complete": True, "manage_fee": 0.005,
                 "custody_fee": 0.001}

    def fake_one(info, ds):
        calls["screen_one"] += 1
        return screen.Row(area="cn", code="000300", name="沪深300",
                          status="selected", data_end=target.isoformat(),
                          a_speed=0.01, low_metrics=["PE"], etf=dict(fresh_etf))

    monkeypatch.setattr(screen, "screen_one", fake_one)
    # v399：重取后不再有收尾实时规模刷新，也不得改写官方 shares_date/size。
    for name in ("_refresh_etf_sizes", "_latest_etf_sizes", "_latest_etf_size"):
        assert not hasattr(screen, name), name
    out = tmp / "out_resume"
    rc = screen.main(["--screen-only", "--codes", "000300", "--resume",
                      "--out", str(out)])
    assert rc == 0, rc
    assert calls["screen_one"] == 1
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    row = data["rows"][0]
    assert row["status"] == "selected" and row["etf"]["size"] == 3.5
    assert row["etf"]["shares_date"] == target.isoformat()
    cache_obj = json.loads(screen._cache_path(info).read_text(encoding="utf-8"))
    assert "cache_sig" in cache_obj
    assert cache_obj["row"]["etf"]["shares_date"] == target.isoformat()
    assert cache_obj["row"]["etf"]["size"] == 3.5
    # 成功重取覆盖旧行后，下一次 resume 可正常复用（不会永久失效）。
    calls["screen_one"] = 0
    rc2 = screen.main(["--screen-only", "--codes", "000300", "--resume",
                       "--out", str(out)])
    assert rc2 == 0 and calls["screen_one"] == 0


def test_r4_atlas_ignores_orphan_expired_etf_cache_for_current_target(monkeypatch, tmp):
    import atlas, snapshot
    import etf_data
    import report_identity, report_verify
    monkeypatch.setattr(atlas, "BASE", tmp)
    (tmp / "VERSION").write_text("395", encoding="utf-8")
    etf_dir = tmp / "cache" / "etf_metrics" / etf_data.CACHE.name
    etf_dir.mkdir(parents=True, exist_ok=True)
    today = dt.date.today()
    target = today
    fresh = etf_dir / f"510300_{today.isoformat()}.json"
    orphan_date = (today - dt.timedelta(days=15)).isoformat()
    orphan = etf_dir / f"159999_{orphan_date}.json"
    fresh.write_text(json.dumps({"saved": dt.datetime.now().isoformat(),
                                 "data": {"tier": "L4"}}), encoding="utf-8")
    orphan.write_text(json.dumps({"saved": (dt.datetime.now() - dt.timedelta(hours=13)).isoformat(),
                                  "data": {"tier": "L4"}}), encoding="utf-8")
    assert atlas._etf_metrics_expired({"cn": target}) is False
    assert atlas._etf_metrics_expired() is False
    # 构造匹配当前指纹的缓存报告，main 无 refresh 应复用成功而不是被孤儿阻塞。
    iso = today.isoformat()
    dname = f"{today:%Y%m%d}"
    scr = tmp / "reports_screen" / dname
    dist = tmp / "reports_distribution" / dname
    _write_custom_screen_run(scr, "bid-orphan", iso, total=100, unjudged=0)
    _write_dist_run(dist, "bid-orphan", iso)
    out = tmp / "out_orphan"
    out.mkdir(parents=True, exist_ok=True)
    fp = atlas._cache_fingerprint()
    ident = report_identity.with_build_id(report_identity.build_identity(
        tmp, {"cn": target}, fp))
    (out / ".atlas_meta.json").write_text(json.dumps({
        "version": "395", "build_id": ident["build_id"], "trigger": "选指",
        "fingerprint": fp, "reuse_identity": ident,
        "conservative_data_end_by_area": {"cn": iso}}), encoding="utf-8")
    monkeypatch.setattr(report_verify, "verify_sealed_light",
                        lambda *a, **k: {"ok": True, "integrity_ok": True,
                                         "anchor_state": "unanchored",
                                         "delivery_state": "sealed_unanchored"})

    def _detect(*a, **k):
        snapshot.LAST_PROBE_UNCONFIRMED.clear()
        return {"cn": target}

    monkeypatch.setattr(snapshot, "detect_targets", _detect)
    monkeypatch.setattr(snapshot, "warm_daily",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("复用不应预热")))
    assert atlas.main(["选指", "--out", str(out)]) == 0
    # 当前目标文件过期才失效
    fresh.write_text(json.dumps({"saved": (dt.datetime.now() - dt.timedelta(hours=13)).isoformat(),
                                 "data": {"tier": "L4"}}), encoding="utf-8")
    assert atlas._etf_metrics_expired({"cn": target}) is True


def test_r5_short_fresh_cache_triggers_live_and_large_shrink_rejected(monkeypatch, tmp):
    import index_universe as iu
    import data_source as ds
    monkeypatch.setattr(iu.config, "read_token", lambda: "tok")
    now = dt.date.today().isoformat()

    # 1) 新鲜短缓存 468/36/1：必须尝试 live 并成功恢复 520。
    monkeypatch.setattr(iu, "CACHE_DIR", tmp / "u1")
    (tmp / "u1").mkdir(parents=True, exist_ok=True)
    for area, n in (("cn", 468), ("hk", 36), ("us", 1)):
        (tmp / "u1" / f"{area}.json").write_text(json.dumps({
            "fetched_at": now, "data": _fake_universe_rows(area, n)}), encoding="utf-8")
    calls = []

    def fake_req(url, payload):
        calls.append(url)
        if url.endswith("cn/index"):
            return {"data": _fake_universe_rows("cn", 520)}
        if url.endswith("hk/index"):
            return {"data": _fake_universe_rows("hk", 36)}
        return {"data": _fake_universe_rows("us", 1)}

    monkeypatch.setattr(ds, "_request_with_retry", fake_req)
    items, source, status, errors = iu.fetch_universe_detailed(force=False)
    assert any("cn/index" in c for c in calls)
    assert source == "live" and status["cn"] == "live" and len(items) == 557
    payload = json.loads((tmp / "u1" / "cn.json").read_text(encoding="utf-8"))
    assert payload.get("complete") is True and len(payload["data"]) == 520
    assert iu.validate_full_universe(
        iu.Universe(items, source, area_status=status)) == []

    # 2) live 仍短 468/33/1：拒绝并保留诊断，不覆盖缓存。
    def short_req(url, payload):
        if url.endswith("cn/index"):
            return {"data": _fake_universe_rows("cn", 468)}
        if url.endswith("hk/index"):
            return {"data": _fake_universe_rows("hk", 33)}
        return {"data": _fake_universe_rows("us", 1)}

    monkeypatch.setattr(iu, "CACHE_DIR", tmp / "u2")
    monkeypatch.setattr(ds, "_request_with_retry", short_req)
    items2, source2, status2, errors2 = iu.fetch_universe_detailed(force=True)
    assert source2 == "partial"
    assert status2["cn"] == "short" and status2["hk"] == "short"
    assert "覆盖不足" in errors2["cn"] and "覆盖不足" in errors2["hk"]
    assert not (tmp / "u2" / "cn.json").exists()
    probs2 = iu.validate_full_universe(iu.Universe(items2, source2, area_status=status2))
    assert any("低于完整覆盖基线" in p and "市场 cn" in p for p in probs2)
    assert any("低于完整覆盖基线" in p and "市场 hk" in p for p in probs2)


def test_r5_legal_small_shrink_live_accepted_and_cached(monkeypatch, tmp):
    import index_universe as iu
    import data_source as ds
    monkeypatch.setattr(iu, "CACHE_DIR", tmp / "u_shrink")
    monkeypatch.setattr(iu.config, "read_token", lambda: "tok")

    def req(url, payload):
        if url.endswith("cn/index"):
            return {"data": _fake_universe_rows("cn", 519)}
        if url.endswith("hk/index"):
            return {"data": _fake_universe_rows("hk", 35)}
        return {"data": _fake_universe_rows("us", 1)}

    monkeypatch.setattr(ds, "_request_with_retry", req)
    items, source, status, errors = iu.fetch_universe_detailed(force=True)
    assert source == "live"
    assert sum(1 for it in items if it.area == "cn") == 519
    assert sum(1 for it in items if it.area == "hk") == 35
    assert "覆盖缩减已记录：520->519" in errors["cn"]
    assert "覆盖缩减已记录：36->35" in errors["hk"]
    assert iu.validate_full_universe(
        iu.Universe(items, source, area_status=status, area_errors=errors)) == []
    # H-03：缩减不改写高水位；下一次无 force 缓存 519/35 低于高水位仍必须 live 复核，
    # 复核仍为 519/35（当次合法小幅缩减）才再次接受，validate 继续以高水位为参考。
    assert iu._known_full_baseline()["cn"] == 520
    assert iu._known_full_baseline()["hk"] == 36
    items2, source2, status2, errors2 = iu.fetch_universe_detailed(force=False)
    assert source2 == "live" and len(items2) == 519 + 35 + 1
    assert "覆盖缩减已记录：520->519" in errors2["cn"]
    assert iu.validate_full_universe(
        iu.Universe(items2, source2, area_status=status2, area_errors=errors2)) == []


def test_r6_child_writes_etf_cache_all_artifacts_share_build_id(monkeypatch, tmp):
    import atlas, snapshot
    import etf_data
    today = dt.date.today()
    iso = today.isoformat()
    dname = f"{today:%Y%m%d}"
    monkeypatch.setattr(atlas, "BASE", tmp)
    (tmp / "VERSION").write_text("395", encoding="utf-8")
    monkeypatch.setattr(snapshot, "detect_targets", lambda *a, **k: {"cn": today})
    monkeypatch.setattr(snapshot, "warm_daily", lambda *a, **k: {})
    monkeypatch.setattr(atlas.build_id, "compute", lambda targets, fp, *a, **k: (
        "bid-" + str(fp)[:10] + "-" +
        ",".join(f"{k}:{v}" for k, v in sorted((targets or {}).items()))))
    scr = tmp / "reports_screen" / dname
    dist = tmp / "reports_distribution" / dname
    out = tmp / "out_r6"
    state = {}

    def fake_parallel(*a, **k):
        state["fp_before"] = atlas._cache_fingerprint()
        bid = os.environ["IIA_BUILD_ID"]
        state["child_bid"] = bid
        _write_screen_run(scr, bid, iso)
        _write_dist_run(dist, bid, iso)
        # 子进程运行期间写 ETF 指标缓存 -> 磁盘当前指纹变化。
        etf_dir = tmp / "cache" / "etf_metrics" / etf_data.CACHE.name
        etf_dir.mkdir(parents=True, exist_ok=True)
        (etf_dir / "510300_2026-12-16.json").write_text(json.dumps({
            "saved": dt.datetime.now().isoformat(),
            "data": {"tier": "L4", "size_yi": 3.0, "data_fresh": True,
                     "shares_date": "2026-12-16", "nav_date": "2026-12-16",
                     "trade_date": "2026-12-16"}}), encoding="utf-8")
        return (0, 0)

    monkeypatch.setattr(atlas, "_run_parallel", fake_parallel)
    assert atlas.main(["选指", "--out", str(out)]) == 0
    meta = json.loads((out / ".atlas_meta.json").read_text(encoding="utf-8"))
    atlas_bi = json.loads((out / "build_info.json").read_text(encoding="utf-8"))
    scr_res = json.loads((scr / "results.json").read_text(encoding="utf-8"))
    scr_bi = json.loads((scr / "build_info.json").read_text(encoding="utf-8"))
    dist_bi = json.loads((dist / "build_info.json").read_text(encoding="utf-8"))
    bid = state["child_bid"]
    assert meta["build_id"] == bid == atlas_bi["build_id"]
    assert scr_res["build_id"] == bid == scr_bi["build_id"] == dist_bi["build_id"]
    # v487：复用身份记录子进程运行结束后的最终数据指纹（子进程期间写入的
    # ETF/财务缓存属于本次报告实际使用的数据），build_id 仍与子报告一致。
    assert meta["fingerprint"] == atlas._cache_fingerprint()
    assert "build_id" not in meta["reuse_identity"]
    combined = (out / f"估值分布与选指报告_{iso}.html").read_text(encoding="utf-8")
    assert bid in combined
    # 报告封签后数据缓存再变化：下一次不加 refresh 必须重算，不能静默复用。
    etf_file = tmp / "cache" / "etf_metrics" / etf_data.CACHE.name / "510300_2026-12-16.json"
    etf_file.write_text(json.dumps({
        "saved": dt.datetime.now().isoformat(),
        "data": {"tier": "L4", "size_yi": 4.0, "data_fresh": True,
                 "shares_date": "2026-12-16", "nav_date": "2026-12-16",
                 "trade_date": "2026-12-16"}}), encoding="utf-8")
    assert atlas._cache_fingerprint() != meta["fingerprint"]
    state["calls"] = 0

    def fake_parallel2(*a, **k):
        state["calls"] += 1
        bid2 = os.environ["IIA_BUILD_ID"]
        _write_screen_run(scr, bid2, iso)
        _write_dist_run(dist, bid2, iso)
        return (0, 0)

    monkeypatch.setattr(atlas, "_run_parallel", fake_parallel2)
    assert atlas.main(["选指", "--out", str(out)]) == 0
    assert state["calls"] == 1


# ===================================================== residual3 (S1/S2)


def test_s1_holiday_target_when_cached_calendar_ends_before_holiday():
    import etf_data
    cal = _weekdays(dt.date(2026, 9, 1), dt.date(2026, 9, 30))
    today = dt.date(2026, 10, 7)
    # 测试时钟固定为市场本地时区，避免宿主机为 UTC 时把北京时间盘前误算成盘后。
    cst = dt.timezone(dt.timedelta(hours=8))
    # 真实周中假期当天：缓存日历只到 09-30，没有任何未来日期可“证明”假期。
    assert etf_data.resolve_target_date(
        "cn", None, today=today, dates=cal,
        now=dt.datetime(2026, 10, 7, 10, 0, tzinfo=cst)) == dt.date(2026, 9, 30)
    assert etf_data.resolve_target_date(
        "cn", None, today=today, dates=cal,
        now=dt.datetime(2026, 10, 7, 17, 0, tzinfo=cst)) == dt.date(2026, 9, 30)
    # 节后首日（10-08 已是新交易日，盘前也可作为最新交易日）。
    assert etf_data.resolve_target_date(
        "cn", None, today=dt.date(2026, 10, 8), dates=cal,
        now=dt.datetime(2026, 10, 8, 10, 0, tzinfo=cst)) == dt.date(2026, 10, 8)
    # 普通新交易日按日历推进到当地日期当天，不被缓存末日冻结，也不等 live probe。
    cal_new = _weekdays(dt.date(2026, 11, 2), dt.date(2026, 12, 15))
    assert etf_data.resolve_target_date(
        "cn", None, today=dt.date(2026, 12, 17), dates=cal_new,
        now=dt.datetime(2026, 12, 17, 0, 43, tzinfo=cst)) == dt.date(2026, 12, 17)
    probe_calls = []
    assert etf_data.resolve_target_date(
        "cn", None, today=today, dates=cal,
        now=dt.datetime(2026, 10, 7, 10, 0, tzinfo=cst),
        probe=lambda area, cand: (probe_calls.append((area, cand)) or dt.date(2026, 9, 30))
    ) == dt.date(2026, 9, 30)
    assert probe_calls == []  # 已知休市由休市目录直接回退，不再依赖 probe
    assert etf_data.resolve_target_date(
        "cn", None, today=dt.date(2026, 12, 17), dates=cal_new,
        now=dt.datetime(2026, 12, 17, 0, 43, tzinfo=cst),
        probe=lambda area, cand: dt.date(2026, 12, 16)) == dt.date(2026, 12, 17)
    # 探测失败但属于已知休市：仍回退节前日；非休市则按待确认交易日保守尝试。
    assert etf_data.resolve_target_date(
        "cn", None, today=today, dates=cal,
        now=dt.datetime(2026, 10, 7, 17, 0, tzinfo=cst),
        probe=lambda area, cand: None) == dt.date(2026, 9, 30)


def _run_s1_screen_main_case(monkeypatch, tmp, today, now, cache_end, data_last, expected):
    import etf_data, screen, data_source
    import index_universe as iu
    from stats import criteria_cache
    orig_date = dt.date

    class FakeDate(orig_date):
        @classmethod
        def today(cls):
            return orig_date(today.year, today.month, today.day)

    monkeypatch.setattr(dt, "date", FakeDate)
    cal = _weekdays(today - dt.timedelta(days=60), cache_end)
    _pin_trading_days(monkeypatch, {"cn": cal})
    monkeypatch.setattr(etf_data, "_clock", lambda: now)
    for _k in ("IIA_DATA_END", "IIA_DATA_END_CN"):
        monkeypatch.delenv(_k, raising=False)
    monkeypatch.setattr(screen, "RUN_END", None)
    monkeypatch.setattr(iu, "get_universe", lambda *a, **k: iu.Universe(
        [iu.IndexInfo(area="cn", code="000300", name="沪深300")], "cache",
        area_status={"cn": "cache", "hk": "cache", "us": "cache"}))
    monkeypatch.setattr(screen, "_tracking_has_etf", lambda info, ds: True)

    class T:
        passed = True

    monkeypatch.setattr(screen, "_pcts", lambda daily, key: (
        {"PE": [0.2], "PB": [0.2], "PS": [0.5]},
        {"PE": [True], "PB": [True], "PS": [True]},
        {"PE": 0.1, "PB": 0.1, "PS": 0.5}))
    monkeypatch.setattr(screen, "_gate_info", lambda seq: {"ready": True})
    monkeypatch.setattr(screen, "_etf_judge", lambda info, ds: {
        "status": "pass", "reason": "", "etfs": [{"code": "510300", "tier": "L4"}],
        "etf": {"code": "510300", "size": 3.0, "tier": "L4", "fee_complete": True,
                "manage_fee": 0.005, "custody_fee": 0.001}})
    monkeypatch.setattr(criteria_cache, "get_or_compute", lambda *a, **k: {
        m: {"c5": {}, "c4": {}, "_c5": T(), "_c4": T()} for m in ("PE", "PB", "PS")})
    monkeypatch.setattr(screen, "c5_financial_growth", lambda *a, **k: {
        "passed": True, "status": "pass", "reason": "", "detail": "ok",
        "metrics": ["PE", "PB"], "parts": {}, "streaks": {},
        "periods": ["2026-06-30", "2026-09-30"]})
    monkeypatch.setattr(screen, "_refresh_actual_attribution", lambda *a, **k: None)
    instances = []

    class FakeDS:
        def __init__(self, *a, **k):
            self.calls = []
            instances.append(self)

        def fetch_fundamental(self, code, start, end, area=None, **k):
            self.calls.append((code, end))
            daily = [SimpleNamespace(date=data_last - dt.timedelta(days=i),
                                     pe=10 + (i % 40), pb=1 + (i % 40) * 0.1,
                                     ps=2 + (i % 40) * 0.2) for i in range(180)][::-1]
            return SimpleNamespace(ok=True, daily=daily, degraded=False, reason="", data=[])

        def fetch_fs(self, *a, **k):
            return SimpleNamespace(ok=True, fin=[object()], data=[],
                                   degraded=False, reason="")

    monkeypatch.setattr(data_source, "DataSource", FakeDS)
    # v399：screen.main 不再有收尾实时规模刷新；selected 行直接来自 screen_one。
    assert not hasattr(screen, "_latest_etf_sizes")
    assert not hasattr(screen, "_refresh_etf_sizes")
    out = tmp / f"out_{today:%m%d}"
    rc = screen.main(["--screen-only", "--codes", "000300", "--out", str(out)])
    assert rc == 0, rc
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    row = data["rows"][0]
    assert row["status"] == "selected"
    assert row["data_end"] == expected.isoformat()
    # 入口 probe 确实请求了日历解析出的候选目标，不把已确认假日本身当目标、
    # 不冻结缓存末日。
    assert instances and instances[0].calls
    return instances[0].calls


def test_s1_screen_main_holiday_and_new_day_use_probe(monkeypatch, tmp):
    cst = dt.timezone(dt.timedelta(hours=8))
    calls_holiday = _run_s1_screen_main_case(
        monkeypatch, tmp, dt.date(2026, 10, 7),
        dt.datetime(2026, 10, 7, 17, 0, tzinfo=cst), dt.date(2026, 9, 30),
        dt.date(2026, 9, 30), dt.date(2026, 9, 30))
    assert not any(end == dt.date(2026, 10, 7) for _code, end in calls_holiday)
    assert any(end == dt.date(2026, 9, 30) for _code, end in calls_holiday)
    calls_new = _run_s1_screen_main_case(
        monkeypatch, tmp, dt.date(2026, 12, 17),
        dt.datetime(2026, 12, 17, 0, 43, tzinfo=cst), dt.date(2026, 12, 16),
        dt.date(2026, 12, 16), dt.date(2026, 12, 16))
    # 盘中可为当天：最新交易日=T=12-17；数据12-16为T-1允许，probe尝试候选当天。
    assert any(end == dt.date(2026, 12, 17) for _code, end in calls_new)


def test_s1_distribution_main_holiday_uses_probe_target(monkeypatch, tmp):
    import etf_data, distribution, data_source
    import index_universe as iu
    from stats import distribution_cache
    today = dt.date(2026, 10, 7)
    orig_date = dt.date

    class FakeDate(orig_date):
        @classmethod
        def today(cls):
            return orig_date(2026, 10, 7)

    monkeypatch.setattr(dt, "date", FakeDate)
    cal = _weekdays(dt.date(2026, 7, 1), dt.date(2026, 9, 30))
    _pin_trading_days(monkeypatch, {"cn": cal})
    cst = dt.timezone(dt.timedelta(hours=8))
    monkeypatch.setattr(etf_data, "_clock", lambda: dt.datetime(2026, 10, 7, 17, 0, tzinfo=cst))
    for _k in ("IIA_DATA_END", "IIA_DATA_END_CN"):
        monkeypatch.delenv(_k, raising=False)
    monkeypatch.setattr(distribution_cache, "load", lambda *a, **k: None)
    monkeypatch.setattr(distribution_cache, "save", lambda *a, **k: None)
    monkeypatch.setenv("IIA_ATLAS_CHILD", "1")
    items = [iu.IndexInfo(area="cn", code="000001", name="上证指数",
                          launch_date="2010-01-01")]
    monkeypatch.setattr(iu, "get_universe", lambda *a, **k: iu.Universe(
        items, "cache", area_status={"cn": "cache", "hk": "cache", "us": "cache"}))
    last = dt.date(2026, 9, 30)

    class FakeDS:
        calls = []

        def __init__(self, *a, **k):
            pass

        def fetch_fundamental(self, code, start, end, area=None, **k):
            FakeDS.calls.append((code, end))
            daily = [SimpleNamespace(date=last - dt.timedelta(days=260 - i),
                                     pe=10 + (i % 40), pb=1 + (i % 40) * 0.1,
                                     ps=2 + (i % 40) * 0.2) for i in range(261)]
            return SimpleNamespace(ok=True, daily=daily, data=[], degraded=False, reason="")

    monkeypatch.setattr(data_source, "DataSource", FakeDS)
    out = tmp / "dist_holiday"
    rc = distribution.main(["--distribution-only", "--codes", "000001",
                            "--out", str(out), "--workers", "1"])
    assert rc == 0, rc
    manifest = json.loads((out / "number_manifest.json").read_text(encoding="utf-8"))
    assert manifest["date"] == "2026-09-30" and manifest["loaded"] == 1
    assert manifest["failures"] == []
    md = (out / "report.md").read_text(encoding="utf-8")
    assert "2026-09-30" in md
    assert not any(end == dt.date(2026, 10, 7) for _code, end in FakeDS.calls)
    assert any(code == "000001" and end == dt.date(2026, 9, 30)
               for code, end in FakeDS.calls)


def test_s2_market_clock_falls_back_without_tzdata(monkeypatch):
    import sys
    import etf_data
    monkeypatch.setitem(sys.modules, "zoneinfo", None)
    utc = dt.datetime(2026, 12, 17, 8, 0, tzinfo=dt.timezone.utc)
    # CN 16:00 已收盘；US 当地 03:00 仍在盘中（EST UTC-5）。
    assert etf_data._market_clock("cn", dt.date(2026, 12, 17), utc) == (
        dt.date(2026, 12, 17), False)
    assert etf_data._market_clock("hk", dt.date(2026, 12, 17), utc) == (
        dt.date(2026, 12, 17), False)
    assert etf_data._market_clock("us", dt.date(2026, 12, 17), utc) == (
        dt.date(2026, 12, 17), True)
    # 夏令时 UTC-4：2026-07-01 20:00 UTC = 16:00 EDT，恰好收盘（非盘前）。
    summer = dt.datetime(2026, 7, 1, 20, 0, tzinfo=dt.timezone.utc)
    assert etf_data._market_clock("us", dt.date(2026, 7, 1), summer) == (
        dt.date(2026, 7, 1), False)


def test_s2_requirements_declares_tzdata():
    req = (pathlib.Path(__file__).resolve().parent.parent / "requirements.txt").read_text(encoding="utf-8")
    assert "tzdata>=2024.1" in req


# ===================================================== v395 复审 (H-01..H-04 / M-01..M-05 / 低15)


def _fresh_row_for(target, *, code="510300", size=3.0):
    import screen
    _d = target.isoformat()
    return screen.Row(
        area="cn", code="000300", name="沪深300", status="selected",
        data_end=_d, a_speed=0.01, low_metrics=["PE"],
        etf={"code": code, "name": "300ETF", "size": size, "size_yi": size,
             "shares": 1.5e8, "shares_date": _d, "trade_date": _d, "nav_date": _d,
             "expected_trade_date": _d, "data_fresh": True,
             "tier": "L4", "fee_complete": True, "volume": 10000, "amount": 21000.0,
             "premium_pct": 0.0, "premium_basis": "official_nav_same_day",
             "premium_reason": "official_nav"})


def test_h01_atlas_auto_target_env_still_pins_child_screen(monkeypatch, tmp):
    """真实 atlas 自动目标(前日)路径：子 screen 仍拿到检测目标；无实时规模刷新。"""
    import atlas, snapshot, screen
    today = dt.date.today()
    target = max(d for d in _weekdays(today - dt.timedelta(days=20), today) if d < today)
    _pin_trading_days(monkeypatch, {"cn": _weekdays(today - dt.timedelta(days=40), today)})
    monkeypatch.setattr(atlas, "BASE", tmp)
    (tmp / "VERSION").write_text("395", encoding="utf-8")
    monkeypatch.setattr(atlas.build_id, "compute", lambda *a, **k: "bid-h01")
    monkeypatch.setattr(snapshot, "detect_targets", lambda *a, **k: {"cn": target})
    monkeypatch.setattr(snapshot, "warm_daily", lambda *a, **k: {})
    iso = today.isoformat()
    dname = f"{today:%Y%m%d}"
    scr = tmp / "reports_screen" / dname
    dist = tmp / "reports_distribution" / dname
    out = tmp / "out_h01"
    seen = {}

    def fake_parallel(*a, **k):
        seen["env_target"] = os.environ.get("IIA_DATA_END_CN")
        seen["auto_flag"] = os.environ.get("IIA_TARGETS_FROM_AUTO")
        bid = os.environ["IIA_BUILD_ID"]
        _write_screen_run(scr, bid, iso)
        _write_dist_run(dist, bid, iso)
        old_run, old_targets = screen.RUN_END, dict(screen.AREA_TARGETS)
        screen.RUN_END = None
        screen.AREA_TARGETS.clear()
        try:
            from index_universe import IndexInfo
            seen["child_target"] = screen._cached_end(
                IndexInfo(area="cn", code="000300", name="沪深300"))
            for name, over in (
                    ("missing", {"data_fresh": False, "fresh_reason": "官方份额缺失"}),
                    ("small", {"size": 1.5, "tier": "L3", "data_fresh": True}),
                    ("stale", {"data_fresh": False, "fresh_reason": "旧价格",
                               "trade_date": "2025-01-01"}),
                    ("fresh", {"data_fresh": True, "tier": "L4"})):
                cand = _etf_dec(code="510300", size=3.0, tier="L4")
                cand.update(over)
                dec = screen._decide_etf([cand])
                seen[name] = (dec["status"], dec["reason"])
        finally:
            screen.RUN_END = old_run
            screen.AREA_TARGETS.clear()
            screen.AREA_TARGETS.update(old_targets)
        return (0, 0)

    monkeypatch.setattr(atlas, "_run_parallel", fake_parallel)
    rc = atlas.main(["选指", "--out", str(out)])
    assert rc == 0, rc
    assert seen["auto_flag"] == "1"
    assert seen["env_target"] == target.isoformat()
    assert seen["child_target"] == target
    assert seen["missing"][0] == "unjudged"
    assert seen["small"] == ("reject", "size_below_2yi")
    assert seen["stale"] == ("unjudged", "etf_price_stale")
    assert seen["fresh"][0] == "pass"
    for name in ("_refresh_etf_sizes", "_latest_etf_sizes", "_latest_etf_size"):
        assert not hasattr(screen, name), name
    assert os.environ.get("IIA_TARGETS_FROM_AUTO") is None


def test_h01_explicit_historical_fee_lookup_not_treated_as_current(monkeypatch):
    import screen, etf_data
    today = dt.date.today()
    target = max(d for d in _weekdays(today - dt.timedelta(days=20), today) if d < today)
    hist = target - dt.timedelta(days=3)
    cal = _weekdays(today - dt.timedelta(days=40), today)
    _pin_trading_days(monkeypatch, {"cn": cal})
    monkeypatch.setattr(etf_data, "_clock",
                        lambda: dt.datetime.combine(today, dt.time(0, 43)))
    monkeypatch.delenv("IIA_TARGETS_FROM_AUTO", raising=False)
    monkeypatch.setenv("IIA_DATA_END_CN", target.isoformat())
    monkeypatch.setattr(screen, "RUN_END", None)
    monkeypatch.setattr(screen, "AREA_TARGETS", {})
    # 显式历史 as_of < 当前目标：当前无日期费率缓存/页面费率不可用。
    monkeypatch.setattr(screen, "_read_etf_cache",
                        lambda code: (_ for _ in ()).throw(
                            AssertionError("历史 as_of 不应读取当前无日期费率缓存")))
    monkeypatch.setattr(screen, "_http_text",
                        lambda url: (_ for _ in ()).throw(
                            AssertionError("历史 as_of 不应抓当前费率页面")))
    rec = screen._fetch_fund_info("510300", as_of=hist.isoformat(), area="cn")
    assert rec["source"] == "historical-unavailable"
    assert rec.get("fee") is None and rec.get("size") is None
    assert rec.get("fee_complete") is False


def test_h02_decide_freshness_checked_before_any_definite_reject():
    import screen
    # stale 小规模（1.5亿）不得按规模确定否决；stale 的各 tier 都只能 unresolved。
    for tier in ("L4", "L3", "L2", "L1", "L4-unverified"):
        r = screen._decide_etf([_etf_dec(code="s", size=1.5, tier=tier,
                                          data_fresh=False)])
        assert r["status"] == "unjudged", (tier, r)
        assert r["reason"] == "etf_price_stale"
    r = screen._decide_etf([_etf_dec(code="s", size=1.5, tier="L3",
                                      fresh_reason="ETF行情未达最近交易日")])
    assert r["status"] == "unjudged" and r["reason"] == "etf_price_stale"
    # 缺 trade_date / shares_date / nav_date（即使 data_fresh=True/规模小）同样 unresolved。
    for key in ("trade_date", "shares_date", "nav_date"):
        r = screen._decide_etf([_etf_dec(code="s", size=1.5, tier="L4", **{key: ""})])
        assert r["status"] == "unjudged" and r["reason"] == "etf_price_stale", key
    # 新鲜小规模 1.5 按规则 reject；新鲜 L2 折溢价 reject。
    r = screen._decide_etf([_etf_dec(code="s", size=1.5, tier="L4")])
    assert r["status"] == "reject" and r["reason"] == "size_below_2yi"
    r = screen._decide_etf([_etf_dec(code="p", size=10.0, tier="L2")])
    assert r["status"] == "reject" and r["reason"] == "etf_premium_over_5"
    # stale 折溢价/停牌/大规模也全部 unresolved（不能漏到 definite）。
    for tier, reason in (("L2", "etf_premium_over_5"), ("L1", "etf_not_tradable"),
                         ("L3", "size_below_2yi")):
        r = screen._decide_etf([_etf_dec(code="x", size=10.0, tier=tier,
                                          data_fresh=False)])
        assert r["status"] == "unjudged" and r["reason"] == "etf_price_stale", (tier, reason, r)


def test_h03_baseline_high_watermark_stops_cumulative_shrink(monkeypatch, tmp):
    import index_universe as iu
    import data_source as ds
    monkeypatch.setattr(iu, "CACHE_DIR", tmp / "universe_hi")
    monkeypatch.setattr(iu.config, "read_token", lambda: "tok")
    state = {"cn": 520}

    def req(url, payload):
        if url.endswith("cn/index"):
            return {"data": _fake_universe_rows("cn", state["cn"])}
        if url.endswith("hk/index"):
            return {"data": _fake_universe_rows("hk", 36)}
        return {"data": _fake_universe_rows("us", 1)}

    monkeypatch.setattr(ds, "_request_with_retry", req)
    items, source, status, errors = iu.fetch_universe_detailed(force=True)
    assert source == "live" and len([it for it in items if it.area == "cn"]) == 520
    assert iu._known_full_baseline()["cn"] == 520
    # 第一次减 10 条（2% 内）可作为当次受控缩减，但高水位仍 520。
    state["cn"] = 510
    items1, source1, status1, errors1 = iu.fetch_universe_detailed(force=True)
    assert len([it for it in items1 if it.area == "cn"]) == 510
    assert iu._known_full_baseline()["cn"] == 520
    assert "覆盖缩减已记录：520->510" in errors1["cn"]
    assert iu.validate_full_universe(iu.Universe(
        items1, source1, area_status=status1, area_errors=errors1)) == []
    payload = json.loads((tmp / "universe_hi" / "cn.json").read_text(encoding="utf-8"))
    assert payload["high_watermark"] == 520
    # 再减 10 条（累计 -20，超出 2% 高水位容差）必须拒绝，缓存仍保留 510，绝不能到 1。
    state["cn"] = 500
    items2, source2, status2, errors2 = iu.fetch_universe_detailed(force=True)
    assert len([it for it in items2 if it.area == "cn"]) == 500
    assert source2 == "partial" and status2["cn"] == "short"
    assert errors2["cn"].startswith("清单覆盖不足：500/520")
    probs2 = iu.validate_full_universe(iu.Universe(
        items2, source2, area_status=status2, area_errors=errors2))
    assert any("低于完整覆盖基线 520" in p for p in probs2)
    payload2 = json.loads((tmp / "universe_hi" / "cn.json").read_text(encoding="utf-8"))
    assert len(payload2["data"]) == 510 and payload2["high_watermark"] == 520
    assert iu._known_full_baseline()["cn"] == 520
    # 继续从 500 往下尝试不能越过高水位；模拟循环到 1 也必须停在首个超限处。
    n = 500
    while n > 1:
        n = max(1, n - iu._shrink_allowance(n))
        state["cn"] = n
        its, src, sts, ers = iu.fetch_universe_detailed(force=True)
        cn_n = len([it for it in its if it.area == "cn"])
        assert cn_n == n
        if n < 500:
            assert src == "partial" and sts.get("cn") == "short"
            assert iu.validate_full_universe(iu.Universe(
                its, src, area_status=sts, area_errors=ers))
            break
    assert iu._known_full_baseline()["cn"] == 520


def test_h04_lagging_non_degraded_probe_cannot_make_yesterday_l4(monkeypatch):
    import etf_data
    cal = _weekdays(dt.date(2026, 11, 2), dt.date(2026, 12, 16))
    today = dt.date(2026, 12, 17)
    calls = []

    def lag(area, candidate):
        calls.append((area, candidate))
        return dt.date(2026, 12, 16)  # 非降级但只到昨日，不能证明休市

    cst = dt.timezone(dt.timedelta(hours=8))
    got = etf_data.resolve_target_date(
        "cn", None, today=today, dates=cal,
        now=dt.datetime(2026, 12, 17, 16, 30, tzinfo=cst), probe=lag)
    # 12-17 是休市目录内的普通交易日：日历直接确认，不靠 probe、不因滞后回退。
    assert calls == [] and got == today
    assert etf_data.expected_trade_date("cn", got, dates=cal) == today
    out = {"trade_date": "2026-12-16", "nav_date": "2026-12-16",
           "shares_date": "2026-12-16",
           "volume": 100.0, "size_yi": 3.0, "fee_complete": True,
           "premium_pct": 0.0, "premium_basis": "official_nav_same_day"}
    monkeypatch.setattr(etf_data, "market_trading_dates", lambda *a, **k: list(cal))
    fresh = etf_data._apply_freshness(out, got, area="cn", code="510300")
    assert fresh["data_fresh"] is False and fresh["tier"] != "L4"
    assert fresh["expected_trade_date"] == today.isoformat()

    # probe 层：缓存派生/非降级滞后一律 None；只有 live 当日数据确认 candidate。
    class DS:
        def __init__(self, daily, **flags):
            self.daily, self.flags = daily, flags
        def fetch_fundamental(self, code, start, end, area=None, **k):
            return SimpleNamespace(ok=True, daily=[SimpleNamespace(date=d) for d in self.daily],
                                   degraded=False, from_cache=False, data=[], **self.flags)

    cand = dt.date(2026, 12, 17)
    assert etf_data.probe_market_last_trading_day("cn", cand, ds=DS([dt.date(2026, 12, 16)])) is None
    assert etf_data.probe_market_last_trading_day("cn", cand, ds=DS([cand], from_cache=True)) is None
    assert etf_data.probe_market_last_trading_day("cn", cand, ds=DS([cand])) == cand
    # 已确认休市仍可合法回退（CN 国庆，cal 截断到 09-30）。
    cal_cn = _weekdays(dt.date(2026, 9, 1), dt.date(2026, 9, 30))
    assert etf_data.resolve_target_date(
        "cn", None, today=dt.date(2026, 10, 7), dates=cal_cn,
        now=dt.datetime(2026, 10, 7, 10, 0, tzinfo=cst),
        probe=lambda area, c: dt.date(2026, 9, 30)) == dt.date(2026, 9, 30)


def test_m01_unified_explicit_weekend_holiday_targets():
    import etf_data
    cn_cal = _weekdays(dt.date(2026, 9, 1), dt.date(2026, 9, 30))
    assert etf_data.resolve_target_date(
        "cn", dt.date(2026, 10, 1), today=dt.date(2026, 10, 5),
        dates=cn_cal) == dt.date(2026, 9, 30)
    assert etf_data.expected_trade_date(
        "cn", dt.date(2026, 10, 1), dates=cn_cal) == dt.date(2026, 9, 30)
    assert etf_data.resolve_target_date(
        "cn", dt.date(2026, 10, 3), today=dt.date(2026, 10, 5),
        dates=cn_cal) == dt.date(2026, 9, 30)
    assert etf_data.expected_trade_date(
        "cn", dt.date(2026, 10, 3), dates=cn_cal) == dt.date(2026, 9, 30)
    us_cal = _weekdays(dt.date(2026, 11, 2), dt.date(2026, 12, 24))
    calls = []

    def probe(area, candidate):
        calls.append((area, candidate))
        return dt.date(2026, 12, 24)

    got = etf_data.resolve_target_date(
        "us", None, today=dt.date(2026, 12, 28), dates=us_cal,
        now=dt.datetime(2026, 12, 28, 14, 0, tzinfo=dt.timezone.utc),
        probe=probe)
    assert got == dt.date(2026, 12, 28)
    assert calls == []
    assert etf_data.expected_trade_date(
        "us", dt.date(2026, 12, 25), dates=us_cal) == dt.date(2026, 12, 24)
    calls.clear()
    got2 = etf_data.resolve_target_date(
        "us", None, today=dt.date(2026, 12, 26), dates=us_cal,
        now=dt.datetime(2026, 12, 26, 22, 0, tzinfo=dt.timezone.utc),
        probe=probe)
    assert got2 == dt.date(2026, 12, 24)
    assert calls == []
    assert etf_data.resolve_target_date(
        "us", dt.date(2026, 12, 25), today=dt.date(2026, 12, 28),
        dates=us_cal) == dt.date(2026, 12, 24)


def test_m02_fetch_fund_info_uses_index_market_current_target(monkeypatch):
    import screen
    rec = {"fee": 0.9, "fee_complete": True,
           "fee_parts": {"管理费率": 0.5, "托管费率": 0.1,
                         "销售服务费率": 0.2, "其他费用": 0.1},
           "fee_source": "基金页面实际分项", "fee_date": "2026-12-16"}
    monkeypatch.setattr(screen, "_read_etf_cache", lambda code: dict(rec))
    monkeypatch.setattr(screen, "_http_text",
                        lambda url: (_ for _ in ()).throw(
                            AssertionError("命中费率缓存时不应联网抓页面")))
    monkeypatch.delenv("IIA_TARGETS_FROM_AUTO", raising=False)
    monkeypatch.setattr(screen, "AREA_TARGETS",
                        {"cn": dt.date(2026, 12, 17), "us": dt.date(2026, 12, 16)},
                        raising=False)
    # 旧无 area 直调兼容：US 当前目标恰为 12-16，不应按 CN 12-17 误判历史。
    us_legacy = screen._fetch_fund_info("510300", as_of="2026-12-16")
    assert us_legacy.get("fee") == pytest.approx(0.9)
    assert us_legacy.get("fee_complete") is True
    assert us_legacy.get("size") is None and "size" not in us_legacy
    assert us_legacy.get("source") != "historical-unavailable"
    us = screen._fetch_fund_info("510300", as_of="2026-12-16", area="us")
    assert us.get("fee_complete") is True and us.get("size") is None
    # 显式所属 CN 时 as_of 12-16 早于 CN 当前目标 12-17 → 仍是历史，隔离当前缓存/费用。
    cn_hist = screen._fetch_fund_info("510300", as_of="2026-12-16", area="cn")
    assert cn_hist.get("source") == "historical-unavailable"
    assert cn_hist.get("size") is None and cn_hist.get("fee") is None
    # CN 当前目标也到 12-16 时恢复当前读取。
    monkeypatch.setattr(screen, "AREA_TARGETS",
                        {"cn": dt.date(2026, 12, 16), "us": dt.date(2026, 12, 16)},
                        raising=False)
    cn = screen._fetch_fund_info("510300", as_of="2026-12-16", area="cn")
    assert cn.get("fee_complete") is True and cn.get("fee") == pytest.approx(0.9)
    assert cn.get("size") is None


def test_m03_detect_targets_probe_failure_falls_back_to_cache_not_today(monkeypatch):
    import snapshot
    from index_universe import IndexInfo
    cached = dt.date(2026, 12, 15)
    end = dt.date(2026, 12, 17)
    assert snapshot._target_for("cn", [cached], [], end, probe_ok=False) == cached
    item = IndexInfo(area="cn", code="000300", name="沪深300")
    monkeypatch.setattr(snapshot, "last_data_date", lambda area, code: cached)
    monkeypatch.setattr(snapshot, "_probe_date", lambda info, e: (None, False))
    out = snapshot.detect_targets(items=[item], end=end)
    # 显式历史日按“指定历史交易日”解析：官方日历确认 12-17，不因 probe 失败回退缓存。
    assert out == {"cn": end}
    assert "cn" not in snapshot.LAST_PROBE_UNCONFIRMED


def test_m04_resume_revalidates_selected_official_dates(monkeypatch, tmp):
    import screen, etf_data, data_source
    import index_universe as iu
    today = dt.date.today()
    target = max(d for d in _weekdays(today - dt.timedelta(days=20), today) if d <= today)
    cal = _weekdays(today - dt.timedelta(days=40), today)
    _pin_trading_days(monkeypatch, {"cn": cal})
    monkeypatch.setattr(etf_data, "_clock",
                        lambda: dt.datetime.combine(today, dt.time(0, 43)))
    monkeypatch.setattr(etf_data, "CACHE", tmp / "etf_metrics")
    (tmp / "etf_metrics").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("IIA_ATLAS_CHILD", "1")
    for _k in ("IIA_DATA_END", "IIA_DATA_END_CN", "IIA_TARGETS_FROM_AUTO"):
        monkeypatch.delenv(_k, raising=False)
    monkeypatch.setattr(screen, "RUN_END", None)
    monkeypatch.setattr(screen, "CACHE_DIR", tmp / "screen_cache")
    monkeypatch.setattr(screen, "ETF_CACHE_DIR", tmp / "etf_cache")
    monkeypatch.setattr(data_source, "_cache_path",
                        lambda kind, area, code: tmp / "ds_cache" / kind / area / f"{code}.json")
    info = iu.IndexInfo(area="cn", code="000300", name="沪深300")
    monkeypatch.setattr(iu, "get_universe", lambda *a, **k: iu.Universe(
        [iu.IndexInfo(area="cn", code="000300", name="沪深300")], "cache",
        area_status={"cn": "cache", "hk": "cache", "us": "cache"}))
    monkeypatch.setattr(data_source, "DataSource", lambda *a, **k: SimpleNamespace())
    calls = {"screen_one": 0}

    def fake_one(info, ds):
        calls["screen_one"] += 1
        return _fresh_row_for(target, size=3.0)

    monkeypatch.setattr(screen, "screen_one", fake_one)
    # 正常写一份可复用的 selected 行缓存（新口径日期齐全）。
    screen._write_cache(info, _fresh_row_for(target, size=3.0))
    assert screen._read_cache(info) is not None
    # 模拟旧缓存：价格停在更早日期（即使 data_fresh 误标 True）→ resume 必须重取。
    stale_row = _fresh_row_for(target, size=3.0)
    stale_row.etf["trade_date"] = (target - dt.timedelta(days=2)).isoformat()
    screen._write_cache(info, stale_row)
    assert screen._read_cache(info) is None
    for name in ("_refresh_etf_sizes", "_latest_etf_sizes", "_latest_etf_size"):
        assert not hasattr(screen, name), name
    out = tmp / "out_m04"
    rc = screen.main(["--screen-only", "--codes", "000300", "--resume",
                      "--out", str(out)])
    assert rc == 0, rc
    assert calls["screen_one"] == 1
    data = json.loads((out / "results.json").read_text(encoding="utf-8"))
    row = data["rows"][0]
    assert row["status"] == "selected"
    assert row["etf"]["trade_date"] == target.isoformat()
    assert row["etf"]["shares_date"] == target.isoformat()
    assert row["etf"]["nav_date"] == target.isoformat()
    assert screen._read_cache(info) is not None
    # 新一轮 resume 命中刚写回的新鲜行：不再调用 screen_one。
    calls["screen_one"] = 0
    rc2 = screen.main(["--screen-only", "--codes", "000300", "--resume",
                       "--out", str(out)])
    assert rc2 == 0, rc2
    assert calls["screen_one"] == 0


def test_m05_distribution_keeps_metric_tails_and_reports_fetch_dates(monkeypatch, tmp):
    import distribution
    import index_universe as iu
    from stats import distribution_cache
    monkeypatch.setenv("IIA_ATLAS_CHILD", "1")
    monkeypatch.setenv("IIA_DATA_END_CN", "2026-12-16")
    monkeypatch.setenv("IIA_TARGETS_UNCONFIRMED", "cn")
    monkeypatch.setattr(distribution_cache, "load", lambda *a, **k: None)
    monkeypatch.setattr(distribution_cache, "save", lambda *a, **k: None)
    items = [iu.IndexInfo(area="cn", code="000001", name="上证指数"),
             iu.IndexInfo(area="cn", code="000002", name="测试指数")]
    monkeypatch.setattr(iu, "get_universe", lambda *a, **k: iu.Universe(
        items, "cache", area_status={"cn": "cache", "hk": "cache", "us": "cache"}))
    dates = _weekdays(dt.date(2026, 11, 16), dt.date(2026, 12, 16))
    n = len(dates)
    cutoff = dt.date(2026, 12, 10)
    pcts = {m: [0.5] * n for m in ("PE", "PB", "PS")}
    masks = {m: [True] * n for m in ("PE", "PB", "PS")}
    masks["PS"] = [d <= cutoff for d in dates]
    pcts["PS"] = [0.5 if ok else None for ok in masks["PS"]]
    values = {m: [10.0 + i * 0.01 for i in range(n)] for m in ("PE", "PB", "PS")}

    def fake_load(info, ds, raw_ds):
        return (list(dates), {m: list(pcts[m]) for m in pcts},
                {m: list(masks[m]) for m in masks},
                {m: list(values[m]) for m in values})

    monkeypatch.setattr(distribution, "load_one", fake_load)
    out = tmp / "dist_m05"
    rc = distribution.main(["--distribution-only", "--codes", "000001,000002",
                            "--out", str(out), "--workers", "1"])
    assert rc == 0, rc
    manifest = json.loads((out / "number_manifest.json").read_text(encoding="utf-8"))
    # v122 裁剪/最小末日对齐已停用：PE/PB 保留到 12-16，PS 保留自己的实际末日 12-10；
    # 三市场取数日只说明取数日期与完整性，不再把分布统计强行截到 PS 的末日。
    assert manifest["date"] == "2026-12-16"
    assert manifest["end_by_metric"] == {
        "PE": "2026-12-16", "PB": "2026-12-16", "PS": "2026-12-10"}
    assert manifest["market_scope"] == "global_merged_all_areas"
    assert manifest["tail_policy"] == "keep_all_actual_dates"
    assert manifest["failures"] == []
    assert manifest["target_unconfirmed"] == ["cn"]
    assert manifest["target_confirmed"] is False
    bi = json.loads((out / "build_info.json").read_text(encoding="utf-8"))
    assert bi["target_unconfirmed"] == ["cn"] and bi["target_confirmed"] is False
    for label, expected_end in (("PE", "2026-12-16"), ("PB", "2026-12-16"), ("PS", "2026-12-10")):
        lines = (out / f"distribution_{label}.csv").read_text(encoding="utf-8-sig").splitlines()
        assert lines[-1].split(",")[0] == expected_end, (label, lines[-1])
    md = (out / "report.md").read_text(encoding="utf-8")
    assert "A股（2）指定历史交易日 2026-12-16" in md
    assert "目标日未确认最新" not in md
    html = next(out.glob("估值分布_*.html")).read_text(encoding="utf-8")
    assert "A股（2）指定历史交易日 2026-12-16" in html
    # 该查询只有A股、无港股，三指标都没有A+HK共同有效日：整个指标区块不显示，
    # 不出现“暂无/无数据/旧区块”等占位句或名称；原始CSV/history仍保留2026-12-10。
    for label in ("PE", "PB", "PS"):
        assert f"## {label}-TTM" not in md
        assert f'<section class="panel" id="{label.lower()}">' not in html
    for bad in ("无三指标同一可用日", "无数据", "暂无", "尾部观察段", "非主统计",
                "主统计", "主KPI", "口径", "完整性", "说明", "提示", "注："):
        assert bad not in html, bad
        assert bad not in md, bad
    assert "2026-12-10" not in html and "2026-12-10" not in md
    assert "目标日未确认最新" not in html


def test_low15_old_version_etf_cache_orphan_does_not_block_reuse(monkeypatch, tmp):
    import atlas, snapshot, etf_data
    monkeypatch.setattr(atlas, "BASE", tmp)
    (tmp / "VERSION").write_text("395", encoding="utf-8")
    today = dt.date.today()
    iso = today.isoformat()
    dname = f"{today:%Y%m%d}"
    cur = tmp / "cache" / "etf_metrics" / etf_data.CACHE.name
    old = tmp / "cache" / "etf_metrics" / "v356"
    cur.mkdir(parents=True, exist_ok=True)
    old.mkdir(parents=True, exist_ok=True)
    (cur / f"510300_postclose_{iso}.json").write_text(json.dumps({
        "saved": dt.datetime.now().isoformat(), "data": {"tier": "L4"}}), encoding="utf-8")
    old_file = old / f"510300_postclose_{iso}.json"
    old_file.write_text(json.dumps({
        "saved": (dt.datetime.now() - dt.timedelta(hours=13)).isoformat(),
        "data": {"tier": "L1"}}), encoding="utf-8")
    scr = tmp / "reports_screen" / dname
    dist = tmp / "reports_distribution" / dname
    _write_screen_run(scr, "bid-low15", iso)
    _write_dist_run(dist, "bid-low15", iso)
    out = tmp / "out_low15"
    out.mkdir(parents=True, exist_ok=True)
    fp = atlas._cache_fingerprint()
    import report_identity, report_verify
    ident = report_identity.with_build_id(report_identity.build_identity(
        tmp, {"cn": today}, fp))
    (out / ".atlas_meta.json").write_text(json.dumps({
        "version": "395", "build_id": ident["build_id"], "trigger": "选指",
        "fingerprint": fp, "reuse_identity": ident,
        "conservative_data_end_by_area": {"cn": iso}}), encoding="utf-8")
    monkeypatch.setattr(report_verify, "verify_sealed_light",
                        lambda *a, **k: {"ok": True, "integrity_ok": True,
                                         "anchor_state": "unanchored",
                                         "delivery_state": "sealed_unanchored"})

    def _low15_detect(*a, **k):
        snapshot.LAST_PROBE_UNCONFIRMED.clear()
        return {"cn": today}

    monkeypatch.setattr(snapshot, "detect_targets", _low15_detect)
    monkeypatch.setattr(snapshot, "warm_daily",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("旧版本孤儿不应阻止复用")))
    assert atlas._etf_metrics_expired({"cn": today}) is False
    # 旧版本目录不进入指纹：任意改写旧孤儿都不改变当前指纹/复用。
    old_file.write_text(json.dumps({"saved": dt.datetime.now().isoformat(),
                                    "data": {"tier": "L2"}}), encoding="utf-8")
    assert atlas._cache_fingerprint() == fp
    assert atlas.main(["选指", "--out", str(out)]) == 0


# ===================================================== v396 复验 (H4 主入口 / N1 日历 / N3 传播)


def test_h4_snapshot_lagging_success_to_atlas_chain_never_fresh_l4(monkeypatch, tmp):
    """真实 snapshot.detect_targets（非 mock）滞后成功响应 → atlas 主链不得 L4/pass。"""
    import atlas, snapshot, screen, etf_data
    import index_universe as iu
    today = dt.date.today()
    cal = _weekdays(today - dt.timedelta(days=40), today)
    _pin_trading_days(monkeypatch, {"cn": cal})
    clock = dt.datetime.combine(today, dt.time(16, 30))
    monkeypatch.setattr(etf_data, "_clock", lambda: clock)
    target = etf_data.resolve_target_date(
        "cn", None, today=today, now=clock, dates=cal)
    cached = max(d for d in cal if d < target)
    info = iu.IndexInfo(area="cn", code="000300", name="沪深300")
    monkeypatch.setattr(snapshot.index_universe, "get_universe",
                        lambda: SimpleNamespace(items=[info]))
    monkeypatch.setattr(snapshot, "last_data_date", lambda area, code: cached)
    calls = []
    monkeypatch.setattr(snapshot, "_probe_date",
                        lambda i, end: (calls.append((i.code, end)) or cached, True))
    # 1) 主入口目标探测：非降级但只到昨日的成功响应不能把目标降回 cached。
    got = snapshot.detect_targets()
    assert got["cn"] == target, (got, target, cached)
    # 日历（官方）已确认最新交易日：probe 只到昨日并不使交易日“未确认”。
    assert "cn" not in snapshot.LAST_PROBE_UNCONFIRMED
    assert calls and calls[0][1] == today
    # 2) atlas 主链：真实 detect_targets → 子任务 env 自动目标/未确认标记。
    monkeypatch.setattr(atlas, "BASE", tmp)
    (tmp / "VERSION").write_text("396", encoding="utf-8")
    monkeypatch.setattr(atlas.build_id, "compute", lambda *a, **k: "bid-h4")
    monkeypatch.setattr(snapshot, "warm_daily", lambda *a, **k: {})
    _scr = tmp / "reports_screen" / f"{today:%Y%m%d}"
    _dist = tmp / "reports_distribution" / f"{today:%Y%m%d}"
    out = tmp / "out_h4"
    seen = {}

    def fake_parallel(*a, **k):
        seen["env_target"] = os.environ.get("IIA_DATA_END_CN")
        seen["auto_flag"] = os.environ.get("IIA_TARGETS_FROM_AUTO")
        seen["env_unconfirmed"] = os.environ.get("IIA_TARGETS_UNCONFIRMED")
        bid = os.environ["IIA_BUILD_ID"]
        # 子任务应沿 env 目标得到 12-17 期望；旧 12-16 数据必须判旧，不是 L4/pass。
        screen.AREA_TARGETS.clear()
        old_run = screen.RUN_END
        screen.RUN_END = None
        try:
            child_target = screen._cached_end(info)
            old_out = {"trade_date": cached.isoformat(),
                       "nav_date": cached.isoformat(),
                       "shares_date": cached.isoformat(),
                       "volume": 100.0, "size_yi": 3.0,
                       "fee_complete": True, "premium_pct": 0.0,
                       "premium_basis": "official_nav_same_day"}
            fresh = etf_data._apply_freshness(
                dict(old_out), child_target, area="cn", code="510300")
            dec = screen._decide_etf([{
                "code": "510300", "size": 3.0, "tier": fresh["tier"],
                "data_fresh": fresh["data_fresh"],
                "fresh_reason": fresh.get("fresh_reason", ""),
                "trade_date": fresh["trade_date"],
                "nav_date": fresh["nav_date"],
                "shares_date": fresh["shares_date"]}])
            seen.update({"child_target": child_target, "fresh": fresh, "dec": dec})
        finally:
            screen.RUN_END = old_run
            screen.AREA_TARGETS.clear()
        # 写本次有效子产物（报告文件名按运行日期，数据末日为 target）。
        _scr.mkdir(parents=True, exist_ok=True)
        _dist.mkdir(parents=True, exist_ok=True)
        day_iso = today.isoformat()
        ( _scr / "results.json").write_text(json.dumps({
            "params": {}, "params_hash": "h", "build_id": bid,
            "counts": {"total": 1, "selected": 0, "rejected": 0, "unjudged": 1,
                       "size_unknown": 0, "judged": 0,
                       "data_cutoff": target.isoformat(),
                       "conservative_data_end_by_area": {"cn": target.isoformat()},
                       "counts_by_area": {"cn": 1}},
            "rows": [{"area": "cn", "code": "000300", "name": "沪深300",
                      "status": "unjudged", "data_end": cached.isoformat()}]},
            ensure_ascii=False), encoding="utf-8")
        (_scr / "build_info.json").write_text(json.dumps({"build_id": bid}),
                                               encoding="utf-8")
        (_scr / f"选指报告_{day_iso}.html").write_text("<html>选指</html>",
                                                      encoding="utf-8")
        (_dist / "build_info.json").write_text(json.dumps({"build_id": bid}),
                                               encoding="utf-8")
        (_dist / f"估值分布_{day_iso}.html").write_text("<html>估值分布</html>",
                                                      encoding="utf-8")
        return (3, 0)

    monkeypatch.setattr(atlas, "_run_parallel", fake_parallel)
    rc = atlas.main(["选指", "--out", str(out)])
    assert rc == 3, rc
    assert seen["auto_flag"] == "1"
    assert seen["env_target"] == target.isoformat()
    assert not (seen["env_unconfirmed"] or "")
    assert seen["child_target"] == target
    assert seen["fresh"]["data_fresh"] is False
    assert seen["fresh"]["tier"] != "L4"
    assert seen["fresh"]["expected_trade_date"] == target.isoformat()
    assert seen["dec"]["status"] != "pass" and seen["dec"]["status"] != "reject"
    # N3：未确认状态真正进入 meta/build_info/合并页，不复用时不静默。
    meta = json.loads((out / ".atlas_meta.json").read_text(encoding="utf-8"))
    bi = json.loads((out / "build_info.json").read_text(encoding="utf-8"))
    assert meta["target_unconfirmed"] == [] and meta["target_confirmed"] is True
    assert bi["target_unconfirmed"] == [] and bi["target_confirmed"] is True
    html_out = next(out.glob("估值分布与选指报告_*.html")).read_text(encoding="utf-8")
    assert "目标日未确认最新" not in html_out and "不能视为已确认最新" not in html_out
    assert "hero-facts" not in html_out
    assert os.environ.get("IIA_TARGETS_UNCONFIRMED") is None


def test_n1_authoritative_market_holidays_hk_us_2027_2028_and_scope(tmp, monkeypatch):
    import etf_data
    assert etf_data._market_holiday_through("cn") == dt.date(2027, 12, 31)
    assert etf_data._market_holiday_through("hk") is None
    assert etf_data._market_holiday_through("us") == dt.date(2035, 12, 31)
    assert not etf_data._is_known_holiday("hk", dt.date(2026, 12, 25))
    assert etf_data._is_known_holiday("us", dt.date(2027, 1, 1))
    assert not etf_data._is_known_holiday("hk", dt.date(2028, 1, 26))
    assert etf_data._is_known_holiday("us", dt.date(2028, 1, 17))
    assert etf_data._is_known_holiday("cn", dt.date(2026, 1, 1))
    # 官方 2027 节假日安排（国办发明电〔2026〕10号）已补齐 A 股 2027 工作日休市：
    assert etf_data._is_known_holiday("cn", dt.date(2027, 1, 1))
    assert etf_data._is_known_holiday("cn", dt.date(2027, 2, 5))
    assert etf_data._is_known_holiday("cn", dt.date(2027, 10, 7))
    assert not etf_data._is_known_holiday("cn", dt.date(2027, 2, 15))

    hk_cal = _weekdays(dt.date(2026, 11, 2), dt.date(2026, 12, 24))
    # 权威 HK 圣诞休市：默认盘后/周六、显式 12-25 与 expected 同口径回退 12-24。
    assert etf_data.resolve_target_date(
        "hk", None, today=dt.date(2026, 12, 25), dates=hk_cal,
        now=dt.datetime(2026, 12, 25, 9, 0, tzinfo=dt.timezone.utc),
        probe=lambda a, c: None) == dt.date(2026, 12, 24)
    assert etf_data.resolve_target_date(
        "hk", None, today=dt.date(2026, 12, 26), dates=hk_cal,
        now=dt.datetime(2026, 12, 26, 9, 0, tzinfo=dt.timezone.utc),
        probe=lambda a, c: None) == dt.date(2026, 12, 24)
    assert etf_data.resolve_target_date(
        "hk", dt.date(2026, 12, 25), today=dt.date(2026, 12, 25),
        dates=hk_cal) == dt.date(2026, 12, 24)
    assert etf_data.resolve_target_date(
        "hk", dt.date(2026, 12, 26), today=dt.date(2026, 12, 26),
        dates=hk_cal) == dt.date(2026, 12, 24)
    assert etf_data.expected_trade_date(
        "hk", dt.date(2026, 12, 25), dates=hk_cal) == dt.date(2026, 12, 24)
    # US 2027 元旦（超出 2026 内置表，由 JSON 权威日历覆盖）。
    us_cal = _weekdays(dt.date(2026, 11, 2), dt.date(2026, 12, 31))
    assert etf_data.resolve_target_date(
        "us", None, today=dt.date(2027, 1, 1), dates=us_cal,
        now=dt.datetime(2027, 1, 1, 22, 0, tzinfo=dt.timezone.utc),
        probe=lambda a, c: None) == dt.date(2026, 12, 31)
    assert etf_data.resolve_target_date(
        "us", dt.date(2027, 1, 1), today=dt.date(2027, 1, 1),
        dates=us_cal) == dt.date(2026, 12, 31)
    assert etf_data.resolve_target_date(
        "us", dt.date(2027, 1, 2), today=dt.date(2027, 1, 2),
        dates=us_cal) == dt.date(2026, 12, 31)
    assert etf_data.expected_trade_date(
        "us", dt.date(2027, 1, 1), dates=us_cal) == dt.date(2026, 12, 31)
    # 2028 各市场假日（CN/US 仍用权威目录；HK 已超出 1990–2027 官方覆盖）。
    hk28 = _weekdays(dt.date(2027, 11, 1), dt.date(2028, 1, 25))
    with pytest.raises(etf_data._hk_official.HKCalendarUncovered):
        etf_data.resolve_target_date(
            "hk", None, today=dt.date(2028, 1, 26), dates=hk28,
            now=dt.datetime(2028, 1, 26, 9, 0, tzinfo=dt.timezone.utc),
            probe=lambda a, c: None)
    us28 = _weekdays(dt.date(2027, 11, 1), dt.date(2028, 1, 14))
    assert etf_data.resolve_target_date(
        "us", None, today=dt.date(2028, 1, 17), dates=us28,
        now=dt.datetime(2028, 1, 17, 22, 0, tzinfo=dt.timezone.utc),
        probe=lambda a, c: None) == dt.date(2028, 1, 14)
    # 已补齐 CN 2027：2027-01-01 元旦休市 → 目标回退到 2026-12-31 最后交易日。
    cn27 = _weekdays(dt.date(2026, 11, 2), dt.date(2026, 12, 31))
    got27 = etf_data.resolve_target_date(
        "cn", None, today=dt.date(2027, 1, 1), dates=cn27,
        now=dt.datetime(2027, 1, 1, 9, 0, tzinfo=dt.timezone.utc),
        probe=lambda a, c: None)
    assert got27 == dt.date(2026, 12, 31)
    assert etf_data.expected_trade_date(
        "cn", got27, dates=cn27) == dt.date(2026, 12, 31)
    # 超范围 CN 2028：无权威日历 → 保持候选（旧数据 R-06 判旧），不能乱回退为错 L4。
    cn28 = _weekdays(dt.date(2027, 11, 2), dt.date(2027, 12, 31))
    got28 = etf_data.resolve_target_date(
        "cn", None, today=dt.date(2028, 1, 3), dates=cn28,
        now=dt.datetime(2028, 1, 3, 9, 0, tzinfo=dt.timezone.utc),
        probe=lambda a, c: None)
    assert got28 == dt.date(2028, 1, 3)
    assert etf_data.expected_trade_date("cn", got28, dates=cn28) == dt.date(2028, 1, 3)
    old = {"trade_date": "2027-12-31", "nav_date": "2027-12-31",
           "shares_date": "2027-12-31",
           "volume": 1.0, "size_yi": 3.0, "fee_complete": True,
           "premium_pct": 0.0, "premium_basis": "official_nav_same_day"}
    monkeypatch.setattr(etf_data, "market_trading_dates", lambda *a, **k: list(cn28))
    fresh28 = etf_data._apply_freshness(old, got28, area="cn", code="510300")
    assert fresh28["data_fresh"] is False and fresh28["tier"] != "L4"
    # JSON 缺失/损坏：安全回退内置表（CN 2026 国庆仍生效；HK 未知保持 fail-closed）。
    monkeypatch.setattr(etf_data, "_HOLIDAY_FILE", tmp / "missing.json")
    etf_data._load_holiday_catalog.cache_clear()
    assert etf_data._is_known_holiday("cn", dt.date(2026, 10, 1))
    assert etf_data._market_holiday_through("cn") == dt.date(2026, 12, 31)
    assert not etf_data._is_known_holiday("cn", dt.date(2027, 1, 1))
    assert not etf_data._is_known_holiday("hk", dt.date(2026, 12, 25))


def test_n2_n3_unconfirmed_propagates_to_screen_outputs(monkeypatch, tmp):
    import screen
    monkeypatch.setenv("IIA_TARGETS_UNCONFIRMED", "cn,hk")
    rows = [screen.Row(area="cn", code="000300", name="沪深300",
                       status="unjudged", fail_reason="stub",
                       data_end="2026-12-16")]
    out = tmp / "out_warn"
    counts = screen.write_outputs(rows, out)
    assert "target_unconfirmed" not in counts  # 保持既有 counts 公共键集合不变
    res = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert res["target_unconfirmed"] == ["cn", "hk"]
    assert res["target_confirmed"] is False
    bi = json.loads((out / "build_info.json").read_text(encoding="utf-8"))
    assert bi["target_unconfirmed"] == ["cn", "hk"] and bi["target_confirmed"] is False
    md = (out / "report.md").read_text(encoding="utf-8")
    assert "目标日未确认最新" not in md and "不能视为已确认最新" not in md
    assert "最新交易日" in md
    html_file = next(out.glob("选指报告_*.html"))
    html_txt = html_file.read_text(encoding="utf-8")
    assert "目标日未确认最新" not in html_txt and "不能视为已确认最新" not in html_txt
    assert "最新交易日" in html_txt


# ===================================================== v396 最终传播缺口 N4/R1


def test_n4_direct_screen_probe_unconfirmed_and_lag_propagate(monkeypatch, tmp, capsys):
    import screen, etf_data, data_source
    import index_universe as iu
    today = dt.date(2026, 12, 31)
    cal_all = _weekdays(today - dt.timedelta(days=40), today)
    clock = dt.datetime.combine(today, dt.time(16, 30))
    monkeypatch.setattr(etf_data, "_clock", lambda: clock)
    _real_resolve = etf_data.resolve_target_date
    def _resolve(area, requested=None, **kw):
        kw.setdefault("today", today)
        kw.setdefault("now", clock)
        return _real_resolve(area, requested, **kw)
    monkeypatch.setattr(etf_data, "resolve_target_date", _resolve)
    target = etf_data.resolve_target_date("cn", None, today=today, now=clock, dates=cal_all)
    cached = max(d for d in cal_all if d < target)
    _pin_trading_days(monkeypatch, {"cn": [d for d in cal_all if d <= cached]})
    monkeypatch.setattr(etf_data, "CACHE", tmp / "etf_metrics")
    (tmp / "etf_metrics").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(screen, "CACHE_DIR", tmp / "screen_cache")
    monkeypatch.setattr(screen, "ETF_CACHE_DIR", tmp / "etf_cache")
    monkeypatch.setattr(data_source, "_cache_path",
                        lambda kind, area, code: tmp / "ds_cache" / kind / area / f"{code}.json")
    monkeypatch.setattr(data_source, "DataSource", lambda *a, **k: SimpleNamespace())
    monkeypatch.setattr(iu, "get_universe", lambda *a, **k: iu.Universe(
        [iu.IndexInfo(area="cn", code="000300", name="沪深300")], "cache",
        area_status={"cn": "cache", "hk": "cache", "us": "cache"}))
    monkeypatch.setattr(screen, "RUN_END", None)
    for _k in ("IIA_DATA_END", "IIA_DATA_END_CN", "IIA_TARGETS_UNCONFIRMED"):
        monkeypatch.delenv(_k, raising=False)

    seen_target = {}

    def fake_one(info, ds):
        seen_target["target"] = screen._cached_end(info)
        return screen.Row(area="cn", code="000300", name="沪深300",
                          status="unjudged", fail_reason="旧数据未达目标日",
                          data_end=cached.isoformat())

    monkeypatch.setattr(screen, "screen_one", fake_one)
    for mode, probe_return in (("none", None), ("lag", cached)):
        monkeypatch.setattr(etf_data, "probe_market_last_trading_day",
                            lambda area, cand, ds=None, r=probe_return: r)
        out = tmp / f"out_direct_{mode}"
        capsys.readouterr()
        rc = screen.main(["--screen-only", "--codes", "000300", "--out", str(out)])
        # 最新交易日由官方/权威日历确认：probe 滞后或失败不再把日历事实改成未确认。
        assert rc == 3, mode
        assert seen_target["target"] == target
        res = json.loads((out / "results.json").read_text(encoding="utf-8"))
        assert res["target_unconfirmed"] == [], (mode, res.get("target_unconfirmed"))
        assert res["target_confirmed"] is True
        bi = json.loads((out / "build_info.json").read_text(encoding="utf-8"))
        assert bi["target_unconfirmed"] == [] and bi["target_confirmed"] is True
        md = (out / "report.md").read_text(encoding="utf-8")
        assert "目标日未确认最新" not in md and "不能视为已确认最新" not in md
        assert "最新交易日" in md
        html = next(out.glob("选指报告_*.html")).read_text(encoding="utf-8")
        assert "目标日未确认最新" not in html and "不能视为已确认最新" not in html
        assert "最新交易日" in html
        assert "目标日未确认最新" not in capsys.readouterr().out
    # 显式历史目标不算未确认；也不因 probe 未确认污染。
    monkeypatch.setenv("IIA_DATA_END_CN", cached.isoformat())
    monkeypatch.setattr(etf_data, "probe_market_last_trading_day",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("显式历史目标不应调用 probe")))
    monkeypatch.setattr(screen, "screen_one", lambda info, ds: screen.Row(
        area="cn", code="000300", name="沪深300", status="rejected",
        fail_reason="stub", data_end=cached.isoformat()))
    out_exp = tmp / "out_direct_explicit"
    rc_exp = screen.main(["--screen-only", "--codes", "000300", "--out", str(out_exp)])
    assert rc_exp == 0, rc_exp
    res_exp = json.loads((out_exp / "results.json").read_text(encoding="utf-8"))
    assert res_exp["target_unconfirmed"] == [] and res_exp["target_confirmed"] is True
    assert "目标日未确认最新" not in (out_exp / "report.md").read_text(encoding="utf-8")


def test_n4_direct_distribution_probe_unconfirmed_propagates(monkeypatch, tmp, capsys):
    import distribution, etf_data
    import index_universe as iu
    from stats import distribution_cache
    today = dt.date(2026, 12, 31)
    cal_all = _weekdays(today - dt.timedelta(days=40), today)
    clock = dt.datetime.combine(today, dt.time(16, 30))
    monkeypatch.setattr(etf_data, "_clock", lambda: clock)
    _real_resolve = etf_data.resolve_target_date
    def _resolve(area, requested=None, **kw):
        kw.setdefault("today", today)
        kw.setdefault("now", clock)
        return _real_resolve(area, requested, **kw)
    monkeypatch.setattr(etf_data, "resolve_target_date", _resolve)
    target = etf_data.resolve_target_date("cn", None, today=today, now=clock, dates=cal_all)
    cached = max(d for d in cal_all if d < target)
    _pin_trading_days(monkeypatch, {"cn": [d for d in cal_all if d <= cached]})
    monkeypatch.setattr(distribution_cache, "load", lambda *a, **k: None)
    monkeypatch.setattr(distribution_cache, "save", lambda *a, **k: None)
    for _k in ("IIA_DATA_END", "IIA_DATA_END_CN", "IIA_TARGETS_UNCONFIRMED"):
        monkeypatch.delenv(_k, raising=False)
    monkeypatch.setenv("IIA_ATLAS_CHILD", "1")
    items = [iu.IndexInfo(area="cn", code="000001", name="上证指数",
                          launch_date="2010-01-01")]
    monkeypatch.setattr(iu, "get_universe", lambda *a, **k: iu.Universe(
        items, "cache", area_status={"cn": "cache", "hk": "cache", "us": "cache"}))
    monkeypatch.setattr(etf_data, "probe_market_last_trading_day",
                        lambda area, cand, ds=None: None)
    dates = _weekdays(today - dt.timedelta(days=60), target)
    n = len(dates)
    pcts = {m: [0.5] * n for m in ("PE", "PB", "PS")}
    masks = {m: [True] * n for m in ("PE", "PB", "PS")}
    values = {m: [10.0 + i * 0.01 for i in range(n)] for m in ("PE", "PB", "PS")}

    def fake_load(info, ds, raw_ds):
        return (list(dates), {m: list(pcts[m]) for m in pcts},
                {m: list(masks[m]) for m in masks},
                {m: list(values[m]) for m in values})

    monkeypatch.setattr(distribution, "load_one", fake_load)
    out = tmp / "dist_direct_unconfirmed"
    capsys.readouterr()
    rc = distribution.main(["--distribution-only", "--codes", "000001",
                            "--out", str(out), "--workers", "1"])
    assert rc == 0, rc
    manifest = json.loads((out / "number_manifest.json").read_text(encoding="utf-8"))
    assert manifest["target_unconfirmed"] == []
    assert manifest["target_confirmed"] is True
    bi = json.loads((out / "build_info.json").read_text(encoding="utf-8"))
    assert bi["target_unconfirmed"] == [] and bi["target_confirmed"] is True
    md = (out / "report.md").read_text(encoding="utf-8")
    assert "目标日未确认最新" not in md
    html = next(out.glob("估值分布_*.html")).read_text(encoding="utf-8")
    assert "目标日未确认最新" not in html
    assert "目标日未确认最新" not in capsys.readouterr().out


def test_r1_atlas_does_not_reuse_old_reports_when_target_unconfirmed(monkeypatch, tmp):
    import atlas, snapshot, screen
    today = dt.date.today()
    iso = today.isoformat()
    dname = f"{today:%Y%m%d}"
    monkeypatch.setattr(atlas, "BASE", tmp)
    (tmp / "VERSION").write_text("396", encoding="utf-8")
    monkeypatch.setattr(atlas.build_id, "compute", lambda *a, **k: "bid-r1")
    monkeypatch.setattr(atlas, "_cache_fingerprint", lambda: "fp-r1")
    scr = tmp / "reports_screen" / dname
    dist = tmp / "reports_distribution" / dname
    out = tmp / "out_r1"
    out.mkdir(parents=True, exist_ok=True)
    _write_screen_run(scr, "bid-r1", iso)
    _write_dist_run(dist, "bid-r1", iso)
    (scr / "build_info.json").write_text(json.dumps({
        "build_id": "bid-r1", "target_unconfirmed": [],
        "target_confirmed": True}), encoding="utf-8")
    (dist / "build_info.json").write_text(json.dumps({
        "build_id": "bid-r1", "target_unconfirmed": [],
        "target_confirmed": True}), encoding="utf-8")
    (out / ".atlas_meta.json").write_text(json.dumps({
        "version": "396", "build_id": "bid-r1", "trigger": "选指",
        "fingerprint": "fp-r1", "conservative_data_end_by_area": {"cn": iso},
        "target_unconfirmed": [], "target_confirmed": True}), encoding="utf-8")

    def fake_detect(*a, **k):
        snapshot.LAST_PROBE_UNCONFIRMED.clear()
        snapshot.LAST_PROBE_UNCONFIRMED.add("cn")
        return {"cn": today}

    monkeypatch.setattr(snapshot, "detect_targets", fake_detect)
    calls = {"warm": 0, "parallel": 0}
    monkeypatch.setattr(snapshot, "warm_daily",
                        lambda *a, **k: (calls.__setitem__("warm", calls["warm"] + 1) or {}))

    def fake_parallel(*a, **k):
        calls["parallel"] += 1
        assert os.environ.get("IIA_TARGETS_UNCONFIRMED") == "cn"
        bid = os.environ["IIA_BUILD_ID"]
        # 用真实 screen.write_outputs 生成带告警的子报告/build_info。
        screen.DIRECT_TARGET_UNCONFIRMED.clear()
        screen.AREA_TARGETS.clear()
        old_run = screen.RUN_END
        screen.RUN_END = None
        try:
            screen.write_outputs([screen.Row(
                area="cn", code="000300", name="沪深300", status="rejected",
                fail_reason="stub", data_end=iso)], scr)
        finally:
            screen.RUN_END = old_run
        _write_dist_run(dist, bid, iso)
        (dist / "build_info.json").write_text(json.dumps({
            "build_id": bid, "target_unconfirmed": ["cn"],
            "target_confirmed": False}), encoding="utf-8")
        return (0, 0)

    monkeypatch.setattr(atlas, "_run_parallel", fake_parallel)
    rc = atlas.main(["选指", "--out", str(out)])
    assert rc == 0, rc
    # 未确认时禁用复用：必须重新预热/生成子报告，不能拿旧 confirmed 子产物返回。
    assert calls["warm"] == 1 and calls["parallel"] == 1
    assert os.environ.get("IIA_TARGETS_UNCONFIRMED") is None
    meta = json.loads((out / ".atlas_meta.json").read_text(encoding="utf-8"))
    assert meta["target_unconfirmed"] == ["cn"] and meta["target_confirmed"] is False
    bi = json.loads((out / "build_info.json").read_text(encoding="utf-8"))
    assert bi["target_unconfirmed"] == ["cn"] and bi["target_confirmed"] is False
    scr_bi = json.loads((scr / "build_info.json").read_text(encoding="utf-8"))
    assert scr_bi["target_unconfirmed"] == ["cn"] and scr_bi["target_confirmed"] is False
    dist_bi = json.loads((dist / "build_info.json").read_text(encoding="utf-8"))
    assert dist_bi["target_unconfirmed"] == ["cn"] and dist_bi["target_confirmed"] is False
    combined = next(out.glob("估值分布与选指报告_*.html")).read_text(encoding="utf-8")
    assert "目标日未确认最新" not in combined and "不能视为已确认最新" not in combined
    assert "hero-facts" not in combined


def test_v411_c_gap_known_decline_has_priority_over_field_missing():
    import screen
    def pt(p, vis, v):
        return SimpleNamespace(period=p, visible_from=vis, np_ttm=v, equity=None, revenue_ttm=None)
    gap = {"2026-03-31": {"state": "C"}}
    down = [pt(dt.date(2025, 12, 31), dt.date(2026, 4, 25), 100.0),
            pt(dt.date(2026, 6, 30), dt.date(2026, 8, 25), 80.0)]
    got = screen.c5_financial_growth(down, ["PE"], as_of=dt.date(2026, 12, 17), gap_results=gap)
    assert got["status"] == "rejected" and got["reason"] == "条件5_财务未上升"
    assert got["marker"] == "" and "核查理杏仁季度数据未披露" not in got["detail"]
    up = [pt(dt.date(2025, 12, 31), dt.date(2026, 4, 25), 100.0),
          pt(dt.date(2026, 6, 30), dt.date(2026, 8, 25), 120.0)]
    got2 = screen.c5_financial_growth(up, ["PE"], as_of=dt.date(2026, 12, 17), gap_results=gap)
    assert got2["status"] == "unjudged" and "字段缺失" in got2["reason"]
    assert got2["marker"] == "" and "核查理杏仁季度数据未披露" not in got2["detail"]
