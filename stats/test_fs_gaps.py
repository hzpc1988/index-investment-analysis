# -*- coding: utf-8 -*-
"""v403：缺失季度只对目标指数定向核查；未核实/查到记录不得冒充未披露。"""
import datetime as dt

import data_source
import fs_gaps


def test_missing_quarter_ends_lists_only_between_actual_reports():
    assert fs_gaps.missing_quarter_ends(dt.date(2025, 12, 31), dt.date(2026, 3, 31)) == []
    assert fs_gaps.missing_quarter_ends(dt.date(2025, 12, 31), dt.date(2026, 6, 30)) == [dt.date(2026, 3, 31)]
    assert fs_gaps.missing_quarter_ends(dt.date(2025, 6, 30), dt.date(2026, 6, 30)) == [
        dt.date(2025, 9, 30), dt.date(2025, 12, 31), dt.date(2026, 3, 31)]


class _FakeDS:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    def _call(self, url, body_of):
        body = body_of("fake-token")
        self.calls.append((url, body["stockCodes"], body["startDate"], body["endDate"]))
        if self.outcome == "no_data":
            raise data_source._NoData("empty")
        if self.outcome == "found":
            return {"data": [{"standardDate": "2026-03-31", "reportType": "quarterly_report"}]}
        raise RuntimeError("network down")


def test_verify_missing_quarter_no_data_confirmed_for_that_index_only():
    ds = _FakeDS("no_data")
    got = fs_gaps.verify_missing_quarters(ds, "T00001", "cn", ["2026-03-31"],
                                          fs_table_type="hybrid")
    assert got["verified"] == ["2026-03-31"] and got["all_verified"] is True
    assert ds.calls and ds.calls[0][1] == ["T00001"]
    assert ds.calls[0][2] == "2026-01-01" and ds.calls[0][3] == "2026-03-31"


def test_verify_missing_quarter_found_or_error_never_claims_undisclosed():
    found = fs_gaps.verify_missing_quarters(_FakeDS("found"), "T00002", "cn",
                                            ["2026-03-31"], fs_table_type="hybrid")
    assert found["verified"] == [] and found["found"] and found["all_verified"] is False
    err = fs_gaps.verify_missing_quarters(_FakeDS("error"), "T00003", "cn",
                                          ["2026-03-31"], fs_table_type="hybrid")
    assert err["verified"] == [] and err["unverified"] and err["all_verified"] is False
    assert len(err["unverified"]) == 1


def _valid_row(period="2026-03-31", report_type="first_quarterly_report"):
    return {"stockCode": "T1", "date": period + "T00:00:00+08:00",
            "standardDate": period + "T00:00:00+08:00",
            "reportDate": "2026-04-30T00:00:00+08:00", "reportType": report_type,
            "q": {"ps": {"npatshaoehopc": {"ttm": 110.0}, "toi": {"ttm": 330.0}},
                  "bs": {"tetshaoehopc": {"t": 210.0}}}}


def test_b_valid_record_is_backfilled_and_recomputed():
    import contracts
    class DS2:
        def __init__(self): self.calls = []
        def _call(self, url, body_of):
            b = body_of("fake")
            self.calls.append(b["endDate"])
            if b["endDate"] == "2026-03-31":
                return {"data": [_valid_row()]}
            raise data_source._NoData("empty")
    fin = [
        contracts.FinPoint(period=dt.date(2025, 12, 31), visible_from=dt.date(2026, 4, 25),
                           np_ttm=100.0, equity=200.0, revenue_ttm=300.0,
                           report_type="annual_report"),
        contracts.FinPoint(period=dt.date(2026, 6, 30), visible_from=dt.date(2026, 8, 25),
                           np_ttm=120.0, equity=220.0, revenue_ttm=330.0,
                           report_type="interim_report"),
    ]
    ds = DS2()
    merged, results = fs_gaps.resolve_financial_gaps(
        ds, "T1", "cn", fin, fs_table_type="hybrid",
        metrics=["q.ps.npatshaoehopc.ttm", "q.bs.tetshaoehopc.t", "q.ps.toi.ttm"],
        as_of=dt.date(2026, 12, 17))
    assert [p.period for p in merged] == [dt.date(2025, 12, 31), dt.date(2026, 3, 31),
                                         dt.date(2026, 6, 30)]
    assert results["2026-03-31"]["state"] == "B"
    assert results["2026-03-31"]["usable_rows"][0]["standardDate"].startswith("2026-03-31")


def test_c_empty_record_and_h_core_gap_and_g_anomaly():
    import contracts
    class DS3:
        def __init__(self, mode): self.mode = mode
        def _call(self, url, body_of):
            if self.mode == "core":
                raise data_source._NoData("empty")
            return {"data": [{"standardDate": "2026-03-31T00:00:00+08:00",
                              "date": "2026-03-31T00:00:00+08:00",
                              "reportDate": "2026-04-30T00:00:00+08:00",
                              "reportType": "first_quarterly_report", "q": {}}]}
    c = fs_gaps.verify_missing_quarters(DS3("empty"), "T2", "cn", ["2026-03-31"],
                                        fs_table_type="hybrid", as_of=dt.date(2026, 12, 17))
    assert c["results"]["2026-03-31"]["state"] == "C"
    assert c["verified"] == [] and c["all_verified"] is False
    assert len(c["found"]) == 1 and len(c["unverified"]) == 0
    h = fs_gaps.verify_missing_quarters(DS3("core"), "T3", "cn", ["2026-06-30"],
                                        fs_table_type="hybrid", as_of=dt.date(2026, 12, 17))
    assert h["results"]["2026-06-30"]["state"] == "H"
    assert h["verified"] == [] and h["all_verified"] is False
    assert any(x["period"] == "2026-06-30" and x["state"] == "H" for x in h["found"])
    fin = [
        contracts.FinPoint(period=dt.date(2025, 6, 30), visible_from=dt.date(2025, 8, 1),
                           np_ttm=800.0, equity=400.0, revenue_ttm=700.0),
        contracts.FinPoint(period=dt.date(2025, 12, 31), visible_from=dt.date(2026, 6, 1),
                           np_ttm=220.0, equity=130.0, revenue_ttm=240.0),
        contracts.FinPoint(period=dt.date(2026, 6, 30), visible_from=dt.date(2026, 11, 1),
                           np_ttm=-20.0, equity=131.0, revenue_ttm=43.0),
    ]
    anomalies = fs_gaps.detect_financial_anomalies(fin)
    assert set(anomalies) == {dt.date(2025, 12, 31), dt.date(2026, 6, 30)}


def test_third_quarterly_report_real_spelling_is_usable():
    from contracts import FinPoint
    row = _valid_row("2026-09-30", "third_quarterly_report")
    row["reportDate"] = "2026-10-30T00:00:00+08:00"
    pt, why = fs_gaps._usable_point(row, dt.date(2026, 9, 30),
                                    dt.date(2026, 12, 17), "T1")
    assert isinstance(pt, FinPoint) and why == ""


def test_g_detector_uses_earliest_visible_version_for_duplicate_periods():
    import contracts
    def pt(period, vis, v):
        return contracts.FinPoint(period=period, visible_from=vis,
                                  np_ttm=v, equity=v, revenue_ttm=v)
    fin = [
        pt(dt.date(2025, 9, 30), dt.date(2025, 11, 1), 110.0),
        pt(dt.date(2025, 12, 31), dt.date(2026, 3, 1), 20.0),   # earliest
        pt(dt.date(2025, 12, 31), dt.date(2026, 6, 1), 120.0),  # later restatement
        pt(dt.date(2026, 3, 31), dt.date(2026, 5, 1), 130.0),
    ]
    flagged = fs_gaps.detect_financial_anomalies(fin)
    assert dt.date(2025, 12, 31) in flagged and dt.date(2026, 3, 31) in flagged
