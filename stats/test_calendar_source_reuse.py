# -*- coding: utf-8 -*-
"""一次性授权：官方日历来源历史真实留档复用（非本轮新抓取）的针对性测试。

覆盖：授权+精确 raw SHA-256 匹配→通过且明确标 reused/fresh=false；无授权、
授权关闭、哈希不符、报告作用域不符、无显式 scope、已消费→一律拒绝；
篡改报告旁归档 raw / 篡改历史原始 raw / 篡改实时授权文件→独立复核失败；
P1a 复用回执必须具备明确的非 fresh 标记，不能伪装成本轮 HTTP200。
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import sys
import threading

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import calendar_provenance as cp  # noqa: E402
import calendar_source_reuse as csr  # noqa: E402
import p1a_trace  # noqa: E402
from stats import test_v465_calendar_provenance as CAL  # noqa: E402

GOOD_SCOPE = "single/cn/000300/20261222"
OTHER_SCOPE = "atlas/20261223"
REPORT_NAME = cp.REPORT_FILENAME


def _iso(d: dt.datetime) -> str:
    return d.astimezone(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@pytest.fixture(autouse=True)
def _trace_env_guard(monkeypatch):
    p1a_trace.uninstall()
    for name in ("IIA_P1A_TRACE_DIR", "IIA_P1A_TRACE_SECRETS", "LIXINGER_TOKEN",
                 "IIA_CALENDAR_REUSE_AUTHORIZATION"):
        monkeypatch.delenv(name, raising=False)
    yield
    p1a_trace.uninstall()


@pytest.fixture
def site():
    servers = []

    def start(pages):
        srv = CAL._Server(("127.0.0.1", 0), CAL._Handler)
        srv.routes = dict(pages)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        servers.append(srv)
        return srv, f"http://127.0.0.1:{srv.server_address[1]}"

    yield start
    for srv in servers:
        try:
            srv.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            srv.server_close()
        except Exception:  # noqa: BLE001
            pass


def _world(tmp_path: pathlib.Path, site, *, include_auth: bool = True, auth_mutation=None,
           allowed_scopes: list[str] | None = None):
    """构造：本地官方页形状服务（深交所当前返回 503）+ 历史真实成功 trace/raw + 窄授权。"""
    root = tmp_path / "root"
    root.mkdir()
    (root / "VERSION").write_text("480", encoding="utf-8")
    now = dt.datetime.now(dt.timezone.utc)
    orig_started = _iso(now - dt.timedelta(minutes=20))
    orig_ended = _iso(now - dt.timedelta(minutes=20) + dt.timedelta(milliseconds=250))
    pages = {
        "/sse/closed/": (200, {"Content-Type": "text/html"}, CAL.sse_html().encode("utf-8")),
        "/szse/notice.html": (503, {"Content-Type": "text/plain"}, b"service unavailable"),
        "/gov/content.htm": (200, {"Content-Type": "text/html"}, CAL.gov_html().encode("utf-8")),
    }
    srv, base = site(pages)
    cal_obj = json.loads((REPO_ROOT / "market_calendar.json").read_text(encoding="utf-8"))
    urls = [base + "/sse/closed/", base + "/szse/notice.html", base + "/gov/content.htm"]
    cal_obj["markets"]["cn"]["source_urls"] = list(urls)
    cal = root / "market_calendar.json"
    cal.write_text(json.dumps(cal_obj, ensure_ascii=False, indent=1), encoding="utf-8")
    # 历史真实成功抓取：原始 raw 字节 + 事务（endpoint/raw hash/txn/时间）。
    raw = CAL.szse_html().encode("utf-8")
    raw_sha = cp._sha(raw)
    orig_rel = ".iia_traces/orig-trace"
    orig_td = root / orig_rel
    (orig_td / "raw").mkdir(parents=True)
    (orig_td / "raw" / "tx-szse-ok.bin").write_bytes(raw)
    txn = {
        "txn_id": "tx-szse-ok", "endpoint": urls[1], "method": "GET",
        "input_key": "622911", "raw_path": "raw/tx-szse-ok.bin",
        "raw_response_sha256": raw_sha, "raw_stored_sha256": raw_sha,
        "raw_response_bytes": len(raw), "raw_redacted": False,
        "http_status": 200, "business_status": "ok", "error_type": "",
        "started_at": orig_started, "ended_at": orig_ended,
        "request_fingerprint_sha256": "a" * 64,
        "response_content_type": "text/html", "response_content_encoding": "",
        "parser_version": "p1a-trace/1", "attempt_index": 1, "is_retry": False,
    }
    (orig_td / "transactions-19072.jsonl").write_text(
        json.dumps(txn, ensure_ascii=False) + "\n", encoding="utf-8")
    auth = {
        "schema": csr.AUTH_SCHEMA,
        "enabled": True,
        "one_time": True,
        "authorization_id": "test-user-once",
        "authorized_by": "用户（仓库所有者）",
        "authorized_at": _iso(now - dt.timedelta(minutes=10)),
        "scope": {
            "purpose": "仅本次测试授权",
            "version": "480",
            "valid_from": _iso(now - dt.timedelta(minutes=10)),
            "valid_until": _iso(now + dt.timedelta(hours=2)),
            "allowed_report_keys": list(allowed_scopes if allowed_scopes is not None else [GOOD_SCOPE]),
            "allowed_use": "only test",
        },
        "sources": [{
            "role": "szse_closure_notice", "kind": "szse_closure_notice",
            "url": urls[1], "raw_sha256": raw_sha, "raw_bytes": len(raw),
            "original_trace_rel": orig_rel, "original_txn_id": "tx-szse-ok",
            "original_raw_path": "raw/tx-szse-ok.bin",
            "original_fetched_at": orig_started, "original_http_status": 200,
        }],
    }
    if auth_mutation is not None:
        auth_mutation(auth)
    if include_auth:
        (root / csr.AUTH_FILENAME).write_text(
            json.dumps(auth, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"root": root, "cal": cal, "base": base, "urls": urls, "srv": srv,
            "orig_td": orig_td, "raw": raw, "raw_sha": raw_sha, "auth": auth,
            "now": now}


def _capture(world, *, use_scope=GOOD_SCOPE, out_name="out", trace_name="new-trace"):
    root = world["root"]
    out = root / out_name
    trace = root / ".iia_traces" / trace_name
    cap = cp.capture_calendar_sources(
        trace_dir=trace, calendar_path=world["cal"], timeout=5,
        archive_dir=out / "calendar_sources", retries=0,
        reuse_scope=({"report_key": use_scope} if use_scope is not None else None),
    )
    world.update({"out": out, "trace": trace, "cap": cap})
    return cap


def _by_role(cap, role="szse_closure_notice"):
    return next(s for s in cap["sources"] if s["role"] == role)


def _build(world, *, out_name="out", trace_name="new-trace", report_name=REPORT_NAME):
    root = world["root"]
    out = root / out_name
    trace = root / ".iia_traces" / trace_name
    rp = out / report_name
    rep = cp.build_calendar_provenance(
        calendar_path=world["cal"], report_path=rp,
        trace_dir=trace, archive_dir=out / "calendar_sources")
    world.update({"report_path": rp, "report": rep, "trace": trace, "out": out})
    return rep


# ---------------------------------------------------------------------------
# 1) 授权 + 精确 raw hash 匹配 → 通过且标 reused / 非 fresh
# ---------------------------------------------------------------------------
def test_authorized_reuse_passes_and_is_marked_non_fresh(tmp_path, site):
    world = _world(tmp_path, site)
    cap = _capture(world)
    szse = _by_role(cap)
    f = szse["fetch"]
    assert f["ok"] is True and f["reused"] is True and f["fresh"] is False
    assert f["transport"] == csr.REUSE_TRANSPORT
    assert f["provenance_label"] == csr.REUSE_LABEL == "历史真实留档复用（非本轮新抓取）"
    assert f["http_status"] == 200 and f["http_status_origin"].startswith("historical_capture:")
    assert f["fetched_at"] == world["auth"]["sources"][0]["original_fetched_at"]
    # 本轮真实 HTTP 尝试仍是失败记录，且没有被写成成功事务
    assert szse["attempts"] and all(a["ok"] is False for a in szse["attempts"])
    assert "trace" not in f
    r = f["reuse"]
    assert r["original_fetch"]["txn_id"] == "tx-szse-ok"
    assert r["original_fetch"]["trace_dir"] == world["auth"]["sources"][0]["original_trace_rel"]
    assert r["original_fetch"]["raw_path"] == "raw/tx-szse-ok.bin"
    assert r["original_fetch"]["raw_sha256"] == world["raw_sha"]
    assert r["authorized_by"] == "用户（仓库所有者）"
    assert r["authorized_at"] == world["auth"]["authorized_at"]
    assert r["use_scope"] == {"report_key": GOOD_SCOPE}
    assert r["one_time"] is True and r["fresh"] is False
    assert (world["trace"] / "raw" / f"reuse-szse_closure_notice-{world['raw_sha'][:16]}.bin").read_bytes() == world["raw"]
    assert (world["out"] / "calendar_sources" / csr.REUSE_AUTH_FILENAME).is_file()
    assert cap["reuse_authorization"]["authorization_id"] == "test-user-once"
    # 另外两个来源仍为本轮真实 fresh HTTP 成功（未放宽）
    for role in ("sse_annual_closures", "govcn_holiday_notice"):
        ff = _by_role(cap, role)["fetch"]
        assert ff["ok"] is True and ff.get("reused") is not True and ff.get("fresh") is not False

    rep = _build(world)
    assert rep["verification"]["verified"] is True, rep["verification"]
    rs = next(s for s in rep["sources"] if s["role"] == "szse_closure_notice")
    assert rs["fetch"]["reused"] is True and rs["fetch"]["fresh"] is False
    assert rs["provenance"] == "historical_archive_reuse"
    assert rs["provenance_label"] == csr.REUSE_LABEL
    ev = rep["evidence"]["historical_archive_reuse"]
    assert len(ev) == 1 and ev[0]["role"] == "szse_closure_notice"
    assert ev[0]["authorization_id"] == "test-user-once" and ev[0]["fresh"] is False
    assert any(w.startswith("historical_archive_reuse:szse_closure_notice:") for w in rep["verification"]["warnings"])

    res = cp.verify_calendar_provenance(world["cal"], world["report_path"], trace_dir=world["trace"])
    assert res["verified"] is True, res["failures"]
    assert len(res["reused_sources"]) == 1 and res["reused_sources"][0]["reused"] is True
    assert res["reused_sources"][0]["fresh"] is False
    assert res["reused_sources"][0]["original_trace_verified"] is True
    b = next(x for x in res["trace_bindings"] if x["role"] == "szse_closure_notice")
    assert b["reused"] is True and b["fresh"] is False and b["current_trace_binding_skipped"] is True
    # 离线（仅报告旁归档）也可复核
    res_off = cp.verify_calendar_provenance(world["cal"], world["report_path"])
    assert res_off["verified"] is True, res_off["failures"]
    assert res_off["reused_sources"][0]["fresh"] is False

    # P1a 复用回执必须带明确非 fresh 证据，不能被误当成 fresh HTTP
    rows = csr.reused_calendar_receipts(world["root"], world["out"], world["trace"], rep,
                                        day="20261222", parser_version=rep["parser_version"])
    assert len(rows) == 1
    rr = rows[0]
    assert rr["evidence_grade"] == csr.REUSE_EVIDENCE_GRADE
    assert rr["reused"] is True and rr["fresh"] is False
    assert rr["provenance_label"] == csr.REUSE_LABEL
    assert rr["http_status"] == 200 and rr["http_status_origin"].startswith("historical_capture:")
    assert rr["domain"] == "official_calendar_source" and rr["input_key"] == "cn:szse_closure_notice"
    assert (world["trace"] / rr["raw_response_path"]).is_file()
    assert csr.verify_receipt_record(rr) == []
    bad = dict(rr)
    bad["fresh"] = True
    assert csr.verify_receipt_record(bad)
    bad2 = dict(rr)
    bad2["evidence_grade"] = "live_raw_http"
    assert csr.verify_receipt_record(bad2)


# ---------------------------------------------------------------------------
# 2) 未授权 / 授权关闭 / 显式开关缺失 / 作用域不符 → 拒绝，不默认复用
# ---------------------------------------------------------------------------
def test_no_authorization_rejects_reuse_even_with_matching_archive(tmp_path, site):
    world = _world(tmp_path, site, include_auth=False)
    cap = _capture(world)
    szse = _by_role(cap)
    assert szse["fetch"]["ok"] is False
    assert szse["fetch"].get("reused") is not True and "reuse" not in szse["fetch"]
    assert szse["reuse_denied"] == "authorization_missing"
    assert szse["attempts"] and all(a["ok"] is False for a in szse["attempts"])
    rep = _build(world)
    assert rep["verification"]["verified"] is False
    assert any("source_fetch_failed:szse_closure_notice" in f for f in rep["verification"]["failures"])
    res = cp.verify_calendar_provenance(world["cal"], world["report_path"], trace_dir=world["trace"])
    assert res["verified"] is False


def test_disabled_authorization_rejects_reuse(tmp_path, site):
    def mutate(auth):
        auth["enabled"] = False
    world = _world(tmp_path, site, auth_mutation=mutate)
    cap = _capture(world)
    szse = _by_role(cap)
    assert szse["fetch"]["ok"] is False and szse["fetch"].get("reused") is not True
    assert szse["reuse_denied"] == "authorization_disabled"
    assert _build(world)["verification"]["verified"] is False


def test_explicit_scope_required_no_default_reuse(tmp_path, site):
    world = _world(tmp_path, site)
    cap = _capture(world, use_scope=None)
    szse = _by_role(cap)
    assert szse["fetch"]["ok"] is False and szse["fetch"].get("reused") is not True
    assert "reuse_denied" not in szse
    assert _build(world)["verification"]["verified"] is False


def test_wrong_report_scope_rejects_reuse(tmp_path, site):
    world = _world(tmp_path, site, allowed_scopes=[OTHER_SCOPE])
    cap = _capture(world, use_scope=GOOD_SCOPE)
    szse = _by_role(cap)
    assert szse["fetch"]["ok"] is False and szse["fetch"].get("reused") is not True
    assert szse["reuse_denied"] == "use_scope_not_authorized"
    assert _build(world)["verification"]["verified"] is False


def test_authorization_version_scope_must_match_current_version(tmp_path, site):
    def mutate(auth):
        auth["scope"]["version"] = "479"
    world = _world(tmp_path, site, auth_mutation=mutate)
    cap = _capture(world)
    szse = _by_role(cap)
    assert szse["fetch"]["ok"] is False and szse["fetch"].get("reused") is not True
    assert szse["reuse_denied"] == "authorization_version_scope_not_supported"
    assert _build(world)["verification"]["verified"] is False


# ---------------------------------------------------------------------------
# 3) 哈希不符（授权 pin / 报告旁归档 raw / 历史原始 raw）→ 拒绝 / 复核失败
# ---------------------------------------------------------------------------
def test_wrong_pinned_raw_sha_rejects_reuse(tmp_path, site):
    def mutate(auth):
        auth["sources"][0]["raw_sha256"] = "0" * 64
    world = _world(tmp_path, site, auth_mutation=mutate)
    cap = _capture(world)
    szse = _by_role(cap)
    assert szse["fetch"]["ok"] is False and szse["fetch"].get("reused") is not True
    assert "original_transaction_raw_hash_mismatch" in str(szse.get("reuse_denied"))
    assert _build(world)["verification"]["verified"] is False


def test_tampered_historical_raw_fails_verify(tmp_path, site):
    world = _world(tmp_path, site)
    _capture(world)
    rep = _build(world)
    assert rep["verification"]["verified"] is True
    rawp = world["orig_td"] / "raw" / "tx-szse-ok.bin"
    rawp.write_bytes(world["raw"] + b"tampered")
    res = cp.verify_calendar_provenance(world["cal"], world["report_path"], trace_dir=world["trace"])
    assert res["verified"] is False
    assert any("reuse_original_raw_file_hash_mismatch" in f for f in res["failures"]), res["failures"]


def test_tampered_report_bundle_raw_fails_verify(tmp_path, site):
    world = _world(tmp_path, site)
    _capture(world)
    rep = _build(world)
    assert rep["verification"]["verified"] is True
    bundle_raw = world["out"] / "calendar_sources" / "raw" / f"szse_closure_notice-{world['raw_sha'][:16]}.bin"
    bundle_raw.write_bytes(world["raw"] + b"tampered")
    res = cp.verify_calendar_provenance(world["cal"], world["report_path"], trace_dir=world["trace"])
    assert res["verified"] is False
    assert any("raw_hash_mismatch:szse_closure_notice" in f for f in res["failures"]), res["failures"]


def test_changed_live_authorization_fails_existing_report_verify(tmp_path, site):
    world = _world(tmp_path, site)
    _capture(world)
    assert _build(world)["verification"]["verified"] is True
    p = world["root"] / csr.AUTH_FILENAME
    p.write_text(p.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    res = cp.verify_calendar_provenance(world["cal"], world["report_path"], trace_dir=world["trace"])
    assert res["verified"] is False
    assert any("reuse_live_authorization_changed" in f for f in res["failures"]), res["failures"]


def test_deleted_live_authorization_still_verifies_bundled_copy_but_blocks_new_capture(tmp_path, site):
    world = _world(tmp_path, site)
    _capture(world)
    assert _build(world)["verification"]["verified"] is True
    (world["root"] / csr.AUTH_FILENAME).unlink()
    res = cp.verify_calendar_provenance(world["cal"], world["report_path"], trace_dir=world["trace"])
    assert res["verified"] is True, res["failures"]
    assert any("reuse_live_authorization_absent_using_bundled_copy" in w for w in res["warnings"])
    # 删除授权文件后，任何新的抓取复用都必须被拒绝
    cap2 = _capture(world, out_name="out2", trace_name="trace2")
    assert _by_role(cap2)["fetch"]["ok"] is False
    assert _by_role(cap2)["reuse_denied"] == "authorization_missing"


# ---------------------------------------------------------------------------
# 4) 一次性：成功交付消费后同一报告键不能再次复用
# ---------------------------------------------------------------------------
def test_consumed_report_key_rejects_second_reuse(tmp_path, site):
    world = _world(tmp_path, site)
    _capture(world)
    rep = _build(world)
    assert rep["verification"]["verified"] is True
    original_path = world["report_path"]
    original_trace = world["trace"]
    assert csr.mark_consumed(world["root"], GOOD_SCOPE, original_path) is True
    assert csr.mark_consumed(world["root"], GOOD_SCOPE, original_path) is False
    cap2 = _capture(world, out_name="out2", trace_name="trace2")
    szse2 = _by_role(cap2)
    assert szse2["fetch"]["ok"] is False and szse2["fetch"].get("reused") is not True
    assert szse2["reuse_denied"] == "authorization_consumed_for_report"
    rep2 = _build(world, out_name="out2", trace_name="trace2")
    assert rep2["verification"]["verified"] is False
    # 原报告（已用授权）仍可复核，不因后续消费而破坏历史证据
    res = cp.verify_calendar_provenance(world["cal"], original_path, trace_dir=original_trace)
    assert res["verified"] is True, res["failures"]
