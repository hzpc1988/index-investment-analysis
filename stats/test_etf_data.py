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
                 "premium_pct": None, "size_yi": 3, "fee_complete": True}) == "L3.5"
    assert tier({"trade_date": "2026-12-07", "volume": 1, "amount": 1,
                 "premium_pct": 1, "size_yi": 3, "fee_complete": True}) == "L4"
