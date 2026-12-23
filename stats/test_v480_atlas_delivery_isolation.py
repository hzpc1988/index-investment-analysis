# -*- coding: utf-8 -*-
"""v480：atlas 合并报告正式交付的隔离审计、签发校验与锚失败保护回归。"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

import anchor_manager
import external_anchor as ea
import report_contract as C
import report_delivery
import report_verify
from stats import delivery_fixture as fx


def _ledger(monkeypatch, tmp_path):
    path = tmp_path / "anchor_ledger.jsonl"
    monkeypatch.setenv("IIA_ANCHOR_LEDGER", str(path))
    return path


def _inject_crash_after_audit_report(root):
    """在临时仓库的 report_audit.py 写 passed audit_report 后、写 seal 前崩溃。"""
    p = root / "report_audit.py"
    src = p.read_text(encoding="utf-8")
    needle = "    C.set_readonly(ap, True)\n"
    assert src.count(needle) == 1
    inject = (
        "    if __import__('os').environ.get('REPRO_CRASH_BEFORE_SEAL') == '1':\n"
        "        raise RuntimeError('crash after passed audit_report before seal')\n"
    )
    p.write_text(src.replace(needle, needle + inject, 1), encoding="utf-8")


def _anchor_old_externally(root, out, tmp_path, monkeypatch):
    """用仓外 Ed25519 私钥 fallback 给旧代做合格外部锚，返回 cfg 路径。"""
    if not shutil.which("ssh-keygen"):
        pytest.skip("ssh-keygen 不可用")
    key = tmp_path / "anchor_key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C",
                    ea.DEFAULT_SIGNER, "-f", str(key)],
                   check=True, capture_output=True, timeout=30)
    allowed = tmp_path / "allowed_signers"
    pub = (tmp_path / "anchor_key.pub").read_text(encoding="utf-8").strip()
    allowed.write_text(f"{ea.DEFAULT_SIGNER} {pub}\n", encoding="utf-8")
    monkeypatch.setenv("IIA_ANCHOR_ALLOWED_SIGNERS", str(allowed))
    monkeypatch.setenv("IIA_ANCHOR_SIGNED_LEDGER", str(tmp_path / "signed.jsonl"))
    monkeypatch.setenv("IIA_ANCHOR_OFFLINE_OK", "1")
    cfg_dir = root.parent / ".iia_anchor"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = cfg_dir / "ci_anchor_config.json"
    cfg_path.write_text(json.dumps({
        "provider": "github_actions", "repo": "owner/repo",
        "workflow": "anchor.yml", "ref": "main",
        "fallback_signing_key": str(key),
    }), encoding="utf-8")

    def ci_boom(*a, **k):
        raise ea.ExternalAnchorError("simulated ci failure")

    monkeypatch.setattr(ea, "anchor_via_github", ci_boom)
    res = anchor_manager.anchor_generation(root, out)
    assert res.get("anchored") is True and res.get("delivery_state") == "sealed_anchored", res
    detail = report_verify.verify_detail(root, out)
    assert detail["ok"] is True and detail["delivery_state"] == "sealed_anchored", detail["errors"]
    return cfg_path


def test_v480_legacy_inprocess_env_alone_cannot_bypass_subprocess(tmp_path, monkeypatch):
    _ledger(monkeypatch, tmp_path)
    monkeypatch.setenv("IIA_AUDIT_INPROCESS", "1")
    monkeypatch.delenv(report_delivery.TEST_INPROCESS_ENV, raising=False)
    f = fx.build_repo(tmp_path / "repo", issue=False, anchor=False)
    root, out = f["root"], f["out"]
    import report_audit

    def forbidden(*a, **k):
        raise AssertionError("in-process audit must not run in the production path")

    monkeypatch.setattr(report_audit, "audit", forbidden)
    res = report_delivery.finalize_generation_snapshot(root, out, day=fx.DAY)
    assert res["passed"] is True, [(c.get("id"), c.get("error"))
                                   for c in (res.get("audit") or {}).get("checks", []) if not c.get("ok")]
    assert res["audit"].get("seal_issued") is True
    assert res["anchor"]["ok"] is True and res["anchor"]["anchored"] is False
    assert res["delivery_state"] == "sealed_unanchored"
    assert (out / C.SEAL_NAME).is_file()


def test_v480_passed_audit_without_seal_never_publishes(tmp_path, monkeypatch):
    _ledger(monkeypatch, tmp_path)
    monkeypatch.delenv("IIA_AUDIT_INPROCESS", raising=False)
    monkeypatch.delenv(report_delivery.TEST_INPROCESS_ENV, raising=False)
    f = fx.build_repo(tmp_path / "repo", issue=False, anchor=False)
    root, out = f["root"], f["out"]
    _inject_crash_after_audit_report(root)
    monkeypatch.setenv("REPRO_CRASH_BEFORE_SEAL", "1")
    res = report_delivery.finalize_generation_snapshot(root, out, day=fx.DAY)
    assert res["passed"] is False
    assert res["audit"].get("seal_issued") is False
    failed = {c.get("id") for c in res["audit"].get("checks", []) if not c.get("ok")}
    assert "delivery.issued" in failed
    assert not (out / C.SEAL_NAME).exists()
    assert not (out / "audit_report.json").exists()
    assert report_verify.verify_detail(root, out)["ok"] is False


def test_v480_crash_before_seal_preserves_old_valid_report(tmp_path, monkeypatch):
    _ledger(monkeypatch, tmp_path)
    monkeypatch.setenv("IIA_AUDIT_INPROCESS", "1")
    monkeypatch.setenv(report_delivery.TEST_INPROCESS_ENV, "1")
    f = fx.build_repo(tmp_path / "repo", issue=True, anchor=True)
    root, out = f["root"], f["out"]
    old_seal = (out / C.SEAL_NAME).read_bytes()
    old_html = f["html"].read_bytes()
    audit_file = root / "report_audit.py"
    original = audit_file.read_bytes()
    try:
        _inject_crash_after_audit_report(root)
        # 崩溃注入必须发生在独立子进程中，因此关闭仅测试用的 in-process 开关。
        monkeypatch.delenv("IIA_AUDIT_INPROCESS", raising=False)
        monkeypatch.delenv(report_delivery.TEST_INPROCESS_ENV, raising=False)
        monkeypatch.setenv("REPRO_CRASH_BEFORE_SEAL", "1")
        guard = report_delivery.begin_build(root, out)
        res = report_delivery.finalize_generation_snapshot(root, out, day=fx.DAY, guard=guard)
        assert res["passed"] is False
        assert res["audit"].get("seal_issued") is False
        guard.abort()
    finally:
        C.set_readonly(audit_file, False)
        audit_file.write_bytes(original)
    assert (out / C.SEAL_NAME).read_bytes() == old_seal
    assert f["html"].read_bytes() == old_html
    detail = report_verify.verify_detail(root, out)
    assert detail["ok"] is True and detail["integrity_ok"] is True, detail["errors"]


def test_v480_local_ledger_update_is_honest_unanchored_not_rollback(tmp_path, monkeypatch):
    _ledger(monkeypatch, tmp_path)
    monkeypatch.setenv("IIA_AUDIT_INPROCESS", "1")
    monkeypatch.setenv(report_delivery.TEST_INPROCESS_ENV, "1")
    f = fx.build_repo(tmp_path / "repo", issue=True, anchor=True)
    root, out = f["root"], f["out"]
    old_seal = (out / C.SEAL_NAME).read_bytes()
    guard = report_delivery.begin_build(root, out)
    res = report_delivery.finalize_generation_snapshot(root, out, day=fx.DAY, guard=guard)
    assert res["passed"] is True, [(c.get("id"), c.get("error"))
                                   for c in (res.get("audit") or {}).get("checks", []) if not c.get("ok")]
    assert res.get("rolled_back") is not True
    assert res["anchor"]["ok"] is True and res["anchor"]["anchored"] is False
    assert res["delivery_state"] == "sealed_unanchored"
    guard.commit()
    assert (out / C.SEAL_NAME).read_bytes() != old_seal
    detail = report_verify.verify_detail(root, out)
    assert detail["ok"] is True and detail["delivery_state"] == "sealed_unanchored", detail["errors"]


def test_v480_external_anchor_failure_rolls_back_old_anchored_report(tmp_path, monkeypatch):
    _ledger(monkeypatch, tmp_path)
    monkeypatch.setenv("IIA_AUDIT_INPROCESS", "1")
    monkeypatch.setenv(report_delivery.TEST_INPROCESS_ENV, "1")
    f = fx.build_repo(tmp_path / "repo", issue=True, anchor=False)
    root, out = f["root"], f["out"]
    cfg_path = _anchor_old_externally(root, out, tmp_path, monkeypatch)
    old_seal = (out / C.SEAL_NAME).read_bytes()
    # 新代外部锚不可用（CI 失败且没有 fallback 私钥），不得覆盖旧已锚定代。
    cfg_path.write_text(json.dumps({
        "provider": "github_actions", "repo": "owner/repo",
        "workflow": "anchor.yml", "ref": "main",
    }), encoding="utf-8")
    monkeypatch.delenv("IIA_ANCHOR_SIGNING_KEY_PATH", raising=False)
    guard = report_delivery.begin_build(root, out)
    res = report_delivery.finalize_generation_snapshot(root, out, day=fx.DAY, guard=guard)
    assert res["passed"] is True
    assert res.get("rolled_back") is True
    assert res["delivery_state"] == "rolled_back_old_current"
    assert res["anchor"]["ok"] is False and res["anchor"]["anchored"] is False
    assert res["anchor"]["delivery_state"] == "sealed_unanchored"
    guard.abort()
    assert (out / C.SEAL_NAME).read_bytes() == old_seal
    detail = report_verify.verify_detail(root, out)
    assert detail["ok"] is True and detail["delivery_state"] == "sealed_anchored", detail["errors"]


def test_v480_unanchored_new_generation_cannot_downgrade_old_anchored_current(tmp_path, monkeypatch):
    _ledger(monkeypatch, tmp_path)
    monkeypatch.setenv("IIA_AUDIT_INPROCESS", "1")
    monkeypatch.setenv(report_delivery.TEST_INPROCESS_ENV, "1")
    f = fx.build_repo(tmp_path / "repo", issue=True, anchor=False)
    root, out = f["root"], f["out"]
    cfg_path = _anchor_old_externally(root, out, tmp_path, monkeypatch)
    old_seal = (out / C.SEAL_NAME).read_bytes()
    old_receipt = (out / C.ANCHOR_RECEIPT_NAME).read_bytes()
    # 外部锚配置消失 → 新代只能拿到本机账本的 unanchored；不得覆盖旧已锚定当前代。
    cfg_path.unlink()
    guard = report_delivery.begin_build(root, out)
    res = report_delivery.finalize_generation_snapshot(root, out, day=fx.DAY, guard=guard)
    assert res["passed"] is True
    assert res.get("rolled_back") is True
    assert res.get("anchor_downgrade") is True
    assert res["delivery_state"] == "rolled_back_old_current"
    assert res["anchor"]["ok"] is True and res["anchor"]["anchored"] is False
    guard.abort()
    assert (out / C.SEAL_NAME).read_bytes() == old_seal
    assert (out / C.ANCHOR_RECEIPT_NAME).read_bytes() == old_receipt
    detail = report_verify.verify_detail(root, out)
    assert detail["ok"] is True and detail["delivery_state"] == "sealed_anchored", detail["errors"]
