# -*- coding: utf-8 -*-
"""目标日与增量筛选。"""
from __future__ import annotations

import datetime as dt
import types

import snapshot


def test_target_keeps_candidate_when_probe_has_no_candidate_confirmation():
    # H4：成功但未确认候选日（或空探测）不得把候选日降回旧缓存；保持候选日让旧数据判旧。
    assert snapshot._target_for("cn", [dt.date(2026, 12, 4)], [], dt.date(2026, 12, 5)) == dt.date(2026, 12, 5)
    assert snapshot._target_for(
        "cn", [dt.date(2026, 12, 16)], [dt.date(2026, 12, 16)], dt.date(2026, 12, 17)) == dt.date(2026, 12, 17)
    # M3：全部 probe 失败时仍回退缓存末日（不推 today）。
    assert snapshot._target_for(
        "cn", [dt.date(2026, 12, 15)], [], dt.date(2026, 12, 17), probe_ok=False) == dt.date(2026, 12, 15)


def test_target_moves_when_probe_has_new():
    assert snapshot._target_for("cn", [dt.date(2026, 12, 4)], [dt.date(2026, 12, 5)], dt.date(2026, 12, 5)) == dt.date(2026, 12, 5)


def test_stale_skip(monkeypatch):
    items = [types.SimpleNamespace(area="cn", code="A"), types.SimpleNamespace(area="cn", code="B")]
    monkeypatch.setattr(snapshot, "last_data_date", lambda a, c: dt.date(2026, 12, 4) if c == "A" else None)
    stale, skipped = snapshot._stale_items(items, {"cn": dt.date(2026, 12, 4)})
    assert [x.code for x in stale] == ["B"]
    assert skipped == 1
