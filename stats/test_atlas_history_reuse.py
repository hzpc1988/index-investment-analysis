# -*- coding: utf-8 -*-
"""通用连续授权：atlas candidate_b / ETF 历史留档复用测试。

覆盖：授权白名单 + 历史 raw SHA 匹配 → 通过且标 reused/fresh=false；无授权、关闭、
作用域不符、版本不符、哈希不符 → 拒绝；可重复使用不消费、不过期、不自动撤销；旧
一次性消费账本不阻止通用授权；实时成功优先、不覆盖本轮新回执；独立审计复核冻结
授权副本与白名单/历史事务。
"""
from __future__ import annotations

import copy
import datetime as dt
import gzip
import hashlib
import json
import pathlib
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import historical_archive_reuse as har  # noqa: E402

DAY = "20261223"
REPORT_KEY = f"atlas/{DAY}"


def _iso(d: dt.datetime) -> str:
    return d.astimezone(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _world(tmp_path, monkeypatch, *, include_auth=True, mutate=None):
    root = tmp_path / "root"
    root.mkdir()
    (root / "VERSION").write_text("480", encoding="utf-8")
    now = dt.datetime.now(dt.timezone.utc)
    started = _iso(now - dt.timedelta(minutes=20))
    ended = _iso(now - dt.timedelta(minutes=20) + dt.timedelta(milliseconds=200))
    old_rel = ".iia_traces/old-trace"
    old_td = root / old_rel
    (old_td / "raw").mkdir(parents=True)
    # candidate_b raw
    cand_raw = b'[{"metadata":{"name":"ETF"}}]'
    cand_sha = _sha(cand_raw)
    (old_td / "raw" / "cand.bin").write_bytes(cand_raw)
    # ETF: tencent_daily 普通 JSON + sse_eod gzip kline（历史 trace business_status=error，
    # 按既有 sse_eod HTTP200 kline 规则在回执层纠正为 ok，与旧账本一致）。
    etf_raw = b'{"data":[{"code":"159527","close":1.0}]}'
    etf_sha = _sha(etf_raw)
    (old_td / "raw" / "etf.bin").write_bytes(etf_raw)
    sse_raw = gzip.compress(json.dumps({"kline": [["2026-12-22", 1.0, 1.1, 0.9, 1.0, 100]]}).encode("utf-8"))
    sse_sha = _sha(sse_raw)
    (old_td / "raw" / "etf_sse.bin").write_bytes(sse_raw)

    def txn(tid, source, endpoint, input_key, raw_path, raw, *, business="ok", error_type=""):
        return {
            "txn_id": tid, "source": source, "endpoint": endpoint, "method": "GET",
            "input_key": input_key, "raw_path": raw_path,
            "raw_response_sha256": _sha(raw), "raw_stored_sha256": _sha(raw),
            "raw_response_bytes": len(raw), "raw_redacted": False,
            "http_status": 200, "business_status": business, "error_type": error_type,
            "started_at": started, "ended_at": ended,
            "request_fingerprint_sha256": "a" * 64,
            "canonical_payload_sha256": _sha(raw),
            "parser_version": "p1a-trace/1", "attempt_index": 1, "is_retry": False,
            "request_payload_redacted": None, "query_redacted": "",
        }

    txns = [
        txn("tx-cand", "candidate_b_csindex", "https://www.csindex.com.cn/csindex-home/index-list/queryByIndexCode/000001",
            "000001", "raw/cand.bin", cand_raw),
        txn("tx-etf-tencent", "tencent_daily", "https://web.ifzq.gtimg.cn/appstock/app/kline/kline",
            "159527", "raw/etf.bin", etf_raw),
        txn("tx-etf-sse", "sse_eod", "http://yunhq.sse.com.cn:32041/v1/sh1/dayk/159527",
            "159527", "raw/etf_sse.bin", sse_raw, business="error",
            error_type="business_code_159527"),
    ]
    (old_td / "transactions-1.jsonl").write_text(
        "\n".join(json.dumps(t, ensure_ascii=False) for t in txns) + "\n", encoding="utf-8")
    cache_b = root / "cache" / "candidate_b"
    cache_b.mkdir(parents=True)
    (cache_b / "cn.json").write_text(json.dumps(
        {"raw_sha256": {"csindex_query_by_index_code": {"000001": cand_sha}}}, ensure_ascii=False),
        encoding="utf-8")

    def entry(domain, tx, **kw):
        e = {
            "usage": "p1a_receipt", "domain": domain, "source": tx["source"],
            "url": tx["endpoint"], "raw_sha256": tx["raw_response_sha256"],
            "raw_bytes": tx["raw_response_bytes"],
            "original_trace_rel": old_rel, "original_txn_id": tx["txn_id"],
            "original_raw_path": tx["raw_path"], "original_fetched_at": started,
            "original_http_status": 200,
        }
        e.update(kw)
        return e

    entries = [
        entry("candidate_b", txns[0], input_key="000001"),
        entry("etf", txns[1], code="159527", input_key="159527"),
        entry("etf", txns[2], code="159527", input_key="159527"),
    ]
    allowed_sources = ["candidate_b_csindex", "tencent_daily", "sse_eod"]
    auth = {
        "schema": har.AUTH_SCHEMA, "enabled": True,
        "authorization_id": "test-atlas-continuous",
        "authorized_by": "用户（仓库所有者）",
        "authorized_at": _iso(now - dt.timedelta(minutes=10)),
        "scope": {
            "purpose": "持续测试授权（可重复、不消费、不过期）",
            "version": "480",
            "valid_from": _iso(now - dt.timedelta(minutes=10)),
            "allowed_report_keys": ["atlas/*"],
            "allowed_usages": ["calendar_source", "p1a_receipt"],
            "allowed_domains": ["official_calendar_source", "candidate_b", "etf"],
            "allowed_calendar_roles": ["szse_closure_notice"],
            "allowed_sources": allowed_sources,
            "original_trace_rels": [old_rel],
            "reuse_policy": har.REUSE_POLICY,
            "allowed_use": "连续测试白名单",
        },
        "entries": entries,
    }
    if mutate is not None:
        mutate(auth)
    if include_auth:
        (root / har.AUTH_FILENAME).write_text(
            json.dumps(auth, ensure_ascii=False, indent=1), encoding="utf-8")
    out = root / "reports_atlas" / DAY
    (out / "calendar_sources").mkdir(parents=True)
    trace = root / ".iia_traces" / "new-trace"
    trace.mkdir(parents=True)
    return {"root": root, "out": out, "trace": trace, "old_td": old_td, "auth": auth,
            "cand_sha": cand_sha, "etf_sha": etf_sha, "sse_sha": sse_sha,
            "now": now, "started": started}


def _apply(w, receipts=None, *, out=None, trace=None, day=DAY, etf_codes=None, report_key=None):
    return har.apply_authorized_receipt_reuse(
        w["root"], out or w["out"], trace or w["trace"], day,
        list(receipts or []), {"etf_codes": set(etf_codes if etf_codes is not None else {"159527"})},
        report_key=report_key)


# ---------------------------------------------------------------------------
# 1) 授权 + 精确 raw hash 匹配 → 通过且标 non-fresh；冻结副本可独立审计
# ---------------------------------------------------------------------------
def test_authorized_history_reuse_adds_nonfresh_receipts(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    added, info = _apply(w)
    assert len(added) == 3, info
    assert info["used"] is True and info["counts"] == {"candidate_b": 1, "etf": 2}
    assert info["added_candidate_b"] == [w["cand_sha"]]
    assert len(info["added_etf"]) == 2
    assert info["authorization_id"] == "test-atlas-continuous"
    assert info["reuse_policy"] == har.REUSE_POLICY and info["report_key"] == REPORT_KEY
    for r in added:
        assert r["reused"] is True and r["fresh"] is False
        assert r["transport"] == har.REUSE_TRANSPORT
        assert r["provenance_label"] == har.REUSE_LABEL
        assert r["evidence_grade"] == har.REUSE_EVIDENCE_GRADE
        assert r["method"] == har.REUSE_METHOD
        assert r["http_status"] == 200 and r["http_status_origin"].startswith("historical_capture:")
        assert r["fetch_started_at"] == w["started"]
        assert r["reuse"]["kind"] == har.REUSE_KIND and r["reuse"]["usage"] == "p1a_receipt"
        assert r["reuse"]["fresh"] is False and r["reuse"].get("one_time") is None
        assert "valid_until" not in r["reuse"]["authorization_scope"]
        assert r["authorization_file_sha256"] == info["authorization_file_sha256"]
        assert har.verify_receipt_record(r) == []
        assert (w["trace"] / r["raw_response_path"]).is_file()
        assert _sha((w["trace"] / r["raw_response_path"]).read_bytes()) == r["raw_response_sha256"]
    cb = next(r for r in added if r["domain"] == "candidate_b")
    etfs = [r for r in added if r["domain"] == "etf"]
    assert cb["input_key"] == "000001" and cb["source"] == "candidate_b_csindex"
    assert all(r["input_key"] == "159527" for r in etfs)
    assert {r["source"] for r in etfs} == {"tencent_daily", "sse_eod"}
    # sse_eod 历史 trace business_status=error，但 HTTP200 gzip kline 可验证，回执按旧规则 ok
    sse = next(r for r in etfs if r["source"] == "sse_eod")
    assert sse["business_status"] == "ok" and sse["error_type"] == ""
    assert sse["reuse"]["original_fetch"]["business_status"] == "error"
    # 授权冻结副本随报告旁归档
    bundle_auth = w["out"] / "calendar_sources" / har.AUTH_FILENAME
    assert bundle_auth.is_file()
    assert bundle_auth.read_bytes() == (w["root"] / har.AUTH_FILENAME).read_bytes()
    ledger = {"receipts": added, "historical_archive_reuse": info}
    bad, cov = har.verify_out_dir(w["root"], w["out"], ledger)
    assert bad == [], bad
    assert cov["reused_candidate_b_receipts"] == 1 and cov["reused_etf_receipts"] == 2
    assert cov["reused_etf_codes"] == ["159527"] and cov["non_fresh"] is True
    assert cov["repeatable"] is True and cov["consumed"] is False
    assert cov["historical_trace_entries_verified"] >= 3
    # 已有同 raw 成功回执时不再重复添加
    added2, info2 = _apply(w, added, trace=w["root"] / ".iia_traces" / "trace2")
    assert added2 == [] and info2["used"] is False
    assert info2["reason"] == "no_missing_authorized_sources"


# ---------------------------------------------------------------------------
# 2) 无授权 / 关闭 / 过期 / 范围不符 / 版本不符 → 拒绝
# ---------------------------------------------------------------------------
def test_no_authorization_rejects(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch, include_auth=False)
    added, info = _apply(w)
    assert added == [] and info["used"] is False
    assert info["reason"] == "authorization_missing"
    assert not (w["out"] / "calendar_sources" / har.AUTH_FILENAME).exists()


@pytest.mark.parametrize("mutate,reason", [
    (lambda a: a.__setitem__("enabled", False), "authorization_disabled"),
    (lambda a: a["scope"].__setitem__("allowed_report_keys", ["atlas/20261222"]), "use_scope_not_authorized"),
    (lambda a: a["scope"].__setitem__("version", "479"), None),
    (lambda a: a.__setitem__("one_time", True), "authorization_one_time_not_supported"),
    (lambda a: a["scope"].__setitem__("valid_until", "2026-01-01T00:00:00Z"),
     "authorization_auto_expiry_not_supported"),
])
def test_disabled_scope_version_one_time_autoexpiry_reject(tmp_path, monkeypatch, mutate, reason):
    w = _world(tmp_path, monkeypatch, mutate=mutate)
    added, info = _apply(w)
    assert added == [] and info["used"] is False
    if reason is None:
        assert info["reason"].startswith("authorization_version_mismatch")
    else:
        assert info["reason"] == reason, info
    assert not (w["out"] / "calendar_sources" / har.AUTH_FILENAME).exists()


def test_out_of_scope_report_key_rejects(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    # 显式越权报告键（不在授权范围）必须拒绝；单指数不在本通用授权范围内。
    out3 = w["root"] / "reports_single" / "cn" / "000300" / "20261222"
    out3.mkdir(parents=True)
    added2, info2 = _apply(w, out=out3, day="20261222", report_key="single/cn/000300/20261222")
    assert added2 == [] and info2["reason"] == "use_scope_not_authorized"


# ---------------------------------------------------------------------------
# 3) 哈希不符 → 拒绝；伪造/越权回执 → 独立审计失败；实时成功优先
# ---------------------------------------------------------------------------
def test_wrong_whitelist_raw_sha_rejects(tmp_path, monkeypatch):
    def mutate(a):
        a["entries"][0]["raw_sha256"] = "0" * 64
    w = _world(tmp_path, monkeypatch, mutate=mutate)
    added, info = _apply(w)
    assert added == [] and info["used"] is False
    assert info["reason"].startswith("whitelist_validation_failed:"), info


def test_tampered_historical_raw_rejects(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    (w["old_td"] / "raw" / "etf.bin").write_bytes(b"tampered historical raw")
    added, info = _apply(w)
    assert added == [] and info["used"] is False
    assert "original_raw_file_hash_mismatch" in info["reason"], info


def test_verify_out_dir_rejects_non_whitelisted_receipt(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    added, info = _apply(w)
    forged = copy.deepcopy(added)
    target = next(r for r in forged if r["domain"] == "candidate_b")
    target["raw_response_sha256"] = "1" * 64
    target["reuse"]["original_fetch"]["raw_sha256"] = "1" * 64
    target["reuse"]["archive"]["sha256"] = "1" * 64
    bad, _cov = har.verify_out_dir(w["root"], w["out"],
                                   {"receipts": forged, "historical_archive_reuse": info})
    assert any("historical_archive_reuse_not_whitelisted" in x for x in bad), bad
    # 删除冻结授权副本 → 必失败
    (w["out"] / "calendar_sources" / har.AUTH_FILENAME).unlink()
    bad2, _cov2 = har.verify_out_dir(w["root"], w["out"],
                                     {"receipts": added, "historical_archive_reuse": info})
    assert "historical_archive_reuse_authorization_bundle_missing" in bad2


def test_verify_out_dir_rejects_changed_bundled_authorization(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    added, info = _apply(w)
    p = w["out"] / "calendar_sources" / har.AUTH_FILENAME
    auth = json.loads(p.read_text(encoding="utf-8"))
    auth["authorized_by"] = "冒充授权人"
    p.write_text(json.dumps(auth, ensure_ascii=False, indent=1), encoding="utf-8")
    bad, _ = har.verify_out_dir(w["root"], w["out"],
                                {"receipts": added, "historical_archive_reuse": info})
    assert any("historical_archive_reuse_authorized_by_mismatch" in x for x in bad), bad


def test_v499_authorization_is_referenced_by_sha_not_copied(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    (w["root"] / "VERSION").write_text("499", encoding="utf-8")
    ap = w["root"] / har.AUTH_FILENAME
    ao = json.loads(ap.read_text(encoding="utf-8"))
    ao["scope"]["version"] = "499"
    ap.write_text(json.dumps(ao, ensure_ascii=False, indent=1), encoding="utf-8")
    added, info = _apply(w)
    assert added, info
    bundle = w["out"] / "calendar_sources"
    assert not (bundle / har.AUTH_FILENAME).is_file()
    ref = json.loads((bundle / har.BUNDLE_AUTH_REF_FILENAME).read_text(encoding="utf-8"))
    root_auth = (w["root"] / har.AUTH_FILENAME).read_bytes()
    assert ref["sha256"] == _sha(root_auth)
    assert ref["entries"] == len(json.loads(root_auth.decode("utf-8"))["entries"])
    bad, cov = har.verify_out_dir(w["root"], w["out"],
                                  {"receipts": added, "historical_archive_reuse": info})
    assert bad == [], bad
    assert cov["reused_candidate_b_receipts"] == 1 and cov["reused_etf_receipts"] == 2
    # 根授权文件被改后，引用哈希不再匹配 → 审计拒绝。
    (w["root"] / har.AUTH_FILENAME).write_bytes(root_auth + b" ")
    bad2, _ = har.verify_out_dir(w["root"], w["out"],
                                 {"receipts": added, "historical_archive_reuse": info})
    assert any("authorization sha256 mismatch" in x for x in bad2), bad2


def test_auth_static_validation_cache_survives_new_process_state(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    (w["root"] / "VERSION").write_text("499", encoding="utf-8")
    ap = w["root"] / har.AUTH_FILENAME
    ao = json.loads(ap.read_text(encoding="utf-8"))
    ao["scope"]["version"] = "499"
    ap.write_text(json.dumps(ao, ensure_ascii=False, indent=1), encoding="utf-8")
    added, info = _apply(w)
    cached = w["root"] / "cache" / "historical_archive_reuse_auth_verified.json"
    assert cached.is_file()
    # 模拟新审计进程：清空进程内集合，若持久缓存有效则不得再完整校验授权结构。
    har._AUTH_VALIDATED_SHAS.clear()
    calls = []

    def forbidden(*a, **k):
        calls.append(1)
        raise AssertionError("cached authorization should not be revalidated")

    monkeypatch.setattr(har, "_validate_auth_static", forbidden)
    bad, _cov = har.verify_out_dir(w["root"], w["out"],
                                   {"receipts": added, "historical_archive_reuse": info})
    assert bad == [], bad
    assert calls == []


def test_verify_out_dir_rejects_tampered_historical_trace(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    added, info = _apply(w)
    (w["old_td"] / "raw" / "cand.bin").write_bytes(b"tampered")
    bad, _ = har.verify_out_dir(w["root"], w["out"],
                                {"receipts": added, "historical_archive_reuse": info})
    assert any("historical_archive_reuse_original_entry_invalid" in x for x in bad), bad


def test_fresh_successes_are_preferred_and_not_overwritten(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    fresh = [
        {"receipt_id": "fresh-cand", "domain": "candidate_b",
         "input_key": "000001", "source": "candidate_b_csindex", "success": True,
         "raw_response_sha256": w["cand_sha"], "canonical_payload_sha256": w["cand_sha"],
         "reused": False, "fresh": True, "evidence_grade": "live_raw_http"},
        {"receipt_id": "fresh-etf", "domain": "etf", "input_key": "159527",
         "source": "tencent_daily", "success": True, "reused": False, "fresh": True,
         "raw_response_sha256": w["etf_sha"], "canonical_payload_sha256": w["etf_sha"],
         "evidence_grade": "live_raw_http"},
    ]
    added, info = _apply(w, fresh)
    assert added == [] and info["used"] is False
    assert info["reason"] == "no_missing_authorized_sources"
    assert all(r.get("reused") is not True for r in fresh)
    # 只缺 ETF 时，只补缺失的 ETF；本轮 fresh 的 candidate_b 回执保持不动。
    only_cand = fresh[:1]
    added2, info2 = _apply(w, only_cand, trace=w["root"] / ".iia_traces" / "trace-etf")
    assert {r["domain"] for r in added2} == {"etf"} and len(added2) == 2
    assert info2["counts"] == {"candidate_b": 0, "etf": 2}
    assert info2["added_candidate_b"] == []


# ---------------------------------------------------------------------------
# 4) 连续授权：可重复使用、不消费、不撤销；旧一次性消费账本不阻止
# ---------------------------------------------------------------------------
def test_continuous_authorization_repeatable_and_old_consumption_ledgers_do_not_block(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    cache = w["root"] / "cache"
    (cache / "calendar_source_reuse_consumption.json").write_text(json.dumps(
        {"schema": "legacy", "uses": [{"report_key": REPORT_KEY}]}), encoding="utf-8")
    (cache / "atlas_history_reuse_consumption.json").write_text(json.dumps(
        {"schema": "legacy", "uses": [{"report_key": REPORT_KEY}]}), encoding="utf-8")
    added, info = _apply(w)
    ledger = {"receipts": added, "historical_archive_reuse": info}
    (w["out"] / "p1a_raw_receipts.json").write_text(json.dumps(ledger, ensure_ascii=False), encoding="utf-8")
    assert len(added) == 3
    # 同一报告键再次复用：仍然可用，不消费、不自动撤销。
    added2, info2 = _apply(w, trace=w["root"] / ".iia_traces" / "trace2")
    assert len(added2) == 3 and info2["used"] is True
    live = json.loads((w["root"] / har.AUTH_FILENAME).read_text(encoding="utf-8"))
    assert live["enabled"] is True
    assert "revoked_at" not in live and "revoked_reason" not in live
    assert not (cache / "historical_archive_reuse_consumption.json").exists()
    # 历史报告使用冻结授权副本独立复核仍通过；之后的追加授权不影响它。
    live["entries"].append(dict(live["entries"][0], raw_sha256="e" * 64))
    (w["root"] / har.AUTH_FILENAME).write_text(json.dumps(live, ensure_ascii=False, indent=1), encoding="utf-8")
    bad, cov = har.verify_out_dir(w["root"], w["out"], ledger)
    assert bad == [], bad
    assert cov["verified"] is True
