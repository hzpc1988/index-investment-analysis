# -*- coding: utf-8 -*-
"""v502 分布 history_manifest 只留元数据+哈希引用；由冻结输入独立重建。"""
from __future__ import annotations

import gzip
import json

import distribution_oracle as DO
import derived_evidence as DE
import report_contract as C
import report_delivery
from stats import test_v465_archive_seal as t465


def test_v502_history_manifest_is_meta_plus_hash_ref(tmp_path, monkeypatch):
    repo = t465._make_repo(tmp_path, monkeypatch, version=502)
    root, out = repo["root"], repo["out"]
    # 该最小夹具原先只写了 oracle 核心行；补成生产格式（含可独立重算标记）。
    dist_dir = root / "reports_distribution" / t465.DAY
    oi = json.loads(gzip.decompress(
        (dist_dir / "distribution_oracle_inputs.json.gz").read_bytes()).decode("utf-8"))
    full_hm = json.loads((dist_dir / "history_manifest.json").read_text(encoding="utf-8"))
    full_hm["history"] = DO.derived_history_rows(oi)
    (dist_dir / "history_manifest.json").write_text(
        json.dumps(full_hm, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    manifest = report_delivery.build_manifest(root, out, day=t465.DAY)
    roles = {a["role"]: a for a in manifest["artifacts"]}
    art = roles[DE.HISTORY_MANIFEST_ROLE]
    assert art["path"].endswith(DE.HISTORY_MANIFEST_META_FILENAME)
    meta = json.loads((root / art["path"]).read_text(encoding="utf-8"))
    ref = meta.get("history_ref")
    assert isinstance(ref, dict) and ref["schema"] == DE.HISTORY_MANIFEST_REF_SCHEMA
    assert "history" not in meta

    # 生产原始完整 history_manifest 的规范行哈希 == 元数据承诺。
    original = json.loads(
        (root / "reports_distribution" / t465.DAY / "history_manifest.json").read_text(encoding="utf-8"))
    orig_bytes = DE.history_manifest_content_bytes(original["history"])
    assert C.sha256_bytes(orig_bytes) == ref["content_sha256"]

    # 审计侧只凭冻结分布 oracle 输入独立重建规范行，哈希逐字节一致。
    rows = DO.derived_history_rows(oi)
    got = DE.history_manifest_content_bytes(rows)
    assert C.sha256_bytes(got) == ref["content_sha256"]
    assert len(got) == ref["content_bytes"]

    # 冻结快照不再复制完整 history 行，只复制元数据与审计输入。
    snap = report_delivery.freeze_generation(root, out, manifest)
    try:
        assert not (snap / "reports_distribution" / t465.DAY / "history_manifest.json").exists()
        assert (snap / art["path"]).is_file()
        assert (snap / roles["distribution/distribution_oracle_inputs.json.gz"]["path"]).is_file()
    finally:
        report_delivery._remove_tree_force(snap)


def test_v503_p1a_raw_receipts_are_store_backed_and_audit_reads_them(tmp_path, monkeypatch):
    repo = t465._make_repo(tmp_path, monkeypatch, version=503)
    root, out = repo["root"], repo["out"]
    manifest = report_delivery.build_manifest(root, out, day=t465.DAY)
    roles = {a["role"]: a for a in manifest["artifacts"]}
    for role in ("atlas/p1a_raw_receipts.json", "atlas/p1a_raw_archive_manifest.json"):
        assert roles[role]["path"].startswith(".iia_evidence/")
    snap = report_delivery.freeze_generation(root, out, manifest)
    try:
        import report_audit
        checks, _ctx = report_audit.run_checks(snap, snap / "reports_atlas" / t465.DAY)
        by = {c["id"]: c for c in checks}
        for cid in ("p1a.raw_receipts", "p1a.raw_archive_manifest",
                    "p1a.historical_archive_reuse_authorization"):
            assert by[cid]["ok"] is True, (cid, by[cid].get("bad"))
    finally:
        report_delivery._remove_tree_force(snap)
