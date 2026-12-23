# -*- coding: utf-8 -*-
"""v393 评审核心修复回归：R-09 / M-06 / M-07 / M-08 / L-01。

这些测试锁住五条行为（修复前均应失败或无从通过）：
  · R-09：PE/PB/PS 分区归因各用**自己**的分位分区样本，报告分指标成表；
  · M-06：4.2 摘要按平均绝对贡献幅度排序，相关无量纲且不参与排序；
  · M-07：离线/历史截止日的财务只消费 visible_from <= 日频截止日 的记录；
  · M-08：3-(4) 最新分位 ±2.5pp 买入区间有自己样本的归因，缺数据显示不足；
  · L-01：回测资金卡「当前浮盈」只含未平仓持仓的未实现盈亏，累计盈亏另列。
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import math
import pathlib
import re
import shutil
import sys
import uuid

import pytest

BASE = pathlib.Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import contracts
import report as report_mod
import report_backtest as bt_view
import run as run_mod
from stats import attribution as attr_mod
from stats import backtest as bt_mod
from stats import percentile as pct_mod
from stats import stats_hold
from stats.tradingcal import TradingCalendar


@pytest.fixture()
def work_tmp():
    """仓库内被忽略的临时目录（DSH/Windows 沙箱里 pytest 的 tmp_path 可能不可写）。"""
    root = BASE / ".test_tmp"
    root.mkdir(exist_ok=True)
    d = root / ("review_core_" + uuid.uuid4().hex)
    d.mkdir()
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- 合成数据工具

def _daily_series(n: int = 560) -> list[contracts.DailyPoint]:
    """PE / PB / PS 三者周期与相位均错开，用于验证「各按自己分区取样」。"""
    days: list[dt.date] = []
    d = dt.date(2021, 1, 4)
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d += dt.timedelta(days=1)
    out: list[contracts.DailyPoint] = []
    for i, day in enumerate(days):
        pe = 12.0 + 5.5 * math.sin(2 * math.pi * i / 110.0)
        pb = 2.0 + 0.80 * math.sin(2 * math.pi * i / 110.0 + 1.9)
        ps = 1.3 + 0.45 * math.sin(2 * math.pi * i / 83.0 + 0.7)
        cp = 1000.0 * math.exp(0.0003 * i) * (
            1.0 + 0.08 * math.sin(2 * math.pi * i / 57.0))
        out.append(contracts.DailyPoint(
            date=day, cp=cp, r_cp=cp * 1.12, pe=pe, pb=pb, ps=ps,
            dyr=2.0, mc=cp * 100.0))
    return out


def _pcts_and_gates(daily):
    pcts: dict[str, list[float | None]] = {}
    for m, key in (("PE", "pe"), ("PB", "pb"), ("PS", "ps")):
        pcts[m] = pct_mod.expanding_percentiles_missing(
            [getattr(p, key) for p in daily])
    masks = {m: pct_mod.zone_gate_mask(pcts[m]) for m in ("PE", "PB", "PS")}
    gated = {m: [v if masks[m][i] else None
                 for i, v in enumerate(pcts[m])] for m in ("PE", "PB", "PS")}
    return pcts, masks, gated


def _attr_set(metric: str, zone: str, n: int, mult: float, cp: float | None,
              *, n_samples: int = 1, fundamental: float | None = None
              ) -> attr_mod.AttributionSet:
    """构造只含指定 suite 的新结构 AttributionSet（用于摘要/渲染测试）。"""
    if fundamental is None and cp is not None:
        fundamental = cp - mult
    row = attr_mod.AttributionRow(
        suite=metric, zone=zone, quarters=n, dln_cp=cp, dln_multiple=mult,
        dln_fundamental=fundamental,
        residual=(None if cp is None else cp - mult - (fundamental or 0.0)))
    sset = attr_mod.AttributionSet(
        zone=zone, quarters=n, sample_metric=metric,
        n_samples=n_samples, divisor_term=0.0)
    setattr(sset, metric.lower(), row)
    return sset


# ---------------------------------------------------------------- R-09

def test_r09_zone_attribution_samples_each_metric_by_own_percentiles(monkeypatch):
    """PB/PS 归因必须按自己的分位分区取样；与 PE 的抽样集合必须不同。"""
    daily = _daily_series(560)
    pcts, _masks, gated = _pcts_and_gates(daily)
    cal = TradingCalendar(p.date for p in daily)
    by_date = {p.date: p for p in daily}
    calls: list[tuple[str | None, list]] = []
    real_summary = attr_mod.summarize_attribution

    def spy(trades, daily_by_date, **kw):
        calls.append((kw.get("suite"), list(trades)))
        return real_summary(trades, daily_by_date, **kw)

    monkeypatch.setattr(run_mod.attr_mod, "summarize_attribution", spy)
    degraded: list[tuple[str, str]] = []
    got = run_mod._collect_zone_attributions(
        daily, gated, cal, by_date, max_quarters=4, degraded=degraded)
    assert degraded == []
    assert {k[0] for k in got} == {"PE", "PB", "PS"}

    expected: dict[str, list] = {}
    for m in ("PE", "PB", "PS"):
        tbz = stats_hold.collect_trades(
            daily, gated[m], cal, zone_index_fn=pct_mod.zone_index,
            max_quarters=4)
        expected[m] = [t for ts in tbz.values() for t in ts]

    called = {suite: trades for suite, trades in calls}
    assert set(called) == {"PE", "PB", "PS"}
    signals = {m: {t.signal_date for t in called[m]} for m in called}
    assert signals["PE"] != signals["PB"], "PE/PB 抽样集合重合：错位 fixture 失效"
    assert signals["PE"] != signals["PS"]

    # 每笔样本的信号日，必须在自己指标的分位分区内且已过度门控。
    for m in ("PE", "PB", "PS"):
        own_gated = gated[m]
        by_dt = {p.date: i for i, p in enumerate(daily)}
        own_zones = {
            t.signal_date: t.zone for t in expected[m]}
        for t in called[m]:
            i = by_dt[t.signal_date]
            assert own_gated[i] is not None, (
                f"{m} 交易混入未进入 {m} 自身分区的信号日 {t.signal_date}")
            assert t.zone == pct_mod.zone_of(own_gated[i]), (
                f"{m} 交易分区 {t.zone} 不等于 {m} 自身分位分区")
            assert own_zones[t.signal_date] == t.zone

    # PB/PS 的档位聚合结果必须与 PB/PS 自己的样本逐格对齐（不能用 PE 的）。
    for m in ("PE", "PB", "PS"):
        exp_counts: dict[tuple[str, int], int] = {}
        for t in expected[m]:
            exp_counts[(t.zone, t.quarters)] = exp_counts.get((t.zone, t.quarters), 0) + 1
        got_keys = {k for k in got if k[0] == m}
        assert got_keys == {(m, z, n) for (z, n) in exp_counts}
        for (zone, n), count in exp_counts.items():
            sset = got[(m, zone, n)]
            assert sset.sample_metric == m
            assert sset.n_samples == count, (
                f"{m}/{zone}/{n} 样本数 {sset.n_samples} != {m} 自身分区 {count}")
            assert getattr(sset, m.lower()) is not None
            for other in {"PE", "PB", "PS"} - {m}:
                assert getattr(sset, other.lower()) is None, (
                    f"{m} 的样本格混入了 {other} 套结果")

    # 明确证明 PB 低区不是 PE 低区：PB 低区 Q1 的样本数与 PE 低区 Q1 不同。
    pe_n = got[("PE", "低区", 1)].n_samples
    pb_expected = sum(1 for t in expected["PB"] if t.zone == "低区" and t.quarters == 1)
    pe_expected = sum(1 for t in expected["PE"] if t.zone == "低区" and t.quarters == 1)
    assert got[("PB", "低区", 1)].n_samples == pb_expected
    assert pe_expected == pe_n
    assert pb_expected != pe_expected, "PE/PB 低区样本数相同，错位 fixture 失效"


def test_r09_render_attribution_splits_tables_and_shows_own_sample_n():
    sets = {}
    samples = {"PE": 11, "PB": 22, "PS": 33}
    mults = {"PE": 0.0401, "PB": 0.0602, "PS": 0.0803}
    for m in ("PE", "PB", "PS"):
        sets[(m, "低区", 1)] = _attr_set(
            m, "低区", 1, mults[m], 0.10, n_samples=samples[m])
    html = report_mod.render_attribution(
        report_mod.ReportData(attribution=sets))
    idx_pb = html.index("4.2.2 PB-TTM 分区归因")
    idx_ps = html.index("4.2.3 PS-TTM 分区归因")
    pe_part = html[:idx_pb]
    pb_part = html[idx_pb:idx_ps]
    ps_part = html[idx_ps:]
    assert "<td>11</td>" in pe_part and "<td>22</td>" not in pe_part
    assert "<td>22</td>" in pb_part and "<td>33</td>" not in pb_part
    assert "<td>33</td>" in ps_part and "<td>11</td>" not in ps_part
    # 每张表只展示该指标自己的归因列，不把 PE 的左端/样本硬配给 PB/PS。
    assert "PE 估值项" in pe_part and "PB 估值项" not in pe_part
    assert "PB 估值项" in pb_part and "PE 估值项" not in pb_part
    assert "PS 估值项" in ps_part and "PB 估值项" not in ps_part
    assert "+4.01" in pe_part and "+4.01" not in pb_part
    assert "+6.02" in pb_part and "+6.02" not in ps_part
    assert "+8.03" in ps_part
    # 样本来源说明明确指向指标自身分位分区。
    assert "样本按 PB 自身分位分区" in pb_part
    assert "仅统计 PB 自身分位落入该档" in pb_part


def test_r09_render_attribution_explicit_when_one_metric_missing():
    sets = {("PE", "低区", 1): _attr_set("PE", "低区", 1, 0.04, 0.10, n_samples=9)}
    html = report_mod.render_attribution(
        report_mod.ReportData(attribution=sets))
    assert "4.2.2 PB-TTM 分区归因" in html
    assert "PB 分区归因数据不足" in html
    assert "未用其他指标的分区样本替代" in html
    assert "4.2.3 PS-TTM 分区归因" in html
    assert "PS 分区归因数据不足" in html


def test_r09_legacy_two_tuple_attribution_never_claims_own_partition_sample():
    """旧式二元键/suite=None 未标记来源：不得自称自身分位样本，N 显示 —。"""
    daily = _daily_series(420)
    _pcts, _masks, gated = _pcts_and_gates(daily)
    cal = TradingCalendar(p.date for p in daily)
    by_date = {p.date: p for p in daily}
    tbz = stats_hold.collect_trades(
        daily, gated["PE"], cal, zone_index_fn=pct_mod.zone_index,
        max_quarters=2)
    flat = [t for ts in tbz.values() for t in ts]
    legacy_sets = attr_mod.summarize_attribution(
        flat, by_date, max_quarters=2)          # 旧签名：suite=None、无 sample_metric
    assert legacy_sets
    assert all(len(k) == 2 for k in legacy_sets)
    for sset in legacy_sets.values():
        assert sset.sample_metric == "", "旧式调用不得被标记为自身分位样本"
        assert sset.n_samples == 0, "旧式调用不得把 len(items) 当自身样本数"
        assert sset.pe is not None and sset.pb is not None and sset.ps is not None

    html = report_mod.render_attribution(
        report_mod.ReportData(attribution=legacy_sets))
    # 明确旧版/未标记警告；三张表都不得宣称自身分位独立取样。
    assert "旧版／来源未标记" in html
    assert "不代表" in html and "自身分位独立取样" in html
    for m in ("PE", "PB", "PS"):
        assert f"样本按 {m} 自身分位分区" not in html
        assert f"仅统计 {m} 自身分位落入该档且已进入分区" not in html
    # 旧键样本 N 一律显示 —，不能输出误导性的整数 N。
    key = next(iter(legacy_sets))
    zone, n = key
    assert f"<tr><td>{zone} · {n}季</td><td>—</td>" in html

    # 新版三表仍用自身标记与自身 N（与旧结构形成对照）。
    new_sets = {
        (m, "低区", 1): _attr_set(m, "低区", 1, 0.01, 0.05,
                                  n_samples={"PE": 11, "PB": 22, "PS": 33}[m])
        for m in ("PE", "PB", "PS")}
    new_html = report_mod.render_attribution(
        report_mod.ReportData(attribution=new_sets))
    for m, n in (("PE", 11), ("PB", 22), ("PS", 33)):
        assert f"样本按 {m} 自身分位分区" in new_html
        assert f"<td>{n}</td>" in new_html
    assert "旧版／来源未标记" not in new_html


def test_r09_legacy_window_attribution_unmarked_warns_and_dashes_n():
    """旧式窗口归因集若未标记来源，也不能声称自身窗口独立取样。"""
    legacy = attr_mod.AttributionSet(
        zone="买入区间", quarters=1, n_samples=0, divisor_term=0.0,
        pe=attr_mod.AttributionRow(
            suite="PE", zone="买入区间", quarters=1, dln_cp=0.10,
            dln_multiple=0.04, dln_fundamental=0.06, residual=0.0))
    d = report_mod.ReportData(
        buy_window={"PE": (0.175, 0.225)},
        buy_window_hits={"PE": 3},
        window_blocks={("PE", 1): stats_hold.IndicatorBlock()},
        window_attribution={("PE", 1): legacy},
        latest_pct={"PE": 0.20}, latest_value={"PE": 12.0})
    html = report_mod.render_buy_window(d)
    assert "旧版／来源未标记" in html
    assert "不代表该指标自身分位窗口独立取样" in html
    assert "<td>1季</td><td>—</td>" in html
    assert "样本 = 历史上 PE 分位落入" not in html


# ---------------------------------------------------------------- M-06

def test_m06_attr_summary_sorts_by_amplitude_not_correlation():
    """高幅度低相关 PE 必须压过低幅度高相关 PB，文案不再把 corr 当 Δln×100。"""
    pe_mults = [0.20, -0.18, 0.16, -0.14, 0.12, -0.10]
    pe_cps = [0.02, 0.03, -0.01, 0.00, 0.04, -0.02]
    pb_mults = [0.010, 0.008, -0.009, 0.007, -0.010, 0.006]
    pb_cps = [0.050, 0.040, -0.045, 0.035, -0.050, 0.030]
    sets = {}
    for i, (zone, n) in enumerate(
            (("低区", 1), ("低区", 2), ("次低区", 1),
             ("中区", 1), ("次高区", 1), ("高区", 1))):
        sets[("PE", zone, n)] = _attr_set(
            "PE", zone, n, pe_mults[i], pe_cps[i])
        sets[("PB", zone, n)] = _attr_set(
            "PB", zone, n, pb_mults[i], pb_cps[i])
    # 夹具前提：PE 幅度大很多、但 |corr| 更小（旧实现会误选 PB）。
    import statistics as st
    assert abs(st.correlation(pe_mults, pe_cps)) < abs(st.correlation(pb_mults, pb_cps))
    html = report_mod._attr_summary(report_mod.ReportData(attribution=sets))
    assert "PE-TTM 贡献最大" in html
    assert "PB-TTM 贡献最大" not in html
    assert "15.0" in html and "0.8" in html
    # 错误单位说明必须消失；相关被明确标为无量纲、不参与排序。
    assert "幅度与相关均为 Δln×100" not in html
    assert "无量纲" in html
    assert "不参与排序" in html


def test_m06_const_corr_does_not_fabricate_amplitude_or_ranking():
    """相关为常数/不可算时，仍按可算的幅度排序且不虚构相关系数；全 0 不判最大。"""
    sets = {}
    # PE：幅度大；cp 恒定 → corr 不可算（statistics.correlation 抛错）。
    for i, (zone, n) in enumerate((("低区", 1), ("低区", 2), ("中区", 1))):
        sets[("PE", zone, n)] = _attr_set(
            "PE", zone, n, [0.30, -0.25, 0.20][i], 0.02)
    # PB：幅度极小但相关接近 1。
    for i, (zone, n) in enumerate((("低区", 1), ("低区", 2), ("中区", 1))):
        sets[("PB", zone, n)] = _attr_set(
            "PB", zone, n, [0.001, -0.001, 0.001][i],
            [0.01, -0.01, 0.01][i])
    html = report_mod._attr_summary(report_mod.ReportData(attribution=sets))
    assert "PE-TTM 贡献最大" in html
    assert "PB-TTM 贡献最大" not in html
    assert "PE 平均绝对贡献幅度 25.0" in html
    assert "PB 平均绝对贡献幅度 0.1" in html
    assert "相关系数不可算" in html
    # 不可算的 PE 不出现数字型相关系数；PB 的 1.00 只作为补充展示。
    assert "PE 平均绝对贡献幅度 25.0（与 Δln(cp) 的相关系数 0." not in html
    assert "PB 平均绝对贡献幅度 0.1（与 Δln(cp) 的相关系数 1.00" in html

    zero_sets = {}
    for m in ("PE", "PB"):
        for i, (zone, n) in enumerate((("低区", 1), ("低区", 2), ("中区", 1))):
            zero_sets[(m, zone, n)] = _attr_set(
                m, zone, n, 0.0, [0.01, -0.01, 0.02][i])
    zero_html = report_mod._attr_summary(
        report_mod.ReportData(attribution=zero_sets))
    assert "贡献最大" not in zero_html
    assert "不判定最大贡献项" in zero_html


# ---------------------------------------------------------------- M-08

def test_m08_window_attribution_uses_only_in_window_signal_dates(monkeypatch):
    """窗口归因的信号日必须全部落在该指标自己的 ±2.5pp 窗口内，且区别于全样本。"""
    daily = _daily_series(560)
    pcts, _masks, gated = _pcts_and_gates(daily)
    latest = {m: run_mod._latest_percentile(pcts[m]) for m in ("PE", "PB", "PS")}
    cal = TradingCalendar(p.date for p in daily)
    by_date = {p.date: p for p in daily}
    calls: list[tuple[str | None, list, str | None]] = []
    real_summary = attr_mod.summarize_attribution

    def spy(trades, daily_by_date, **kw):
        calls.append((kw.get("suite"), list(trades), kw.get("zone_label")))
        return real_summary(trades, daily_by_date, **kw)

    monkeypatch.setattr(run_mod.attr_mod, "summarize_attribution", spy)
    degraded: list[tuple[str, str]] = []
    wa = run_mod._collect_window_attributions(
        daily, pcts, latest, cal, by_date, max_quarters=4, degraded=degraded)
    assert degraded == []
    assert {k[0] for k in wa} == {"PE", "PB", "PS"}, "窗口 fixture 应至少产出三套归因"

    for m in ("PE", "PB", "PS"):
        p = latest[m]
        assert p is not None
        win_dates = {
            pt.date for pt, pv in zip(daily, pcts[m])
            if pv is not None and pct_mod.in_buy_window(pv, p)}
        tbz = stats_hold.collect_trades(
            daily, pcts[m], cal, zone_index_fn=pct_mod.zone_index,
            max_quarters=4,
            mask=lambda _d, v, _p=p: pct_mod.in_buy_window(v, _p))
        expected = [t for ts in tbz.values() for t in ts]
        expected_sigs = {t.signal_date for t in expected}
        assert expected_sigs, f"{m} 窗口 fixture 应有历史落窗交易"
        assert expected_sigs <= win_dates

        mine = [c for c in calls if c[0] == m]
        assert len(mine) == 1 and mine[0][2] == "买入区间"
        used_trades = mine[0][1]
        assert {t.signal_date for t in used_trades} == expected_sigs
        assert {t.signal_date for t in used_trades} <= win_dates
        # 与 4.2 全样本（含全部分区）不同，绝不能用全样本冒充窗口归因。
        full = [t for ts in stats_hold.collect_trades(
            daily, pcts[m], cal, zone_index_fn=pct_mod.zone_index,
            max_quarters=4).values() for t in ts]
        assert expected_sigs != {t.signal_date for t in full}
        assert expected_sigs < {t.signal_date for t in full}
        full_gated = [t for ts in stats_hold.collect_trades(
            daily, gated[m], cal, zone_index_fn=pct_mod.zone_index,
            max_quarters=4).values() for t in ts]
        assert expected_sigs != {t.signal_date for t in full_gated}

        exp_counts: dict[int, int] = {}
        for t in expected:
            exp_counts[t.quarters] = exp_counts.get(t.quarters, 0) + 1
        got_ns = {k[1]: s for k, s in wa.items() if k[0] == m}
        assert set(got_ns) == set(exp_counts)
        for n, sset in got_ns.items():
            assert sset.zone == "买入区间"
            assert sset.sample_metric == m
            assert sset.n_samples == exp_counts[n]
            assert getattr(sset, m.lower()) is not None
            for other in {"PE", "PB", "PS"} - {m}:
                assert getattr(sset, other.lower()) is None


def test_m08_render_buy_window_includes_window_attribution_and_missing():
    m = "PE"
    sset = _attr_set(m, "买入区间", 1, 0.1234, 0.30, n_samples=7)
    sset.zone = "买入区间"
    empty_block = stats_hold.IndicatorBlock()
    d = report_mod.ReportData(
        buy_window={"PE": (0.175, 0.225), "PB": (0.275, 0.325),
                    "PS": (0.475, 0.525)},
        buy_window_hits={"PE": 9, "PB": 0, "PS": 0},
        window_blocks={("PE", 1): empty_block, ("PB", 1): empty_block,
                       ("PS", 1): empty_block},
        window_attribution={("PE", 1): sset},
        latest_pct={"PE": 0.20, "PB": 0.30, "PS": 0.50},
        latest_value={"PE": 12.0, "PB": 1.5, "PS": 2.0},
    )
    html = report_mod.render_buy_window(d)
    assert "2.1.1 PE-TTM 买入区间归因" in html
    assert "<td>7</td>" in html and "+12.34" in html
    assert "不是</b>第四章的全分区样本" in html
    # PB/PS 没有窗口归因 → 必须明确显示数据不足，不能静默缺失或拿 4.2 顶替。
    assert "PB-TTM 买入区间归因" in html and "PS-TTM 买入区间归因" in html
    assert html.count("买入区间归因未生成") >= 2
    assert html.count("买入区间归因数据不足") >= 2
    # 连买入区间都算不出来时，3-(4) 也必须明确显示数据不足，而不是整段消失。
    empty_html = report_mod.render_buy_window(report_mod.ReportData())
    assert "买入区间归因未生成" in empty_html
    assert "买入区间归因数据不足" in empty_html


# ---------------------------------------------------------------- M-07

def _business_days(n: int, start: dt.date) -> list[dt.date]:
    out: list[dt.date] = []
    d = start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


def _offline_fixture():
    """270 个交易日（2024-01-01 起）+ 24 季财务，最后一期披露日晚于日频截止。"""
    days = _business_days(270, dt.date(2024, 1, 1))
    daily_rows = []
    for i, day in enumerate(days):
        x = i % 50
        cp = 100.0 + i * 0.1
        daily_rows.append({
            "date": day.isoformat(), "cp": cp,
            "pe_ttm.mcw": 8.0 + x * 0.2,
            "pb.mcw": 1.0 + x * 0.02,
            "ps_ttm.mcw": 1.0 + x * 0.015,
            "dyr.mcw": 2.0, "r_cp": 100.0 + i * 0.11, "mc": 1000.0 + x,
        })
    cutoff = days[-1]
    fin_rows = []
    for k in range(24):
        year = 2019 + k // 4
        month = (k % 4) * 3 + 3
        period = dt.date(year, month, 31 if month in (3, 12) else 30)
        disclosed = period + dt.timedelta(days=120 if month == 12 else 35)
        np_ttm = (k + 1) * 1e8
        equity = (k + 1) * 5e8
        revenue = (k + 1) * 2e8
        if k == 23:      # 2024Q4：截至 cutoff 尚未披露（2025-04-30 才披露）
            np_ttm, equity, revenue = 9.87e10, 8.76e10, 6.54e10
        fin_rows.append({
            "date": period.isoformat(), "standardDate": period.isoformat(),
            "reportDate": disclosed.isoformat(),
            "q": {"ps": {"npatoshopc": {"ttm": np_ttm},
                         "toi": {"ttm": revenue}},
                  "bs": {"tetoshopc": {"t": equity}}},
        })
    return daily_rows, fin_rows, cutoff


def _patch_offline(monkeypatch, daily_rows, fin_rows):
    import data_source
    import index_universe
    import scheme_enrich

    def fake_load(area, code, kind):
        if kind == "fundamental":
            return daily_rows
        if kind == "fs":
            return fin_rows
        return []

    monkeypatch.setattr(run_mod.precompute, "load", fake_load)
    monkeypatch.setattr(run_mod.precompute, "cache_status", lambda a, c: [])
    monkeypatch.setattr(run_mod.precompute, "backend", lambda: "json")
    monkeypatch.setattr(run_mod.scheme_enrich, "fetch", lambda *a, **k: {})
    monkeypatch.setattr(run_mod.data_source, "_read_cache", lambda *a, **k: {})
    monkeypatch.setattr(run_mod.config, "token_status", lambda: {})
    info = index_universe.IndexInfo(
        area="cn", code="000300", name="沪深300", fs_table_type="non_financial")
    monkeypatch.setattr(
        run_mod, "resolve_detail",
        lambda q: ("cn", "000300", info, "test-fixture"))


def test_m07_offline_run_filters_future_disclosed_financials(monkeypatch, work_tmp):
    """离线 run.run(offline=True) 不得展示晚于日频截止日才披露的财务记录。"""
    daily_rows, fin_rows, cutoff = _offline_fixture()
    assert cutoff < dt.date(2025, 4, 30)        # 最后一期披露日晚于截止日
    _patch_offline(monkeypatch, daily_rows, fin_rows)
    out_dir = work_tmp / "offline-out"
    res = run_mod.run(
        "000300", offline=True, out_dir=out_dir,
        bootstrap_rounds=10, max_quarters=4, backtest=True)
    assert res.ok, res.reason
    assert res.degraded == [], res.degraded
    html = res.html.read_text(encoding="utf-8")
    # 未来才披露的年报（2024-12-31 期 / 2025-04-30 披露）及其巨大数值都不得进入报告。
    for banned in ("2024-12-31", "2025-04-30", "987 亿", "876 亿", "654 亿"):
        assert banned not in html, f"前视财务泄漏进 HTML：{banned}"
    # 截止日前已披露的 2024Q3 应仍是财务表的最新值。
    assert "2024-09-30" in html
    assert "23 亿" in html and "115 亿" in html
    # 报告明确披露做了 reportDate 可见性过滤（删了几条）。
    assert "财务可见性" in html and "reportDate" in html
    assert "晚于截止日才披露的记录" in html
    # 三套分区归因按指标分表（R-09）与第二章窗口归因（M-08）都要真的出现。
    for m in ("PE", "PB", "PS"):
        assert f"4.2.{ {'PE': 1, 'PB': 2, 'PS': 3}[m] } {m}-TTM 分区归因" in html
        assert f"{m}-TTM 买入区间归因" in html
    # CSV 汇总文件的 data_through 也应是裁剪后的截止日。
    summary_csvs = [p for p in res.csvs if "汇总" in p.name]
    assert summary_csvs, [p.name for p in res.csvs]
    assert cutoff.strftime("%Y%m%d") in summary_csvs[0].name
    csv_text = summary_csvs[0].read_text(encoding="utf-8-sig")
    dates = re.findall(r"\d{4}-\d{2}-\d{2}", csv_text)
    assert dates and max(dates) <= cutoff.isoformat()
    # 回测明细 CSV 也只含截止日及之前的交易日。
    bt_csvs = [p for p in res.csvs if "回测明细" in p.name]
    assert bt_csvs, [p.name for p in res.csvs]
    for p in bt_csvs:
        bt_text = p.read_text(encoding="utf-8-sig")
        bt_dates = re.findall(r"\d{4}-\d{2}-\d{2}", bt_text)
        assert bt_dates and max(bt_dates) <= cutoff.isoformat()


def test_m07_historical_to_clips_daily_and_financial_asof(monkeypatch, work_tmp):
    """离线 --to 历史截止日：日频、财务、CSV 全部回到同一个 as-of。"""
    daily_rows, fin_rows, cutoff = _offline_fixture()
    _patch_offline(monkeypatch, daily_rows, fin_rows)
    days = [dt.date.fromisoformat(r["date"]) for r in daily_rows]
    end = days[-61]                     # 截在数据中段，后面仍有 60 个交易日
    assert end < cutoff
    out_dir = work_tmp / "offline-to-out"
    res = run_mod.run(
        "000300", start=days[0], end=end, offline=True, out_dir=out_dir,
        bootstrap_rounds=10, max_quarters=4, backtest=False)
    assert res.ok, res.reason
    html = res.html.read_text(encoding="utf-8")
    n_until = sum(1 for d in days if d <= end)
    assert f"日频样本：{days[0]} ~ {end}，共 {n_until} 个交易日" in html
    for banned in (cutoff.isoformat(), days[-1].isoformat(),
                   "2024-12-31", "2025-04-30", "987 亿"):
        assert banned not in html, f"历史截止日后数据泄漏进 HTML：{banned}"
    summary_csvs = [p for p in res.csvs if "汇总" in p.name]
    assert summary_csvs and end.strftime("%Y%m%d") in summary_csvs[0].name
    csv_text = summary_csvs[0].read_text(encoding="utf-8-sig")
    dates = re.findall(r"\d{4}-\d{2}-\d{2}", csv_text)
    assert dates and max(dates) <= end.isoformat()


def test_m07_online_historical_to_filters_returned_daily_and_fin(monkeypatch, work_tmp):
    """在线入口历史 --to：即使数据层返回更晚行情/财务，run 也必须裁到 as-of。"""
    daily_rows, fin_rows, cutoff = _offline_fixture()
    daily = contracts.normalize_daily(daily_rows, code="000300")
    fin, fin_stats = contracts.normalize_fin(fin_rows, code="000300", area="cn")
    import data_source
    days = [p.date for p in daily]
    end = days[-61]
    captured = {}

    class FakeDS:
        rotate_log: list[str] = []

        def __init__(self, *a, **k):
            pass

        def fetch_fundamental(self, code, s, e, area=None, **kw):
            captured["daily_req"] = (s, e)
            return data_source.FetchResult(ok=True, daily=list(daily),
                                           data_through=cutoff)

        def fetch_fs(self, code, s, e, **kw):
            captured["fs_req"] = (s, e)
            return data_source.FetchResult(
                ok=True, fin=list(fin), fin_stats=fin_stats,
                fs_table_type="non_financial")

        def fetch_index_meta(self, code, area=None):
            return data_source.FetchResult(ok=False, reason="fixture")

        def fetch_tracking_funds(self, code, area=None):
            return data_source.FetchResult(ok=False, reason="fixture")

    import index_universe
    info = index_universe.IndexInfo(
        area="cn", code="000300", name="沪深300", fs_table_type="non_financial")
    monkeypatch.setattr(run_mod.data_source, "DataSource", FakeDS)
    monkeypatch.setattr(run_mod.scheme_enrich, "fetch", lambda *a, **k: {})
    monkeypatch.setattr(run_mod.config, "token_status", lambda: {})
    monkeypatch.setattr(run_mod.precompute, "cache_status", lambda a, c: [])
    monkeypatch.setattr(run_mod.precompute, "backend", lambda: "json")
    monkeypatch.setattr(run_mod, "resolve_detail",
                        lambda q: ("cn", "000300", info, "test-fixture"))
    res = run_mod.run("000300", end=end, offline=False,
                      out_dir=work_tmp / "online-to-out",
                      bootstrap_rounds=10, max_quarters=4, backtest=False)
    assert res.ok, res.reason
    assert captured["fs_req"][1] == end, "财务请求应同样使用历史截止日"
    html = res.html.read_text(encoding="utf-8")
    n_until = sum(1 for d in days if d <= end)
    assert f"日频样本：{days[0]} ~ {end}，共 {n_until} 个交易日" in html
    for banned in (cutoff.isoformat(), "2024-12-31", "2025-04-30", "987 亿"):
        assert banned not in html, f"在线历史截止日后数据泄漏进 HTML：{banned}"
    summary_csvs = [p for p in res.csvs if "汇总" in p.name]
    assert summary_csvs and end.strftime("%Y%m%d") in summary_csvs[0].name


# ---------------------------------------------------------------- M-22

def test_m22_backtest_full_sample_with_missing_cp_matches_main_percentiles(
        monkeypatch, work_tmp):
    """M-22：缺 cp 日仍参与分位/暖机/门控；回测/CSV 与主表同序列、同分位。"""
    daily_rows, fin_rows, cutoff = _offline_fixture()
    missing = set(list(range(10)) + [120] + [267, 268, 269])
    for i in missing:
        daily_rows[i]["cp"] = None
    _patch_offline(monkeypatch, daily_rows, fin_rows)
    res = run_mod.run(
        "000300", offline=True, out_dir=work_tmp / "m22-out",
        bootstrap_rounds=10, max_quarters=4, backtest=True)
    assert res.ok, res.reason
    daily = contracts.normalize_daily(daily_rows, code="000300")
    assert len(daily) == 270
    csvs = [p for p in res.csvs if "回测明细" in p.name]
    assert len(csvs) == 3, [p.name for p in res.csvs]
    for metric, attr in (("PE", "pe"), ("PB", "pb"), ("PS", "ps")):
        p = next(x for x in csvs if f"回测明细_{metric}" in x.name)
        rows = list(csv.DictReader(io.StringIO(p.read_text(encoding="utf-8-sig"))))
        assert len(rows) == 270, (metric, len(rows))
        assert [r["日期"] for r in rows] == [
            d.date.isoformat() for d in daily], metric
        assert sum(1 for r in rows if r["点位"] == "") == len(missing), metric
        pcts = pct_mod.expanding_percentiles_missing(
            [getattr(d, attr) for d in daily])
        for idx, row in enumerate(rows):
            want = pcts[idx]
            got = row["分位(%)"]
            if want is None:
                assert got == "", (metric, idx, got)
            else:
                assert got != "" and abs(float(got) - want * 100.0) < 1e-3, (
                    metric, idx, got, want * 100.0)
        # 完整序列暖机：第 100 个交易日（下标 99）出分位，不因前导缺价推迟
        assert rows[98]["分位(%)"] == "" and rows[99]["分位(%)"] != ""
        for idx in missing:
            assert rows[idx]["动作"] == "缺价（跳过成交）", (metric, idx)
            assert rows[idx]["Δ份额"] == "0.000000"
    html = res.html.read_text(encoding="utf-8")
    assert "缺收盘价日说明" in html
    assert "270（可成交 256，缺价 14）" in html
    assert "共 270 个交易日" in html
    # SVG 暖机线也必须按主样本第 100 个交易日（下标 99）定位，而非过滤后行号
    assert (f'data-warmup-index="99" '
            f'data-warmup-date="{daily[99].date.isoformat()}"') in html
    # 缺收盘价日不成交、点位留空，但分位与主表一致（CSV 已逐行核对）


# ---------------------------------------------------------------- L-01

_CARD_RE = re.compile(
    r'<div class="k">([^<]+)</div><div class="v" style="font-size:19px">([^<]+)</div>')


def _ledger_cards(html: str) -> dict[str, str]:
    return {k: v for k, v in _CARD_RE.findall(html)}


def _bt_trade(*, closed: bool, bought: float, sold: float, shares: float,
              day: dt.date) -> bt_mod.Trade:
    return bt_mod.Trade(
        open_date=day, close_date=(day + dt.timedelta(days=3)) if closed else None,
        buy_days=1, sell_days=1 if closed else 0, bought=bought, sold=sold,
        shares=shares, closed=closed)


def _bt_row(day: dt.date, *, invested: float, recovered: float,
            net: float, market_value: float) -> bt_mod.DayRow:
    return bt_mod.DayRow(
        date=day, price=100.0, value=10.0, pct=0.5, p50=10.0,
        action="持有", d_shares=0.0, amount=0.0, shares=0.0,
        invested=invested, recovered=recovered, net=net,
        market_value=market_value, pnl=market_value - net)


def test_l01_ledger_current_profit_only_open_position_cost():
    """已平盈利轮（+50）+ 新开仓（成本 100，市值 120）：当前浮盈 20，累计盈亏 70。"""
    d0 = dt.date(2024, 1, 2)
    d1 = dt.date(2024, 2, 1)
    d2 = dt.date(2024, 3, 1)
    res = bt_mod.MetricResult(
        metric="PE",
        rows=[_bt_row(d2, invested=250.0, recovered=200.0, net=50.0,
                      market_value=120.0)],
        trades=[_bt_trade(closed=True, bought=150.0, sold=200.0, shares=0.0, day=d0),
                _bt_trade(closed=False, bought=100.0, sold=0.0, shares=1.2, day=d1)],
        shares=1.2, invested=250.0, recovered=200.0, market_value=120.0)
    cards = _ledger_cards(bt_view.render_ledger(res))
    assert cards["当前持仓成本"] == "100.00元"
    assert cards["当前浮盈"] == "20.00元"
    assert cards["已实现盈亏"] == "50.00元"
    assert cards["累计盈亏（已实现+未实现）"] == "70.00元"
    assert cards["当前浮盈"] != cards["累计盈亏（已实现+未实现）"]


def test_l01_ledger_closed_loss_plus_open_profit():
    """已平亏损轮（−50）+ 新开仓（成本 100，市值 120）：当前浮盈 20，累计盈亏 −30。"""
    d0 = dt.date(2024, 1, 2)
    d1 = dt.date(2024, 2, 1)
    d2 = dt.date(2024, 3, 1)
    res = bt_mod.MetricResult(
        metric="PB",
        rows=[_bt_row(d2, invested=300.0, recovered=150.0, net=150.0,
                      market_value=120.0)],
        trades=[_bt_trade(closed=True, bought=200.0, sold=150.0, shares=0.0, day=d0),
                _bt_trade(closed=False, bought=100.0, sold=0.0, shares=1.2, day=d1)],
        shares=1.2, invested=300.0, recovered=150.0, market_value=120.0)
    cards = _ledger_cards(bt_view.render_ledger(res))
    assert cards["当前持仓成本"] == "100.00元"
    assert cards["当前浮盈"] == "20.00元"
    assert cards["已实现盈亏"] == "-50.00元"
    assert cards["累计盈亏（已实现+未实现）"] == "-30.00元"


def test_l01_real_backtest_rows_ledger_separates_realized_and_unrealized():
    """真实 bt.run 产出「已平一轮 + 当前浮盈未平轮」：卡片必须与逐日成本回放一致。"""
    days: list[dict] = []
    dates = _business_days(135, dt.date(2020, 1, 2))
    for i, day in enumerate(dates):
        if i < 100:
            pe, cp = 10.0 + 10.0 * (i % 20) / 19.0, 100.0
        elif i == 100:
            pe, cp = 4.0, 100.0
        elif i == 101:
            pe, cp = 16.0, 110.0
        elif i == 102:
            pe, cp = 30.0, 150.0
        elif i == 103:
            pe, cp = 12.0, 160.0
        elif i == 104:
            pe, cp = 60.0, 165.0
        elif i == 105:
            pe, cp = 12.0, 170.0
        elif i == 106:
            pe, cp = 3.0, 180.0
        elif i == 107:
            pe, cp = 12.0, 180.0
        else:
            pe, cp = 12.0, 230.0
        days.append({"date": day.isoformat(), "cp": cp, "pe_ttm.mcw": pe})
    res = bt_mod.run(days, metric="PE")
    closed = [t for t in res.trades if t.closed]
    opened = [t for t in res.trades if not t.closed]
    assert closed and opened, [t.closed for t in res.trades]
    assert opened[-1].sold == 0.0, "夹具要求当前未平轮尚未部分卖出"
    realized = sum(t.sold - t.bought for t in closed)
    total = res.market_value - (res.invested - res.recovered)
    unrealized = total - realized
    assert abs(unrealized) > 1.0 and abs(total - unrealized) > 1.0
    cards = _ledger_cards(bt_view.render_ledger(res))
    assert cards["已实现盈亏"] == bt_view._fk(realized)
    assert cards["当前浮盈"] == bt_view._fk(unrealized)
    assert cards["累计盈亏（已实现+未实现）"] == bt_view._fk(total)
    assert cards["当前浮盈"] != cards["累计盈亏（已实现+未实现）"]


def test_l01_legacy_partial_sell_open_trade_is_not_split_with_fake_cost():
    """旧结果无逐日明细且未平轮已部分卖出：不得把 sold 当成本减项，应显示 —。"""
    d0 = dt.date(2024, 1, 2)
    d2 = dt.date(2024, 3, 1)
    # 复现：bought=100, sold=60, 剩余 0.5 份现值 60；真实剩余成本 50、
    # 已实现 10、未实现 10；旧回退公式会错给出 (0, 20, 40)。
    res = bt_mod.MetricResult(
        metric="PE",
        rows=[_bt_row(d2, invested=100.0, recovered=60.0, net=40.0,
                      market_value=60.0)],
        trades=[_bt_trade(closed=False, bought=100.0, sold=60.0,
                          shares=0.5, day=d0)],
        shares=0.5, invested=100.0, recovered=60.0, market_value=60.0)
    assert bt_view._ledger_pnl(res) == (None, None, None)
    html = bt_view.render_ledger(res)
    cards = _ledger_cards(html)
    assert cards["当前持仓成本"] == "—"
    assert cards["当前浮盈"] == "—"
    assert cards["已实现盈亏"] == "—"
    # 累计盈亏仍可由 期末市值 − 当前净投入 得出（10 + 10 = 20），但不能冒充当前浮盈。
    assert cards["累计盈亏（已实现+未实现）"] == "20.00元"
    assert "不可分拆" in html
    assert "不用累计值冒充当前浮盈" in html


def test_l01_legacy_closed_only_result_keeps_honest_fallback():
    """封闭轮旧结果无逐日明细仍可合理回退：已实现=50、未实现=0、持仓成本=0。"""
    d0, d1 = dt.date(2024, 1, 2), dt.date(2024, 2, 1)
    res = bt_mod.MetricResult(
        metric="PB",
        rows=[_bt_row(d1, invested=150.0, recovered=200.0, net=-50.0,
                      market_value=0.0)],
        trades=[_bt_trade(closed=True, bought=150.0, sold=200.0,
                          shares=0.0, day=d0)],
        shares=0.0, invested=150.0, recovered=200.0, market_value=0.0)
    assert bt_view._ledger_pnl(res) == (50.0, 0.0, 0.0)
    cards = _ledger_cards(bt_view.render_ledger(res))
    assert cards["已实现盈亏"] == "50.00元"
    assert cards["当前浮盈"] == "0.00元"
    assert cards["累计盈亏（已实现+未实现）"] == "50.00元"
