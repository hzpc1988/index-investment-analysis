# -*- coding: utf-8 -*-
"""里程碑1：事实层/出生证/性质测试（10 条）。"""
from __future__ import annotations

import datetime as dt
import math

import pytest


def test_01_zone_boundaries():
    import facts
    assert [facts.zone_index(x) for x in (0, 20, 20.0001, 35, 35.1, 65, 80, 80.1, 100)] == [0, 0, 1, 1, 2, 2, 3, 4, 4]


def test_02_zone_counts_and_gates():
    import facts
    assert facts.zone_counts([5, 25, 50, 70, 90]) == [1, 1, 1, 1, 1]
    assert facts.zone_counts([5, 25, 50], [True, False, True]) == [1, 0, 1, 0, 0]


def test_03_zone_shares_sum_one():
    import facts
    shares = facts.zone_shares([172, 113, 158, 54, 39])
    assert abs(sum(shares) - 1) < 1e-12


def test_04_zone_order_invariance():
    import facts
    # 输入顺序不能改变分区计数
    assert facts.zone_counts([5, 25, 50, 70, 90]) == facts.zone_counts([90, 50, 5, 70, 25])


def test_05_hold_stats_mean_median_and_plr():
    import facts
    s = facts.hold_stats([0.10, -0.05, 0.20, -0.10])
    assert s["win_rate"] == pytest.approx(0.5)
    assert s["plr_mean"] == pytest.approx(2.0)
    assert s["plr_median"] == pytest.approx(2.0)


def test_06_net_ev_formula():
    import facts
    # 50% 胜率，赢 +10%，输 -5%，成本 1% → 0.5*.10 + .5*(-.05) - .01 = .015
    assert facts.net_ev(0.5, 0.10, -0.05, 0.01) == pytest.approx(0.015)
    # 全胜：亏损均值为空，但 p_l=0，EV = 平均盈利 − 成本
    assert facts.net_ev(1.0, 0.10, None, 0.01) == pytest.approx(0.09)
    # 全亏：盈利均值为空，但 p_w=0，EV = 平均亏损 − 成本
    assert facts.net_ev(0.0, None, -0.05, 0.01) == pytest.approx(-0.06)
    # 有零收益样本：p_l 不能用 1−p_w 代替
    assert facts.net_ev(0.5, 0.10, -0.05, 0.01, loss_rate=0.25, zero_rate=0.25) == pytest.approx(0.0275)
    # 与全部样本平均一致
    assert facts.net_ev_from_returns([0.10, 0.10, -0.05, 0.0], 0.01) == pytest.approx(0.0275)


def test_07_xirr_zero_npv():
    import facts
    d0, d1 = dt.date(2020, 1, 1), dt.date(2021, 1, 1)
    r = facts.xirr([(d0, -100), (d1, 110)])
    assert r is not None
    npv = -100 + 110 / (1 + r) ** ((d1 - d0).days / 365)
    assert abs(npv) < 1e-7


def test_08_xirr_rejects_same_sign():
    import facts
    d0 = dt.date(2020, 1, 1)
    assert facts.xirr([(d0, -100)]) is None
    assert facts.xirr([(d0, -100), (d0, 110)]) is None


def test_09_buy_hold():
    import facts
    assert facts.buy_hold(100, 110) == pytest.approx(0.10)
    assert facts.buy_hold(0, 110) is None


def test_10_birth_certificate_maps_core_headers():
    import birth_certificate as bc
    assert bc._fact_for("净期望 均值") == "hold.net_ev"
    assert bc._fact_for("当前PE分位/估值") == "valuation.pe"
    assert bc._fact_for("无匹配列") is None
