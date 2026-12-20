# -*- coding: utf-8 -*-
"""v449 单指数报告（功能三）独立 oracle 审计：最新分位 / XIRR / 同起始 BH。

从冻结的 `single_oracle_evidence_*.json` 原始序列/执行现金流独立复算，与
`number_manifest.json` 对账；不导入生产计算/渲染模块。输出
`single_audit_report_<code>_<date>.json`。本审计不签 seal（单文件 atlas 交付
协议之外的附加证据）；只对已冻结资金流/端点复算公式，不重新模拟策略规则。
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
from typing import Any

import audit_oracle as AO
import report_contract as C


def _check(checks: list[dict[str, Any]], cid: str, ok: bool, **extra: Any) -> None:
    row: dict[str, Any] = {"id": cid, "ok": bool(ok)}
    row.update(extra)
    checks.append(row)


def _write_report(manifest_path: pathlib.Path, report: dict[str, Any]) -> pathlib.Path:
    ev_name = str(report.get("evidence_file") or "")
    stem = pathlib.Path(ev_name).stem
    suffix = stem.replace("single_oracle_evidence_", "")
    out = manifest_path.with_name(f"single_audit_report_{suffix}.json" if suffix else "single_audit_report.json")
    out.write_bytes(C.canonical_bytes(report))
    return out


def audit_single(manifest_path: pathlib.Path) -> dict[str, Any]:
    manifest_path = pathlib.Path(manifest_path).resolve()
    base = {"schema": "iia-single-audit-report/1", "manifest": manifest_path.name,
            "passed": False, "checks": [], "coverage": {},
            "limitation": "复算分位/XIRR/同起始BH公式；基于冻结执行现金流与端点，不重跑策略状态机。"}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        report = {**base, "error": f"manifest 不可读：{type(exc).__name__}"}
        _write_report(manifest_path, report)
        return report
    checks: list[dict[str, Any]] = []
    ev_name = str(manifest.get("oracle_evidence") or "")
    if not ev_name or pathlib.Path(ev_name).name != ev_name:
        _check(checks, "single.evidence_file", False, error="number_manifest 缺 oracle_evidence 或路径非法")
        report = {**base, "checks": checks, "evidence_file": ev_name}
        _write_report(manifest_path, report)
        return report
    try:
        evidence = json.loads((manifest_path.parent / ev_name).read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        _check(checks, "single.evidence_file", False, error=f"{type(exc).__name__}: {exc}")
        report = {**base, "checks": checks, "evidence_file": ev_name}
        _write_report(manifest_path, report)
        return report
    _check(checks, "single.evidence_schema", evidence.get("schema") == "iia-single-oracle-evidence/1")
    coverage: dict[str, Any] = {}

    # 1) 最新估值分位独立扩张 rank
    latest = manifest.get("latest") or {}
    pct = latest.get("pct") or {}
    pct_issues: list[str] = []
    pct_required = pct_covered = 0
    series = ((evidence.get("latest") or {}).get("series") or {})
    for metric, reported in pct.items():
        if reported is None:
            continue
        pct_required += 1
        vals = series.get(metric)
        if not isinstance(vals, list) or not vals:
            pct_issues.append(f"{metric}:missing_series")
            continue
        try:
            expected = AO.latest_available_valuation_percentile_missing(vals)
        except Exception as exc:  # noqa: BLE001
            pct_issues.append(f"{metric}:{type(exc).__name__}")
            continue
        if expected is None or not AO.close_enough(expected, float(reported), abs_tol=1e-9, rel_tol=0.0):
            pct_issues.append(f"{metric}:{reported!r}!={expected!r}")
            continue
        lv = latest.get(metric)
        if lv is not None:
            last_val = next((v for v in reversed(vals) if v is not None), None)
            if last_val is not None and not AO.close_enough(float(lv), float(last_val), abs_tol=1e-9, rel_tol=0.0):
                pct_issues.append(f"{metric}:latest_value {lv!r}!={last_val!r}")
                continue
        pct_covered += 1
    coverage["latest_pct"] = {"required": pct_required, "covered": pct_covered}
    _check(checks, "single.oracle.percentile", pct_required > 0 and not pct_issues,
           **({"issues": pct_issues} if pct_issues else {}))

    # 2) XIRR / 同起始 BH 独立复算
    backtest = manifest.get("backtest") or {}
    bt_ev = evidence.get("backtest") or {}
    xirr_bad: list[str] = []
    bh_bad: list[str] = []
    bt_req = bt_cov = 0
    for metric, prod in backtest.items():
        bt_req += 1
        ev = bt_ev.get(metric)
        if not isinstance(ev, dict):
            xirr_bad.append(f"{metric}:missing_evidence")
            bh_bad.append(f"{metric}:missing_evidence")
            continue
        flows = []
        try:
            for flow in ev.get("flows") or []:
                d = dt.date.fromisoformat(str(flow[0])[:10])
                flows.append((d, float(flow[1])))
        except Exception as exc:  # noqa: BLE001
            xirr_bad.append(f"{metric}:flows_invalid:{type(exc).__name__}")
            flows = []
        if flows:
            expected_x = AO.xirr(flows)
            if not AO.close_enough(expected_x, prod.get("xirr")):
                xirr_bad.append(f"{metric}:{prod.get('xirr')!r}!={expected_x!r}")
        elif prod.get("xirr") is not None:
            xirr_bad.append(f"{metric}:no_flows_but_prod_xirr")
        expected_bh = AO.same_start_buy_hold(ev.get("last_price"), ev.get("first_buy_price"))
        if not AO.close_enough(expected_bh, prod.get("bh_same_start")):
            bh_bad.append(f"{metric}:{prod.get('bh_same_start')!r}!={expected_bh!r}")
        else:
            if ev.get("annualized_bh") is not None and prod.get("annualized_bh") is not None:
                if not AO.close_enough(float(ev["annualized_bh"]), float(prod["annualized_bh"])):
                    bh_bad.append(f"{metric}:annualized {prod['annualized_bh']!r}!={ev['annualized_bh']!r}")
                    continue
            bt_cov += 1
    coverage["backtest"] = {"required": bt_req, "covered": bt_cov}
    _check(checks, "single.oracle.xirr", not xirr_bad, **({"issues": xirr_bad} if xirr_bad else {}))
    _check(checks, "single.oracle.bh_same_start", not bh_bad, **({"issues": bh_bad} if bh_bad else {}))
    _check(checks, "single.coverage", bt_req == bt_cov and pct_req_ok(pct_required, pct_covered),
           required=bt_req, covered=bt_cov)
    passed = bool(checks) and all(c["ok"] for c in checks)
    report = {**base, "passed": passed, "checks": checks, "coverage": coverage,
              "evidence_file": ev_name, "evidence_sha256": C.sha256_file(manifest_path.parent / ev_name),
              "manifest_sha256": C.sha256_file(manifest_path),
              "checker_sha256": C.checker_sha256(pathlib.Path(__file__).resolve().parent),
              "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds")}
    _write_report(manifest_path, report)
    return report


def pct_req_ok(required: int, covered: int) -> bool:
    return required > 0 and required == covered
