# -*- coding: utf-8 -*-
"""v467：单指数 P1a raw 回执接入与 reports_single 不被 legacy 清理误删。"""
from __future__ import annotations
import json
import pathlib

import pytest

import p1a_raw_receipts as PR
import single_delivery as SD
import single_raw_receipts as SRR


def test_v467_single_raw_builder_signature_and_constants():
    assert SRR.RAW_NAME == "p1a_raw_receipts.json"
    assert PR.ARCHIVE_MANIFEST_NAME == "p1a_raw_archive_manifest.json"
    assert callable(SRR.build) and callable(SRR.verify_single_ledger)


def test_v467_real_single_bundle_has_p1a_raw_and_verifies():
    root = pathlib.Path(__file__).resolve().parents[1]
    out = root / "reports_single" / "cn" / "000300" / "20261218"
    if not (out / "seal.json").is_file():
        pytest.skip("real single report bundle not present in this checkout")
    ledger = json.loads((out / "p1a_raw_receipts.json").read_text(encoding="utf-8"))
    sr = json.loads((out / "source_receipts.json").read_text(encoding="utf-8"))
    assert PR.verify_ledger(root, ledger, sr) == []
    assert ledger["coverage"]["p1a_complete"] is True
    for dom in ("index_fundamental", "index_fs", "index_tracking", "universe",
                "official_calendar_static", "official_calendar_source"):
        assert dom in ledger["domains"]
    v = SD.verify_single_report(root, out)
    assert v["ok"] is True and v["errors"] == [], v.get("errors")
    audit = json.loads((out / "audit_report.json").read_text(encoding="utf-8"))
    for cid in ("p1a.raw_receipts", "p1a.raw_archive_manifest"):
        c = next(c for c in audit["checks"] if c["id"] == cid)
        assert c["ok"] is True and not c.get("skipped")


def test_v467_legacy_cleanup_does_not_touch_reports_single(tmp_path, monkeypatch):
    import iia_cleanup
    root = tmp_path / "repo"
    bundle = root / "reports_single" / "cn" / "000300" / "20261218"
    bundle.mkdir(parents=True)
    (bundle / "keep.html").write_text("x" * 200, encoding="utf-8")
    monkeypatch.setattr(iia_cleanup, "_run_official", lambda repo, args: (0, "stub"))
    h = {"cleanup_allowed": True, "cleanup_blockers": [], "latest_group": "",
         "complete_groups": [], "old_groups": [], "obsolete_groups": [],
         "legacy_groups": [], "warnings": [], "errors": []}
    iia_cleanup._collect(root, h, True, False)
    assert (bundle / "keep.html").is_file()
