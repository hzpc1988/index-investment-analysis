# -*- coding: utf-8 -*-
"""v467/v470：单指数 P1a raw 回执严格域/切片覆盖、旧 legacy 清理隔离。"""
from __future__ import annotations

import copy
import hashlib
import json
import pathlib

import pytest

import p1a_raw_receipts as PR
import single_delivery as SD
import single_raw_receipts as SRR


def _canon_hash(obj: dict) -> str:
    body = {k: v for k, v in obj.items() if k != "canonical_payload_sha256"}
    return hashlib.sha256(PR._canonical_bytes(body)).hexdigest()


def test_v467_single_raw_builder_signature_and_constants():
    assert SRR.RAW_NAME == "p1a_raw_receipts.json"
    assert PR.ARCHIVE_MANIFEST_NAME == "p1a_raw_archive_manifest.json"
    assert callable(SRR.build) and callable(SRR.verify_single_ledger)


def test_v467_real_single_bundle_has_p1a_raw_and_verifies(tmp_path):
    root = pathlib.Path(__file__).resolve().parents[1]
    out_real = root / "reports_single" / "cn" / "000300" / "20261218"
    cal_rep = out_real / "calendar_provenance_report.json"
    old_ledger_path = out_real / "p1a_raw_receipts.json"
    if old_ledger_path.is_file():
        try:
            archive_rel = str(json.loads(old_ledger_path.read_text(encoding="utf-8"))
                              .get("archive_rel") or "")
        except Exception:  # noqa: BLE001
            archive_rel = ""
        trace = root / archive_rel if archive_rel else root / ".iia_traces" / "v467-single-000300"
    else:
        trace = root / ".iia_traces" / "v467-single-000300"
    if not (cal_rep.is_file() and trace.is_dir()
            and any(trace.glob("transactions-*.jsonl"))):
        pytest.skip("real single trace/report not present in this checkout")
    out = tmp_path / "single-real-out"
    out.mkdir()
    ledger = SRR.build(root, out, "cn", "000300", "20261218", trace,
                       calendar_report_path=cal_rep)
    norm = json.loads((out / "source_receipts.json").read_text(encoding="utf-8"))
    assert PR.verify_ledger(root, ledger, norm) == []
    assert SRR.verify_single_ledger(root, ledger, norm) == []
    assert ledger["coverage"]["p1a_complete"] is True
    assert ledger["coverage"]["missing_requirements"] == []
    doms = ledger["domains"]
    fs = doms["index_fs"]
    assert fs["required"] == len(fs["required_keys"]) >= 3
    assert fs["covered"] == fs["required"] and fs["success_receipts"] >= len(fs["required_keys"])
    assert len(fs["required_keys"]) > 1  # 不再把 15 条同域回执压成 1/1
    assert doms["index_fundamental"]["required"] >= 3
    assert doms["universe"]["required"] == 1 and doms["universe"]["covered"] == 1
    assert doms["index_meta"]["required"] == 1 and doms["index_meta"]["covered"] == 1
    assert "csindex_scheme" in doms and doms["csindex_scheme"]["covered"] >= 1
    am = json.loads((out / PR.ARCHIVE_MANIFEST_NAME).read_text(encoding="utf-8"))
    assert PR.verify_archive_manifest(root, ledger, am) == []

    # 独立最低切片/域校验：只留 1 个 fs 切片必须失败；缺 scheme 必须失败。
    from single_raw_receipts import _requirement_errors
    receipts = ledger["receipts"]
    one_fs = [r for r in receipts if r.get("domain") != "index_fs"
              or r.get("input_key") == fs["required_keys"][0]]
    assert any("min_success_slices:index_fs" in e
               for e in _requirement_errors(one_fs, "cn", "000300",
                                            ledger["calendar_provenance"]))
    no_scheme = [r for r in receipts
                 if r.get("domain") not in ("csindex_scheme", "cnindex_scheme")]
    assert "official_scheme_core_not_covered" in _requirement_errors(
        no_scheme, "cn", "000300", ledger["calendar_provenance"])

    # trace canonical hash 自报值不能伪造：只改 ledger 并重算 ledger 自身 canonical，
    # 通用 verify 仍通过，single 严格校验必须用 trace 日志/索引重算并拒绝。
    bad_trace = copy.deepcopy(ledger)
    bad_trace["trace_canonical_hash"] = (
        "0" * 64 if ledger["trace_canonical_hash"] != "0" * 64 else "1" * 64)
    bad_trace["canonical_payload_sha256"] = _canon_hash(bad_trace)
    trace_errs = SRR.verify_single_ledger(root, bad_trace, norm)
    assert any("trace_canonical_hash_mismatch" in e for e in trace_errs), trace_errs[:8]

    # normalized 自报 hash 改掉并同步全部外层摘要，仍须被“绑定静态日历”拒绝。
    bad_norm = copy.deepcopy(norm)
    bad_norm["receipts"][0]["raw_response_sha256"] = "b" * 64
    bad_norm["receipts"][0]["canonical_payload_sha256"] = "b" * 64
    bad_norm["canonical_payload_sha256"] = _canon_hash(bad_norm)
    bad_ledger = copy.deepcopy(ledger)
    bad_ledger["normalized_receipts_sha256"] = hashlib.sha256(
        PR._canonical_bytes(bad_norm)).hexdigest()
    bad_ledger["canonical_payload_sha256"] = _canon_hash(bad_ledger)
    errs = SRR.verify_single_ledger(root, bad_ledger, bad_norm)
    assert any("normalized_calendar_hash_not_bound_to_static" in e for e in errs)


def test_v467_legacy_cleanup_does_not_touch_reports_single(tmp_path, monkeypatch):
    import iia_cleanup
    root = tmp_path / "repo"
    bundle = root / "reports_single" / "cn" / "000300" / "20261218"
    bundle.mkdir(parents=True)
    (bundle / "keep.html").write_text("x" * 200, encoding="utf-8")
    monkeypatch.setattr(iia_cleanup, "_run_official", lambda repo, args: (0, "stub"))
    h = {"cleanup_allowed": True, "cleanup_blockers": [], "latest_group": "",
         "complete_groups": [], "old_groups": [], "obsolete_groups": [],
         "single_groups": [], "single_latest": {}, "single_obsolete_groups": [],
         "legacy_groups": [], "warnings": [], "errors": []}
    iia_cleanup._collect(root, h, True, False)
    assert (bundle / "keep.html").is_file()


def test_v470_zero_domain_forged_raw_fails_strict_single_verify(tmp_path):
    root = tmp_path / "repo"
    td = root / ".iia_traces" / "forged"
    (td / "raw").mkdir(parents=True)
    raw_bytes = b'{"fake":"not from any HTTP request"}'
    (td / "raw" / "0.bin").write_bytes(raw_bytes)
    raw_sha = hashlib.sha256(raw_bytes).hexdigest()
    receipt = {
        "receipt_id": "forged-1", "domain": "other", "input_key": "fake",
        "source": "fixture", "endpoint": "https://example.invalid/", "method": "GET",
        "request_fingerprint_sha256": "a" * 64, "request_params_redacted": {"x": 1},
        "as_of": "2026-12-21", "data_date": "2026-12-21",
        "fetch_started_at": "t0", "fetch_ended_at": "t1",
        "http_status": 200, "business_status": "ok", "attempt_index": 1,
        "rate_limit_headers": {}, "pagination_complete": True, "parser_version": "x",
        "unit_currency": "", "raw_response_sha256": raw_sha,
        "raw_response_bytes": len(raw_bytes), "raw_response_path": "raw/0.bin",
        "canonical_payload_sha256": raw_sha, "canonicalization_version": "x",
        "evidence_grade": "live_raw_http", "success": True, "area": "",
    }
    norm = {
        "schema": SRR.NORMALIZED_SCHEMA, "area": "cn", "code": "000300",
        "as_of": "2026-12-21",
        "receipts": [{
            "receipt_id": "forged-calendar", "domain": "official_calendar",
            "raw_response_sha256": "b" * 64, "canonical_payload_sha256": "b" * 64,
        }],
    }
    norm["canonical_payload_sha256"] = _canon_hash(norm)
    ledger = {
        "schema": PR.SCHEMA, "profile": "single", "area": "cn", "code": "000300",
        "day": "20261221", "archive_rel": ".iia_traces/forged",
        "receipts": [receipt], "transaction_count": 1, "receipt_count": 1,
        "trace_canonical_hash": "c" * 64,
        "normalized_receipts_sha256": hashlib.sha256(PR._canonical_bytes(norm)).hexdigest(),
        "domains": {},
        "coverage": {"p1a_complete": True, "all_report_inputs_covered": True,
                     "all_report_inputs_covered_by_live_or_static_raw": True},
    }
    ledger["canonical_payload_sha256"] = _canon_hash(ledger)
    # 旧通用校验会被 domains={} + 自报 coverage 骗过；single 严格校验必须拒绝。
    assert PR.verify_ledger(root, ledger, norm) == []
    errs = SRR.verify_single_ledger(root, ledger, norm)
    assert errs
    assert "single_profile_mismatch" not in errs
    assert any("single_domains_set_mismatch" in e or "single_requirement" in e for e in errs)
    assert any("single_p1a_complete_not_recomputed" in e for e in errs)
