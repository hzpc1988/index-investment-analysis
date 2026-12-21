# -*- coding: utf-8 -*-
"""v449/v466 单指数报告（功能三）独立 oracle 审计。

两层证据：

* v449 legacy：从冻结的 `single_oracle_evidence_*.json` 原始序列/执行现金流
  复核最新分位、XIRR 公式与同起始 BH（不重放策略）。
* v466 P0：若 `number_manifest.json` 声明 `oracle_inputs`，再读取
  `single_oracle_inputs_*.json.gz` 冻结原始输入，交给独立模块
  `single_oracle_ext.evaluate` 完整复算：最后有效值/完整分位历史、按原始
  价格与策略参数重放回测并从重放现金流独立求 XIRR、独立重建 PIT 财务与
  FinSummary（latest/qoq/status/marker/分位）。结果同时写入
  `single_oracle_audit.json`（带输入/清单/检查器 sha256 绑定）与兼容旧名
  `single_audit_report_<suffix>.json`。

不导入生产计算/渲染模块；不签 seal。旧 manifest（无 `oracle_inputs`）的
检查项、文件名与通过条件保持 v449 行为不变。
"""
from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
import pathlib
from typing import Any

import audit_oracle as AO
import report_contract as C

_ORACLE_MODULE = "single_oracle_ext.py"
_ORACLE_AUDIT_NAME = "single_oracle_audit.json"
_SCHEMA_ORACLE_AUDIT = "iia-single-oracle-audit/1"


def _check(checks: list[dict[str, Any]], cid: str, ok: bool, **extra: Any) -> None:
    row: dict[str, Any] = {"id": cid, "ok": bool(ok)}
    row.update(extra)
    checks.append(row)


def _suffix_from(evidence_file: str = "", inputs_file: str = "") -> str:
    """恢复 `<code>_<YYYYMMDD>` 后缀；旧证据优先，缺证据时用冻结输入名。"""
    ev = pathlib.Path(evidence_file).name if evidence_file else ""
    if ev:
        stem = ev[:-5] if ev.endswith(".json") else ev
        key = stem.replace("single_oracle_evidence_", "")
        if key:
            return key
    inp = pathlib.Path(inputs_file).name if inputs_file else ""
    if inp:
        stem = inp
        for ext in (".json.gz", ".gz", ".json"):
            if stem.endswith(ext):
                stem = stem[: -len(ext)]
                break
        key = stem.replace("single_oracle_inputs_", "")
        if key:
            return key
    return ""


def _write_report(manifest_path: pathlib.Path, report: dict[str, Any]) -> pathlib.Path:
    suffix = _suffix_from(str(report.get("evidence_file") or ""),
                          str(report.get("oracle_inputs") or ""))
    out = manifest_path.with_name(f"single_audit_report_{suffix}.json" if suffix else "single_audit_report.json")
    out.write_bytes(C.canonical_bytes(report))
    return out


def _empty_ext_coverage() -> dict[str, Any]:
    return {"required": 0, "covered": 0, "unsupported": 0, "uncovered": 0,
            "not_applicable": 0, "items": [], "by_domain": {}}


def audit_single(manifest_path: pathlib.Path) -> dict[str, Any]:
    manifest_path = pathlib.Path(manifest_path).resolve()
    base = {"schema": "iia-single-audit-report/1", "manifest": manifest_path.name,
            "passed": False, "checks": [], "coverage": {},
            "limitation": "复算分位/XIRR/同起始BH公式；v466 起若提供冻结输入则另做"
                          "完整重放估值/回测/财务 FinSummary 的独立对照（仍不签 seal）。"}
    generated_at = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        report = {**base, "error": f"manifest 不可读：{type(exc).__name__}"}
        _write_report(manifest_path, report)
        return report
    if not isinstance(manifest, dict):
        report = {**base, "error": "manifest 顶层不是 JSON 对象"}
        _write_report(manifest_path, report)
        return report
    checks: list[dict[str, Any]] = []
    coverage: dict[str, Any] = {}
    ev_name = str(manifest.get("oracle_evidence") or "")
    inputs_name = str(manifest.get("oracle_inputs") or "")
    audit_declared = bool(inputs_name or manifest.get("oracle_audit"))
    evidence: dict[str, Any] | None = None
    ev_path: pathlib.Path | None = None

    if ev_name:
        if pathlib.Path(ev_name).name != ev_name:
            _check(checks, "single.evidence_file", False,
                   error="number_manifest 的 oracle_evidence 路径非法")
        else:
            ev_path = manifest_path.parent / ev_name
            try:
                evidence = json.loads(ev_path.read_text(encoding="utf-8"))
            except Exception as exc:  # noqa: BLE001
                _check(checks, "single.evidence_file", False,
                       error=f"{type(exc).__name__}: {exc}")
    elif not audit_declared:
        # 旧 manifest 必须带 oracle_evidence；新 manifest 可以只有冻结输入（如未跑回测）。
        _check(checks, "single.evidence_file", False,
               error="number_manifest 缺 oracle_evidence 或路径非法")
        report = {**base, "checks": checks, "evidence_file": ev_name}
        _write_report(manifest_path, report)
        return report

    if evidence is not None:
        _check(checks, "single.evidence_schema",
               evidence.get("schema") == "iia-single-oracle-evidence/1")
        coverage = {}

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

        # 2) XIRR / 同起始 BH 独立复算（legacy：仅基于自报执行现金流端点）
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
        _check(checks, "single.oracle.xirr", not xirr_bad,
               **({"issues": xirr_bad} if xirr_bad else {}))
        _check(checks, "single.oracle.bh_same_start", not bh_bad,
               **({"issues": bh_bad} if bh_bad else {}))
        _check(checks, "single.coverage", bt_req == bt_cov and pct_req_ok(pct_required, pct_covered),
               required=bt_req, covered=bt_cov)

    # ---------------- v466：冻结输入独立 oracle（完整重放/财务重建）
    ext_start = len(checks)
    ext_result: dict[str, Any] | None = None
    inputs_sha = ""
    oracle_sha = ""
    oracle_audit_written = False
    if audit_declared:
        inputs_ok = bool(inputs_name) and pathlib.Path(inputs_name).name == inputs_name
        inputs_obj: dict[str, Any] | None = None
        if not inputs_ok:
            _check(checks, "single.oracle_inputs_file", False,
                   error="number_manifest 的 oracle_inputs 缺失或路径非法")
        else:
            ipath = manifest_path.parent / inputs_name
            try:
                raw = ipath.read_bytes()
                inputs_sha = hashlib.sha256(raw).hexdigest()
                inputs_obj = json.loads(gzip.decompress(raw).decode("utf-8"))
            except Exception as exc:  # noqa: BLE001
                _check(checks, "single.oracle_inputs_file", False,
                       error=f"{type(exc).__name__}: {exc}")
        if isinstance(inputs_obj, dict):
            try:
                import single_oracle_ext as _soe
                ext_result = _soe.evaluate(inputs_obj, manifest)
            except Exception as exc:  # noqa: BLE001
                _check(checks, "single.oracle.evaluate", False,
                       error=f"{type(exc).__name__}: {exc}")
            else:
                checks.extend(ext_result.get("checks", []))
                coverage["oracle_ext"] = ext_result.get("coverage", {})
                coverage["oracle_ext_unsupported"] = ext_result.get("unsupported", [])
        moddir = pathlib.Path(__file__).resolve().parent
        oracle_path = moddir / _ORACLE_MODULE
        oracle_sha = C.sha256_file(oracle_path) if oracle_path.is_file() else ""
        ext_ok = bool(ext_result is not None and ext_result.get("ok"))
        passed_ext = bool(checks) and all(bool(c.get("ok")) for c in checks) and ext_ok
        ext_checks = checks[ext_start:]
        ext_audit = {
            "schema": _SCHEMA_ORACLE_AUDIT,
            "passed": passed_ext,
            "ok": passed_ext,
            "checks": ext_checks,
            "coverage": (ext_result.get("coverage") if ext_result else _empty_ext_coverage()),
            "unsupported": (ext_result.get("unsupported", []) if ext_result else []),
            "manifest": manifest_path.name,
            "manifest_sha256": C.sha256_file(manifest_path),
            "inputs_file": inputs_name,
            "inputs_sha256": inputs_sha,
            "oracle_file": _ORACLE_MODULE,
            "oracle_sha256": oracle_sha,
            "legacy_checks_passed": all(bool(c.get("ok")) for c in checks[:ext_start]),
            "evidence_file": ev_name,
            "evidence_sha256": (C.sha256_file(ev_path)
                                if ev_path is not None and ev_path.is_file() else ""),
            "generated_at": generated_at,
        }
        (manifest_path.parent / _ORACLE_AUDIT_NAME).write_bytes(C.canonical_bytes(ext_audit))
        oracle_audit_written = True
    else:
        passed_ext = bool(checks) and all(bool(c.get("ok")) for c in checks)

    passed = (bool(checks) and all(bool(c.get("ok")) for c in checks)
              and (passed_ext if audit_declared else True))
    report = {**base, "passed": passed, "checks": checks, "coverage": coverage,
              "evidence_file": ev_name,
              "evidence_sha256": (C.sha256_file(ev_path)
                                  if ev_path is not None and ev_path.is_file() else ""),
              "manifest_sha256": C.sha256_file(manifest_path),
              "checker_sha256": C.checker_sha256(pathlib.Path(__file__).resolve().parent),
              "generated_at": generated_at}
    if audit_declared:
        report.update({
            "oracle_inputs": inputs_name,
            "inputs_sha256": inputs_sha,
            "oracle_audit_file": _ORACLE_AUDIT_NAME if oracle_audit_written else "",
            "oracle_file": _ORACLE_MODULE,
            "oracle_sha256": oracle_sha,
            "oracle_ext_ok": bool(ext_result is not None and ext_result.get("ok")),
            "oracle_ext": ext_result,
        })
    _write_report(manifest_path, report)
    return report


def pct_req_ok(required: int, covered: int) -> bool:
    return required > 0 and required == covered
