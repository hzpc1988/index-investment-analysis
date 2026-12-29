# -*- coding: utf-8 -*-
"""v482 官方历史开市日历证据接入独立审计的回归。"""
from __future__ import annotations

import copy
import pathlib

import official_calendar_history as och
import report_audit as ra
import report_contract as C

REPO = pathlib.Path(__file__).resolve().parents[1]


def test_official_history_is_in_checker_files() -> None:
    assert "official_calendar_history.py" in C.CHECKER_FILES


def test_audit_helper_accepts_real_evidence_and_exposes_scope() -> None:
    issues, cov = ra.audit_official_calendar_history(REPO)
    assert issues == []
    assert cov["official_verified_ranges"] == {"cn": ["1998-2027"], "hk": ["2016-2027"]}
    assert cov["pending_hsi_repair_years"] == {"cn": [], "hk": list(range(2001, 2016))}
    assert cov["production_unavailable_years"] == {"cn": [], "hk": list(range(1997, 2001))}
    assert cov["totals"]["official_verified_market_years"] == 42
    assert cov["manifest_sha256"] and cov["benchmarks_sha256"]


def test_audit_helper_rejects_missing_required_verified_year(monkeypatch) -> None:
    real = och.verify_evidence()
    fake = copy.deepcopy(real)
    fake["report"]["official_verified_years"]["hk"] = list(range(2016, 2027))
    fake["report"]["official_verified_ranges"]["hk"] = ["2016-2026"]
    monkeypatch.setattr(och, "verify_evidence", lambda **kw: fake)
    issues, _cov = ra.audit_official_calendar_history(REPO)
    assert any("hk: required official-verified years missing: [2027]" in x for x in issues)


def test_audit_helper_rejects_production_difference_or_partial_evidence(monkeypatch) -> None:
    real = och.verify_evidence()
    fake = copy.deepcopy(real)
    fake["report"]["markets"]["cn"]["years"]["2024"]["status"] = "production_differs"
    fake["report"]["markets"]["hk"]["years"]["2014"]["status"] = "evidence_partial"
    monkeypatch.setattr(och, "verify_evidence", lambda **kw: fake)
    issues, _cov = ra.audit_official_calendar_history(REPO)
    assert "cn:2024: production_differs" in issues
    assert "hk:2014: evidence_partial" in issues


def test_audit_helper_rejects_failed_evidence_verification(monkeypatch) -> None:
    monkeypatch.setattr(och, "verify_evidence",
                        lambda **kw: {"ok": False, "errors": ["tampered raw hash"],
                                      "report": None})
    issues, cov = ra.audit_official_calendar_history(REPO)
    assert any("tampered raw hash" in x for x in issues)
    assert cov == {}
