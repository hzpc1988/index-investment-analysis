# -*- coding: utf-8 -*-
"""v446+ 交付协议测试夹具：在临时仓库生成一个可独立审计的最小封存包。"""
from __future__ import annotations

import copy
import csv
import html
import io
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


def _copy_checker_files(root: pathlib.Path, version: str = "446") -> None:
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
    (root / "VERSION").write_text(f"{version}\n", encoding="utf-8")


def _row_selected(*, warning_variant: str = "none", warning_note: str | None = None) -> dict:
    """旧最小行保持默认无提示；新版本可构造未证实/非规模提示两种真实公开形态。"""
    if warning_variant not in ("none", "other", "unproven"):
        raise ValueError(f"unknown warning_variant: {warning_variant}")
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
    row = {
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
    if warning_variant == "unproven":
        label = "未证实为该指数规模最大的合格 ETF"
        unproven_note = (f"{label}：另有 1 只候选资料不全，"
                         "可能规模更大或同规模更优。")
        etf["size_max_proven"] = False
        etf["size_max_label"] = label
        other = copy.deepcopy(etf)
        other.pop("size_max_proven", None)
        other.pop("size_max_label", None)
        other.update({
            "code": "510999", "name": "候补ETF", "data_fresh": False,
            "fresh_reason": "日期或交易数据未核实", "tier": "L0",
            "verification_state": "unknown",
            "verification_reason": "日期或交易数据未核实",
            "oracle_other_checks": "unknown",
        })
        row["etfs"] = [etf, other]
        row["etf_decision"].update({
            "unknown_candidates": ["510999"], "unknown_count": 1,
            "size_max_proven": False,
            "oracle": {
                "decision": "pass", "reason": "qualified_max_unproven",
                "selected_code": "510300", "threats": ["510999"],
                "size_yuan": "300000000.00000",
            },
        })
        row["size_max_proven"] = False
        row["size_max_label"] = label
        row["note"] = unproven_note
    elif warning_variant == "other":
        row["note"] = ("最新数据日期为 2026-12-18（T-1），"
                       "不影响规模最大核验。")
    if warning_note is not None:
        row["note"] = str(warning_note)
    return row


def _row_rejected() -> dict:
    return {
        "area": "cn", "code": "000905", "name": "中证500", "status": "rejected",
        "fail_reason": "etf_premium_over_5", "note": "excluded", "data_end": "2026-12-18",
        "current_pcts": {"PE": 0.0, "PB": 0.0, "PS": 0.0},
        "current_values": {"PE": 1.0, "PB": 1.0, "PS": 1.0},
        "a_speed": 0.0, "low_metrics": [], "c4_metrics": [], "c5_metrics": [],
        "c4": {}, "c5": {}, "c6": {}, "etf": None, "etfs": [], "gate": {},
    }


def _selected_for_surfaces(results: dict) -> list[dict]:
    area_order = {"cn": 0, "hk": 1, "us": 2}
    rows = [r for r in (results.get("rows") or []) if r.get("status") == "selected"]
    return sorted(rows, key=lambda r: (
        -float(r.get("a_speed") or 0.0), str(r.get("name") or ""),
        str(r.get("code") or ""), area_order.get(str(r.get("area") or ""), 9),
    ))


def _surface_identity(r: dict) -> tuple[str, str, str]:
    etf = r.get("etf") or {}
    return (
        f"{r.get('name', '')} {r.get('code', '')}",
        f"{etf.get('code', '')} {etf.get('name', '')}",
        f"{etf.get('size_yi', etf.get('size', ''))} 亿",
    )


def _write_rich_selected_csv(path: pathlib.Path, rows: list[dict]) -> None:
    cols = [
        "名次", "区域", "指数/ETF/规模", "最新正式份额日期", "最新官方净值日期",
        "最新收盘价日期", "持有", "A 综合/季", "当下估值/分位",
        "历史当下估值买入统计", "历史低估区买入统计", "业绩增长", "规模最大核验",
    ]
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for i, r in enumerate(rows, 1):
            ident, price_date, _size = _surface_identity(r)
            etf = r.get("etf") or {}
            w.writerow({
                "名次": i, "区域": r.get("area", ""),
                "指数/ETF/规模": "\n".join((ident, price_date, _size)),
                "最新正式份额日期": etf.get("shares_date", ""),
                "最新官方净值日期": etf.get("nav_date", ""),
                "最新收盘价日期": etf.get("trade_date", ""),
                "持有": "", "A 综合/季": "—", "当下估值/分位": "—",
                "历史当下估值买入统计": "—", "历史低估区买入统计": "—",
                "业绩增长": "—", "规模最大核验": r.get("note") or "",
            })


def _write_rich_report_md(path: pathlib.Path, rows: list[dict], results: dict) -> None:
    counts = results["counts"]
    lines = [
        f"# 选指报告 {ISO}", "",
        f"- 本次 {counts['total']} 只：判定 {counts['judged']}（入选 {counts['selected']} "
        f"/ 否决 {counts['rejected']}）、资料不全 {counts['unjudged']}。", "",
        "## 入选清单", "",
    ]
    selected = _selected_for_surfaces(results)
    if selected:
        lines.append(
            "| 名次 | 指数/ETF/规模 | 最新正式份额日期 | 最新官方净值日期 | 最新收盘价日期 "
            "| A 综合/季 | 当下估值/分位 | 历史当下估值买入统计 | 历史低估区买入统计 "
            "| 业绩增长 | 规模最大核验 |")
        lines.append("|---:|---|---|---|---|---:|---|---|---|---|---|")
        for i, r in enumerate(selected, 1):
            a, b, c = _surface_identity(r)
            first = "<br>".join((a, b, c))
            alert = str(r.get("note") or "").replace("\n", "<br>")
            lines.append(
                f"| {i} | {first} | — | — | — | — | — | — | — | — | {alert} |")
    else:
        lines.append("（本次无入选）")
    lines += ["", "## 否决清单", ""]
    rejected = [r for r in results["rows"] if r.get("status") == "rejected"]
    if rejected:
        lines += ["| 指数 | 代码 | 原因 | 补充 |", "|---|---|---|---|"]
        for r in rejected:
            lines.append(
                f"| {r.get('name', '')} | {r.get('code', '')} | "
                f"{r.get('fail_reason', '')} | {r.get('note', '')} |")
    else:
        lines.append("（无）")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _rich_screen_html(rows: list[dict], results: dict) -> str:
    esc = html.escape
    counts = results["counts"]
    selected = _selected_for_surfaces(results)
    selected_html = ""
    for i, r in enumerate(selected, 1):
        ident, price_date, size = _surface_identity(r)
        etf = r.get("etf") or {}
        code = esc(str(r.get("code") or ""), quote=True)
        etf_code = esc(str(etf.get("code") or ""), quote=True)
        warning = (
            "<div style='font-size:10px;color:#9a5b13;margin-top:3px;line-height:1.4'>"
            f"⚠ {esc(str(r.get('note') or ''))}</div>") if r.get("note") else ""
        first_cell = (
            "<td class='idxcell' rowspan='3'>"
            f"<div class='idx-rank'>全市场 A 第 {i} 名</div>"
            f"<div class='idx-name'>{esc(str(r.get('name') or ''))}</div>"
            f"<div class='idx-code'>{esc(str(r.get('code') or ''))}</div>"
            f"<div class='idx-etfcode'>{etf_code}</div>"
            f"<div class='idx-etfname'>{esc(str(etf.get('name') or ''))}</div>"
            f"<div class='idx-size'>{esc(size)}</div>"
            f"<div class='dates'>{esc(price_date)}</div>{warning}</td>")
        for k in range(3):
            attrs = f" class='sel-row' data-code='{code}' data-rank='{i}'"
            if k == 0:
                selected_html += (
                    f"<tr{attrs}>{first_cell}<td>—</td><td>—</td>"
                    "<td>—</td><td>—</td></tr>")
            else:
                selected_html += f"<tr{attrs}><td>—</td><td>—</td><td>—</td><td>—</td></tr>"
    if not selected:
        selected_html = "<tr><td colspan='5' class='empty'>（本次无入选）</td></tr>"
    summary = (
        "<div class='claim-summary'>"
        f"<span data-claim='counts.total' data-claim-value='{counts['total']}'>{counts['total']}</span>"
        f"<span data-claim='counts.selected' data-claim-value='{counts['selected']}'>{counts['selected']}</span>"
        f"<span data-claim='counts.rejected' data-claim-value='{counts['rejected']}'>{counts['rejected']}</span>"
        f"<span data-claim='counts.unjudged' data-claim-value='{counts['unjudged']}'>{counts['unjudged']}</span>"
        "</div>")
    return (
        "<html><body>" + summary +
        "<div class='section'><h2>入选清单</h2>"
        "<div class='table-wrap'><table class='selected'><thead><tr>"
        "<th>指数/ETF/规模</th><th>当下估值/分位</th><th>历史当下估值买入统计</th>"
        "<th>历史低估区买入统计</th><th>业绩增长</th></tr></thead>"
        f"<tbody>{selected_html}</tbody></table></div></div></body></html>")


def _jwrite(path: pathlib.Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def build_repo(root: pathlib.Path, *, issue: bool = True, anchor: bool = True,
               version: str = "446", warning_variant: str = "none",
               warning_note: str | None = None,
               rich_surfaces: bool | None = None) -> dict:
    """建立最小可审计仓库并（默认）走完整生产器→审计→锚管理链。

    默认仍为 v446 最小旧夹具。``version="481"``（或更高）默认生成真实形态的
    三面入选表，支持无提示、非规模提示与“未证实规模最大”提示。
    """
    root = pathlib.Path(root)
    _copy_checker_files(root, version)
    if rich_surfaces is None:
        rich_surfaces = version != "446"
    out = root / "reports_atlas" / DAY
    scr = root / "reports_screen" / DAY
    dist = root / "reports_distribution" / DAY
    for d in (out, scr, dist):
        d.mkdir(parents=True, exist_ok=True)
    rows = [_row_selected(warning_variant=warning_variant, warning_note=warning_note),
            _row_rejected()]
    counts = {"total": 2, "selected": 1, "rejected": 1, "unjudged": 0,
              "size_unknown": 0, "judged": 2, "data_cutoff": "2026-12-18",
              "conservative_data_end_by_area": {"cn": "2026-12-18"},
              "raw_data_end_by_area": {"cn": "2026-12-18"},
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
    if rich_surfaces:
        _write_rich_selected_csv(scr / "selected.csv", _selected_for_surfaces(results))
    else:
        (scr / "selected.csv").write_text("区域,指数/ETF/规模\ncn,沪深300/510300/3亿\n", encoding="utf-8-sig")
    (scr / "rejected.csv").write_text("区域,代码,名称,否决原因,说明\ncn,000905,中证500,etf_premium_over_5,excluded\n", encoding="utf-8-sig")
    (scr / "unjudged.csv").write_text("区域,代码,名称,原因\n", encoding="utf-8-sig")
    if rich_surfaces:
        _write_rich_report_md(scr / "report.md", rows, results)
    else:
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
    cl = claims.claims_from_results(results, version=version, report_date=ISO, build_id=BID)
    _jwrite(out / "claims.json", cl)
    _jwrite(out / "build_info.json", {"build_id": BID, "version": version,
                                     "targets": {"cn": "2026-12-18"},
                                     "cache_fingerprint": "fp-test", "generated_at": "2026-12-19T09:00:00"})
    _jwrite(out / ".atlas_meta.json", {"version": version, "build_id": BID, "trigger": "选指"})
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
    _etf_codes = []
    for _row in rows:
        if isinstance(_row.get("etf"), dict) and (_row["etf"].get("code")):
            _etf_codes.append(str(_row["etf"]["code"]))
        for _cand in _row.get("etfs") or []:
            if isinstance(_cand, dict) and _cand.get("code"):
                _etf_codes.append(str(_cand["code"]))
    _etf_codes = sorted(set(_etf_codes))
    _recs = [
        _receipt_obj(f"etf_data:{_code}:2026-12-18", "etf_data", "2026-12-18", i)
        for i, _code in enumerate(_etf_codes)
    ]
    _recs += [
        _receipt_obj("candidate_b:cn:snapshot", "candidate_b", "2026-12-18", len(_recs)),
        _receipt_obj("official_calendar:cn:snapshot", "official_calendar", "2026-12-18", len(_recs) + 1),
    ]
    _sr_body = {
        "schema": _sr.SCHEMA, "receipt_kind": "normalized-snapshot-input-receipt-ledger (not raw HTTP transaction trace)",
        "generated_at": "2026-12-19T09:00:00", "as_of": "2026-12-18",
        "required_fields": list(_sr.REQUIRED_FIELDS),
        "coverage": {"etf_required": len(_etf_codes), "etf_receipts": len(_etf_codes), "etf_missing": [],
                     "candidate_b_ok": True, "calendar_ok": True, "receipts_total": len(_recs),
                     "receipts_with_all_required_fields": len(_recs), "all_required_fields": True,
                     "scope": "etf_data+candidate_b+official_calendar normalized receipts (fixture)",
                     "all_report_inputs_covered": False},
        "receipts": _recs,
    }
    _sr_body["canonical_payload_sha256"] = _hashlib.sha256(json.dumps(
        _sr_body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    _jwrite(out / "source_receipts.json", _sr_body)
    report_seal.build_key_values(root, out, day=DAY, scr_dir=scr)
    if rich_surfaces:
        screen_html = _rich_screen_html(rows, results)
    else:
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
