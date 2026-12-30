# -*- coding: utf-8 -*-
"""用户最终定稿日期口径回归：最新交易日/最新数据日期、全市场估值分布最新统计日、
后台完整日期轴、默认图与统计日之后原始记录、历史模式与旧术语清理。
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import re

import pytest

import distribution
import distribution_oracle as DO
import etf_data
import valuation_window as vw


def _empty_areas():
    return {a: [0, 0, 0, 0, 0] for a in ("cn", "hk", "us")}


def test_latest_trading_day_is_calendar_fact_intraday_and_weekend(monkeypatch):
    cst = dt.timezone(dt.timedelta(hours=8))
    cal = [dt.date(2026, 12, 24)]
    # 盘中 10:00、当天尚未收盘，也已经是“最新交易日”（不要求已收盘）。
    assert etf_data.resolve_target_date(
        "cn", None, today=dt.date(2026, 12, 25), dates=cal,
        now=dt.datetime(2026, 12, 25, 10, 0, tzinfo=cst)) == dt.date(2026, 12, 25)
    # 盘前也仍是当天（A股 2026-12-25 为官方开市日）。
    assert etf_data.resolve_target_date(
        "cn", None, today=dt.date(2026, 12, 25), dates=cal,
        now=dt.datetime(2026, 12, 25, 8, 0, tzinfo=cst)) == dt.date(2026, 12, 25)
    # 周末：不晚于当地日期(12-26)的最近交易日是 12-25。
    assert etf_data.resolve_target_date(
        "cn", None, today=dt.date(2026, 12, 26), dates=[],
        now=dt.datetime(2026, 12, 26, 12, 0, tzinfo=cst)) == dt.date(2026, 12, 25)
    # 港股/美股 12-25 休市，最新交易日回退到 12-24（不是当天）。
    assert etf_data.resolve_target_date(
        "hk", None, today=dt.date(2026, 12, 25), dates=[dt.date(2026, 12, 24)],
        now=dt.datetime(2026, 12, 25, 10, 0, tzinfo=cst)) == dt.date(2026, 12, 24)
    assert etf_data.resolve_target_date(
        "us", None, today=dt.date(2026, 12, 25), dates=[dt.date(2026, 12, 24)],
        now=dt.datetime(2026, 12, 26, 0, 0, tzinfo=cst)) == dt.date(2026, 12, 24)


def test_intraday_target_can_be_today_while_field_data_is_t_minus_one_or_two():
    target = dt.date(2026, 12, 25)
    window = vw.trading_window("cn", target, dates=[dt.date(2026, 12, 25),
                                                     dt.date(2026, 12, 24),
                                                     dt.date(2026, 12, 23)])
    assert window == [dt.date(2026, 12, 25), dt.date(2026, 12, 24), dt.date(2026, 12, 23)]
    picks = {
        "PE": {"date": "2026-12-24", "fallback": True, "label": "T-1"},
        "PB": {"date": "2026-12-24", "fallback": True, "label": "T-1"},
        "PS": {"date": "2026-12-23", "fallback": True, "label": "T-2"},
    }
    text = vw.fallback_summary(picks, target)
    assert text.startswith("估值最新数据日期（最新交易日 T=2026-12-25）：")
    assert "PE 2026-12-24（T-1）" in text and "PS 2026-12-23（T-2）" in text
    assert "实际数据日" not in text and "目标交易日" not in text
    # 最新数据日期不得晚于该市场最新交易日：越窗/前视被拒绝。
    assert vw.window_offset("2026-12-26", window) is None
    assert vw.actual_date_label("2026-12-24", window) == "T-1"


def test_date_mode_words_latest_vs_specified_history(monkeypatch):
    monkeypatch.delenv("IIA_DATE_MODE", raising=False)
    monkeypatch.delenv("IIA_DATA_END", raising=False)
    assert vw.date_mode() == "latest"
    latest = vw.area_date_fact("A股", 520, "2026-12-25", mode=vw.date_mode())
    assert latest == "A股（520）最新交易日 2026-12-25"
    monkeypatch.setenv("IIA_DATE_MODE", "historical")
    hist = vw.area_date_fact("A股", 520, "2026-12-24", mode=vw.date_mode())
    assert hist == "A股（520）指定历史交易日 2026-12-24"
    assert "最新交易日" not in hist


def _inc(counts, counts_by_area, metric, day, area, zone, n=1):
    counts.setdefault(metric, {}).setdefault(day, [0, 0, 0, 0, 0])[zone] += n
    areas = counts_by_area.setdefault(metric, {}).setdefault(
        day, {a: [0, 0, 0, 0, 0] for a in ("cn", "hk", "us")})
    areas[area][zone] += n


def test_stats_day_requires_a_and_hk_all_three_metrics_us_not_gate():
    d1, d2 = dt.date(2026, 12, 24), dt.date(2026, 12, 25)
    cba = {}
    for metric in ("PE", "PB", "PS"):
        for area in ("cn", "hk"):
            _inc({}, cba, metric, d1, area, 0)
        _inc({}, cba, metric, d2, "cn", 0)
    # d2 = 2026-12-25：A股三项都有；港股仅 PE/PB 有样本、PS 无样本 → 不能作为统一统计日。
    _inc({}, cba, "PE", d2, "hk", 0)
    _inc({}, cba, "PB", d2, "hk", 0)
    # 美股仅在 d2 的 PE 有真实样本：不作为门槛、也不把 d2 变成统一统计日。
    _inc({}, cba, "PE", d2, "us", 0)
    out = distribution.compute_stats_days(cba)
    assert out["latest_stats_day"] == "2026-12-24"
    assert out["stats_day_by_metric"] == {"PE": "2026-12-24", "PB": "2026-12-24",
                                          "PS": "2026-12-24"}
    assert out["stats_day_status"] == "unified"


def test_stats_day_falls_back_to_per_metric_latest_available_day():
    d0, d1, d2 = dt.date(2026, 12, 23), dt.date(2026, 12, 24), dt.date(2026, 12, 25)
    cba = {}
    for metric, day in (("PE", d2), ("PB", d1), ("PS", d0)):
        _inc({}, cba, metric, day, "cn", 0)
        _inc({}, cba, metric, day, "hk", 0)
    out = distribution.compute_stats_days(cba)
    assert out["latest_stats_day"] is None
    # 2026-12-25 港股休市：即使 A/H 都有样本，也不得作为最新统计日（真实开市门槛）。
    assert out["stats_day_status"] == "partial"
    assert out["stats_day_by_metric"] == {"PE": None, "PB": "2026-12-24",
                                          "PS": "2026-12-23"}


def test_stats_day_excludes_fake_jumps_on_market_holidays():
    # 真实休市日（A股春节/中秋/国庆）即使有 area=cn 观测也不得成为最新统计日。
    cba = {}
    for d in (dt.date(2016, 2, 12), dt.date(2021, 9, 21), dt.date(2024, 10, 7)):
        for metric in ("PE", "PB", "PS"):
            _inc({}, cba, metric, d, "cn", 0)
            _inc({}, cba, metric, d, "hk", 0)
    out = distribution.compute_stats_days(cba)
    assert out["latest_stats_day"] is None
    assert all(v is None for v in out["stats_day_by_metric"].values())
    # CN 2020 起才有 exchange_calendars 快照覆盖；2019-12-31 的 CN 未开市，
    # 因此即使 HK 已有官方历史日历，仍不能形成 A/H 共同统计日。
    _inc({}, cba, "PE", dt.date(2019, 12, 31), "cn", 0)
    _inc({}, cba, "PE", dt.date(2019, 12, 31), "hk", 0)
    assert distribution.compute_stats_days(cba)["stats_day_by_metric"]["PE"] is None


def test_full_axis_is_valid_vote_union_not_000001_or_a_first():
    d1, d2, d3, d4 = (dt.date(2026, 12, 22), dt.date(2026, 12, 23),
                      dt.date(2026, 12, 24), dt.date(2026, 12, 25))
    counts = {
        "PE": {d2: [1, 0, 0, 0, 0], d4: [0, 0, 1, 0, 0], d1: [0, 0, 0, 0, 0]},
        "PB": {d3: [0, 1, 0, 0, 0]},
        "PS": {d4: [1, 0, 0, 0, 0]},
    }
    axis = distribution.full_date_axis(counts)
    # 没有 000001 也能得到完整轴；A 股休市而港/美有票的 d3 也在轴内；0 票 d1 不出现。
    assert axis == [d2, d3, d4]
    rows = distribution.build_rows({d1: [0, 0, 0, 0, 0], d2: [1, 0, 0, 0, 0],
                                    d4: [0, 0, 1, 0, 0]})
    assert [r["日期"] for r in rows] == ["2026-12-23", "2026-12-25"]
    # 不为 0 分母出行、不画 0；各指标末端各自独立保留。
    assert all(r["计入指数数"] > 0 for r in rows)


def _main_tail_fixture(tmp_path):
    d0, d1, d2 = dt.date(2026, 12, 23), dt.date(2026, 12, 24), dt.date(2026, 12, 25)
    counts, cba = {}, {}
    for metric in ("PE", "PB", "PS"):
    # 历史 d0：仅A股有效样本，无港股 → A/H缺一，不进默认图，但保留完整轴。
        _inc(counts, cba, metric, d0, "cn", 1, 1)
        for z, n in ((0, 2), (1, 1), (2, 1)):
            _inc(counts, cba, metric, d1, "cn", z, n)
        _inc(counts, cba, metric, d1, "hk", 0, 1)
        _inc(counts, cba, metric, d2, "cn", 4, 1)
    # 美股只在 d1 的 PE 有真实样本；PB/PS 的 d1 无 US 样本 → 标未参与。
    _inc(counts, cba, "PE", d1, "us", 0, 1)
    rows = {m: distribution.build_rows(counts.get(m, {})) for m in ("PE", "PB", "PS")}
    stats = distribution.compute_stats_days(cba)
    assert stats["latest_stats_day"] == d1.isoformat()
    distribution.attach_market_metadata(rows, cba, stats)
    meta = {
        "total": 3, "loaded": 3, "failures": [], "start": d0.isoformat(),
        "end": d2.isoformat(),
        "end_by_metric": {m: d2.isoformat() for m in ("PE", "PB", "PS")},
        "latest_stats_day": stats["latest_stats_day"],
        "stats_day_by_metric": stats["stats_day_by_metric"],
        "stats_day_status": stats["stats_day_status"],
        "latest_trading_day_by_area": {"cn": "2026-12-25", "hk": "2026-12-24",
                                       "us": "2026-12-24"},
        "date_mode": "latest",
        "params": {"window": 100}, "counts_by_area": {"cn": 2, "hk": 1, "us": 1},
        "window_by_area": {"cn": ["2026-12-25", "2026-12-24", "2026-12-23"],
                           "hk": ["2026-12-24", "2026-12-23", "2026-12-22"],
                           "us": ["2026-12-24", "2026-12-23", "2026-12-22"]},
        "fallback_indices": [], "metric_gaps": [], "target_unconfirmed": [],
        "conservative_data_end_by_area": {"cn": "2026-12-25", "hk": "2026-12-24", "us": "2026-12-24"},
    }
    distribution.write_report(tmp_path, rows, meta, "all")
    for label in ("PE", "PB", "PS"):
        distribution.write_csv(tmp_path / f"distribution_{label}.csv", rows[label])
        distribution.write_csv(tmp_path / f"distribution_{label}_main.csv",
                               [r for r in rows[label] if r.get("_in_main_stats")])
    html = next(tmp_path.glob("估值分布_*.html")).read_text(encoding="utf-8")
    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    return d0, d1, d2, rows, html, md


def test_main_kpi_chart_and_md_stop_at_stats_day_but_tail_is_retained(tmp_path):
    d0, d1, d2, rows, html, md = _main_tail_fixture(tmp_path)
    # 页头只展示最新交易日三市场 + 全市场估值分布最新统计日（不把最新数据日期放页头）。
    assert "A股（2）最新交易日 2026-12-25" in html
    assert "港股（1）最新交易日 2026-12-24" in html
    assert "美股（1）最新交易日 2026-12-24" in html
    assert "全市场估值分布最新统计日：2026-12-24" in html
    for label in ("pe", "pb", "ps"):
        sec = re.search(rf'<section[^>]*id="{label}"[^>]*>(.*?)</section>', html, re.S).group(1)
        main_row = next(r for r in rows[label.upper()] if r["日期"] == d1.isoformat())
        assert f'data-kpi-denom="{main_row["计入指数数"]}">{main_row["计入指数数"]}<' in sec
        assert "data-raw-denom" not in sec and "data-raw-zone" not in sec
        assert "五区原始只数" not in sec
        # 有效 UI：主图下方的分母只数联动图 + live 标签必须存在。
        assert f'id="den-live-{label.upper()}"' in sec
        assert f'<canvas id="den-{label.upper()}">' in sec
        assert 'class="canvas-box chart-denom"' in sec
        assert str(d2) not in sec and str(d0) not in sec
    # 默认主图只含 A/H 共同有效日；12-25/历史单边日不进图，页面不另设区块。
    chart = json.loads(re.search(
        r'<script[^>]*id=["\']chart-data["\'][^>]*>(.*?)</script>', html, re.S).group(1))
    for label in ("PE", "PB", "PS"):
        assert chart[label]["dates"] == [d1.isoformat()]
        assert "tail" not in chart[label]
        # 历史A/H缺一的d0与统计日后的d2都不进默认主图。
        assert d0.isoformat() not in chart[label]["dates"]
        assert d2.isoformat() not in chart[label]["dates"]
    # 用户可见报告不带尾段/非共同日区块/提示词/说明词。
    for bad in ('class="tail-fold"', 'class="partial-history-fold"',
                "尾部观察段", "非主统计", "主统计段", "主统计日", "主KPI",
                "仅A股部分更新", "未纳入全市场主统计", "口径", "完整性",
                "生命周期", "说明", "提示", "注："):
        assert bad not in html, bad
    # Markdown 只有A/H共同日的表；d0/d2不出现，说明/尾段/旁注全部删除。
    pe_md = md.split("## PE-TTM", 1)[1].split("## PB-TTM", 1)[0]
    assert f"| {d1.isoformat()} |" in pe_md
    assert f"| {d2.isoformat()} |" not in pe_md
    assert f"| {d0.isoformat()} |" not in pe_md
    for bad in ("主统计", "尾部观察段", "非主统计", "主KPI", "口径", "完整性",
                "生命周期", "说明", "提示", "注："):
        assert bad not in md, bad
    # 原始全量CSV保留 12-25；默认图CSV只到 12-24；A/港/美贡献求和=总分母。
    for label in ("PE", "PB", "PS"):
        with (tmp_path / f"distribution_{label}.csv").open(encoding="utf-8-sig") as fh:
            full = list(csv.DictReader(fh))
        with (tmp_path / f"distribution_{label}_main.csv").open(encoding="utf-8-sig") as fh:
            main = list(csv.DictReader(fh))
        assert full[-1]["日期"] == d2.isoformat() and main[-1]["日期"] == d1.isoformat()
        assert all(r["纳入默认图"] == "是" for r in main)
        assert all(r["A_H共同日"] == "是" and r["默认图归类"] == "默认图" for r in main)
        assert main[0]["日期"] == d1.isoformat()
        assert [r["日期"] for r in main] == [d1.isoformat()]
        assert full[-1]["纳入默认图"] == "否"
        by_date = {r["日期"]: r for r in full}
        assert by_date[d0.isoformat()]["A_H共同日"] == "否"
        assert by_date[d0.isoformat()]["默认图归类"] == "未纳入默认图（A/H缺一，部分市场）"
        assert by_date[d0.isoformat()]["纳入默认图"] == "否"
        assert by_date[d1.isoformat()]["默认图归类"] == "默认图"
        assert by_date[d2.isoformat()]["A_H共同日"] == "否"
        assert by_date[d2.isoformat()]["默认图归类"] == "统计日之后"
        for r in full:
            assert (int(r["A股只数"]) + int(r["港股只数"]) + int(r["美股只数"])
                    == int(r["计入指数数"]))
            assert int(r["A股只数"]) + int(r["港股只数"]) + int(r["美股只数"]) > 0


def test_oracle_valid_vote_union_axis_and_stats_day():
    start = dt.date(2026, 1, 1)
    import valuation_window as _vw
    all_days = [start + dt.timedelta(days=i) for i in range(220)]
    dates = [d for d in all_days
             if _vw.market_open("cn", d) is True and _vw.market_open("hk", d) is True][:102]
    assert len(dates) == 102
    vals = [float(i + 1) for i in range(100)] + [0.1, 2.0]
    cn = ("cn", "000300", "沪深300")
    hk = ("hk", "HSI", "恒生指数")
    us = ("us", ".INX", "标普500")
    datasets = [
        ({"area": cn[0], "code": cn[1], "name": cn[2]}, dates,
         {"PE": vals, "PB": vals, "PS": vals}),
        ({"area": hk[0], "code": hk[1], "name": hk[2]}, dates,
         {"PE": vals, "PB": vals, "PS": vals}),
        ({"area": us[0], "code": us[1], "name": us[2]}, dates,
         {"PE": [float(i + 1) for i in range(100)] + [0.1, 500.0],
          "PB": [float(i + 1) for i in range(100)] + [0.1, 500.0],
          "PS": [float(i + 1) for i in range(100)] + [0.1, 500.0]}),
    ]
    inputs = DO.build_inputs(datasets, axis_source="valid_vote_union")
    assert inputs["params"]["date_axis_policy"] == DO.DATE_AXIS_POLICY
    assert inputs["params"]["axis_source"] == "valid_vote_union"
    assert dates[100].isoformat() in inputs["date_axis"]  # 第101个A/H共同开市日实测有有效计票
    res = DO.recompute(inputs, backend="python")
    assert res["latest_stats_day"] is not None
    assert res["stats_day_by_metric"]["PE"] == res["latest_stats_day"]
    hm = {"feature": "功能一", "date": res["date"], "history": res["history"],
          "end_by_metric": res["end_by_metric"],
          "latest_stats_day": res["latest_stats_day"],
          "stats_day_by_metric": res["stats_day_by_metric"]}
    out = DO.verify_distribution(inputs, hm, None)
    assert out["ok"] is True, out["bad"][:5]
    assert out["coverage"]["latest_stats_day"] == res["latest_stats_day"]
    # 篡改最新统计日被独立复算抓住。
    hm["latest_stats_day"] = "2026-01-01"
    bad = DO.verify_distribution(inputs, hm, None)
    assert bad["ok"] is False
    assert any(c["id"] == "history.stats_day" and not c["ok"] for c in bad["checks"])
