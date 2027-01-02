# -*- coding: utf-8 -*-
"""单指数审计：旧 v449 evidence-only 路径已删除，必须提供冻结 oracle_inputs。"""
from __future__ import annotations

import json

import single_report_audit


def _legacy_manifest(tmp_path):
    manifest = {
        "feature": "功能三",
        "latest": {"PE": 1.0, "PB": 1.0, "PS": 1.0, "DYR": 0.0, "cp": 4000.0,
                   "pct": {"PE": 0.0, "PB": 0.0, "PS": 0.0}},
        "backtest": {},
        "files": ["x.html"],
        "oracle_evidence": "single_oracle_evidence_000300_20261218.json",
    }
    (tmp_path / "single_oracle_evidence_000300_20261218.json").write_text(
        json.dumps({"schema": "iia-single-oracle-evidence/1"}, ensure_ascii=False),
        encoding="utf-8")
    mp = tmp_path / "number_manifest.json"
    mp.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return mp


def test_legacy_evidence_only_single_manifest_is_rejected(tmp_path):
    mp = _legacy_manifest(tmp_path)
    rep = single_report_audit.audit_single(mp)
    assert rep["passed"] is False
    bad = [c for c in rep["checks"] if c["id"] == "single.oracle_inputs_required"]
    assert bad and bad[0]["ok"] is False
    assert (tmp_path / "single_audit_report_000300_20261218.json").is_file()
