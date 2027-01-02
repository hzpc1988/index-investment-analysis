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


def test_missing_warmup_by_valid_count_not_row_position():
    """暖机按累计有效观测：100 行仅少量有效仍不出分位。"""
    vals = [None] * 95 + [1.0, 2.0, 3.0, 4.0, 5.0]
    assert percentile.expanding_percentiles_missing(vals) == [None] * 100
    # 99 个有效观测，即使总行数已超过 100（含 None 与 0 占位）也不出分位。
    vals99 = [None] * 20 + [float(i) for i in range(1, 100)] + [None, 0.0]
    assert percentile.expanding_percentiles_missing(vals99) == [None] * len(vals99)
    # 缺失与 0 不占有效观测：第 100 个有效观测直到末行才到来。
    vals100 = [None] * 30 + [float(i) for i in range(1, 100)] + [None, 0.0, 200.0]
    out = percentile.expanding_percentiles_missing(vals100)
    assert all(v is None for v in out[:-1])
    assert out[-1] == pytest.approx(1.0)  # 100 个有效观测中的最大值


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
    assert out[99] is None                       # 100 行仅 99 个有效观测：0 不计数
    # 末行补上第 100 个有效观测（99 个 1.0 与 0.5，不含 0）；0.5 是最小值 → 0.0。
    assert out[100] == 0.0
    # 负值仍保留并按更高估值处理：-5 排在非负的 1 之后，不是最小。
    neg = percentile.expanding_percentiles_missing([-5.0] + [1.0] * 99)
    assert neg[99] == pytest.approx((50.0 - 1.0) / 99.0)
    # 中位数跳过 0；负值保留。
    assert percentile.valuation_median([5.0, 0.0, 10.0]) == 5.0
    assert percentile.valuation_median([0.0, -5.0, 10.0]) == 10.0
    assert percentile.valuation_median([0.0, 0.0]) is None


def test_dense_valuation_percentile_warmup_and_101st_valid():
    """稠密口径同样要求 100 个有效观测；第 101 个有效观测按 n=101 重算。"""
    series = [float(i) for i in range(1, 101)]
    assert all(percentile.valuation_percentile_inc(series, i) is None
               for i in range(99))
    assert percentile.valuation_percentile_inc(series, 99) == pytest.approx(1.0)
    assert percentile.expanding_percentiles(series)[99] == pytest.approx(1.0)
    # 第 101 个有效观测是最小值：分母改为 100，秩 1 → 0.0。
    series101 = series + [0.5]
    out = percentile.expanding_percentiles(series101)
    assert out[99] == pytest.approx(1.0)
    assert out[100] == pytest.approx(0.0)
    # 第 101 个有效观测居中：50.5 的秩为 51 → (51-1)/100 = 0.5。
    mid = [float(i) for i in range(1, 101)] + [50.5]
    out101 = percentile.expanding_percentiles(mid)
    assert out101[99] == pytest.approx(1.0)
    assert out101[100] == pytest.approx(0.5)


def test_missing_warmup_ties_and_101st_valid_recomputes():
    """缺失路径：100 个有效观测出首分位，并列取平均秩，101 个按 101 重算。"""
    vals = [2.0] * 50 + [1.0] * 50
    out = percentile.expanding_percentiles_missing(vals)
    assert all(v is None for v in out[:99])
    assert out[99] == pytest.approx((25.5 - 1.0) / 99.0)
    out2 = percentile.expanding_percentiles_missing(vals + [1.5])
    assert out2[99] == pytest.approx((25.5 - 1.0) / 99.0)  # 历史点不回改
    # 第 101 个有效观测 1.5：less=50、equal=1 → 秩 51 → (51-1)/100。
    assert out2[100] == pytest.approx(0.5)
    # 后续缺失点仍为 None，此前已出的历史值保持不变。
    out3 = percentile.expanding_percentiles_missing(vals + [1.5, None, 0.0])
    assert out3[:101] == out2
    assert out3[101] is None and out3[102] is None


def test_all_production_and_oracle_implementations_agree_on_new_warmup():
    """所有复制暖机规则的 oracle 路径必须与生产逐点一致。"""
    import audit_oracle as AO
    import audit_oracle_ext as AX
    import audit_oracle_returns as AR
    import distribution_oracle as DO

    cases = [
        [None] * 95 + [1.0, 2.0, 3.0, 4.0, 5.0],
        [None] * 20 + [float(i) for i in range(1, 100)] + [None, 0.0],
        [None] * 30 + [float(i) for i in range(1, 100)] + [None, 0.0, 200.0],
        [1.0] * 99 + [0.0, 0.5],
        [2.0] * 50 + [1.0] * 50,
        [2.0] * 50 + [1.0] * 50 + [1.5, None, 0.0],
        [5.0, 10.0, -20.0, -5.0] * 25 + [3.0],
    ]
    for vals in cases:
        prod = percentile.expanding_percentiles_missing(vals)
        got = {
            "audit_oracle": AO.full_valuation_percentiles_missing(vals),
            "audit_oracle_ext": AX._expanding_percentiles_missing(vals),
            "audit_oracle_returns": AR.expanding_percentiles_missing(vals),
            "distribution_oracle_py": DO.expanding_percentiles_missing(
                vals, backend="python"),
        }
        # numpy 是可选加速后端：只有环境已装 numpy 时才比对，不把测试依赖强加给安装环境。
        if getattr(DO, "_np", None) is not None:
            got["distribution_oracle_np"] = DO.expanding_percentiles_missing(
                vals, backend="numpy")
        for name, seq in got.items():
            assert len(seq) == len(prod), name
            for i, (a, b) in enumerate(zip(seq, prod)):
                if b is None:
                    assert a is None, (name, i, a, b)
                else:
                    assert a == pytest.approx(b, abs=1e-12), (name, i, a, b)
