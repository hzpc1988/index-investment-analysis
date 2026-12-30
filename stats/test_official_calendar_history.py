# -*- coding: utf-8 -*-
"""Offline fail-closed tests for the independent official market-calendar evidence.

v486 pins the 45 formal-calendar-verified market-years (A-share 1998-2027 and
Hong Kong 2012-2013, 2015-2027), the evidence-partial Hong Kong 1990-2011 and
2014 years (official daily records available, formal-calendar raw gaps remain),
and complete 1990-2027 HK production coverage with no unavailable years.
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib

import pytest

import official_calendar_history as och
import valuation_window as vw

REPO = pathlib.Path(__file__).resolve().parents[1]
EVID = REPO / "official_evidence" / "calendar_history"
MANIFEST = EVID / "manifest.json"
BENCHMARKS = EVID / "benchmarks.json"
REPORT = EVID / "verification_report.json"


def _dump(path: pathlib.Path, obj: object) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                    encoding="utf-8")


def _copy_manifest(tmp_path: pathlib.Path) -> tuple[dict, pathlib.Path]:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    path = tmp_path / "manifest.json"
    _dump(path, manifest)
    return manifest, path


def _verify_manifest(path: pathlib.Path) -> dict:
    # Keep the real raw/text evidence directory and real benchmark snapshot;
    # disable only the saved-report comparison so the manifest defect itself
    # must be detected by the evidence audit.
    return och.verify_evidence(evidence_dir=EVID, manifest_path=path,
                               benchmarks_path=BENCHMARKS, check_report=False)


def test_verified_bundle_is_consistent_and_offline() -> None:
    before = dict(vw._BENCHMARK_OPEN)
    res = och.verify_evidence()
    assert res["ok"] is True, res["errors"]
    assert res["errors"] == []
    assert res["warnings"] == []
    report = res["report"]
    assert report is not None
    assert report["schema"] == "iia-official-calendar-history-report/2"
    assert report["official_verified_years"] == {
        "cn": list(range(1998, 2028)),
        "hk": [2012, 2013] + list(range(2015, 2028)),
    }
    assert report["official_verified_ranges"] == {
        "cn": ["1998-2027"], "hk": ["2012-2013", "2015-2027"],
    }
    assert report["pending_hsi_repair_years"] == {"cn": [], "hk": []}
    assert report["production_unavailable_years"] == {"cn": [], "hk": []}
    assert report["totals"] == {
        "by_market": {"cn": 30, "hk": 15},
        "official_verified_market_years": 45,
    }
    # Registering the frozen proxy benchmarks during comparison must not leak
    # global state into valuation_window.
    assert dict(vw._BENCHMARK_OPEN) == before


def test_production_diffs_and_policy_statuses() -> None:
    report = och.verify_evidence()["report"]
    cn_years = report["markets"]["cn"]["years"]
    hk_years = report["markets"]["hk"]["years"]

    for year in range(1998, 2028):
        rec = cn_years[str(year)]
        assert rec["status"] == "official_verified"
        assert rec["production"]["comparable"] is True
        assert rec["production"]["diff_count"] == 0
        assert rec["official_open_days_count"] == len(och.official_open_days("cn", year))

    for year in [2012, 2013] + list(range(2015, 2028)):
        rec = hk_years[str(year)]
        assert rec["status"] == "official_verified"
        assert rec["production"]["comparable"] is True
        assert rec["production"]["diff_count"] == 0
        assert rec["official_open_days_count"] == len(och.official_open_days("hk", year))

    # v486: 1990-2011 and 2014 have official daily actual-trading records but
    # formal-calendar raw gaps; they remain evidence_partial and never become
    # official_verified. Production must match the official derived days.
    for year in list(range(1990, 2012)) + [2014]:
        rec = hk_years[str(year)]
        assert rec["status"] == "evidence_partial"
        assert rec["policy_override"] is False
        assert rec["production"]["comparable"] is True
        assert rec["production"]["diff_count"] == 0
        assert rec["production"]["source_counts"].get("hk_official_history", 0) >= 365
        assert rec["official_open_days_count"] == len(och.official_open_days("hk", year))
        assert rec["daily_open_days_verified"] is True
        assert rec["evidence_basis"] == "official_daily_record"

    # All comparable HK years 1990-2027 now have zero production differences.
    for year in range(1990, 2028):
        assert hk_years[str(year)]["production"]["diff_count"] == 0
        assert hk_years[str(year)]["evidence_basis"] in (
            "official_daily_record", "official_annual_schedule"
        )
    assert hk_years["2011"]["official_open_days_count"] == 246
    assert hk_years["2013"]["official_open_days_count"] == 244
    assert hk_years["2014"]["status"] == "evidence_partial"


def test_evidence_levels_and_completeness() -> None:
    report = och.verify_evidence()["report"]
    cn_years = report["markets"]["cn"]["years"]
    hk_years = report["markets"]["hk"]["years"]

    assert cn_years["1998"]["evidence_level"] == "official_publication"
    assert cn_years["1998"]["evidence_complete"] is True
    assert cn_years["2004"]["evidence_level"] == "official_website_original"
    assert cn_years["2010"]["evidence_level"] == "official_website_original"
    assert cn_years["2014"]["evidence_level"] == "official_website_original"
    assert cn_years["2015"]["evidence_level"] == "multi_source_official"
    assert cn_years["2019"]["evidence_level"] == "multi_source_official"
    assert cn_years["2020"]["evidence_level"] == "multi_source_official"
    assert cn_years["2015"]["source_ids"] == ["cn_notice_2015", "cn_special_2015"]
    assert cn_years["2019"]["source_ids"] == ["cn_notice_2019", "cn_special_2019"]
    assert cn_years["2020"]["source_ids"] == ["cn_notice_2020", "cn_special_2020"]
    assert cn_years["2018"]["source_ids"] == ["cn_notice_2018", "cn_notice_2019"]

    assert hk_years["2012"]["evidence_complete"] is True
    assert hk_years["2013"]["evidence_complete"] is True
    assert hk_years["2013"]["evidence_level"] == "multi_source_official"
    assert hk_years["2015"]["evidence_complete"] is True
    assert hk_years["2016"]["evidence_complete"] is True
    assert hk_years["2016"]["evidence_level"] == "multi_source_official"
    assert hk_years["2019"]["evidence_level"] == "official_website_original"
    assert hk_years["2011"]["evidence_complete"] is False
    assert hk_years["2011"]["evidence_level"] == "multi_source_official"
    assert hk_years["2014"]["evidence_complete"] is False
    assert hk_years["1997"]["evidence_complete"] is False
    assert hk_years["2014"]["evidence_level"] == "official_publication"

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    for year in list(range(1990, 2012)) + [2014]:
        rec = manifest["years"]["hk"][str(year)]
        assert rec["evidence_complete"] is False
        assert rec["daily_open_days_verified"] is True
        assert rec["evidence_basis"] == "official_daily_record"
        assert rec["raw_gaps"]
    for year in list(range(2012, 2028)):
        if year == 2014:
            continue
        rec = manifest["years"]["hk"][str(year)]
        assert rec["evidence_complete"] is True
        assert rec["raw_gaps"] == []
        assert rec["daily_open_days_verified"] is False
        assert rec["evidence_basis"] == "official_annual_schedule"
    for year in range(1998, 2028):
        rec = manifest["years"]["cn"][str(year)]
        assert rec["evidence_complete"] is True
        assert rec["raw_gaps"] == []


def test_official_open_days_counts_and_closure_semantics() -> None:
    cn1998 = och.official_open_days("cn", 1998)
    assert isinstance(cn1998, frozenset)
    assert len(cn1998) == 246
    assert dt.date(1998, 1, 5) in cn1998
    assert dt.date(1998, 1, 1) not in cn1998

    assert len(och.official_open_days("cn", 2015)) == 244
    assert dt.date(2015, 9, 3) not in och.official_open_days("cn", 2015)
    assert dt.date(2015, 9, 4) not in och.official_open_days("cn", 2015)
    assert len(och.official_open_days("cn", 2019)) == 244
    assert dt.date(2019, 5, 2) not in och.official_open_days("cn", 2019)
    assert dt.date(2019, 5, 3) not in och.official_open_days("cn", 2019)
    assert len(och.official_open_days("cn", 2020)) == 243
    assert dt.date(2020, 1, 31) not in och.official_open_days("cn", 2020)
    assert dt.date(2020, 2, 3) in och.official_open_days("cn", 2020)
    assert dt.date(2018, 12, 31) not in och.official_open_days("cn", 2018)

    # Full-day weather/special closures are removed from the actual day set.
    hk2011 = och.official_open_days("hk", 2011)
    assert len(hk2011) == 246
    assert dt.date(2011, 9, 29) not in hk2011
    hk2013 = och.official_open_days("hk", 2013)
    assert len(hk2013) == 244
    assert dt.date(2013, 8, 14) not in hk2013

    # Half-day and intraday-interrupted sessions still count as open days.
    hk2014 = och.official_open_days("hk", 2014)
    assert len(hk2014) == 247
    for day in (dt.date(2014, 1, 30), dt.date(2014, 9, 16),
                dt.date(2014, 12, 24), dt.date(2014, 12, 31)):
        assert day in hk2014
    assert dt.date(2012, 7, 24) in och.official_open_days("hk", 2012)
    assert dt.date(2019, 7, 31) in och.official_open_days("hk", 2019)

    hk1990 = och.official_open_days("hk", 1990)
    assert len(hk1990) == 248
    assert dt.date(1990, 1, 2) in hk1990
    assert dt.date(1990, 1, 1) not in hk1990
    assert dt.date(1994, 9, 9) in och.official_open_days("hk", 1994)
    assert dt.date(1994, 1, 9) not in och.official_open_days("hk", 1994)
    hk1995 = och.official_open_days("hk", 1995)
    assert len(hk1995) == 247
    for day in (dt.date(1995, 3, 27), dt.date(1995, 3, 28), dt.date(1995, 3, 29)):
        assert day in hk1995
    assert dt.date(1997, 11, 27) in och.official_open_days("hk", 1997)
    assert dt.date(1998, 10, 5) in och.official_open_days("hk", 1998)
    assert dt.date(1998, 10, 6) not in och.official_open_days("hk", 1998)
    assert dt.date(1999, 9, 16) not in och.official_open_days("hk", 1999)

    with pytest.raises(KeyError):
        och.official_open_days("cn", 1997)
    with pytest.raises(KeyError):
        och.official_open_days("hk", 2028)


def test_tampered_source_hash_is_rejected(tmp_path: pathlib.Path) -> None:
    manifest, path = _copy_manifest(tmp_path)
    source = next(s for s in manifest["sources"] if s["id"] == "cn_yearbook_1998")
    source["raw_sha256"] = "0" * 64
    _dump(path, manifest)
    res = _verify_manifest(path)
    assert res["ok"] is False
    assert any("cn_yearbook_1998: raw sha256 mismatch" in err for err in res["errors"])


def test_tampered_year_dates_are_rejected(tmp_path: pathlib.Path) -> None:
    manifest, path = _copy_manifest(tmp_path)
    rec = manifest["years"]["cn"]["1998"]
    removed = rec["official_open_days"].pop(0)
    assert removed.startswith("1998-")
    _dump(path, manifest)
    res = _verify_manifest(path)
    assert res["ok"] is False
    assert any("cn 1998: official_open_days mismatch with derivation" in err for err in res["errors"])
    assert any("scheduled != actual union temporary closures" in err for err in res["errors"])


def test_tampered_policy_is_rejected(tmp_path: pathlib.Path) -> None:
    manifest, path = _copy_manifest(tmp_path)
    manifest["policy"]["hk_pending_hsi_repair_years"] = [2015]
    _dump(path, manifest)
    res = _verify_manifest(path)
    assert res["ok"] is False
    assert any("mandated v486 empty set" in err for err in res["errors"])


def test_tampered_saved_report_is_rejected(tmp_path: pathlib.Path) -> None:
    report = json.loads(REPORT.read_text(encoding="utf-8"))
    report["markets"]["hk"]["years"]["2014"]["status"] = "official_verified"
    path = tmp_path / "verification_report.json"
    _dump(path, report)
    res = och.verify_evidence(report_path=path)
    assert res["ok"] is False
    assert "saved verification report does not match recomputed report" in res["errors"]
