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
