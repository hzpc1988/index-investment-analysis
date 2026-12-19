# -*- coding: utf-8 -*-
"""测试桩：单元测试里的 atlas 子任务多是 mock，不产出真实完整证据包。

真实交付审计在 atlas 生成后由 report_audit.py 强制执行；本桩只避免旧编排测试
因为 mock 缺少 CSV/账本被真实审计误伤。"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _stub_delivery_audit_for_mocked_atlas(monkeypatch):
    import report_audit
    monkeypatch.setattr(report_audit, "audit", lambda *a, **k: {"passed": True, "checks": []})
