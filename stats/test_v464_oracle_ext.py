# -*- coding: utf-8 -*-
"""v464 独立 oracle 扩展（audit_oracle_ext）回归测试。

真实冻结产物只读验证：
* reports_screen/20261220/results.json（557 行、495 候选、112 个 etf_decision）
* claims.json
* oracle_inputs.json.gz（可选传入，用于 c4/c5 的 gate/信号日上界复算）

再对每个 oracle 故意改坏一个 P0 字段，确认会失败而不是伪造通过；并验证
stats/delivery_fixture.py 的旧夹具（无 c4 明细 / 无 metric_pairs / 无
candidate_source_status）仍兼容（跳过并记 coverage，不误报）。
"""
from __future__ import annotations

import copy
import gzip
import json
import pathlib
import time

import pytest

import audit_oracle_ext as AX
import claims as claims_mod
from stats import delivery_fixture as fx

REPO = pathlib.Path(__file__).resolve().parents[1]
REAL = REPO / "reports_screen" / "20261220"


def _load_json(name: str):
    return json.loads((REAL / name).read_text(encoding="utf-8"))


def _require_real_artifacts() -> None:
    # reports_* 是本地运行产物，不在公开 clone 的 git 树中。
    if not (REAL / "results.json").is_file() or not (REAL / "oracle_inputs.json.gz").is_file():
        pytest.skip("real frozen v464 artifacts not present in this checkout")


@pytest.fixture(scope="module")
def real_results():
    _require_real_artifacts()
    return _load_json("results.json")


@pytest.fixture(scope="module")
def real_claims():
    _require_real_artifacts()
    return _load_json("claims.json")


@pytest.fixture(scope="module")
def real_inputs():
    _require_real_artifacts()
    with gzip.open(REAL / "oracle_inputs.json.gz", "rt", encoding="utf-8") as f:
        return json.load(f)


@pytest.fixture(scope="module")
def real_eval(real_results, real_claims, real_inputs):
    started = time.perf_counter()
    out = AX.evaluate_ext_oracles(
        real_results, real_claims, oracle_inputs=real_inputs
    )
    return {"out": out, "elapsed": time.perf_counter() - started}


def _check(out, cid):
    found = [c for c in out["checks"] if c["id"] == cid]
    assert len(found) == 1, [c["id"] for c in out["checks"]]
    return found[0]


def _row(results, code, area="cn"):
    for row in results["rows"]:
        if row.get("area") == area and row.get("code") == code:
            return row
    raise AssertionError(f"row not found: {area}:{code}")


# ------------------------------------------------------------------ 真实产物
def test_v464_real_artifact_ext_oracles_all_pass(real_eval):
    out = real_eval["out"]
    assert out["schema"] == "iia-oracle-ext/1"
    assert out["ok"] is True
    assert [c["id"] for c in out["checks"]] == [
        "oracle.etf_full",
        "oracle.c6_parts_derived",
        "oracle.a_speed",
        "oracle.c4_c5_details",
        "oracle.ext_claims",
    ]
    for check in out["checks"]:
        assert check["ok"] is True, (check["id"], check["bad"][:5])
        assert check["bad"] == []
        assert isinstance(check["detail"], dict)

    etf = out["coverage"]["oracle.etf_full"]
    assert etf["rows"] == 557
    assert etf["with_etf_decision"] == 112
    assert etf["without_etf_decision"] == 445
    assert etf["candidate_source_status_checked"] == 445
    assert etf["candidates"] == 495
    assert etf["decisions"] == {"pass": 84, "reject": 27, "unjudged": 1}
    # v464 生产已补冻结 unknown_count/qualified_count，112 条决策均应带字段。
    assert etf["unknown_count_field_present"] == 112
    assert etf["unknown_count_derived_only"] == 0
    assert etf["covered"] == 557

    c6 = out["coverage"]["oracle.c6_parts_derived"]
    assert c6["rows_with_c6"] == 31
    assert c6["rows_with_metric_pairs"] == 30
    assert c6["rows_early_anomaly"] == 1
    assert c6["rows_skipped_no_metric_pairs"] == 0
    assert c6["metrics_checked"] == 74
    assert c6["parts_ok_rows"] == 30
    assert c6["covered"] == 31

    asp = out["coverage"]["oracle.a_speed"]
    assert asp["selected_required"] == 26
    assert asp["selected_covered"] == 26
    assert asp["selected_skipped_count"] == 0
    assert asp["nonselected_zero_checked"] == 531
    assert asp["max_abs_diff"] < 1e-9
    assert asp["max_abs_diff"] == 0.0

    c45 = out["coverage"]["oracle.c4_c5_details"]
    assert c45["rows_with_details"] == 84
    assert c45["c4_entries"] == 206
    assert c45["c5_entries"] == 252
    assert c45["detailed_entries"] == 395
    assert c45["early_return_entries"] == 63
    assert c45["quarters_checked"] == 3160
    assert c45["shallow_entries_skipped"] == 0
    assert c45["oracle_inputs_provided"] is True
    assert c45["gate_summaries_checked"] == 252
    assert c45["signal_bound_entries_checked"] == 458
    assert c45["early_return_reasons_recomputed"] == 63
    assert c45["missing_oracle_input_rows"] == 0
    assert c45["covered"] == 84

    statuses = {u["status"] for u in out["unsupported"]}
    assert {"requires_raw_financials", "requires_raw_returns"} <= statuses
    # v464 已冻结 unknown_count/qualified_count，不再有 not_frozen。
    assert "not_frozen" not in statuses
    # 真实 557 行 + 495 候选 + 84 行明细全量复算的耗时预算（实测约 4s）。
    assert real_eval["elapsed"] < 30.0


def test_v464_real_without_oracle_inputs_is_bounded_not_fake_pass(
    real_results, real_claims
):
    out = AX.evaluate_ext_oracles(real_results, real_claims)
    assert out["ok"] is True
    c45 = _check(out, "oracle.c4_c5_details")
    assert c45["ok"] is True
    cov = out["coverage"]["oracle.c4_c5_details"]
    assert cov["oracle_inputs_provided"] is False
    assert cov["gate_summaries_checked"] == 0
    assert cov["signal_bound_entries_checked"] == 0
    assert cov["early_return_reasons_recomputed"] == 0
    detail = c45["detail"]["field_status"]
    assert detail["sample_days_clips_years_exact"] == (
        "internal_bounds_only_requires_oracle_inputs_series"
    )
    sample_unsupported = [
        u for u in out["unsupported"]
        if u["leaf"].startswith("c4/c5.sample_days")
    ]
    assert sample_unsupported
    assert sample_unsupported[0]["status"] == "requires_oracle_inputs_series"


# ------------------------------------------------------------------ ETF 篡改
def test_v464_etf_full_detects_size_classification_and_decision_tamper(
    real_results,
):
    base = copy.deepcopy(real_results)
    row = _row(base, "930604")
    assert row["etf_decision"]["status"] == "pass"
    pristine = AX.evaluate_etf_full(base)
    assert pristine["ok"] is True

    # 1) 候选 size_yuan 改坏
    bad = copy.deepcopy(real_results)
    row = _row(bad, "930604")
    cand = next(e for e in row["etfs"] if e["verification_state"] == "qualified")
    cand["size_yuan"] = "1.00"
    out = AX.evaluate_etf_full(bad)
    assert out["ok"] is False
    assert any("size_yuan" in msg for msg in out["bad"])

    # 2) 候选分类改坏（verification_state）
    bad = copy.deepcopy(real_results)
    row = _row(bad, "930604")
    cand = next(e for e in row["etfs"] if e["verification_state"] == "qualified")
    cand["verification_state"] = "unknown"
    out = AX.evaluate_etf_full(bad)
    assert out["ok"] is False
    assert any("verification_state" in msg for msg in out["bad"])

    # 3) size_max_proven / selected_code 改坏
    bad = copy.deepcopy(real_results)
    row = _row(bad, "930604")
    row["etf_decision"]["size_max_proven"] = False
    row["etf_decision"]["selected_code"] = "000000"
    out = AX.evaluate_etf_full(bad)
    assert out["ok"] is False
    assert any("selected_code" in msg for msg in out["bad"])
    assert any("size_max_proven" in msg for msg in out["bad"])

    # 4) 候选列表顺序改坏（qualified_candidates 应严格按 (-size, code) 排序）
    bad = copy.deepcopy(real_results)
    row = _row(bad, "930604")
    row["etf_decision"]["qualified_candidates"] = list(
        reversed(row["etf_decision"]["qualified_candidates"])
    )
    out = AX.evaluate_etf_full(bad)
    assert out["ok"] is False
    assert any("qualified_candidates" in msg for msg in out["bad"])

    # 5) unknown_count：缺失时派生不报错；存在但错误必须失败；正确则通过
    bad = copy.deepcopy(real_results)
    row = _row(bad, "930604")
    row["etf_decision"]["unknown_count"] = 1
    out = AX.evaluate_etf_full(bad)
    assert out["ok"] is False
    assert any("unknown_count" in msg for msg in out["bad"])
    row["etf_decision"]["unknown_count"] = len(row["etf_decision"]["unknown_candidates"])
    out = AX.evaluate_etf_full(bad)
    assert out["ok"] is True


def test_v464_etf_full_checks_no_decision_rows(real_results):
    base = copy.deepcopy(real_results)
    row = next(
        r for r in base["rows"]
        if not r.get("etf_decision")
        and r.get("status") == "rejected"
        and r.get("candidate_source_status") == "A+B_confirmed_empty"
    )
    assert row["fail_reason"] == "no_etf_listed"

    bad = copy.deepcopy(real_results)
    row = next(
        r for r in bad["rows"]
        if not r.get("etf_decision")
        and r.get("candidate_source_status") == "A+B_confirmed_empty"
    )
    row["candidate_source_status"] = "BOGUS"
    row["candidate_unverified"] = True
    out = AX.evaluate_etf_full(bad)
    assert out["ok"] is False
    assert any("candidate_source_status" in msg for msg in out["bad"])

    bad = copy.deepcopy(real_results)
    row = next(
        r for r in bad["rows"]
        if not r.get("etf_decision")
        and r.get("candidate_source_status") == "A+B_confirmed_empty"
    )
    row["etfs"] = [{"code": "510300"}]
    row["etf"] = {"code": "510300"}
    out = AX.evaluate_etf_full(bad)
    assert out["ok"] is False
    assert any("row.etfs" in msg or "row.etf" in msg for msg in out["bad"])


def test_v464_etf_unproven_pass_threat_and_label():
    """合成一个 unproven pass：unknown 候选规模更大 → size_max_proven=False。"""
    row = fx._row_selected()
    cand = copy.deepcopy(row["etfs"][0])
    threat = copy.deepcopy(cand)
    threat.update({
        "code": "999999",
        "shares_raw_text": "99999",
        "shares_raw_value": 99999,
        "nav_raw_value": "2.0",
        "nav": 2.0,
        "shares": 999990000.0,
        "size_yuan": "1999980000.0",
        "size_exact_yi": "19.9998",
        "size_yi": 19.9998,
        "size": 19.9998,
        "tier": "L4",
        "data_fresh": False,
        "verification_state": "unknown",
        "verification_reason": "日期或交易数据未核实",
    })
    threat.pop("oracle_size_yuan", None)
    row["etfs"].append(threat)
    row["etf_decision"]["unknown_candidates"] = ["999999"]
    row["etf_decision"]["size_max_proven"] = False
    row["etf_decision"]["oracle"]["reason"] = "qualified_max_unproven"
    row["etf_decision"]["oracle"]["threats"] = ["999999"]
    row["size_max_proven"] = False
    row["size_max_label"] = AX.SIZE_MAX_UNPROVEN_LABEL
    results = {
        "params": {"etf_size_min_yi": 2.0},
        "counts": {"total": 1, "selected": 1, "rejected": 0, "unjudged": 0, "judged": 1},
        "rows": [row],
    }
    out = AX.evaluate_etf_full(results)
    assert out["ok"] is True, out["bad"]
    assert out["coverage"]["decisions"]["pass"] == 1

    # 把 size_max_proven 改回 True（伪造已证明最大）必须失败
    row["etf_decision"]["size_max_proven"] = True
    row["etf_decision"]["oracle"]["reason"] = "qualified_max_proven"
    row["etf_decision"]["oracle"]["threats"] = []
    out = AX.evaluate_etf_full(results)
    assert out["ok"] is False
    assert any("size_max_proven" in msg for msg in out["bad"])


# ------------------------------------------------------------------ C6 篡改
def test_v464_c6_parts_derived_detects_tamper(real_results):
    base = copy.deepcopy(real_results)
    assert AX.evaluate_c6_parts_derived(base)["ok"] is True

    # 1) parts 数值/格式改坏
    bad = copy.deepcopy(real_results)
    row = _row(bad, "930604")
    row["c6"]["parts"]["PE"] = "归母净利润TTM：+46.77%"
    out = AX.evaluate_c6_parts_derived(bad)
    assert out["ok"] is False
    assert any("parts.PE" in msg for msg in out["bad"])

    # 2) interval_quarters / missing_quarters 改坏
    bad = copy.deepcopy(real_results)
    row = _row(bad, "930796")
    assert row["c6"]["interval_quarters"] == 2
    row["c6"]["interval_quarters"] = 3
    row["c6"]["missing_quarters"] = []
    out = AX.evaluate_c6_parts_derived(bad)
    assert out["ok"] is False
    assert any("interval_quarters" in msg for msg in out["bad"])
    assert any("missing_quarters" in msg for msg in out["bad"])

    # 3) oracle_inputs 派生标记改坏（confirmed_decline）
    bad = copy.deepcopy(real_results)
    row = _row(bad, "930901")
    assert row["c6"]["oracle_inputs"]["confirmed_decline"] is True
    row["c6"]["oracle_inputs"]["confirmed_decline"] = False
    out = AX.evaluate_c6_parts_derived(bad)
    assert out["ok"] is False
    assert any("confirmed_decline" in msg for msg in out["bad"])

    # 4) g_anomaly 与 anomaly_periods 证据不一致
    bad = copy.deepcopy(real_results)
    row = _row(bad, "931454")
    row["c6"]["anomaly_periods"] = []
    out = AX.evaluate_c6_parts_derived(bad)
    assert out["ok"] is False
    assert any("g_anomaly" in msg or "anomaly_periods" in msg for msg in out["bad"])

    # 5) 有 metric_pairs 却缺 parts：失败（不是静默跳过）
    bad = copy.deepcopy(real_results)
    row = _row(bad, "930604")
    row["c6"].pop("parts")
    out = AX.evaluate_c6_parts_derived(bad)
    assert out["ok"] is False
    assert any("parts" in msg for msg in out["bad"])

    # 6) 缺数据分支 / 上期为 0 分支的文案也能独立重算
    synthetic = {
        "rows": [{
            "area": "cn", "code": "000001", "status": "selected",
            "c6": {
                "passed": False,
                "status": "unjudged",
                "reason": "财务字段缺失",
                "periods": ["2026-06-30", "2026-09-30"],
                "interval_quarters": 1,
                "missing_quarters": [],
                "metric_pairs": {
                    "PE": {"prev": None, "current": 123.0},
                    "PB": {"prev": 0.0, "current": 5.0},
                    "PS": {"prev": 10.0, "current": 9.0},
                },
                "parts": {
                    "PE": "归母净利润TTM：缺数据",
                    "PB": "净资产：上升（上期为0，%不适用）",
                    "PS": "营业总收入TTM：-10.00%",
                },
                "oracle_inputs": {
                    "g_anomaly": False, "insufficient_periods": False,
                    "period_gap": 1, "gap_states": [],
                    "confirmed_decline": True, "missing_fields": True,
                },
            },
        }],
    }
    out = AX.evaluate_c6_parts_derived(synthetic)
    assert out["ok"] is True, out["bad"]
    assert out["coverage"]["metrics_checked"] == 2
    synthetic["rows"][0]["c6"]["parts"]["PS"] = "营业总收入TTM：-10.01%"
    out = AX.evaluate_c6_parts_derived(synthetic)
    assert out["ok"] is False


# ------------------------------------------------------------------ A speed
def test_v464_a_speed_formula_inputs_and_tamper(real_results):
    inputs = AX.build_a_speed_inputs(real_results)
    assert "cn:930604" in inputs
    # build_a_speed_inputs 绝不把生产 a_speed 当输入
    for item in inputs.values():
        assert "a_speed" not in item
        assert set(item) == {"low_metrics", "metrics"}
        for metric in item["metrics"].values():
            assert set(metric) == {"best_pair", "quarters"}
            for q in metric["quarters"].values():
                assert set(q) == {"ev_mean_net", "true_median_net"}

    assert AX.evaluate_a_speed(real_results)["ok"] is True

    # 超过 1e-9 的扰动必须失败
    bad = copy.deepcopy(real_results)
    row = _row(bad, "930604")
    original = row["a_speed"]
    row["a_speed"] = original + 1e-6
    out = AX.evaluate_a_speed(bad)
    assert out["ok"] is False
    assert any("a_speed" in msg for msg in out["bad"])

    # 容差内（5e-10）仍通过
    row["a_speed"] = original + 5e-10
    out = AX.evaluate_a_speed(bad)
    assert out["ok"] is True

    # 改坏 c4 输入 ev_mean_net（不能靠生产 a_speed 蒙混）
    bad = copy.deepcopy(real_results)
    row = _row(bad, "930604")
    metric = row["low_metrics"][0]
    n = row["c4"][metric]["best_pair"][0]
    q = next(x for x in row["c4"][metric]["quarters"] if x["quarter"] == n)
    q["ev_mean_net"] += 0.01
    out = AX.evaluate_a_speed(bad)
    assert out["ok"] is False
    assert any("a_speed" in msg for msg in out["bad"])

    # 非入选行 a_speed 必须为 0.0
    bad = copy.deepcopy(real_results)
    row = next(r for r in bad["rows"] if r["status"] != "selected")
    row["a_speed"] = 0.01
    out = AX.evaluate_a_speed(bad)
    assert out["ok"] is False
    assert any("非入选行" in msg for msg in out["bad"])


# ------------------------------------------------------------------ C4/C5
def test_v464_c4_c5_details_detects_aggregate_tamper(real_results):
    base = copy.deepcopy(real_results)
    assert AX.evaluate_c4_c5_details(base)["ok"] is True

    # 1) best_pair 改坏
    bad = copy.deepcopy(real_results)
    row = _row(bad, "930604")
    metric = row["c4_metrics"][0]
    row["c4"][metric]["best_pair"] = [1, 3]
    out = AX.evaluate_c4_c5_details(bad)
    assert out["ok"] is False
    assert any("best_pair" in msg for msg in out["bad"])

    # 2) 季度聚合 n 改坏（n != win_n+loss_n+zero_n 且与 sample_days/上界冲突）
    bad = copy.deepcopy(real_results)
    row = _row(bad, "930604")
    metric = row["c5_metrics"][0]
    q = row["c5"][metric]["quarters"][0]
    q["n"] += 7
    out = AX.evaluate_c4_c5_details(bad)
    assert out["ok"] is False
    assert any(".n=" in msg for msg in out["bad"])

    # 3) cost / ev_mean_net 恒等式改坏
    bad = copy.deepcopy(real_results)
    row = _row(bad, "930604")
    metric = row["c4_metrics"][0]
    q = row["c4"][metric]["quarters"][0]
    q["cost"] += 0.001
    q["ev_mean_net"] = (q["ev_mean"] or 0.0) - q["cost"] + 0.02
    out = AX.evaluate_c4_c5_details(bad)
    assert out["ok"] is False
    assert any(".cost=" in msg for msg in out["bad"])
    assert any("ev_mean_net" in msg for msg in out["bad"])

    # 4) flags 少标 / 多标
    bad = copy.deepcopy(real_results)
    row = _row(bad, "930604")
    metric = row["c4_metrics"][0]
    row["c4"][metric]["flags"] = []
    out = AX.evaluate_c4_c5_details(bad)
    assert out["ok"] is False
    assert any("flags" in msg for msg in out["bad"])

    # 5) passed / reason 改坏
    bad = copy.deepcopy(real_results)
    row = _row(bad, "930604")
    metric = row["c4_metrics"][0]
    row["c4"][metric]["passed"] = False
    row["c4"][metric]["reason"] = "改坏的原因"
    out = AX.evaluate_c4_c5_details(bad)
    assert out["ok"] is False
    assert any("passed" in msg for msg in out["bad"])
    assert any("reason" in msg for msg in out["bad"])

    # 6) c4 window 改坏
    bad = copy.deepcopy(real_results)
    row = _row(bad, "930604")
    metric = row["c4_metrics"][0]
    row["c4"][metric]["window"] = [0.0, 0.5]
    out = AX.evaluate_c4_c5_details(bad)
    assert out["ok"] is False
    assert any("window" in msg for msg in out["bad"])

    # 7) selected 行 c4_metrics / a_speed 依赖标记改坏
    bad = copy.deepcopy(real_results)
    row = _row(bad, "930604")
    row["c4_metrics"] = row["c4_metrics"][:1]
    out = AX.evaluate_c4_c5_details(bad)
    assert out["ok"] is False
    assert any("c4_metrics" in msg for msg in out["bad"])


def test_v464_c4_c5_oracle_inputs_gate_and_signal_upper_bound(real_results, real_inputs):
    base = copy.deepcopy(real_results)
    assert AX.evaluate_c4_c5_details(base, oracle_inputs=real_inputs)["ok"] is True

    bad = copy.deepcopy(real_results)
    row = _row(bad, "930604")
    # gate 摘要改坏
    row["gate"]["PE"]["active_days"] = row["gate"]["PE"]["active_days"] + 1
    # sample_days 超过全价格存在时的信号日上界
    metric = row["c4_metrics"][0]
    row["c4"][metric]["sample_days"] = 99999
    out = AX.evaluate_c4_c5_details(bad, oracle_inputs=real_inputs)
    assert out["ok"] is False
    assert any("gate.PE.active_days" in msg for msg in out["bad"])
    assert any("sample_days" in msg and "上界" in msg for msg in out["bad"])

    # 传入非法 oracle_inputs 形状要显式报错，不静默跳过
    with pytest.raises(TypeError):
        AX.evaluate_c4_c5_details(base, oracle_inputs="not-a-mapping")


# ------------------------------------------------------------------ claims
def test_v464_claims_mismatch_detected(real_results, real_claims):
    bad = copy.deepcopy(real_claims)
    bad["counts"]["selected"] += 1
    bad["thresholds"]["low_zone"] = 0.3
    out = AX.evaluate_ext_oracles(real_results, bad)
    assert out["ok"] is False
    claims_check = _check(out, "oracle.ext_claims")
    assert claims_check["ok"] is False
    assert any("counts.selected" in msg for msg in claims_check["bad"])
    assert any("thresholds.low_zone" in msg for msg in claims_check["bad"])
    # 其余四个 oracle 不因 claims 篡改而伪造通过/失败
    assert _check(out, "oracle.etf_full")["ok"] is True
    assert _check(out, "oracle.c6_parts_derived")["ok"] is True
    assert _check(out, "oracle.a_speed")["ok"] is True
    assert _check(out, "oracle.c4_c5_details")["ok"] is True


# ------------------------------------------------------------------ 旧夹具兼容
def test_v464_delivery_fixture_rows_still_compatible():
    results = {
        "params": {
            "low_zone": 0.2, "zone_gate_low": 0.2, "zone_gate_high": 0.8,
            "max_quarters": 12, "current_window": 100, "etf_size_min_yi": 2.0,
            "min_low_metrics": 2, "trade_cost": 0.001,
            "require_c5_fin_growth": True,
        },
        "counts": {
            "total": 2, "selected": 1, "rejected": 1, "unjudged": 0,
            "judged": 2, "data_cutoff": "2026-12-18",
        },
        "rows": [fx._row_selected(), fx._row_rejected()],
    }
    claims_obj = claims_mod.claims_from_results(
        results, version="446", report_date="2026-12-19", build_id="bid-test-446"
    )
    out = AX.evaluate_ext_oracles(results, claims_obj)
    assert out["ok"] is True, [(c["id"], c["bad"]) for c in out["checks"]]
    etf = out["coverage"]["oracle.etf_full"]
    assert etf["with_etf_decision"] == 1
    assert etf["legacy_rows_without_candidate_source_status"] == 1
    assert etf["candidates"] == 1
    c6 = out["coverage"]["oracle.c6_parts_derived"]
    assert c6["rows_skipped_no_metric_pairs"] == 1
    c45 = out["coverage"]["oracle.c4_c5_details"]
    assert c45["shallow_entries_skipped"] == 3
    assert c45["detailed_entries"] == 0
    asp = out["coverage"]["oracle.a_speed"]
    assert asp["selected_skipped_count"] == 1
    assert asp["selected_covered"] == 0
    assert any(u["status"] == "not_applicable" for u in out["unsupported"])
