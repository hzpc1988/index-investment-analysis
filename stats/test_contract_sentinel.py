# -*- coding: utf-8 -*-
"""契约：PE/PB/PS=0 为缺失，负值保留。"""
from __future__ import annotations

import contracts


def test_valuation_zero_missing_negative_kept():
    rows = [{"date": "2026-12-03", "pe_ttm.mcw": 0, "pb.mcw": -1,
             "ps_ttm.mcw": 5}]
    pt = contracts.normalize_daily(rows, code="T")[0]
    assert pt.pe is None
    assert pt.pb == -1.0
    assert pt.ps == 5.0
