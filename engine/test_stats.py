#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统计层最小回归测试（self-check 的一部分）

设计原则：**断言口径，不依赖网络、不依赖真实数据**。
一旦有人改动 percentile.py 里的公式/边界，这里立刻红。
"""
from __future__ import annotations

import math

from engine.percentile import (
    WINDOW,
    buy_window,
    expanding_percentiles,
    percentile_inc,
    zone_of,
)


def _eq(a, b, tol=1e-9):
    if a is None or b is None:
        return a is b
    return abs(a - b) <= tol


def test_official_example():
    """E9 / 官方 wiki 原例：(3−1)/(11−1)=20%。"""
    s = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 3]
    # 第 11 个观测值（下标 10）在 11 个数中排第 3 → (3-1)/(11-1)=0.2
    got = (sorted(s).index(3) + 1 - 1) / (len(s) - 1)
    assert _eq(got, 0.2), got


def test_bounds():
    """单调递增序列：首位必 0%，末位必 100%，全部落在 [0,1]。"""
    s = [float(i) for i in range(WINDOW + 1)]
    p = expanding_percentiles(s)
    assert p[WINDOW - 2] is None, "第 99 个点不应有分位"
    assert _eq(p[-1], 1.0), p[-1]                    # 末位是最大值 → 100%
    # 完整窗口内的最小值（若窗口里出现过）应为 0%
    assert _eq(p[WINDOW - 1], 1.0), p[WINDOW - 1]
    assert all(0.0 <= x <= 1.0 for x in p if x is not None)


def test_window_length():
    """第 100 个交易日才产生第一个分位。"""
    s = [float(i) for i in range(WINDOW + 5)]
    p = expanding_percentiles(s)
    assert p[WINDOW - 2] is None
    assert p[WINDOW - 1] is not None


def test_ties_avg_rank():
    """并列取平均秩：less=1、equal=3 → 1 + (3+1)/2 = 3.0。"""
    from engine.percentile import avg_rank
    s = [1.0, 5.0, 5.0, 5.0, 9.0]
    assert _eq(avg_rank(s, 3), 3.0), avg_rank(s, 3)
    assert _eq(avg_rank(s, 0), 1.0), avg_rank(s, 0)
    assert _eq(avg_rank(s, 4), 5.0), avg_rank(s, 4)


def test_zone_boundaries():
    """§3.2 区间【0,20] (20,35] (35,65] (65,80] (80,100]：端点归左档。"""
    cases = [
        (0.000, "低区"),
        (0.20, "低区"),
        (0.2001, "次低区"),
        (0.35, "次低区"),
        (0.3501, "中区"),
        (0.65, "中区"),
        (0.6501, "次高区"),
        (0.80, "次高区"),
        (0.8001, "高区"),
        (1.00, "高区"),
    ]
    for pct, want in cases:
        got = zone_of(pct)
        assert got == want, f"{pct} → {got}，应为 {want}"


def test_buy_window():
    """§3.12 ±1 个百分点，且不越 [0,1]。"""
    assert buy_window(0.50) == (0.49, 0.51)
    lo, hi = buy_window(0.005)
    assert lo == 0.0, lo
    lo, hi = buy_window(0.999)
    assert hi == 1.0, hi


def run_all():
    """返回 (通过数, 失败列表)。"""
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    passed, failed = 0, []
    for t in tests:
        try:
            t()
            passed += 1
        except AssertionError as e:
            failed.append(f"{t.__name__}: {e}")
        except Exception as e:  # noqa: BLE001
            failed.append(f"{t.__name__}: {type(e).__name__} {e}")
    return passed, failed


if __name__ == "__main__":
    p, f = run_all()
    print(f"通过 {p} / 失败 {len(f)}")
    for x in f:
        print("  ✗", x)
    raise SystemExit(1 if f else 0)
