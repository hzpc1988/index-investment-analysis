# -*- coding: utf-8 -*-
"""v497 第7次最终安排回归：边界、独立验算、证据缓存、raw-only、单指数单审。"""
from __future__ import annotations

import ast
import json
import os
import pathlib

import iia_cleanup
import official_calendar_history as OCH
import report_audit
import report_delivery
import report_oracle_checks
from stats import delivery_fixture as fx

REPO = pathlib.Path(__file__).resolve().parents[1]


def _imports(path: pathlib.Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def test_audit_modules_never_import_production_decision_code():
    for name in ("audit_oracle.py", "audit_oracle_ext.py", "audit_oracle_returns.py",
                 "distribution_oracle.py", "report_oracle_checks.py", "report_audit.py"):
        roots = _imports(REPO / name)
        assert "calc_oracle" not in roots, (name, roots)
        assert "screen" not in roots and "stats" not in roots, (name, roots)
        assert "audit_reference" in roots or name == "report_audit.py", name


def test_only_one_production_percentile_and_one_second_implementation():
    for p in sorted(REPO.glob("*.py")):
        if p.name in ("audit_reference.py",):
            continue
        text = p.read_text(encoding="utf-8")
        assert "insort_left(ordered" not in text, p.name
        assert "bisect.insort_left(ordered, k)" not in text, p.name
    assert "insort_left(ordered, k)" in (REPO / "stats" / "percentile.py").read_text(encoding="utf-8")
    assert "def expanding_percentiles_missing" in (
        REPO / "audit_reference.py").read_text(encoding="utf-8")


def test_etf_comparators_delegate_to_single_reference():
    assert "REF.compare_etf_tie" in (REPO / "report_audit.py").read_text(encoding="utf-8")
    assert "REF.compare_etf_tie" in (REPO / "audit_oracle_ext.py").read_text(encoding="utf-8")
    src = (REPO / "screen.py").read_text(encoding="utf-8")
    assert "def _etf_tie_prefer" not in src
    assert "dec = _co.decide_etf([_etf_oracle_row(a), _etf_oracle_row(b)]" in src


def test_single_delivery_has_no_audit_replay_path():
    src = (REPO / "single_delivery.py").read_text(encoding="utf-8")
    assert "single.audit_replay" not in src
    assert "iia-single-replay-" not in src


def test_official_evidence_cache_and_fingerprint(tmp_path, monkeypatch):
    ev = REPO / "official_evidence" / "calendar_history"
    cache = tmp_path / "evidence-cache.json"
    r1 = OCH.verify_evidence_cached(evidence_dir=ev, cache_path=cache)
    assert r1["ok"] is True and r1["cached"] is False
    r2 = OCH.verify_evidence_cached(evidence_dir=ev, cache_path=cache)
    assert r2["ok"] is True and r2["cached"] is True
    fake = tmp_path / "fake-evidence"
    fake.mkdir()
    (fake / "a.txt").write_text("x", encoding="utf-8")
    f1 = OCH.evidence_fingerprint(evidence_dir=fake)
    (fake / "a.txt").write_text("y", encoding="utf-8")
    f2 = OCH.evidence_fingerprint(evidence_dir=fake)
    assert f1["fingerprint"] != f2["fingerprint"]
    monkeypatch.setattr(OCH, "_verification_inputs_fingerprint", lambda: "changed")
    r3 = OCH.verify_evidence_cached(evidence_dir=ev, cache_path=cache)
    assert r3["ok"] is True and r3["cached"] is False


def test_snapshot_audit_resolves_referenced_official_evidence(tmp_path):
    ev = REPO / "official_evidence" / "calendar_history"
    ref = OCH.evidence_ref(evidence_dir=ev)
    snap = tmp_path / "snapshot"
    snap.mkdir()
    issues, cov = report_audit.audit_official_calendar_history(
        snap, {"official_evidence_ref": ref})
    assert issues == [], issues
    assert cov.get("ok") is True
    assert cov.get("evidence_fingerprint") == ref["fingerprint"]


def test_freeze_snapshot_references_official_evidence_without_copying(tmp_path):
    f = fx.build_repo(tmp_path / "repo", issue=False)
    root, out = f["root"], f["out"]
    ev = root / "official_evidence" / "calendar_history"
    ev.mkdir(parents=True, exist_ok=True)
    (ev / "manifest.json").write_text("{}\n", encoding="utf-8")
    manifest = report_delivery.build_manifest(root, out, day=fx.DAY)
    ref = manifest.get("official_evidence_ref")
    assert isinstance(ref, dict) and ref["copied"] is False
    snap = report_delivery.freeze_generation(root, out, manifest)
    try:
        assert not (snap / "official_evidence" / "calendar_history").exists()
        got = json.loads(
            (snap / "official_evidence" / "calendar_history_ref.json").read_text(encoding="utf-8"))
        assert got["fingerprint"] == ref["fingerprint"]
    finally:
        report_delivery._remove_tree_force(snap)


def test_new_report_does_not_require_normalized_receipts(tmp_path, monkeypatch):
    monkeypatch.setenv("IIA_ANCHOR_LEDGER", str(tmp_path / "ledger.jsonl"))
    f = fx.build_repo(tmp_path / "repo", issue=False)
    root, out = f["root"], f["out"]
    report_delivery.build_manifest(root, out, day=fx.DAY)
    rep = report_audit.audit(root, out)
    ids = {c["id"] for c in rep["checks"]}
    assert rep["passed"] is True, [c for c in rep["checks"] if not c.get("ok")]
    assert "p1a.normalized_receipts" not in ids
    assert not (out / "source_receipts.json").exists()


def test_cleanup_generation_snapshots_only_old_valid_dirs(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    gens = tmp_path / ".iia_generations"
    old = gens / "20261227-1ab183bcb5d8-20261227210744-fe2b4d-47fbb9ae"
    recent = gens / "20270102-abcdef123456-20270102200000-123456-abcdef12"
    weird = gens / "keep-me"
    for d in (old, recent, weird):
        d.mkdir(parents=True)
        (d / "x.txt").write_text("x", encoding="utf-8")
    old_time = 1_700_000_000
    os.utime(old, (old_time, old_time))
    os.utime(weird, (old_time, old_time))
    actions, failures = iia_cleanup._cleanup_generations(repo, apply=True)
    assert old not in gens.iterdir()
    assert recent.is_dir() and weird.is_dir()
    assert any(a[0] == "旧 generation 快照" for a in actions)
    # 存在构建中标记时整体跳过
    marker = repo / "reports_atlas" / "20261227" / ".building"
    marker.parent.mkdir(parents=True)
    marker.write_text("", encoding="utf-8")
    d2 = gens / "20261228-1ab183bcb5d8-20261228210744-fe2b4d-47fbb9ae"
    d2.mkdir()
    os.utime(d2, (old_time, old_time))
    _a, fails = iia_cleanup._cleanup_generations(repo, apply=True)
    assert d2.is_dir() and any("构建中" in x for x in fails)
