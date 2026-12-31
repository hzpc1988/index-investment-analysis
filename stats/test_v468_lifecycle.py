# -*- coding: utf-8 -*-
"""v468: reports_single lifecycle governance + display ambiguity zeroing."""
from __future__ import annotations
import pathlib

import hygiene
import iia_cleanup
import report_verify
import single_delivery as SD


def _mk(root, area, code, day):
    d = root / "reports_single" / area / code / day
    d.mkdir(parents=True, exist_ok=True)
    (d / "x.txt").write_text("x", encoding="utf-8")
    return d


def _res(day, *, ok=True, integrity=True, drift=False, astate="anchored", state="sealed_anchored"):
    return {"ok": ok, "integrity_ok": integrity, "version_drift_only": drift,
            "content_integrity_ok": integrity or drift, "anchor_state": astate,
            "delivery_state": state if ok else "invalid", "report_date": day}


def test_v468_single_groups_latest_and_obsolete_cleanup(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    old = _mk(root, "cn", "000300", "20261218")
    new = _mk(root, "cn", "000300", "20261219")
    (old / "seal.json").write_text("{}", encoding="utf-8")
    (new / "seal.json").write_text("{}", encoding="utf-8")
    latest = _mk(root, "cn", "000905", "20261218")

    def fake(root_, out, **kwargs):
        return _res(out.name)
    monkeypatch.setattr(report_verify, "verify_single_report_light", fake)
    monkeypatch.setattr(iia_cleanup, "_run_official", lambda repo, args: (0, "stub"))
    h = hygiene.check(root, quiet=True)
    assert h.single_latest == {"cn/000300": "20261219", "cn/000905": "20261218"}
    assert h.single_obsolete_groups == ["cn/000300/20261218"]
    assert set(h.single_groups) == {"cn/000300/20261218", "cn/000300/20261219", "cn/000905/20261218"}
    hd = {"cleanup_allowed": h.cleanup_allowed, "cleanup_blockers": h.cleanup_blockers,
          "latest_group": h.latest_group, "complete_groups": h.complete_groups,
          "old_groups": h.old_groups, "obsolete_groups": h.obsolete_groups,
          "single_groups": h.single_groups, "single_latest": h.single_latest,
          "single_obsolete_groups": h.single_obsolete_groups,
          "legacy_groups": h.legacy_groups, "warnings": h.warnings, "errors": h.errors}
    iia_cleanup._collect(root, hd, True, False)
    assert not old.exists() and new.exists() and latest.exists()


def test_v468_single_drift_obsolete_only_with_newer_valid_and_bad_anchor_blocks(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    old = _mk(root, "cn", "000300", "20261218")
    new = _mk(root, "cn", "000300", "20261219")
    (old / "seal.json").write_text("{}", encoding="utf-8")
    (new / "seal.json").write_text("{}", encoding="utf-8")

    def fake(root_, out, **kwargs):
        if out.name == "20261218":
            return _res(out.name, ok=False, integrity=False, drift=True, state="invalid")
        return _res(out.name)
    monkeypatch.setattr(report_verify, "verify_single_report_light", fake)
    h = hygiene.check(root, quiet=True)
    assert h.single_obsolete_groups == ["cn/000300/20261218"]
    assert h.cleanup_allowed is True

    def fake_bad(root_, out, **kwargs):
        return _res(out.name, ok=False, integrity=True, astate="unavailable", state="sealed_unanchored")
    monkeypatch.setattr(report_verify, "verify_single_report_light", fake_bad)
    h2 = hygiene.check(root, quiet=True)
    assert h2.cleanup_allowed is False
    assert any("single:cn/000300/20261219" in b for b in h2.cleanup_blockers)
    monkeypatch.setattr(iia_cleanup, "_run_official", lambda repo, args: (0, "stub"))
    hd = {"cleanup_allowed": False, "cleanup_blockers": h2.cleanup_blockers,
          "latest_group": "", "complete_groups": [], "old_groups": [],
          "obsolete_groups": [], "single_obsolete_groups": h2.single_obsolete_groups,
          "single_groups": h2.single_groups, "single_latest": h2.single_latest,
          "legacy_groups": [], "warnings": h2.warnings, "errors": h2.errors}
    iia_cleanup._collect(root, hd, True, False)
    assert old.exists() and new.exists()


def test_v468_display_ambiguous_zero_for_real_single_report():
    root = pathlib.Path(__file__).resolve().parents[1]
    out = root / "reports_single" / "cn" / "000300" / "20261218"
    if not (out / "display_manifest.json").is_file():
        return
    import json
    dm = json.loads((out / "display_manifest.json").read_text(encoding="utf-8"))
    assert dm.get("ambiguous") == 0, dm.get("ambiguous_items", [])[:5]
