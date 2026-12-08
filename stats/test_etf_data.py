# -*- coding: utf-8 -*-
"""ETF L0-L4 分层规则。"""
from etf_data import tier


def test_tiers():
    assert tier({}) == "L1"
    assert tier({"trade_date": "2026-12-07", "volume": 1, "amount": 1,
                 "premium_pct": 6, "size_yi": 3, "fee_complete": True}) == "L2"
    assert tier({"trade_date": "2026-12-07", "volume": 1, "amount": 1,
                 "premium_pct": 1, "size_yi": 1, "fee_complete": True}) == "L3"
    assert tier({"trade_date": "2026-12-07", "volume": 1, "amount": 1,
                 "premium_pct": None, "size_yi": 3, "fee_complete": True}) == "L4-unverified"
    assert tier({"trade_date": "2026-12-07", "volume": 1, "amount": 1,
                 "premium_pct": 1, "size_yi": 3, "fee_complete": True}) == "L4"


def test_premium_requires_same_day():
    import etf_data
    # 纯规则：同日才允许折溢价；不同日 tier 不能是 L4
    assert etf_data.tier({"trade_date": "2026-12-07", "volume": 1, "amount": 1,
                          "premium_pct": None, "premium_reason": "nav_not_same_day",
                          "size_yi": 10, "fee_complete": True}) == "L4-unverified"
    assert etf_data.tier({"trade_date": "2026-12-07", "volume": 1, "amount": 1,
                          "premium_pct": -0.2, "premium_reason": "same_day",
                          "size_yi": 10, "fee_complete": True}) == "L4"
