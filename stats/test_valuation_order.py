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
