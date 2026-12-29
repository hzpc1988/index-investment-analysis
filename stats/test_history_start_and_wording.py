# -*- coding: utf-8 -*-
"""A/C/D/E 收口：上市日起取数、前置补数探测、零值边界、有效样本与方法说明。"""
from __future__ import annotations

import datetime as dt
import json
from types import SimpleNamespace

import pytest

import contracts
import distribution
import report_oracle_checks as ROC
from index_universe import IndexInfo


def _days(end: dt.date, n: int) -> list[dt.date]:
    return [end - dt.timedelta(days=i) for i in reversed(range(n))]


def _raw_rows(dates: list[dt.date], *, pe: float = 10.0) -> list[dict]:
    return [{"date": d.isoformat(), "cp": 100.0, "pe_ttm.mcw": pe,
             "pb.mcw": 1.0, "ps_ttm.mcw": 2.0, "dyr.mcw": 0.02, "mc": 1e12}
            for d in dates]


# ------------------------------------------------------------------ A 起点
def test_fetch_start_uses_actual_launch_never_clamps_to_2000():
    assert distribution._fetch_start(IndexInfo(
        area="hk", code="HSI", name="恒生指数", launch_date="1989-03-09"
    )) == dt.date(1989, 3, 9)
    assert distribution._fetch_start(IndexInfo(
        area="us", code=".INX", name="标普500", launch_date="1957-03-04"
    )) == dt.date(1957, 3, 4)
    assert distribution._fetch_start(IndexInfo(
        area="cn", code="000300", name="沪深300", launch_date="2005-04-08"
    )) == dt.date(2005, 4, 8)
    # 上市日缺失：只用技术下限向数据源问最早可得，不是业务起点，也不再默认 2000-01-01。
    missing = distribution._fetch_start(IndexInfo(area="cn", code="X", name="X"))
    assert missing == distribution.TECHNICAL_FETCH_FLOOR
    assert missing != dt.date(2000, 1, 1)
    assert missing < dt.date(1957, 3, 4)


def test_front_probe_requests_launch_to_day_before_first_and_classifies(monkeypatch):
    info = IndexInfo(area="hk", code="HSI", name="恒生指数", launch_date="1989-03-09")
    launch, first = dt.date(1989, 3, 9), dt.date(2000, 1, 3)

    class DS:
        def __init__(self, mode):
            self.mode, self.calls = mode, []

        def fetch_fundamental(self, code, start, end, area=None, **kw):
            self.calls.append((code, start, end, area, kw.get("need_data")))
            if self.mode == "raise":
                raise RuntimeError("boom")
            if self.mode == "rows":
                return SimpleNamespace(ok=True, degraded=False, data=[
                    {"date": "1999-12-31", "cp": 1.0}], daily=[])
            if self.mode == "degraded":
                return SimpleNamespace(ok=False, degraded=True, data=[], reason="401")
            return SimpleNamespace(ok=False, degraded=False, data=[],
                                   reason="日频数据全部是占位行")

    ds = DS("rows")
    rows, status = distribution._front_probe(ds, info, launch, first)
    assert status == "backfilled" and rows[0]["date"] == "1999-12-31"
    assert ds.calls == [("HSI", launch, dt.date(2000, 1, 2), "hk", True)]

    assert distribution._front_probe(DS("empty"), info, launch, first) == ([], "upstream_empty")
    assert distribution._front_probe(DS("degraded"), info, launch, first) == ([], "unconfirmed")
    assert distribution._front_probe(DS("raise"), info, launch, first) == ([], "unconfirmed")
    ds2 = DS("rows")
    assert distribution._front_probe(ds2, info, launch, launch) == ([], "not_needed")
    assert ds2.calls == []


def test_load_one_requests_from_launch_without_raw_ds(monkeypatch):
    """无 raw_ds 的路径也必须从实际上市日请求，不能截在 2000-01-01。"""
    from stats import distribution_cache
    monkeypatch.setattr(distribution_cache, "load", lambda *a, **k: None)
    monkeypatch.setattr(distribution_cache, "save", lambda *a, **k: None)
    target = dt.date(2026, 12, 24)
    monkeypatch.setattr(distribution, "_cached_end", lambda info: target)
    monkeypatch.setattr(distribution._vw, "trading_window",
                        lambda area, end, code=None: [target])
    monkeypatch.setattr(distribution, "_pcts", lambda daily, key=None: (
        {m: [None] * len(daily) for m in ("PE", "PB", "PS")},
        {m: [False] * len(daily) for m in ("PE", "PB", "PS")}))
    dates = _days(target, 120)
    seen = []

    class DS:
        def fetch_fundamental(self, code, start, end, area=None, **kw):
            seen.append((code, start, end, area))
            return SimpleNamespace(
                ok=True, degraded=False, data=_raw_rows(dates),
                daily=[SimpleNamespace(date=d, pe=10.0, pb=1.0, ps=2.0) for d in dates])

    info = IndexInfo(area="hk", code="HSI", name="恒生指数", launch_date="1989-03-09")
    out = distribution.load_one(info, DS())
    assert seen == [("HSI", dt.date(1989, 3, 9), target, "hk")]
    assert len(out) == 5
    assert out[4]["launch_date"] == "1989-03-09"
    assert out[4]["first_date"] == dates[0].isoformat()


def test_load_one_raw_path_probes_front_gap_and_merges(monkeypatch):
    """raw 缓存从 2000 起步且上市日更早时，必须向数据源实测前置缺口。"""
    from stats import distribution_cache
    monkeypatch.setattr(distribution_cache, "load", lambda *a, **k: None)
    monkeypatch.setattr(distribution_cache, "save", lambda *a, **k: None)
    target = dt.date(2026, 12, 24)
    monkeypatch.setattr(distribution, "_cached_end", lambda info: target)
    monkeypatch.setattr(distribution._vw, "trading_window",
                        lambda area, end, code=None: [target])
    monkeypatch.setattr(distribution, "_pcts", lambda daily, key=None: (
        {m: [None] * len(daily) for m in ("PE", "PB", "PS")},
        {m: [False] * len(daily) for m in ("PE", "PB", "PS")}))
    dates = _days(target, 120)                 # 缓存行从 2026 开始（模拟旧缓存）
    rows = _raw_rows(dates)
    monkeypatch.setattr(distribution.data_source, "_read_cache",
                        lambda *a, **k: {"saved": "x", "data": rows})
    written = {}

    def fake_write(kind, area, code, payload):
        written.update(kind=kind, area=area, code=code, payload=payload)

    monkeypatch.setattr(distribution.data_source, "_write_cache", fake_write)
    probe_row = {"date": "1989-03-10", "cp": 1.0, "pe_ttm.mcw": 8.0,
                 "pb.mcw": 1.0, "ps_ttm.mcw": 2.0, "dyr.mcw": 0.01, "mc": 1e9}
    calls = []

    class RawDS:
        def fetch_fundamental(self, code, start, end, area=None, **kw):
            calls.append((start, end, area, kw.get("need_data")))
            return SimpleNamespace(ok=True, degraded=False, data=[probe_row], daily=[])

    class NoDS:
        def fetch_fundamental(self, *a, **k):
            raise AssertionError("raw 通道成功时不应再走主缓存 ds")

    info = IndexInfo(area="hk", code="HSI", name="恒生指数", launch_date="1989-03-09")
    out = distribution.load_one(info, NoDS(), RawDS())
    assert calls == [(dt.date(1989, 3, 9), dates[0] - dt.timedelta(days=1), "hk", True)]
    assert out[4]["front_probe"] == "backfilled"
    assert out[4]["first_date"] == "1989-03-10"
    assert written["kind"] == "raw_fundamental"
    assert min(r["date"] for r in written["payload"]["data"]) == "1989-03-10"
    # 未探测到更早数据也如实记缺口状态。
    calls.clear()

    class EmptyRawDS:
        def fetch_fundamental(self, code, start, end, area=None, **kw):
            calls.append((start, end))
            return SimpleNamespace(ok=False, degraded=False, data=[],
                                   reason="日频数据全部是占位行")

    out2 = distribution.load_one(info, NoDS(), EmptyRawDS())
    assert calls == [(dt.date(1989, 3, 9), dates[0] - dt.timedelta(days=1))]
    assert out2[4]["front_probe"] == "upstream_empty"
    assert out2[4]["first_date"] == dates[0].isoformat()


def test_history_start_facts_only_lists_launch_before_first_available():
    hsi = IndexInfo(area="hk", code="HSI", name="恒生指数", launch_date="1989-03-09")
    csi = IndexInfo(area="cn", code="000300", name="沪深300", launch_date="2005-04-08")
    datasets = [
        (hsi, [dt.date(2000, 1, 3), dt.date(2000, 1, 4)], {}, {}, {}, {
            "launch_date": "1989-03-09", "first_date": "2000-01-03",
            "front_probe": "upstream_empty"}),
        (csi, [dt.date(2005, 4, 8), dt.date(2005, 4, 11)], {}, {}, {}, {
            "launch_date": "2005-04-08", "first_date": "2005-04-08",
            "front_probe": "not_needed"}),
    ]
    facts = distribution._history_start_facts(datasets)
    assert facts["gap_count"] == 1
    gap = facts["gaps"][0]
    assert (gap["area"], gap["code"], gap["launch_date"], gap["first_date"]) == (
        "hk", "HSI", "1989-03-09", "2000-01-03")
    assert gap["gap_days"] == (dt.date(2000, 1, 3) - dt.date(1989, 3, 9)).days
    assert gap["front_probe"] == "upstream_empty"
    assert "2000-01-01" in facts["policy"] and "不是业务截断" in facts["policy"]
    assert "最早可用日不等于上市日" in facts["policy"]


def test_report_renders_history_start_gaps_in_html_and_markdown(tmp_path):
    d1 = dt.date(2026, 12, 23)
    counts = {d1: [1, 1, 1, 1, 1]}
    rows_by_metric = {label: distribution.build_rows(counts) for label, _ in distribution.METRICS}
    facts = {"policy": "自实际最早可用日频起算；2000-01-01 仅技术分段。",
             "gap_count": 1, "gaps": [{
                 "area": "us", "code": ".INX", "name": "标普500",
                 "launch_date": "1957-03-04", "first_date": "2000-01-04",
                 "gap_days": 15646, "front_probe": "upstream_empty"}]}
    meta = {
        "total": 1, "loaded": 1, "failures": [], "params": {"window": 100},
        "start": d1.isoformat(), "end": d1.isoformat(),
        "end_by_metric": {m: d1.isoformat() for m, _ in distribution.METRICS},
        "conservative_data_end_by_area": {"us": d1.isoformat()},
        "counts_by_area": {"us": 1}, "window_by_area": {}, "target_unconfirmed": [],
        "history_start": facts,
    }
    distribution.write_report(tmp_path, rows_by_metric, meta, "all")
    html = next(tmp_path.glob("估值分布_*.html")).read_text(encoding="utf-8")
    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    # 用户可见HTML/MD只保留日期/KPI/图/清单/明细/原始只数；历史起点说明与缺口
    # 列表不再塞进报告（仍在 manifest/内部记录里供审计）。
    for text in (html, md):
        for bad in ("数据起点与历史缺口", "1957-03-04", "2000-01-04", "15646",
                    "上游无更早数据（实测）", "不是任何指数的数据起点",
                    "表内首日", "有效性", "口径", "说明", "提示", "注："):
            assert bad not in text, bad


# ------------------------------------------------------------------ C 零值
def test_normalize_daily_zero_multiples_are_missing_negatives_kept():
    rows = [
        {"date": "2026-01-05", "cp": 100.0, "pe_ttm.mcw": 0.0, "pb.mcw": 0.0,
         "ps_ttm.mcw": 0.0, "dyr.mcw": 0.02, "mc": 1e12},
        {"date": "2026-01-06", "cp": 100.0, "pe_ttm.mcw": -5.0, "pb.mcw": -1.2,
         "ps_ttm.mcw": -3.0, "dyr.mcw": 0.0, "mc": 1e12},
    ]
    daily = contracts.normalize_daily(rows, code="X")
    a, b = daily
    assert a.pe is None and a.pb is None and a.ps is None
    assert a.dyr == 0.02                       # DYR 不是 PE/PB/PS 倍数，0 不删
    assert (b.pe, b.pb, b.ps) == (-5.0, -1.2, -3.0)
    assert b.dyr == 0.0


def test_normalize_fin_keeps_zero_net_profit_and_negative_equity():
    rows = [{
        "reportDate": "2026-04-28", "standardDate": "2026-03-31",
        "q": {"ps": {"npatoshopc": {"ttm": 0.0}, "toi": {"ttm": 0.0}},
              "bs": {"tetoshopc": {"t": -12.5}}},
    }]
    records, stats = contracts.normalize_fin(rows, code="X", area="cn")
    assert stats["kept"] == 1 and len(records) == 1
    r = records[0]
    assert r.np_ttm == 0.0 and r.equity == -12.5 and r.revenue_ttm == 0.0
    assert r.visible_from == dt.date(2026, 4, 28)


def test_market_data_path_skips_zero_even_if_normalize_is_bypassed():
    from stats import market_data
    dates = _days(dt.date(2026, 12, 24), 100)
    daily = [SimpleNamespace(date=d, pe=(0.0 if i == 99 else 10.0),
                             pb=1.0, ps=2.0) for i, d in enumerate(dates)]
    pcts, masks = market_data.compute(daily)
    assert pcts["PE"][98] is None and pcts["PE"][99] is None
    assert masks["PE"][99] is False
    assert pcts["PB"][99] is not None           # 同一行 PB 仍有有效分位


# ------------------------------------------------------------------ D/E 文案
def test_method_notes_and_independent_audit_copy_stay_identical():
    joined = "\n".join(distribution.METHOD_NOTES)
    assert tuple(distribution.METHOD_NOTES) == tuple(ROC._DIST_METHOD_NOTES)
    assert "PC估值排序：非负值在前、负值在后，同号内升序" in joined
    assert "PE/PB/PS 倍数 0 视为无效（无定义、无法计算）" in joined
    assert "净利润为 0 是有效财务事实" in joined
    assert "累计有效观测（非缺失、非零）" in joined and "满100个才出首个分位" in joined
    assert "至少2个有效观测" not in joined and "极端仅2个有效点" not in joined
    assert "不以2000-01-01作业务截断" in joined
    # 统一命名：去掉正式名称后不应再有旧称残留。
    assert "估值序" not in joined.replace("PC估值排序", "")
    assert "带符号估值升序" not in joined
