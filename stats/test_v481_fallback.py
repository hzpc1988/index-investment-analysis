# -*- coding: utf-8 -*-
"""v481：T/T-1/T-2 日期窗口回退（screen + distribution）的针对性测试。"""
from __future__ import annotations

import datetime as dt
import json
from types import SimpleNamespace

import pytest

import valuation_window as vw


def _weekdays(start: dt.date, end: dt.date) -> list[dt.date]:
    out, cur = [], start
    while cur <= end:
        if cur.weekday() < 5:
            out.append(cur)
        cur += dt.timedelta(days=1)
    return out


def _pin(monkeypatch, cals: dict[str, list[dt.date]]):
    import etf_data
    monkeypatch.setenv("IIA_OFFICIAL_CALENDAR",
                       str(__import__("pathlib").Path(__file__).with_name("_no_official_calendar.json")))
    monkeypatch.setattr(etf_data, "market_trading_dates",
                        lambda area, end=None, code=None: [
                            d for d in cals.get(area, []) if end is None or d <= end])
    etf_data.clear_market_calendar_cache()


# ---------------------------------------------------------------- 窗口 helper
def test_trading_window_uses_real_calendar_for_all_markets_and_stops_at_t2(monkeypatch):
    import etf_data, official_calendar
    cal = [dt.date(2026, 9, 28), dt.date(2026, 9, 29), dt.date(2026, 9, 30),
           dt.date(2026, 10, 8), dt.date(2026, 10, 9)]
    monkeypatch.setattr(official_calendar, "previous_open", lambda area, d: None)
    monkeypatch.setattr(etf_data, "market_trading_dates",
                        lambda area, end=None, code=None: [d for d in cal if d <= end])
    for area in ("cn", "hk", "us"):
        # 国庆周中假期：T=10-09, T-1=10-08, T-2=09-30；自然日 10-07 不是交易日
        assert vw.trading_window(area, dt.date(2026, 10, 9)) == [
            dt.date(2026, 10, 9), dt.date(2026, 10, 8), dt.date(2026, 9, 30)]
        # 再往前一天也不会越过 T-2 扩展到 T-3
        assert vw.trading_window(area, dt.date(2026, 10, 8))[-1] == dt.date(2026, 9, 29)


def test_trading_window_prefers_official_previous_open(monkeypatch):
    import official_calendar
    monkeypatch.setattr(official_calendar, "previous_open",
                        lambda area, d: {dt.date(2026, 12, 15): dt.date(2026, 12, 14),
                                         dt.date(2026, 12, 14): dt.date(2026, 12, 11)}.get(d))
    assert vw.trading_window("cn", dt.date(2026, 12, 15)) == [
        dt.date(2026, 12, 15), dt.date(2026, 12, 14), dt.date(2026, 12, 11)]


# ---------------------------------------------------------------- screen
def _daily_ending(last: dt.date, cal: list[dt.date], n: int = 180):
    ds = [d for d in cal if d <= last][-n:]
    return [SimpleNamespace(date=d, pe=10.0 + i * 0.1, pb=1.0 + i * 0.01,
                            ps=2.0 + i * 0.02) for i, d in enumerate(ds)]


def _run_screen_one(monkeypatch, daily, target: dt.date):
    import screen
    from index_universe import IndexInfo
    from stats import percentile
    info = IndexInfo(area="cn", code="000300", name="沪深300")
    monkeypatch.setattr(screen, "RUN_END", target)
    monkeypatch.setattr(screen, "_tracking_has_etf", lambda info, ds: True)
    monkeypatch.setattr(screen, "_candidate_b_lookup", lambda *a, **k: {
        "available": True, "rows": [{}], "historical_complete": True})

    def fake_pcts(ds, key):
        pcts, masks = {}, {}
        for m, f in (("PE", "pe"), ("PB", "pb"), ("PS", "ps")):
            pcts[m] = percentile.expanding_percentiles_missing(
                [getattr(p, f, None) for p in ds])
            masks[m] = percentile.zone_gate_mask(pcts[m])
        cur = {m: pcts[m][-1] for m in ("PE", "PB", "PS")}
        return pcts, masks, cur
    monkeypatch.setattr(screen, "_pcts", fake_pcts)
    monkeypatch.setattr(screen, "_gate_info", lambda seq: {"ready": True})
    monkeypatch.setattr(screen, "_etf_judge", lambda info, ds: {
        "status": "reject", "reason": "stub_after_selection", "note": "stub"})

    class DS:
        def fetch_fundamental(self, *a, **k):
            return SimpleNamespace(ok=True, daily=daily, degraded=False, reason="", data=[])
    return screen.screen_one(info, DS()), fake_pcts


def test_screen_metric_independent_fallback_and_percentile_at_actual_date(monkeypatch):
    target = dt.date(2026, 12, 15)  # T-1=12-14, T-2=12-11
    cal = _weekdays(dt.date(2026, 6, 1), dt.date(2026, 12, 18))
    _pin(monkeypatch, {"cn": cal})
    daily = _daily_ending(target, cal)
    pos = {p.date: i for i, p in enumerate(daily)}
    daily[pos[target]].pe = None                       # PE 用 T-1
    daily[pos[dt.date(2026, 12, 14)]].ps = None        # PS 用 T-2
    daily[pos[target]].ps = None
    row, fake_pcts = _run_screen_one(monkeypatch, daily, target)
    pcts, _masks, _ = fake_pcts(daily, "cn_000300")
    assert row.status != "unjudged", row.fail_reason
    assert row.data_end == target.isoformat()
    assert row.metric_dates == {"PE": "2026-12-14", "PB": "2026-12-15",
                                "PS": "2026-12-11"}
    assert row.metric_fallback == {"PE": True, "PB": False, "PS": True}
    assert row.metric_fallback_reason == {"PE": "T-1", "PB": "T",
                                          "PS": "T-2"}
    assert row.current_values["PE"] == pytest.approx(daily[pos[dt.date(2026, 12, 14)]].pe)
    assert row.current_values["PS"] == pytest.approx(daily[pos[dt.date(2026, 12, 11)]].ps)
    assert row.current_pcts["PE"] == pcts["PE"][pos[dt.date(2026, 12, 14)]]
    assert row.current_pcts["PS"] == pcts["PS"][pos[dt.date(2026, 12, 11)]]
    assert row.current_pcts["PS"] != pcts["PS"][-1]
    assert "PE 2026-12-14（T-1）" in row.note
    assert "PS 2026-12-11（T-2）" in row.note


def test_screen_missing_metric_beyond_t2_and_overall_date_guards(monkeypatch):
    target = dt.date(2026, 12, 15)
    cal = _weekdays(dt.date(2026, 6, 1), dt.date(2026, 12, 18))
    _pin(monkeypatch, {"cn": cal})
    # PE 在 T/T-1/T-2 全无值，但 T-3 有值：不得取 T-3
    daily = _daily_ending(target, cal)
    pos = {p.date: i for i, p in enumerate(daily)}
    for d in (target, dt.date(2026, 12, 14), dt.date(2026, 12, 11)):
        daily[pos[d]].pe = None
    daily[pos[dt.date(2026, 12, 10)]].pe = 999.0
    row, _ = _run_screen_one(monkeypatch, daily, target)
    assert row.status == "unjudged"
    assert vw.EMPTY_REASON in row.fail_reason
    assert row.metric_dates["PE"] is None and row.current_values["PE"] is None
    assert row.current_pcts["PE"] is None
    assert row.metric_fallback_reason["PE"] == vw.EMPTY_REASON
    assert f"PE {vw.EMPTY_REASON}" in row.note
    assert "PB" in row.metric_dates and row.metric_dates["PB"] == target.isoformat()

    # daily 整体到 T-1/T-2：窗口内允许继续
    for lag, label in ((1, "T-1"), (2, "T-2")):
        d = _daily_ending(target, cal)[:-lag]
        r2, _ = _run_screen_one(monkeypatch, d, target)
        assert r2.status != "unjudged", (lag, r2.fail_reason)
        assert r2.data_end == d[-1].date.isoformat()
        assert r2.metric_fallback_reason["PE"] == label
        assert f"（{label}）" in r2.metric_detail["PE"]["label"] or label in r2.metric_detail["PE"]["label"]

    # 整体早于 T-2：unjudged
    d3 = _daily_ending(target, cal)[:-3]
    r3, _ = _run_screen_one(monkeypatch, d3, target)
    assert r3.status == "unjudged" and "未更新至指定历史交易日" in r3.fail_reason
    assert not r3.current_pcts

    # 未来值一律排除
    cal_future = _weekdays(dt.date(2026, 6, 1), dt.date(2026, 12, 18))
    df = _daily_ending(dt.date(2026, 12, 16), cal_future)
    rf, _ = _run_screen_one(monkeypatch, df, target)
    assert rf.status == "unjudged" and "晚于指定历史交易日" in rf.fail_reason
    assert not rf.current_pcts


def _fallback_row(area="cn", code="000300", target=dt.date(2026, 12, 15)):
    import screen
    tgt = target.isoformat()
    end = (target - dt.timedelta(days=1)).isoformat()  # T-1
    detail = {m: {"metric": m, "date": end, "value": 10.0, "pct": 0.1,
                  "offset": 1, "fallback": True, "label": "T-1",
                  "reason": "T-1"} for m in vw.METRICS}
    return screen.Row(
        area=area, code=code, name="沪深300", status="selected",
        data_end=end, target_date=tgt,
        metric_dates={m: end for m in vw.METRICS},
        metric_fallback={m: True for m in vw.METRICS},
        metric_fallback_reason={m: "T-1" for m in vw.METRICS},
        metric_detail=detail, fallback_note="估值最新数据日期（指定历史交易日 T=" + tgt + "）：PE 等",
        etf={"code": "510300", "name": "300ETF", "size": 3.0, "size_yi": 3.0,
             "trade_date": tgt, "shares_date": tgt, "nav_date": tgt,
             "expected_trade_date": tgt, "data_fresh": True, "tier": "L4",
             "fee_complete": True, "manage_fee": 0.005, "custody_fee": 0.001})


def test_row_cache_and_write_outputs_accept_only_legal_window_fallback(monkeypatch, tmp_path):
    import screen
    from index_universe import IndexInfo
    from stats import percentile
    target = dt.date(2026, 12, 15)
    cal = _weekdays(dt.date(2026, 6, 1), dt.date(2026, 12, 18))
    _pin(monkeypatch, {"cn": cal})
    # 此用例只测窗口校验：让 _pcts 不写盘
    monkeypatch.setattr(percentile, "WINDOW", 100)
    monkeypatch.setattr(screen, "RUN_END", target)
    info = IndexInfo(area="cn", code="000300", name="沪深300")
    row = _fallback_row()
    rd = row.as_dict()
    assert screen._row_cache_fresh(info, rd, target) is True
    # 旧缓存/缺少每指标日期元数据：不允许
    old = _fallback_row()
    old.metric_dates = {}
    old.metric_detail = {}
    assert screen._row_cache_fresh(info, old.as_dict(), target) is False
    # 超窗（T-3）不允许
    bad = _fallback_row()
    bad.data_end = "2026-12-10"
    assert screen._row_cache_fresh(info, bad.as_dict(), target) is False
    # write_outputs 不得把合法 T-1 回退行降为未判定
    counts = screen.write_outputs([row], tmp_path / "out")
    assert counts["selected"] == 1 and counts["unjudged"] == 0
    assert counts["conservative_data_end_by_area"]["cn"] == "2026-12-14"
    csv = (tmp_path / "out" / "selected.csv").read_text(encoding="utf-8-sig")
    assert "T-1" in csv and "2026-12-14" in csv
    # 无元数据的旧落后行仍降级
    stale = _fallback_row()
    stale.metric_dates, stale.metric_detail = {}, {}
    c2 = screen.write_outputs([stale], tmp_path / "out2")
    assert c2["unjudged"] == 1 and stale.status == "unjudged"


# ---------------------------------------------------------------- distribution
def _dist_daily(last: dt.date, cal: list[dt.date], n: int = 260):
    ds = [d for d in cal if d <= last][-n:]
    return [SimpleNamespace(date=d, pe=10.0 + (i % 40), pb=1.0 + (i % 40) * 0.1,
                            ps=2.0 + (i % 40) * 0.2) for i, d in enumerate(ds)]


def test_distribution_load_one_accepts_window_and_rejects_beyond_t2(monkeypatch):
    import distribution
    from index_universe import IndexInfo
    from stats import distribution_cache
    monkeypatch.setattr(distribution_cache, "load", lambda *a, **k: None)
    monkeypatch.setattr(distribution_cache, "save", lambda *a, **k: None)
    monkeypatch.setenv("IIA_DATA_END_CN", "2026-12-15")
    cal = _weekdays(dt.date(2026, 6, 1), dt.date(2026, 12, 18))
    _pin(monkeypatch, {"cn": cal})
    info = IndexInfo(area="cn", code="000001", name="上证指数")

    class DS:
        def __init__(self, daily, degraded=False):
            self.daily, self.degraded = daily, degraded

        def fetch_fundamental(self, *a, **k):
            return SimpleNamespace(ok=True, daily=self.daily, data=[],
                                   degraded=self.degraded, reason="")
    for last in (dt.date(2026, 12, 14), dt.date(2026, 12, 11)):
        dates, *_ = distribution.load_one(info, DS(_dist_daily(last, cal)))
        assert dates[-1] == last
    with pytest.raises(RuntimeError, match="未达最新交易日"):
        distribution.load_one(info, DS(_dist_daily(dt.date(2026, 12, 10), cal)))
    with pytest.raises(RuntimeError, match="降级"):
        distribution.load_one(info, DS(_dist_daily(dt.date(2026, 12, 14), cal), degraded=True))


def test_distribution_main_counts_actual_dates_and_reports_fallback(monkeypatch, tmp_path):
    import data_source
    import distribution
    import index_universe as iu
    from stats import distribution_cache
    monkeypatch.setattr(distribution_cache, "load", lambda *a, **k: None)
    monkeypatch.setattr(distribution_cache, "save", lambda *a, **k: None)
    monkeypatch.setenv("IIA_ATLAS_CHILD", "1")
    monkeypatch.setenv("IIA_DATA_END_CN", "2026-12-15")
    cal = _weekdays(dt.date(2026, 1, 1), dt.date(2026, 12, 18))
    _pin(monkeypatch, {"cn": cal})
    items = [iu.IndexInfo(area="cn", code=c, name=n) for c, n in (
        ("000001", "上证指数"), ("000300", "沪深300"), ("000905", "中证500"),
        ("000906", "中证800"))]
    monkeypatch.setattr(iu, "get_universe", lambda *a, **k: iu.Universe(
        items, "cache", area_status={"cn": "cache", "hk": "cache", "us": "cache"}))
    by_code = {"000001": dt.date(2026, 12, 15), "000300": dt.date(2026, 12, 14),
               "000905": dt.date(2026, 12, 11), "000906": dt.date(2026, 12, 10)}

    class FakeDS:
        def __init__(self, *a, **k):
            pass

        def fetch_fundamental(self, code, start, end, area=None, **k):
            return SimpleNamespace(ok=True, daily=_dist_daily(by_code[code], cal),
                                   data=[], degraded=False, reason="")
    monkeypatch.setattr(data_source, "DataSource", FakeDS)
    out = tmp_path / "dist"
    rc = distribution.main(["--distribution-only", "--codes",
                            "000001,000300,000905,000906", "--out", str(out),
                            "--workers", "1"])
    assert rc == 0, rc
    failures = json.loads((out / "failures.json").read_text(encoding="utf-8"))
    assert len(failures) == 1 and failures[0]["code"] == "000906"
    assert "未达最新交易日" in failures[0]["reason"]
    manifest = json.loads((out / "number_manifest.json").read_text(encoding="utf-8"))
    assert manifest["date"] == "2026-12-15" and manifest["loaded"] == 3
    assert manifest["window_by_area"]["cn"] == ["2026-12-15", "2026-12-14", "2026-12-11"]
    fb = {x["code"]: x for x in manifest["fallback_indices"]}
    assert set(fb) == {"000300", "000905"}
    assert fb["000300"]["last_date"] == "2026-12-14" and fb["000300"]["label"] == "T-1"
    assert fb["000905"]["last_date"] == "2026-12-11" and fb["000905"]["label"] == "T-2"
    # 按实际日期计数：T 只有 000001；T-1 有 000001+000300；T-2 再加 000905
    hm = json.loads((out / "history_manifest.json").read_text(encoding="utf-8"))
    pe_hist = {x["date"]: x["denom"] for x in hm["history"]["PE"]}
    assert pe_hist["2026-12-15"] == 1
    assert pe_hist["2026-12-14"] == 2
    assert pe_hist["2026-12-11"] == 3
    import csv as _csv
    with (out / "distribution_PE.csv").open(encoding="utf-8-sig") as _f:
        csv_rows = list(_csv.DictReader(_f))
    csv_last = csv_rows[-1]
    assert csv_last["日期"] == "2026-12-15" and csv_last["计入指数数"] == "1"
    assert sum(int(csv_last[f"{z}只数"]) for z in distribution.ZONES) == 1
    # 低分母尾日如实保留，不因前几日分母更大而删。
    assert any(r["日期"] == "2026-12-15" for r in csv_rows)
    md = (out / "report.md").read_text(encoding="utf-8")
    assert "最新数据日期取数指数" not in md and "000300" not in md
    assert "T-1" not in md and "000905" not in md and "000906" not in md
    assert "指标窗口缺口（不计入）" not in md
    html = next(out.glob("估值分布_*.html")).read_text(encoding="utf-8")
    # v485：HTML 不再输出顶部重复的“最新数据日期取数”独立块；页头只留最新交易日。
    assert "最新数据日期取数" not in html and "fallback-summary" not in html
    # 最新交易日是日历事实（环境指定 2026-12-15），不等同于任何指数的实际数据日；
    # 各指标真实末端（PE 到 12-15）仍保留在完整日期轴/原始CSV，不按完整性日期截断。
    assert "指定历史交易日 2026-12-15" in html
    assert manifest["conservative_data_end_by_area"]["cn"] == "2026-12-11"
    assert manifest["raw_data_end_by_area"]["cn"] == "2026-12-15"
    assert manifest["end_by_metric"]["PE"] == "2026-12-15"
    assert "指标窗口缺口（不计入）" not in html
