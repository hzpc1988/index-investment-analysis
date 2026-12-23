# -*- coding: utf-8 -*-
"""一次性扩展授权：atlas/20261223 的 candidate_b / ETF 历史留档复用测试。

覆盖：授权白名单 + 历史 raw SHA 匹配 → 通过且标 reused/fresh=false；
无授权、关闭、过期、作用域不符、版本不符、哈希不符 → 拒绝；
仅本次消费后拒绝、实时授权立即撤销；独立审计复核冻结授权副本与白名单。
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

import atlas_history_reuse as ahr  # noqa: E402
import calendar_source_reuse as csr  # noqa: E402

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
    auth = {
        "schema": ahr.AUTH_SCHEMA, "enabled": True, "one_time": True,
        "authorization_id": "test-atlas-once",
        "authorized_by": "用户（仓库所有者）",
        "authorized_at": _iso(now - dt.timedelta(minutes=10)),
        "scope": {
            "purpose": "仅本次测试扩展授权",
            "version": "480",
            "valid_from": _iso(now - dt.timedelta(minutes=10)),
            "valid_until": _iso(now + dt.timedelta(hours=2)),
            "allowed_report_keys": [REPORT_KEY],
            "original_trace_rel": old_rel,
            "allowed_domains": ["candidate_b", "etf"],
            "allowed_sources": ["candidate_b_csindex", "tencent_daily", "sse_eod"],
            "expected_counts": {"candidate_b": 1, "etf": 2},
            "allowed_use": "仅测试白名单",
        },
        "candidate_b_entries": [{
            "raw_sha256": cand_sha, "raw_bytes": len(cand_raw),
            "original_txn_id": "tx-cand", "original_raw_path": "raw/cand.bin",
            "original_fetched_at": started, "source": "candidate_b_csindex", "input_key": "000001",
        }],
        "etf_entries": [
            {"code": "159527", "source": "tencent_daily", "raw_sha256": etf_sha,
             "raw_bytes": len(etf_raw), "original_txn_id": "tx-etf-tencent",
             "original_raw_path": "raw/etf.bin", "original_fetched_at": started},
            {"code": "159527", "source": "sse_eod", "raw_sha256": sse_sha,
             "raw_bytes": len(sse_raw), "original_txn_id": "tx-etf-sse",
             "original_raw_path": "raw/etf_sse.bin", "original_fetched_at": started},
        ],
    }
    if mutate is not None:
        mutate(auth)
    if include_auth:
        (root / ahr.AUTH_FILENAME).write_text(
            json.dumps(auth, ensure_ascii=False, indent=1), encoding="utf-8")
    out = root / "reports_atlas" / DAY
    (out / "calendar_sources").mkdir(parents=True)
    trace = root / ".iia_traces" / "new-trace"
    trace.mkdir(parents=True)
    return {"root": root, "out": out, "trace": trace, "old_td": old_td, "auth": auth,
            "cand_sha": cand_sha, "etf_sha": etf_sha, "sse_sha": sse_sha,
            "now": now, "started": started}


def _apply(w, receipts=None, *, out=None, trace=None, day=DAY, etf_codes=None):
    return ahr.apply_authorized_history_reuse(
        w["root"], out or w["out"], trace or w["trace"], day,
        list(receipts or []), {"etf_codes": set(etf_codes if etf_codes is not None else {"159527"})})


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
    assert info["authorization_id"] == "test-atlas-once"
    for r in added:
        assert r["reused"] is True and r["fresh"] is False
        assert r["transport"] == csr.REUSE_TRANSPORT
        assert r["provenance_label"] == csr.REUSE_LABEL
        assert r["evidence_grade"] == csr.REUSE_EVIDENCE_GRADE
        assert r["method"] == csr.REUSE_METHOD
        assert r["http_status"] == 200 and r["http_status_origin"].startswith("historical_capture:")
        assert r["fetch_started_at"] == w["started"]
        assert r["reuse"]["kind"] == "atlas_history_reuse"
        assert r["reuse"]["fresh"] is False and r["reuse"]["one_time"] is True
        assert r["authorization_file_sha256"] == info["authorization_file_sha256"]
        assert csr.verify_receipt_record(r) == []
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
    bundle_auth = w["out"] / "calendar_sources" / ahr.AUTH_FILENAME
    assert bundle_auth.is_file()
    assert bundle_auth.read_bytes() == (w["root"] / ahr.AUTH_FILENAME).read_bytes()
    ledger = {"receipts": added, "atlas_history_reuse": info}
    bad, cov = ahr.verify_out_dir(w["root"], w["out"], ledger)
    assert bad == []
    assert cov["reused_candidate_b_receipts"] == 1 and cov["reused_etf_receipts"] == 2
    assert cov["reused_etf_codes"] == ["159527"] and cov["non_fresh"] is True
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
    assert not (w["out"] / "calendar_sources" / ahr.AUTH_FILENAME).exists()


@pytest.mark.parametrize("mutate,reason", [
    (lambda a: a.__setitem__("enabled", False), "authorization_disabled"),
    (lambda a: a["scope"].__setitem__("allowed_report_keys", ["atlas/20261222"]), "use_scope_not_authorized"),
    (lambda a: a["scope"].__setitem__("version", "479"), "authorization_version_scope_not_supported"),
    (lambda a: a["scope"].__setitem__("valid_until", a["scope"]["valid_from"]),
     "authorization_expired_or_not_yet_valid"),
])
def test_disabled_expired_scope_version_rejects(tmp_path, monkeypatch, mutate, reason):
    w = _world(tmp_path, monkeypatch, mutate=mutate)
    added, info = _apply(w)
    assert added == [] and info["used"] is False
    assert info["reason"] == reason, info
    assert not (w["out"] / "calendar_sources" / ahr.AUTH_FILENAME).exists()


def test_other_report_out_dir_rejects(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    out2 = w["root"] / "reports_atlas" / "20261222"
    (out2 / "calendar_sources").mkdir(parents=True)
    added, info = _apply(w, out=out2, day="20261222")
    assert added == [] and info["used"] is False
    assert info["reason"] == "use_scope_not_authorized"


# ---------------------------------------------------------------------------
# 3) 哈希不符 → 拒绝；伪造/越权回执 → 独立审计失败
# ---------------------------------------------------------------------------
def test_wrong_whitelist_raw_sha_rejects(tmp_path, monkeypatch):
    def mutate(a):
        a["candidate_b_entries"][0]["raw_sha256"] = "0" * 64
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
    bad, _cov = ahr.verify_out_dir(w["root"], w["out"],
                                  {"receipts": forged, "atlas_history_reuse": info})
    assert any("history_reuse_candidate_b_not_whitelisted" in x for x in bad), bad
    # 删除冻结授权副本 → 必失败
    (w["out"] / "calendar_sources" / ahr.AUTH_FILENAME).unlink()
    bad2, _cov2 = ahr.verify_out_dir(w["root"], w["out"],
                                     {"receipts": added, "atlas_history_reuse": info})
    assert "history_reuse_authorization_bundle_missing" in bad2


def test_verify_out_dir_rejects_changed_bundled_authorization(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    added, info = _apply(w)
    p = w["out"] / "calendar_sources" / ahr.AUTH_FILENAME
    auth = json.loads(p.read_text(encoding="utf-8"))
    auth["authorized_by"] = "冒充授权人"
    p.write_text(json.dumps(auth, ensure_ascii=False, indent=1), encoding="utf-8")
    bad, _ = ahr.verify_out_dir(w["root"], w["out"],
                                {"receipts": added, "atlas_history_reuse": info})
    assert any("history_reuse_receipt_auth_hash_mismatch" in x for x in bad), bad


# ---------------------------------------------------------------------------
# 4) 仅本次：消费后拒绝、实时授权立即失效；历史报告冻结副本仍可复核
# ---------------------------------------------------------------------------
def test_mark_consumed_revokes_and_blocks_reuse(tmp_path, monkeypatch):
    w = _world(tmp_path, monkeypatch)
    added, info = _apply(w)
    ledger = {"receipts": added, "atlas_history_reuse": info}
    (w["out"] / "p1a_raw_receipts.json").write_text(
        json.dumps(ledger, ensure_ascii=False), encoding="utf-8")
    assert ahr.mark_consumed(w["root"], REPORT_KEY, w["out"]) is True
    live = json.loads((w["root"] / ahr.AUTH_FILENAME).read_text(encoding="utf-8"))
    assert live["enabled"] is False and live["revoked_reason"] == f"consumed_once:{REPORT_KEY}"
    cons = json.loads(ahr.consumption_path(w["root"]).read_text(encoding="utf-8"))
    assert cons["uses"][0]["report_key"] == REPORT_KEY
    assert cons["uses"][0]["used"] is True
    # 二次执行：实时授权已撤销 → 拒绝
    added2, info2 = _apply(w, trace=w["root"] / ".iia_traces" / "trace2")
    assert added2 == [] and info2["reason"] == "authorization_disabled"
    # 即使把 enabled 改回 true，消费账本仍拒绝同一报告键
    live["enabled"] = True
    (w["root"] / ahr.AUTH_FILENAME).write_text(json.dumps(live, ensure_ascii=False, indent=1), encoding="utf-8")
    added3, info3 = _apply(w, trace=w["root"] / ".iia_traces" / "trace3")
    assert added3 == [] and info3["reason"] == "authorization_consumed_for_report"
    # 已交付报告使用冻结授权副本独立复核仍通过
    bad, _cov = ahr.verify_out_dir(w["root"], w["out"], ledger)
    assert bad == []
