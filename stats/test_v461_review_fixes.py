# -*- coding: utf-8 -*-
"""v461：PR #3 审查 findings 回归（锚失败回滚/外部 current/P1b 闸门/回执/日历/legacy）。"""
from __future__ import annotations

import json
import pathlib
import shutil

import pytest

import anchor_manager
import candidate_b
import hygiene
import iia_cleanup
import official_calendar
import report_contract as C
import report_delivery
import report_verify
import source_receipts
from stats import delivery_fixture as fx


def _good_fixture(tmp_path, monkeypatch, *, issue=True, anchor=True):
    monkeypatch.setenv("IIA_ANCHOR_LEDGER", str(tmp_path / "ledger.jsonl"))
    return fx.build_repo(tmp_path / "repo", issue=issue, anchor=anchor)


def _write_valid_gate(tmp_path, monkeypatch, *, fetched_at=None, by_index=None,
                      queried=None, as_of="2026-12-18", raw_hash="a" * 64):
    import datetime as dt
    monkeypatch.setattr(candidate_b, "CACHE_DIR", tmp_path / "candidate_b")
    monkeypatch.setattr(candidate_b, "GATE_PATH", tmp_path / "gate.json")
    now = fetched_at or dt.datetime.now().astimezone().isoformat(timespec="seconds")
    bobj = {"schema": candidate_b.SCHEMA, "source": "test-independent",
            "fetched_at": now,
            "coverage": {"cn": {"as_of": as_of, "sse_rows": 2, "szse_rows": 2}},
            "by_index": by_index if by_index is not None else {"999999": []},
            "queried_indices": queried if queried is not None else ["000905"],
            "exchange_master": [],
            "unmapped": [], "raw_sha256": {"test": raw_hash}}
    bobj["canonical_payload_sha256"] = candidate_b._canonical_hash(bobj)
    (tmp_path / "candidate_b").mkdir(parents=True, exist_ok=True)
    (tmp_path / "candidate_b" / "cn.json").write_text(json.dumps(bobj, ensure_ascii=False), encoding="utf-8")
    candidate_b.write_feasibility_gate(bobj)
    return bobj


def test_v461_anchor_failure_rolls_back_old_current_and_preserves_receipt(tmp_path, monkeypatch):
    f = _good_fixture(tmp_path, monkeypatch, issue=True, anchor=True)
    root, out = f["root"], f["out"]
    old_seal = (out / "seal.json").read_bytes()
    old_receipt = (out / "anchor_receipt.json").read_bytes()
    monkeypatch.setenv("IIA_AUDIT_INPROCESS", "1")

    def boom(*a, **k):
        raise RuntimeError("simulated GitHub outage")
    monkeypatch.setattr(anchor_manager, "anchor_generation", boom)
    guard = report_delivery.begin_build(root, out)
    res = report_delivery.finalize_generation_snapshot(root, out, day=fx.DAY, guard=guard)
    assert res["passed"] is True and res.get("rolled_back") is True
    assert res["delivery_state"] == "rolled_back_old_current"
    # 调用方 atlas 的 rolled_back 分支会 abort；旧 live/seal/receipt 必须完整恢复。
    guard.abort()
    assert (out / "seal.json").read_bytes() == old_seal
    assert (out / "anchor_receipt.json").read_bytes() == old_receipt
    assert (out / "delivery_state.json").is_file()
    assert not (out / ".building").exists()


def test_v461_independent_audit_runs_from_snapshot_subprocess(tmp_path, monkeypatch):
    f = _good_fixture(tmp_path, monkeypatch, issue=False, anchor=False)
    root, out = f["root"], f["out"]
    monkeypatch.delenv("IIA_AUDIT_INPROCESS", raising=False)
    res = report_delivery.finalize_generation_snapshot(root, out, day=fx.DAY)
    assert res["passed"] is True and res["audit"].get("passed") is True
    assert (out / "seal.json").is_file() and (out / "audit_report.json").is_file()


def test_v461_delivery_state_unavailable_is_not_ignored_as_unanchored(tmp_path, monkeypatch):
    f = _good_fixture(tmp_path, monkeypatch, issue=True, anchor=False)
    root, out = f["root"], f["out"]
    seal = json.loads((out / "seal.json").read_text(encoding="utf-8"))
    (out / "delivery_state.json").write_text(json.dumps({
        "schema": "iia-delivery-state/1", "report_key": seal["report_key"],
        "generation_id": seal["generation_id"], "anchor_state": "unavailable",
        "anchored": False, "delivery_state": "sealed_unanchored",
        "seal_sha256": C.sha256_file(out / "seal.json")}, ensure_ascii=False), encoding="utf-8")
    d = report_verify.verify_detail(root, out)
    assert d["ok"] is False and d["anchor_state"] == "unavailable"
    h = hygiene.check(root, quiet=True)
    assert h.cleanup_allowed is False
    assert fx.DAY not in h.complete_groups


def test_v461_legacy_reports_are_never_auto_deleted(tmp_path, monkeypatch):
    root = tmp_path / "legacy"
    for day in ("20261217", "20261218"):
        iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"
        for sub, name in (("reports_screen", f"选指报告_{iso}.html"),
                          ("reports_distribution", f"估值分布_{iso}.html"),
                          ("reports_atlas", f"估值分布与选指报告_{iso}.html")):
            p = root / sub / day / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("<html>" + "legacy" * 40 + "</html>", encoding="utf-8")
    h = hygiene.check(root, quiet=True)
    assert h.legacy_groups == ["20261217", "20261218"]
    assert h.complete_groups == [] and h.old_groups == []
    monkeypatch.setattr(iia_cleanup, "_run_official", lambda repo, args: (0, "stub"))
    iia_cleanup._collect(root, {
        "cleanup_allowed": True, "cleanup_blockers": [], "latest_group": "",
        "complete_groups": h.complete_groups, "old_groups": h.old_groups,
        "obsolete_groups": h.obsolete_groups, "legacy_groups": h.legacy_groups,
        "warnings": h.warnings, "errors": h.errors}, True, False)
    assert (root / "reports_atlas" / "20261217").is_dir()
    assert (root / "reports_atlas" / "20261218").is_dir()


def test_v461_p1b_gate_runtime_ttl_and_negative_evidence(tmp_path, monkeypatch):
    bobj = _write_valid_gate(tmp_path, monkeypatch, queried=["000905"])
    assert candidate_b.load("cn") is not None
    # 缺键不能凭“未覆盖”确认空；有显式查询负证据的指数才允许 confirmed_empty。
    assert candidate_b.candidates("cn", "000905", as_of="2026-12-18")["confirmed_empty"] is True
    assert candidate_b.candidates("cn", "000300", as_of="2026-12-18")["confirmed_empty"] is False
    # 历史日：无退市/跟踪历史，不声称完整，也不得确认空。
    old = candidate_b.candidates("cn", "000905", as_of="2020-01-01")
    assert old["confirmed_empty"] is False and old["historical_complete"] is False
    # gate 与快照 hash 不对齐 / 缺失 → 运行时 fail-closed
    gate = json.loads((tmp_path / "gate.json").read_text(encoding="utf-8"))
    gate["canonical_payload_sha256"] = "0" * 64
    (tmp_path / "gate.json").write_text(json.dumps(gate), encoding="utf-8")
    assert candidate_b.load("cn") is None
    (tmp_path / "gate.json").unlink()
    assert candidate_b.load("cn") is None
    # 过期快照（>TTL）→ 加载失败（重算 canonical + gate 仍应被 TTL 拒绝）
    old_time = "2020-01-01T00:00:00+08:00"
    bobj2 = _write_valid_gate(tmp_path, monkeypatch, fetched_at=old_time)
    original_gate_path = candidate_b.GATE_PATH
    original_cache = candidate_b.CACHE_DIR
    candidate_b.write_feasibility_gate(bobj2)
    assert candidate_b.load("cn") is None


def test_v461_candidate_refresh_rejects_empty_exchange_and_keeps_gate_in_sync(tmp_path, monkeypatch):
    monkeypatch.setattr(candidate_b, "CACHE_DIR", tmp_path / "candidate_b")
    monkeypatch.setattr(candidate_b, "GATE_PATH", tmp_path / "gate.json")
    monkeypatch.setattr(candidate_b, "_fetch_bytes", lambda *a, **k: b'{"result":[]}')
    with pytest.raises(RuntimeError, match="SSE"):
        candidate_b.refresh_cn(index_codes=[])


def test_v461_hk_scope_does_not_discard_b_etf_evidence(tmp_path, monkeypatch):
    from index_universe import IndexInfo
    import screen
    bobj = _write_valid_gate(tmp_path, monkeypatch, queried=["HSSCID"], by_index={
        "HSSCID": [{"stockCode": "159316", "name": "港股通创新药ETF易方达",
                    "exchange": "sz", "listing_date": "2025-03-26"}]})
    monkeypatch.setattr(candidate_b, "GATE_PATH", tmp_path / "gate.json")
    candidate_b.write_feasibility_gate(bobj)
    class DS:
        def fetch_tracking_funds(self, code, area=None):
            return type("R", (), {"ok": True, "degraded": False, "reason": "", "data": []})()
    info = IndexInfo(area="hk", code="HSSCID", name="恒生港股通创新药指数")
    assert screen._tracking_has_etf(info, DS()) is True


def test_v461_calendar_rejects_missing_session(tmp_path, monkeypatch):
    src = pathlib.Path(__file__).resolve().parents[1] / "market_calendar.json"
    obj = json.loads(src.read_text(encoding="utf-8"))
    obj["markets"]["cn"]["sessions"] = [s for s in obj["markets"]["cn"]["sessions"]
                                        if s.get("date") != "2026-12-18"]
    bad = tmp_path / "bad_calendar.json"
    bad.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("IIA_OFFICIAL_CALENDAR", str(bad))
    assert official_calendar.load("cn") is None
    assert official_calendar.status("cn", __import__("datetime").date(2026, 12, 18)) == "calendar_unverified"
    assert official_calendar.provenance("cn")["complete_open_dates"] is False


def test_v461_receipt_ledger_allows_b_unavailable_and_uses_row_target(tmp_path, monkeypatch):
    import datetime as dt
    f = _good_fixture(tmp_path, monkeypatch, issue=False, anchor=False)
    root, out = f["root"], f["out"]
    # 跨市场行目标日：data_cutoff=12-18，但该 HK 行 data_end=12-19，缓存也按 12-19 存。
    rp = root / "reports_screen" / fx.DAY / "results.json"
    res = json.loads(rp.read_text(encoding="utf-8"))
    for row in res["rows"]:
        if isinstance(row.get("etf"), dict):
            row["data_end"] = "2026-12-19"
        for x in row.get("etfs") or []:
            pass
    res["counts"]["conservative_data_end_by_area"] = {"cn": "2026-12-19"}
    rp.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
    cache = tmp_path / "cache"
    monkeypatch.setattr(__import__("config"), "CACHE_DIR", cache)
    monkeypatch.setattr(candidate_b, "CACHE_DIR", cache / "candidate_b")
    monkeypatch.setattr(candidate_b, "GATE_PATH", tmp_path / "missing_gate.json")
    d = cache / "etf_metrics" / "v399"
    d.mkdir(parents=True, exist_ok=True)
    raw = "a" * 64
    rec = {"saved_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
           "ttl_hours": 12, "canonicalization_version": "iia-etf-metrics/2",
           "raw_response_hashes": [raw, "b" * 64], "raw_response_sha256": "c" * 64,
           "canonical_payload_sha256": "d" * 64, "evidence_grade": "normalized_snapshot",
           "data": {"code": "510300", "trade_date": "2026-12-18", "nav_date": "2026-12-18",
                    "trade_source": "exchange-eod-sse",
                    "price_observations": {"exchange_eod": {"state": "ok", "source_url": "https://example/eod"}},
                    "nav_observations": {"eastmoney_lsjz": {"state": "ok"}},
                    "price_sources": ["exchange_eod"], "nav_source": "eastmoney-lsjz",
                    "shares_source": "SSE", "fee_source": "fees"}}
    (d / "510300_2026-12-19.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    ledger = source_receipts.build(root, out, fx.DAY)
    # B 不可用不再阻断签发；回执按行 data_end=12-19 命中缓存；不伪装全报告 P1a。
    assert ledger["coverage"]["candidate_b_ok"] is False
    assert ledger["coverage"]["etf_required"] == 1 and ledger["coverage"]["etf_receipts"] == 1
    assert ledger["coverage"]["etf_missing"] == []
    etf_rec = next(r for r in ledger["receipts"] if r["domain"] == "etf_data")
    assert etf_rec["as_of"] == "2026-12-19"
    assert etf_rec["raw_response_sha256"] == raw and etf_rec["raw_response_hashes"] == [raw, "b" * 64]
    assert ledger["coverage"]["all_report_inputs_covered"] is False


def test_v461_receipt_ledger_b_unavailable_can_still_seal(tmp_path, monkeypatch):
    import datetime as dt
    f = _good_fixture(tmp_path, monkeypatch, issue=False, anchor=False)
    root, out = f["root"], f["out"]
    cache = tmp_path / "cache"
    monkeypatch.setattr(__import__("config"), "CACHE_DIR", cache)
    monkeypatch.setattr(candidate_b, "CACHE_DIR", cache / "candidate_b")
    monkeypatch.setattr(candidate_b, "GATE_PATH", tmp_path / "missing_gate.json")
    d = cache / "etf_metrics" / "v399"
    d.mkdir(parents=True, exist_ok=True)
    raw = "a" * 64
    rec = {"saved_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
           "ttl_hours": 12, "canonicalization_version": "iia-etf-metrics/2",
           "raw_response_hashes": [raw, "b" * 64], "raw_response_sha256": "c" * 64,
           "canonical_payload_sha256": "d" * 64, "evidence_grade": "normalized_snapshot",
           "data": {"code": "510300", "trade_date": "2026-12-18", "nav_date": "2026-12-18",
                    "trade_source": "exchange-eod-sse",
                    "price_observations": {"exchange_eod": {"state": "ok", "source_url": "https://example/eod"}},
                    "nav_observations": {"eastmoney_lsjz": {"state": "ok"}},
                    "price_sources": ["exchange_eod"], "nav_source": "eastmoney-lsjz",
                    "shares_source": "SSE", "fee_source": "fees"}}
    (d / "510300_2026-12-18.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    ledger = source_receipts.build(root, out, fx.DAY)
    assert ledger["coverage"]["candidate_b_ok"] is False
    assert ledger["coverage"]["etf_missing"] == [] and ledger["coverage"]["etf_receipts"] == 1
    (out / "source_receipts.json").write_text(json.dumps(ledger, ensure_ascii=False, sort_keys=True,
                                                        separators=(",", ":")) + "\n", encoding="utf-8")
    import report_audit
    report_delivery.build_manifest(root, out, day=fx.DAY)
    rep = report_audit.audit(root, out)
    assert rep["passed"] is True, [c for c in rep["checks"] if not c.get("ok")]


def test_v461_checker_version_drift_not_global_integrity_tamper(tmp_path, monkeypatch):
    import report_contract
    f = _good_fixture(tmp_path, monkeypatch, issue=True, anchor=True)
    root, out = f["root"], f["out"]
    monkeypatch.setattr(report_contract, "checker_sha256", lambda r: "0" * 64)
    d = report_verify.verify_detail(root, out)
    assert d["version_drift_only"] is True and d["content_integrity_ok"] is True
    h = hygiene.check(root, quiet=True)
    assert h.cleanup_allowed is True
    assert any("版本漂移" in w for w in h.warnings)


def test_v461_receipt_audit_rejects_self_declared_required_fields(tmp_path, monkeypatch):
    import hashlib
    f = _good_fixture(tmp_path, monkeypatch, issue=False, anchor=False)
    root, out = f["root"], f["out"]
    p = out / "source_receipts.json"
    sr = json.loads(p.read_text(encoding="utf-8"))
    sr["required_fields"] = ["receipt_id"]
    sr["receipts"] = [{"receipt_id": "etf_data:510300:2026-12-18",
                       "raw_response_sha256": "a" * 64, "canonical_payload_sha256": "b" * 64}]
    sr["coverage"] = {"etf_required": 1, "etf_receipts": 1, "etf_missing": [],
                      "candidate_b_ok": True, "calendar_ok": True, "receipts_total": 1,
                      "receipts_with_all_required_fields": 1, "all_required_fields": True}
    body = {k: v for k, v in sr.items() if k != "canonical_payload_sha256"}
    sr["canonical_payload_sha256"] = hashlib.sha256(json.dumps(
        body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    p.write_text(json.dumps(sr, ensure_ascii=False), encoding="utf-8")
    import report_audit
    report_delivery.build_manifest(root, out, day=fx.DAY)
    rep = report_audit.audit(root, out)
    assert rep["passed"] is False
    bad = [c for c in rep["checks"] if c["id"] == "p1a.normalized_receipts"]
    assert bad and bad[0]["ok"] is False


def test_v461_version_bump_replay_is_drift_only_not_tamper(tmp_path, monkeypatch):
    f = _good_fixture(tmp_path, monkeypatch, issue=True, anchor=True)
    root, out = f["root"], f["out"]
    (root / "VERSION").write_text("447\n", encoding="utf-8")
    d = report_verify.verify_detail(root, out)
    assert d["version_drift_only"] is True and d["content_integrity_ok"] is True, d
    assert any("重放仅版本不一致" in e or "VERSION" in e for e in d["errors"])


def test_v482_warmup_oracle_replay_on_old_report_is_drift_only(tmp_path, monkeypatch):
    """v482 暖机规则变更：旧报告按新规则重放失败的 oracle 检查只算版本漂移。"""
    f = _good_fixture(tmp_path, monkeypatch, issue=True, anchor=True)
    root, out = f["root"], f["out"]
    (root / "VERSION").write_text("482\n", encoding="utf-8")
    import report_audit
    real_run = report_audit.run_checks

    def fake_run(root_, out_):
        checks, ctx = real_run(root_, out_)
        checks = list(checks) + [{"id": "oracle.history.PE", "ok": False},
                                 {"id": "oracle.c4_c5_details", "ok": False}]
        return checks, ctx

    monkeypatch.setattr(report_audit, "run_checks", fake_run)
    d = report_verify.verify_detail(root, out)
    assert d["version_drift_only"] is True and d["content_integrity_ok"] is True, d["errors"]
    assert any("重放仅版本不一致" in e for e in d["errors"]), d["errors"]
