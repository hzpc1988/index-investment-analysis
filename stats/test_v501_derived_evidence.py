# -*- coding: utf-8 -*-
"""v501 派生历史分位只留哈希承诺；审计从冻结输入独立重算并核对。"""
from __future__ import annotations

import gzip
import json

import audit_oracle as AO
import derived_evidence as DE
import report_contract as C
import report_delivery
from stats import delivery_fixture as fx


def test_v501_history_percentiles_full_is_replaced_by_hash_reference(tmp_path):
    f = fx.build_repo(tmp_path / "repo", issue=False, anchor=False, version="501")
    root, out = f["root"], f["out"]
    manifest = report_delivery.build_manifest(root, out, day=fx.DAY)
    roles = {a["role"]: a for a in manifest["artifacts"]}
    assert DE.HISTORY_FULL_ROLE not in roles
    ref_art = roles[DE.HISTORY_REF_ROLE]
    assert ref_art["path"].endswith("history_percentiles_full.ref.json")
    ref = json.loads((root / ref_art["path"]).read_text(encoding="utf-8"))
    assert ref["schema"] == DE.HISTORY_REF_SCHEMA
    assert ref["role"] == DE.HISTORY_FULL_ROLE
    # 生产原派生文件的内容哈希 == 引用承诺。
    orig = gzip.decompress((root / "reports_screen" / fx.DAY / "history_percentiles_full.json.gz").read_bytes())
    assert ref["content_sha256"] == C.sha256_bytes(orig)

    # 审计侧只凭冻结 oracle_inputs 独立重算（第二套验算程序）并核对承诺。
    oi = json.loads(gzip.decompress(
        (root / "reports_screen" / fx.DAY / "oracle_inputs.json.gz").read_bytes()).decode("utf-8"))
    rebuilt = DE.history_content_bytes(oi["series"], AO.full_valuation_percentiles_missing)
    assert C.sha256_bytes(rebuilt) == ref["content_sha256"]
    assert len(rebuilt) == ref["content_bytes"]

    # 冻结快照不再复制完整派生文件，只带小引用与审计所需输入。
    snap = report_delivery.freeze_generation(root, out, manifest)
    try:
        assert not (snap / "reports_screen" / fx.DAY / "history_percentiles_full.json.gz").exists()
        assert (snap / ref_art["path"]).is_file()
        assert (snap / roles["screen/oracle_inputs.json.gz"]["path"]).is_file()
    finally:
        report_delivery._remove_tree_force(snap)
