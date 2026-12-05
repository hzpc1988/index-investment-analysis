# -*- coding: utf-8 -*-
"""目标日与增量筛选。"""
from __future__ import annotations

import datetime as dt
import types

import snapshot


def test_target_stops_at_cache_when_probe_has_no_new():
    assert snapshot._target_for("cn", [dt.date(2026, 12, 4)], [], dt.date(2026, 12, 5)) == dt.date(2026, 12, 4)


def test_target_moves_when_probe_has_new():
    assert snapshot._target_for("cn", [dt.date(2026, 12, 4)], [dt.date(2026, 12, 5)], dt.date(2026, 12, 5)) == dt.date(2026, 12, 5)


def test_stale_skip(monkeypatch):
    items = [types.SimpleNamespace(area="cn", code="A"), types.SimpleNamespace(area="cn", code="B")]
    monkeypatch.setattr(snapshot, "last_data_date", lambda a, c: dt.date(2026, 12, 4) if c == "A" else None)
    stale, skipped = snapshot._stale_items(items, {"cn": dt.date(2026, 12, 4)})
    assert [x.code for x in stale] == ["B"]
    assert skipped == 1
