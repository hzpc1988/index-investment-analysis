# -*- coding: utf-8 -*-
"""ETF 分层与取数（v399）：官方日度份额×最新官方单位净值（估算）。

覆盖：
* tier：官方净值同日/滞后均是 L4，旧 basis（last_same_day_nav / cross_day_proxy /
  iopv_live / same_day_nav）不再是 L4，且不再有 L4-ref / L4-proxy；
* fetch：不再有 mode / IOPV / 实时价 / 腾讯快照；价格必须是目标日已完成收盘，
  官方份额取 <= 目标日最新已披露日并保留 shares_date，官方净值允许滞后但保留
  nav_date / nav_date_relation / nav_lag_days / premium_basis；
* 未来净值、未来份额、缺失份额均不得被采用为新鲜数据；
* 输出不再包含 size / size_date / premium_date / live_* / iopv 等旧字段。
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import tempfile

import pytest

from conftest import force_rmtree


@pytest.fixture
def tmp_path():
    """ci_check 以 no:tmpdir 运行，本文件自备临时目录（与 pytest 内置同名）。"""
    d = pathlib.Path(tempfile.mkdtemp(prefix="iia-etf-data-"))
    try:
        yield d
    finally:
        force_rmtree(d)


# ------------------------------------------------------------------ 纯规则 tier


def _tier_rec(**kw):
    base = {"trade_date": "2026-12-16", "volume": 10000, "amount": 21000.0,
            "premium_pct": 0.2, "size_yi": 10.0, "fee_complete": True,
            "data_fresh": True, "shares_date": "2026-12-16", "nav_date": "2026-12-16"}
    base.update(kw)
    return base


def test_tiers():
    import etf_data
    import etf_shares
    assert etf_data.tier({}) == "L0"
    assert etf_data.tier(_tier_rec(premium_pct=6)) == "L2"
    assert etf_data.tier(_tier_rec(premium_pct=-6)) == "L2"
    assert etf_data.tier(_tier_rec(size_yi=1)) == "L3"
    assert etf_data.tier(_tier_rec(premium_pct=None)) == "L4-unverified"
    assert etf_data.tier(_tier_rec(premium_pct=1, premium_basis="official_nav_same_day")) == "L4"
    assert etf_data.tier(_tier_rec(premium_pct=1)) == "L4-unverified"
    # 停牌/无成交 L1 优先于规模等后续判定；缺规模 L0；费率不完整 L3.5。
    assert etf_data.tier(_tier_rec(volume=0, size_yi=1)) == "L1"
    # v450 P1b：成交量 None 是缺失（未核实），只有 0 且有行情才是停牌候选。
    assert etf_data.tier(_tier_rec(volume=None)) == "L4-unverified"
    assert etf_data.tier(_tier_rec(size_yi=None)) == "L0"
    assert etf_data.tier(_tier_rec(fee_complete=False)) == "L3.5"
    # 价格新鲜度未通过时只能是未核实（有 trade_date）或 L0（连 trade_date 都没有）。
    assert etf_data.tier(_tier_rec(data_fresh=False)) == "L4-unverified"
    assert etf_data.tier(_tier_rec(data_fresh=False, trade_date="")) == "L0"
    assert etf_data.tier(_tier_rec(fresh_reason="ETF数据不完整或日期不符")) == "L4-unverified"
    # 没有 trade_date 但规模/费率齐全：不得凭规模自行通过。
    assert etf_data.tier(_tier_rec(trade_date="")) == "L4-unverified"
    assert etf_data.tier(_tier_rec(trade_date="", size_yi=None)) == "L0"


def test_tier_lagged_official_nav_is_l4_not_old_proxy():
    """QDII 最新官方净值可早于目标日（12-15）：L4；旧 basis 一律不再 L4。"""
    import etf_data
    base = _tier_rec(premium_pct=-0.2)
    # 新口径：官方净值同日 / 滞后都认 L4，滞后信息由 nav_date/nav_date_relation 标注。
    assert etf_data.tier({**base, "premium_basis": "official_nav_same_day"}) == "L4"
    assert etf_data.tier({**base, "premium_basis": "official_nav_lagged"}) == "L4"
    assert etf_data.tier({
        **base, "premium_basis": "official_nav_lagged", "nav_date": "2026-12-15",
        "nav_date_relation": "lagged", "nav_lag_days": 1,
        "nav_is_target_day": False}) == "L4"
    # 旧 basis 不再被承认（没有 L4-ref / L4-proxy 这回事）。
    for old in ("last_same_day_nav", "cross_day_proxy", "iopv_live", "same_day_nav"):
        got = etf_data.tier({**base, "premium_basis": old})
        assert got == "L4-unverified", old
        assert got not in ("L4-ref", "L4-proxy")
    # 缺折溢价（净值缺失）仍不能 L4。
    assert etf_data.tier({**base, "premium_pct": None, "premium_reason": "nav_missing",
                          "premium_basis": None}) == "L4-unverified"


def test_no_iopv_or_realtime_helpers_exist():
    """IOPV / 实时价 / 腾讯快照路径均已移除（只保留腾讯历史日线回退）。"""
    import etf_data
    for name in ("_tencent_live", "_tencent_snapshot", "fetch_iopv", "iopv",
                 "_live_quote", "_realtime_price"):
        assert not hasattr(etf_data, name), name
    # 历史日线回退仍在（不是实时快照）。
    assert hasattr(etf_data, "_tencent_daily")


# ------------------------------------------------------------------ fetch 离线桩


class _FakeResp:
    def __init__(self, payload):
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _weekdays(start: dt.date, end: dt.date):
    out, cur = [], start
    while cur <= end:
        if cur.weekday() < 5:
            out.append(cur)
        cur += dt.timedelta(days=1)
    return out


def _pin_trading_days(monkeypatch, cal):
    import etf_data
    # 旧用例测供应商 bar/探针回退路径：显式关闭新的官方完整日历，避免覆盖测试日历。
    monkeypatch.setenv("IIA_OFFICIAL_CALENDAR", str(pathlib.Path(__file__).resolve().parent / "_no_official_calendar.json"))
    monkeypatch.setattr(
        etf_data, "market_trading_dates",
        lambda area, end=None, code=None: [d for d in cal if end is None or d <= end])
    etf_data.clear_market_calendar_cache()


def _share_record(date, shares, *, source="SSE"):
    """官方日度总份额记录：shares 为份；raw_value 为万份。"""
    return {"shares": float(shares), "shares_date": date, "shares_source": source,
            "raw_value": float(shares) / 10000.0, "raw_unit": "万份"}


def _setup_fetch_env(monkeypatch, tmp_path, *, shares_map, fees, bars, navs,
                     lsjz=None, share_targets=None):
    """离线桩：官方份额映射、理杏仁 _post（fees/candlestick/net-value）、东财 lsjz。"""
    import etf_data
    monkeypatch.setattr(etf_data, "CACHE", tmp_path / "etf_metrics")
    monkeypatch.setattr(etf_data, "_SHARES_MAP_CACHE", {})
    paths = []

    def fake_post(path, payload):
        paths.append((path, dict(payload)))
        if path == "/cn/fund/fees":
            return fees
        if path == "/cn/fund/candlestick":
            return bars
        if path == "/cn/fund/net-value":
            return navs
        raise AssertionError("unexpected path: " + path)

    monkeypatch.setattr(etf_data, "_post", fake_post)
    targets = share_targets if share_targets is not None else []

    def fake_share_map(target):
        targets.append(target)
        return {k: dict(v) for k, v in shares_map.items()}

    monkeypatch.setattr(etf_data, "_official_shares_map", fake_share_map)
    # v457：旧用例只测理杏仁/腾讯路径，显式关闭新增交易所官方 EOD 实时请求。
    monkeypatch.setattr(etf_data, "_exchange_eod_daily", lambda *a, **k: {})
    # v450 P1b：价格双源始终并发对账；这里腾讯返回空（缺失）→ 理杏仁单源权限允许。
    monkeypatch.setattr(etf_data, "_tencent_daily", lambda *a, **k: {})
    rows = lsjz if lsjz is not None else []

    def fake_urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        assert "api.fund.eastmoney.com/f10/lsjz" in url
        return _FakeResp({"Data": {"LSJZList": rows}})

    monkeypatch.setattr(etf_data.urllib.request, "urlopen", fake_urlopen)
    return paths


def _standard_rows(day="2026-12-16", *, price=2.05, nav_day=None, nav=2.0):
    nav_day = nav_day or day
    return {
        "fees": [{"date": day, "m_f_r": 0.005, "c_f_r": 0.001}],
        "bars": [{"date": day, "close": price, "volume": 10000, "amount": 20500}],
        "navs": [{"date": nav_day, "netValue": nav}],
    }


_CAL = _weekdays(dt.date(2026, 11, 2), dt.date(2026, 12, 18))


# ------------------------------------------------------------------ fetch 新口径


def test_fetch_qdii_lagged_official_nav_uses_official_shares(monkeypatch, tmp_path):
    """as_of=12-16：官方份额 12-16、官方净值只到 12-15（QDII 滞后）→ 仍是 L4。"""
    import etf_data
    _pin_trading_days(monkeypatch, _CAL)
    shares = 1.5e8  # 份
    rows = _standard_rows("2026-12-16", price=2.05, nav_day="2026-12-15", nav=2.0)
    targets = []
    paths = _setup_fetch_env(
        monkeypatch, tmp_path,
        shares_map={"513100": _share_record("2026-12-16", shares)},
        fees=rows["fees"], bars=rows["bars"], navs=rows["navs"],
        lsjz=[{"FSRQ": "2026-12-15", "DWJZ": "2.0"}],
        share_targets=targets)
    out = etf_data.fetch("513100", force=True, as_of="2026-12-16")

    # 规模 = 官方日度总份额(份) × 最新官方单位净值 / 1e8，是估算基金净资产（亿元）。
    assert out["shares"] == pytest.approx(shares)
    assert out["shares_date"] == "2026-12-16"
    assert out["shares_source"] == "SSE"
    assert out["shares_raw_unit"] == "万份"
    assert out["shares_raw_value"] == pytest.approx(shares / 10000.0)
    assert out["size_yi"] == pytest.approx(shares * 2.0 / 1e8)
    assert out["size_yi"] == pytest.approx(3.0)
    assert out["size_label"] == "基金净资产规模（估算）"
    assert "估算" in out["size_source"] and "官方" in out["size_source"]

    # 价格取目标日已完成收盘，不是实时价/快照。
    assert out["trade_date"] == "2026-12-16"
    assert out["close"] == pytest.approx(2.05)
    assert out["volume"] == 10000 and out["amount"] == pytest.approx(20500)
    assert out["trade_source"] == "lixinger-candlestick"

    # 最新官方净值 12-15 被允许，但真实日期与滞后关系必须保留。
    assert out["nav_date"] == "2026-12-15"
    assert out["nav"] == pytest.approx(2.0)
    assert out["nav_source"] == "lixinger-net-value"
    assert out["nav_date_relation"] == "lagged"
    assert out["nav_lag_days"] == 1
    assert out["nav_is_target_day"] is False
    assert out["premium_pct"] == pytest.approx((2.05 / 2.0 - 1.0) * 100.0)
    assert out["premium_basis"] == "official_nav_lagged"
    assert out["premium_reason"] == "official_nav"

    assert out["expected_trade_date"] == "2026-12-16"
    assert out["data_fresh"] is True
    assert "fresh_reason" not in out
    assert out["tier"] == "L4"

    # 只请求新口径的理杏仁端点，不再有 hot/f_as 或实时快照。
    assert [p for p, _ in paths] == ["/cn/fund/fees", "/cn/fund/candlestick",
                                     "/cn/fund/net-value"]
    assert targets == ["2026-12-16"]
    assert all(payload["endDate"] <= "2026-12-16" for _, payload in paths)

    # 旧字段/旧 mode 不再存在；缓存键不含 mode。
    for k in ("size", "size_date", "premium_date", "live_price", "live_iopv",
              "live_premium_pct", "live_size_yi", "live_asof", "iopv",
              "mode"):
        assert k not in out, k
    assert (tmp_path / "etf_metrics" / "513100_2026-12-16.json").is_file()
    assert not list((tmp_path / "etf_metrics").glob("*postclose*"))
    with pytest.raises(TypeError):
        etf_data.fetch("513100", force=True, as_of="2026-12-16", mode="postclose")


def test_fetch_future_nav_rows_are_truncated(monkeypatch, tmp_path):
    """未来（12-17）净值行不得被采用；取 <= as_of 的最新官方净值。"""
    import etf_data
    _pin_trading_days(monkeypatch, _CAL)
    shares = 1.5e8
    rows = _standard_rows("2026-12-16", price=2.05, nav_day="2026-12-15", nav=2.0)
    _setup_fetch_env(
        monkeypatch, tmp_path,
        shares_map={"513100": _share_record("2026-12-16", shares)},
        fees=rows["fees"], bars=rows["bars"],
        navs=rows["navs"] + [{"date": "2026-12-17", "netValue": 9.9},
                             {"date": "2026-12-18", "netValue": 8.8}],
        lsjz=[{"FSRQ": "2026-12-17", "DWJZ": "9.9"},
              {"FSRQ": "2026-12-15", "DWJZ": "2.0"}])
    out = etf_data.fetch("513100", force=True, as_of="2026-12-16")
    assert out["nav_date"] == "2026-12-15" and out["nav"] == pytest.approx(2.0)
    assert out["trade_date"] == "2026-12-16"
    assert out["premium_basis"] == "official_nav_lagged"
    assert out["premium_pct"] == pytest.approx(2.5)
    assert out["size_yi"] == pytest.approx(shares * 2.0 / 1e8)
    assert out["data_fresh"] is True
    assert out["tier"] == "L4"


def test_fetch_future_shares_date_is_rejected(monkeypatch, tmp_path):
    """份额日期晚于目标日（未来/前视）不得采用：规模不可计算、不新鲜。"""
    import etf_data
    _pin_trading_days(monkeypatch, _CAL)
    rows = _standard_rows("2026-12-16")
    _setup_fetch_env(
        monkeypatch, tmp_path,
        shares_map={"513100": _share_record("2026-12-17", 1.5e8)},
        fees=rows["fees"], bars=rows["bars"], navs=rows["navs"],
        lsjz=[{"FSRQ": "2026-12-16", "DWJZ": "2.0"}])
    out = etf_data.fetch("513100", force=True, as_of="2026-12-16")
    assert out["shares_date"] == "2026-12-17"  # 保留接口返回的真实日期，不伪造成目标日
    assert out["size_yi"] is None
    assert "size_source" not in out
    assert out["data_fresh"] is False
    assert "shares_date=2026-12-17" in out["fresh_reason"]
    assert out["tier"] != "L4"


def test_fetch_missing_shares_is_not_fresh(monkeypatch, tmp_path):
    """官方份额缺失：size_yi=None、data_fresh=False，绝不拿旧来源/市值冒充。"""
    import etf_data
    _pin_trading_days(monkeypatch, _CAL)
    rows = _standard_rows("2026-12-16", price=2.1, nav_day="2026-12-16", nav=2.1)
    _setup_fetch_env(
        monkeypatch, tmp_path, shares_map={},
        fees=rows["fees"], bars=rows["bars"], navs=rows["navs"],
        lsjz=[{"FSRQ": "2026-12-16", "DWJZ": "2.1"}])
    out = etf_data.fetch("510300", force=True, as_of="2026-12-16")
    assert out.get("shares") is None
    assert not out.get("shares_date")
    assert out["size_yi"] is None
    assert "size_source" not in out
    assert "shares_date" in out["fresh_reason"] and "缺失" in out["fresh_reason"]
    assert out["data_fresh"] is False
    assert out["tier"] != "L4"
    # 折溢价仍然只基于目标日收盘与官方净值，不因份额缺失改用其它来源。
    assert out["premium_basis"] == "official_nav_same_day"


def test_fetch_older_official_shares_date_is_kept_and_fresh(monkeypatch, tmp_path):
    """<= 目标日的最新已披露份额（12-15）可用，但必须保留真实 shares_date。"""
    import etf_data
    _pin_trading_days(monkeypatch, _CAL)
    shares = 2.0e8
    rows = _standard_rows("2026-12-16", price=2.05, nav_day="2026-12-15", nav=2.0)
    _setup_fetch_env(
        monkeypatch, tmp_path,
        shares_map={"513100": _share_record("2026-12-15", shares)},
        fees=rows["fees"], bars=rows["bars"], navs=rows["navs"],
        lsjz=[{"FSRQ": "2026-12-15", "DWJZ": "2.0"}])
    out = etf_data.fetch("513100", force=True, as_of="2026-12-16")
    assert out["shares_date"] == "2026-12-15"
    assert out["trade_date"] == "2026-12-16"
    assert out["nav_date"] == "2026-12-15"
    assert out["size_yi"] == pytest.approx(shares * 2.0 / 1e8)
    assert out["data_fresh"] is True
    assert out["tier"] == "L4"


def test_fetch_stale_price_is_not_fresh_even_with_official_shares(monkeypatch, tmp_path):
    """价格只取目标日已完成收盘：12-16 目标日只有 12-10 收盘 → 不新鲜、不 L4。"""
    import etf_data
    _pin_trading_days(monkeypatch, _CAL)
    old = "2026-12-10"
    rows = _standard_rows(old, price=2.0, nav_day=old, nav=2.0)
    _setup_fetch_env(
        monkeypatch, tmp_path,
        shares_map={"510300": _share_record("2026-12-16", 1.5e8)},
        fees=[{"date": "2026-12-16", "m_f_r": 0.005, "c_f_r": 0.001}],
        bars=rows["bars"], navs=rows["navs"],
        lsjz=[{"FSRQ": old, "DWJZ": "2.0"}])
    out = etf_data.fetch("510300", force=True, as_of="2026-12-16")
    assert out["trade_date"] == old
    assert out["nav_date"] == old
    assert out["expected_trade_date"] == "2026-12-16"
    assert out["data_fresh"] is False
    assert "trade_date=2026-12-10" in out["fresh_reason"]
    assert out["tier"] != "L4"
    assert out["expected_trade_date"] == "2026-12-16"


def test_apply_freshness_lag_and_future_guard():
    """_apply_freshness 纯规则：滞后净值标 lagged；未来/缺失日期不新鲜。"""
    import etf_data
    base = {"trade_date": "2026-12-16", "volume": 100.0, "size_yi": 3.0,
            "fee_complete": True, "premium_pct": 2.5,
            "premium_basis": "official_nav_lagged",
            "shares_date": "2026-12-15", "nav_date": "2026-12-15"}
    out = etf_data._apply_freshness(dict(base), dt.date(2026, 12, 16),
                                    area="cn", code="513100")
    assert out["expected_trade_date"] == "2026-12-16"
    assert out["data_fresh"] is True
    assert "fresh_reason" not in out
    assert out["nav_date_relation"] == "lagged"
    assert out["nav_lag_days"] == 1
    assert out["tier"] == "L4"

    same = {**base, "nav_date": "2026-12-16", "premium_basis": "official_nav_same_day"}
    out_same = etf_data._apply_freshness(dict(same), dt.date(2026, 12, 16),
                                         area="cn", code="513100")
    assert out_same["nav_date_relation"] == "same_day"
    assert out_same["nav_lag_days"] == 0
    assert out_same["tier"] == "L4"

    # 未来净值 / 未来份额：不新鲜，不 L4。
    for key, value in (("nav_date", "2026-12-17"),
                       ("shares_date", "2026-12-17"),
                       ("trade_date", "2026-12-17")):
        bad = {**base, key: value}
        got = etf_data._apply_freshness(dict(bad), dt.date(2026, 12, 16),
                                        area="cn", code="513100")
        assert got["data_fresh"] is False, key
        assert f"{key}=" in got["fresh_reason"], key
        assert got["tier"] != "L4", key
    # 缺失份额/净值日期也不新鲜。
    for key in ("shares_date", "nav_date"):
        got = etf_data._apply_freshness({k: v for k, v in base.items() if k != key},
                                        dt.date(2026, 12, 16), area="cn", code="513100")
        assert got["data_fresh"] is False, key
        assert f"{key}=缺失" in got["fresh_reason"], key
        assert got["tier"] != "L4", key
def test_official_shares_map_does_not_stop_on_one_empty_backday(monkeypatch):
    import etf_data
    import etf_shares
    etf_data._SHARES_MAP_CACHE.clear()
    rows_by_day = {
        "2026-12-18": {"510300": {"shares": 1, "shares_date": "2026-12-18", "shares_source": "SSE"}},
        "2026-12-17": {},
        "2026-12-16": {"159915": {"shares": 2, "shares_date": "2026-12-16", "shares_source": "SZSE"}},
    }
    seen = []
    def fake_load(target, **kw):
        seen.append((target, kw))
        return rows_by_day.get(target, {})
    monkeypatch.setattr(etf_shares, "load_official_shares", fake_load)
    try:
        got = etf_data._official_shares_map("2026-12-18")
        assert set(got) == {"510300", "159915"}
        assert any(x[0] == "2026-12-16" for x in seen)
    finally:
        etf_data._SHARES_MAP_CACHE.clear()
