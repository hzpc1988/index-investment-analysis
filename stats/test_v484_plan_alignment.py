# -*- coding: utf-8 -*-
"""v484：规约正式启用的防回退校验与两处披露字段。"""
from __future__ import annotations

import pathlib

import docs_current
import etf_data
import screen

REPO = pathlib.Path(__file__).resolve().parents[1]
DOMAIN = REPO / "指数投资分析口径规约：定义-判定-应用-验证.md"


def test_domain_plan_guard_rejects_pending_and_old_warmup() -> None:
    assert docs_current.domain_plan_errors(DOMAIN.read_text(encoding="utf-8")) == []
    for stale in (
        "**⛔ 待用户正式确认｜此前不作为仓库代码或文字依据**",
        "**唯一依据（待用户正式确认后生效；当前暂停适用）",
        "按自身日频序列的交易日位置计数",
        "第 100 个交易日（含）产生首个分位",
        "满 100 个交易日后",
        "000001 的 A 股交易日为全市场共同轴",
        "实际数据日",
    ):
        assert docs_current.domain_plan_errors(stale), stale
    missing = docs_current.domain_plan_errors("")
    assert any("累计有效观测" in x for x in missing)
    assert any("最新交易日" in x for x in missing)
    assert any("实际日期敏感性" in x for x in missing)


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
