# -*- coding: utf-8 -*-
"""PC估值排序：非负在前、负值在后；负值按更高估值。"""
from __future__ import annotations

import pytest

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


def test_zero_is_invalid_not_lowest_for_valuation_layer():
    """PE/PB/PS 倍数 0 无定义：不排最低、不占有效观测。"""
    with pytest.raises(ValueError):
        percentile.valuation_key(0.0)
    with pytest.raises(ValueError):
        percentile.valuation_avg_rank([1.0, 0.0, 2.0], 2)
    with pytest.raises(ValueError):
        percentile.expanding_percentiles([1.0] * 99 + [0.0])
    # missing-aware 正式路径：0 跳过，不排最低、不计入有效观测。
    vals = [1.0] * 99 + [0.0, 0.5]
    out = percentile.expanding_percentiles_missing(vals)
    assert out[98] is None
    assert out[99] is None                       # 第 100 行是 0：无效，不出分位
    # 第 101 行有效观测只有 100 个 1.0 与 0.5（不含 0）；0.5 是最小值 → 0.0。
    assert out[100] == 0.0
    # 负值仍保留并按更高估值处理：-5 排在非负的 1 之后，不是最小。
    neg = percentile.expanding_percentiles_missing([-5.0] + [1.0] * 99)
    assert neg[99] == pytest.approx((50.0 - 1.0) / 99.0)
    # 中位数跳过 0；负值保留。
    assert percentile.valuation_median([5.0, 0.0, 10.0]) == 5.0
    assert percentile.valuation_median([0.0, -5.0, 10.0]) == 10.0
    assert percentile.valuation_median([0.0, 0.0]) is None


def test_warmup_by_100th_row_and_two_valid_observations():
    """暖机按序列第 100 行（缺失占位），满行后至少 2 个有效观测才出分位。"""
    # 前 99 行只有 1 个有效观测，第 100 行补到 2 个 → 第 100 行出分位。
    one_before = [5.0] + [None] * 98 + [10.0]
    out = percentile.expanding_percentiles_missing(one_before)
    assert all(v is None for v in out[:99])
    assert out[99] == 1.0
    # 第 100 行只有 1 个有效观测 → 不出；第 101 行第 2 个有效观测到来 → 出。
    late = [5.0] + [None] * 99 + [10.0]
    out2 = percentile.expanding_percentiles_missing(late)
    assert out2[99] is None
    assert out2[100] == 1.0
    # 极端只有 2 个有效点：第 100 行给出 0%/100% 端点。
    two = [None] * 98 + [1.0, 2.0]
    out3 = percentile.expanding_percentiles_missing(two)
    assert out3[98] is None and out3[99] == 1.0
    two_low = [None] * 98 + [2.0, 1.0]
    assert percentile.expanding_percentiles_missing(two_low)[99] == 0.0
    # 只有 1 个有效观测时，即便已过第 100 行也不出分位。
    only_one = [None] * 98 + [1.0, None, None]
    out4 = percentile.expanding_percentiles_missing(only_one)
    assert out4 == [None] * 101
