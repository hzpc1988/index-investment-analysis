# -*- coding: utf-8 -*-
"""v428/v446：单文件报告封存、独立审计签发与 ETF 精确门槛回归。"""
from __future__ import annotations

import json

import report_delivery
import report_seal
import report_verify
import screen
from stats import delivery_fixture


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
    # 新同规模规则：同规模未知候选可能在费率/折溢价/成交额上胜出，仍属威胁。
    assert r2["status"] == "pass" and r2["size_max_proven"] is False
    assert "999999" in str(r2.get("unknown_candidates") or [])


def test_v446_auditor_issues_and_tamper_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("IIA_ANCHOR_LEDGER", str(tmp_path / "ledger.jsonl"))
    fx = delivery_fixture.build_repo(tmp_path / "repo")
    root, out = fx["root"], fx["out"]
    assert fx["audit"]["passed"] is True and fx["audit"]["seal_issued"] is True
    seal = json.loads((out / "seal.json").read_text(encoding="utf-8"))
    assert seal["schema"] == "iia-report-seal/3"
    assert seal["issuer"]["audit_version"].startswith("report_audit/")
    detail = report_verify.verify_detail(root, out)
    assert detail["ok"] is True and detail["integrity_ok"] is True
    assert detail["delivery_state"] == "sealed_unanchored"  # 本机账本不算外部可信锚
    assert detail["anchor_state"] == "unanchored"
    # 篡改最终报告后完整 verify 失败
    report_seal.C.set_readonly(fx["html"], False)
    fx["html"].write_text(fx["html"].read_text(encoding="utf-8") + " ", encoding="utf-8")
    ok2, errors2 = report_seal.verify_seal(root, out)
    assert not ok2 and any("最终报告" in e for e in errors2)


def test_v446_verify_replays_core_checks(tmp_path, monkeypatch):
    monkeypatch.setenv("IIA_ANCHOR_LEDGER", str(tmp_path / "ledger.jsonl"))
    fx = delivery_fixture.build_repo(tmp_path / "repo")
    root, out = fx["root"], fx["out"]
    # 篡改 CSV 后独立重放必须失败
    csvp = root / "reports_screen" / delivery_fixture.DAY / "selected.csv"
    report_delivery.C.set_readonly(csvp, False)
    csvp.write_text("区域,指数/ETF/规模\n", encoding="utf-8-sig")
    detail = report_verify.verify_detail(root, out)
    assert detail["integrity_ok"] is False
    assert any("hash" in e or "重放" in e or "audit_report" in e for e in detail["errors"])
