# -*- coding: utf-8 -*-
"""v446+ 交付协议测试夹具：在临时仓库生成一个可独立审计的最小封存包。"""
from __future__ import annotations

import json
import pathlib
import shutil

import claims
import report_delivery
import report_seal

REPO = pathlib.Path(__file__).resolve().parents[1]
DAY = "20261219"
ISO = "2026-12-19"
BID = "bid-test-446"


def _copy_checker_files(root: pathlib.Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    import report_contract as _rc
    for name in _rc.CHECKER_FILES:
        src = REPO / name
        if src.is_file():
            shutil.copy2(src, root / name)
    for src in REPO.glob("*.py"):
        if not (root / src.name).exists():
            shutil.copy2(src, root / src.name)
    plan = REPO / "指数投资分析口径规约：定义-判定-应用-验证.md"
    if plan.is_file():
        shutil.copy2(plan, root / "指数投资分析口径规约：定义-判定-应用-验证.md")
    legacy_plan = REPO / "docs" / "history" / "unified_plan_v3.0.frozen.txt"
    if legacy_plan.is_file():
        (root / "docs" / "history").mkdir(parents=True, exist_ok=True)
        shutil.copy2(legacy_plan, root / "docs" / "history" / "unified_plan_v3.0.frozen.txt")
    (root / "VERSION").write_text("446\n", encoding="utf-8")


def _row_selected() -> dict:
    etf = {
        "code": "510300", "name": "沪深300ETF", "exchange": "sh",
        "size": 3.0, "size_yi": 3.0, "size_exact_yi": "3.0000000000",
        "size_yuan": "300000000.00000", "shares_raw_value": 30000,
        "shares_raw_text": "30000", "nav_raw_value": "1.0",
        "shares": 300000000.0, "nav": 1.0, "shares_date": "2026-12-18",
        "nav_date": "2026-12-18", "trade_date": "2026-12-18",
        "close": 1.0, "volume": 1000000.0, "fee_complete": True,
        "data_fresh": True, "fresh_reason": "", "tier": "L4",
        "verification_state": "qualified", "verification_reason": "",
        "size_max_proven": True, "size_max_label": "",
    }
    return {
        "area": "cn", "code": "000300", "name": "沪深300", "status": "selected",
        "fail_reason": "", "note": "", "data_end": "2026-12-18",
        "current_pcts": {"PE": 0.0, "PB": 0.0, "PS": 0.0},
        "current_values": {"PE": 1.0, "PB": 1.0, "PS": 1.0},
        "a_speed": 0.05, "low_metrics": ["PE", "PB", "PS"],
        "c4_metrics": ["PE", "PB", "PS"], "c5_metrics": ["PE", "PB", "PS"],
        "c4": {}, "c5": {"PE": {"passed": True, "reason": ""},
                          "PB": {"passed": True, "reason": ""},
                          "PS": {"passed": True, "reason": ""}},
        "c6": {"passed": True, "status": "pass", "reason": "",
               "oracle_inputs": {"g_anomaly": False, "insufficient_periods": False,
                                 "confirmed_decline": False, "missing_fields": False,
                                 "period_gap": 1, "gap_states": []},
               "parts": {"PE": "净利润TTM：+10.00%"},
               "periods": ["2026-09-30", "2026-12-31"], "interval_quarters": 1,
               "missing_quarters": [], "marker": ""},
        "etf": etf,
        "etfs": [dict(etf)],
        "etf_decision": {
            "status": "pass", "reason": "", "qualified_candidates": ["510300"],
            "unknown_candidates": [], "size_max_proven": True, "selected_code": "510300",
            "oracle": {"decision": "pass", "reason": "qualified_max_proven",
                       "selected_code": "510300",
                       "size_yuan": "300000000.00000", "threats": []},
        },
        "size_max_proven": True, "size_max_label": "",
        "gate": {},
    }


def _row_rejected() -> dict:
    return {
        "area": "cn", "code": "000905", "name": "中证500", "status": "rejected",
        "fail_reason": "etf_premium_over_5", "note": "excluded", "data_end": "2026-12-18",
        "current_pcts": {"PE": 0.0, "PB": 0.0, "PS": 0.0},
        "current_values": {"PE": 1.0, "PB": 1.0, "PS": 1.0},
        "a_speed": 0.0, "low_metrics": [], "c4_metrics": [], "c5_metrics": [],
        "c4": {}, "c5": {}, "c6": {}, "etf": None, "etfs": [], "gate": {},
    }


def _jwrite(path: pathlib.Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def build_repo(root: pathlib.Path, *, issue: bool = True, anchor: bool = True) -> dict:
    """建立最小可审计仓库并（默认）走完整 生产器→审计→锚管理 链。"""
    root = pathlib.Path(root)
    _copy_checker_files(root)
    out = root / "reports_atlas" / DAY
    scr = root / "reports_screen" / DAY
    dist = root / "reports_distribution" / DAY
    for d in (out, scr, dist):
        d.mkdir(parents=True, exist_ok=True)
    rows = [_row_selected(), _row_rejected()]
    counts = {"total": 2, "selected": 1, "rejected": 1, "unjudged": 0,
              "size_unknown": 0, "judged": 2, "data_cutoff": "2026-12-18",
              "data_end_by_area": {"cn": "2026-12-18"},
              "data_end_max_by_area": {"cn": "2026-12-18"},
              "data_lag_rows": [], "counts_by_area": {"cn": 2}}
    params = {
        "low_zone": 0.2, "zone_gate_low": 0.2, "zone_gate_high": 0.8,
        "max_quarters": 12, "current_window": 100, "etf_size_min_yi": 2.0,
        "min_low_metrics": 2, "trade_cost": 0.001, "require_c5_fin_growth": True,
    }
    results = {"params": params, "params_hash": "ph-test", "build_id": BID,
               "counts": counts, "target_unconfirmed": [], "target_confirmed": True,
               "rows": rows}
    _jwrite(scr / "results.json", results)
    (scr / "selected.csv").write_text("区域,指数/ETF/规模\ncn,沪深300/510300/3亿\n", encoding="utf-8-sig")
    (scr / "rejected.csv").write_text("区域,代码,名称,否决原因,说明\ncn,000905,中证500,etf_premium_over_5,excluded\n", encoding="utf-8-sig")
    (scr / "unjudged.csv").write_text("区域,代码,名称,原因\n", encoding="utf-8-sig")
    (scr / "report.md").write_text(
        "# 选指报告 2026-12-19\n\n- 本次 2 只：判定 2（入选 1 / 否决 1）、资料不全 0。\n", encoding="utf-8")
    import gzip as _gzip
    # PE/PB/PS 倍数为 0 无定义、按缺失跳过（不排最低），夹具不得用 0 当有效估值。
    series = [float(x) for x in range(100, 0, -1)]
    ev = {"schema": "iia-screen-oracle-inputs/1", "series": {
        "cn:000300": {"series": {"PE": series, "PB": series, "PS": series},
                      "dates": [f"2026-{1 + (i // 28) % 12:02d}-{1 + i % 28:02d}" for i in range(len(series))]},
        "cn:000905": {"series": {"PE": series, "PB": series, "PS": series},
                      "dates": [f"2026-{1 + (i // 28) % 12:02d}-{1 + i % 28:02d}" for i in range(len(series))]},
    }}
    with _gzip.open(scr / "oracle_inputs.json.gz", "wb", compresslevel=6) as _f:
        _f.write(json.dumps(ev, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    # v460 P1a：冻结全历史分位（生产实现）供独立审计逐点复算。
    from stats import percentile as _pct
    hist = {"schema": "iia-screen-history-percentiles/1", "window": 100, "series": {}}
    for _k, _s in ev["series"].items():
        hist["series"][_k] = {m: _pct.expanding_percentiles_missing(v)
                              for m, v in _s["series"].items()}
    with _gzip.open(scr / "history_percentiles_full.json.gz", "wb", compresslevel=6) as _f:
        _f.write(json.dumps(hist, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    (dist / "report.md").write_text("# 估值分布 2026-12-19\n", encoding="utf-8")
    _jwrite(dist / "history_manifest.json", {"feature": "功能一", "date": "2026-12-18", "history": {}})
    cl = claims.claims_from_results(results, version="446", report_date=ISO, build_id=BID)
    _jwrite(out / "claims.json", cl)
    _jwrite(out / "build_info.json", {"build_id": BID, "version": "446",
                                     "targets": {"cn": "2026-12-18"},
                                     "cache_fingerprint": "fp-test", "generated_at": "2026-12-19T09:00:00"})
    _jwrite(out / ".atlas_meta.json", {"version": "446", "build_id": BID, "trigger": "选指"})
    (out / "README.txt").write_text("唯一交付报告 HTML；其它为证据包。\n", encoding="utf-8")
    # v460 P1a 全量输入回执账本（夹具覆盖唯一 ETF + B/日历）。
    import hashlib as _hashlib
    import source_receipts as _sr
    def _receipt_obj(rid, domain, as_of, seq):
        rec = {k: ("x" if k not in ("raw_response_sha256", "canonical_payload_sha256") else chr(97 + seq) * 64)
               for k in _sr.REQUIRED_FIELDS}
        rec.update({"receipt_id": rid, "domain": domain, "as_of": as_of,
                    "raw_response_sha256": chr(97 + seq) * 64,
                    "raw_response_hashes": [chr(97 + seq) * 64],
                    "canonical_payload_sha256": chr(98 + seq) * 64,
                    "evidence_grade": "normalized_snapshot"})
        return rec
    _recs = [
        _receipt_obj("etf_data:510300:2026-12-18", "etf_data", "2026-12-18", 0),
        _receipt_obj("candidate_b:cn:snapshot", "candidate_b", "2026-12-18", 1),
        _receipt_obj("official_calendar:cn:snapshot", "official_calendar", "2026-12-18", 2),
    ]
    _sr_body = {
        "schema": _sr.SCHEMA, "receipt_kind": "normalized-snapshot-input-receipt-ledger (not raw HTTP transaction trace)",
        "generated_at": "2026-12-19T09:00:00", "as_of": "2026-12-18",
        "required_fields": list(_sr.REQUIRED_FIELDS),
        "coverage": {"etf_required": 1, "etf_receipts": 1, "etf_missing": [],
                     "candidate_b_ok": True, "calendar_ok": True, "receipts_total": 3,
                     "receipts_with_all_required_fields": 3, "all_required_fields": True,
                     "scope": "etf_data+candidate_b+official_calendar normalized receipts (fixture)",
                     "all_report_inputs_covered": False},
        "receipts": _recs,
    }
    _sr_body["canonical_payload_sha256"] = _hashlib.sha256(json.dumps(
        _sr_body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    _jwrite(out / "source_receipts.json", _sr_body)
    report_seal.build_key_values(root, out, day=DAY, scr_dir=scr)
    screen_html = (
        "<html><body><div class='claim-summary'>"
        f"<span data-claim='counts.total' data-claim-value='2'>2</span>"
        f"<span data-claim='counts.selected' data-claim-value='1'>1</span>"
        f"<span data-claim='counts.rejected' data-claim-value='1'>1</span>"
        f"<span data-claim='counts.unjudged' data-claim-value='0'>0</span>"
        "</div></body></html>")
    dist_html = "<html><body>distribution</body></html>"
    html = (
        "<!doctype html><html><head><meta charset='utf-8'></head><body>"
        "<script type='application/json' id='doc-scr'>" + json.dumps(screen_html) + "</script>"
        "<script type='application/json' id='doc-dist'>" + json.dumps(dist_html) + "</script>"
        "</body></html>")
    (out / f"估值分布与选指报告_2026-12-19.html").write_text(html, encoding="utf-8")
    if not issue:
        return {"root": root, "out": out, "scr": scr, "dist": dist, "html": out / "估值分布与选指报告_2026-12-19.html"}
    report_delivery.build_manifest(root, out, day=DAY)
    rep = __import__("report_audit").audit(root, out)
    if anchor and rep.get("passed"):
        import anchor_manager
        anchor_manager.anchor_generation(root, out)
    return {"root": root, "out": out, "scr": scr, "dist": dist,
            "html": out / "估值分布与选指报告_2026-12-19.html",
            "manifest": json.loads((out / "generation_manifest.json").read_text(encoding="utf-8")),
            "audit": rep}
