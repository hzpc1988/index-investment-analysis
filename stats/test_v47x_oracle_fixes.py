# -*- coding: utf-8 -*-
"""v47x：单指数 P0 oracle 审查发现修复的硬回归。

覆盖 B4 回测适用性/策略参数固化、B5 B 类回填资格与证据校验、M1 核心估值非空、
M2 coverage 随实际断言变化、L2 含 0 原列分位门控，以及 rev_oracle_repro.py
中的两条联合篡改绕过。
"""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import math
import random

import pytest

import audit_oracle as AO
import fs_gaps
import financial_fields
import single_oracle_ext as A
from stats import backtest as bt_mod
from stats import percentile as pct_mod


GAP_METRICS = financial_fields.fin_metrics("cn")


def _business_days(n: int) -> list[str]:
    out: list[str] = []
    day = dt.date(2024, 1, 1)
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day.isoformat())
        day += dt.timedelta(days=1)
    return out


def _rows(n: int = 120) -> list[dict]:
    rows: list[dict] = []
    for i, iso in enumerate(_business_days(n)):
        pe = 12.0 + 8.0 * math.sin(2 * math.pi * (i - 20) / 90.0)
        pb = 1.8 + 1.0 * math.sin(2 * math.pi * (i - 30) / 90.0)
        ps = 2.0 + 1.0 * math.sin(2 * math.pi * (i - 40) / 90.0)
        cp = 100.0 + 10.0 * math.sin(i / 15.0)
        rows.append({"date": iso, "cp": cp, "r_cp": cp * 1.02,
                     "pe": pe, "pb": pb, "ps": ps, "dyr": 2.0})
    return rows


def _freeze(rows: list[dict], *, fin_raw: list[dict] | None = None,
            fin_used: list[dict] | None = None,
            gap_results: dict | None = None,
            fs_table_type: str | None = None) -> dict:
    as_of = rows[-1]["date"]
    return A.build_inputs(
        area="cn", code="000300", as_of=as_of, cutoff=as_of, daily=rows,
        fin_raw=[] if fin_raw is None else fin_raw,
        fin_used=[] if fin_used is None else fin_used,
        gap_results={} if gap_results is None else gap_results,
        fs_table_type=fs_table_type,
    )


def _manifest(inp: dict, *, fin: dict | None = None) -> dict:
    daily = inp["daily"]
    latest = {
        "PE": A._last_present(daily["pe"]),
        "PB": A._last_present(daily["pb"]),
        "PS": A._last_present(daily["ps"]),
        "DYR": A._last_present(daily["dyr"]),
        "cp": A._last_present(daily["cp"]),
        "pct": {}, "pct_history_sha256": {},
    }
    for metric, key in (("PE", "pe"), ("PB", "pb"), ("PS", "ps")):
        hist = AO.full_valuation_percentiles_missing(daily[key])
        latest["pct"][metric] = A._last_present(hist)
        latest["pct_history_sha256"][metric] = A.pct_history_digest(hist)
    manifest = {"latest": latest, "fin": {} if fin is None else fin,
                "backtest": {}}
    if len(daily["dates"]) >= A.BT_MIN_DAYS + 1:
        for metric in A.BT_PRODUCTION_METRICS:
            rep = A.replay_backtest(daily, metric, inp["backtest"])
            manifest["backtest"][metric] = {f: rep[f] for f in A.BT_FIELDS}
    return manifest


def _check(rep: dict, cid: str) -> dict:
    return next(c for c in rep["checks"] if c["id"] == cid)


def _item(rep: dict, cid: str) -> dict:
    return next(it for it in rep["coverage"]["items"] if it["id"] == cid)


def _sha(obj) -> str:
    return hashlib.sha256(
        json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _gap_evidence_id(*, area: str, code: str, subtype: str, iso: str,
                     cutoff: str, state: str, raw_sha256: str) -> str:
    key = (code, area, subtype, iso, GAP_METRICS, cutoff)
    return hashlib.sha256(
        f"{key}|{state}|{raw_sha256}".encode("utf-8")).hexdigest()[:16]


def _fin_point(period: str, visible: str, np: float, eq: float, rev: float,
               report_type: str) -> dict:
    return {"period": period, "visible_from": visible,
            "report_type": report_type, "np_ttm": np, "equity": eq,
            "revenue_ttm": rev}


def _gap_row(report_type: str = "third_quarterly_report") -> dict:
    return {
        "standardDate": "2019-09-30", "reportDate": "2019-10-30",
        "reportType": report_type,
        "q": {"ps": {"npatoshopc": {"ttm": 120.0},
                     "toi": {"ttm": 220.0}},
              "bs": {"tetoshopc": {"t": 540.0}}},
    }


def _finance_bundle(n: int = 120, *, report_type: str | None = "third_quarterly_report"
                    ) -> tuple[dict, dict]:
    rows = _rows(n)
    as_of = rows[-1]["date"]
    q1 = _fin_point("2019-03-31", "2019-04-30", 100.0, 500.0, 200.0,
                    "first_quarterly_report")
    q2 = _fin_point("2019-06-30", "2019-07-30", 110.0, 520.0, 210.0,
                    "interim_report")
    q3 = _fin_point("2019-09-30", "2019-10-30", 120.0, 540.0, 220.0,
                    "third_quarterly_report")
    q4 = _fin_point("2019-12-31", "2020-01-30", 130.0, 560.0, 230.0,
                    "annual_report")
    gaps: dict = {}
    if report_type is None:
        raw = [q1, q2, q3, q4]
        used = list(raw)
    else:
        raw = [q1, q2, q4]
        row = _gap_row(report_type)
        response = {"code": 1, "message": "ok", "data": [row]}
        raw_sha = _sha(response)
        gaps["2019-09-30"] = {
            "state": "B", "detail": "有效定期报告原版",
            "usable_rows": [row], "report_type": report_type,
            "report_date": "2019-10-30", "raw_rows": 1,
            "raw_sha256": raw_sha, "raw_response": response,
            "evidence_id": _gap_evidence_id(
                area="cn", code="000300", subtype="non_financial",
                iso="2019-09-30", cutoff=as_of, state="B",
                raw_sha256=raw_sha),
        }
        parsed = A._parse_fs_row(row, period_iso="2019-09-30",
                                 cutoff_iso=as_of)
        if parsed is None:
            # 模拟攻击者仍把伪造行对应的财务点塞进 used_points；输入结构本身合法，
            # 由 B 证据/回填核对负责拦截。
            parsed = {"period": "2019-09-30", "visible_from": "2019-10-30",
                      "report_type": report_type, "np_ttm": 120.0,
                      "equity": 540.0, "revenue_ttm": 220.0}
        used = raw + [parsed]
    inp = _freeze(rows, fin_raw=raw, fin_used=used, gap_results=gaps,
                  fs_table_type="non_financial")
    expected, _, _, _ = A._reconstruct_fin_points(inp["financial"], as_of)
    anomalies = set(A._detect_anomaly_periods(expected))
    quarters = A._fin_quarter_points(expected, anomalies,
                                     inp["financial"]["gap_results"])
    A._fin_add_percentiles(quarters)
    fin = A._fin_summaries(quarters) if quarters else {}
    return inp, _manifest(inp, fin=fin)


def test_backtest_applicability_and_policy_pinning() -> None:
    inp, manifest = _finance_bundle(report_type=None, n=120)
    base = A.evaluate(inp, manifest)
    assert base["ok"] is True, [c for c in base["checks"] if not c["ok"]]
    assert base["coverage"]["required"] == base["coverage"]["covered"] == 53
    assert base["coverage"]["not_applicable"] == 0

    # 旧绕过：enabled=false 或拉大 min_days + 清空回测 → 原实现 required29/ok=True。
    for key, value in (("enabled", False), ("min_days", 100000)):
        bad = copy.deepcopy(inp)
        bad["backtest"][key] = value
        bm = copy.deepcopy(manifest)
        bm["backtest"] = {}
        rep = A.evaluate(bad, bm)
        assert rep["ok"] is False, key
        assert _check(rep, "single.ext.inputs")["ok"] is False, key
        assert _item(rep, "oracle.inputs")["status"] == "uncovered", key
        assert rep["coverage"]["not_applicable"] == 0, key

    mutations = [
        ("bounds", lambda bt: bt.__setitem__("bounds", [1.0, 2.0, 3.0, 99.0])),
        ("zone_warmup", lambda bt: bt["zone_gate"].__setitem__("warmup", 1)),
        ("zone_low", lambda bt: bt["zone_gate"].__setitem__("low", 0.40)),
        ("zone_high", lambda bt: bt["zone_gate"].__setitem__("high", 0.60)),
        ("metrics_short", lambda bt: bt.__setitem__("metrics", ["PE"])),
        ("metrics_extra", lambda bt: bt.__setitem__("metrics", ["PE", "PB", "PS", "DYR"])),
        ("buy_max", lambda bt: bt.__setitem__("buy_max", 99.0)),
        ("sell_min", lambda bt: bt.__setitem__("sell_min", -1.0)),
        ("strategy", lambda bt: bt["strategy"].__setitem__("terminal", "不加入期末市值")),
        ("extra_invert", lambda bt: bt.__setitem__("invert", ["PE"])),
    ]
    for name, mutate in mutations:
        bad = copy.deepcopy(inp)
        mutate(bad["backtest"])
        rep = A.evaluate(bad, manifest)
        assert rep["ok"] is False, name
        assert _check(rep, "single.ext.inputs")["ok"] is False, name

    # 只有生产固定门槛以下（100日）才允许回测 N/A；仍不接受自报禁用。
    short_inp, short_manifest = _finance_bundle(report_type=None, n=100)
    short = A.evaluate(short_inp, short_manifest)
    assert short["ok"] is True, [c for c in short["checks"] if not c["ok"]]
    assert short["coverage"]["required"] == 29
    assert short["coverage"]["covered"] == 29
    assert short["coverage"]["not_applicable"] == 24
    disabled_short = copy.deepcopy(short_inp)
    disabled_short["backtest"]["enabled"] = False
    assert A.evaluate(disabled_short, short_manifest)["ok"] is False


def test_rev_oracle_repro_bypasses_now_fail() -> None:
    inp, manifest = _finance_bundle(report_type=None, n=120)
    disabled = copy.deepcopy(inp)
    disabled["backtest"]["enabled"] = False
    empty_bt = copy.deepcopy(manifest)
    empty_bt["backtest"] = {}
    rep = A.evaluate(disabled, empty_bt)
    assert rep["ok"] is False
    assert _check(rep, "single.ext.inputs")["ok"] is False

    forged, forged_manifest = _finance_bundle(report_type="bogus_report")
    rep2 = A.evaluate(forged, forged_manifest)
    assert rep2["ok"] is False
    assert _check(rep2, "single.ext.fin.gap_backfill")["ok"] is False
    assert _item(rep2, "fin.gap_backfill")["status"] == "uncovered"


def test_custom_bounds_are_rejected_even_when_backtest_numbers_are_consistent() -> None:
    inp, manifest = _finance_bundle(report_type=None, n=120)
    custom = copy.deepcopy(inp)
    custom["backtest"]["bounds"] = [10.0, 30.0, 70.0, 90.0]
    # 用自定义边界重算出“自洽”的 manifest，证明不是数值对不上，而是策略不允许被改写。
    for metric in A.BT_PRODUCTION_METRICS:
        rep = A.replay_backtest(custom["daily"], metric, custom["backtest"])
        manifest["backtest"][metric] = {f: rep[f] for f in A.BT_FIELDS}
    result = A.evaluate(custom, manifest)
    assert result["ok"] is False
    assert _check(result, "single.ext.inputs")["ok"] is False
    issues = _check(result, "single.ext.inputs")["issues"]
    assert any("backtest.bounds" in msg for msg in issues), issues


def _row_for_type(period: str, report_type: str) -> dict:
    p = dt.date.fromisoformat(period)
    return {
        "standardDate": period,
        "reportDate": (p + dt.timedelta(days=35)).isoformat(),
        "reportType": report_type,
        "q": {"ps": {"npatoshopc": {"ttm": 120.0}, "toi": {"ttm": 220.0}},
              "bs": {"tetoshopc": {"t": 540.0}}},
    }


@pytest.mark.parametrize("period,report_type", [
    ("2020-03-31", "first_quarterly_report"),
    ("2020-03-31", "first_quarter_report"),
    ("2020-03-31", "quarterly_report"),
    ("2020-06-30", "interim_report"),
    ("2020-06-30", "semiannual_report"),
    ("2020-06-30", "quarterly_report"),
    ("2020-09-30", "third_quarterly_report"),
    ("2020-09-30", "third_quarter_report"),
    ("2020-09-30", "quarterly_report"),
    ("2020-12-31", "annual_report"),
    ("2020-12-31", "quarterly_report"),
])
def test_report_type_whitelist_accepts_production_types(period: str,
                                                        report_type: str) -> None:
    row = _row_for_type(period, report_type)
    assert A._parse_fs_row(row, period_iso=period,
                           cutoff_iso="2024-12-31") is not None


@pytest.mark.parametrize("period,report_type", [
    ("2020-03-31", "annual_report"),
    ("2020-06-30", "first_quarterly_report"),
    ("2020-09-30", "interim_report"),
    ("2020-12-31", "third_quarterly_report"),
    ("2020-09-30", ""),
    ("2020-09-30", None),
])
def test_report_type_whitelist_rejects_wrong_or_missing(period: str,
                                                        report_type) -> None:
    assert A._parse_fs_row(_row_for_type(period, report_type), period_iso=period,
                           cutoff_iso="2024-12-31") is None


def test_b_gap_backfill_envelope_tamper_detection() -> None:
    inp, manifest = _finance_bundle()
    base = A.evaluate(inp, manifest)
    assert base["ok"] is True, [c for c in base["checks"] if not c["ok"]]
    assert _item(base, "fin.gap_backfill")["status"] == "covered"

    no_response = copy.deepcopy(inp)
    no_response["financial"]["gap_results"]["2019-09-30"]["raw_response"] = None
    no_response_rep = A.evaluate(no_response, manifest)
    assert no_response_rep["ok"] is False
    assert _check(no_response_rep, "single.ext.fin.gap_backfill")["ok"] is False
    assert any("缺 raw_response" in msg for msg in
               _check(no_response_rep, "single.ext.fin.gap_backfill")["issues"])

    def gap(container: dict) -> dict:
        return container["financial"]["gap_results"]["2019-09-30"]

    cases = [
        ("raw_sha", lambda d: gap(d).__setitem__("raw_sha256", "0" * 64)),
        ("evidence", lambda d: gap(d).__setitem__("evidence_id", "0" * 16)),
        ("report_date", lambda d: gap(d).__setitem__("report_date", "2019-10-31")),
        ("report_type", lambda d: gap(d).__setitem__("report_type", "interim_report")),
        ("raw_rows", lambda d: gap(d).__setitem__("raw_rows", 0)),
        ("usable_rows", lambda d: gap(d).__setitem__("usable_rows", [])),
        ("raw_response", lambda d: gap(d).__setitem__(
            "raw_response", {"code": 1, "message": "ok", "data": []})),
        ("missing_evidence", lambda d: gap(d).pop("evidence_id")),
    ]
    for name, mutate in cases:
        bad = copy.deepcopy(inp)
        mutate(bad)
        rep = A.evaluate(bad, manifest)
        assert rep["ok"] is False, name
        assert _check(rep, "single.ext.fin.gap_backfill")["ok"] is False, name
        assert _item(rep, "fin.gap_backfill")["status"] == "uncovered", name

    # 完整 raw_response 下，含更早空壳的候选集必须重分类为 C，不能冒认后版 B。
    bad = copy.deepcopy(inp)
    g = gap(bad)
    earlier_empty = _row_for_type("2019-09-30", "third_quarterly_report")
    earlier_empty["reportDate"] = "2019-10-20"
    earlier_empty["q"] = {}
    g["raw_response"] = {"code": 1, "message": "ok",
                         "data": [earlier_empty, g["usable_rows"][0]]}
    g["raw_rows"] = 2
    new_sha = _sha(g["raw_response"])
    g["raw_sha256"] = new_sha
    g["evidence_id"] = _gap_evidence_id(
        area="cn", code="000300", subtype="non_financial",
        iso="2019-09-30", cutoff=bad["cutoff"], state="B", raw_sha256=new_sha)
    rep = A.evaluate(bad, manifest)
    assert rep["ok"] is False
    gap_chk = _check(rep, "single.ext.fin.gap_backfill")
    assert gap_chk["ok"] is False
    assert any("独立重分类" in msg for msg in gap_chk["issues"]), gap_chk

    # 反向篡改：把真实 B 降标成 E 并删回填点，也逃不过 raw_response 重分类。
    relabel = copy.deepcopy(inp)
    g = gap(relabel)
    g["state"] = "E"
    g["evidence_id"] = _gap_evidence_id(
        area="cn", code="000300", subtype="non_financial",
        iso="2019-09-30", cutoff=relabel["cutoff"], state="E",
        raw_sha256=g["raw_sha256"])
    relabel["financial"]["used_points"] = [
        p for p in relabel["financial"]["used_points"]
        if p.get("period") != "2019-09-30"]
    rep = A.evaluate(relabel, manifest)
    assert rep["ok"] is False
    gap_chk = _check(rep, "single.ext.fin.gap_backfill")
    assert gap_chk["ok"] is False
    assert any("独立重分类=B" in msg for msg in gap_chk["issues"]), gap_chk


def test_forged_bogus_report_type_fails_even_with_valid_hash_envelope() -> None:
    inp, manifest = _finance_bundle(report_type="bogus_report")
    rep = A.evaluate(inp, manifest)
    assert rep["ok"] is False
    chk = _check(rep, "single.ext.fin.gap_backfill")
    assert chk["ok"] is False
    assert any("报告类型不匹配:bogus_report" in msg for msg in chk["issues"]), chk
    assert _item(rep, "fin.gap_backfill")["status"] == "uncovered"


def test_fs_gaps_raw_response_roundtrip_passes_oracle(tmp_path,
                                                      monkeypatch) -> None:
    rows = _rows(120)
    as_of = rows[-1]["date"]
    q1 = _fin_point("2019-03-31", "2019-04-30", 100.0, 500.0, 200.0,
                    "first_quarterly_report")
    q2 = _fin_point("2019-06-30", "2019-07-30", 110.0, 520.0, 210.0,
                    "interim_report")
    q4 = _fin_point("2019-12-31", "2020-01-30", 130.0, 560.0, 230.0,
                    "annual_report")
    response = {"code": 1, "message": "ok",
                "data": [_gap_row("third_quarterly_report")]}

    class _DS:
        def _call(self, url, body_of):
            return copy.deepcopy(response)

    monkeypatch.setattr(fs_gaps, "LEDGER_DIR", tmp_path / "fs_gaps")
    fs_gaps._CACHE.clear()
    try:
        vr = fs_gaps.verify_missing_quarters(
            _DS(), "000300", "cn", [dt.date(2019, 9, 30)],
            fs_table_type="non_financial", metrics=list(GAP_METRICS),
            as_of=dt.date.fromisoformat(as_of))
        g = vr["results"]["2019-09-30"]
        assert g["state"] == "B"
        assert g["raw_response"] == response
        parsed = A._parse_fs_row(
            g["usable_rows"][0], period_iso="2019-09-30", cutoff_iso=as_of)
        assert parsed is not None
        inp = _freeze(rows, fin_raw=[q1, q2, q4],
                      fin_used=[q1, q2, q4, parsed],
                      gap_results=vr["results"], fs_table_type="non_financial")
        # 经过 json/gzip 等值往返后仍应保留 raw_response 并重分类通过。
        roundtrip = json.loads(json.dumps(inp, ensure_ascii=False))
        assert roundtrip["financial"]["gap_results"]["2019-09-30"]["raw_response"] == response
        expected, _, _, _ = A._reconstruct_fin_points(
            roundtrip["financial"], as_of)
        anomalies = set(A._detect_anomaly_periods(expected))
        quarters = A._fin_quarter_points(expected, anomalies,
                                         roundtrip["financial"]["gap_results"])
        A._fin_add_percentiles(quarters)
        manifest = _manifest(roundtrip, fin=A._fin_summaries(quarters))
        rep = A.evaluate(roundtrip, manifest)
        assert rep["ok"] is True, [c for c in rep["checks"] if not c["ok"]]
        assert rep["coverage"]["required"] == rep["coverage"]["covered"] == 53
    finally:
        fs_gaps._CACHE.clear()


def test_m1_all_null_or_unranked_core_valuation_fails() -> None:
    rows = _rows(120)
    for row in rows:
        row["pe"] = None
    inp = _freeze(rows)
    manifest = _manifest(inp)
    rep = A.evaluate(inp, manifest)
    assert rep["ok"] is False
    assert _check(rep, "single.ext.valuation.latest")["ok"] is False
    assert _item(rep, "valuation.latest.PE")["status"] == "uncovered"
    assert _item(rep, "valuation.pct.PE")["status"] == "uncovered"
    assert rep["coverage"]["required"] == 53
    assert rep["coverage"]["uncovered"] >= 2

    # PE末值非空但仅一个有效观测：100日暖机后仍无有效分位，也必须失败。
    rows2 = _rows(120)
    for row in rows2[:-1]:
        row["pe"] = None
    rows2[-1]["pe"] = 10.0
    inp2 = _freeze(rows2)
    manifest2 = _manifest(inp2)
    assert manifest2["latest"]["PE"] == 10.0
    assert manifest2["latest"]["pct"]["PE"] is None
    rep2 = A.evaluate(inp2, manifest2)
    assert rep2["ok"] is False
    assert _check(rep2, "single.ext.valuation.latest")["ok"] is False
    assert _item(rep2, "valuation.pct.PE")["status"] == "uncovered"


def test_m2_coverage_follows_actual_assertions() -> None:
    inp, manifest = _finance_bundle(report_type=None, n=120)
    base = A.evaluate(inp, manifest)
    assert base["ok"] is True
    assert base["coverage"]["required"] == base["coverage"]["covered"] == 53
    assert all(it["status"] in ("covered", "not_applicable")
               for it in base["coverage"]["items"])

    bad_pit = copy.deepcopy(inp)
    bad_pit["financial"]["used_points"].append({
        "period": "2024-03-31", "visible_from": "2025-01-01",
        "report_type": "first_quarterly_report", "np_ttm": 1.0,
        "equity": 1.0, "revenue_ttm": 1.0,
    })
    r = A.evaluate(bad_pit, manifest)
    assert _check(r, "single.ext.fin.pit")["ok"] is False
    assert _item(r, "fin.pit_visibility")["status"] == "uncovered"
    assert r["coverage"]["uncovered"] > 0

    missing_key = copy.deepcopy(manifest)
    del missing_key["fin"]["np_ttm"]["latest_base_sign"]
    r = A.evaluate(inp, missing_key)
    assert _check(r, "single.ext.fin.np_ttm")["ok"] is False
    assert _item(r, "fin.np_ttm.qoq")["status"] == "uncovered"
    assert _item(r, "fin.anomaly_rules")["status"] == "uncovered"
    chk = _check(r, "single.ext.fin.np_ttm")
    assert any("latest_base_sign: manifest_missing" in msg for msg in chk["issues"])

    wrong_value = copy.deepcopy(manifest)
    wrong_value["fin"]["np_ttm"]["latest"] += 1.0
    r = A.evaluate(inp, wrong_value)
    assert _check(r, "single.ext.fin.np_ttm")["ok"] is False
    assert _item(r, "fin.np_ttm.latest")["status"] == "uncovered"
    assert _item(r, "fin.anomaly_rules")["status"] == "uncovered"
    assert r["coverage"]["uncovered"] > 0


def test_l2_zero_sentinel_zone_gate_matches_production_raw_percentiles() -> None:
    # seed=7 是确定性含 0 原列反例：生产估值层现在自己把 0 当缺失，不再需要调用方
    # 先过滤；原列与显式过滤列必须给出同一门控/同一回测结果（与独立 oracle 一致）。
    rr = random.Random(7)
    rows: list[dict] = []
    for i, iso in enumerate(_business_days(160)):
        if i == 99:
            pe = 0.0
        else:
            value = rr.choice([None, 0.0, round(rr.uniform(-10, 30), 2),
                               round(rr.uniform(-10, 30), 2)])
            pe = 0.0 if value == 0.0 else value
        rows.append({"date": iso, "cp": 100.0 + 10.0 * math.sin(i / 15.0),
                     "r_cp": 102.0, "pe": pe, "pb": 1.0, "ps": 1.0,
                     "dyr": 2.0})
    raw = [r["pe"] for r in rows]
    filtered = [None if v == 0.0 else v for v in raw]
    mask_raw = pct_mod.zone_gate_mask(
        pct_mod.expanding_percentiles_missing(raw))
    mask_filtered = pct_mod.zone_gate_mask(
        pct_mod.expanding_percentiles_missing(filtered))
    assert mask_raw == mask_filtered

    prod_rows = [{"date": r["date"], "cp": r["cp"],
                  "pe_ttm.mcw": r["pe"], "zone_ready": mask_raw[i]}
                 for i, r in enumerate(rows)]
    prod = bt_mod.run(prod_rows, metric="PE",
                      bounds=A.BT_PRODUCTION_BOUNDS)
    filtered_rows = [{"date": r["date"], "cp": r["cp"],
                      "pe_ttm.mcw": r["pe"], "zone_ready": mask_filtered[i]}
                     for i, r in enumerate(rows)]
    filtered_style = bt_mod.run(filtered_rows, metric="PE",
                                bounds=A.BT_PRODUCTION_BOUNDS)
    assert AO.close_enough(filtered_style.invested, prod.invested,
                           abs_tol=1e-9, rel_tol=1e-9)

    inp = _freeze(rows)
    replay = A.replay_backtest(inp["daily"], "PE", inp["backtest"])
    assert replay["produced"] is True
    for fld in ("xirr", "bh_same_start", "invested", "peak_net",
                "recovered", "market_value"):
        assert AO.close_enough(replay[fld], getattr(prod, fld),
                               abs_tol=1e-9, rel_tol=1e-9), fld
    assert AO.close_enough(replay["pnl"],
                           prod.market_value - (prod.invested - prod.recovered),
                           abs_tol=1e-9, rel_tol=1e-9)
