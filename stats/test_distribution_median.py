# -*- coding: utf-8 -*-
"""功能一：中位数口径测试。"""
from __future__ import annotations

import datetime as dt

import distribution


def test_median_value_user_pe_order():
    # 用户序：非负值升序，再负值升序；5 < 10 < -20 < -5
    assert distribution.median_value([5.0, 10.0, -20.0, -5.0]) == 10.0
    assert distribution.median_value([5.0, 7.0, 10.0, -20.0, -5.0]) == 10.0
    # 偶数取中间偏低
    assert distribution.median_value([-5.0, -20.0]) == -20.0


def test_build_rows_median_same_denominator():
    d = dt.date(2026, 12, 3)
    counts = {"PE": {d: [1, 1, 1, 0, 1]}}
    medians = {"PE": {d: [5.0, 10.0, -20.0, -5.0]}}
    rows = distribution.build_rows(counts["PE"], medians["PE"])
    assert rows[0]["计入指数数"] == 4
    # 中位数样本 4 个，取中间偏低：10
    assert rows[0]["中位数"] == 10.0
    data = distribution._chart_data(rows)
    assert data["median"] == [10.0]


def test_median_value_edges():
    assert distribution.median_value([20.0]) == 20.0
    assert distribution.median_value([5.0, 10.0, 20.0]) == 10.0
    assert distribution.median_value([-20.0, -5.0]) == -20.0
    # PE/PB/PS 倍数 0 无定义、按无效缺失跳过，不再作为最低估值进中位。
    assert distribution.median_value([0.0, 5.0]) == 5.0
    assert distribution.median_value([0.0, 0.0]) is None
    assert distribution.median_value([]) is None
