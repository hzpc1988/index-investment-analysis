# -*- coding: utf-8 -*-
"""单指数报告（功能三）独立 oracle 审计。

只接受 `number_manifest.json` 声明的冻结原始输入
`single_oracle_inputs_*.json.gz`，交给独立模块 `single_oracle_ext.evaluate`
完整复算：最后有效值/完整分位历史、按原始价格与策略参数重放回测并从重放
现金流独立求 XIRR、独立重建 PIT 财务与 FinSummary（latest/qoq/status/marker/
分位）。结果同时写入 `single_oracle_audit.json`（带输入/清单/检查器 sha256
绑定）与兼容旧名 `single_audit_report_<suffix>.json`。

不导入生产计算/渲染模块；不签 seal。旧 v449 evidence-only 审计路径已删除，
缺失 `oracle_inputs` 时直接 fail-closed。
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
            "limitation": "仅接受冻结原始输入并完整重放估值/回测/财务 FinSummary "
                          "的独立对照（不签 seal）。"}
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
    ev_path: pathlib.Path | None = None
    if ev_name and pathlib.Path(ev_name).name == ev_name:
        ev_path = manifest_path.parent / ev_name
    if not inputs_name:
        # 旧 v449 证据审计已删除：当前单指数审计只接受冻结 oracle_inputs 完整重放。
        _check(checks, "single.oracle_inputs_required", False,
               error="旧版单指数证据审计已删除；number_manifest 必须提供冻结 oracle_inputs")
        report = {**base, "checks": checks, "evidence_file": ev_name,
                  "oracle_inputs": inputs_name}
        _write_report(manifest_path, report)
        return report
    # ---------------- v466：冻结输入独立 oracle（完整重放/财务重建）
    ext_result: dict[str, Any] | None = None
    inputs_sha = ""
    oracle_sha = ""
    oracle_audit_written = False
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
    ext_audit = {
        "schema": _SCHEMA_ORACLE_AUDIT,
        "passed": passed_ext,
        "ok": passed_ext,
        "checks": checks,
        "coverage": (ext_result.get("coverage") if ext_result else _empty_ext_coverage()),
        "unsupported": (ext_result.get("unsupported", []) if ext_result else []),
        "manifest": manifest_path.name,
        "manifest_sha256": C.sha256_file(manifest_path),
        "inputs_file": inputs_name,
        "inputs_sha256": inputs_sha,
        "oracle_file": _ORACLE_MODULE,
        "oracle_sha256": oracle_sha,
        "evidence_file": ev_name,
        "evidence_sha256": (C.sha256_file(ev_path)
                            if ev_path is not None and ev_path.is_file() else ""),
        "generated_at": generated_at,
    }
    (manifest_path.parent / _ORACLE_AUDIT_NAME).write_bytes(C.canonical_bytes(ext_audit))
    oracle_audit_written = True
    passed = bool(checks) and all(bool(c.get("ok")) for c in checks) and passed_ext
    report = {**base, "passed": passed, "checks": checks, "coverage": coverage,
              "evidence_file": ev_name,
              "evidence_sha256": (C.sha256_file(ev_path)
                                  if ev_path is not None and ev_path.is_file() else ""),
              "manifest_sha256": C.sha256_file(manifest_path),
              "checker_sha256": C.checker_sha256(pathlib.Path(__file__).resolve().parent),
              "generated_at": generated_at}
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
