# -*- coding: utf-8 -*-
"""v460：v3.0 四项协议缺口回归（只读快照/清理闸门/P1b-0/P1a 全历史与回执）。"""
from __future__ import annotations

import gzip
import json
import os
import pathlib

import pytest

import report_delivery
from stats import delivery_fixture as fx
from stats import percentile as prod_pct
import audit_oracle as AO


def _good_repo(tmp_path, monkeypatch, *, issue=False):
    monkeypatch.setenv("IIA_ANCHOR_LEDGER", str(tmp_path / "ledger.jsonl"))
    return fx.build_repo(tmp_path / "repo", issue=issue)


def test_v460_finalize_audits_readonly_snapshot_then_atomic_publishes(tmp_path, monkeypatch):
    import report_audit
    f = _good_repo(tmp_path, monkeypatch)
    root, out = f["root"], f["out"]
    seen = {}
    real_audit = report_audit.audit

    def spy_audit(r, o):
        seen["root"] = pathlib.Path(r)
        seen["out"] = pathlib.Path(o)
        seen["live_seal_before_audit"] = (out / "seal.json").exists()
        # 审计入参必须是独立 generation 快照，不是 live 目录。
        assert pathlib.Path(r) != root and pathlib.Path(o) != out
        assert ".iia_generations" in str(r)
        # 快照内文件只读；审计尚未开始时快照内也没有 seal。
        assert not (pathlib.Path(o) / "seal.json").exists()
        assert not (pathlib.Path(o) / "seal.json").exists()
        return real_audit(r, o)

    monkeypatch.setattr(report_audit, "audit", spy_audit)
    monkeypatch.setenv("IIA_AUDIT_INPROCESS", "1")
    monkeypatch.setenv(report_delivery.TEST_INPROCESS_ENV, "1")
    guard = report_delivery.begin_build(root, out)
    # conftest 会为旧编排测试桩掉 finalize_generation；这里直接调用 v460 快照正式路径。
    res = report_delivery.finalize_generation_snapshot(root, out, day=fx.DAY, guard=guard)
    assert res["passed"] is True
    assert res["snapshot"]["frozen"] is True
    assert res["publication"]["mode"].startswith("readonly-generation-copy")
    assert seen["live_seal_before_audit"] is False
    assert (out / "seal.json").is_file() and (out / "audit_report.json").is_file()
    assert not (out / ".building").exists()
    # 发布后审计/封存是快照字节原子换入的；快照临时根已清理。
    assert not pathlib.Path(res["publication"]["snapshot"]).exists()
    guard.commit()


def test_v460_freeze_is_real_copy_and_publish_restores_old_live_on_failure(tmp_path, monkeypatch):
    f = _good_repo(tmp_path, monkeypatch)
    root, out = f["root"], f["out"]
    manifest = report_delivery.build_manifest(root, out, day=fx.DAY)
    snap = report_delivery.freeze_generation(root, out, manifest)
    try:
        assert snap != root and snap.is_dir()
        assert (snap / "reports_atlas" / fx.DAY / f"估值分布与选指报告_2026-12-19.html").is_file()
        assert (snap / "reports_screen" / fx.DAY / "oracle_inputs.json.gz").is_file()
        # 快照是独立副本（不是同一 inode/同一路径）；live 被外部改写不影响快照字节。
        live_csv = out / "claims.json"
        snap_csv = snap / "reports_atlas" / fx.DAY / "claims.json"
        assert snap_csv.stat().st_ino != live_csv.stat().st_ino or os.name == "nt"
        before = snap_csv.read_bytes()
        report_delivery.C.set_readonly(live_csv, False)
        live_csv.write_text("{\"tampered\":true}\n", encoding="utf-8")
        assert snap_csv.read_bytes() == before
        # 模拟发布中第二组目录失败：第一组必须回滚为旧 live。
        report_delivery.C.set_readonly(live_csv, False)
        live_csv.write_bytes(before)
        real_replace = report_delivery.os.replace
        calls = {"n": 0}

        def flaky(src, dst):
            if pathlib.Path(dst).parent.name == "reports_screen" and calls["n"] == 0:
                calls["n"] += 1
                raise OSError("simulated publish failure")
            return real_replace(src, dst)

        monkeypatch.setattr(report_delivery.os, "replace", flaky)
        with pytest.raises(Exception):
            report_delivery.publish_snapshot(root, out, snap)
        assert (out / "claims.json").read_bytes() == before
        assert (root / "reports_screen" / fx.DAY).is_dir()
    finally:
        import shutil
        shutil.rmtree(snap, ignore_errors=True)


def test_v460_audit_failure_on_tampered_history_or_receipts_rejects(tmp_path, monkeypatch):
    import report_audit
    f = _good_repo(tmp_path, monkeypatch)
    root, out = f["root"], f["out"]
    hp = root / "reports_screen" / fx.DAY / "history_percentiles_full.json.gz"
    obj = json.loads(gzip.decompress(hp.read_bytes()))
    obj["series"]["cn:000300"]["PE"][-1] = 0.123456789
    hp.write_bytes(gzip.compress(json.dumps(obj).encode()))
    report_delivery.build_manifest(root, out, day=fx.DAY)
    rep = report_audit.audit(root, out)
    assert rep["passed"] is False
    assert any(c["id"] == "oracle.history_full" and not c["ok"] for c in rep["checks"])
    assert not (out / "seal.json").exists()

    f2 = _good_repo(tmp_path / "b", monkeypatch)
    root2, out2 = f2["root"], f2["out"]
    sp = out2 / "source_receipts.json"
    so = json.loads(sp.read_text(encoding="utf-8"))
    so["receipts"] = []
    sp.write_text(json.dumps(so), encoding="utf-8")
    report_delivery.build_manifest(out2.parent.parent, out2, day=fx.DAY)
    rep2 = report_audit.audit(root2, out2)
    assert rep2["passed"] is False
    assert any(c["id"] == "p1a.normalized_receipts" and not c["ok"] for c in rep2["checks"])


def test_v460_hygiene_blocks_cleanup_on_anchor_unavailable_and_building(tmp_path, monkeypatch):
    import hygiene, report_verify
    f = _good_repo(tmp_path, monkeypatch, issue=True)
    root, out = f["root"], f["out"]
    real = report_verify.verify_sealed_light

    monkeypatch.setattr(report_verify, "verify_sealed_light", lambda r, o, **k: {
        "ok": False, "integrity_ok": True, "delivery_state": "sealed_unanchored",
        "anchor_state": "unavailable", "errors": ["anchor unavailable"]})
    h = hygiene.check(root)
    assert h.cleanup_allowed is False
    assert any("anchor_unavailable" in x for x in h.cleanup_blockers)
    assert fx.DAY not in h.complete_groups

    monkeypatch.setattr(report_verify, "verify_sealed_light", real)
    (out / ".building").write_text("{}", encoding="utf-8")
    h2 = hygiene.check(root)
    assert h2.cleanup_allowed is False
    assert any("building" in x for x in h2.cleanup_blockers)


def test_v460_cleanup_collect_skips_report_deletion_when_blocked(tmp_path, monkeypatch):
    import iia_cleanup
    root = tmp_path / "repo"
    for sub in ("reports_atlas", "reports_screen", "reports_distribution"):
        (root / sub / "20261119").mkdir(parents=True, exist_ok=True)
    (root / "reports_atlas" / "20261119" / "old.html").write_text("old", encoding="utf-8")
    monkeypatch.setattr(iia_cleanup, "_run_official", lambda repo, args: (0, "stub"))
    actions, failures, *_ = iia_cleanup._collect(root, {
        "cleanup_allowed": False, "cleanup_blockers": ["20261219:anchor_unavailable"],
        "latest_group": "20261219", "complete_groups": ["20261119", "20261219"],
        "old_groups": ["20261119"], "warnings": [], "errors": []}, True, False)
    assert (root / "reports_atlas" / "20261119" / "old.html").is_file()
    assert any("清理已阻止" in x for x in failures)


def test_v460_full_history_oracle_matches_production_and_detects_tamper(tmp_path, monkeypatch):
    vals = [None, 1.0, -2.0, 3.0, 3.0, None] + [float(i) for i in range(110)]
    a = prod_pct.expanding_percentiles_missing(vals)
    b = AO.full_valuation_percentiles_missing(vals)
    assert len(a) == len(b) == len(vals)
    for x, y in zip(a, b):
        assert (x is None) == (y is None)
        if x is not None:
            assert AO.close_enough(x, y, abs_tol=1e-12, rel_tol=0.0)
    with pytest.raises(ValueError):
        AO.full_valuation_percentiles_missing([1.0, float("nan")])


def test_v460_p1b0_gate_present_with_two_independent_b_sources():
    p = pathlib.Path(__file__).resolve().parents[1] / "docs" / "p1b0_candidate_b_feasibility.json"
    gate = json.loads(p.read_text(encoding="utf-8"))
    assert gate["schema"] == "iia-p1b0-candidate-b-feasibility/1"
    assert gate["market"] == "cn" and gate["independent_of_lixinger"] is True
    comps = gate["source_components"]
    assert comps["exchange_etf_catalog"]["publisher"] == "上海证券交易所/深圳证券交易所"
    assert comps["csindex_product_table"]["publisher"] == "中证指数有限公司"
    assert comps["csindex_product_table"]["ok"] > 0
    assert gate["coverage"]["unmapped_count"] >= 0
    pit = gate["pit"]
    assert pit["rows_dated"] + pit["rows_missing"] == gate["coverage"]["merged_rows_total"]
    assert pit["listing_date_coverage_complete"] is (pit["rows_missing"] == 0)
    assert pit["historical_pit_complete"] is False
    assert pit["delist_tracking_history_available"] is False
    assert "pit_unverified" in pit["policy"]
