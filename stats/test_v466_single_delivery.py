# -*- coding: utf-8 -*-
"""v466 单指数统一交付 profile：合成 bundle 的 manifest/single_audit/verify/锚状态回归。

覆盖：
* 独立受管路径与 report_key，不改 atlas 目录/seal 行为（atlas verify_detail 不接受单指数包）；
* manifest 收编 HTML/CSV/number_manifest/display_manifest/birth_certificates/
  single_oracle_evidence/single_audit_report（及可选冻结输入/P1a raw ledger）；
* single_audit 唯一签发 + 只读快照默认子进程审计 + 原子发布 + 本地账本锚定；
* 任一检查失败不签 seal、不保留旧 seal；
* verify_single_report 的篡改/旧代回滚/锚不可用/交付状态谎报检测；
* P0 钩子（single_oracle_audit.json）与冻结输入 fail-closed。
"""
from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
import pathlib
import shutil

import pytest

import audit_oracle as AO
import contracts
import p1a_raw_receipts as PR
import report_contract as C
import report_verify
import single_delivery
import single_oracle_ext as SOE
import single_report_audit
from stats import percentile as pct_mod

REPO = pathlib.Path(__file__).resolve().parents[1]
AREA, CODE, DAY = "cn", "000300", "20261221"


def _copy_modules(root: pathlib.Path, *, version: str | None = None) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for src in REPO.glob("*.py"):
        shutil.copy2(src, root / src.name)
    (root / "VERSION").write_text(
        version if version is not None else (REPO / "VERSION").read_text(encoding="utf-8"),
        encoding="utf-8")


def _write_bundle(root: pathlib.Path, out: pathlib.Path, *, display: bool = True) -> dict[str, pathlib.Path]:
    """写最小但真实通过 single_report_audit 的单指数 bundle（无 seal/manifest）。"""
    html_name = f"沪深300_000300_分析报告_{DAY}.html"
    csv_name = f"沪深300_000300_汇总_{DAY}.csv"
    ev_name = f"single_oracle_evidence_000300_{DAY}.json"
    in_name = f"single_oracle_inputs_000300_{DAY}.json.gz"
    html_text = (
        "<!doctype html><html><head><meta charset='utf-8'><title>沪深300</title></head>"
        "<body><h1>单指数分析报告</h1><p>合成夹具，仅用于交付协议测试。</p>"
        "<table><tr><th>PE分位</th></tr><tr><td>0.0%</td></tr></table></body></html>"
    )
    (out / html_name).write_text(html_text, encoding="utf-8", newline="\n")
    (out / csv_name).write_text("指标,区,季度\nPE,低估,2026Q3\n", encoding="utf-8-sig")
    # PE/PB/PS 倍数 0 无定义、按缺失跳过；夹具用 100..1（末值 1 → 分位 0%）。
    series = {"PE": [float(x) for x in range(100, 0, -1)],
              "PB": [float(x) for x in range(100, 0, -1)],
              "PS": [float(x) for x in range(100, 0, -1)]}
    # 100 个交易日（< 101 不触发回测），最后一日 = DAY，使冻结输入与文件名一致。
    days: list[dt.date] = []
    d = dt.date.fromisoformat(f"{DAY[:4]}-{DAY[4:6]}-{DAY[6:]}")
    while len(days) < 100:
        if d.weekday() < 5:
            days.append(d)
        d -= dt.timedelta(days=1)
    days.reverse()
    daily_rows = []
    for i, day in enumerate(days):
        daily_rows.append({
            "date": day.isoformat(), "cp": 4000.0 + i * 0.25,
            "r_cp": 4080.0 + i * 0.25,
            "pe_ttm.mcw": series["PE"][i], "pb.mcw": series["PB"][i],
            "ps_ttm.mcw": series["PS"][i],
            "dyr.mcw": 1.0 + i * 0.01, "mc": 1000.0 + i,
        })
    pts = contracts.normalize_daily(daily_rows, code=CODE)
    inputs = SOE.build_inputs(
        area=AREA, code=CODE, name="沪深300", as_of=pts[-1].date,
        cutoff=pts[-1].date, daily=pts, fin_raw=[], fin_used=[], gap_results={},
        backtest={"enabled": True, "display": True, "bounds": [20, 35, 65, 80],
                  "min_days": 100, "buy_max": None, "sell_min": None,
                  "metrics": ["PE", "PB", "PS"],
                  "zone_gate": {"warmup": 100, "low": 0.20, "high": 0.80}})
    pcts = {m: pct_mod.expanding_percentiles_missing(
        [getattr(p, key) for p in pts])
        for m, key in (("PE", "pe"), ("PB", "pb"), ("PS", "ps"))}
    pct = {m: next((x for x in reversed(pcts[m]) if x is not None), None)
           for m in ("PE", "PB", "PS")}
    ev = {
        "schema": "iia-single-oracle-evidence/1", "code": CODE, "area": AREA,
        "as_of": pts[-1].date.isoformat(),
        "latest": {"series": series, "cp": pts[-1].cp, "pct": pct},
        "backtest": {},
    }
    (out / ev_name).write_text(json.dumps(ev, ensure_ascii=False), encoding="utf-8")
    (out / in_name).write_bytes(gzip.compress(
        (json.dumps(inputs, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8"),
        mtime=0))
    manifest = {
        "feature": "功能三",
        "generated_at": "2026-12-21T09:00:00",
        "data_through": pts[-1].date.isoformat(),
        "latest": {"PE": pts[-1].pe, "PB": pts[-1].pb, "PS": pts[-1].ps,
                   "DYR": pts[-1].dyr, "cp": pts[-1].cp, "pct": pct,
                   "pct_history_sha256": {
                       m: SOE.pct_history_digest(pcts[m]) for m in ("PE", "PB", "PS")}},
        "fin": {}, "backtest": {},
        "files": [html_name, csv_name],
        "oracle_evidence": ev_name,
        "oracle_inputs": in_name,
        "oracle_audit": "single_oracle_audit.json",
    }
    mp = out / "number_manifest.json"
    mp.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    if display:
        # v468: generate the manifest from the final HTML with the real scanner so
        # the independent token-level re-scan is identical.
        import number_display as _nd
        dm = _nd.manifest_html(html_text, "功能三", html_name)
        (out / "display_manifest.json").write_text(json.dumps(dm, ensure_ascii=False), encoding="utf-8")
        version = (root / "VERSION").read_text(encoding="utf-8").strip()
        cert = {
            "feature": "功能三", "version": version,
            "display_sha256": C.sha256_file(out / "display_manifest.json"),
            "number_sha256": C.sha256_file(mp),
            "count": dm["count"],
            "certs": [{"id": f"功能三-{i:06d}"} for i in range(1, dm["count"] + 1)],
        }
        (out / "birth_certificates.json").write_text(json.dumps(cert, ensure_ascii=False), encoding="utf-8")
    rep = single_report_audit.audit_single(mp)
    assert rep["passed"] is True, rep
    return {"html": out / html_name, "csv": out / csv_name, "evidence": out / ev_name,
            "inputs": out / in_name,
            "audit_report": out / f"single_audit_report_000300_{DAY}.json",
            "number_manifest": mp}


def _make_repo(tmp_path: pathlib.Path, *, display: bool = True,
               version: str = "465") -> tuple[pathlib.Path, pathlib.Path, dict]:
    # 默认显式走 v465 legacy 兼容夹具；v>=466/467 的强制证据由 v469 回归测试覆盖。
    root = tmp_path / "repo"
    _copy_modules(root, version=version)
    out = root / "reports_single" / AREA / CODE / DAY
    out.mkdir(parents=True, exist_ok=True)
    files = _write_bundle(root, out, display=display)
    return root, out, files


def _add_raw_ledger(root: pathlib.Path, out: pathlib.Path) -> None:
    archive_dir = root / ".iia_traces" / "single-v466"
    (archive_dir / "raw").mkdir(parents=True, exist_ok=True)
    raw_bytes = b'{"ok":true,"rows":[]}'
    (archive_dir / "raw" / "0.json").write_bytes(raw_bytes)
    raw_sha = hashlib.sha256(raw_bytes).hexdigest()
    receipt = {
        "receipt_id": "fundamental:000300:2026-12-18", "domain": "fundamental",
        "input_key": "cn/000300", "source": "fixture", "endpoint": "https://example.invalid/",
        "method": "GET", "request_fingerprint_sha256": "c" * 64,
        "request_params_redacted": {"code": CODE}, "as_of": "2026-12-18",
        "data_date": "2026-12-18", "fetch_started_at": "2026-12-21T09:00:00+08:00",
        "fetch_ended_at": "2026-12-21T09:00:01+08:00", "http_status": 200,
        "business_status": "ok", "attempt_index": 0, "rate_limit_headers": {},
        "pagination_complete": True, "parser_version": "fixture/1", "unit_currency": "CNY",
        "raw_response_sha256": raw_sha, "raw_stored_sha256": raw_sha,
        "raw_response_bytes": len(raw_bytes), "raw_response_path": "raw/0.json",
        "canonical_payload_sha256": "d" * 64, "canonicalization_version": "fixture/1",
        "evidence_grade": "raw_wire", "success": True,
    }
    cal = root / "market_calendar.json"
    if not cal.is_file():
        cal.write_bytes(b'{"markets":{}}\n')
    cal_bytes = cal.read_bytes()
    cal_sha = hashlib.sha256(cal_bytes).hexdigest()
    (archive_dir / "raw" / f"static-calendar-{cal_sha}.json").write_bytes(cal_bytes)
    cal_receipt = {
        "receipt_id": "static:official_calendar:cn", "domain": "official_calendar_static",
        "input_key": "cn", "source": "official_calendar_static_file",
        "endpoint": "file://market_calendar.json", "method": "FILE",
        "request_fingerprint_sha256": hashlib.sha256(b"official_calendar:cn").hexdigest(),
        "request_params_redacted": {"path": "market_calendar.json"},
        "as_of": "2026-12-21", "data_date": "2026-12-21",
        "fetch_started_at": "2026-12-21T09:00:00+08:00",
        "fetch_ended_at": "2026-12-21T09:00:01+08:00",
        "http_status": 200, "business_status": "ok", "attempt_index": 0,
        "rate_limit_headers": {}, "pagination_complete": True,
        "parser_version": "official-calendar/1", "unit_currency": "",
        "raw_response_sha256": cal_sha, "raw_response_bytes": len(cal_bytes),
        "raw_response_path": f"raw/static-calendar-{cal_sha}.json",
        "canonical_payload_sha256": cal_sha, "canonicalization_version": "fixture/1",
        "evidence_grade": "static_official_file", "success": True,
    }
    ledger = {
        "schema": PR.SCHEMA, "day": DAY, "generated_at": "2026-12-21T09:00:01+08:00",
        "archive_rel": ".iia_traces/single-v466", "receipts": [receipt, cal_receipt],
        "transaction_count": 1, "receipt_count": 2, "success_receipts": 2,
        "failed_attempts": 0, "trace_canonical_hash": "b" * 64,
        "coverage": {"p1a_complete": True, "all_report_inputs_covered": True},
        "domains": {"fundamental": {"required": 1, "covered": 1, "missing_count": 0}},
    }
    ledger["canonical_payload_sha256"] = hashlib.sha256(
        json.dumps({k: v for k, v in ledger.items() if k != "canonical_payload_sha256"},
                   ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    (out / "p1a_raw_receipts.json").write_text(json.dumps(ledger, ensure_ascii=False), encoding="utf-8")
    am = PR.build_archive_manifest(ledger, archive_dir)
    (out / "p1a_raw_archive_manifest.json").write_text(json.dumps(am, ensure_ascii=False), encoding="utf-8")


def _ledger_env(monkeypatch, tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / "anchor_ledger.jsonl"
    monkeypatch.setenv("IIA_ANCHOR_LEDGER", str(path))
    return path


def test_v466_single_finalize_inprocess_issues_profile_seal_and_verifies(tmp_path, monkeypatch):
    ledger = _ledger_env(monkeypatch, tmp_path)
    monkeypatch.setenv("IIA_AUDIT_INPROCESS", "1")
    monkeypatch.setenv(single_delivery.TEST_INPROCESS_ENV, "1")
    root, out, files = _make_repo(tmp_path)
    res = single_delivery.finalize_single_report(root, out, AREA, CODE, DAY)
    assert res["passed"] is True, res.get("audit")
    assert res["delivery_state"] == "sealed_unanchored"
    assert res["snapshot"]["frozen"] is True
    assert res["audit"]["seal_issued"] is True
    assert not pathlib.Path(res["publication"]["snapshot"]).exists()

    seal = json.loads((out / "seal.json").read_text(encoding="utf-8"))
    manifest = json.loads((out / "generation_manifest.json").read_text(encoding="utf-8"))
    audit_rep = json.loads((out / "audit_report.json").read_text(encoding="utf-8"))
    rk = f"single/{AREA}/{CODE}/{DAY}"
    assert seal["schema"] == C.SCHEMA_SEAL and seal["profile"] == "single"
    assert seal["report_key"] == rk and manifest["report_key"] == rk
    assert seal["status"] == "complete" and seal["audit_passed"] is True
    assert seal["bundle_root"] == "."
    assert seal["generation_id"] == manifest["generation_id"] == audit_rep["inputs"]["generation_id"]
    assert seal["build_id"] and seal["build_id"] == manifest["build_id"]
    assert seal["version"] == (root / "VERSION").read_text(encoding="utf-8").strip()
    assert seal["report_date"] == DAY and seal["area"] == AREA and seal["code"] == CODE
    assert seal["counts"] is None and manifest["counts"] is None
    assert seal["embedded"] == {} and manifest["embedded"] == {}
    assert seal["report"] == manifest["report"]
    assert seal["report"]["path"] == files["html"].relative_to(root).as_posix()
    assert seal["checker_sha256"] == C.single_checker_sha256(root)
    assert "plan_sha256" not in seal and "plan_sha256" not in audit_rep
    assert seal["audit_report_sha256"] == C.sha256_file(out / "audit_report.json")
    assert seal["manifest_sha256"] == C.sha256_file(out / "generation_manifest.json")
    assert manifest["input_snapshot_root_sha256"] == C.snapshot_root_sha256(
        manifest["report"], manifest["embedded"], manifest["artifacts"])

    roles = {a["role"] for a in manifest["artifacts"]}
    expected = {
        "single/number_manifest.json",
        f"single/single_oracle_evidence_000300_{DAY}.json",
        f"single/single_audit_report_000300_{DAY}.json",
        "single/display_manifest.json", "single/birth_certificates.json",
        f"single/沪深300_000300_汇总_{DAY}.csv",
    }
    assert expected <= roles
    assert "single/generation_manifest.json" not in roles
    seal_roles = {a["role"] for a in seal["artifacts"]}
    assert seal_roles == roles | {"single/generation_manifest.json"}
    ma = next(a for a in seal["artifacts"] if a["role"] == "single/generation_manifest.json")
    assert ma["sha256"] == C.sha256_file(out / "generation_manifest.json")
    assert manifest["single_audit_report_sha256"] == C.sha256_file(files["audit_report"])
    assert manifest["single_oracle_evidence_sha256"] == C.sha256_file(files["evidence"])

    assert audit_rep["schema"] == C.SCHEMA_AUDIT
    assert audit_rep["passed"] is True and audit_rep["seal_issued"] is False
    assert audit_rep["auditor"] == single_delivery.SINGLE_AUDITOR_ID
    assert audit_rep["checker_sha256"] == seal["checker_sha256"]
    assert all(c["ok"] for c in audit_rep["checks"])
    ids = {c["id"] for c in audit_rep["checks"]}
    assert {"manifest.artifacts", "report.hash", "bundle.closure", "single.audit_frozen",
            "single.audit_report", "single.p0.oracle_audit", "single.frozen_inputs",
            "single.display_manifest", "single.birth_certificates"} <= ids

    ds = json.loads((out / "delivery_state.json").read_text(encoding="utf-8"))
    assert ds["schema"] == C.SCHEMA_DELIVERY_STATE
    assert ds["report_key"] == rk and ds["generation_id"] == seal["generation_id"]
    assert ds["seal_sha256"] == C.sha256_file(out / "seal.json")
    assert ds["delivery_state"] == "sealed_unanchored" and ds["anchored"] is False
    assert ds["anchor_state"] == "unanchored"
    assert (out / "anchor_receipt.json").is_file()
    assert rk in ledger.read_text(encoding="utf-8")
    assert not (out / ".building").exists()

    detail = single_delivery.verify_single_report(root, out)
    assert detail["ok"] is True and detail["integrity_ok"] is True, detail["errors"]
    assert detail["delivery_state"] == "sealed_unanchored"
    assert detail["anchor_state"] == "unanchored" and detail["anchored"] is False
    assert detail["profile"] == "single" and detail["report_key"] == rk
    assert detail["checks"] and all(c["ok"] for c in detail["checks"])
    assert report_verify.verify_single_report(root, out)["ok"] is True
    # atlas 专用 verify 不接受单指数包，且本次交付未创建任何 atlas 目录/seal。
    assert report_verify.verify_detail(root, out)["ok"] is False
    assert not (root / "reports_atlas").exists()
    assert not (root / "reports_screen").exists()


def test_v466_single_finalize_default_subprocess_auditor(tmp_path, monkeypatch):
    _ledger_env(monkeypatch, tmp_path)
    monkeypatch.delenv("IIA_AUDIT_INPROCESS", raising=False)
    monkeypatch.delenv(single_delivery.TEST_INPROCESS_ENV, raising=False)
    root, out, _files = _make_repo(tmp_path)
    res = single_delivery.finalize_single_report(root, out, AREA, CODE, DAY)
    assert res["passed"] is True, res.get("audit")
    assert res["audit"].get("seal_issued") is True
    assert res["audit"].get("auditor") == single_delivery.SINGLE_AUDITOR_ID
    detail = single_delivery.verify_single_report(root, out)
    assert detail["ok"] is True and detail["delivery_state"] == "sealed_unanchored", detail["errors"]


def test_v466_single_audit_failure_never_issues_or_keeps_seal(tmp_path, monkeypatch):
    _ledger_env(monkeypatch, tmp_path)
    monkeypatch.setenv("IIA_AUDIT_INPROCESS", "1")
    monkeypatch.setenv(single_delivery.TEST_INPROCESS_ENV, "1")
    root, out, files = _make_repo(tmp_path)
    single_delivery.build_single_manifest(root, out, AREA, CODE, DAY)
    # 清单构建后篡改 CSV：哈希闭包失败 → 不签 seal。
    C.set_readonly(files["csv"], False)
    files["csv"].write_text("tampered\n", encoding="utf-8")
    rep = single_delivery.single_audit(root, out)
    assert rep["passed"] is False and rep["seal_issued"] is False
    failed = {c["id"] for c in rep["checks"] if not c["ok"]}
    assert "manifest.artifacts" in failed
    assert not (out / "seal.json").exists()
    assert not (out / "audit_report.json").exists()
    assert (out / "audit_failure.json").is_file()
    assert single_delivery.verify_single_report(root, out)["ok"] is False

    # 正常签发后再篡改 HTML：single_audit 失败必须移除旧 seal/audit_report。
    root2, out2, files2 = _make_repo(tmp_path / "second")
    res = single_delivery.finalize_single_report(root2, out2, AREA, CODE, DAY)
    assert res["passed"] is True
    assert (out2 / "seal.json").is_file()
    C.set_readonly(files2["html"], False)
    files2["html"].write_text(files2["html"].read_text(encoding="utf-8") + "<!-- tamper -->", encoding="utf-8")
    rep2 = single_delivery.single_audit(root2, out2)
    assert rep2["passed"] is False and rep2["seal_issued"] is False
    assert "report.hash" in {c["id"] for c in rep2["checks"] if not c["ok"]}
    assert not (out2 / "seal.json").exists()
    assert not (out2 / "audit_report.json").exists()
    assert (out2 / "audit_failure.json").is_file()
    detail = single_delivery.verify_single_report(root2, out2)
    assert detail["ok"] is False and detail["delivery_state"] == "invalid"


def test_v466_single_display_manifest_semantic_gate(tmp_path, monkeypatch):
    _ledger_env(monkeypatch, tmp_path)
    # 1) display_manifest 与最终 HTML 的哈希绑定断裂，其余哈希闭包重算后仍应被审计拒绝。
    root, out, _files = _make_repo(tmp_path)
    dm = json.loads((out / "display_manifest.json").read_text(encoding="utf-8"))
    dm["html_sha256"] = "0" * 64
    (out / "display_manifest.json").write_text(json.dumps(dm, ensure_ascii=False), encoding="utf-8")
    bc = json.loads((out / "birth_certificates.json").read_text(encoding="utf-8"))
    bc["display_sha256"] = C.sha256_file(out / "display_manifest.json")
    (out / "birth_certificates.json").write_text(json.dumps(bc, ensure_ascii=False), encoding="utf-8")
    single_delivery.build_single_manifest(root, out, AREA, CODE, DAY)
    rep = single_delivery.single_audit(root, out)
    assert rep["passed"] is False and rep["seal_issued"] is False
    assert "single.display_manifest" in {c["id"] for c in rep["checks"] if not c["ok"]}
    assert "single.birth_certificates" not in {c["id"] for c in rep["checks"] if not c["ok"]}
    assert not (out / "seal.json").exists()

    # 2) 真实 run.py 输出在 Windows 上为 CRLF，display_manifest 记录规范化文本哈希；
    #    v468 要求 ambiguous==0 且 token 级重扫一致，规范化哈希绑定仍通过。
    root2 = tmp_path / "crlf" / "repo"
    _copy_modules(root2, version="465")
    out2 = root2 / "reports_single" / AREA / CODE / DAY
    out2.mkdir(parents=True)
    _write_bundle(root2, out2)
    html = out2 / f"沪深300_000300_分析报告_{DAY}.html"
    crlf_bytes = html.read_bytes().replace(b"</h1>", b"</h1>\r\n")
    html.write_bytes(crlf_bytes)
    dm2 = json.loads((out2 / "display_manifest.json").read_text(encoding="utf-8"))
    dm2["html_sha256"] = C.sha256_text(crlf_bytes.decode("utf-8").replace("\r\n", "\n"))
    (out2 / "display_manifest.json").write_text(json.dumps(dm2, ensure_ascii=False), encoding="utf-8")
    bc2 = json.loads((out2 / "birth_certificates.json").read_text(encoding="utf-8"))
    bc2["display_sha256"] = C.sha256_file(out2 / "display_manifest.json")
    (out2 / "birth_certificates.json").write_text(json.dumps(bc2, ensure_ascii=False), encoding="utf-8")
    single_delivery.build_single_manifest(root2, out2, AREA, CODE, DAY)
    rep2 = single_delivery.single_audit(root2, out2)
    assert rep2["passed"] is True, [(c["id"], c.get("bad") or c.get("error"))
                                    for c in rep2["checks"] if not c["ok"]]
    assert rep2["coverage"]["display_manifest"]["html_sha256_match"] == "newline_normalized"
    assert rep2["coverage"]["display_manifest"]["ambiguous"] == 0
    # ambiguous 非零（旧口径残留）现在必须阻断签发。
    dm2["ambiguous"] = 1
    C.set_readonly(out2 / "display_manifest.json", False)
    (out2 / "display_manifest.json").write_text(json.dumps(dm2, ensure_ascii=False), encoding="utf-8")
    bc2["display_sha256"] = C.sha256_file(out2 / "display_manifest.json")
    C.set_readonly(out2 / "birth_certificates.json", False)
    (out2 / "birth_certificates.json").write_text(json.dumps(bc2, ensure_ascii=False), encoding="utf-8")
    single_delivery.build_single_manifest(root2, out2, AREA, CODE, DAY)
    rep3 = single_delivery.single_audit(root2, out2)
    assert rep3["passed"] is False and rep3["seal_issued"] is False
    assert "single.display_manifest" in {c["id"] for c in rep3["checks"] if not c["ok"]}


def test_v466_single_p0_oracle_audit_gate_fail_closed(tmp_path, monkeypatch):
    _ledger_env(monkeypatch, tmp_path)
    # 旧 bundle 上出现 single_oracle_audit.json 但缺 inputs/oracle 绑定 → fail-closed。
    root, out, _files = _make_repo(tmp_path / "unbound")
    (out / "single_oracle_audit.json").write_text(json.dumps({
        "schema": "iia-single-oracle-audit/1", "passed": True, "ok": True,
        "checks": [{"id": "single.ext.valuation", "ok": True}],
        "coverage": {"required": 1, "covered": 1, "unsupported": [], "uncovered": []},
        "unsupported": [], "manifest_sha256": C.sha256_file(out / "number_manifest.json"),
    }, ensure_ascii=False), encoding="utf-8")
    single_delivery.build_single_manifest(root, out, AREA, CODE, DAY)
    rep = single_delivery.single_audit(root, out)
    assert rep["passed"] is False and rep["seal_issued"] is False
    assert "single.p0.oracle_audit" in {c["id"] for c in rep["checks"] if not c["ok"]}
    assert not (out / "seal.json").exists()

    # 绑定齐全但 passed=False / coverage.uncovered>0 → 同样拒绝签发。
    root2, out2, _files2 = _make_repo(tmp_path / "failed")
    inputs_name = f"single_oracle_inputs_000300_{DAY}.json.gz"
    (out2 / inputs_name).write_bytes(gzip.compress(json.dumps({
        "schema": "iia-single-oracle-inputs/1", "area": AREA, "code": CODE,
    }).encode("utf-8")))
    oa = {
        "schema": "iia-single-oracle-audit/1", "passed": False, "ok": False,
        "checks": [{"id": "single.ext.valuation", "ok": False, "detail": "tampered"}],
        "coverage": {"required": 2, "covered": 1, "unsupported": 0, "uncovered": 1},
        "unsupported": [],
        "manifest": "number_manifest.json",
        "manifest_sha256": C.sha256_file(out2 / "number_manifest.json"),
        "inputs_file": inputs_name, "inputs_sha256": C.sha256_file(out2 / inputs_name),
        "oracle_file": "single_oracle_ext.py",
        "oracle_sha256": C.sha256_file(root2 / "single_oracle_ext.py"),
    }
    (out2 / "single_oracle_audit.json").write_text(json.dumps(oa, ensure_ascii=False), encoding="utf-8")
    nm = json.loads((out2 / "number_manifest.json").read_text(encoding="utf-8"))
    nm["oracle_inputs"] = inputs_name
    nm["oracle_audit"] = "single_oracle_audit.json"
    (out2 / "number_manifest.json").write_text(json.dumps(nm, ensure_ascii=False), encoding="utf-8")
    # 只更新旧审计报告的 manifest 绑定（避免走 ext 新流程的真复算）；P0 门禁应独立拒绝。
    ar_path = out2 / f"single_audit_report_000300_{DAY}.json"
    ar = json.loads(ar_path.read_text(encoding="utf-8"))
    ar["manifest_sha256"] = C.sha256_file(out2 / "number_manifest.json")
    ar_path.write_text(json.dumps(ar, ensure_ascii=False), encoding="utf-8")
    single_delivery.build_single_manifest(root2, out2, AREA, CODE, DAY)
    rep2 = single_delivery.single_audit(root2, out2)
    assert rep2["passed"] is False and rep2["seal_issued"] is False
    failed2 = {c["id"] for c in rep2["checks"] if not c["ok"]}
    assert "single.p0.oracle_audit" in failed2
    assert not (out2 / "seal.json").exists()


def test_v466_single_p0_oracle_audit_gate_accepts_bound_result(tmp_path, monkeypatch):
    _ledger_env(monkeypatch, tmp_path)
    root, out, _files = _make_repo(tmp_path)
    inputs_name = f"single_oracle_inputs_000300_{DAY}.json.gz"
    (out / inputs_name).write_bytes(gzip.compress(json.dumps({
        "schema": "iia-single-oracle-inputs/1", "area": AREA, "code": CODE,
    }).encode("utf-8")))
    nm = json.loads((out / "number_manifest.json").read_text(encoding="utf-8"))
    nm["oracle_inputs"] = inputs_name
    nm["oracle_audit"] = "single_oracle_audit.json"
    (out / "number_manifest.json").write_text(json.dumps(nm, ensure_ascii=False), encoding="utf-8")
    bc = json.loads((out / "birth_certificates.json").read_text(encoding="utf-8"))
    bc["number_sha256"] = C.sha256_file(out / "number_manifest.json")
    (out / "birth_certificates.json").write_text(json.dumps(bc, ensure_ascii=False), encoding="utf-8")
    ar_path = out / f"single_audit_report_000300_{DAY}.json"
    frozen_report = json.loads(ar_path.read_text(encoding="utf-8"))
    frozen_report["manifest_sha256"] = C.sha256_file(out / "number_manifest.json")
    ar_path.write_text(json.dumps(frozen_report, ensure_ascii=False), encoding="utf-8")
    oa = {
        "schema": "iia-single-oracle-audit/1", "passed": True, "ok": True,
        "checks": [{"id": "single.ext.valuation", "ok": True},
                   {"id": "single.ext.backtest", "ok": True}],
        "coverage": {"required": 2, "covered": 2, "unsupported": 0, "uncovered": 0,
                     "not_applicable": 0, "items": [], "by_domain": {}},
        "unsupported": [],
        "manifest": "number_manifest.json",
        "manifest_sha256": C.sha256_file(out / "number_manifest.json"),
        "inputs_file": inputs_name, "inputs_sha256": C.sha256_file(out / inputs_name),
        "oracle_file": "single_oracle_ext.py",
        "oracle_sha256": C.sha256_file(root / "single_oracle_ext.py"),
    }
    (out / "single_oracle_audit.json").write_text(json.dumps(oa, ensure_ascii=False), encoding="utf-8")
    # 完整 ext 重放由单指数 oracle 测试覆盖；此处只桩 single_report_audit 的返回以验证
    # 本 profile 的 P0 门禁/冻结输入/哈希绑定正向路径（单值哈希篡改仍会被真实检查发现）。
    monkeypatch.setattr(single_report_audit, "audit_single", lambda mp: dict(frozen_report))
    single_delivery.build_single_manifest(root, out, AREA, CODE, DAY)
    rep = single_delivery.single_audit(root, out)
    assert rep["passed"] is True and rep["seal_issued"] is True, [
        (c["id"], c.get("bad") or c.get("error")) for c in rep["checks"] if not c["ok"]]
    by_id = {c["id"]: c for c in rep["checks"]}
    assert by_id["single.p0.oracle_audit"]["ok"] is True and not by_id["single.p0.oracle_audit"].get("skipped")
    assert by_id["single.frozen_inputs"]["ok"] is True and not by_id["single.frozen_inputs"].get("skipped")
    assert (out / "seal.json").is_file()
    # B6：单签 seal 尚未登记锚时不是最终可验收态；登记锚后再 verify。
    import anchor_manager
    assert anchor_manager.anchor_generation(root, out)["ok"] is True
    assert single_delivery.verify_single_report(root, out)["ok"] is True


def test_v466_single_manifest_requires_core_artifacts_and_rejects_path_escape(tmp_path):
    root, out, files = _make_repo(tmp_path)
    with pytest.raises(ValueError):
        single_delivery.single_out_dir(root, AREA, "../escape", DAY)
    with pytest.raises(ValueError):
        single_delivery.single_out_dir(root, AREA, CODE, "2026-12-21")
    bogus = root / "reports_single" / AREA / CODE / "elsewhere"
    with pytest.raises(RuntimeError):
        single_delivery.build_single_manifest(root, bogus, AREA, CODE, DAY)

    # 缺少 single_audit_report_*.json → 构建清单即拒绝（不产生半成品 manifest）。
    C.set_readonly(files["audit_report"], False)
    files["audit_report"].unlink()
    with pytest.raises(RuntimeError, match="single_audit_report"):
        single_delivery.build_single_manifest(root, out, AREA, CODE, DAY)
    assert not (out / "generation_manifest.json").exists()


def test_v466_single_verify_detects_tamper_and_delivery_state_lies(tmp_path, monkeypatch):
    _ledger_env(monkeypatch, tmp_path)
    monkeypatch.setenv("IIA_AUDIT_INPROCESS", "1")
    monkeypatch.setenv(single_delivery.TEST_INPROCESS_ENV, "1")
    root, out, files = _make_repo(tmp_path)
    assert single_delivery.finalize_single_report(root, out, AREA, CODE, DAY)["passed"] is True
    assert single_delivery.verify_single_report(root, out)["ok"] is True
    original_csv = files["csv"].read_bytes()

    # 篡改 CSV 字节（未更新 manifest）→ 完整性失败 + 重放失败。
    C.set_readonly(files["csv"], False)
    files["csv"].write_bytes(original_csv + b"\n")
    d = single_delivery.verify_single_report(root, out)
    assert d["ok"] is False and d["integrity_ok"] is False
    assert d["delivery_state"] == "invalid"
    assert any("hash" in e or "重放" in e for e in d["errors"])
    files["csv"].write_bytes(original_csv)

    # 篡改 audit_report.json → seal 绑定失败。
    ar_path = out / "audit_report.json"
    original_ar = ar_path.read_bytes()
    C.set_readonly(ar_path, False)
    ar = json.loads(original_ar.decode("utf-8"))
    ar["passed"] = False
    ar_path.write_text(json.dumps(ar, ensure_ascii=False), encoding="utf-8")
    d2 = single_delivery.verify_single_report(root, out)
    assert d2["ok"] is False and any("audit_report" in e for e in d2["errors"])
    ar_path.write_bytes(original_ar)
    C.set_readonly(ar_path, True)

    # 谎报交付状态：本地账本仍为 unanchored，delivery_state 却写 anchored=True → 拒绝。
    ds_path = out / "delivery_state.json"
    original_ds = ds_path.read_bytes()
    C.set_readonly(ds_path, False)
    ds = json.loads(original_ds.decode("utf-8"))
    ds.update({"anchored": True, "anchor_state": "anchored", "delivery_state": "sealed_anchored",
               "anchor_level": "ci_signed"})
    ds_path.write_text(json.dumps(ds, ensure_ascii=False), encoding="utf-8")
    d3 = single_delivery.verify_single_report(root, out)
    assert d3["ok"] is False and d3["integrity_ok"] is False
    assert any("delivery_state" in e for e in d3["errors"])

    # 锚不可用（无 receipt + delivery_state unavailable）：如实 sealed_unanchored 但 ok=False。
    C.set_readonly(out / "anchor_receipt.json", False)
    (out / "anchor_receipt.json").unlink()
    ds.update({"anchored": False, "anchor_state": "unavailable", "delivery_state": "sealed_unanchored",
               "anchor_level": "ci_signed", "error": "simulated anchor unavailable"})
    ds_path.write_text(json.dumps(ds, ensure_ascii=False), encoding="utf-8")
    d4 = single_delivery.verify_single_report(root, out)
    assert d4["ok"] is False and d4["integrity_ok"] is True
    assert d4["anchor_state"] == "unavailable"
    assert d4["delivery_state"] == "sealed_unanchored"


def test_v466_single_raw_ledger_is_bound_and_verified_in_snapshot_and_live(tmp_path, monkeypatch):
    _ledger_env(monkeypatch, tmp_path)
    monkeypatch.delenv("IIA_P1A_TRACE_DIR", raising=False)
    monkeypatch.delenv("IIA_AUDIT_INPROCESS", raising=False)
    monkeypatch.delenv(single_delivery.TEST_INPROCESS_ENV, raising=False)
    root = tmp_path / "repo"
    _copy_modules(root, version="465")
    out = root / "reports_single" / AREA / CODE / DAY
    out.mkdir(parents=True, exist_ok=True)
    _write_bundle(root, out)
    _add_raw_ledger(root, out)
    res = single_delivery.finalize_single_report(root, out, AREA, CODE, DAY)
    assert res["passed"] is True, [(c["id"], c.get("bad") or c.get("error"))
                                   for c in (res.get("audit") or {}).get("checks", []) if not c.get("ok")]
    seal = json.loads((out / "seal.json").read_text(encoding="utf-8"))
    roles = {a["role"] for a in seal["artifacts"]}
    assert {"single/p1a_raw_receipts.json", "single/p1a_raw_archive_manifest.json"} <= roles
    # 快照子进程审计时 raw 归档经快照内复制可见；发布后 live 也通过完整 verify（含 P1a 复算）。
    detail = single_delivery.verify_single_report(root, out)
    assert detail["ok"] is True, detail["errors"]
    by_id = {c["id"]: c for c in detail["checks"]}
    assert by_id["p1a.raw_receipts"]["ok"] is True and by_id["p1a.raw_archive_manifest"]["ok"] is True
    # 篡改 raw wire 字节 → verify 的 P1a 检查拒绝。
    raw_file = root / ".iia_traces" / "single-v466" / "raw" / "0.json"
    raw_file.write_bytes(raw_file.read_bytes() + b" ")
    d2 = single_delivery.verify_single_report(root, out)
    assert d2["ok"] is False and d2["integrity_ok"] is False
    failed = {c["id"] for c in d2["checks"] if not c["ok"]}
    assert {"p1a.raw_receipts", "p1a.raw_archive_manifest"} & failed


def test_v466_single_old_generation_rolls_back_when_anchor_fails(tmp_path, monkeypatch):
    ledger = _ledger_env(monkeypatch, tmp_path)
    monkeypatch.setenv("IIA_AUDIT_INPROCESS", "1")
    monkeypatch.setenv(single_delivery.TEST_INPROCESS_ENV, "1")
    root, out, files = _make_repo(tmp_path)
    res = single_delivery.finalize_single_report(root, out, AREA, CODE, DAY)
    assert res["passed"] is True
    old_seal = (out / "seal.json").read_bytes()
    old_html = files["html"].read_bytes()
    old_receipt = (out / "anchor_receipt.json").read_bytes()
    old_ledger = ledger.read_bytes()

    import anchor_manager

    def boom(*a, **k):
        raise RuntimeError("simulated anchor outage")

    monkeypatch.setattr(anchor_manager, "anchor_generation", boom)
    guard = single_delivery.begin_single_build(root, out)
    assert not (out / "seal.json").exists() and (out / ".building").exists()
    # 新代内容（旧 HTML 置可写后追加注释），组装新 manifest 并在快照上签发。
    C.set_readonly(files["html"], False)
    files["html"].write_text(files["html"].read_text(encoding="utf-8") + "<!-- new gen -->", encoding="utf-8")
    # oracle 证据未变：single_audit_report 的 evidence/number_manifest 绑定仍成立，
    # 但 HTML 变化会让 display_manifest.html_sha256 不再匹配（新代必须是合法新包）。
    dm_path = out / "display_manifest.json"
    dm = json.loads(dm_path.read_text(encoding="utf-8"))
    dm["html_sha256"] = C.sha256_text(files["html"].read_text(encoding="utf-8"))
    C.set_readonly(dm_path, False)
    dm_path.write_text(json.dumps(dm, ensure_ascii=False), encoding="utf-8")
    bc_path = out / "birth_certificates.json"
    bc = json.loads(bc_path.read_text(encoding="utf-8"))
    bc["display_sha256"] = C.sha256_file(dm_path)
    C.set_readonly(bc_path, False)
    bc_path.write_text(json.dumps(bc, ensure_ascii=False), encoding="utf-8")
    res2 = single_delivery.finalize_single_report(root, out, AREA, CODE, DAY, guard=guard)
    assert res2["passed"] is True, [(c["id"], c.get("bad") or c.get("error"))
                                    for c in (res2.get("audit") or {}).get("checks", []) if not c.get("ok")]
    assert res2.get("rolled_back") is True
    assert res2["delivery_state"] == "rolled_back_old_current"
    assert not (out / "seal.json").exists()
    guard.abort()
    assert (out / "seal.json").read_bytes() == old_seal
    assert files["html"].read_bytes() == old_html
    assert (out / "anchor_receipt.json").read_bytes() == old_receipt
    assert ledger.read_bytes() == old_ledger
    assert not (out / ".building").exists()
    detail = single_delivery.verify_single_report(root, out)
    assert detail["ok"] is True and detail["delivery_state"] == "sealed_unanchored", detail["errors"]
