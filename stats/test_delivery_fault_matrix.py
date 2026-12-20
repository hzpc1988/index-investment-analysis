# -*- coding: utf-8 -*-
"""v451：对强制审计项逐项正/负故障注入（含 TOCTOU 与审计失败不签发）。"""
from __future__ import annotations

import json

import report_audit
import report_contract as C
import report_delivery
import report_verify
from stats import delivery_fixture as FX


def test_v451_fault_matrix_all_cases(tmp_path):
    import report_fault_matrix
    cases = report_fault_matrix.run_matrix(tmp_path)
    failed = [c for c in cases if not c["ok"]]
    assert not failed, failed
    assert len(cases) >= 19


def test_v451_toctou_during_audit_refuses_seal(tmp_path, monkeypatch):
    fx = FX.build_repo(tmp_path / "repo", issue=False)
    root, out = fx["root"], fx["out"]
    report_delivery.build_manifest(root, out, day=FX.DAY)
    # 审计过程中（claims 对账钩子）修改最终报告：签发前稳定性复核必须拒绝。
    import claims as _claims
    real = _claims.reconcile_html_claims

    def tampering(html, claims_obj, required=None):
        C.set_readonly(fx["html"], False)
        fx["html"].write_text(fx["html"].read_text(encoding="utf-8") + "x", encoding="utf-8")
        return real(html, claims_obj, required)

    monkeypatch.setattr(_claims, "reconcile_html_claims", tampering)
    rep = report_audit.audit(root, out)
    assert rep["passed"] is False and rep["seal_issued"] is False
    ids = {c["id"] for c in rep["checks"] if not c["ok"]}
    assert "freeze.stable_final" in ids
    assert not (out / "seal.json").exists()
    assert (out / "audit_failure.json").is_file()


def test_v451_post_seal_write_breaks_verify(tmp_path):
    fx = FX.build_repo(tmp_path / "repo")
    root, out = fx["root"], fx["out"]
    assert report_verify.verify_detail(root, out)["ok"] is True
    C.set_readonly(fx["html"], False)
    fx["html"].write_text(fx["html"].read_text(encoding="utf-8") + "post", encoding="utf-8")
    d = report_verify.verify_detail(root, out)
    assert d["ok"] is False and d["integrity_ok"] is False
