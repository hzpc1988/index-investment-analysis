# -*- coding: utf-8 -*-
"""中国结算官方通知接入 / 深交所正式配置但允许补足 / P1a 角色契约测试。"""
from __future__ import annotations

import json
import pathlib
import sys
import threading

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import calendar_provenance as cp  # noqa: E402
import p1a_trace  # noqa: E402
import single_raw_receipts as SRR  # noqa: E402
from stats import test_v465_calendar_provenance as CAL  # noqa: E402

REPORT_NAME = cp.REPORT_FILENAME


@pytest.fixture(autouse=True)
def _trace_env_guard(monkeypatch):
    p1a_trace.uninstall()
    for name in ("IIA_P1A_TRACE_DIR", "IIA_P1A_TRACE_SECRETS", "LIXINGER_TOKEN"):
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


def _make_prod_calendar(tmp_path: pathlib.Path, base: str) -> pathlib.Path:
    obj = json.loads((REPO_ROOT / "market_calendar.json").read_text(encoding="utf-8"))
    spec = obj["markets"]["cn"]
    spec["source_urls"] = [base + "/sse/closed/", base + "/szse/notice.html",
                           base + "/chinaclear/notice.html", base + "/gov/content.htm"]
    spec.pop("optional_source_urls", None)
    spec["tolerated_failure_roles"] = ["szse_closure_notice", "csrc_holiday_notice"]
    cal = tmp_path / "market_calendar.json"
    cal.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    return cal


def test_market_calendar_declares_four_official_sources_including_szse():
    obj = json.loads((REPO_ROOT / "market_calendar.json").read_text(encoding="utf-8"))
    spec = obj["markets"]["cn"]
    urls = spec["source_urls"]
    opt = spec.get("optional_source_urls") or []
    assert len(urls) == 4
    assert any("chinaclear.cn" in u for u in urls)
    assert any("sse.com.cn" in u for u in urls)
    assert any("gov.cn" in u for u in urls)
    assert any("szse.cn" in u for u in urls)
    assert opt == []
    reg = {r["role"]: r for r in spec["official_source_registry"]}
    assert {"sse_annual_closures", "szse_closure_notice", "csrc_holiday_notice",
            "chinaclear_settlement_notice", "govcn_holiday_notice"} <= set(reg)
    assert reg["csrc_holiday_notice"]["url"] is None
    assert reg["csrc_holiday_notice"]["status"] == "official_url_not_found"
    assert reg["csrc_holiday_notice"]["document_number"] == "证监办发〔2025〕130号"
    assert "szse_closure_notice" in spec["tolerated_failure_roles"]
    assert "ChinaClear" in str(spec.get("source") or "")
    # 单指数 P1a 官方日历来源角色契约：四官方来源 + 国务院都在契约；深交所必须
    # 尝试，允许在其它官方来源补足其缺席时失败；证监会原文未找到时显式声明。
    assert "chinaclear_settlement_notice" in SRR.CALENDAR_SOURCE_ROLES
    assert "csrc_holiday_notice" in SRR.CALENDAR_SOURCE_ROLES
    assert "szse_closure_notice" in SRR.CALENDAR_SOURCE_ROLES
    assert len(SRR.CALENDAR_SOURCE_ROLES) == 5
    assert SRR.CALENDAR_REQUIRED_SUCCESS_ROLES == (
        "sse_annual_closures", "chinaclear_settlement_notice", "govcn_holiday_notice")
    assert SRR.CALENDAR_TOLERATED_ATTEMPT_ROLES == ("szse_closure_notice",)


def test_chinaclear_parser_extracts_only_real_holiday_ranges():
    text = cp.html_to_text(CAL.chinaclear_html())
    p = cp._parse_source("chinaclear_settlement_notice", text)
    assert p["ok"] is True and p["kind"] == "chinaclear_settlement_notice"
    assert p["year"] == 2026
    assert [h["name"] for h in p["holidays"]] == ["元旦", "春节", "清明节", "劳动节", "端午节", "中秋节", "国庆节"]
    assert all(h["days_consistent"] is True and h["computed_days"] == h["stated_days"] for h in p["holidays"])
    assert p["holidays"][0]["closure_ranges"][0]["start"] == "2026-01-01"
    assert p["holidays"][0]["closure_ranges"][0]["end"] == "2026-01-04"
    assert p["notice_date"] == "2025-12-22"
    assert any("not a full-year daily trading calendar" in w for w in p["warnings"])
    # 非中国结算通知必须解析失败，不得冒充官方原文
    bad = cp._parse_source("chinaclear_settlement_notice", "<html><body>无标题</body></html>")
    assert bad["ok"] is False


def test_szse_failure_attempted_and_covered_by_other_official_sources(tmp_path, monkeypatch, site):
    pages = CAL.default_pages()
    pages["/szse/notice.html"] = (503, {"Content-Type": "text/plain"}, b"szse unavailable")
    srv, base = site(pages)
    cal = _make_prod_calendar(tmp_path, base)
    trace = tmp_path / "trace"
    monkeypatch.setenv("IIA_P1A_TRACE_DIR", str(trace))
    assert p1a_trace.install_from_env() is True
    cap = cp.capture_calendar_sources(trace_dir=trace, calendar_path=cal, timeout=5)
    assert cap["source_urls"] == [base + "/sse/closed/", base + "/szse/notice.html",
                                  base + "/chinaclear/notice.html", base + "/gov/content.htm"]
    assert not cap.get("optional_source_urls")
    assert len(cap["sources"]) == 4
    by_role = {s["role"]: s for s in cap["sources"]}
    assert by_role["sse_annual_closures"]["fetch"]["ok"] is True
    assert by_role["chinaclear_settlement_notice"]["fetch"]["ok"] is True
    assert by_role["chinaclear_settlement_notice"]["optional"] is False
    assert by_role["govcn_holiday_notice"]["fetch"]["ok"] is True
    szse = by_role["szse_closure_notice"]
    assert szse["optional"] is False and szse["fetch"]["ok"] is False
    assert szse["fetch"]["http_status"] == 503 and szse["attempts"][-1]["ok"] is False
    # 失败尝试如实保留在 trace 中，绝不伪造成成功
    txns = [json.loads(line) for p in trace.glob("transactions-*.jsonl")
            for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]
    szse_tx = [t for t in txns if t.get("endpoint") == base + "/szse/notice.html"]
    assert szse_tx and all(t.get("http_status") == 503 for t in szse_tx)
    report_path = tmp_path / "report" / REPORT_NAME
    rep = cp.build_calendar_provenance(calendar_path=cal, report_path=report_path, trace_dir=trace)
    assert rep["verification"]["verified"] is True, rep["verification"]["failures"]
    assert not any(f.startswith("source_fetch_failed:szse") for f in rep["verification"]["failures"])
    assert any(w.startswith("source_fetch_failed_tolerated:szse_closure_notice")
               for w in rep["verification"]["warnings"])
    assert rep["evidence"]["exchange_annual_notice_years"] == [2026]
    assert rep["evidence"]["state_council_rule_derived_years"] == [2027]
    assert rep["evidence"]["chinaclear_notice_years"] == [2026]
    assert rep["evidence"]["chinaclear_notice_usage"] == "official_text_cross_check_only_not_full_year_trading_sequence"
    assert rep["evidence"]["exchange_partial_notice_years"] == []
    y26 = rep["derivation"]["years"]["2026"]
    assert any(c.get("source") == "chinaclear_settlement_notice" and c.get("ok") is True
               for c in y26.get("cross_checks") or [])
    opt = cp.public_optional_sources(rep)
    assert opt == []
    tol = cp.public_tolerated_sources(rep)
    assert len(tol) == 1 and tol[0]["role"] == "szse_closure_notice"
    assert tol[0]["optional"] is False and tol[0]["failure_tolerated"] is True
    assert tol[0]["ok"] is False and tol[0]["http_status"] == 503 and tol[0]["attempts"] == 1
    res = cp.verify_calendar_provenance(cal, report_path, trace_dir=trace)
    assert res["verified"] is True, res["failures"]
    off = cp.verify_calendar_provenance(cal, report_path)
    assert off["verified"] is True, off["failures"]
    assert len(res["sources"]) == 4
    assert any(s["role"] == "szse_closure_notice" and s["optional"] is False
               and s["failure_tolerated"] is True and s["fetch_ok"] is False for s in res["sources"])
    assert any(b["role"] == "szse_closure_notice" and b.get("found") is True
               and b.get("fetch_ok") is False and b.get("failure_tolerated") is True
               for b in res["trace_bindings"])


def test_chinaclear_crosscheck_conflict_fails_closed(tmp_path, monkeypatch, site):
    bad_html = CAL.chinaclear_html().replace(
        "2026年9月25日至9月27日", "2026年9月21日至9月23日")
    pages = CAL.default_pages()
    pages["/chinaclear/notice.html"] = (200, {"Content-Type": "text/html"}, bad_html.encode("utf-8"))
    srv, base = site(pages)
    cal = _make_prod_calendar(tmp_path, base)
    trace = tmp_path / "trace"
    cap = cp.capture_calendar_sources(trace_dir=trace, calendar_path=cal, timeout=5)
    assert all(s["fetch"]["ok"] for s in cap["sources"])
    rep = cp.build_calendar_provenance(calendar_path=cal, report_path=tmp_path / "report" / REPORT_NAME,
                                       trace_dir=trace)
    assert rep["verification"]["verified"] is False
    fails = rep["verification"]["failures"]
    assert any("chinaclear_notice_conflict:chinaclear_settlement_notice:2026-09-21" == f for f in fails), fails
    assert any("chinaclear_notice_missing_derived_closure:chinaclear_settlement_notice:2026-09-25" == f for f in fails), fails


def test_chinaclear_stated_days_mismatch_parse_fails_closed(tmp_path, monkeypatch, site):
    bad_html = CAL.chinaclear_html().replace(
        "2026年9月25日至9月27日", "2026年9月25日至9月28日")  # 仍写休市3天，实际4天
    pages = CAL.default_pages()
    pages["/chinaclear/notice.html"] = (200, {"Content-Type": "text/html"}, bad_html.encode("utf-8"))
    srv, base = site(pages)
    cal = _make_prod_calendar(tmp_path, base)
    cap = cp.capture_calendar_sources(calendar_path=cal, timeout=5, archive_dir=tmp_path / "arc")
    rep = cp.build_calendar_provenance(calendar_path=cal, report_path=tmp_path / "report" / REPORT_NAME,
                                       archive_dir=tmp_path / "arc")
    assert rep["verification"]["verified"] is False
    assert any(f.startswith("parse_failed:chinaclear_settlement_notice:") for f in rep["verification"]["failures"])
