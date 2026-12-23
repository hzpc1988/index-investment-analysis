# -*- coding: utf-8 -*-
"""v480 后续定向修复：365 日年化、最大余数配平、财务最早原版、ETF 资格语义。"""
from __future__ import annotations

import datetime as dt
import random
import pytest


def _fin(period, visible, *, np_ttm=None, equity=None, revenue_ttm=None):
    from contracts import FinPoint

    return FinPoint(
        period=period, visible_from=visible, np_ttm=np_ttm,
        equity=equity, revenue_ttm=revenue_ttm,
    )


def test_annualized_return_unifies_365_days_across_report_and_oracles():
    import audit_oracle
    import report_backtest
    from stats import backtest

    start = dt.date(2020, 1, 1)
    for days, cumulative in ((365, 0.1), (366, 0.1), (730, 0.21),
                             (731, 0.21), (1460, 0.4641)):
        expected = (1.0 + cumulative) ** (365.0 / days) - 1.0
        report = report_backtest.annualized_return(cumulative, days)
        oracle = audit_oracle.annualized_return(cumulative, days)
        assert report == pytest.approx(expected, abs=1e-15)
        assert oracle == pytest.approx(expected, abs=1e-15)
        # XIRR 与买入持有年化同为 365 日折算；闰年不再出现两种年化尺度。
        xirr = backtest._xirr([
            (start, -1.0),
            (start + dt.timedelta(days=days), 1.0 + cumulative),
        ])
        # _xirr 的二分停止条件为 |NPV|<1e-9，数值容差取 1e-8。
        assert xirr == pytest.approx(expected, abs=1e-8)


def test_number_contract_annualization_formula_is_365_days():
    import number_contract

    spec = number_contract.BY_KEY["f1.bt.bh_same_start_ann"]
    assert spec.formula == "(1+bh)^(365/days)-1"
    assert "365.25" not in spec.formula


def _bps(parts):
    return [int(x.rstrip("%").replace(".", "")) for x in parts]


def test_distribution_pct_row_boundary_fixed_tie_order_and_no_negative():
    import distribution

    # 1/6、1/6、4/6 的小数余数严格并列：剩余 2 个基点须按固定分区顺序
    # 分给“中、次高”，不能因后区计数更大而先给“高估”，也不能减成 -0.01%。
    assert distribution._pct_row([0, 0, 1, 1, 4]) == [
        "0.00%", "0.00%", "16.67%", "16.67%", "66.66%",
    ]
    # 等价的原始占比输入（k_i/N）同样适用固定并列顺序。
    ratios = [0.0, 0.0, 1 / 6, 1 / 6, 4 / 6]
    assert distribution._pct_row(ratios) == [
        "0.00%", "0.00%", "16.67%", "16.67%", "66.66%",
    ]
    assert distribution._pct_row([0, 0, 1, 1, 4]).count("0.00%") == 2

    rows = distribution.build_rows({dt.date(2026, 12, 18): [0, 0, 1, 1, 4]})
    # 原始只数与原始占比不被显示配平回写。
    assert [rows[0][z] for z in distribution.ZONES] == ratios
    assert rows[0]["计入指数数"] == 6
    formatted = distribution._fmt_row(rows[0])
    assert [formatted[f"{z}占比"] for z in distribution.ZONES] == [
        "0.00%", "0.00%", "16.67%", "16.67%", "66.66%",
    ]


def test_distribution_pct_row_all_boundaries_exact_sum_and_nonnegative():
    import distribution

    rng = random.Random(20261222)
    cases = [
        [1, 0, 0, 0, 0], [0, 1, 0, 0, 0], [0, 0, 0, 0, 1],
        [1, 1, 1, 1, 1], [0, 0, 0, 1, 1], [0, 1, 0, 1, 0],
        [1, 1, 1, 1, 2], [1, 2, 3, 4, 5], [500, 0, 0, 0, 0],
    ]
    for _ in range(500):
        n = rng.randint(1, 1000)
        cuts = sorted(rng.randint(0, n) for _ in range(4))
        edges = [0, *cuts, n]
        cases.append([edges[i + 1] - edges[i] for i in range(5)])

    for counts in cases:
        total = sum(counts)
        parts = distribution._pct_row(counts)
        bps = _bps(parts)
        assert all(x >= 0 for x in bps), (counts, parts)
        assert sum(bps) == 10000, (counts, parts)
        assert len(parts) == 5 and all(p.endswith("%") for p in parts)

        # 独立复算：先按 k_i/N×10000 向下取整，再按余数降序、同余数固定区序 +1。
        floors = [(k * 10000) // total for k in counts]
        remainders = [k * 10000 % total for k in counts]
        left = 10000 - sum(floors)
        order = sorted(range(5), key=lambda i: (-remainders[i], i))
        for i in order[:left]:
            floors[i] += 1
        assert bps == floors, (counts, bps, floors)

    with pytest.raises(ValueError):
        distribution._pct_row([0, 0, 0, 0, 0])
    with pytest.raises(ValueError):
        distribution._pct_row([-1, 1, 0, 0, 0])


def test_finance_lookup_and_all_paths_use_earliest_original_version():
    import contracts
    import screen
    from stats import fundamentals

    q1 = dt.date(2026, 3, 31)
    q2 = dt.date(2026, 6, 30)
    recs = [
        _fin(q1, dt.date(2026, 4, 25), np_ttm=100.0, equity=1000.0, revenue_ttm=200.0),
        _fin(q2, dt.date(2026, 8, 20), np_ttm=120.0, equity=None, revenue_ttm=240.0),
        # 后来重述：同一报告期，值全部夸大，绝不可覆盖初版。
        _fin(q2, dt.date(2026, 9, 1), np_ttm=999.0, equity=9999.0, revenue_ttm=999.0),
        _fin(q1, dt.date(2026, 9, 2), np_ttm=888.0, equity=8888.0, revenue_ttm=888.0),
    ]

    np_lookup = screen._fund_lookup(recs, "np_ttm")
    eq_lookup = screen._fund_lookup(recs, "equity")
    assert np_lookup(dt.date(2026, 4, 24)) is None
    assert np_lookup(dt.date(2026, 4, 25)) == 100.0
    assert np_lookup(dt.date(2026, 9, 15)) == 120.0
    # 二季度初版 equity 缺失：不能用后来重述补值；沿用此前可见原版 Q1 的 1000。
    assert eq_lookup(dt.date(2026, 9, 15)) == 1000.0

    # 单指数 run 使用的季度序列、C5 与归因 lookup 必须同为最早原版。
    pts = fundamentals.quarterly_series(recs)
    assert pts[-1].period == q2 and pts[-1].visible_from == dt.date(2026, 8, 20)
    assert pts[-1].values["np_ttm"] == 120.0
    assert pts[-1].values["revenue_ttm"] == 240.0
    assert contracts.visible_as_of(recs, dt.date(2026, 9, 15)).visible_from == dt.date(2026, 8, 20)
    assert contracts.visible_as_of(recs, dt.date(2026, 9, 15)).np_ttm == 120.0

    c5 = screen.c5_financial_growth(recs, ["PE"], as_of=dt.date(2026, 9, 15))
    assert c5["passed"] is True and c5["status"] == "pass"
    assert "+20.00%" in c5["detail"]
    assert c5["metric_pairs"]["PE"] == {"prev": 100.0, "current": 120.0}


def test_listed_etf_filter_has_no_added_product_style_or_equity_gate():
    import screen

    # 当前业务只要求场内 ETF 名称/交易所，不按“被动/股票型”等产品标签过滤。
    assert screen._is_listed_etf({"exchange": "sh", "name": "某交易型开放式指数基金"})
    assert screen._is_listed_etf({"exchange": "sz", "name": "某股票型ETF"})
    assert screen._is_listed_etf({"exchange": "sh", "name": "某债券ETF"})
    assert not screen._is_listed_etf({"exchange": "sh", "name": "某ETF联接基金"})
    assert not screen._is_listed_etf({"exchange": "sz", "name": "某指数基金（LOF）"})
    assert not screen._is_listed_etf({"exchange": "jj", "name": "某ETF"})
