# -*- coding: utf-8 -*-
"""v449：单指数报告独立 oracle 审计（最新分位/XIRR/同起始BH）。"""
from __future__ import annotations

import json
import pathlib
import datetime as dt

import audit_oracle as AO
import single_report_audit


def _write_manifest(tmp_path, *, xirr_override=None):
    # PE/PB/PS 倍数 0 无定义、按缺失跳过；夹具用 100..1（末值 1 → 分位 0%）。
    series = {"PE": [float(x) for x in range(100, 0, -1)],
              "PB": [float(x) for x in range(100, 0, -1)],
              "PS": [float(x) for x in range(100, 0, -1)]}
    pct = {m: AO.latest_available_valuation_percentile_missing(v) for m, v in series.items()}
    flows = [("2021-01-01", -1000.0), ("2022-01-01", 1100.0)]
    x = AO.xirr([(dt.date.fromisoformat(d), f) for d, f in flows])
    bh = AO.same_start_buy_hold(110.0, 100.0)
    ann = AO.annualized_return(bh, 365)
    ev = {
        "schema": "iia-single-oracle-evidence/1", "code": "000300", "area": "cn",
        "as_of": "2026-12-18",
        "latest": {"series": series, "cp": 4000.0, "pct": pct},
        "backtest": {"PE": {"flows": flows, "last_price": 110.0, "first_buy_price": 100.0,
                            "first_buy_date": "2021-01-01", "last_date": "2022-01-01",
                            "calendar_days": 365, "annualized_bh": ann}},
    }
    (tmp_path / "single_oracle_evidence_000300_20261218.json").write_text(
        json.dumps(ev, ensure_ascii=False), encoding="utf-8")
    manifest = {
        "feature": "功能三",
        "latest": {"PE": 1.0, "PB": 1.0, "PS": 1.0, "DYR": 0.0, "cp": 4000.0, "pct": pct},
        "backtest": {"PE": {"xirr": x if xirr_override is None else xirr_override,
                             "bh_same_start": bh, "annualized_bh": ann}},
        "files": ["x.html"], "oracle_evidence": "single_oracle_evidence_000300_20261218.json",
    }
    mp = tmp_path / "number_manifest.json"
    mp.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return mp, ev


def test_v449_single_report_audit_passes_and_detects_tamper(tmp_path):
    mp, ev = _write_manifest(tmp_path)
    rep = single_report_audit.audit_single(mp)
    assert rep["passed"] is True, rep
    ids = {c["id"] for c in rep["checks"]}
    assert {"single.oracle.percentile", "single.oracle.xirr", "single.oracle.bh_same_start"} <= ids
    assert (tmp_path / "single_audit_report_000300_20261218.json").is_file()
    mp2, _ = _write_manifest(tmp_path, xirr_override=0.5)
    rep2 = single_report_audit.audit_single(mp2)
    assert rep2["passed"] is False
    assert any(c["id"] == "single.oracle.xirr" and not c["ok"] for c in rep2["checks"])
