# -*- coding: utf-8 -*-
"""通用连续授权：官方日历来源历史真实留档复用（非本轮新抓取）的针对性测试。

覆盖：四官方来源配置（深交所必需尝试、允许由其他官方来源补足）；授权 + 精确
raw SHA-256 匹配 → reused/fresh=false；无授权、授权关闭、哈希不符、报告作用域
不符、无显式 scope → 一律拒绝；实时抓取成功优先且不产生复用；重复使用不消费、
不自动失效/撤销；旧一次性消费账本不阻止通用授权；篡改历史/报告归档 raw → 独立
复核失败；补充来源不冒充深交所回执。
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
import historical_archive_reuse as har  # noqa: E402
import p1a_trace  # noqa: E402
from stats import test_v465_calendar_provenance as CAL  # noqa: E402

GOOD_SCOPE = "atlas/20261223"
OTHER_SCOPE = "single/cn/000300/20261222"
REPORT_NAME = cp.REPORT_FILENAME


def _iso(d: dt.datetime) -> str:
    return d.astimezone(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@pytest.fixture(autouse=True)
def _trace_env_guard(monkeypatch):
    p1a_trace.uninstall()
    for name in ("IIA_P1A_TRACE_DIR", "IIA_P1A_TRACE_SECRETS", "LIXINGER_TOKEN",
                 "IIA_HISTORICAL_REUSE_AUTHORIZATION"):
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
           allowed_scopes: list[str] | None = None, szse_status: int = 503):
    """四源配置 + 深交所失败（默认 503）+ 历史真实成功 trace/raw + 连续授权。"""
    root = tmp_path / "root"
    root.mkdir()
    (root / "VERSION").write_text("480", encoding="utf-8")
    now = dt.datetime.now(dt.timezone.utc)
    orig_started = _iso(now - dt.timedelta(minutes=20))
    orig_ended = _iso(now - dt.timedelta(minutes=20) + dt.timedelta(milliseconds=250))
    szse_raw = CAL.szse_html().encode("utf-8")
    pages = {
        "/sse/closed/": (200, {"Content-Type": "text/html"}, CAL.sse_html().encode("utf-8")),
        "/szse/notice.html": ((200, {"Content-Type": "text/html"}, szse_raw) if szse_status == 200
                              else (szse_status, {"Content-Type": "text/plain"}, b"service unavailable")),
        "/chinaclear/notice.html": (200, {"Content-Type": "text/html"}, CAL.chinaclear_html().encode("utf-8")),
        "/gov/content.htm": (200, {"Content-Type": "text/html"}, CAL.gov_html().encode("utf-8")),
    }
    srv, base = site(pages)
    cal_obj = json.loads((REPO_ROOT / "market_calendar.json").read_text(encoding="utf-8"))
    urls = [base + "/sse/closed/", base + "/szse/notice.html",
            base + "/chinaclear/notice.html", base + "/gov/content.htm"]
    cal_obj["markets"]["cn"]["source_urls"] = list(urls)
    cal_obj["markets"]["cn"].pop("optional_source_urls", None)
    cal = root / "market_calendar.json"
    cal.write_text(json.dumps(cal_obj, ensure_ascii=False, indent=1), encoding="utf-8")
    # 历史真实成功抓取：原始 raw 字节 + 事务（endpoint/raw hash/txn/时间）。
    raw_sha = cp._sha(szse_raw)
    orig_rel = ".iia_traces/orig-trace"
    orig_td = root / orig_rel
    (orig_td / "raw").mkdir(parents=True)
    (orig_td / "raw" / "tx-szse-ok.bin").write_bytes(szse_raw)
    txn = {
        "txn_id": "tx-szse-ok", "endpoint": urls[1], "method": "GET",
        "input_key": "622911", "raw_path": "raw/tx-szse-ok.bin",
        "raw_response_sha256": raw_sha, "raw_stored_sha256": raw_sha,
        "raw_response_bytes": len(szse_raw), "raw_redacted": False,
        "http_status": 200, "business_status": "ok", "error_type": "",
        "started_at": orig_started, "ended_at": orig_ended,
        "request_fingerprint_sha256": "a" * 64,
        "response_content_type": "text/html", "response_content_encoding": "",
        "parser_version": "p1a-trace/1", "attempt_index": 1, "is_retry": False,
        "source": "unknown",
    }
    (orig_td / "transactions-19072.jsonl").write_text(
        json.dumps(txn, ensure_ascii=False) + "\n", encoding="utf-8")
    auth = {
        "schema": har.AUTH_SCHEMA,
        "enabled": True,
        "authorization_id": "test-user-continuous",
        "authorized_by": "用户（仓库所有者）",
        "authorized_at": _iso(now - dt.timedelta(minutes=10)),
        "scope": {
            "purpose": "持续测试授权（可重复、不消费、不过期）",
            "version": "480",
            "valid_from": _iso(now - dt.timedelta(minutes=10)),
            "allowed_report_keys": list(allowed_scopes if allowed_scopes is not None else ["atlas/*"]),
            "allowed_usages": ["calendar_source", "p1a_receipt"],
            "allowed_domains": ["official_calendar_source", "candidate_b", "etf"],
            "allowed_calendar_roles": ["szse_closure_notice"],
            "allowed_calendar_urls": [urls[1]],
            "allowed_sources": ["candidate_b_szse", "candidate_b_sse", "candidate_b_csindex",
                                "tencent_daily", "eastmoney_nav", "eastmoney_fee", "sse_eod", "szse_eod"],
            "original_trace_rels": [orig_rel],
            "reuse_policy": har.REUSE_POLICY,
            "allowed_use": "continuous test only",
        },
        "entries": [{
            "usage": "calendar_source",
            "role": "szse_closure_notice", "kind": "szse_closure_notice",
            "url": urls[1], "raw_sha256": raw_sha, "raw_bytes": len(szse_raw),
            "original_trace_rel": orig_rel, "original_txn_id": "tx-szse-ok",
            "original_raw_path": "raw/tx-szse-ok.bin",
            "original_fetched_at": orig_started, "original_http_status": 200,
        }],
    }
    if auth_mutation is not None:
        auth_mutation(auth)
    if include_auth:
        (root / har.AUTH_FILENAME).write_text(
            json.dumps(auth, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"root": root, "cal": cal, "base": base, "urls": urls, "srv": srv,
            "orig_td": orig_td, "raw": szse_raw, "raw_sha": raw_sha, "auth": auth,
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
# 1) 四源配置：SSE/SZSE/CSRC/ChinaClear（+国务院）都在配置；深交所正式尝试
# ---------------------------------------------------------------------------
def test_four_official_sources_are_configured_and_szse_is_not_deleted():
    obj = json.loads((REPO_ROOT / "market_calendar.json").read_text(encoding="utf-8"))
    spec = obj["markets"]["cn"]
    urls = spec["source_urls"]
    assert any("sse.com.cn" in u for u in urls)
    assert any("szse.cn" in u for u in urls)
    assert any("chinaclear.cn" in u for u in urls)
    assert any("gov.cn" in u for u in urls)
    assert "szse.cn" not in str(spec.get("optional_source_urls") or [])
    reg = {r["role"]: r for r in spec["official_source_registry"]}
    assert {"sse_annual_closures", "szse_closure_notice", "csrc_holiday_notice",
            "chinaclear_settlement_notice", "govcn_holiday_notice"} <= set(reg)
    assert reg["csrc_holiday_notice"]["url"] is None
    assert reg["csrc_holiday_notice"]["status"] == "official_url_not_found"
    assert reg["csrc_holiday_notice"]["document_number"] == "证监办发〔2025〕130号"
    assert reg["csrc_holiday_notice"]["search_evidence"]
    assert reg["szse_closure_notice"]["required_attempt"] is True
    assert "szse_closure_notice" in spec["tolerated_failure_roles"]


def test_szse_failure_is_attempted_recorded_and_covered_by_other_official_sources(tmp_path, site):
    world = _world(tmp_path, site, include_auth=False)
    cap = _capture(world, use_scope=None)
    szse = _by_role(cap)
    assert szse.get("optional") is False
    assert szse["fetch"]["ok"] is False
    assert szse["fetch"]["http_status"] == 503 and szse["attempts"] == [
        {**szse["attempts"][-1], "ok": False, "http_status": 503}]
    # 每次运行真实发出深交所请求并保留失败尝试。
    assert "/szse/notice.html" in world["srv"].requests
    assert world["trace"].joinpath("transactions-1.jsonl").is_file() or any(world["trace"].glob("transactions-*.jsonl"))
    rep = _build(world)
    assert rep["verification"]["verified"] is True, rep["verification"]["failures"]
    assert any(w.startswith("source_fetch_failed_tolerated:szse_closure_notice") for w in rep["verification"]["warnings"])
    by_role = {s["role"]: s for s in rep["sources"]}
    assert by_role["szse_closure_notice"]["fetch"]["ok"] is False
    assert by_role["szse_closure_notice"]["optional"] is False
    assert by_role["szse_closure_notice"]["failure_tolerated"] is True
    for role in ("sse_annual_closures", "chinaclear_settlement_notice", "govcn_holiday_notice"):
        assert by_role[role]["fetch"]["ok"] is True
        assert by_role[role]["fetch"].get("reused") is not True
    assert rep["evidence"]["historical_archive_reuse"] == []
    assert rep["evidence"]["failed_or_reused_sources"][0]["role"] == "szse_closure_notice"
    # 补充来源不冒充深交所：深交所失败就仍是失败，没有 cn:szse 成功回执。
    assert cp.verify_calendar_provenance(world["cal"], world["report_path"], trace_dir=world["trace"])["verified"] is True


def test_csrc_parser_accepts_official_shape_and_rejects_other_pages():
    body = "".join(
        f"<p>{CAL._CN_NUM[i]}、{name}：{b}</p>"
        for i, (name, b) in enumerate(CAL.SSE_ROWS))
    text = cp.html_to_text(
        '<html><head><title>关于2026年部分节假日放假和休市安排的通知</title></head><body>'
        '<h1>关于2026年部分节假日放假和休市安排的通知</h1><p>证监办发〔2025〕130号</p>'
        '<p>现将2026年部分节假日放假和休市安排通知如下：</p>'
        + body + '</body></html>')
    parsed = cp._parse_source("csrc_holiday_notice", text)
    assert parsed["ok"] is True and parsed["kind"] == "csrc_holiday_notice"
    assert parsed["year"] == 2026 and parsed["document_number"] == "证监办发〔2025〕130号"
    assert [h["name"] for h in parsed["holidays"]] == ["元旦", "春节", "清明节", "劳动节", "端午节", "中秋节", "国庆节"]
    assert cp._parse_source("csrc_holiday_notice", "<html><body>无标题</body></html>")["ok"] is False


def test_chinaclear_or_sse_never_impersonates_szse():
    obj = json.loads((REPO_ROOT / "market_calendar.json").read_text(encoding="utf-8"))
    spec = obj["markets"]["cn"]
    # 配置里深交所是独立 URL / 独立 role；中国结算的通知不会归到 szse。
    assert any("chinaclear.cn" in u and "szse" not in u for u in spec["source_urls"])
    assert any("szse.cn" in u for u in spec["source_urls"])
    assert cp._kind_from_url("https://www.chinaclear.cn/zdjs/a.shtml") == "chinaclear_settlement_notice"
    assert cp._kind_from_url("https://www.szse.cn/www/disclosure/notice/general/t20260917_622911.html") == "szse_closure_notice"
    assert cp._kind_from_url("https://www.csrc.gov.cn/csrc/c100028/c1/content.shtml") == "csrc_holiday_notice"
    assert cp._kind_from_url("https://www.sse.com.cn/disclosure/dealinstruc/closed/") == "sse_annual_schedule"


# ---------------------------------------------------------------------------
# 2) 授权 + 精确 raw hash 匹配 → 通过且标 reused / 非 fresh；可重复不消费
# ---------------------------------------------------------------------------
def test_authorized_reuse_passes_and_is_marked_non_fresh(tmp_path, site):
    world = _world(tmp_path, site)
    cap = _capture(world)
    szse = _by_role(cap)
    f = szse["fetch"]
    assert f["ok"] is True and f["reused"] is True and f["fresh"] is False
    assert f["transport"] == har.REUSE_TRANSPORT
    assert f["provenance_label"] == har.REUSE_LABEL == "历史真实留档复用（非本轮新抓取）"
    assert f["http_status"] == 200 and f["http_status_origin"].startswith("historical_capture:")
    assert f["fetched_at"] == world["auth"]["entries"][0]["original_fetched_at"]
    # 本轮真实 HTTP 尝试仍是失败记录，且没有被写成成功事务
    assert szse["attempts"] and all(a["ok"] is False for a in szse["attempts"])
    assert "trace" not in f
    r = f["reuse"]
    assert r["kind"] == har.REUSE_KIND and r["usage"] == "calendar_source"
    assert r["original_fetch"]["txn_id"] == "tx-szse-ok"
    assert r["original_fetch"]["trace_dir"] == world["auth"]["entries"][0]["original_trace_rel"]
    assert r["original_fetch"]["raw_path"] == "raw/tx-szse-ok.bin"
    assert r["original_fetch"]["raw_sha256"] == world["raw_sha"]
    assert r["authorized_by"] == "用户（仓库所有者）"
    assert r["authorized_at"] == world["auth"]["authorized_at"]
    assert r["use_scope"] == {"report_key": GOOD_SCOPE}
    assert r["fresh"] is False and r.get("one_time") is None
    assert "valid_until" not in r["authorization_scope"]
    assert (world["trace"] / "raw" / f"reuse-szse_closure_notice-{world['raw_sha'][:16]}.bin").read_bytes() == world["raw"]
    assert (world["out"] / "calendar_sources" / har.AUTH_FILENAME).is_file()
    assert cap["reuse_authorization"]["authorization_id"] == "test-user-continuous"
    # 另外三个来源仍为本轮真实 fresh HTTP 成功（未放宽）
    for role in ("sse_annual_closures", "chinaclear_settlement_notice", "govcn_holiday_notice"):
        ff = _by_role(cap, role)["fetch"]
        assert ff["ok"] is True and ff.get("reused") is not True and ff.get("fresh") is not False

    rep = _build(world)
    assert rep["verification"]["verified"] is True, rep["verification"]
    rs = next(s for s in rep["sources"] if s["role"] == "szse_closure_notice")
    assert rs["fetch"]["reused"] is True and rs["fetch"]["fresh"] is False
    assert rs["provenance"] == "historical_archive_reuse"
    assert rs["provenance_label"] == har.REUSE_LABEL
    ev = rep["evidence"]["historical_archive_reuse"]
    assert len(ev) == 1 and ev[0]["role"] == "szse_closure_notice"
    assert ev[0]["authorization_id"] == "test-user-continuous" and ev[0]["fresh"] is False
    assert any(w.startswith("historical_archive_reuse:szse_closure_notice:") for w in rep["verification"]["warnings"])

    res = cp.verify_calendar_provenance(world["cal"], world["report_path"], trace_dir=world["trace"])
    assert res["verified"] is True, res["failures"]
    assert len(res["reused_sources"]) == 1 and res["reused_sources"][0]["reused"] is True
    assert res["reused_sources"][0]["fresh"] is False
    assert res["reused_sources"][0]["original_trace_verified"] is True
    b = next(x for x in res["trace_bindings"] if x["role"] == "szse_closure_notice")
    assert b["reused"] is True and b["fresh"] is False and b["current_trace_binding_skipped"] is True
    res_off = cp.verify_calendar_provenance(world["cal"], world["report_path"])
    assert res_off["verified"] is True, res_off["failures"]
    assert res_off["reused_sources"][0]["fresh"] is False

    rows = har.reused_calendar_receipts(world["root"], world["out"], world["trace"], rep,
                                        day="20261222", parser_version=rep["parser_version"])
    assert len(rows) == 1
    rr = rows[0]
    assert rr["evidence_grade"] == har.REUSE_EVIDENCE_GRADE
    assert rr["reused"] is True and rr["fresh"] is False
    assert rr["provenance_label"] == har.REUSE_LABEL
    assert rr["http_status"] == 200 and rr["http_status_origin"].startswith("historical_capture:")
    assert rr["domain"] == "official_calendar_source" and rr["input_key"] == "cn:szse_closure_notice"
    assert (world["trace"] / rr["raw_response_path"]).is_file()
    assert har.verify_receipt_record(rr) == []
    bad = dict(rr); bad["fresh"] = True
    assert har.verify_receipt_record(bad)
    bad2 = dict(rr); bad2["evidence_grade"] = "live_raw_http"
    assert har.verify_receipt_record(bad2)


def test_reuse_is_repeatable_not_consumed_and_old_consumption_ledgers_do_not_block(tmp_path, site):
    world = _world(tmp_path, site)
    # 旧的“一次性消费账本”即使存在且已记录同报告键/授权，也不得阻止通用授权。
    cache = world["root"] / "cache"
    cache.mkdir()
    for name in ("calendar_source_reuse_consumption.json", "atlas_history_reuse_consumption.json"):
        (cache / name).write_text(json.dumps(
            {"schema": "legacy", "uses": [{"report_key": GOOD_SCOPE}]}), encoding="utf-8")
    for i in range(3):
        cap = _capture(world, out_name=f"out{i}", trace_name=f"trace{i}")
        szse = _by_role(cap)
        assert szse["fetch"].get("reused") is True and szse["fetch"]["fresh"] is False, i
        _build(world, out_name=f"out{i}", trace_name=f"trace{i}")
        assert world["report"]["verification"]["verified"] is True
    live = json.loads((world["root"] / har.AUTH_FILENAME).read_text(encoding="utf-8"))
    assert live["enabled"] is True
    assert "revoked_at" not in live and "revoked_reason" not in live
    assert not (cache / "historical_archive_reuse_consumption.json").exists()
    assert not list(cache.glob("*historical*consumption*"))


def test_realtime_success_preferred_and_old_archive_never_overwrites_fresh(tmp_path, site):
    world = _world(tmp_path, site, szse_status=200)
    cap = _capture(world)
    szse = _by_role(cap)
    f = szse["fetch"]
    assert f["ok"] is True
    assert f.get("reused") is not True and "reuse" not in f
    assert f["raw_sha256"] == world["raw_sha"]  # 与历史同内容也仍是本轮 fresh 成功
    assert szse["attempts"] and szse["attempts"][0]["ok"] is True
    assert "reuse_denied" not in szse
    rep = _build(world)
    assert rep["verification"]["verified"] is True
    assert rep["evidence"]["historical_archive_reuse"] == []
    assert cp.verify_calendar_provenance(world["cal"], world["report_path"], trace_dir=world["trace"])["verified"] is True
    # 旧历史授权未覆盖本轮 fresh 回执：本轮 trace 中 szse 事务成功且 raw 来自本轮抓取。
    res = cp.verify_calendar_provenance(world["cal"], world["report_path"], trace_dir=world["trace"])
    b = next(x for x in res["trace_bindings"] if x["role"] == "szse_closure_notice")
    assert b.get("reused") is not True and b.get("found") is True and b.get("http_status") == 200


# ---------------------------------------------------------------------------
# 3) 未授权 / 授权关闭 / 显式开关缺失 / 作用域不符 → 拒绝，不默认复用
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
    # 无授权不复用；但深交所失败可由其它官方来源补足 → verified 仍为 True，且无复用标记。
    assert rep["verification"]["verified"] is True
    assert rep["evidence"]["historical_archive_reuse"] == []
    assert any("source_fetch_failed_tolerated:szse_closure_notice" in w for w in rep["verification"]["warnings"])
    res = cp.verify_calendar_provenance(world["cal"], world["report_path"], trace_dir=world["trace"])
    assert res["verified"] is True and res["reused_sources"] == []


def test_disabled_authorization_rejects_reuse(tmp_path, site):
    def mutate(auth):
        auth["enabled"] = False
    world = _world(tmp_path, site, auth_mutation=mutate)
    cap = _capture(world)
    szse = _by_role(cap)
    assert szse["fetch"]["ok"] is False and szse["fetch"].get("reused") is not True
    assert szse["reuse_denied"] == "authorization_disabled"
    assert _build(world)["verification"]["verified"] is True


def test_explicit_scope_required_no_default_reuse(tmp_path, site):
    world = _world(tmp_path, site)
    cap = _capture(world, use_scope=None)
    szse = _by_role(cap)
    assert szse["fetch"]["ok"] is False and szse["fetch"].get("reused") is not True
    assert "reuse_denied" not in szse
    assert _build(world)["verification"]["verified"] is True


def test_wrong_report_scope_rejects_reuse(tmp_path, site):
    world = _world(tmp_path, site, allowed_scopes=[OTHER_SCOPE])
    cap = _capture(world, use_scope=GOOD_SCOPE)
    szse = _by_role(cap)
    assert szse["fetch"]["ok"] is False and szse["fetch"].get("reused") is not True
    assert szse["reuse_denied"] == "use_scope_not_authorized"
    assert _build(world)["verification"]["verified"] is True


def test_authorization_version_scope_must_match_current_version(tmp_path, site):
    def mutate(auth):
        auth["scope"]["version"] = "479"
    world = _world(tmp_path, site, auth_mutation=mutate)
    cap = _capture(world)
    szse = _by_role(cap)
    assert szse["fetch"]["ok"] is False and szse["fetch"].get("reused") is not True
    assert szse["reuse_denied"].startswith("authorization_version_mismatch")
    assert _build(world)["verification"]["verified"] is True


# ---------------------------------------------------------------------------
# 4) 哈希不符（授权 pin / 报告旁归档 raw / 历史原始 raw）→ 拒绝 / 复核失败
# ---------------------------------------------------------------------------
def test_wrong_pinned_raw_sha_rejects_reuse(tmp_path, site):
    def mutate(auth):
        auth["entries"][0]["raw_sha256"] = "0" * 64
    world = _world(tmp_path, site, auth_mutation=mutate)
    cap = _capture(world)
    szse = _by_role(cap)
    assert szse["fetch"]["ok"] is False and szse["fetch"].get("reused") is not True
    assert "original_transaction_raw_hash_mismatch" in str(szse.get("reuse_denied"))
    assert _build(world)["verification"]["verified"] is True


def test_tampered_historical_raw_fails_verify(tmp_path, site):
    world = _world(tmp_path, site)
    _capture(world)
    rep = _build(world)
    assert rep["verification"]["verified"] is True
    rawp = world["orig_td"] / "raw" / "tx-szse-ok.bin"
    rawp.write_bytes(world["raw"] + b"tampered")
    res = cp.verify_calendar_provenance(world["cal"], world["report_path"], trace_dir=world["trace"])
    assert res["verified"] is False
    assert any("original_raw_file_hash_mismatch" in f for f in res["failures"]), res["failures"]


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


def test_changed_live_authorization_does_not_invalidate_existing_report(tmp_path, site):
    # 持续授权文件以后可以追加/更新条目；已封存报告的冻结授权副本必须保持自包含可复核。
    world = _world(tmp_path, site)
    _capture(world)
    assert _build(world)["verification"]["verified"] is True
    p = world["root"] / har.AUTH_FILENAME
    auth = json.loads(p.read_text(encoding="utf-8"))
    auth["entries"].append(dict(auth["entries"][0], raw_sha256="f" * 64))
    p.write_text(json.dumps(auth, ensure_ascii=False, indent=1), encoding="utf-8")
    res = cp.verify_calendar_provenance(world["cal"], world["report_path"], trace_dir=world["trace"])
    assert res["verified"] is True, res["failures"]


def test_deleted_live_authorization_still_verifies_bundled_copy_but_blocks_new_capture(tmp_path, site):
    world = _world(tmp_path, site)
    _capture(world)
    assert _build(world)["verification"]["verified"] is True
    (world["root"] / har.AUTH_FILENAME).unlink()
    res = cp.verify_calendar_provenance(world["cal"], world["report_path"], trace_dir=world["trace"])
    assert res["verified"] is True, res["failures"]
    # 删除授权文件后，任何新的抓取复用都必须被拒绝（默认无授权不复用）
    cap2 = _capture(world, out_name="out2", trace_name="trace2")
    assert _by_role(cap2)["fetch"]["ok"] is False
    assert _by_role(cap2)["reuse_denied"] == "authorization_missing"
