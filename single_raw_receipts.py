# -*- coding: utf-8 -*-
"""v467 single-profile P1a raw receipts.

Builds a P1a raw receipt ledger for one single-index report from an actual
p1a_trace run. Expected domains are exactly the inputs a single-index report
consumes: index fundamental / fs / tracking-fund / universe / official calendar
source pages + static calendar file. Raw wire bytes are archived under
`<root>/.iia_traces/<trace_dir.name>/raw/` by p1a_trace; the ledger and archive
manifest are the same schema as the atlas raw ledger so archive verification is
identical (`p1a_raw_receipts.verify_ledger` / `verify_archive_manifest`).

A small normalized receipt layer (`source_receipts.json`) binds the official
calendar file hash (the only layer required by the shared verify_ledger).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
import re
from typing import Any

import p1a_raw_receipts as PR

RAW_NAME = "p1a_raw_receipts.json"


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _write(path: pathlib.Path, data: bytes) -> None:
    PR._atomic_write(path, data)


def build(root: pathlib.Path, out_dir: pathlib.Path, area: str, code: str, day: str,
          trace_dir: pathlib.Path, *, calendar_report_path: pathlib.Path | None = None) -> dict[str, Any]:
    root, out_dir, trace_dir = pathlib.Path(root).resolve(), pathlib.Path(out_dir).resolve(), pathlib.Path(trace_dir).resolve()
    txs, idx = PR._read_trace(trace_dir)
    receipts: list[dict[str, Any]] = []
    missing_raw: list[str] = []
    prepared: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for tx in txs:
        wire_sha = str(tx.get("raw_response_sha256") or "")
        stored_sha = str(tx.get("raw_stored_sha256") or wire_sha)
        raw_path = str(tx.get("raw_path") or "")
        rb = trace_dir / raw_path if raw_path else None
        ok_raw = bool(rb and rb.is_file() and PR._is_hash(stored_sha) and _sha(rb.read_bytes()) == stored_sha)
        if not ok_raw and (wire_sha or raw_path):
            missing_raw.append(str(tx.get("txn_id")))
        prepared.append((tx, {"raw_sha": wire_sha if ok_raw else "", "stored_sha": stored_sha if ok_raw else "",
                              "raw_path": raw_path if ok_raw else "", "raw_bytes": rb.stat().st_size if ok_raw and rb else 0}))
    cal_rep_path = pathlib.Path(calendar_report_path) if calendar_report_path else out_dir / "calendar_provenance_report.json"
    cal_prov: dict[str, Any] = {"verified": False, "status": "report_missing", "failures": ["calendar_provenance_report.json missing"]}
    cal_roles: list[str] = []
    cal_rep: dict[str, Any] = {}
    if cal_rep_path.is_file():
        try:
            import calendar_provenance as CP
            cal_rep = json.loads(cal_rep_path.read_text(encoding="utf-8"))
            cv = CP.verify_calendar_provenance(root / "market_calendar.json", cal_rep_path, trace_dir=trace_dir)
            cal_prov = {k: cv.get(k) for k in ("verified", "status", "failures", "warnings", "difference_count")}
            cal_prov["report_file_sha256"] = _sha(cal_rep_path.read_bytes())
            cal_prov["report_canonical_payload_sha256"] = cal_rep.get("canonical_payload_sha256")
            cal_prov["calendar_canonical_sha256"] = cal_rep.get("calendar_canonical_sha256")
            cal_prov["rule_version"] = cal_rep.get("rule_version")
            cal_prov["parser_version"] = cal_rep.get("parser_version")
            cal_prov["evidence"] = cal_rep.get("evidence")
            cal_prov["sources"] = [
                {"role": s.get("role"), "url": s.get("url"),
                 "raw_sha256": (s.get("fetch") or {}).get("raw_sha256"),
                 "http_status": (s.get("fetch") or {}).get("http_status")}
                for s in (cal_rep.get("sources") or []) if isinstance(s, dict)]
        except Exception as exc:  # noqa: BLE001
            cal_prov = {"verified": False, "status": "exception", "failures": [f"{type(exc).__name__}: {exc}"]}
    src_map = {str(s.get("raw_sha256") or ""): str(s.get("role") or "")
               for s in cal_prov.get("sources", []) if PR._is_hash(str(s.get("raw_sha256") or ""))}
    for tx, it in prepared:
        src = str(tx.get("source") or "")
        http_status = tx.get("http_status")
        business = str(tx.get("business_status") or "")
        raw_abs = trace_dir / it["raw_path"] if it["raw_path"] else None
        if http_status == 200 and it["raw_sha"] and src == "sse_eod" and raw_abs and raw_abs.is_file():
            # same SSE structural override as atlas builder
            try:
                b = raw_abs.read_bytes()
                if b[:2] == b"\x1f\x8b":
                    import gzip as _gz
                    b = _gz.decompress(b)
                jo = json.loads(b.decode("utf-8"))
                if isinstance(jo, dict) and isinstance(jo.get("kline"), list):
                    business = "ok"
            except Exception:  # noqa: BLE001
                pass
        success = bool(it["raw_sha"] and isinstance(http_status, int) and 200 <= http_status < 300
                       and business in ("ok", "success", "no_data", "empty", "ok_empty", "ok_error_field"))
        if business.startswith("error") or "http_" in business:
            success = False
        ev = "live_raw_http" if success else ("live_http_error_recorded" if it["raw_sha"] or http_status else "live_network_error_recorded")
        path = PR._path_of(tx)
        area_tx = PR._area_from(path + " " + str(tx.get("endpoint") or ""))
        key = str(tx.get("input_key") or "")
        domain = "other"
        if src.startswith("candidate_b"):
            domain = "other"
        elif "/index/fundamental" in path:
            domain, key = "index_fundamental", f"{area_tx}:{key}"
        elif "/index/fs" in path:
            domain, key = "index_fs", f"{area_tx}:{key}"
        elif "tracking-fund" in path:
            domain, key = "index_tracking", f"{area_tx}:{key}"
        elif path.endswith("/index"):
            domain, key = "universe", area_tx or key
        elif it["raw_sha"] in src_map:
            role = src_map[it["raw_sha"]]
            domain, key = "official_calendar_source", "cn:" + role
        _rp = {"payload_redacted": tx.get("request_payload_redacted"), "query_redacted": tx.get("query_redacted") or ""}
        receipts.append({
            "receipt_id": str(tx.get("txn_id") or ""), "domain": domain, "input_key": key,
            "source": src, "endpoint": tx.get("endpoint") or path, "method": tx.get("method") or "GET",
            "request_fingerprint_sha256": tx.get("request_fingerprint_sha256") or "",
            "request_params_redacted": _rp,
            "as_of": str(tx.get("as_of") or f"{day[:4]}-{day[4:6]}-{day[6:]}"),
            "data_date": str(tx.get("data_date") or f"{day[:4]}-{day[4:6]}-{day[6:]}"),
            "fetch_started_at": tx.get("started_at") or "", "fetch_ended_at": tx.get("ended_at") or "",
            "http_status": http_status, "business_status": business,
            "attempt_index": int(tx.get("attempt_index") or 1), "is_retry": bool(tx.get("is_retry")) or int(tx.get("attempt_index") or 1) > 1,
            "rate_limit_headers": tx.get("rate_limit_headers") or {}, "pagination_complete": tx.get("pagination_complete", True),
            "parser_version": tx.get("parser_version") or "p1a-trace/1", "unit_currency": tx.get("unit_currency") or "",
            "raw_response_sha256": it["raw_sha"], "raw_response_bytes": int(tx.get("raw_response_bytes") or it["raw_bytes"] or 0),
            "raw_stored_sha256": it["stored_sha"], "raw_redacted": bool(tx.get("raw_redacted")), "raw_response_path": it["raw_path"],
            "canonical_payload_sha256": str(tx.get("canonical_payload_sha256") or tx.get("raw_decoded_sha256") or it["raw_sha"] or ""),
            "canonicalization_version": PR.CANON_VERSION, "evidence_grade": ev, "area": area_tx,
            "success": success, "is_retry_attempt": int(tx.get("attempt_index") or 1) > 1,
            "page": tx.get("page"), "error_type": tx.get("error_type") or "",
        })
    # static official calendar file (hash-bound local derivative; not an HTTP claim)
    cal = root / "market_calendar.json"
    cal_sha = ""
    if cal.is_file():
        b = cal.read_bytes(); cal_sha = _sha(b)
        rawdir = trace_dir / "raw"; rawdir.mkdir(parents=True, exist_ok=True)
        cp = rawdir / f"static-calendar-{cal_sha}.json"
        if not cp.exists():
            cp.write_bytes(b)
        receipts.append({
            "receipt_id": "static:official_calendar:cn", "domain": "official_calendar_static", "input_key": "cn",
            "source": "official_calendar_static_file", "endpoint": "file://market_calendar.json", "method": "FILE",
            "request_fingerprint_sha256": _sha(b"official_calendar:cn"), "request_params_redacted": {"path": "market_calendar.json"},
            "as_of": f"{day[:4]}-{day[4:6]}-{day[6:]}", "data_date": f"{day[:4]}-{day[4:6]}-{day[6:]}",
            "fetch_started_at": dt.datetime.fromtimestamp(cal.stat().st_mtime, dt.timezone.utc).isoformat(),
            "fetch_ended_at": dt.datetime.fromtimestamp(cal.stat().st_mtime, dt.timezone.utc).isoformat(),
            "http_status": 200, "business_status": "ok", "attempt_index": 1, "is_retry": False,
            "rate_limit_headers": {}, "pagination_complete": True, "parser_version": "official-calendar/1", "unit_currency": "",
            "raw_response_sha256": cal_sha, "raw_response_bytes": len(b), "raw_response_path": f"raw/{cp.name}",
            "canonical_payload_sha256": cal_sha, "canonicalization_version": PR.CANON_VERSION,
            "evidence_grade": "static_official_file", "area": "cn", "success": True, "is_retry_attempt": False, "page": None, "error_type": "",
        })
    success_receipts = [r for r in receipts if r["success"]]
    expected = {
        "index_fundamental": {f"{area}:{code}"}, "index_fs": {f"{area}:{code}"},
        "index_tracking": {f"{area}:{code}"}, "universe": {area},
        "official_calendar_static": {"cn"},
        "official_calendar_source": {"cn:" + str(s.get("role")) for s in cal_prov.get("sources", [])},
    }
    domains: dict[str, Any] = {}
    for name, exp in expected.items():
        rows = [r for r in success_receipts if r["domain"] == name]
        got = {r["input_key"] for r in rows}
        miss = sorted(exp - got)
        domains[name] = {"required": len(exp), "covered": len(exp & got), "missing": miss[:50],
                         "missing_count": len(miss), "success_receipts": len(rows),
                         "failed_attempts": sum(1 for r in receipts if r["domain"] == name and not r["success"])}
    cal_prov_ok = cal_prov.get("verified") is True and len(expected["official_calendar_source"]) >= 1
    total_missing = sum(int(d["missing_count"]) for d in domains.values())
    p1a_complete = bool(total_missing == 0 and not missing_raw and cal_prov_ok and cal_sha)
    # normalized calendar layer required by shared PR.verify_ledger
    sr_body = {"schema": "iia-single-source-receipts/1", "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
               "area": area, "code": code, "as_of": f"{day[:4]}-{day[4:6]}-{day[6:]}",
               "receipts": [{"receipt_id": "official_calendar:cn:snapshot", "domain": "official_calendar", "source": "market_calendar.json",
                             "raw_response_sha256": cal_sha, "canonical_payload_sha256": cal_sha, "evidence_grade": "normalized_static_snapshot"}]}
    sr_body["canonical_payload_sha256"] = _sha(PR._canonical_bytes(sr_body))
    sr_path = out_dir / "source_receipts.json"
    _write(sr_path, PR._canonical_bytes(sr_body) + b"\n")
    sr_sha = _sha(PR._canonical_bytes(sr_body))
    ledger: dict[str, Any] = {
        "schema": PR.SCHEMA, "receipt_kind": "p1a-live-http-raw-receipts (wire bytes archived; single profile)",
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "day": day,
        "profile": "single", "area": area, "code": code,
        "archive_rel": f"{PR.ARCHIVE_DIRNAME}/{trace_dir.name}",
        "trace_canonical_hash": idx.get("canonical_hash") or "",
        "trace_total_transactions": int(idx.get("total") or len(txs)),
        "transaction_count": len(txs), "receipt_count": len(receipts),
        "success_receipts": len(success_receipts), "failed_attempts": sum(1 for r in receipts if not r["success"]),
        "missing_raw_count": len(missing_raw), "missing_raw_txn_ids": missing_raw[:20],
        "normalized_receipts_sha256": sr_sha,
        "required_success_fields": list(PR.REQUIRED_SUCCESS_FIELDS), "required_error_fields": list(PR.REQUIRED_ERROR_FIELDS),
        "calendar_provenance": cal_prov, "domains": domains,
        "coverage": {"p1a_complete": p1a_complete, "all_report_inputs_covered": p1a_complete,
                     "all_report_inputs_covered_by_live_or_static_raw": p1a_complete,
                     "note": "single profile raw receipts: index fundamental/fs/tracking/universe + official calendar source pages + static calendar hash; failures retained."},
        "receipts": receipts,
        "transport_note": "HTTP: lixinger index endpoints + official calendar sources; static official calendar is hash-bound local derivative (not HTTP).",
    }
    ledger["canonical_payload_sha256"] = _sha(PR._canonical_bytes(ledger))
    _write(out_dir / RAW_NAME, PR._canonical_bytes(ledger) + b"\n")
    am = PR.build_archive_manifest(ledger, trace_dir)
    _write(out_dir / PR.ARCHIVE_MANIFEST_NAME, PR._canonical_bytes(am) + b"\n")
    return ledger


def verify_single_ledger(root: pathlib.Path, ledger: dict[str, Any], normalized: dict[str, Any] | None) -> list[str]:
    return PR.verify_ledger(pathlib.Path(root), ledger, normalized)
