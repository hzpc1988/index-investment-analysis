# -*- coding: utf-8 -*-
"""冲突裁决核心规则。"""
from __future__ import annotations

from sync_resolve import choose


def test_compile_gate_wins():
    assert choose(True, False, "1", "99", "remote") == "local"
    assert choose(False, True, "99", "1", "local") == "remote"


def test_higher_version_wins_when_both_compile():
    assert choose(True, True, "10", "9", "remote") == "local"
    assert choose(True, True, "9", "10", "local") == "remote"


def test_task_intent_fallback():
    assert choose(True, True, "10", "10", "local") == "local"
    assert choose(True, True, "10", "10", "remote") == "remote"
