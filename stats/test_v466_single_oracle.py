# -*- coding: utf-8 -*-
"""v466 单指数报告 P0：冻结输入 + 独立 oracle（估值/回测重放/财务 FinSummary）。

覆盖：
* 纯函数：完整扩张分位历史摘要、最后有效值、回测状态机重放（与生产
  stats.backtest 差分对账，含缺收盘价顺延）、财务 PIT/缺口回填/异常期/环比
  状态与 FinSummary（与生产 stats.fundamentals 差分对账）；
* 端到端离线 run：写出冻结输入 gz、single_oracle_audit.json、绑定 sha256，
  passed/coverage 门禁成立；篡改 manifest/输入后审计失败；
* 正式（非 synthetic/offline）路径审计失败时 run 返回失败、CLI 非零；离线
  路径只降级标记，保持既有离线测试期待的 res.ok。
"""
from __future__ import annotations

import copy
import datetime as dt
import gzip
import hashlib
import json
import math
import pathlib

import pytest

import audit_oracle as AO
import contracts
import data_source
import fs_gaps
import index_universe
import run as run_mod
import single_oracle_ext as A
import single_report_audit as SRA
from stats import backtest as bt_mod
from stats import fundamentals as fund_mod
from stats import percentile as pct_mod


# ------------------------------------------------------------------ 通用夹具
def _business_days(n: int, start: dt.date = dt.date(2024, 1, 1)) -> list[dt.date]:
    out: list[dt.date] = []
    d = start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


def _daily_rows(n: int = 100, *, start: dt.date = dt.date(2024, 1, 1)) -> list[dict]:
    rows = []
    for i, day in enumerate(_business_days(n, start)):
        cp = 100.0 * math.exp(0.0004 * i) * (1.0 + 0.08 * math.sin(i / 15.0))
        rows.append({
            "date": day.isoformat(), "cp": cp, "r_cp": cp * 1.02,
            "pe_ttm.mcw": 12.0 + 8.0 * math.sin(2 * math.pi * (i - 20) / 120.0),
            "pb.mcw": 1.8 + 0.9 * math.sin(2 * math.pi * (i - 30) / 100.0),
            "ps_ttm.mcw": 2.0 + 1.0 * math.sin(2 * math.pi * (i - 40) / 140.0),
            "dyr.mcw": 2.0 + 0.3 * math.sin(i / 7.0),
            "mc": 1000.0 + i,
        })
    return rows


def _base_inputs_and_manifest(n_days: int = 100):
    """100 日（<101 不触发回测）的完整可通过 manifest；财务为空。"""
    pts = contracts.normalize_daily(_daily_rows(n_days), code="000300")
    inputs = A.build_inputs(
        area="cn", code="000300", name="沪深300", as_of=pts[-1].date,
        cutoff=pts[-1].date, daily=pts, fin_raw=[], fin_used=[], gap_results={},
        backtest={"enabled": True, "display": True, "bounds": [20, 35, 65, 80],
                  "min_days": 100, "buy_max": None, "sell_min": None,
                  "metrics": ["PE", "PB", "PS"],
                  "zone_gate": {"warmup": 100, "low": 0.20, "high": 0.80}})
    pcts = {m: pct_mod.expanding_percentiles_missing(
        [getattr(p, key) for p in pts])
        for m, key in (("PE", "pe"), ("PB", "pb"), ("PS", "ps"))}
    latest_pct = {m: next((x for x in reversed(pcts[m]) if x is not None), None)
                  for m in ("PE", "PB", "PS")}
    manifest = {
        "latest": {"PE": pts[-1].pe, "PB": pts[-1].pb, "PS": pts[-1].ps,
                   "DYR": pts[-1].dyr, "cp": pts[-1].cp,
                   "pct": latest_pct,
                   "pct_history_sha256": {m: A.pct_history_digest(pcts[m])
                                          for m in ("PE", "PB", "PS")}},
        "fin": {}, "backtest": {},
    }
    return pts, inputs, manifest


def _check(rep: dict, cid: str) -> dict:
    return next(c for c in rep["checks"] if c["id"] == cid)


def _offline_fixture(n_days: int = 300, *, last_cp_missing: bool = False):
    days = _business_days(n_days, dt.date(2024, 1, 1))
    daily_rows = _daily_rows(n_days, start=dt.date(2024, 1, 1))
    for i, row in enumerate(daily_rows):
        row["date"] = days[i].isoformat()
    if last_cp_missing:
        daily_rows[-1]["cp"] = None
    cutoff = days[-1]
    fin_rows = []
    for k in range(24):
        year = 2019 + k // 4
        month = (k % 4) * 3 + 3
        period = dt.date(year, month, 31 if month in (3, 12) else 30)
        disclosed = period + dt.timedelta(days=120 if month == 12 else 35)
        np_ttm = (k + 1) * 1e8
        equity = (k + 1) * 5e8
        revenue = (k + 1) * 2e8
        if k == 23:
            # 2024Q4：截至 cutoff 尚未披露（2025-04-30），必须被 PIT 过滤。
            np_ttm, equity, revenue = 9.87e10, 8.76e10, 6.54e10
        fin_rows.append({
            "date": period.isoformat(), "standardDate": period.isoformat(),
            "reportDate": disclosed.isoformat(),
            "reportType": {3: "first_quarterly_report", 6: "interim_report",
                           9: "third_quarterly_report", 12: "annual_report"}[month],
            "q": {"ps": {"npatshaoehopc": {"ttm": np_ttm}, "toi": {"ttm": revenue}},
                  "bs": {"tetshaoehopc": {"t": equity}}},
        })
    return daily_rows, fin_rows, cutoff


def _patch_offline(mp, daily_rows, fin_rows):
    def fake_load(area, code, kind):
        if kind == "fundamental":
            return daily_rows
        if kind == "fs":
            return fin_rows
        return []

    info = index_universe.IndexInfo(area="cn", code="000300", name="沪深300",
                                    fs_table_type="non_financial")
    mp.setattr(run_mod.precompute, "load", fake_load)
    mp.setattr(run_mod.precompute, "cache_status", lambda a, c: [])
    mp.setattr(run_mod.precompute, "backend", lambda: "json")
    mp.setattr(run_mod.scheme_enrich, "fetch", lambda *a, **k: {})
    mp.setattr(run_mod.data_source, "_read_cache", lambda *a, **k: {})
    mp.setattr(run_mod.config, "token_status", lambda: {})
    mp.setattr(run_mod, "resolve_detail",
               lambda q: ("cn", "000300", info, "test-fixture"))


def _patch_online(mp, daily, fin, fin_stats, cutoff):
    info = index_universe.IndexInfo(area="cn", code="000300", name="沪深300",
                                    fs_table_type="non_financial")

    class FakeDS:
        rotate_log: list[str] = []

        def __init__(self, *a, **k):
            pass

        def fetch_fundamental(self, code, s, e, area=None, **kw):
            return data_source.FetchResult(ok=True, daily=list(daily),
                                           data_through=cutoff)

        def fetch_fs(self, code, s, e, **kw):
            return data_source.FetchResult(
                ok=True, fin=list(fin), fin_stats=dict(fin_stats),
                fs_table_type="non_financial")

        def fetch_index_meta(self, code, area=None):
            return data_source.FetchResult(ok=False, reason="fixture")

        def fetch_tracking_funds(self, code, area=None):
            return data_source.FetchResult(ok=False, reason="fixture")

    mp.setattr(run_mod.data_source, "DataSource", FakeDS)
    mp.setattr(run_mod.scheme_enrich, "fetch", lambda *a, **k: {})
    mp.setattr(run_mod.config, "token_status", lambda: {})
    mp.setattr(run_mod.precompute, "cache_status", lambda a, c: [])
    mp.setattr(run_mod.precompute, "backend", lambda: "json")
    mp.setattr(run_mod, "resolve_detail",
               lambda q: ("cn", "000300", info, "test-fixture"))


@pytest.fixture()
def offline_bundle(tmp_path):
    out = tmp_path / "v466-offline"
    daily_rows, fin_rows, cutoff = _offline_fixture()
    mp = pytest.MonkeyPatch()
    try:
        _patch_offline(mp, daily_rows, fin_rows)
        res = run_mod.run("000300", offline=True, out_dir=out,
                          bootstrap_rounds=5, max_quarters=4, backtest=True)
    finally:
        mp.undo()
    return {"out": out, "res": res, "cutoff": cutoff,
            "daily_rows": daily_rows, "fin_rows": fin_rows}


# ------------------------------------------------------------------ 1) 估值纯函数
def test_v466_valuation_full_history_and_tamper_detection():
    pts, inputs, manifest = _base_inputs_and_manifest(100)
    rep = A.evaluate(inputs, manifest)
    assert rep["ok"] is True, [c for c in rep["checks"] if not c["ok"]]
    assert rep["schema"] == "iia-single-oracle-ext/1"
    cov = rep["coverage"]
    assert cov["required"] == cov["covered"] and cov["required"] > 0
    assert cov["unsupported"] == 0 and cov["uncovered"] == 0
    assert rep["unsupported"] == []
    # 100 日才出第一个分位；完整历史末值应等于生产 expanding_percentiles 的最后非空值。
    for m, key in (("PE", "pe"), ("PB", "pb"), ("PS", "ps")):
        vals = [getattr(p, key) for p in pts]
        expected_hist = AO.full_valuation_percentiles_missing(vals)
        assert expected_hist[98] is None and expected_hist[99] is not None
        assert A.pct_history_digest(expected_hist) == manifest["latest"]["pct_history_sha256"][m]
        assert rep["valuation"][m]["pct_history"]["last"] == expected_hist[-1]
    # DYR 自然序（取负）完整历史也独立算出。
    assert rep["valuation"]["DYR"]["pct_history"]["points"] == 100
    assert rep["valuation"]["DYR"]["pct_history"]["order"] == "natural(-DYR)"

    # 改最后有效值（PE / cp / DYR）→ latest 检查失败
    for field, bad in (("PE", 999.0), ("cp", None), ("DYR", None)):
        badm = copy.deepcopy(manifest)
        badm["latest"][field] = bad
        r = A.evaluate(inputs, badm)
        assert r["ok"] is False
        assert _check(r, "single.ext.valuation.latest")["ok"] is False, field
    # 缺三项之一 → 不只审“报告里有的键”
    badm = copy.deepcopy(manifest)
    del badm["latest"]["pct"]["PS"]
    r = A.evaluate(inputs, badm)
    assert _check(r, "single.ext.valuation.latest")["ok"] is False
    # 最新分位篡改
    badm = copy.deepcopy(manifest)
    badm["latest"]["pct"]["PE"] = 0.123
    assert _check(A.evaluate(inputs, badm), "single.ext.valuation.latest")["ok"] is False
    # 只改历史摘要（末值不变）→ 完整历史检查失败
    badm = copy.deepcopy(manifest)
    badm["latest"]["pct_history_sha256"]["PB"] = "0" * 64
    r = A.evaluate(inputs, badm)
    assert r["ok"] is False
    assert _check(r, "single.ext.valuation.pct_history")["ok"] is False
    assert _check(r, "single.ext.valuation.latest")["ok"] is True


# ------------------------------------------------------------------ 2) 回测重放
def _bt_fixture(n: int = 360):
    rows = _daily_rows(n, start=dt.date(2023, 1, 2))
    for idx in (108, 109, 140, 190):
        rows[idx]["cp"] = None
    return contracts.normalize_daily(rows, code="000300")


def _production_bt(daily, bounds=(20.0, 35.0, 65.0, 80.0)):
    pcts = {m: pct_mod.expanding_percentiles_missing(
        [getattr(p, k) for p in daily])
        for m, k in (("PE", "pe"), ("PB", "pb"), ("PS", "ps"))}
    masks = {m: pct_mod.zone_gate_mask(pcts[m]) for m in ("PE", "PB", "PS")}
    results = {}
    for m in ("PE", "PB", "PS"):
        bt_rows = []
        for i, p in enumerate(daily):
            row = {"date": p.date.isoformat(), "cp": p.cp,
                   "pe_ttm.mcw": p.pe, "pb.mcw": p.pb,
                   "ps_ttm.mcw": p.ps, "dyr.mcw": p.dyr}
            row["zone_ready"] = bool(masks[m][i])
            bt_rows.append(row)
        r = bt_mod.run(bt_rows, metric=m, bounds=bounds)
        assert r.rows
        results[m] = r
    return results


def test_v466_backtest_replay_matches_production_and_xirr_from_replayed_flows():
    daily = _bt_fixture()
    prod = _production_bt(daily)
    inputs = A.build_inputs(
        area="cn", code="000300", as_of=daily[-1].date, cutoff=daily[-1].date,
        daily=daily, fin_raw=[], fin_used=[], gap_results={},
        backtest={"enabled": True, "display": True,
                  "bounds": [20, 35, 65, 80], "min_days": 100,
                  "buy_max": None, "sell_min": None,
                  "metrics": ["PE", "PB", "PS"],
                  "zone_gate": {"warmup": 100, "low": 0.20, "high": 0.80}})
    bt_manifest = {}
    for m, r in prod.items():
        rep = A.replay_backtest(inputs["daily"], m, inputs["backtest"])
        assert rep["produced"] is True
        # 差分对账：生产 bt_mod.run vs 独立重放
        for field in ("xirr", "bh_same_start", "invested", "peak_net",
                      "recovered", "market_value"):
            assert AO.close_enough(rep[field], getattr(r, field), abs_tol=1e-9, rel_tol=1e-9), (
                m, field, rep[field], getattr(r, field))
        assert AO.close_enough(rep["pnl"], r.market_value - (r.invested - r.recovered),
                               abs_tol=1e-9, rel_tol=1e-9)
        priced = [x for x in r.rows if not x.price_missing and x.price > 0]
        first_buy = next((x for x in r.rows
                          if x.action == "买入" and x.amount > 0), None)
        cal_days = ((priced[-1].date - first_buy.date).days
                    if priced and first_buy is not None else 0)
        ann = AO.annualized_return(r.bh_same_start, cal_days)
        assert AO.close_enough(rep["annualized_bh"], ann, abs_tol=1e-9, rel_tol=1e-9)
        assert rep["first_buy_date"] == (first_buy.date.isoformat()
                                         if first_buy is not None else None)
        # 独立重放出的带日期现金流→独立 XIRR（不读 evidence 自报 flows）
        flow_pairs = [(dt.date.fromisoformat(d), f) for d, f in rep["flows"]]
        assert AO.close_enough(AO.xirr(flow_pairs), rep["xirr"], abs_tol=1e-12, rel_tol=1e-12)
        prod_flows = []
        for row in r.rows:
            if row.action == "买入" and row.amount > 0:
                prod_flows.append((row.date, -float(row.amount)))
            elif row.action == "卖出" and row.amount > 0:
                prod_flows.append((row.date, float(row.amount)))
        if r.market_value > 0 and r.rows:
            prod_flows.append((r.rows[-1].date, float(r.market_value)))
        assert len(prod_flows) == len(rep["flows"])
        for (pd, pf), (sd, sf) in zip(prod_flows, rep["flows"]):
            assert pd.isoformat() == sd and AO.close_enough(pf, sf, abs_tol=1e-9, rel_tol=1e-9)
        # 确认夹具真的产生了买卖（不是全空仓的平凡通过）
        assert any(x.action == "买入" for x in r.rows), m
        assert any(x.action == "卖出" for x in r.rows), m
        bt_manifest[m] = {
            "xirr": r.xirr, "bh_same_start": r.bh_same_start,
            "annualized_bh": ann, "peak_net": r.peak_net,
            "invested": r.invested, "recovered": r.recovered,
            "market_value": r.market_value,
            "pnl": r.market_value - (r.invested - r.recovered),
        }
        assert _check(A.evaluate(inputs, {"backtest": {m: bt_manifest[m]}}),
                      f"single.ext.backtest.{m}")["ok"] is True

    full = A.evaluate(inputs, {"backtest": bt_manifest})
    for m in ("PE", "PB", "PS"):
        assert _check(full, f"single.ext.backtest.{m}")["ok"] is True

    # 自报 evidence.flows 不是输入：把它改坏不影响 ext 结论；只改 manifest 数值才失败。
    with_bad_evidence = {"backtest": copy.deepcopy(bt_manifest),
                         "oracle_evidence": {"backtest": {
                             "PE": {"flows": [["2000-01-01", -1.0], ["2001-01-01", 2.0]]}}}}
    r_ok = A.evaluate(inputs, with_bad_evidence)
    assert _check(r_ok, "single.ext.backtest.PE")["ok"] is True
    bad = copy.deepcopy(bt_manifest)
    bad["PE"]["xirr"] = (bad["PE"]["xirr"] or 0.0) + 0.123
    r_bad = A.evaluate(inputs, {"backtest": bad})
    assert r_bad["ok"] is False
    assert _check(r_bad, "single.ext.backtest.PE")["ok"] is False
    # 另一口径不受牵连
    assert _check(r_bad, "single.ext.backtest.PB")["ok"] is True


# ------------------------------------------------------------------ 3) 财务差分
def _fp(period: str, visible: str, np: float, eq: float, rev: float,
        rt: str | None = None) -> contracts.FinPoint:
    return contracts.FinPoint(
        period=dt.date.fromisoformat(period),
        visible_from=dt.date.fromisoformat(visible),
        np_ttm=np, equity=eq, revenue_ttm=rev, report_type=rt)


def _gap_evidence_id(*, area: str, code: str, subtype: str, iso: str,
                     cutoff: str, state: str, raw_sha256: str) -> str:
    metrics = ("q.ps.npatshaoehopc.ttm", "q.bs.tetshaoehopc.t",
               "q.ps.toi.ttm", "q.bs.toe.t")
    key = (code, area, subtype, iso, metrics, cutoff)
    return hashlib.sha256(
        f"{key}|{state}|{raw_sha256}".encode("utf-8")).hexdigest()[:16]


def _eval_fin(points_used, points_raw, gap_results, daily_points, base_manifest):
    """用生产 fundamentals 生成 fin manifest，交给独立 oracle 全量核对。"""
    verified = {dt.date.fromisoformat(iso) for iso, r in gap_results.items()
                if r.get("state") == "E"}
    anomalies = set(fs_gaps.detect_financial_anomalies(points_used))
    pts = fund_mod.build(points_used, verified_missing=verified,
                         gap_results=gap_results, anomaly_periods=anomalies)
    summaries = fund_mod.summarize(pts) if pts else []
    manifest = copy.deepcopy(base_manifest)
    manifest["fin"] = A.freeze_fin_summary(summaries)
    inputs = A.build_inputs(
        area="cn", code="000300", as_of=daily_points[-1].date,
        cutoff=daily_points[-1].date, daily=daily_points,
        fin_raw=points_raw, fin_used=points_used, gap_results=gap_results,
        backtest={"enabled": True, "display": True,
                  "bounds": [20, 35, 65, 80], "min_days": 100,
                  "buy_max": None, "sell_min": None,
                  "metrics": ["PE", "PB", "PS"],
                  "zone_gate": {"warmup": 100, "low": 0.20, "high": 0.80}})
    rep = A.evaluate(inputs, manifest)
    return rep, summaries, manifest, inputs


def test_v466_fin_status_gap_anomaly_qoq_match_production():
    daily_points, _inputs, base = _base_inputs_and_manifest(100)
    q = ["2019-03-31", "2019-06-30", "2019-09-30", "2019-12-31"]
    base_pts = [_fp(p, (dt.date.fromisoformat(p) + dt.timedelta(days=35)).isoformat(),
                    100.0 * (i + 1), 500.0 * (i + 1), 200.0 * (i + 1))
                for i, p in enumerate(q)]
    jump_pt = _fp("2020-12-31", "2021-01-30", 900.0, 4500.0, 1800.0)
    missing = ["2020-03-31", "2020-06-30", "2020-09-30"]
    cases = [
        ("verified_missing_quarter", jump_pt, {m: {"state": "E"} for m in missing}, fs_gaps.GAP_MARKER),
        ("missing_quarter_unverified", jump_pt, {}, ""),
        ("core_report_unavailable", jump_pt,
         {missing[0]: {"state": "H"}, missing[1]: {"state": "E"}, missing[2]: {"state": "E"}}, ""),
        ("record_field_missing", jump_pt,
         {missing[0]: {"state": "C"}, missing[1]: {"state": "E"}, missing[2]: {"state": "E"}}, ""),
        ("span_over_12m", _fp("2021-03-31", "2021-04-30", 950.0, 4700.0, 1900.0),
         {}, ""),
    ]
    for status, last_pt, gap_results, marker in cases:
        points = base_pts + [last_pt]
        rep, summaries, manifest, _inp = _eval_fin(points, points, gap_results,
                                                   daily_points, base)
        assert summaries[0].latest_qoq_status == status, (status, summaries[0].latest_qoq_status)
        assert summaries[0].latest_qoq_marker == marker
        assert manifest["fin"]["np_ttm"]["latest_qoq_status"] == status
        assert manifest["fin"]["np_ttm"]["latest_qoq_marker"] == marker
        assert rep["ok"] is True, (status, [c for c in rep["checks"] if not c["ok"]])
        assert rep["financial"]["summary"]["np_ttm"]["latest_qoq_status"] == status
        # 已核实缺口允许跨期，其他情况 qoq 必须 None
        if status == "verified_missing_quarter":
            assert summaries[0].latest_qoq is not None
            assert manifest["fin"]["np_ttm"]["latest_prev_period"] == "2019-12-31"
            assert manifest["fin"]["np_ttm"]["latest_span_quarters"] == 4
        else:
            assert summaries[0].latest_qoq is None
        # 篡改 marker / status / qoq 必须被抓
        bad = copy.deepcopy(manifest)
        bad["fin"]["equity"]["latest_qoq_status"] = "fake_status"
        r = A.evaluate(_inp, bad)
        assert _check(r, "single.ext.fin.equity")["ok"] is False
        bad = copy.deepcopy(manifest)
        bad["fin"]["revenue_ttm"]["latest_qoq_marker"] = "fake_marker"
        assert _check(A.evaluate(_inp, bad), "single.ext.fin.revenue_ttm")["ok"] is False

    # 负基数环比与同报告期更正（最早披露优先）
    neg = [
        _fp("2020-03-31", "2020-04-30", -100.0, -50.0, 100.0),
        _fp("2020-06-30", "2020-07-30", 50.0, -100.0, 200.0),
        # 同报告期更正：更晚披露，绝不能用它覆盖最早可见值
        _fp("2020-06-30", "2020-08-30", 999.0, 999.0, 999.0),
    ]
    rep, summaries, manifest, _inp = _eval_fin(neg, neg, {}, daily_points, base)
    assert rep["ok"] is True, [c for c in rep["checks"] if not c["ok"]]
    assert manifest["fin"]["np_ttm"]["latest"] == 50.0
    assert manifest["fin"]["np_ttm"]["latest_qoq"] == pytest.approx(150.0)
    assert manifest["fin"]["np_ttm"]["latest_base_sign"] == -1
    assert manifest["fin"]["equity"]["latest_qoq"] == pytest.approx(-100.0)
    assert manifest["fin"]["revenue_ttm"]["latest_qoq"] == pytest.approx(100.0)
    assert manifest["fin"]["revenue_ttm"]["latest_base_sign"] == 1

    # 异常期（三指标同时>50%下滑）→ 自首异常期向后全部退出统计，最新有效期回到 2019-12-31
    anom_pts = []
    for k in range(8):
        year = 2018 + k // 4
        month = (k % 4) * 3 + 3
        period = dt.date(year, month, 31 if month in (3, 12) else 30)
        visible = period + dt.timedelta(days=40)
        anom_pts.append(_fp(period.isoformat(), visible.isoformat(),
                            10.0 * (k + 1), 50.0 * (k + 1), 20.0 * (k + 1)))
    anom_pts.append(_fp("2020-03-31", "2020-04-30", 4.0, 20.0, 8.0))     # 0.4 倍 → 异常
    anom_pts.append(_fp("2020-06-30", "2020-07-30", 5.0, 25.0, 10.0))    # 向后传播
    rep, summaries, manifest, inputs = _eval_fin(anom_pts, anom_pts, {},
                                                 daily_points, base)
    assert rep["ok"] is True, [c for c in rep["checks"] if not c["ok"]]
    assert rep["financial"]["anomaly_periods"] == ["2020-03-31", "2020-06-30"]
    for fld in A.FIN_FIELDS:
        assert manifest["fin"][fld]["last_period"] == "2019-12-31", fld
        assert manifest["fin"][fld]["quarters"] == 8, fld
    # 若报告声称异常期值/增长仍在，必须失败
    bad = copy.deepcopy(manifest)
    bad["fin"]["np_ttm"]["latest"] = 5.0
    bad["fin"]["np_ttm"]["last_period"] = "2020-06-30"
    assert _check(A.evaluate(inputs, bad), "single.ext.fin.np_ttm")["ok"] is False


def test_v466_fin_pit_gap_backfill_and_tamper():
    daily_points, _inputs, base = _base_inputs_and_manifest(100)
    cutoff = daily_points[-1].date
    visible = [
        _fp("2019-03-31", "2019-04-30", 100.0, 500.0, 200.0, "first_quarterly_report"),
        _fp("2019-06-30", "2019-07-30", 110.0, 520.0, 210.0, "interim_report"),
        _fp("2019-12-31", "2020-01-30", 130.0, 560.0, 230.0, "annual_report"),
    ]
    future = _fp("2024-03-31", (cutoff + dt.timedelta(days=30)).isoformat(),
                 9999.0, 9999.0, 9999.0, "first_quarterly_report")
    raw = visible + [future]
    gap_raw_row = {
        "standardDate": "2019-09-30", "reportDate": "2019-10-30",
        "reportType": "third_quarterly_report",
        "q": {"ps": {"npatshaoehopc": {"ttm": 120.0}, "toi": {"ttm": 220.0}},
              "bs": {"tetshaoehopc": {"t": 540.0}}},
    }
    gap_raw_response = {"code": 1, "message": "ok", "data": [gap_raw_row]}
    gap_raw_sha = hashlib.sha256(json.dumps(
        gap_raw_response, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    gap_results = {"2019-09-30": {"state": "B", "detail": "有效定期报告原版",
                                  "usable_rows": [gap_raw_row],
                                  "report_type": "third_quarterly_report",
                                  "report_date": "2019-10-30",
                                  "raw_rows": 1, "raw_sha256": gap_raw_sha,
                                  "raw_response": gap_raw_response,
                                  "evidence_id": _gap_evidence_id(
                                      area="cn", code="000300",
                                      subtype="non_financial",
                                      iso="2019-09-30", cutoff=cutoff.isoformat(),
                                      state="B", raw_sha256=gap_raw_sha)}}
    backfill = _fp("2019-09-30", "2019-10-30", 120.0, 540.0, 220.0, "third_quarterly_report")
    used = visible + [backfill]
    # 生产口径：used=可见原始点+缺口回填；raw=过滤前的全部规整点（含未来披露）
    verified = set()
    anomalies = set(fs_gaps.detect_financial_anomalies(used))
    pts = fund_mod.build(used, verified_missing=verified, gap_results=gap_results,
                         anomaly_periods=anomalies)
    manifest = copy.deepcopy(base)
    manifest["fin"] = A.freeze_fin_summary(fund_mod.summarize(pts))
    inputs = A.build_inputs(
        area="cn", code="000300", as_of=cutoff,
        cutoff=cutoff, daily=daily_points,
        fin_raw=raw, fin_used=used, fin_trimmed=1, gap_results=gap_results,
        fs_table_type="non_financial",
        backtest={"enabled": True, "display": True,
                  "bounds": [20, 35, 65, 80], "min_days": 100,
                  "buy_max": None, "sell_min": None,
                  "metrics": ["PE", "PB", "PS"],
                  "zone_gate": {"warmup": 100, "low": 0.20, "high": 0.80}})
    rep = A.evaluate(inputs, manifest)
    assert rep["ok"] is True, [c for c in rep["checks"] if not c["ok"]]
    inp_fin = inputs["financial"]
    assert inp_fin["fin_trimmed"] == 1
    assert len(inp_fin["raw_points"]) == 4
    assert len(inp_fin["used_points"]) == 4
    assert [p["source"] for p in inp_fin["used_points"]][-1] == "gap_backfill"
    assert rep["financial"]["expected_points"] == 4
    assert manifest["fin"]["np_ttm"]["last_period"] == "2019-12-31"
    assert manifest["fin"]["np_ttm"]["latest_qoq_status"] == "normal_qoq"

    # 篡改 1：把未来才披露的点塞进 used_points → PIT 失败
    bad_inputs = copy.deepcopy(inputs)
    bad_inputs["financial"]["used_points"].append(
        A._freeze_point(future, source="raw"))
    r = A.evaluate(bad_inputs, manifest)
    assert _check(r, "single.ext.fin.pit")["ok"] is False
    assert _check(r, "single.ext.fin.gap_backfill")["ok"] is False

    # 篡改 2：删掉缺口回填点（却仍宣称用了它）→ 回填重建失败
    bad_inputs = copy.deepcopy(inputs)
    bad_inputs["financial"]["used_points"] = bad_inputs["financial"]["used_points"][:-1]
    r = A.evaluate(bad_inputs, manifest)
    assert _check(r, "single.ext.fin.gap_backfill")["ok"] is False

    # 篡改 3：删掉冻结 gap_results 的 usable_rows → 回填无法独立重建
    bad_inputs = copy.deepcopy(inputs)
    bad_inputs["financial"]["gap_results"]["2019-09-30"]["usable_rows"] = []
    assert _check(A.evaluate(bad_inputs, manifest), "single.ext.fin.gap_backfill")["ok"] is False

    # 篡改 4：fin_trimmed 与 raw 中未来条数不一致 → PIT 失败
    bad_inputs = copy.deepcopy(inputs)
    bad_inputs["financial"]["fin_trimmed"] = 0
    assert _check(A.evaluate(bad_inputs, manifest), "single.ext.fin.pit")["ok"] is False


# ------------------------------------------------------------------ 4) 端到端离线 & 篡改
def test_v466_offline_report_freezes_inputs_and_audit_passes(offline_bundle):
    out = offline_bundle["out"]
    res = offline_bundle["res"]
    cutoff = offline_bundle["cutoff"]
    assert res.ok, res.reason
    assert res.degraded == [], res.degraded
    names = {p.name for p in pathlib.Path(out).glob("*")}
    date_tag = cutoff.strftime("%Y%m%d")
    in_name = f"single_oracle_inputs_000300_{date_tag}.json.gz"
    ev_name = f"single_oracle_evidence_000300_{date_tag}.json"
    audit_name = "single_oracle_audit.json"
    rep_name = f"single_audit_report_000300_{date_tag}.json"
    assert {in_name, ev_name, audit_name, rep_name, "number_manifest.json"} <= names

    manifest_path = pathlib.Path(out) / "number_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["oracle_inputs"] == in_name
    assert manifest["oracle_audit"] == audit_name
    assert manifest["oracle_evidence"] == ev_name
    assert set(manifest["fin"]) == set(A.FIN_FIELDS)
    for fld in A.FIN_FIELDS:
        row = manifest["fin"][fld]
        assert row["latest_qoq_status"] == "normal_qoq"
        assert row["latest_qoq_marker"] == ""
        assert row["latest"] is not None and row["latest_qoq"] is not None
    assert set(manifest["backtest"]) == {"PE", "PB", "PS"}
    assert set(manifest["latest"]["pct_history_sha256"]) == {"PE", "PB", "PS"}

    audit = json.loads((pathlib.Path(out) / audit_name).read_text(encoding="utf-8"))
    assert audit["schema"] == "iia-single-oracle-audit/1"
    assert audit["passed"] is True and audit["ok"] is True
    assert audit["checks"] and all(c["ok"] for c in audit["checks"])
    assert audit["unsupported"] == []
    cov = audit["coverage"]
    assert cov["required"] == cov["covered"] and cov["required"] > 0
    assert cov["unsupported"] == 0 and cov["uncovered"] == 0
    # 文件绑定：sha256 必须是实际字节
    assert audit["manifest"] == "number_manifest.json"
    assert audit["manifest_sha256"] == hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    assert audit["inputs_file"] == in_name
    assert audit["inputs_sha256"] == hashlib.sha256(
        (pathlib.Path(out) / in_name).read_bytes()).hexdigest()
    oracle_path = pathlib.Path(SRA.__file__).resolve().parent / "single_oracle_ext.py"
    assert audit["oracle_file"] == "single_oracle_ext.py"
    assert audit["oracle_sha256"] == hashlib.sha256(oracle_path.read_bytes()).hexdigest()

    # 冻结输入内容：完整日频/原始缺失、PIT 前后财务点、缺口观测、回测参数
    inputs = json.loads(gzip.decompress((pathlib.Path(out) / in_name).read_bytes()).decode("utf-8"))
    assert inputs["schema"] == "iia-single-oracle-inputs/1"
    assert inputs["as_of"] == cutoff.isoformat() and inputs["cutoff"] == cutoff.isoformat()
    assert inputs["mode"] == {"synthetic": False, "offline": True}
    daily = inputs["daily"]
    assert len(daily["dates"]) == 300 and daily["dates"][-1] == cutoff.isoformat()
    for key in ("cp", "r_cp", "pe", "pb", "ps", "dyr"):
        assert len(daily[key]) == 300
    fin = inputs["financial"]
    assert len(fin["raw_points"]) == 24 and len(fin["used_points"]) == 23
    assert fin["fin_trimmed"] == 1
    assert all(p["visible_from"] <= cutoff.isoformat() for p in fin["used_points"])
    assert fin["gap_results"] == {}
    assert inputs["backtest"]["bounds"] == [20.0, 35.0, 65.0, 80.0]
    assert inputs["backtest"]["metrics"] == ["PE", "PB", "PS"]
    assert inputs["backtest"]["min_days"] == 100

    rep = json.loads((pathlib.Path(out) / rep_name).read_text(encoding="utf-8"))
    assert rep["schema"] == "iia-single-audit-report/1"
    assert rep["passed"] is True
    ids = {c["id"] for c in rep["checks"]}
    assert {"single.oracle.percentile", "single.oracle.xirr",
            "single.oracle.bh_same_start", "single.ext.valuation.latest",
            "single.ext.backtest.PE", "single.ext.fin.np_ttm",
            "single.ext.coverage"} <= ids
    assert rep["oracle_inputs"] == in_name
    assert rep["oracle_audit_file"] == audit_name
    assert rep["oracle_ext_ok"] is True
    assert rep["inputs_sha256"] == audit["inputs_sha256"]

    # 直接篡改冻结输入/报告值：独立 evaluate 必须检出
    bad = copy.deepcopy(manifest)
    bad["latest"]["PE"] = 1.23
    r = A.evaluate(inputs, bad)
    assert _check(r, "single.ext.valuation.latest")["ok"] is False
    bad = copy.deepcopy(manifest)
    bad["backtest"]["PE"]["xirr"] = 9.99
    assert _check(A.evaluate(inputs, bad), "single.ext.backtest.PE")["ok"] is False
    bad = copy.deepcopy(manifest)
    bad["fin"]["np_ttm"]["latest_qoq"] = 123.0
    assert _check(A.evaluate(inputs, bad), "single.ext.fin.np_ttm")["ok"] is False
    bad = copy.deepcopy(manifest)
    del bad["fin"]["equity"]
    r = A.evaluate(inputs, bad)
    assert _check(r, "single.ext.fin.equity")["ok"] is False
    assert r["coverage"]["uncovered"] > 0 and r["ok"] is False
    bad_inputs = copy.deepcopy(inputs)
    bad_inputs["daily"]["pe"][-1] = 9999.0
    r = A.evaluate(bad_inputs, manifest)
    assert _check(r, "single.ext.valuation.latest")["ok"] is False
    # 额外口径 → unsupported（不冒充通过）
    bad = copy.deepcopy(manifest)
    bad["backtest"]["DYR"] = {"xirr": 0.1}
    r = A.evaluate(inputs, bad)
    assert r["ok"] is False and r["unsupported"]


def test_v466_audit_single_binding_legacy_and_tamper(offline_bundle, tmp_path):
    out = pathlib.Path(offline_bundle["out"])
    date_tag = offline_bundle["cutoff"].strftime("%Y%m%d")
    in_name = f"single_oracle_inputs_000300_{date_tag}.json.gz"
    ev_name = f"single_oracle_evidence_000300_{date_tag}.json"

    def _copy_bundle(dst: pathlib.Path) -> pathlib.Path:
        dst.mkdir(parents=True, exist_ok=True)
        for n in ("number_manifest.json", in_name, ev_name):
            (dst / n).write_bytes((out / n).read_bytes())
        return dst

    # 旧 API：新 manifest + 冻结输入，重放审计通过；写出带绑定的 oracle 审计
    d1 = _copy_bundle(tmp_path / "replay-ok")
    rep = SRA.audit_single(d1 / "number_manifest.json")
    assert rep["passed"] is True
    audit = json.loads((d1 / "single_oracle_audit.json").read_text(encoding="utf-8"))
    assert audit["passed"] is True and all(c["ok"] for c in audit["checks"])
    assert audit["inputs_sha256"] == hashlib.sha256((d1 / in_name).read_bytes()).hexdigest()
    assert audit["manifest_sha256"] == hashlib.sha256((d1 / "number_manifest.json").read_bytes()).hexdigest()
    assert audit["oracle_sha256"] == hashlib.sha256(
        (pathlib.Path(SRA.__file__).resolve().parent / "single_oracle_ext.py").read_bytes()).hexdigest()
    assert (d1 / f"single_audit_report_000300_{date_tag}.json").is_file()

    # 新 manifest 无 oracle_evidence（如样本不足未产出回测）：仍可凭冻结输入通过，
    # 报告名从冻结输入文件名恢复，不要求 cwd。
    d2 = _copy_bundle(tmp_path / "no-evidence")
    m = json.loads((d2 / "number_manifest.json").read_text(encoding="utf-8"))
    m["oracle_evidence"] = ""
    (d2 / "number_manifest.json").write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    (d2 / ev_name).unlink()
    rep2 = SRA.audit_single(d2 / "number_manifest.json")
    assert rep2["passed"] is True, [c for c in rep2["checks"] if not c["ok"]]
    assert rep2["evidence_file"] == ""
    assert (d2 / "single_oracle_audit.json").is_file()
    assert (d2 / f"single_audit_report_000300_{date_tag}.json").is_file()

    # 篡改 manifest 数值 → 审计失败并落盘 passed=false（绑定 hash 与新字节一致）
    d3 = _copy_bundle(tmp_path / "tamper-manifest")
    m = json.loads((d3 / "number_manifest.json").read_text(encoding="utf-8"))
    m["latest"]["cp"] = (m["latest"]["cp"] or 0.0) + 10.0
    (d3 / "number_manifest.json").write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    rep3 = SRA.audit_single(d3 / "number_manifest.json")
    assert rep3["passed"] is False
    a3 = json.loads((d3 / "single_oracle_audit.json").read_text(encoding="utf-8"))
    assert a3["passed"] is False and a3["ok"] is False
    assert any(c["id"] == "single.ext.valuation.latest" and not c["ok"]
               for c in a3["checks"])
    assert a3["manifest_sha256"] == hashlib.sha256(
        (d3 / "number_manifest.json").read_bytes()).hexdigest()

    # 篡改冻结输入 gz（仍是合法 gzip）→ 审计失败
    d4 = _copy_bundle(tmp_path / "tamper-inputs")
    gz_path = d4 / in_name
    inp = json.loads(gzip.decompress(gz_path.read_bytes()).decode("utf-8"))
    inp["daily"]["cp"][-1] = 1.0
    gz_path.write_bytes(gzip.compress(
        (json.dumps(inp, ensure_ascii=False) + "\n").encode("utf-8"), mtime=0))
    rep4 = SRA.audit_single(d4 / "number_manifest.json")
    assert rep4["passed"] is False
    a4 = json.loads((d4 / "single_oracle_audit.json").read_text(encoding="utf-8"))
    assert a4["passed"] is False
    assert any(c["id"] == "single.ext.valuation.latest" and not c["ok"]
               for c in a4["checks"])

    # 声明了 oracle_inputs 但冻结输入缺失 → fail-closed
    d5 = _copy_bundle(tmp_path / "missing-inputs")
    (d5 / in_name).unlink()
    rep5 = SRA.audit_single(d5 / "number_manifest.json")
    assert rep5["passed"] is False
    a5 = json.loads((d5 / "single_oracle_audit.json").read_text(encoding="utf-8"))
    assert a5["passed"] is False and a5["inputs_sha256"] == ""


# ------------------------------------------------------------------ 5) 正式失败阻断 / 离线兼容
def test_v466_formal_audit_failure_blocks_success_and_cli_nonzero(monkeypatch, tmp_path):
    daily_rows, fin_rows, cutoff = _offline_fixture(270)
    daily_rows[-1]["cp"] = None       # 最后有效 cp 在更早交易日 → 报告 latest.cp=None 被抓
    daily = contracts.normalize_daily(daily_rows, code="000300")
    fin, fin_stats = contracts.normalize_fin(
        fin_rows, code="000300", allow_total_equity_fallback=True)
    out = tmp_path / "formal-fail"
    _patch_online(monkeypatch, daily, fin, fin_stats, cutoff)
    res = run_mod.run("000300", out_dir=out, bootstrap_rounds=5,
                      max_quarters=4, backtest=True)
    assert res.ok is False
    assert "独立oracle审计" in res.reason or "oracle 审计未通过" in res.reason, res.reason
    assert any(k == "独立oracle审计" for k, _ in res.degraded)
    audit = json.loads((out / "single_oracle_audit.json").read_text(encoding="utf-8"))
    assert audit["passed"] is False
    assert any(c["id"] == "single.ext.valuation.latest" and not c["ok"]
               for c in audit["checks"])
    # CLI 非零返回
    out2 = tmp_path / "formal-fail-cli"
    rc = run_mod.main(["000300", "--out", str(out2), "--bootstrap", "5"])
    assert rc == 1
    audit2 = json.loads((out2 / "single_oracle_audit.json").read_text(encoding="utf-8"))
    assert audit2["passed"] is False


def test_v466_offline_audit_failure_only_marks_degraded(monkeypatch, tmp_path):
    daily_rows, fin_rows, cutoff = _offline_fixture(300, last_cp_missing=True)
    _patch_offline(monkeypatch, daily_rows, fin_rows)
    out = tmp_path / "offline-fail"
    res = run_mod.run("000300", offline=True, out_dir=out,
                      bootstrap_rounds=5, max_quarters=4, backtest=True)
    # 既有离线测试依赖 res.ok 仍为 True（只降级标记，不改返回值）
    assert res.ok is True, res.reason
    assert any(k == "独立oracle审计" for k, _ in res.degraded), res.degraded
    audit = json.loads((out / "single_oracle_audit.json").read_text(encoding="utf-8"))
    assert audit["passed"] is False
    assert any(c["id"] == "single.ext.valuation.latest" and not c["ok"]
               for c in audit["checks"])
