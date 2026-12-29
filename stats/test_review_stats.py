#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v393/v394 核心统计评审回归：DYR、block bootstrap、财务自然季度与 QoQ。

三条对应 2026-12-16 代码评审：
  · M-09：DYR（越高越便宜）必须先取负再算自然升序分位，否则便宜端会发卖出信号；
    缺失值必须保留在原交易日位置，按交易日暖机，不能压缩 None 改变下标。
  · M-10：bootstrap 必须用等长块、完整覆盖原样本；重抽样本大小恒为 n、均值期望
    等于全样本均值；n_blocks 必须是真实完整块数 floor(n/H)，不能用 round(n/H)。
  · L-02：财务分位按季度下标第 21 个自然季（index 20）起出，不按非空观测数；
    缺失季占住下标；只用截至当期的数据，且不修改全局 percentile.WINDOW。
  · v394：财务按真实自然季度铺骨架（半年一期/缺整季）并只在相邻季度算 QoQ；
    DYR 负 P50/负估值下买入份额随便宜递增、持续高估可卖光平仓；
    评审回归不再被 test_backtest 重复收集（L-01）。

本文件不依赖 pytest 夹具，`python stats/test_review_stats.py` 也能直接运行。
"""
from __future__ import annotations

import datetime as dt
import csv
import io
import json
import math
import os
import pathlib
import random
import shutil
import sys
import uuid

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from stats import backtest as bt  # noqa: E402
from stats import fundamentals as F  # noqa: E402
from stats import percentile as P  # noqa: E402
from stats import stats_hold as sh  # noqa: E402
from contracts import FinPoint  # noqa: E402
import report_backtest  # noqa: E402


# ---------------------------------------------------------------- helpers

def _days(values, field: str, *, cp: float = 100.0) -> list[dict]:
    """按给定字段造连续自然日的日频记录（缺失值写 None，保持位置）。"""
    start = dt.date(2020, 1, 1)
    return [{"date": (start + dt.timedelta(days=i)).isoformat(),
             "cp": cp, field: v}
            for i, v in enumerate(values)]


def _ramp(n: int, lo: float, hi: float) -> list[float]:
    return [lo + (hi - lo) * i / (n - 1) for i in range(n)]


def _fin_points(values, field: str = "np_ttm") -> list[F.QuarterPoint]:
    """直接造季度点并重算分位（用于测试分位算法本身，不经过 FinPoint 契约）。"""
    pts: list[F.QuarterPoint] = []
    for k, v in enumerate(values):
        d = dt.date(2000 + k // 4, (k % 4) * 3 + 3, 28)
        pts.append(F.QuarterPoint(
            period=d, visible_from=d, values={field: v}))
    F.quarterly_percentiles(pts)
    return pts


def _fin_records(values) -> list[FinPoint]:
    """造按报告期升序的 FinPoint；values 里的 None 仍占一个报告期。"""
    out: list[FinPoint] = []
    for k, v in enumerate(values):
        d = dt.date(2000 + k // 4, (k % 4) * 3 + 3, 28)
        out.append(FinPoint(period=d, visible_from=d + dt.timedelta(days=30),
                            np_ttm=v))
    return out


def _natural_pct_at(seen_values, idx: int) -> float:
    """独立手算平均秩自然升序分位 (rank−1)/(n−1)，用于校准实现。"""
    x = float(seen_values[idx])
    window = [float(v) for v in seen_values[:idx + 1]]
    less = sum(1 for y in window if y < x)
    equal = sum(1 for y in window if y == x)
    rank = less + (equal + 1) / 2.0
    return (rank - 1.0) / (len(window) - 1.0)


def _qend(qidx: int) -> dt.date:
    """自然季度序号 → 季末日期（测试独立手算日历，不用被测私有函数）。"""
    year, q0 = divmod(qidx, 4)
    month = q0 * 3 + 3
    return dt.date(year, month, 31 if month in (3, 12) else 30)


def _qidx(d: dt.date) -> int:
    return d.year * 4 + (d.month - 1) // 3


def _fin_record(period: dt.date, visible_from: dt.date, npv: float):
    """带三字段的 FinPoint；npv=None 时三字段也为 None。"""
    if npv is None:
        return FinPoint(period=period, visible_from=visible_from)
    return FinPoint(period=period, visible_from=visible_from,
                    np_ttm=npv, equity=npv * 10.0, revenue_ttm=npv * 2.0)


def _bt_days(values, field: str = "pe_ttm.mcw", *,
             cp=None) -> list[dict]:
    """回测日频夹具；cp 可为常数、None（全部缺价）或逐日可调用。"""
    start = dt.date(2020, 1, 1)
    out = []
    for i, v in enumerate(values):
        if callable(cp):
            price = cp(i)
        else:
            price = cp
        out.append({"date": (start + dt.timedelta(days=i)).isoformat(),
                    "cp": price, field: v})
    return out


def _semiannual_records(count: int, start: dt.date):
    """count 条半年一期 FinPoint（每 2 个自然季度一条），模拟 930604 等缓存结构。"""
    q0 = _qidx(start)
    recs = []
    for k in range(count):
        p = _qend(q0 + 2 * k)
        recs.append(_fin_record(p, p + dt.timedelta(days=100),
                                100.0 + 7 * k))
    return recs


# ---------------------------------------------------------------- M-09 DYR

def test_dyr_monotone_rising_is_low_percentile_and_buys():
    """DYR 单调升（越来越便宜）→ 低分位、买入，绝不是卖出。"""
    n = 140
    vals = [1.0 + 0.02 * i for i in range(n)]
    res = bt.run(_days(vals, "dyr.mcw"), metric="DYR")

    first = next(i for i, r in enumerate(res.rows) if r.pct is not None)
    assert first == 99, f"首个分位应在第 100 个交易日（下标 99），实际 {first}"
    for r in res.rows[99:]:
        assert r.pct is not None and abs(r.pct - 0.0) < 1e-12, \
            f"{r.date} DYR 创新高（更便宜）分位应为 0，实际 {r.pct}"
    assert not any("卖出" in r.action for r in res.rows), "便宜的 DYR 居然出卖出信号"
    assert any(r.action == "买入信号" for r in res.rows)
    assert any(r.action == "买入" for r in res.rows)
    assert res.invested > 0 and res.trades and res.trades[0].bought > 0

    # P50 是「取负后」的历史中位数；负 P50 与负 DYR 同号后，买入份额按
    # v_now / p50（= 当日 DYR / 历史中位数）计算，越便宜买得越多。
    seen = vals[:121]
    row = res.rows[120]
    want_p50 = -P.median(seen)
    assert row.inverted is True and row.value > 0
    assert row.p50 is not None and row.p50 < 0
    assert abs(row.p50 - want_p50) < 1e-12, \
        f"P50 应为负的历史中位数 {want_p50}，实际 {row.p50}"
    assert row.p50 * (-row.value) > 0, "负 P50 与负 DYR 同号才放行买入"


def test_dyr_monotone_falling_is_high_percentile_and_sells():
    """DYR 单调降（越来越贵）→ 高分位、卖出信号，绝不是买入。"""
    n = 130
    vals = [4.0 - 0.02 * i for i in range(n)]
    res = bt.run(_days(vals, "dyr.mcw"), metric="DYR")

    assert res.rows[98].pct is None
    assert res.rows[99].pct is not None
    for r in res.rows[99:]:
        if r.pct is not None:
            assert abs(r.pct - 100.0) < 1e-12, \
                f"{r.date} DYR 创新低（更贵）分位应为 100，实际 {r.pct}"
    assert any(r.action == "卖出信号" for r in res.rows)
    assert not any("买入" in r.action for r in res.rows)
    assert res.invested == 0 and not res.trades
    row = res.rows[120]
    assert abs(row.p50 - (-P.median(vals[:121]))) < 1e-12
    assert bt.strategy_action(row.pct) == "卖出"


def test_dyr_round_trip_buys_cheap_and_sells_expensive():
    """同一条 DYR 路径：高 DYR（便宜）买入、低 DYR（贵）卖出，实际成交方向正确。"""
    vals = ([2.0] * 100 + [2.0 + 0.05 * i for i in range(1, 21)]
            + [2.95 - 0.1 * i for i in range(1, 19)])
    res = bt.run(_days(vals, "dyr.mcw"), metric="DYR")

    buys = [r for r in res.rows if r.action == "买入"]
    sells = [r for r in res.rows if r.action == "卖出"]
    assert buys, "DYR 从 2 升到 3（更便宜）应触发买入"
    assert sells, "DYR 从 3 跌到 1.15（更贵）应触发卖出"
    assert all(r.value >= 2.0 for r in buys), "买入必须发生在高 DYR（便宜）端"
    assert all(r.value <= 1.95 for r in sells), "卖出必须发生在低 DYR（贵）端"
    assert res.recovered > 0 and res.invested > 0
    # 成交在 T+1：成交日动作由**前一日信号分位**决定（低分位买、高分位卖）
    rows = res.rows
    for i, r in enumerate(rows):
        if r.action == "买入":
            sig = rows[i - 1]
            assert sig.action in ("买入信号", "买入") and sig.pct is not None
            assert sig.pct <= bt.BUY_MAX
        elif r.action == "卖出":
            sig = rows[i - 1]
            assert sig.action in ("卖出信号", "卖出") and sig.pct is not None
            assert sig.pct > bt.SELL_MIN


def test_dyr_missing_positions_keep_trading_day_warmup():
    """DYR 缺失值保留 None 位置：暖机按交易天下标，不因非空变少而错位/前移。"""
    n = 135
    vals: list[float | None] = [1.0 + 0.02 * i for i in range(n)]
    missing = (5, 50, 99, 110)
    for i in missing:
        vals[i] = None
    res = bt.run(_days(vals, "dyr.mcw"), metric="DYR")

    assert len(res.rows) == n
    for i in missing:
        r = res.rows[i]
        assert r.pct is None and r.p50 is None and r.value is None, \
            f"缺失交易日 {i} 不应产生分位/P50"
        # 昨日信号仍可在今日成交（T+1 撮合与当日估值无关）；但缺失日不得产生新信号
        assert r.action not in ("买入信号", "卖出信号"), \
            f"缺失交易日 {i} 不应产生新买卖信号，实际 {r.action}"
    # 第 99 个交易日（下标 98）仍属暖机；下标 99 恰缺失；下标 100 按天已暖机
    assert res.rows[98].pct is None
    assert res.rows[99].pct is None
    assert res.rows[100].pct is not None
    assert abs(res.rows[100].pct - 0.0) < 1e-12
    assert abs(res.rows[120].pct - 0.0) < 1e-12
    assert res.rows[120].action == "买入"
    seen = [v for i, v in enumerate(vals) if i <= 120 and v is not None]
    want_p50 = -P.median(seen)
    assert abs(res.rows[120].p50 - want_p50) < 1e-12


def test_dyr_buy_shares_increase_as_dyr_rises():
    """DYR 越高（越便宜）买入份额越大：份额/金额数值回归，不只测动作字符串。"""
    vals = [2.0] * 100 + [2.5, 3.0, 4.0, 5.0, 5.0]
    res = bt.run(_days(vals, "dyr.mcw"), metric="DYR")
    buys = [r for r in res.rows if r.action == "买入"]
    assert len(buys) == 4, [(r.date, r.value, r.action) for r in res.rows[98:]]
    got_shares = [r.d_shares for r in buys]
    # 负 P50=-2.0、负 v_now=-DYR：份额 = v_now/p50 = DYR/2.0
    expected = [1.25, 1.5, 2.0, 2.5]
    for got, want in zip(got_shares, expected):
        assert abs(got - want) < 1e-12, (got_shares, expected)
    assert all(b > a for a, b in zip(got_shares, got_shares[1:])), \
        f"越便宜买入份额应严格递增，实际 {got_shares}"
    for i, r in enumerate(buys):
        assert r.p50 is not None and r.p50 < 0 and r.value > 0
        assert r.d_shares > 0
        assert abs(r.amount - r.d_shares * r.price) < 1e-9
        assert abs(r.amount - expected[i] * 100.0) < 1e-9


def test_dyr_expensive_sells_clear_position_and_close_trade():
    """DYR 持续走低（越来越贵）时卖出份额越来越大，并在一轮内卖光平仓。"""
    vals = ([2.0] * 100 + [2.0 + 0.05 * i for i in range(1, 21)]
            + [2.95 - 0.1 * i for i in range(1, 29)])
    res = bt.run(_days(vals, "dyr.mcw"), metric="DYR")
    sells = [r for r in res.rows if r.action == "卖出"]
    assert len(sells) >= 4
    assert all(r.value < 2.0 for r in sells), "卖出应发生在 DYR 走低（更贵）端"
    mags = [abs(r.d_shares) for r in sells]
    # 封顶前卖出规模 = p50/v_now = 历史中位数/当日 DYR，DYR 越低卖得越多
    assert mags[0] < mags[1] < mags[2], f"越贵应卖得越多，实际 {mags[:6]}"
    for r in sells:
        assert abs(r.amount - abs(r.d_shares) * r.price) < 1e-9

    assert res.shares == 0.0, f"持续高估后仍有持仓 {res.shares}"
    assert res.market_value == 0.0
    assert len(res.trades) == 1, [(t.closed, t.buy_days, t.sell_days) for t in res.trades]
    t = res.trades[0]
    assert t.closed is True and t.close_date == sells[-1].date
    assert t.sell_days > 0 and t.bought > 0
    assert abs(t.sold - t.bought) < 1e-6
    assert any(r.action == "卖出" and abs(r.shares) < 1e-12 for r in res.rows)


def test_negative_pe_share_direction_and_positive_pe_unchanged():
    """全负 PE/PB/PS 走PC估值排序（越负越便宜）也要低价多买、高价少买；正数路径不变。"""
    # 全负 PE：-10 → -12 → -15 → -20，按PC估值排序数值越负越低（越便宜）
    neg = bt.run(_days([-10.0] * 100 + [-12.0, -15.0, -20.0, -20.0],
                       "pe_ttm.mcw"), metric="PE")
    buys_neg = [r for r in neg.rows if r.action == "买入"]
    assert len(buys_neg) == 3
    assert [round(r.d_shares, 12) for r in buys_neg] == [1.2, 1.5, 2.0]
    assert all(r.p50 is not None and r.p50 < 0 for r in buys_neg)
    assert all(r.action != "卖出" for r in neg.rows)

    # 正数 PE：10 → 8 → 6 → 4 → 2，仍按 p50/v_now 低价多买（与旧口径一致）
    pos = bt.run(_days([10.0] * 100 + [8.0, 6.0, 4.0, 2.0, 2.0],
                       "pe_ttm.mcw"), metric="PE")
    buys_pos = [r for r in pos.rows if r.action == "买入"]
    assert len(buys_pos) == 4
    assert [round(r.d_shares, 4) for r in buys_pos] == [1.25, 1.6667, 2.5, 5.0]
    assert all(r.p50 is not None and r.p50 > 0 for r in buys_pos)
    assert all(b > a for a, b in zip([r.d_shares for r in buys_pos],
                                     [r.d_shares for r in buys_pos][1:]))


def test_pe_pb_ps_percentile_direction_unchanged():
    """PE/PB/PS 仍走PC估值排序：越高分位越高（卖），越低分位越低（买）。"""
    n = 130
    for metric, fld in (("PE", "pe_ttm.mcw"), ("PB", "pb.mcw"),
                        ("PS", "ps_ttm.mcw")):
        up_vals = _ramp(n, 10.0, 30.0)
        up = bt.run(_days(up_vals, fld), metric=metric)
        dn_vals = _ramp(n, 30.0, 10.0)
        dn = bt.run(_days(dn_vals, fld), metric=metric)
        for res in (up, dn):
            assert res.rows[98].pct is None
            assert res.rows[99].pct is not None
            assert all(r.inverted is False for r in res.rows)
        assert all(abs(r.pct - 100.0) < 1e-12 for r in up.rows[99:]), metric
        assert all(abs(r.pct - 0.0) < 1e-12 for r in dn.rows[99:]), metric
        assert any(r.action == "卖出信号" for r in up.rows), metric
        assert any(r.action == "买入" for r in dn.rows), metric
        assert abs(up.rows[120].p50 - P.median(up_vals[:121])) < 1e-12
        assert abs(dn.rows[120].p50 - P.median(dn_vals[:121])) < 1e-12


# ---------------------------------------------------------------- M-10 bootstrap

def test_bootstrap_equal_length_blocks_and_full_coverage():
    """n%H≠0：所有块等长 H；循环覆盖全样本；拼接后截回 n，不丢尾部。"""
    n, block = 950, 100
    xs = [float(i) for i in range(n)]

    class FixedRng:
        def __init__(self, starts):
            self._it = iter(starts)

        def randrange(self, upper):
            v = next(self._it)
            assert 0 <= v < upper
            return v

    # 固定起点覆盖 0..949：若每块确为 100 长且拼接后截到 950，结果恰为原样本
    starts = [0, 100, 200, 300, 400, 500, 600, 700, 800, 900]
    sample = sh._circular_block_sample(xs, block, len(starts), FixedRng(starts))
    assert len(sample) == n, f"重抽样本必须恒为 n={n}，实际 {len(sample)}"
    assert sample == xs, "等长循环块应完整覆盖原样本并截掉多余末尾"

    # 起点 949 的块越界回绕到 0..，块长仍为 100
    wrapped = sh._circular_block_sample(xs, block, 10, FixedRng([949] * 10))
    assert len(wrapped) == n
    assert wrapped[:block] == [xs[(949 + j) % n] for j in range(block)]

    out = sh.block_bootstrap_detail(
        xs, block, rounds=40, rng=random.Random(1))
    assert out.n_values == n and out.block_length == block
    assert out.n_full_blocks == 9 and out.n_draw_blocks == 10, (
        out.n_full_blocks, out.n_draw_blocks)
    assert out.ci_low is not None and out.ci_high is not None
    assert out.ci_low <= out.ci_high


def test_bootstrap_mean_expectation_matches_full_sample():
    """重抽均值期望 = 全样本均值；旧末块等权方案在此例会把 0.1579 拉成 0.1111。"""
    n, block = 950, 100
    xs = [0.0] * 900 + [3.0] * 50
    full_mean = sum(xs) / n
    assert abs(full_mean - 150.0 / 950.0) < 1e-15
    old_biased_mean = (8 * 0.0 + 1.0) / 9.0
    assert abs(old_biased_mean - 1.0 / 9.0) < 1e-15

    out = sh.block_bootstrap_detail(
        xs, block, rounds=3000, rng=random.Random(20261216))
    assert out.sample_mean is not None
    assert abs(out.sample_mean - full_mean) < 1e-15
    assert out.replicate_mean is not None
    assert abs(out.replicate_mean - full_mean) < 0.02, (
        f"重抽均值 {out.replicate_mean} 偏离全样本均值 {full_mean} 过大")
    assert abs(out.replicate_mean - old_biased_mean) > 0.02, (
        "重抽均值仍落在旧末块偏权方案的低估附近")


def test_bootstrap_n_blocks_floor_and_disclosure_gate():
    """n_blocks 必须是 floor(n/H)，门槛用真实块数：n/H∈[9.5,10) 的 9 块不披露。"""
    import report

    def trades(n):
        d0 = dt.date(2020, 1, 1)
        return [
            sh.Trade(signal_date=d0 + dt.timedelta(days=i),
                     buy_date=d0 + dt.timedelta(days=i + 1),
                     exit_date=d0 + dt.timedelta(days=i + 2),
                     quarters=1, ret_price=0.0,
                     buy_cp=100.0, exit_cp=101.0, zone="低区")
            for i in range(n)
        ]

    # n/H = 9.5 → 实际 9 个完整块，round(9.5)=10 会误放行
    b9 = sh.summarize(trades(950), holding_days=100,
                      bootstrap_rounds=30, rng=random.Random(3))
    assert b9.n_blocks == 9, f"950/100 实际 9 个满块，不能写 10（得 {b9.n_blocks}）"
    assert b9.as_row()["可切满块数"] == 9
    assert b9.ci_low is not None and b9.ci_high is not None
    assert report.ci_disclosable(b9) is False, "只有 9 个完整块却被披露 CI"

    # n/H = 9.99 同样只能算 9 块
    b99 = sh.summarize(trades(999), holding_days=100,
                       bootstrap_rounds=20, rng=random.Random(4))
    assert b99.n_blocks == 9
    assert report.ci_disclosable(b99) is False

    # 正好 10 个满块（n/H=10）才达到披露门槛
    b10 = sh.summarize(trades(1000), holding_days=100,
                       bootstrap_rounds=30, rng=random.Random(5))
    assert b10.n_blocks == 10
    assert report.ci_disclosable(b10) is True

    # 评审实测形态：N=1206, H=121 → floor=9 而不是 round=10
    out = sh.block_bootstrap_detail(
        [0.01 * (i % 7) for i in range(1206)], 121, rounds=10,
        rng=random.Random(6))
    assert out.n_full_blocks == 9
    assert out.n_draw_blocks == 10


def test_bootstrap_public_interface_is_deterministic():
    """保留 block_bootstrap_ci 的 (lo, hi) 接口与确定性种子。"""
    xs = [math.sin(i / 10.0) * 0.1 for i in range(250)]
    a = sh.block_bootstrap_ci(xs, 50, rounds=80, rng=random.Random(42))
    b = sh.block_bootstrap_ci(xs, 50, rounds=80, rng=random.Random(42))
    assert a == b
    assert isinstance(a, tuple) and len(a) == 2
    assert a[0] is not None and a[1] is not None and a[0] <= a[1]
    # 不传 rng 时默认种子固定，同样可复现
    assert (sh.block_bootstrap_ci(xs, 50, rounds=40)
            == sh.block_bootstrap_ci(xs, 50, rounds=40))
    # 完整块数 <2：宁可不给区间
    assert sh.block_bootstrap_ci(xs, 200, rounds=20) == (None, None)


# ---------------------------------------------------------------- L-02 fundamentals

def test_fin_warmup_by_quarter_index_with_early_holes():
    """前 6 个季度为空、共 27 期：第 21 个自然季（下标 20）必须已有分位。"""
    vals: list[float | None] = [None] * 6 + [
        10.0 + ((i * 7) % 13) for i in range(6, 27)]
    pts = F.build(_fin_records(vals))
    assert len(pts) == 27
    assert all(pts[k].percentile["np_ttm"] is None for k in range(20)), \
        "前 20 个季度（含缺失季）应保持暖机 None"
    assert pts[20].percentile["np_ttm"] is not None, \
        "第 21 个自然季（下标 20）已经有 15 个有效观测，必须出分位"
    assert pts[20].first_pct_index.get("np_ttm") == 20
    seen = [v for v in vals[:21] if v is not None]
    want = _natural_pct_at(seen, len(seen) - 1)
    assert abs(pts[20].percentile["np_ttm"] - want) < 1e-12
    assert sum(p.percentile["np_ttm"] is not None for p in pts) == 7
    assert all(pts[k].percentile["np_ttm"] is not None for k in range(20, 27))

    s = next(x for x in F.summarize(pts) if x.field == "np_ttm")
    assert s.first_pct_quarter == 21, f"首分位仍被推迟到第 {s.first_pct_quarter} 季"
    assert s.enough_for_percentile is True
    assert s.n_percentile == 7
    assert "晚于方案" not in s.note

    # 到第 21 季仍不足两个有效观测时才允许更晚；第 23 季出首个分位
    vals2 = [None] * 21 + [10.0, 20.0, 5.0, 8.0, 9.0, 11.0]
    pts2 = _fin_points(vals2)
    assert pts2[21].percentile["np_ttm"] is None
    assert pts2[22].percentile["np_ttm"] is not None
    assert pts2[22].first_pct_index.get("np_ttm") == 22
    s2 = next(x for x in F.summarize(pts2) if x.field == "np_ttm")
    assert s2.first_pct_quarter == 23


def test_fin_no_hole_values_match_percentile_formula():
    """无空洞样本与旧 percentile_inc 公式数值完全一致（含并列平均秩）。"""
    vals = [float((i * 5) % 7) for i in range(30)]   # 有重复值，必须平均秩
    pts = _fin_points(vals)
    assert all(p.percentile["np_ttm"] is None for p in pts[:20])
    for k in range(20, 30):
        want = _natural_pct_at(vals, k)
        got = pts[k].percentile["np_ttm"]
        assert got is not None
        assert abs(got - want) < 1e-12, (
            f"第 {k + 1} 季无空洞分位应等于公式值 {want}，实际 {got}")
    assert pts[20].first_pct_index.get("np_ttm") == 20
    # 并列值取平均秩：全相等时每个暖机后时点都应为 0.5
    flat = _fin_points([5.0] * 25)
    assert all(abs(flat[k].percentile["np_ttm"] - 0.5) < 1e-12
               for k in range(20, 25))


def test_fin_percentiles_no_lookahead_and_global_window_untouched():
    """分位只用截至当期的季度；不修改全局 percentile.WINDOW。"""
    vals: list[float | None] = [None] * 6 + [
        10.0 + ((i * 7) % 13) for i in range(6, 27)]
    saved = P.WINDOW
    P.WINDOW = 77
    try:
        pts = _fin_points(vals)
        assert P.WINDOW == 77, "财务分位计算改写了全局 percentile.WINDOW"
    finally:
        P.WINDOW = saved

    # 篡改未来季度（下标 21..26）不得改变下标 <=20 的任何分位
    future = list(vals)
    for k in range(21, 27):
        future[k] = float(future[k]) + 1000.0
    pts_future = _fin_points(future)
    assert ([p.percentile["np_ttm"] for p in pts[:21]]
            == [p.percentile["np_ttm"] for p in pts_future[:21]])
    # 截断到第 21 季，分位仍相同（没有借未来值）
    trunc = _fin_points(vals[:21])
    assert trunc[20].percentile["np_ttm"] == pts[20].percentile["np_ttm"]


def test_fin_summarize_empty_points_and_missing_field_notes():
    """points 为空或某字段全程 None：必须给出明确说明，不能对空序列 max()。"""
    # ① 空 points：三个字段各出一份摘要，不抛异常
    empty = F.summarize([])
    assert len(empty) == len(F.FIN_FIELDS) == 3
    assert {s.field for s in empty} == {fld for fld, _ in F.FIN_FIELDS}
    for s in empty:
        assert s.field and s.label
        assert s.quarters == 0
        assert s.latest is None and s.latest_pct is None
        assert s.enough_for_percentile is False
        assert "有效观测" in s.note and "暖机" in s.note
        assert "无法给出最新财务分位" in s.note
        assert s.as_row()["可用"] == "财务数据不足"

    # ② 25 个季度里 np_ttm 全程 None，其余字段正常：np_ttm 不抛异常且有说明
    pts: list[F.QuarterPoint] = []
    for k in range(25):
        d = dt.date(2000 + k // 4, (k % 4) * 3 + 3, 28)
        pts.append(F.QuarterPoint(
            period=d, visible_from=d,
            values={"np_ttm": None, "equity": float(k + 1),
                    "revenue_ttm": float(k + 1) * 2.0}))
    F.quarterly_percentiles(pts)
    out = F.summarize(pts)
    s_np = next(x for x in out if x.field == "np_ttm")
    assert s_np.quarters == 0
    assert s_np.latest is None and s_np.latest_pct is None
    assert s_np.first_pct_quarter is None and s_np.n_percentile == 0
    assert s_np.enough_for_percentile is False
    assert "有效观测" in s_np.note and "暖机" in s_np.note
    assert "无法给出最新财务分位" in s_np.note
    # 同批其他字段正常出分位，不能被空字段拖垮
    s_eq = next(x for x in out if x.field == "equity")
    assert s_eq.enough_for_percentile is True
    assert s_eq.n_percentile == 5
    s_rev = next(x for x in out if x.field == "revenue_ttm")
    assert s_rev.enough_for_percentile is True

    # ③ 三个字段全 None（未调用 percentile 计算也一样安全）
    bare = [F.QuarterPoint(period=dt.date(2000 + k // 4, (k % 4) * 3 + 3, 28),
                           visible_from=dt.date(2000 + k // 4, (k % 4) * 3 + 3, 28))
            for k in range(25)]
    out_all = F.summarize(bare)
    assert len(out_all) == 3
    for s in out_all:
        assert s.quarters == 0 and s.enough_for_percentile is False
        assert "有效观测" in s.note and "暖机" in s.note


def test_fin_summarize_accepts_one_shot_iterables():
    """summarize 只能消费 points 一次：生成器/迭代器也不得在后续遍历变空而抛错。"""
    pts = _fin_points([float((i * 5) % 7) for i in range(25)])
    out = F.summarize(p for p in pts)       # 生成器：若内部多次遍历会被消耗空
    s = next(x for x in out if x.field == "np_ttm")
    assert s.quarters == 25
    assert s.enough_for_percentile is True
    assert s.n_percentile == 5
    assert s.first_pct_quarter == 21

    # 未达暖机的非空生成器：旧代码会走 last_idx=max(...) 并对已耗尽的序列抛 ValueError
    short_pts = _fin_points([1.0] * 10)
    out_short = F.summarize(iter(short_pts))
    s_short = next(x for x in out_short if x.field == "np_ttm")
    assert s_short.quarters == 10
    assert s_short.enough_for_percentile is False
    assert "不足 21 季暖机门槛" in s_short.note


def test_fin_qoq_requires_adjacent_natural_quarters_after_asof_filter():
    """披露日倒挂、cutoff 剔除上期后：禁止拿两季前的旧季度冒充上期算 QoQ。"""
    recs = [
        _fin_record(dt.date(2019, 3, 31), dt.date(2019, 4, 30), 100.0),
        _fin_record(dt.date(2019, 6, 30), dt.date(2019, 8, 30), 110.0),
        _fin_record(dt.date(2019, 9, 30), dt.date(2019, 10, 30), 120.0),
        # 年报晚于一季报披露：cutoff=2020-04-30 时应被可见性过滤掉
        _fin_record(dt.date(2019, 12, 31), dt.date(2020, 5, 30), 130.0),
        _fin_record(dt.date(2020, 3, 31), dt.date(2020, 4, 30), 140.0),
    ]
    cutoff = dt.date(2020, 4, 30)
    kept = [r for r in recs if r.visible_from <= cutoff]
    assert [r.period for r in kept] == [
        dt.date(2019, 3, 31), dt.date(2019, 6, 30),
        dt.date(2019, 9, 30), dt.date(2020, 3, 31)]
    pts = F.build(kept)
    assert [p.period for p in pts] == [
        dt.date(2019, 3, 31), dt.date(2019, 6, 30), dt.date(2019, 9, 30),
        dt.date(2019, 12, 31), dt.date(2020, 3, 31)]
    # 被过滤掉的 2019Q4 以全 None 占位季度存在，不携带被删记录的任何数值
    ph = pts[3]
    assert ph.period == dt.date(2019, 12, 31)
    for fld, _ in F.FIN_FIELDS:
        assert ph.values.get(fld) is None
        assert ph.percentile.get(fld) is None

    # 相邻可见季度数值与原口径完全一致
    assert abs(pts[1].qoq["np_ttm"] - 10.0) < 1e-12
    assert abs(pts[2].qoq["np_ttm"] - (120.0 - 110.0) / 110.0 * 100) < 1e-12
    # 断档后的 2020Q1 不得与 2019Q3 跨两季比较（旧错值 +16.6667%）
    for fld, _ in F.FIN_FIELDS:
        assert pts[3].qoq.get(fld) is None and pts[3].base_sign.get(fld, 0) == 0
        assert pts[4].qoq.get(fld) is None and pts[4].base_sign.get(fld, 0) == 0
    s = next(x for x in F.summarize(pts) if x.field == "np_ttm")
    assert s.latest_qoq is None and s.latest_base_sign == 0
    assert "不足 21 季暖机门槛" in s.note

    qd = F.qoq_distribution(pts, "np_ttm")
    want_q2 = 10.0
    want_q3 = (120.0 - 110.0) / 110.0 * 100
    assert qd["正基数"]["count"] == 2, qd
    assert abs(qd["正基数"]["mean"] - (want_q2 + want_q3) / 2) < 1e-12
    qb = F.qoq_bins(pts, "np_ttm")
    assert qb["n"] == 2, qb
    assert abs(qb["mean"] - (want_q2 + want_q3) / 2) < 1e-12
    assert "1 期上期缺失记 N/A" in qb["note"]
    assert "1 期首期无上期记 N/A" in qb["note"]


def test_fin_missing_whole_quarter_gets_placeholder_and_blocks_qoq():
    """整条报告期记录缺失（不是字段 None）：补自然季度占位，断档后 QoQ=N/A。"""
    recs = [
        _fin_record(dt.date(2019, 3, 31), dt.date(2019, 4, 30), 100.0),
        _fin_record(dt.date(2019, 6, 30), dt.date(2019, 8, 30), 110.0),
        # 2019-09-30 整季记录缺失
        _fin_record(dt.date(2019, 12, 31), dt.date(2020, 4, 30), 140.0),
        _fin_record(dt.date(2020, 3, 31), dt.date(2020, 4, 30), 150.0),
    ]
    pts = F.build(recs)
    assert [p.period for p in pts] == [
        dt.date(2019, 3, 31), dt.date(2019, 6, 30), dt.date(2019, 9, 30),
        dt.date(2019, 12, 31), dt.date(2020, 3, 31)]
    ph = pts[2]
    assert ph.period == dt.date(2019, 9, 30)
    for fld, _ in F.FIN_FIELDS:
        assert ph.values.get(fld) is None
        assert ph.qoq.get(fld) is None and ph.base_sign.get(fld, 0) == 0
        assert ph.percentile.get(fld) is None
    # 紧邻占位季的 2019Q4 无上期 → N/A；2020Q1 与 2019Q4 相邻 → 正常计算
    assert pts[3].qoq.get("np_ttm") is None and pts[3].base_sign.get("np_ttm", 0) == 0
    assert abs(pts[4].qoq["np_ttm"] - (150.0 - 140.0) / 140.0 * 100) < 1e-12


def test_fin_semiannual_records_use_natural_quarter_skeleton():
    """半年一期/整季缺失：自然季度骨架铺齐，第 21 个自然季起出分位、QoQ 全 N/A。"""
    start_q = _qidx(dt.date(2015, 6, 30))
    periods = [_qend(start_q + 2 * k) for k in range(22)]     # 2015Q2..2025Q4，半年一条
    recs = [_fin_record(p, p + dt.timedelta(days=100), 100.0 + 7 * k)
            for k, p in enumerate(periods)]
    pts = F.build(recs)
    assert len(pts) == 43, "2015Q2..2025Q4 应铺成 43 个自然季度"
    assert pts[0].period == dt.date(2015, 6, 30)
    assert pts[-1].period == dt.date(2025, 12, 31)
    # 奇数下标是缺失整季占位（如 2015Q3），values 全 None
    for odd in range(1, len(pts), 2):
        assert pts[odd].period == _qend(start_q + odd)
        for fld, _ in F.FIN_FIELDS:
            assert pts[odd].values.get(fld) is None
    # 每个实际报告期的上一自然季都是占位/不存在 → 不得把半年变化当季度环比
    for p in pts:
        assert p.qoq.get("np_ttm") is None
        assert p.base_sign.get("np_ttm", 0) == 0
    qb = F.qoq_bins(pts, "np_ttm")
    assert qb["n"] == 0 and "N/A" in qb["note"]
    qd = F.qoq_distribution(pts, "np_ttm")
    assert qd["正基数"]["count"] == 0 and qd["负基数"]["count"] == 0

    # 第 21 个自然季（index 20）是 2020Q2（2020-06-30）：此时已有 11 个有效观测
    assert pts[20].period == dt.date(2020, 6, 30)
    assert all(p.percentile.get("np_ttm") is None for p in pts[:20])
    assert pts[20].percentile["np_ttm"] is not None
    s = next(x for x in F.summarize(pts) if x.field == "np_ttm")
    assert s.first_pct_quarter == 21
    assert s.n_percentile == 12       # 偶数下标 20,22,...,42
    assert F.pct_distribution(pts, "np_ttm")["n"] == 12

    # 直接把未铺骨架的稀疏季度点交给 quarterly_percentiles，暖机也按真实日历季度
    sparse = [F.QuarterPoint(period=p, visible_from=p,
                             values={"np_ttm": 100.0 + 7 * k})
              for k, p in enumerate(periods)]
    F.quarterly_percentiles(sparse)
    assert sparse[9].percentile["np_ttm"] is None
    assert sparse[10].percentile["np_ttm"] is not None   # 2020-06-30 = 第21自然季
    assert sparse[10].first_pct_index.get("np_ttm") == 20
    ss = next(x for x in F.summarize(sparse) if x.field == "np_ttm")
    assert ss.first_pct_quarter == 21
    assert ss.n_percentile == 12


def test_fin_real_cache_natural_quarter_skeleton_and_qoq_readonly():
    """半年一期自然季度暖机（内嵌 fixture 始终跑；本机有真实缓存时再只读交叉核对）。"""
    fs_dir = pathlib.Path(_ROOT) / "cache" / "fs" / "cn"
    cases = {
        "930604": (23, dt.date(2015, 6, 30), 45, dt.date(2020, 6, 30), 13),
        "930625": (21, dt.date(2016, 6, 30), 41, dt.date(2021, 6, 30), 11),
        "930796": (21, dt.date(2016, 6, 30), 41, dt.date(2021, 6, 30), 11),
        "H30533": (24, dt.date(2014, 12, 31), 47, dt.date(2019, 12, 31), 14),
    }

    def _check(code: str, pts, n_skeleton: int, first_period: dt.date,
               n_pct: int) -> None:
        assert len(pts) == n_skeleton, (code, len(pts), n_skeleton)
        assert pts[20].period == first_period, (code, pts[20].period)
        assert pts[20].percentile.get("np_ttm") is not None, code
        s = next(x for x in F.summarize(pts) if x.field == "np_ttm")
        assert s.quarters > 0, code
        assert s.first_pct_quarter == 21, (code, s.first_pct_quarter)
        assert s.n_percentile == n_pct, (code, s.n_percentile)
        assert F.pct_distribution(pts, "np_ttm")["n"] == n_pct, code
        # 全部为半年一期：任一期都没有相邻上季，季度环比必须全 N/A
        assert all(p.qoq.get("np_ttm") is None for p in pts), code
        assert all(p.base_sign.get("np_ttm", 0) == 0 for p in pts), code
        assert F.qoq_bins(pts, "np_ttm")["n"] == 0, code

    # ① 内嵌 fixture（始终执行，不依赖 ignored cache）：逐项复现 4 个真实缓存的
    # 报告期分布与自然季度骨架规模。CI 在干净 clone 中也会真正跑这些断言。
    for code, (n_records, start, n_skeleton, first_period, n_pct) in cases.items():
        recs = _semiannual_records(n_records, start)
        pts = F.build(recs)
        _check(code, pts, n_skeleton, first_period, n_pct)
        s = next(x for x in F.summarize(pts) if x.field == "np_ttm")
        assert s.quarters == n_records, code

    # ② 本机若存在原始缓存，再做同一组只读核对（条件分支，不提前 return；
    # 即使干净 clone 无缓存，① 的核心断言也已全部执行）。
    if all((fs_dir / f"{code}.json").is_file() for code in cases):
        import contracts

        def _load(code: str):
            payload = json.loads(
                (fs_dir / f"{code}.json").read_text(encoding="utf-8"))
            rows = payload.get("data", payload) if isinstance(payload, dict) else payload
            fin, _stats = contracts.normalize_fin(
                rows, code=code, area="cn")
            return fin

        for code, (n_records, start, n_skeleton, first_period, n_pct) in cases.items():
            fin = _load(code)
            # 本机缓存会随回填/新披露增长；只有仍与内嵌快照同形时才做只读逐项核对，
            # 否则由上一段内嵌 fixture 保证断言（避免把外部缓存规模写成永久测试前提）。
            if (len(fin) != n_records or (fin and fin[0].period != start)
                    or not any(r.np_ttm is not None for r in fin)):
                continue
            pts = F.build(fin)
            _check(code, pts, n_skeleton, first_period, n_pct)

        p827 = fs_dir / "000827.json"
        if p827.is_file():
            fin = _load("000827")
            # 仅当本机缓存仍与内嵌快照同形（旧口径缓存缺新字段时长度为 0）才核对。
            if len(fin) == 57 and any(r.np_ttm is not None for r in fin):
                cutoff = dt.date(2020, 4, 30)
                pts = F.build([r for r in fin if r.visible_from <= cutoff])
                placeholder = [p for p in pts if p.period == dt.date(2019, 12, 31)]
                assert len(placeholder) == 1
                for fld, _ in F.FIN_FIELDS:
                    assert placeholder[0].values.get(fld) is None
                    assert pts[-1].qoq.get(fld) is None
                    assert pts[-1].base_sign.get(fld, 0) == 0
                assert pts[-1].period == dt.date(2020, 3, 31)
                s = next(x for x in F.summarize(pts) if x.field == "np_ttm")
                assert s.latest_qoq is None and s.latest_base_sign == 0
                assert F.qoq_bins(pts, "np_ttm")["n"] == 24
                assert F.qoq_distribution(pts, "np_ttm")["正基数"]["count"] == 24


def test_l01_review_tests_not_recollected_by_test_backtest():
    """L-01：test_backtest 的模块级命名空间不得再绑定评审测试函数造成重复收集。"""
    import stats.test_backtest as tb_test
    import stats.test_review_stats as rs
    rebound = sorted(
        name for name in vars(tb_test)
        if name.startswith("test_") and callable(getattr(tb_test, name))
        and getattr(getattr(tb_test, name), "__module__", "") == rs.__name__)
    assert not rebound, f"test_backtest 又在模块级绑定了评审测试名：{rebound}"
    assert hasattr(tb_test, "_REVIEW_TEST_NAMES"), "独立 runner 应保留别名调用名单"
    assert set(tb_test._REVIEW_TEST_NAMES) <= {
        n for n in vars(rs) if n.startswith("test_") and callable(getattr(rs, n))}
    assert not (set(tb_test._TEST_NAMES) & set(tb_test._REVIEW_TEST_NAMES)), \
        "本地白名单与评审测试名单不应交叉，否则独立 runner 会重复执行"


def test_qoq_bins_na_note_excludes_skeleton_placeholders():
    """qoq_bins 的 N/A 期数只数实际报告期，不把自然季度骨架占位季当报告期。"""
    # 半年一期 fixture：22 个实际报告期、43 个骨架位；N/A 应写 22 期而非 43 期
    start_q = _qidx(dt.date(2015, 6, 30))
    periods = [_qend(start_q + 2 * k) for k in range(22)]
    recs = [_fin_record(p, p + dt.timedelta(days=100), 100.0 + 7 * k)
            for k, p in enumerate(periods)]
    pts = F.build(recs)
    assert len(pts) == 43
    assert sum(1 for p in pts if p.placeholder) == 21
    assert sum(1 for p in pts if not p.placeholder) == 22
    qb = F.qoq_bins(pts, "np_ttm")
    assert qb["n"] == 0
    assert "21 期上期缺失记 N/A" in qb["note"], qb["note"]
    assert "1 期首期无上期记 N/A" in qb["note"], qb["note"]
    assert "22 期" not in qb["note"]  # 22 个实际报告期被拆成 21 上期缺失 + 1 首期
    assert "43 期" not in qb["note"]

    # 缺整季 fixture：4 个实际报告期 + 1 个骨架占位；N/A 只数 2 个实际报告期
    recs2 = [
        _fin_record(dt.date(2019, 3, 31), dt.date(2019, 4, 30), 100.0),
        _fin_record(dt.date(2019, 6, 30), dt.date(2019, 8, 30), 110.0),
        _fin_record(dt.date(2019, 12, 31), dt.date(2020, 4, 30), 140.0),
        _fin_record(dt.date(2020, 3, 31), dt.date(2020, 4, 30), 150.0),
    ]
    pts2 = F.build(recs2)
    assert len(pts2) == 5 and sum(1 for p in pts2 if p.placeholder) == 1
    qb2 = F.qoq_bins(pts2, "np_ttm")
    assert qb2["n"] == 2
    assert "1 期上期缺失记 N/A" in qb2["note"], qb2["note"]
    assert "1 期首期无上期记 N/A" in qb2["note"], qb2["note"]

    # 内嵌 930604 形 fixture（23 个半年报告期 / 45 个骨架位）：
    # 实际报告期 23 个，N/A 应拆成 22 期上期缺失 + 1 期首期无上期，不是 45 期。
    pts_23 = F.build(_semiannual_records(23, dt.date(2015, 6, 30)))
    assert len(pts_23) == 45
    qb_23 = F.qoq_bins(pts_23, "np_ttm")
    assert qb_23["n"] == 0
    assert "22 期上期缺失记 N/A" in qb_23["note"], qb_23["note"]
    assert "1 期首期无上期记 N/A" in qb_23["note"], qb_23["note"]
    assert "45 期" not in qb_23["note"]

    # 真实缓存只读补充（先有上面的 fixture 断言，故无缓存也不是零断言 pass）：
    # 930604 实际报告期 23 个（不是骨架 45 个）；000827 cutoff 后 N/A 实际报告期 6 个。
    fs_dir = pathlib.Path(_ROOT) / "cache" / "fs" / "cn"
    if (fs_dir / "930604.json").is_file():
        import contracts

        def _load(code: str):
            payload = json.loads(
                (fs_dir / f"{code}.json").read_text(encoding="utf-8"))
            rows = payload.get("data", payload) if isinstance(payload, dict) else payload
            fin, _stats = contracts.normalize_fin(
                rows, code=code, area="cn")
            return fin

        fin930 = _load("930604")
        if len(fin930) == 23 and any(r.np_ttm is not None for r in fin930):
            pts3 = F.build(fin930)
            qb3 = F.qoq_bins(pts3, "np_ttm")
            assert qb3["n"] == 0
            assert "22 期上期缺失记 N/A" in qb3["note"], qb3["note"]
            assert "1 期首期无上期记 N/A" in qb3["note"], qb3["note"]
            assert "45 期" not in qb3["note"]

            if (fs_dir / "000827.json").is_file():
                fin827 = _load("000827")
                if len(fin827) == 57 and any(r.np_ttm is not None for r in fin827):
                    cutoff = dt.date(2020, 4, 30)
                    pts4 = F.build([r for r in fin827
                                    if r.visible_from <= cutoff])
                    qb4 = F.qoq_bins(pts4, "np_ttm")
                    actual_na = sum(
                        1 for p in pts4
                        if not p.placeholder and p.qoq.get("np_ttm") is None
                        and p.base_sign.get("np_ttm", 0) == 0)
                    assert actual_na == 6
                    # 具体原因是本期缺失/上期缺失混合；总数 6 必须由分项相加得到（无占位）
                    assert sum(int(tok.split(" 期")[0])
                               for tok in qb4["note"].split("；")
                               if " 期" in tok and "负基数" not in tok) == 6
                    assert "本期缺失记 N/A" in qb4["note"], qb4["note"]
                    assert "上期缺失记 N/A" in qb4["note"], qb4["note"]


def _work_tmp(name: str) -> pathlib.Path:
    d = (pathlib.Path(_ROOT) / ".pytest_tmp"
         / f"review_stats_{name}_{uuid.uuid4().hex}")
    d.mkdir(parents=True, exist_ok=True)
    return d


def test_negative_valuation_ratio_html_csv_and_status_end_to_end():
    """全负 PE/PB/PS：倒数式买卖 + HTML 规则/CSV 状态/口径注端到端一致。"""
    # 先 -10 建历史中位数，再 -20 更便宜（买入 2 份），回升到 -5 更贵（卖出 2 份）平仓
    vals = ([-10.0] * 100 + [-20.0, -20.0, -20.0, -15.0, -10.0, -5.0]
            + [-5.0] * 7)
    results = {}
    for metric, fld in (("PE", "pe_ttm.mcw"), ("PB", "pb.mcw"),
                        ("PS", "ps_ttm.mcw")):
        res = bt.run(_bt_days(vals, fld, cp=100.0), metric=metric)
        buys = [r for r in res.rows if r.action == "买入"]
        sells = [r for r in res.rows if r.action == "卖出"]
        assert [round(r.d_shares, 12) for r in buys] == [2.0, 2.0, 2.0, 1.5], metric
        assert [round(r.d_shares, 12) for r in sells] == [-2.0, -2.0, -2.0, -1.5], metric
        assert res.shares == 0.0 and res.trades and res.trades[0].closed is True
        # 全负同号：状态必须全部“可比”，不得“可比”却成交/暂停矛盾
        assert all(r.p50_status == "可比" for r in res.rows), metric
        for r in res.rows:
            assert bt.is_comparable(r.p50, r.value)
            assert r.p50_status == bt.p50_status_for(r.p50, r.value)
            if r.action != "观望":
                assert r.action in ("买入信号", "卖出信号", "买入", "卖出")
        results[metric] = res

    # 单一符号分流显示：全负结果只展示倒数式，不能再说旧式或“不可比时不成交”
    html = report_backtest.render_backtest(results, (20, 35, 65, 80))
    assert "未计税费、佣金、跟踪误差、冲击成本" in html
    assert "v_now / P50" in html
    assert "min(P50 / v_now, 当前持仓)" in html
    assert "P50 / 当日估值" not in html
    assert "min(当日估值 / P50" not in html
    assert "估值/P50 不可比时不成交" not in html
    assert "同号负值倒数式" in html

    # CSV：状态与实际可比性一致；口径注解释倒数式
    tmp = _work_tmp("neg_ratio")
    try:
        files = report_backtest.write_csv(tmp, results)
        assert len(files) == 3
        for p in files:
            text = p.read_text(encoding="utf-8-sig")
            rows = list(csv.DictReader(io.StringIO(text)))
            buy = next(r for r in rows if r["动作"] == "买入")
            sell = next(r for r in rows if r["动作"] == "卖出")
            assert buy["P50状态"] == "可比" and sell["P50状态"] == "可比"
            assert "同号负值倒数式" in buy["P50口径注"]
            assert "v_now / P50" in buy["P50口径注"]
            assert "min(P50 / v_now, 当前持仓)" in buy["P50口径注"]
            assert "P50≤0" not in text
            assert not any(r["P50状态"] == "不可比" for r in rows)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_positive_valuation_backtest_report_text_unchanged():
    """正 P50 的 PE/PB/PS：旧规则文本、份额结果保持原样，不混入倒数式。"""
    res = bt.run(_bt_days([10.0] * 100 + [8.0, 6.0, 4.0, 2.0, 2.0],
                          "pe_ttm.mcw", cp=100.0), metric="PE")
    buys = [r for r in res.rows if r.action == "买入"]
    assert [round(r.d_shares, 4) for r in buys] == [1.25, 1.6667, 2.5, 5.0]
    assert all(r.p50_status == "可比" for r in res.rows if r.p50 is not None)
    html = report_backtest.render_backtest({"PE": res}, (20, 35, 65, 80))
    assert "<code>P50 / 当日估值</code>" in html
    assert "<code>min(当日估值 / P50, 当前持仓)</code>" in html
    assert "估值/P50 不可比时不成交" in html
    assert "v_now / P50" not in html
    assert "min(P50 / v_now" not in html
    assert bt.p50_csv_note(False, res.rows[-1].p50) == ""


def test_p50_status_matches_comparability_and_zero_reasons():
    """L-01：状态与成交/暂停共用 is_comparable；零 DYR/P50、异号均给明确原因。"""
    # 当前 DYR=0：不能再显示“可比 + 暂停（P50不可比）”
    r = bt.run(_bt_days([2.0] * 100 + [0.0, 0.0, 0.0], "dyr.mcw", cp=100.0),
               metric="DYR")
    zero_rows = [x for x in r.rows if x.value == 0.0]
    assert zero_rows
    assert all(x.p50_status == "当前估值=0不可比" for x in zero_rows)
    assert any(x.action == "暂停（当前估值=0不可比）" for x in zero_rows)
    for x in r.rows:
        v_now = None if x.value is None else -x.value
        if x.p50 is not None and v_now is not None:
            assert x.p50_status == bt.p50_status_for(x.p50, v_now)
        if x.action.startswith("暂停"):
            assert x.p50_status != "可比"

    # 中位 DYR=0（取负后 -0.0）：P50=0 不可比，暂停原因明确
    r0 = bt.run(_bt_days([0.0] * 100 + [2.0, 2.0, 2.0], "dyr.mcw", cp=100.0),
                metric="DYR")
    z = [x for x in r0.rows if x.p50 == 0.0]
    assert z
    assert all(x.p50_status == "P50=0不可比" for x in z)
    assert any(x.action == "暂停（P50=0不可比）" for x in z)

    # 正 P50 遇到负当前估值：异号不可比，暂停原因明确（不再笼统“P50不可比”）
    rn = bt.run(_bt_days([10.0] * 100 + [-5.0, -5.0, -5.0], "pe_ttm.mcw",
                         cp=100.0), metric="PE")
    bad = [x for x in rn.rows if x.value is not None and x.value < 0]
    assert bad and all(x.p50 is not None and x.p50 > 0 for x in bad)
    assert all(x.p50_status == "P50与估值异号不可比" for x in bad)
    assert any(x.action == "暂停（P50与估值异号不可比）" for x in bad)
    assert not any(x.p50_status == "可比" and x.action.startswith("暂停")
                   for x in rn.rows)
    assert bt.is_comparable(-2.0, -3.0) is True
    assert bt.is_comparable(2.0, -3.0) is False
    assert bt.is_comparable(0.0, -3.0) is False


def test_custom_bounds_are_rendered_in_backtest_rules():
    """L-02：--bounds 传入的买卖端点必须进入报告规则，不硬编码 20/80。"""
    vals = [10.0 + ((i * 7) % 23) for i in range(140)]
    res = bt.run(_bt_days(vals, "pe_ttm.mcw", cp=100.0), metric="PE",
                 bounds=(10, 30, 70, 90))
    html = report_backtest.render_backtest({"PE": res}, (10, 30, 70, 90))
    assert "≤10%" in html and "&gt;90%" in html
    assert "≤20%" not in html and "&gt;80%" not in html
    assert "20,35,65,80" not in html
    # 默认参数文本保持 20/80
    h_default = report_backtest.render_backtest({"PE": res}, (20, 35, 65, 80))
    assert "≤20%" in h_default and "&gt;80%" in h_default


def test_qoq_bins_exact_8_boundary_and_boundary_values():
    """L-03：恰好 8% 归 [4%,8%]，只有严格 >8% 才进“>8% 高速”。"""
    vals = [-0.1, 0.0, 4.0, 8.0, 8.0001]
    pts = []
    for k, g in enumerate(vals):
        d = _qend(_qidx(dt.date(2020, 3, 31)) + k)
        pts.append(F.QuarterPoint(period=d, visible_from=d,
                                  values={"np_ttm": 1.0},
                                  qoq={"np_ttm": g},
                                  base_sign={"np_ttm": 1}))
    d = F.qoq_bins(pts, "np_ttm")
    counts = {b["label"]: b["count"] for b in d["bins"]}
    assert d["n"] == 5
    assert counts["<0% 下降"] == 1
    assert counts["[0,1%)"] == 1
    assert counts["[4%,8%]"] == 2
    assert counts[">8% 高速"] == 1
    assert sum(counts.values()) == d["n"]
    assert abs(sum(b["share"] for b in d["bins"]) - 1.0) < 1e-12
    # 由真实 qoq_change 计算出的恰好 8% 也归上一档
    recs = [_fin_record(_qend(_qidx(dt.date(2020, 3, 31))), dt.date(2020, 4, 30), 100.0),
            _fin_record(_qend(_qidx(dt.date(2020, 3, 31)) + 1), dt.date(2020, 8, 30), 108.0)]
    pts2 = F.build(recs)
    assert abs(pts2[1].qoq["np_ttm"] - 8.0) < 1e-12
    d2 = F.qoq_bins(pts2, "np_ttm")
    got2 = {b["label"]: b["count"] for b in d2["bins"]}
    assert got2["[4%,8%]"] == 1 and got2[">8% 高速"] == 0
    # 浮点反例：1→1.08 / 3→3.24 / 10→10.8 的原始 g 都是 8.000000000000007，
    # 但显示为 +8.0%，必须在分档前稳定舍入归入 [4%,8%]；真实 >8 仍进高速。
    for prev, cur in ((1.0, 1.08), (3.0, 3.24), (10.0, 10.8), (100.0, 108.0)):
        g, _sg = F.qoq_change(prev, cur)
        recs3 = [_fin_record(_qend(_qidx(dt.date(2020, 3, 31))),
                             dt.date(2020, 4, 30), prev),
                 _fin_record(_qend(_qidx(dt.date(2020, 3, 31)) + 1),
                             dt.date(2020, 8, 30), cur)]
        pts3 = F.build(recs3)
        assert abs(pts3[1].qoq["np_ttm"] - g) < 1e-15
        counts3 = {b["label"]: b["count"] for b in F.qoq_bins(pts3, "np_ttm")["bins"]}
        assert counts3["[4%,8%]"] == 1, (prev, cur, g, counts3)
        assert counts3[">8% 高速"] == 0, (prev, cur, g, counts3)
    for prev, cur in ((1.0, 1.080001), (10.0, 10.80001)):
        recs4 = [_fin_record(_qend(_qidx(dt.date(2020, 3, 31))),
                             dt.date(2020, 4, 30), prev),
                 _fin_record(_qend(_qidx(dt.date(2020, 3, 31)) + 1),
                             dt.date(2020, 8, 30), cur)]
        pts4 = F.build(recs4)
        counts4 = {b["label"]: b["count"] for b in F.qoq_bins(pts4, "np_ttm")["bins"]}
        assert counts4[">8% 高速"] == 1, (prev, cur, counts4)
        assert counts4["[4%,8%]"] == 0, (prev, cur, counts4)
    recs_below = [_fin_record(_qend(_qidx(dt.date(2020, 3, 31))),
                              dt.date(2020, 4, 30), 1.0),
                  _fin_record(_qend(_qidx(dt.date(2020, 3, 31)) + 1),
                              dt.date(2020, 8, 30), 1.079999)]
    pts_below = F.build(recs_below)
    counts_below = {b["label"]: b["count"]
                    for b in F.qoq_bins(pts_below, "np_ttm")["bins"]}
    assert counts_below["[4%,8%]"] == 1 and counts_below[">8% 高速"] == 0


def test_svg_warmup_line_uses_full_sample_date_with_missing_cp():
    """SVG 暖机线按主样本首个非空分位定位，不按过滤缺价后的行号。

    本夹具 PE 前值全部有效，累计有效观测在第 100 行达到 100 个，首分位仍在下标 99。
    """
    n = 140
    vals = [10.0 + ((i * 7) % 23) for i in range(n)]
    days = [{"date": (dt.date(2020, 1, 1) + dt.timedelta(days=i)).isoformat(),
             "cp": None if i < 12 else 100.0 + i, "pe_ttm.mcw": v}
            for i, v in enumerate(vals)]
    res = bt.run(days, metric="PE")
    svg = report_backtest.render_equity_svg(res)
    import re
    m = re.search(r'<line x1="([0-9.]+)"[^>]*data-warmup-index="99" '
                  r'data-warmup-date="([^"]+)"', svg)
    assert m, "SVG 缺暖机线定位属性（应标记第100个主样本交易日）"
    x = float(m.group(1))
    assert m.group(2) == res.rows[99].date.isoformat(), (m.group(2), res.rows[99].date)
    # 140 行主样本、画布 1080 宽、pad_l=64、pad_r=82 → 第100日(下标99)像素位置
    expected_x = 64 + (1080 - 64 - 82) * 99 / (len(res.rows) - 1)
    assert abs(x - expected_x) < 0.11, (x, expected_x)
    # 首笔买入发生在主样本第100日之后，不再被画到暖机线之前
    first_buy_i = next(i for i, r in enumerate(res.rows) if r.action == "买入")
    assert first_buy_i > 99
    assert res.rows[99].date < res.rows[first_buy_i].date


def test_svg_warmup_line_uses_first_nonempty_percentile_not_row_100():
    """PE 前段缺失/零值不占有效观测：暖机线必须画在首个实际分位日，而非第 100 行。"""
    n = 160
    vals = [None] * 30 + [0.0] * 10 + [10.0 + ((i * 7) % 23) for i in range(n - 40)]
    days = [{"date": (dt.date(2020, 1, 1) + dt.timedelta(days=i)).isoformat(),
             "cp": 100.0 + i, "pe_ttm.mcw": v}
            for i, v in enumerate(vals)]
    res = bt.run(days, metric="PE")
    first_pct_i = next(i for i, r in enumerate(res.rows) if r.pct is not None)
    assert first_pct_i == 139, first_pct_i  # 40 个缺失/零值不计入，之后第 100 个有效观测
    svg = report_backtest.render_equity_svg(res)
    import re
    m = re.search(r'<line x1="([0-9.]+)"[^>]*data-warmup-index="(\d+)" '
                  r'data-warmup-date="([^"]+)"', svg)
    assert m, "SVG 缺暖机线定位属性"
    assert int(m.group(2)) == first_pct_i
    assert m.group(3) == res.rows[first_pct_i].date.isoformat()
    expected_x = 64 + (1080 - 64 - 82) * first_pct_i / (len(res.rows) - 1)
    assert abs(float(m.group(1)) - expected_x) < 0.11
    assert "暖机完成 →" in svg
    assert f'暖机 {bt.MIN_DAYS} 日' not in svg


def test_t_plus_1_execution_status_uses_signal_day_valuation():
    """T+1 成交行 P50 状态取信号日 T，不因成交日估值反转而与动作矛盾。"""
    res = bt.run(_bt_days([10.0] * 100 + [6.0, -5.0, -5.0],
                          "pe_ttm.mcw", cp=100.0), metric="PE")
    signal = res.rows[100]
    assert signal.action == "买入信号" and signal.p50_status == "可比"
    assert signal.p50_status_basis == "当日" and signal.signal_date is None
    exec_row = res.rows[101]
    assert exec_row.action == "买入"
    assert abs(exec_row.d_shares - 10.0 / 6.0) < 1e-12
    # 成交日自身估值已与 P50 异号，但动作由 T=100 信号生成 → 状态必须是信号日“可比”
    assert bt.p50_status_for(exec_row.p50, exec_row.value) == "P50与估值异号不可比"
    assert exec_row.p50_status == "可比"
    assert exec_row.p50_status_basis == "信号日T"
    assert exec_row.signal_date == signal.date

    # 零边界：信号日 DYR=3 可比并买入，成交日 DYR=0；成交行状态仍按信号日可比
    rd = bt.run(_bt_days([2.0] * 100 + [3.0, 0.0, 0.0],
                         "dyr.mcw", cp=100.0), metric="DYR")
    sig_d = rd.rows[100]
    assert sig_d.action == "买入信号" and sig_d.p50_status == "可比"
    exec_d = rd.rows[101]
    assert exec_d.action == "买入" and exec_d.p50_status == "可比"
    assert exec_d.p50_status_basis == "信号日T"
    assert exec_d.signal_date == sig_d.date
    assert bt.p50_status_for(exec_d.p50, -exec_d.value) == "当前估值=0不可比"
    assert rd.rows[102].p50_status_basis == "当日"
    assert rd.rows[102].p50_status == "当前估值=0不可比"

    # CSV 同时给出状态时点与信号日，成交行不再与状态矛盾
    import report_backtest
    tmp = _work_tmp("t1_status")
    try:
        p = report_backtest.write_csv(tmp, {"PE": res})[0]
        rows = list(csv.DictReader(io.StringIO(p.read_text(encoding="utf-8-sig"))))
        buy = next(r for r in rows if r["动作"] == "买入")
        assert buy["P50状态"] == "可比"
        assert buy["P50状态时点"] == "信号日T"
        assert buy["信号日"] == signal.date.isoformat()
        sig_row = next(r for r in rows if r["动作"] == "买入信号")
        assert sig_row["P50状态时点"] == "当日" and sig_row["信号日"] == ""
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_qoq_bins_na_reasons_distinguish_current_and_previous():
    """L-04：本期缺失、上期缺失、上期为 0、首期无上期分别计数说明。"""
    q0 = _qidx(dt.date(2019, 3, 31))
    recs = [
        _fin_record(_qend(q0 + 0), dt.date(2019, 4, 30), 100.0),   # 首期有值无上期
        _fin_record(_qend(q0 + 1), dt.date(2019, 8, 30), 110.0),   # 有效 +10%
        _fin_record(_qend(q0 + 2), dt.date(2019, 10, 30), None),   # 本期缺失
        _fin_record(_qend(q0 + 3), dt.date(2020, 4, 30), 130.0),   # 上期缺失
        _fin_record(_qend(q0 + 4), dt.date(2020, 4, 30), 140.0),   # 有效 +7.69%
        _fin_record(_qend(q0 + 5), dt.date(2020, 8, 30), 0.0),     # 有效 -100%
        _fin_record(_qend(q0 + 6), dt.date(2020, 10, 30), 50.0),   # 上期为 0
    ]
    pts = F.build(recs)
    d = F.qoq_bins(pts, "np_ttm")
    assert d["n"] == 3
    note = d["note"]
    for want in ("1 期本期缺失记 N/A", "1 期上期缺失记 N/A",
                 "1 期上期为 0 记 N/A", "1 期首期无上期记 N/A"):
        assert want in note, (want, note)
    assert "上期为 0/缺失" not in note
    assert sum(int(tok.split(" 期")[0]) for tok in note.split("；")) == 4


def test_backtest_missing_cp_leading_keeps_full_sample_percentiles():
    """M-22 前导缺价：仍进入分位/暖机/门控；不成交，基准按首个有效价起算。"""
    n = 140
    vals = [10.0 + ((i * 7) % 23) for i in range(n)]
    days = [{"date": (dt.date(2020, 1, 1) + dt.timedelta(days=i)).isoformat(),
             "cp": None if i < 12 else 100.0 + i, "pe_ttm.mcw": v}
            for i, v in enumerate(vals)]
    res = bt.run(days, metric="PE")
    assert len(res.rows) == n
    assert res.n_sample_days == n and res.n_price_missing == 12
    assert res.n_tradable_days == n - 12
    expected = P.expanding_percentiles_missing(vals)
    for i in (0, 98, 99, 100, 120, 139):
        got = res.rows[i].pct
        want = None if expected[i] is None else expected[i] * 100.0
        if want is None:
            assert got is None, i
        else:
            assert got is not None and abs(got - want) < 1e-12, (i, got, want)
    assert res.rows[98].pct is None and res.rows[99].pct is not None
    for i in range(12):
        r = res.rows[i]
        assert r.price_missing is True and r.price == 0.0
        assert r.action == "缺价（跳过成交）" and r.d_shares == 0
    assert all(not r.price_missing for r in res.rows[12:])
    assert abs(res.bh_return - ((100.0 + 139) / (100.0 + 12) - 1)) < 1e-12
    assert res.identity_err < 1e-9


def test_backtest_missing_cp_middle_skips_execution_and_carries_signal():
    """M-22 夹心缺价：当日不成交、待执行信号顺延；分位仍按完整样本重算。"""
    vals = [10.0] * 100 + [8.0, 7.0, 6.0, 5.0, 4.0, 3.0, 2.0, 1.0]
    days = [{"date": (dt.date(2020, 1, 1) + dt.timedelta(days=i)).isoformat(),
             "cp": 100.0 + i, "pe_ttm.mcw": v}
            for i, v in enumerate(vals)]
    days[101]["cp"] = None
    res = bt.run(days, metric="PE")
    expected = P.expanding_percentiles_missing(vals)
    assert abs(res.rows[101].pct - expected[101] * 100.0) < 1e-12
    missing = res.rows[101]
    assert missing.price_missing is True and missing.price == days[100]["cp"]
    assert missing.action == "缺价（跳过成交）"
    assert missing.d_shares == 0 and missing.shares == 0 and missing.invested == 0
    # 100 日信号在 101 缺价日无法成交；101 日的新信号覆盖 pending，102 日成交
    exec_row = res.rows[102]
    assert exec_row.action == "买入" and exec_row.price_missing is False
    assert abs(exec_row.p50 - 10.0) < 1e-12
    assert abs(exec_row.d_shares - 10.0 / 7.0) < 1e-12
    assert abs(exec_row.amount - (10.0 / 7.0) * days[102]["cp"]) < 1e-9
    assert res.n_price_missing == 1


def test_backtest_missing_cp_tail_carries_valuation_without_trade():
    """M-22 尾部缺价：保留行与持仓，按上一有效收盘价结转，不成交、不取未来价。"""
    vals = [10.0] * 100 + [8.0, 6.0, 4.0, 2.0, 2.0] + [2.0] * 5
    days = [{"date": (dt.date(2020, 1, 1) + dt.timedelta(days=i)).isoformat(),
             "cp": 100.0 + i, "pe_ttm.mcw": v}
            for i, v in enumerate(vals)]
    for i in range(105, 110):
        days[i]["cp"] = None
    res = bt.run(days, metric="PE")
    assert len(res.rows) == 110
    assert res.n_price_missing == 5
    last_valid = res.rows[104]
    assert last_valid.shares > 0
    for r in res.rows[105:]:
        assert r.price_missing is True
        assert r.price == last_valid.price
        assert r.action == "缺价（跳过成交）"
        assert r.d_shares == 0
        assert r.shares == last_valid.shares
        assert abs(r.market_value - last_valid.shares * last_valid.price) < 1e-9
    assert res.shares == last_valid.shares
    assert abs(res.bh_return - (last_valid.price / res.rows[0].price - 1)) < 1e-12


def test_l05_test_backtest_runner_covers_all_local_tests():
    """L-05：独立 runner 白名单必须覆盖本文件全部顶层 test_*（含 T+1 用例）。"""
    import stats.test_backtest as tb_test
    local = {name for name, obj in vars(tb_test).items()
             if name.startswith("test_") and callable(obj)
             and getattr(obj, "__module__", "") == tb_test.__name__}
    assert local <= set(tb_test._TEST_NAMES), (
        "独立 runner 漏测：", sorted(local - set(tb_test._TEST_NAMES)))
    assert "test_entry_and_exit_execute_at_next_day_close" in tb_test._TEST_NAMES


def run_all(verbose: bool = True) -> tuple[int, list]:
    """与 stats.test_backtest.run_all 同一形态，便于独立运行本文件。"""
    passed, failed = 0, []
    names = [n for n, o in globals().items()
             if n.startswith("test_") and callable(o)
             and getattr(o, "__module__", "") == __name__]
    for name in sorted(names):
        fn = globals()[name]
        try:
            fn()
            passed += 1
            if verbose:
                print(f"  ✓ {name}")
        except Exception as e:  # noqa: BLE001
            failed.append((name, f"{type(e).__name__}: {e}"))
            if verbose:
                print(f"  ✗ {name}  {type(e).__name__}: {e}")
    if verbose:
        print(f"\n通过 {passed} / 失败 {len(failed)}")
    return passed, failed


def test_v403_verified_missing_quarter_qoq_marker_and_point_in_time_equity():
    """单指数报告同规则：相邻季正常无标记；核实缺季→跨报告期比较+统一标记。"""
    from contracts import FinPoint
    from fs_gaps import GAP_MARKER
    pts = [
        FinPoint(period=dt.date(2025, 12, 31), visible_from=dt.date(2026, 4, 25),
                 np_ttm=100.0, equity=200.0, revenue_ttm=300.0, report_type="annual_report"),
        FinPoint(period=dt.date(2026, 6, 30), visible_from=dt.date(2026, 8, 25),
                 np_ttm=120.0, equity=220.0, revenue_ttm=330.0, report_type="interim_report"),
    ]
    q = F.build(pts, verified_missing={dt.date(2026, 3, 31)})
    last = q[-1]
    assert last.qoq_status == "verified_missing_quarter"
    assert last.qoq_marker == GAP_MARKER
    assert last.span_quarters == 2 and last.prev_period == dt.date(2025, 12, 31)
    assert last.gap_quarters == [dt.date(2026, 3, 31)]
    assert abs(last.qoq["np_ttm"] - 20.0) < 1e-9
    assert abs(last.qoq["equity"] - 10.0) < 1e-9
    assert abs(last.qoq["revenue_ttm"] - 10.0) < 1e-9
    s = {x.field: x for x in F.summarize(q)}["equity"]
    assert abs(s.latest_qoq - 10.0) < 1e-9
    assert s.latest_qoq_marker == GAP_MARKER
    assert GAP_MARKER in s.note
    assert "归母" not in getattr(s, "label", "") or s.label == "净资产"
    assert F.qoq_distribution(q, "np_ttm")["正基数"]["count"] == 1


def test_v403_unverified_missing_quarter_report_qoq_is_na_not_marked():
    from contracts import FinPoint
    pts = [
        FinPoint(period=dt.date(2025, 12, 31), visible_from=dt.date(2026, 4, 25),
                 np_ttm=100.0, equity=200.0, revenue_ttm=300.0),
        FinPoint(period=dt.date(2026, 6, 30), visible_from=dt.date(2026, 8, 25),
                 np_ttm=120.0, equity=220.0, revenue_ttm=330.0),
    ]
    q = F.build(pts)  # 未核查：不得跨缺口算、不得标“未披露”
    last = q[-1]
    assert last.qoq_status == "missing_quarter_unverified"
    assert last.qoq_marker == ""
    assert all(last.qoq[f] is None for f, _ in F.FIN_FIELDS)
    s = F.summarize(q)[0]
    assert s.latest_qoq is None and s.latest_qoq_marker == ""
    assert "缺季度待理杏仁定向核查" in s.note

    # 正常相邻季度：无标记正常算（净资产的环比不叫TTM）
    adj = [
        FinPoint(period=dt.date(2026, 3, 31), visible_from=dt.date(2026, 4, 25),
                 np_ttm=100.0, equity=200.0, revenue_ttm=300.0),
        FinPoint(period=dt.date(2026, 6, 30), visible_from=dt.date(2026, 8, 25),
                 np_ttm=120.0, equity=220.0, revenue_ttm=330.0),
    ]
    q2 = F.build(adj)
    last2 = q2[-1]
    assert last2.qoq_status == "normal_qoq" and last2.qoq_marker == ""
    assert abs(last2.qoq["np_ttm"] - 20.0) < 1e-9
    assert abs(last2.qoq["equity"] - 10.0) < 1e-9
    assert F.summarize(q2)[1].latest_qoq_marker == ""


def test_v411_anomaly_periods_excluded_from_values_and_percentiles():
    from contracts import FinPoint
    pts = [
        FinPoint(period=dt.date(2025, 12, 31), visible_from=dt.date(2026, 4, 25),
                 np_ttm=100.0, equity=100.0, revenue_ttm=100.0),
        FinPoint(period=dt.date(2026, 3, 31), visible_from=dt.date(2026, 4, 30),
                 np_ttm=20.0, equity=20.0, revenue_ttm=20.0),
        FinPoint(period=dt.date(2026, 6, 30), visible_from=dt.date(2026, 8, 25),
                 np_ttm=30.0, equity=30.0, revenue_ttm=30.0),
    ]
    q = F.build(pts, anomaly_periods={dt.date(2026, 3, 31), dt.date(2026, 6, 30)})
    flagged = [p for p in q if p.period >= dt.date(2026, 3, 31) and not p.placeholder]
    assert flagged and all(all(v is None for v in p.values.values()) for p in flagged)
    assert all(p.qoq_status == "data_quality_anomaly" for p in flagged)
    assert F.pct_distribution(q, "np_ttm")["n"] == 0
    s = next(x for x in F.summarize(q) if x.field == "np_ttm")
    assert s.latest == 100.0 and s.last_period == dt.date(2025, 12, 31)
    assert "数据异常待核" in s.note and "实际最新报告期 2026-06-30" in s.note


def test_report_period_table_renders_gap_and_anomaly_metadata():
    from types import SimpleNamespace
    import report
    from contracts import FinPoint
    pts = [
        FinPoint(period=dt.date(2025, 12, 31), visible_from=dt.date(2026, 4, 25),
                 np_ttm=100.0, equity=100.0, revenue_ttm=100.0),
        FinPoint(period=dt.date(2026, 6, 30), visible_from=dt.date(2026, 8, 25),
                 np_ttm=120.0, equity=120.0, revenue_ttm=120.0),
        FinPoint(period=dt.date(2026, 9, 30), visible_from=dt.date(2026, 10, 30),
                 np_ttm=20.0, equity=20.0, revenue_ttm=20.0),
    ]
    import fs_gaps
    anomalies = fs_gaps.detect_financial_anomalies(pts)
    q = F.build(pts, verified_missing={dt.date(2026, 3, 31)},
                anomaly_periods=set(anomalies))
    d = SimpleNamespace(fin_points=q, fin_summary=F.summarize(q),
                        fin_qoq={f[0]: F.qoq_distribution(q, f[0]) for f in F.FIN_FIELDS},
                        fin_warn="")
    html = report.render_fundamentals(d)
    assert "逐期财务与环比核验" in html
    assert "2026-06-30" in html and "2026-03-31" in html
    assert "跨报告期（非QoQ）" in html
    assert "数据异常待核/口径断点" in html


if __name__ == "__main__":
    p, f = run_all()
    sys.exit(0 if not f else 1)
