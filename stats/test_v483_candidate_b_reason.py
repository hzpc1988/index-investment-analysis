# -*- coding: utf-8 -*-
"""v483：候选 B 的 T-2 回退快照明确为空时，原因不得再写成“未覆盖该指数”。"""
from __future__ import annotations

import datetime as dt

import index_universe
import screen
import valuation_window as vw


def test_t2_fallback_confirmed_empty_reason_is_honest(monkeypatch) -> None:
    info = index_universe.IndexInfo(area="cn", code="899050", name="北证50")
    monkeypatch.setattr(screen, "_cached_end_date_text", lambda area: "2026-12-29")
    monkeypatch.setattr(
        vw, "trading_window",
        lambda area, target, code=None: [dt.date(2026, 12, 29),
                                         dt.date(2026, 12, 28),
                                         dt.date(2026, 12, 25)],
    )
    cb = {
        "available": True, "rows": [], "confirmed_empty": True,
        "fallback": True, "fallback_label": "T-2",
        "snapshot_as_of": "2026-12-25", "checked_snapshots": ["2026-12-25"],
    }
    txt = screen._candidate_unverified_text(info, cb)
    assert "2026-12-25" in txt and "T-2" in txt
    assert "明确为空" in txt and "回退" in txt
    assert "未覆盖该指数" not in txt
    assert "不能用于确认目标日当前无 ETF" in txt


def test_uncovered_snapshot_still_reports_uncovered(monkeypatch) -> None:
    info = index_universe.IndexInfo(area="cn", code="899050", name="北证50")
    monkeypatch.setattr(screen, "_cached_end_date_text", lambda area: "2026-12-29")
    monkeypatch.setattr(
        vw, "trading_window",
        lambda area, target, code=None: [dt.date(2026, 12, 29)],
    )
    cb = {
        "available": True, "rows": [], "confirmed_empty": False,
        "fallback": False, "fallback_label": "",
        "snapshot_as_of": "", "checked_window": ["2026-12-29"],
        "checked_snapshots": ["2026-12-29"],
    }
    txt = screen._candidate_unverified_text(info, cb)
    assert "未覆盖该指数" in txt
    assert "不能确认是否无 ETF" in txt
