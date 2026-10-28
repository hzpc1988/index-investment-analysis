# -*- coding: utf-8 -*-
"""number_contract / number_audit 回归测试。"""
from __future__ import annotations

import datetime as dt

import pytest


def test_registry_unique_and_units():
    import number_contract as nc
    keys = [s.key for s in nc.SPECS]
    assert len(keys) == len(set(keys))
    assert {"%", "倍", "元", "亿元", "笔", "%"}.issubset({s.unit for s in nc.SPECS})
    for s in nc.SPECS:
        assert s.formula and s.source and s.window and s.basis, s
        assert "{" in s.display and "}" in s.display


def test_format_number_has_unit_and_range():
    import number_contract as nc
    assert nc.format_number("f2.current.pct", 1.9332) == "1.93%"
    assert nc.format_number("f2.etf.size", 6.94) == "6.94 亿"
    assert nc.format_number("f1.bt.invested", 2304645.05) == "2304645.05"
    with pytest.raises(ValueError):
        nc.format_number("f2.current.pct", 101)
    with pytest.raises(KeyError):
        nc.format_number("not.registered", 1)


def test_xirr_known_flow():
    import number_audit as na
    d0 = dt.date(2020, 1, 1)
    d1 = dt.date(2021, 1, 1)  # 366 days (leap)
    got = na.xirr([(d0, -100.0), (d1, 110.0)])
    assert got is not None
    assert abs(got - 0.10) < 0.002


def test_xirr_sign_validation():
    import number_audit as na
    d0 = dt.date(2020, 1, 1)
    assert na.xirr([(d0, -100.0)]) is None
    d1 = dt.date(2021, 1, 1)
    assert na.xirr([(d0, -100.0), (d1, 110.0)]) is not None


def test_zone_sum_check_contract():
    """五分区占比必须合计 100%（number_audit 的容差判据）。"""
    import number_audit as na
    assert all(abs(sum(x) - 100) <= na.TOL_PCT
               for x in ((32.15, 21.12, 29.53, 9.91, 7.29),
                         (39.31, 18.30, 25.82, 8.67, 7.90)))
