# -*- coding: utf-8 -*-
"""§1.1 v313 估值序：非负在前、负值在后；负值按更高估值。"""
from __future__ import annotations

from stats import percentile


def test_valuation_key_order():
    vals = [5.0, 10.0, -20.0, -5.0]
    assert sorted(vals, key=percentile.valuation_key) == [5.0, 10.0, -20.0, -5.0]


def test_avg_rank_negative_after_positive():
    s = [5.0, 10.0, -20.0, -5.0]
    assert percentile.valuation_avg_rank(s, 2) == 3.0
    assert percentile.valuation_avg_rank(s, 3) == 4.0


def test_expanding_negative_high_end():
    vals = [float(i) for i in range(1, 101)] + [-20.0, -5.0]
    pcts = percentile.expanding_percentiles_missing(vals)
    assert pcts[98] is None
    assert pcts[99] is not None
    assert pcts[-1] >= pcts[-2] > 0.99
    assert pcts[-1] > 0.99


def test_valuation_median_even_lower():
    assert percentile.valuation_median([5.0, 10.0, -20.0, -5.0]) == 10.0
    assert percentile.valuation_median([-5.0, -20.0]) == -20.0


def test_all_negative_high_end():
    vals = [-20.0, -10.0, -5.0]
    assert sorted(vals, key=percentile.valuation_key) == [-20.0, -10.0, -5.0]
    assert percentile.valuation_avg_rank(vals, 2) == 3.0


def test_missing_warmup_by_day_not_valid_count():
    vals = [None] * 95 + [1.0, 2.0, 3.0, 4.0, 5.0]
    pcts = percentile.expanding_percentiles_missing(vals)
    assert pcts[98] is None       # 第 99 个交易日，仍未暖机
    assert pcts[99] is not None   # 第 100 个交易日，允许有效观测不足 100
