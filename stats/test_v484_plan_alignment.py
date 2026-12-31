# -*- coding: utf-8 -*-
"""v484 披露字段回归 + v489 口径规约删除/解耦检查。"""
from __future__ import annotations

import pathlib

import docs_current
import etf_data
import screen
import json

REPO = pathlib.Path(__file__).resolve().parents[1]
DOMAIN = REPO / "指数投资分析口径规约：定义-判定-应用-验证.md"


def test_v489_domain_plan_removed_and_decoupled() -> None:
    assert not DOMAIN.exists()
    assert not hasattr(docs_current, "domain_plan_errors")
    manifest = json.loads((REPO / "manifest.json").read_text(encoding="utf-8"))
    assert "source_of_truth" not in manifest
    assert [d["md"] for d in manifest["docs"]] == [
        "指数投资分析Skill方案.md", "论证过程记录.md"]
    for rel in ("report_contract.py", "report_identity.py"):
        text = (REPO / rel).read_text(encoding="utf-8")
        assert "plan_sha256" not in text and "口径规约" not in text


def test_etf_premium_disclosure_records_proxy_pair_and_sensitivity() -> None:
    out = {"close": 1.05, "nav": 1.0,
           "trade_date": "2026-12-29", "nav_date": "2026-12-28"}
    etf_data._refresh_premium(out, "2026-12-29")
    assert out["premium_basis"] == "official_nav_lagged"
    text = out["premium_disclosure"]
    assert "2026-12-29" in text and "2026-12-28" in text
    assert "代理折溢价" in text and "日期配对敏感" in text
    same = {"close": 1.05, "nav": 1.0,
            "trade_date": "2026-12-29", "nav_date": "2026-12-29"}
    etf_data._refresh_premium(same, "2026-12-29")
    assert same["premium_basis"] == "official_nav_same_day"
    assert same["premium_disclosure"] == ""
    missing = {"close": 1.05, "trade_date": "2026-12-29"}
    etf_data._refresh_premium(missing, "2026-12-29")
    assert missing["premium_disclosure"] == ""
    assert "premium_disclosure" in screen._ETF_DEEP_COPY_KEYS
