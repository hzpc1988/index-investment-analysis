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
    assert len(cases) >= 18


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


def test_v452_generation_guard_abort_restores_every_backed_file(tmp_path, monkeypatch):
    """失败的下一代必须恢复旧 seal/报告/全部附件（回归：曾只恢复最后一个文件）。"""
    fx = FX.build_repo(tmp_path / "repo")
    root, out = fx["root"], fx["out"]
    seal_before = (out / "seal.json").read_bytes()
    html_before = fx["html"].read_bytes()
    kv_before = (out / "key_values.json").read_bytes()
    assert report_verify.verify_detail(root, out)["ok"] is True
    guard = report_delivery.begin_build(root, out)
    assert not (out / "seal.json").exists() and (out / ".building").exists()
    C.set_readonly(fx["html"], False)
    fx["html"].write_text("new bad generation", encoding="utf-8")
    C.set_readonly(out / "key_values.json", False)
    (out / "key_values.json").write_text("{}", encoding="utf-8")
    (out / "seal.json").write_text("{}", encoding="utf-8")
    guard.abort()
    assert (out / "seal.json").read_bytes() == seal_before
    assert fx["html"].read_bytes() == html_before
    assert (out / "key_values.json").read_bytes() == kv_before
    assert not (out / ".building").exists()
    d = report_verify.verify_detail(root, out)
    assert d["ok"] is True and d["integrity_ok"] is True, d
