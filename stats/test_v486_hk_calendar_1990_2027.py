# -*- coding: utf-8 -*-
"""v486: HK 1990-2027 official calendar, evidence basis and fallback removal."""
from __future__ import annotations

import copy
import datetime as dt
import json
import pathlib

import pytest

import build_hk_calendar
import distribution
import etf_data
import hk_official_calendar as hkc
import valuation_window as vw

REPO = pathlib.Path(__file__).resolve().parents[1]
EVID = REPO / "official_evidence" / "calendar_history"


def _empty_counts() -> dict:
    return {m: {} for m in ("PE", "PB", "PS")}


def _add(counts: dict, day: dt.date, area: str) -> None:
    for metric in ("PE", "PB", "PS"):
        counts[metric].setdefault(day, {
            "cn": [0, 0, 0, 0, 0], "hk": [0, 0, 0, 0, 0], "us": [0, 0, 0, 0, 0],
        })[area][0] += 1


def test_manifest_evidence_basis_and_schema() -> None:
    manifest = json.loads((EVID / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema"] == "iia-official-calendar-history/2"
    assert manifest["coverage"]["hk"] == {"first_year": 1990, "last_year": 2027}
    assert manifest["policy"]["hk_production_unavailable_years"] == []
    assert manifest["policy"]["hk_pending_hsi_repair_years"] == []
    for year in range(1990, 2028):
        rec = manifest["years"]["hk"][str(year)]
        assert rec["daily_open_days_verified"] is (year in list(range(1990, 2012)) + [2014])
        expected_basis = (
            "official_daily_record"
            if year in list(range(1990, 2012)) + [2014]
            else "official_annual_schedule"
        )
        assert rec["evidence_basis"] == expected_basis
        assert rec["evidence_complete"] is (expected_basis == "official_annual_schedule")


def test_aoi_corrections_1995_digest_and_1998_fix() -> None:
    manifest = json.loads((EVID / "manifest.json").read_text(encoding="utf-8"))
    sources = {s["id"]: s for s in manifest["sources"]}
    corrections = {
        (c["raw_date"], c["corrected_date"])
        for s in sources.values() if s.get("market") == "hk"
        for c in (s.get("date_corrections") or [])
    }
    assert corrections == {
        ("1994/01/09", "1994-09-09"),
        ("1985/03/27", "1995-03-27"),
        ("1987/06/28", "1995-03-28"),
        ("1985/03/29", "1995-03-29"),
        ("1997/11/17", "1997-11-27"),
    }
    digest = (EVID / "text" / "hk" / "hk_monthly_digest_1995_04.txt").read_text(encoding="utf-8")
    for value in ("4 181.69", "4 232.31", "4 211.45"):
        assert value in digest
    hk1998 = manifest["years"]["hk"]["1998"]["official_open_days"]
    assert "1998-10-05" in hk1998
    assert "1998-10-06" not in hk1998
    assert "1995-03-27" in manifest["years"]["hk"]["1995"]["official_open_days"]
    assert "1995-03-28" in manifest["years"]["hk"]["1995"]["official_open_days"]
    assert "1995-03-29" in manifest["years"]["hk"]["1995"]["official_open_days"]


def test_build_calendar_invariants() -> None:
    obj = build_hk_calendar.build_calendar()
    assert obj["coverage_start"] == "1990-01-01"
    assert obj["coverage_end"] == "2027-12-31"
    assert len(obj["sessions"]) == 13879
    assert sum(1 for s in obj["sessions"] if s["is_open"]) == 9380
    assert obj["official_verified_years"] == [2012, 2013] + list(range(2015, 2028))
    assert obj["evidence_partial_years"] == list(range(1990, 2012)) + [2014]
    assert obj["daily_open_days_verified_years"] == list(range(1990, 2012)) + [2014]
    assert obj["evidence_manifest_canonical_sha256"]
    sessions = obj["sessions"]
    assert all(
        (s["session_type"] == "full") == s["is_open"]
        for s in sessions
    )


def test_production_hk_gate_and_coverage_have_no_hsi_fallback() -> None:
    assert vw.market_open_state("hk", dt.date(1990, 1, 1)) == (False, "hk_official_history")
    assert vw.market_open_state("hk", dt.date(1990, 1, 2)) == (True, "hk_official_history")
    assert vw.market_open_state("hk", dt.date(1998, 10, 5)) == (True, "hk_official_history")
    assert vw.market_open_state("hk", dt.date(1998, 10, 6)) == (False, "hk_official_history")
    assert vw.market_open_state("hk", dt.date(2020, 1, 2)) == (True, "hk_official_history")
    assert vw.market_open_state("hk", dt.date(2027, 12, 31)) == (True, "hk_official_history")
    assert vw.market_open_state("hk", dt.date(2028, 1, 3)) == (None, "uncovered")
    cov = vw.market_open_coverage()["hk"]
    assert "exchange_calendar" not in cov
    assert "exchange_source" not in cov
    assert "benchmark_evidence" not in cov
    assert cov["official_history_calendar"]["coverage"] == ["1990-01-01", "2027-12-31"]
    assert "hk" not in etf_data._MARKET_BENCHMARKS
    assert "hk" not in etf_data._PROBE_CODES
    assert etf_data.probe_market_last_trading_day("hk", dt.date(2026, 12, 30)) is None


def test_register_benchmark_open_ignores_hk_observation_dates() -> None:
    old = dict(vw._BENCHMARK_OPEN)
    try:
        vw._BENCHMARK_OPEN.pop("hk", None)
        vw.register_benchmark_open({
            "hk": {"code": "HSI", "name": "恒生指数",
                   "dates": [dt.date(1998, 10, 6), dt.date(2028, 1, 3)]},
        })
        assert "hk" not in vw._BENCHMARK_OPEN
        assert vw.market_open_state("hk", dt.date(1998, 10, 6))[0] is False
        assert vw.market_open_state("hk", dt.date(2028, 1, 3))[0] is None
    finally:
        vw._BENCHMARK_OPEN.clear()
        vw._BENCHMARK_OPEN.update(old)


def test_resolve_expected_and_trading_window_are_official_only() -> None:
    assert etf_data.resolve_target_date(
        "hk", dt.date(1998, 10, 6), dates=[dt.date(1998, 10, 6)]
    ) == dt.date(1998, 10, 5)
    assert etf_data.expected_trade_date(
        "hk", dt.date(1998, 10, 6), dates=[dt.date(1998, 10, 6)]
    ) == dt.date(1998, 10, 5)
    assert etf_data.resolve_target_date("hk", None, today=dt.date(2026, 12, 25)) == dt.date(2026, 12, 24)
    assert etf_data.resolve_target_date("hk", None, today=dt.date(2027, 12, 31)) == dt.date(2027, 12, 31)
    assert vw.trading_window("hk", dt.date(1990, 1, 2)) == [dt.date(1990, 1, 2)]
    assert vw.trading_window("hk", dt.date(1998, 10, 7)) == [
        dt.date(1998, 10, 7), dt.date(1998, 10, 5), dt.date(1998, 9, 30),
    ]
    assert vw.trading_window("hk", dt.date(2027, 12, 31)) == [
        dt.date(2027, 12, 31), dt.date(2027, 12, 30), dt.date(2027, 12, 29),
    ]
    for bad in (dt.date(1990, 1, 1), dt.date(2028, 1, 3)):
        with pytest.raises(hkc.HKCalendarUncovered):
            vw.trading_window("hk", bad)
    for target in (dt.date(1990, 1, 1), dt.date(2028, 1, 3)):
        with pytest.raises(hkc.HKCalendarUncovered):
            etf_data.resolve_target_date("hk", target, dates=[target])
        with pytest.raises(hkc.HKCalendarUncovered):
            etf_data.expected_trade_date("hk", target, dates=[target])
    with pytest.raises(hkc.HKCalendarUncovered):
        etf_data.resolve_target_date(
            "hk", None, today=dt.date(2028, 1, 3),
            dates=[dt.date(2027, 12, 31)],
        )


def test_distribution_stats_gate_uses_official_hk_calendar() -> None:
    counts = _empty_counts()
    for day in (dt.date(2026, 12, 24), dt.date(2026, 12, 25)):
        _add(counts, day, "cn")
        _add(counts, day, "hk")
    out = distribution.compute_stats_days(counts)
    # HK is officially closed on 2026-12-25; 2026-12-24 is the latest common open day.
    assert out["latest_stats_day"] == "2026-12-24"
    assert out["stats_day_status"] == "unified"
