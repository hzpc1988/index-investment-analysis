# -*- coding: utf-8 -*-
"""v480：财务原值字段按 area 切换的针对性回归。

覆盖：CN/HK/US 字段映射差异、旧字段不再用于对应市场、生产请求/归一化、
fs_gaps 定向请求、独立 oracle（returns / ext / single）与生产一致。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json

import pytest

import audit_oracle_ext as AX
import audit_oracle_returns as AOR
import calc_oracle as CO
import config
import contracts
import data_source
import financial_fields as FF
import fs_gaps
import screen
import single_oracle_ext as SOE
from stats import fundamentals as F


_ROW = {
    "standardDate": "2024-09-30",
    "reportDate": "2024-10-30",
    "reportType": "third_quarterly_report",
    "q": {
        "ps": {
            "npatoshopc": {"ttm": 111.0},
            "npatshaoehopc": {"ttm": 999.0},
            "toi": {"ttm": 555.0},
        },
        "bs": {
            "tetoshopc": {"t": 222.0},
            "tetshaoehopc": {"t": 888.0},
            "toe": {"t": 777.0},
        },
    },
}


def _canonical_sha(obj) -> str:
    return hashlib.sha256(json.dumps(
        obj, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def test_area_field_mapping_and_metric_lists():
    assert FF.paths_for("cn", "PE") == ("q.ps.npatoshopc.ttm",)
    assert FF.paths_for("cn", "PB") == ("q.bs.tetoshopc.t",)
    assert FF.paths_for("hk", "PE") == ("q.ps.npatoshopc.ttm",)
    assert FF.paths_for("hk", "PB") == ("q.bs.tetshaoehopc.t",)
    assert FF.paths_for("us", "PE") == ("q.ps.npatshaoehopc.ttm",)
    assert FF.paths_for("us", "PB") == ("q.bs.tetshaoehopc.t", "q.bs.toe.t")
    assert FF.fin_metrics("cn") == (
        "q.ps.npatoshopc.ttm", "q.bs.tetoshopc.t", "q.ps.toi.ttm")
    assert FF.fin_metrics("hk") == (
        "q.ps.npatoshopc.ttm", "q.bs.tetshaoehopc.t", "q.ps.toi.ttm")
    assert FF.fin_metrics("us") == (
        "q.ps.npatshaoehopc.ttm", "q.bs.tetshaoehopc.t",
        "q.bs.toe.t", "q.ps.toi.ttm")

    # 旧 A/港字段不在对应市场白名单/请求清单中；A/港不请求 toe。
    for area in ("cn", "hk"):
        ms = FF.fin_metrics(area)
        assert "q.ps.npatshaoehopc.ttm" not in ms
        assert "q.bs.toe.t" not in ms
    assert "q.bs.tetshaoehopc.t" not in FF.fin_metrics("cn")
    assert "q.bs.tetoshopc.t" not in FF.fin_metrics("hk")

    for area in FF.AREAS:
        assert config.route_of(area).fin_metrics == FF.fin_metrics(area)
        assert contracts.ALLOWED_FIN_BY_AREA[area] == frozenset(FF.fin_metrics(area))
    with pytest.raises(ValueError):
        FF.fin_metrics("")


def test_normalize_fin_selects_by_area_and_ignores_old_fields():
    cn, _ = contracts.normalize_fin([_ROW], code="000300", area="cn")
    hk, _ = contracts.normalize_fin([_ROW], code="HSI", area="hk")
    us, _ = contracts.normalize_fin([_ROW], code=".INX", area="us")
    assert (cn[0].np_ttm, cn[0].equity, cn[0].revenue_ttm) == (111.0, 222.0, 555.0)
    assert (hk[0].np_ttm, hk[0].equity, hk[0].revenue_ttm) == (111.0, 888.0, 555.0)
    assert (us[0].np_ttm, us[0].equity, us[0].revenue_ttm) == (999.0, 888.0, 555.0)
    assert cn[0].raw["equity_field"] == "q.bs.tetoshopc.t"
    assert hk[0].raw["equity_field"] == "q.bs.tetshaoehopc.t"
    assert us[0].raw["equity_field"] == "q.bs.tetshaoehopc.t"
    assert not any(p.raw.get("has_us_fallback") for p in cn + hk)

    only_old = {**_ROW, "q": {
        "ps": {"npatshaoehopc": {"ttm": 999.0}},
        "bs": {"tetshaoehopc": {"t": 888.0}},
    }}
    assert contracts.normalize_fin([only_old], code="000300", area="cn")[0] == []
    # 港股 PB 正确字段本身就是 tetshaoehopc.t（宽口径）；旧 PE 字段仍不得被读取。
    hk_old, _ = contracts.normalize_fin([only_old], code="HSI", area="hk")
    assert (hk_old[0].np_ttm, hk_old[0].equity, hk_old[0].revenue_ttm) == (
        None, 888.0, None)
    us_old, _ = contracts.normalize_fin([only_old], code=".INX", area="us")
    assert (us_old[0].np_ttm, us_old[0].equity) == (999.0, 888.0)

    only_cn_new = {**_ROW, "q": {
        "ps": {"npatoshopc": {"ttm": 111.0}},
        "bs": {"tetoshopc": {"t": 222.0}},
    }}
    assert contracts.normalize_fin([only_cn_new], code=".INX", area="us")[0] == []
    hk_new, _ = contracts.normalize_fin([only_cn_new], code="HSI", area="hk")
    # 港股的 PE 与 A 股同字段；A 股专属 PB 字段不得被港股读取。
    assert (hk_new[0].np_ttm, hk_new[0].equity, hk_new[0].revenue_ttm) == (
        111.0, None, None)

    # 美股受控 toe 回退仅保留给 US；A/港仍不读取 toe。
    only_toe = {**_ROW, "q": {"bs": {"toe": {"t": 777.0}}}}
    assert contracts.normalize_fin([only_toe], code="000300", area="cn")[0] == []
    assert contracts.normalize_fin([only_toe], code="HSI", area="hk")[0] == []
    us_toe, _ = contracts.normalize_fin([only_toe], code=".INX", area="us")
    assert us_toe[0].equity == 777.0
    assert us_toe[0].raw["has_us_fallback"] is True


def test_production_fetch_requests_area_metrics_and_normalizes(monkeypatch):
    captured = []
    dummy = "".join(("t", "e", "s", "t", "-", "t", "o", "k", "e", "n"))

    def make_ds(area):
        ds = data_source.DataSource(token=dummy, use_cache=False,
                                    allow_degraded=False)

        def fake_call(url, body_of):
            body = body_of(dummy)
            captured.append((area, url, list(body["metricsList"])))
            return {"data": [dict(_ROW)]}

        monkeypatch.setattr(ds, "_call", fake_call)
        return ds

    for area, code, expect in (
        ("cn", "000300", (111.0, 222.0, 555.0)),
        ("hk", "HSI", (111.0, 888.0, 555.0)),
        ("us", ".INX", (999.0, 888.0, 555.0)),
    ):
        res = make_ds(area).fetch_fs(
            code, dt.date(2024, 1, 1), dt.date(2024, 12, 31),
            area=area, fs_table_type="non_financial")
        assert res.ok, res.reason
        assert (res.fin[0].np_ttm, res.fin[0].equity,
                res.fin[0].revenue_ttm) == expect
    assert [c[2] for c in captured] == [
        list(FF.fin_metrics("cn")), list(FF.fin_metrics("hk")),
        list(FF.fin_metrics("us"))]


def test_fs_gaps_requests_area_metrics_and_oracles_agree(tmp_path, monkeypatch):
    monkeypatch.setattr(fs_gaps, "LEDGER_DIR", tmp_path / "fs_gaps")
    fs_gaps._CACHE.clear()
    try:
        for area, code in (("cn", "000300"), ("hk", "HSI"), ("us", ".INX")):
            seen = []

            class _DS:
                def _call(self, url, body_of):
                    body = body_of("tok")
                    seen.append(list(body["metricsList"]))
                    return {"data": [dict(_ROW)]}

            got = fs_gaps.verify_missing_quarters(
                _DS(), code, area, ["2024-09-30"],
                fs_table_type="non_financial", as_of=dt.date(2024, 12, 31))
            assert seen == [list(FF.fin_metrics(area))], area
            res = got["results"]["2024-09-30"]
            assert res["state"] == "B", (area, res)
            raw_sha = res["raw_sha256"]

            want_id = SOE._expected_gap_evidence_id(
                area=area, code=code, subtype="non_financial",
                iso="2024-09-30", cutoff_iso="2024-12-31", state="B",
                raw_sha256=raw_sha)
            assert res["evidence_id"] == want_id, area

            derived = AOR._derive_gap_result(
                "2024-09-30",
                {"outcome": "rows", "rows": [dict(_ROW)],
                 "raw_rows": 1, "raw_sha256": raw_sha},
                code=code, area=area, subtype="non_financial",
                metrics=list(FF.fin_metrics(area)),
                asof_iso="2024-12-31",
                url="https://open.lixinger.com/api/cn/index/fs/non_financial")
            assert derived["state"] == "B", area
            assert derived["evidence_id"] == want_id, area

            cand = AOR._candidate_row(dict(_ROW), area=area)
            assert cand is not None
            parsed = SOE._parse_fs_row(
                dict(_ROW), period_iso="2024-09-30",
                cutoff_iso="2024-12-31", area=area)
            points, _ = contracts.normalize_fin(
                [dict(_ROW)], code=code, area=area)
            assert parsed is not None and points
            assert (cand["np_ttm"], cand["equity"], cand["revenue_ttm"]) == (
                parsed["np_ttm"], parsed["equity"], parsed["revenue_ttm"]) == (
                points[0].np_ttm, points[0].equity, points[0].revenue_ttm)
    finally:
        fs_gaps._CACHE.clear()


def test_independent_oracles_use_same_field_mapping_for_cached_rows(tmp_path):
    root = tmp_path
    for area, code, expect in (
        ("cn", "000300", (111.0, 222.0, 555.0)),
        ("hk", "HSI", (111.0, 888.0, 555.0)),
        ("us", ".INX", (999.0, 888.0, 555.0)),
    ):
        d = root / "cache" / "fs" / area
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{code}.json").write_text(
            json.dumps({"data": [dict(_ROW)]}, ensure_ascii=False),
            encoding="utf-8")
        pts = AOR._normalize_fs_rows(root, area, code)
        assert len(pts) == 1
        assert (pts[0]["np_ttm"], pts[0]["equity"],
                pts[0]["revenue_ttm"]) == expect


def test_oracles_and_report_labels_are_shared_and_neutral():
    assert F.FIN_FIELDS == (
        ("np_ttm", "净利润TTM"), ("equity", "净资产"),
        ("revenue_ttm", "营业总收入TTM"))
    assert SOE.FIN_LABELS == {
        FF.INTERNAL_FIELDS[m]: FF.METRIC_LABELS[m] for m in FF.METRICS}
    assert AX.C6_LABELS == FF.METRIC_LABELS
    assert {m: (fld, label) for m, (fld, label) in AOR._C6_FIELDS.items()} == {
        "PE": ("np_ttm", "净利润TTM"), "PB": ("equity", "净资产"),
        "PS": ("revenue_ttm", "营业总收入TTM")}
    for label in FF.METRIC_LABELS.values():
        assert "归母" not in label

    fin = [
        contracts.FinPoint(period=dt.date(2026, 3, 31),
                           visible_from=dt.date(2026, 4, 30),
                           np_ttm=100.0, equity=200.0, revenue_ttm=300.0),
        contracts.FinPoint(period=dt.date(2026, 6, 30),
                           visible_from=dt.date(2026, 8, 25),
                           np_ttm=120.0, equity=220.0, revenue_ttm=330.0),
    ]
    got = screen.c5_financial_growth(
        fin, ["PE", "PB", "PS"], as_of=dt.date(2026, 12, 17))
    assert got["passed"] is True
    assert got["parts"]["PE"].startswith("净利润TTM：")
    assert got["parts"]["PB"].startswith("净资产：")
    assert "归母" not in got["detail"]

    missing = [
        contracts.FinPoint(period=dt.date(2025, 12, 31),
                           visible_from=dt.date(2026, 4, 25),
                           np_ttm=100.0, equity=None, revenue_ttm=300.0),
        contracts.FinPoint(period=dt.date(2026, 3, 31),
                           visible_from=dt.date(2026, 4, 30),
                           np_ttm=90.0, equity=None, revenue_ttm=330.0),
    ]
    unjudged = screen.c5_financial_growth(
        missing, ["PB"], as_of=dt.date(2026, 12, 17), area="hk")
    assert unjudged["status"] == "unjudged"
    assert unjudged["reason"] == CO.C5_REASON_MISSING_PARENT_EQUITY
    assert unjudged["parts"] == {"PB": CO.C5_REASON_MISSING_PARENT_EQUITY}
    assert "归母净资产" not in unjudged["detail"]
