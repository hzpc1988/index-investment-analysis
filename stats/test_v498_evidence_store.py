# -*- coding: utf-8 -*-
"""v498 内容寻址证据仓：报告目录与审计证据分离、跨报告同内容只存一份。"""
from __future__ import annotations

import pathlib

import evidence_store as ES
import delivery_core
import report_contract as C
import report_delivery
import single_delivery
from stats import delivery_fixture as fx

REPO = pathlib.Path(__file__).resolve().parents[1]


def test_evidence_store_dedups_same_content_and_is_content_addressed(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    a = tmp_path / "a.bin"
    b = tmp_path / "b.bin"
    data = b"same-evidence-content" * 100
    a.write_bytes(data)
    b.write_bytes(data)
    r1 = ES.store_file(root, a)
    r2 = ES.store_file(root, b)
    assert r1["path"] == r2["path"]
    assert r1["path"].startswith(".iia_evidence/") and r1["sha256"] in r1["path"]
    assert len([p for p in (root / ".iia_evidence").rglob("*") if p.is_file()]) == 1
    assert (root / r1["path"]).read_bytes() == data
    # 同路径内容被替换时 store_file 拒绝，而不是静默覆盖/复用坏对象。
    C.set_readonly(root / r1["path"], False)
    (root / r1["path"]).write_bytes(b"tampered")
    try:
        ES.store_file(root, a)
    except RuntimeError:
        pass
    else:  # pragma: no cover
        raise AssertionError("内容寻址仓中发现哈希不符的对象必须失败")


def test_v498_build_manifest_externalizes_big_evidence_and_freeze_keeps_audit_copy(tmp_path):
    f = fx.build_repo(tmp_path / "repo", issue=False, anchor=False, version="498")
    root, out = f["root"], f["out"]
    manifest = report_delivery.build_manifest(root, out, day=fx.DAY)
    arts = {a["role"]: a for a in manifest["artifacts"]}
    for role in ("screen/oracle_inputs.json.gz",
                 "screen/history_percentiles_full.json.gz",
                 "screen/results.json"):
        assert arts[role]["path"].startswith(".iia_evidence/"), role
        assert (root / arts[role]["path"]).is_file()
        assert arts[role]["sha256"] in arts[role]["path"]
    # 用户目录里的原大文件仍在 live，直到成功发布前不删（失败不丢证据）。
    assert (root / "reports_screen" / fx.DAY / "oracle_inputs.json.gz").is_file()
    snap = report_delivery.freeze_generation(root, out, manifest)
    try:
        # 审计快照仍自包含：证据仓对象被复制进快照，但报告目录不再带重复副本。
        assert (snap / arts["screen/oracle_inputs.json.gz"]["path"]).is_file()
        assert not (snap / "reports_screen" / fx.DAY / "oracle_inputs.json.gz").exists()
        assert not (snap / "reports_screen" / fx.DAY / "history_percentiles_full.json.gz").exists()
    finally:
        report_delivery._remove_tree_force(snap)


def test_store_min_version_gate_keeps_old_reports_unchanged():
    assert ES.should_externalize("screen/oracle_inputs.json.gz", 497) is False
    assert ES.should_externalize("screen/oracle_inputs.json.gz", 498) is True
    assert ES.should_externalize("atlas/p1a_raw_receipts.json", 502) is False
    assert ES.should_externalize("atlas/p1a_raw_receipts.json", 503) is True


def test_atlas_and_single_share_delivery_core_snapshot_protocol():
    assert report_delivery.generations_root is delivery_core.generations_root
    assert report_delivery._remove_tree_force is delivery_core.remove_tree_force
    assert report_delivery._make_readonly_tree is delivery_core.make_readonly_tree
    assert single_delivery.delivery_core is delivery_core
