# -*- coding: utf-8 -*-
"""v470 runtime safety: explicit data-end parsing and refusal of rc=4 degraded atlas runs."""
from __future__ import annotations
import datetime as dt
import pathlib
import pytest
import atlas
import report_delivery
import snapshot


def test_v470_atlas_data_end_option_parsing():
    _t, _out, _w, _r, de = atlas._parse(["选指", "--data-end", "2026-12-18"])
    assert de == "2026-12-18"
    with pytest.raises(SystemExit):
        atlas._parse(["选指", "--data-end", "2027-01-01"])
    with pytest.raises(SystemExit):
        atlas._parse(["选指", "--data-end", "bad-date"])


def test_v470_atlas_refuses_rc4_unjudged_and_aborts_guard(tmp_path, monkeypatch):
    out = tmp_path / "atlas-out"
    trace = tmp_path / "trace"
    monkeypatch.setenv("IIA_P1A_TRACE_DIR", str(trace))
    monkeypatch.setattr(snapshot, "detect_targets", lambda *a, **k: {"cn": dt.date(2026, 12, 18), "hk": dt.date(2026, 12, 18), "us": dt.date(2026, 12, 18)})
    snapshot.LAST_PROBE_UNCONFIRMED = set()
    monkeypatch.setattr(snapshot, "warm_daily", lambda *a, **k: None)
    monkeypatch.setattr(atlas, "_cache_fingerprint", lambda: "fp")
    monkeypatch.setattr(atlas.build_id, "compute", lambda *a, **k: "bid")
    monkeypatch.setattr(atlas, "_run_parallel", lambda *a, **k: (4, 0))
    monkeypatch.setattr(atlas, "_screen_run_problems", lambda *a, **k: [])
    monkeypatch.setattr(atlas, "_distribution_run_problems", lambda *a, **k: [])
    calls = {}

    class _Guard:
        backup_dir = None
        building = False

        def abort(self):
            calls["abort"] = calls.get("abort", 0) + 1

        def commit(self):
            calls["commit"] = calls.get("commit", 0) + 1

    monkeypatch.setattr(report_delivery, "begin_build", lambda root, out_: _Guard())
    monkeypatch.setattr(atlas, "_write_combined", lambda *a, **k: calls.setdefault("combined", True))
    rc = atlas._main_impl(["选指", "--out", str(out), "--refresh", "--workers", "1"])
    assert rc == 4
    assert calls.get("abort", 0) == 1 and "commit" not in calls
    assert "combined" not in calls
