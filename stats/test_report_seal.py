# -*- coding: utf-8 -*-
"""v428: 单文件报告封存与 ETF 精确门槛回归。"""
from __future__ import annotations

import json
import pathlib

import report_seal
import screen


def _etf(code, size_yuan, tier="L4", **extra):
    rec = {
        "code": code, "name": code, "tier": tier,
        "size": float(size_yuan) / 1e8 if size_yuan is not None else None,
        "size_yuan": str(size_yuan) if size_yuan is not None else None,
        "size_exact_yi": str(size_yuan / 1e8) if size_yuan is not None else None,
        "data_fresh": True, "fresh_reason": "",
        "trade_date": "2026-12-18", "nav_date": "2026-12-18", "shares_date": "2026-12-18",
    }
    rec.update(extra)
    return rec


def test_v428_etf_threshold_uses_unrounded_decimal():
    # 2.00000004 亿 > 2 亿；不能因旧 float 舍入成 2.0 被拒。
    ok = screen._decide_etf([_etf("510300", 200000004)])
    assert ok["status"] == "pass" and ok["etf"]["code"] == "510300"
    exact = screen._decide_etf([_etf("510300", 200000000)])
    assert exact["status"] == "reject"
    below = screen._decide_etf([_etf("510300", 199999999)])
    assert below["status"] == "reject"


def test_v428_unknown_equal_size_code_tie_is_threat():
    best = _etf("510300", 1_000_000_000)
    unknown_before = _etf("000001", 1_000_000_000, tier="L3.5", data_fresh=False)
    r = screen._decide_etf([best, unknown_before])
    assert r["status"] == "pass" and r["size_max_proven"] is False
    assert "未证实" in r["size_max_label"]
    unknown_after = _etf("999999", 1_000_000_000, tier="L3.5", data_fresh=False)
    r2 = screen._decide_etf([best, unknown_after])
    assert r2["status"] == "pass" and r2["size_max_proven"] is True


def test_v428_seal_roundtrip_and_tamper(tmp_path):
    root = tmp_path / "repo"
    out = root / "reports_atlas" / "20261219"
    out.mkdir(parents=True)
    day_dir = root / "reports_screen" / "20261219"
    day_dir.mkdir(parents=True)
    sub_s = "<html>screen</html>"
    sub_d = "<html>dist</html>"
    html = ("<html><script type='application/json' id='doc-scr'>"
            + json.dumps(sub_s) + "</script><script type='application/json' id='doc-dist'>"
            + json.dumps(sub_d) + "</script></html>")
    (out / "估值分布与选指报告_2026-12-19.html").write_text(html, encoding="utf-8")
    (out / "build_info.json").write_text(json.dumps({"build_id": "bid-test"}), encoding="utf-8")
    (out / "README.txt").write_text("only report\n", encoding="utf-8")
    (root / "VERSION").write_text("v428\n", encoding="utf-8")
    counts = {"total": 1, "selected": 1, "rejected": 0, "unjudged": 0, "data_cutoff": "2026-12-18"}
    (day_dir / "results.json").write_text(json.dumps({"counts": counts, "rows": []}), encoding="utf-8")
    report_seal.build_key_values(root, out, day="20261219", scr_dir=day_dir)
    report_seal.write_seal(root, out)
    ok, errors = report_seal.verify_seal(root, out)
    assert ok, errors
    report = out / "估值分布与选指报告_2026-12-19.html"
    report.write_text(html + " ", encoding="utf-8")
    ok2, errors2 = report_seal.verify_seal(root, out)
    assert not ok2 and any("最终报告" in e for e in errors2)
