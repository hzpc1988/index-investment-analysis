# -*- coding: utf-8 -*-
"""v504 条件3/4/5 原始重放优先：覆盖完整时不再重复派生自洽检查。"""
from __future__ import annotations

import report_audit
import report_delivery
from stats import test_v465_archive_seal as t465


def test_v504_raw_replay_covers_and_skips_derived_checks(tmp_path, monkeypatch):
    repo = t465._make_repo(tmp_path, monkeypatch, version=465)
    root, out = repo["root"], repo["out"]
    report_delivery.build_manifest(root, out, day=t465.DAY)
    checks, ctx = report_audit.run_checks(root, out)
    by = {c["id"]: c for c in checks}
    assert ctx["coverage"].get("derived_oracles_skipped_by_raw_replay") is True
    for cid in ("oracle.returns.c4c5", "oracle.returns.metrics",
                "oracle.returns.a_speed", "oracle.c6.financial"):
        assert by[cid]["ok"] is True, (cid, by[cid].get("bad"))
    for cid in ("oracle.c6_parts_derived", "oracle.a_speed", "oracle.c4_c5_details"):
        assert cid not in by
    assert all(c.get("ok") for c in checks), [(c["id"], c.get("bad"))
                                              for c in checks if not c.get("ok")]


def test_v504_missing_raw_inputs_fallback_to_derived_checks(tmp_path, monkeypatch):
    repo = t465._make_repo(tmp_path, monkeypatch, version=465)
    root, out = repo["root"], repo["out"]
    scr = root / "reports_screen" / t465.DAY
    (scr / "return_oracle_inputs.json.gz").unlink()
    (scr / "c6_oracle_inputs.json.gz").unlink()
    report_delivery.build_manifest(root, out, day=t465.DAY)
    checks, ctx = report_audit.run_checks(root, out)
    by = {c["id"]: c for c in checks}
    assert ctx["coverage"].get("derived_oracles_skipped_by_raw_replay") is False
    for cid in ("oracle.c6_parts_derived", "oracle.a_speed", "oracle.c4_c5_details"):
        assert cid in by
    assert by["oracle.returns_fin.available"]["ok"] is False
