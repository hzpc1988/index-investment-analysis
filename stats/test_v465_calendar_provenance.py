# -*- coding: utf-8 -*-
"""v465 P1a-calendar：calendar_provenance 原始来源采集 / 确定性重建 / 离线校验回归。

覆盖：真实 urllib 抓取（本地 mock 官方页面形状）、p1a_trace 原始回执绑定、wire hash
（含 gzip）、归档、逐日 730 天规则推导与 market_calendar 比对、证据边界披露
（2027 无交易所年度公告）、篡改/抓取失败/解析失败/通知冲突/版本不符 fail-closed。
"""
from __future__ import annotations

import gzip
import hashlib
import http.server
import json
import pathlib
import sys
import threading
import urllib.parse

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import calendar_provenance as cp  # noqa: E402
import official_calendar  # noqa: E402
import p1a_trace  # noqa: E402

CAL_SRC = REPO_ROOT / "market_calendar.json"
REPORT_NAME = cp.REPORT_FILENAME

# ---------------------------------------------------------------------------
# 官方页面形状的本地 mock（文本摘自真实页面；缩进/标签结构覆盖解析分支）
# ---------------------------------------------------------------------------

SSE_ROWS = [
    ("元旦", "1月1日（星期四）至1月3日（星期六）休市，1月5日（星期一）起照常开市。另外，1月4日（星期日）为周末休市。"),
    ("春节", "2月15日（星期日）至2月23日（星期一）休市，2月24日（星期二）起照常开市。另外，2月14日（星期六）、2月28日（星期六）为周末休市。"),
    ("清明节", "4月4日（星期六）至4月6日（星期一）休市，4月7日（星期二）起照常开市。"),
    ("劳动节", "5月1日（星期五）至5月5日（星期二）休市，5月6日（星期三）起照常开市。另外，5月9日（星期六）为周末休市。"),
    ("端午节", "6月19日（星期五）至6月21日（星期日）休市，6月22日（星期一）起照常开市。"),
    ("中秋节", "9月25日（星期五）至9月27日（星期日）休市，9月28日（星期一）起照常开市。"),
    ("国庆节", "10月1日（星期四）至10月7日（星期三）休市，10月8日（星期四）起照常开市。另外，9月20日（星期日）、10月10日（星期六）为周末休市。"),
]

GOV_ROWS = [
    ("元旦", "1月1日（周五）至3日（周日）放假，共3天。"),
    ("春节", "2月5日（农历除夕、周五）至13日（农历正月初八、周六）放假调休，共9天。1月31日（周日）、2月14日（周日）上班。"),
    ("清明节", "4月3日（周六）至5日（周一）放假，共3天。"),
    ("劳动节", "5月1日（周六）至5日（周三）放假调休，共5天。5月8日（周六）上班。"),
    ("端午节", "6月9日（周三）放假，共1天。"),
    ("中秋节", "9月15日（周三）放假，共1天。"),
    ("国庆节", "10月1日（周五）至7日（周四）放假调休，共7天。9月26日（周日）、10月9日（周六）上班。"),
]
_CN_NUM = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十"]


def sse_html() -> str:
    rows = "".join(f'<tr valign="top"><td>{name}：</td><td>{body}</td></tr>' for name, body in SSE_ROWS)
    return (
        '<!doctype html><html><head><meta charset="utf-8"><title>休市安排</title></head><body>'
        '<h2 class="title_lev2">年度休市安排</h2><strong>2026年休市安排</strong>'
        f'<div class="table-responsive"><table class="table"><tbody>{rows}</tbody></table></div>'
        '<h2>相关公告</h2><dl><dd><a href="/x">关于2026年中秋节、国庆节休市安排的公告</a>'
        '<span>2026-09-17</span></dd></dl></body></html>'
    )


def szse_html() -> str:
    # 深交所正文是 Word 粘贴的拆分 <span>（数字/汉字分行），验证去空白拼接。
    return (
        '<!DOCTYPE html><html lang="zh-cmn-Hans"><head><meta charset="utf-8">'
        '<title>关于2026年中秋节、国庆节休市安排的通知</title></head><body>'
        '<div class="title">关于2026年中秋节、国庆节休市安排的通知</div>'
        '<div class="content"><p>各市场参与人：</p>'
        '<p><strong><span>一、休市安排</span></strong></p>'
        '<p><span>9</span><span>月</span><span>25</span>日（星期<span>五</span>）至'
        '<span>9</span><span>月</span><span>27</span>日（星期<span>日</span>）休市，'
        '<span>9</span><span>月</span><span>28</span>日（星期<span>一</span>）起照常开市。</p>'
        '<p><span>10月1日（</span><span>星期四</span><span>）至</span><span>10月</span><span>7日（星期三）休市，</span>'
        '<span>10月8日（星期四）起照常开市。</span></p>'
        '<p>另外，<span>9</span>月<span>20</span>日（星期<span>日</span>）、'
        '<span>10</span>月<span>10</span>日（星期<span>六</span>）为周末休市。</p>'
        '<p><strong><span>二、清算交收</span></strong></p><p>节假日期间清算交收事宜，按照中国证券登记结算有限责任公司的有关安排进行。</p>'
        '</div></body></html>'
    )


def chinaclear_html() -> str:
    """中国结算官方通知形状（节假日休市区间 + 配套清算交收说明，不是全年逐日序列）。"""
    return (
        '<!DOCTYPE html><html lang="zh-cmn-Hans"><head><meta charset="utf-8">'
        '<title>中国结算关于2026年部分节假日休市期间证券资金清算交收安排的通知</title></head><body>'
        '<div>中国结算关于2026年部分节假日休市期间证券资金清算交收安排的通知</div>'
        '<p>发布时间：2025-12-22</p><p>各结算参与单位：</p>'
        '<p>根据中国证监会关于2026年部分节假日放假和休市安排的相关通知精神和上海证券交易所、'
        '深圳证券交易所等交易场所休市安排，现将2026年部分节假日休市期间资金清算交收安排通知如下。</p>'
        '<p>一、元旦休市4天（含双休日，2026年1月1日至1月4日）</p>'
        '<p>1. 2026年1月1日至1月4日休市，资金交收顺延至1月5日。</p>'
        '<p>二、春节休市10天（含双休日，2026年2月14日至2月23日）</p>'
        '<p>三、清明节休市3天（含双休日，2026年4月4日至4月6日）</p>'
        '<p>四、劳动节休市5天（含双休日，2026年5月1日至5月5日）</p>'
        '<p>五、端午节休市3天（含双休日，2026年6月19日至6月21日）</p>'
        '<p>六、中秋节休市3天（含双休日，2026年9月25日至9月27日）</p>'
        '<p>七、国庆节休市7天（含双休日，2026年10月1日至10月7日）</p>'
        '<p>八、2026年部分节假日港股通业务清算交收安排，见附件1。</p>'
        '<p>中国结算 2025年12月22日</p></body></html>'
    )


def gov_html() -> str:
    paras = "".join(f'<p><strong>{_CN_NUM[i]}、{name}：</strong>{body}</p>' for i, (name, body) in enumerate(GOV_ROWS))
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        '<title>国务院办公厅关于2027年部分节假日安排的通知_国务院文件_中国政府网</title></head><body>'
        '<h1>国务院办公厅关于2027年部分节假日安排的通知</h1><p>国办发明电〔2026〕10号</p>'
        '<p>各省、自治区、直辖市人民政府，国务院各部委、各直属机构：</p>'
        '<p>经国务院批准，现将2027年元旦、春节、清明节、劳动节、端午节、中秋节和国庆节放假调休日期的具体安排通知如下。</p>'
        f'{paras}'
        '<p>国务院办公厅</p><p>2026年11月5日</p></body></html>'
    )


def default_pages() -> dict[str, tuple[int, dict, bytes]]:
    return {
        "/sse/closed/": (200, {"Content-Type": "text/html"}, sse_html().encode("utf-8")),
        "/chinaclear/notice.html": (200, {"Content-Type": "text/html"}, chinaclear_html().encode("utf-8")),
        "/szse/notice.html": (200, {"Content-Type": "text/html"}, szse_html().encode("utf-8")),
        "/gov/content.htm": (200, {"Content-Type": "text/html"}, gov_html().encode("utf-8")),
    }


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.routes: dict[str, tuple[int, dict, bytes]] = {}
        self.requests: list[str] = []
        self.lock = threading.Lock()


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        with self.server.lock:
            self.server.requests.append(self.path)
        route = self.server.routes.get(parsed.path)
        if route is None:
            status, headers, payload = 404, {"Content-Type": "text/plain"}, b"not found"
        else:
            status, headers, payload = route
            if callable(payload):
                status, headers, payload = payload(self.path)
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        if "Content-Length" not in (headers or {}):
            self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if payload:
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    def log_message(self, *args):  # noqa: D401
        pass


@pytest.fixture(autouse=True)
def _trace_env_guard(monkeypatch):
    p1a_trace.uninstall()
    for name in ("IIA_P1A_TRACE_DIR", "IIA_P1A_TRACE_SECRETS", "LIXINGER_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    yield
    p1a_trace.uninstall()


@pytest.fixture
def site():
    servers: list[_Server] = []

    def start(pages: dict | None = None):
        srv = _Server(("127.0.0.1", 0), _Handler)
        srv.routes = dict(pages if pages is not None else default_pages())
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


def _make_calendar(tmp_path: pathlib.Path, base: str, *, source_names: list[str] | None = None) -> pathlib.Path:
    obj = json.loads(CAL_SRC.read_text(encoding="utf-8"))
    paths = {"sse": "/sse/closed/", "chinaclear": "/chinaclear/notice.html",
             "szse": "/szse/notice.html", "gov": "/gov/content.htm"}
    names = list(source_names if source_names is not None else ["sse", "chinaclear", "gov"])
    obj["markets"]["cn"]["source_urls"] = [base + paths[n] for n in names]
    obj["markets"]["cn"].pop("optional_source_urls", None)
    cal = tmp_path / "market_calendar.json"
    cal.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    return cal


def _install_trace(monkeypatch, trace_dir: pathlib.Path) -> None:
    monkeypatch.setenv("IIA_P1A_TRACE_DIR", str(trace_dir))
    assert p1a_trace.install_from_env() is True


def _txns(trace_dir: pathlib.Path) -> list[dict]:
    rows: list[dict] = []
    for p in sorted(pathlib.Path(trace_dir).glob("transactions-*.jsonl")):
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return rows


def _resha(report_path: pathlib.Path) -> dict:
    """改报告字段后重算自哈希（模拟自洽的伪造/新 pin）。"""
    obj = json.loads(report_path.read_text(encoding="utf-8"))
    obj.pop("canonical_payload_sha256", None)
    obj["canonical_payload_sha256"] = cp._sha(cp._canon(obj))
    report_path.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    return obj


def _baseline(tmp_path: pathlib.Path, monkeypatch, site, *, pages=None, trace_name="trace"):
    srv, base = site(pages)
    cal = _make_calendar(tmp_path, base)
    trace = tmp_path / trace_name
    _install_trace(monkeypatch, trace)
    cap = cp.capture_calendar_sources(trace_dir=trace, calendar_path=cal, timeout=5)
    report_path = tmp_path / "report" / REPORT_NAME
    report = cp.build_calendar_provenance(calendar_path=cal, report_path=report_path, trace_dir=trace)
    return {"srv": srv, "base": base, "cal": cal, "trace": trace, "cap": cap,
            "report_path": report_path, "report": report}


# ---------------------------------------------------------------------------
# 1) 解析 + 显式规则：纯函数复现 730 天
# ---------------------------------------------------------------------------

def test_v465_parsers_and_rules_reproduce_730_sessions_without_network():
    cal_bytes = CAL_SRC.read_bytes()
    cal_obj = json.loads(cal_bytes.decode("utf-8"))
    urls = cal_obj["markets"]["cn"]["source_urls"]
    pages = [sse_html(), szse_html(), chinaclear_html(), gov_html()]
    kinds = ["sse_annual_schedule", "szse_closure_notice",
             "chinaclear_settlement_notice", "state_council_holiday_notice"]
    raws = []
    for i, (url, page, kind) in enumerate(zip(urls, pages, kinds)):
        text = cp.html_to_text(page)
        parsed = cp._parse_source(kind, text)
        assert parsed["ok"] is True, parsed
        raw = page.encode("utf-8")
        raws.append({"role": f"role_{i}", "kind": kind, "url": url,
                     "fetch": {"ok": True, "raw_sha256": cp._sha(raw), "content_encoding": "",
                               "content_type": "text/html"},
                     "raw_file": {"name": f"r{i}.bin", "sha256": cp._sha(raw)}, "raw_bytes": raw})
    res = cp._analyze("cn", cal_bytes, cal_obj, raws)
    assert res["failures"] == []
    assert res["comparison"]["match"] is True
    assert res["comparison"]["difference_count"] == 0
    assert res["comparison"]["calendar_session_count"] == 730
    assert res["derivation"]["derived_open_days"] == 485
    assert res["derivation"]["derived_closed_days"] == 245
    assert res["derivation"]["derived_canonical_sha256"] == res["comparison"]["calendar_canonical_sha256"]
    # 证据边界：2026 有交易所年度公告；2027 只有国务院通知 + 显式规则；深交所只作交叉核对。
    ev = res["evidence"]
    assert ev["claimed_official_verified_years"] == [2026, 2027]
    assert ev["exchange_annual_notice_years"] == [2026]
    assert ev["state_council_rule_derived_years"] == [2027]
    assert ev["exchange_partial_notice_years"] == [2026]
    assert ev["chinaclear_notice_years"] == [2026]
    assert ev["exchange_annual_notice_covers_claimed_years"] is False
    assert ev["missing_exchange_annual_notice_for_claimed_years"] == [2027]
    assert any(w.startswith("state_council_rule_derived:2027") for w in res["warnings"])
    assert any(w.startswith("chinaclear_settlement_notice_crosscheck_only:") for w in res["warnings"])
    y26 = res["derivation"]["years"]["2026"]
    y27 = res["derivation"]["years"]["2027"]
    assert y26["method"] == "exchange_annual_closure_schedule"
    assert len(y26["weekday_closures"]) == 19
    assert y26["cross_checks"][0]["ok"] is True
    assert y27["method"] == "state_council_holiday_schedule_plus_exchange_weekend_rule"
    assert len(y27["weekday_closures"]) == 18
    assert y27["makeup_workdays"] == ["2027-01-31", "2027-02-14", "2027-05-08", "2027-09-26", "2027-10-09"]
    assert y27["makeup_workdays_remain_closed"] == y27["makeup_workdays"]
    # 原文摘录/hash 必须存在且可复核。
    for src in res["sources"]:
        p = src["parse"]
        if p["kind"] == "sse_annual_schedule":
            for h in p["sections"][0]["holidays"]:
                assert h["excerpt"] and h["excerpt_sha256"] == cp._sha(h["excerpt"].encode("utf-8"))
        elif p["kind"] == "state_council_holiday_notice":
            for h in p["holidays"]:
                assert h["days_consistent"] is True
                assert h["excerpt_sha256"] == cp._sha(h["excerpt"].encode("utf-8"))


# ---------------------------------------------------------------------------
# 2) 真实 urllib 抓取（本地 mock）+ p1a_trace 绑定 + build/verify 往返
# ---------------------------------------------------------------------------

def test_v465_capture_build_verify_roundtrip_with_trace_and_offline_archive(tmp_path, monkeypatch, site):
    srv, base = site()
    cal = _make_calendar(tmp_path, base)
    trace = tmp_path / "trace"
    _install_trace(monkeypatch, trace)
    cap = cp.capture_calendar_sources(trace_dir=trace, calendar_path=cal, timeout=5)
    assert cap["schema"] == cp.CAPTURE_SCHEMA
    assert cap["source_urls"] == [base + "/sse/closed/", base + "/chinaclear/notice.html", base + "/gov/content.htm"]
    assert len(cap["sources"]) == 3
    assert all(s["fetch"]["ok"] is True and s["fetch"]["http_status"] == 200 for s in cap["sources"])
    assert all(s["fetch"]["wire_bytes"] > 0 for s in cap["sources"])
    # 每个源都绑定了 p1a_trace 事务，wire hash 与抓取字节一致，trace raw 文件存在且可哈希。
    txns = _txns(trace)
    assert len(txns) == 3
    by_endpoint = {t["endpoint"]: t for t in txns}
    for s in cap["sources"]:
        f = s["fetch"]
        assert f["trace"]["raw_response_sha256"] == f["raw_sha256"]
        assert f["trace"]["hash_matches_capture"] is True
        t = by_endpoint[s["url"]]
        assert (trace / t["raw_path"]).read_bytes() == (tmp_path / "trace" / "calendar_sources" / "raw" / s["raw_file"]["name"]).read_bytes()
        assert hashlib.sha256((trace / t["raw_path"]).read_bytes()).hexdigest() == f["raw_sha256"]
        assert f["raw_sha256"] == cp._sha((trace / "calendar_sources" / "raw" / s["raw_file"]["name"]).read_bytes())
        assert s["text_file"]["name"].endswith(".txt")
        assert (trace / "calendar_sources" / "text" / s["text_file"]["name"]).is_file()
    man = json.loads((trace / "calendar_sources" / "capture.json").read_text(encoding="utf-8"))
    assert man["schema"] == cp.CAPTURE_SCHEMA and len(man["sources"]) == 3
    assert man["calendar_file_sha256"] == cp._sha(cal.read_bytes())
    # 捕获阶段：每次 urlopen 请求都落到 mock server（真实 HTTP，不伪造）。
    assert sorted(srv.requests) == sorted(["/sse/closed/", "/chinaclear/notice.html", "/gov/content.htm"])

    report_path = tmp_path / "report" / REPORT_NAME
    report = cp.build_calendar_provenance(calendar_path=cal, report_path=report_path, trace_dir=trace)
    assert report_path.is_file()
    assert report["schema"] == cp.SCHEMA
    assert report["rule_version"] == cp.RULE_VERSION and report["parser_version"] == cp.PARSER_VERSION
    assert report["verification"]["verified"] is True
    assert report["verification"]["failures"] == []
    assert report["comparison"]["match"] is True
    assert report["comparison"]["difference_count"] == 0
    assert report["comparison"]["differences"] == []
    # 生成日历 canonical hash 与 market_calendar 当前 sessions 完全一致。
    src_sessions = json.loads(cal.read_text(encoding="utf-8"))["markets"]["cn"]["sessions"]
    assert report["calendar_canonical_sha256"] == cp.canonical_sessions_sha256(src_sessions)
    assert report["derivation"]["derived_canonical_sha256"] == report["calendar_canonical_sha256"]
    assert report["calendar_file_sha256"] == cp._sha(cal.read_bytes())
    assert report["evidence"]["exchange_annual_notice_years"] == [2026]
    assert report["evidence"]["state_council_rule_derived_years"] == [2027]
    assert report["evidence"]["exchange_annual_notice_covers_claimed_years"] is False
    # 报告自哈希 + 报告旁归档镜像（离线 verify 用）。
    body = {k: v for k, v in report.items() if k != "canonical_payload_sha256"}
    assert report["canonical_payload_sha256"] == cp._sha(cp._canon(body))
    assert (report_path.parent / "calendar_sources" / "capture.json").is_file()
    for s in report["sources"]:
        assert (report_path.parent / "calendar_sources" / "raw" / s["raw_file"]["name"]).is_file()
    assert report["sources"][0]["parse"]["ok"] is True
    assert report["sources"][1]["parse"]["ok"] is True
    assert report["sources"][2]["parse"]["ok"] is True

    # verify：带 trace（新读 trace 核对最新事务 + raw 文件）→ verified。
    res_trace = cp.verify_calendar_provenance(cal, report_path, trace_dir=trace)
    assert res_trace["verified"] is True, res_trace["failures"]
    assert res_trace["schema"] == cp.VERIFY_SCHEMA
    assert res_trace["failures"] == []
    assert res_trace["difference_count"] == 0
    assert res_trace["calendar_canonical_sha256"] == report["calendar_canonical_sha256"]
    assert res_trace["derived_canonical_sha256"] == report["derivation"]["derived_canonical_sha256"]
    assert len(res_trace["trace_bindings"]) == 3
    assert all(b["found"] and b["http_status"] == 200 for b in res_trace["trace_bindings"])
    assert all(s["raw_source"] == "trace" for s in res_trace["sources"])
    # verify：不给 trace，用报告旁归档 raw → 同样 verified（离线可复核）。
    res_off = cp.verify_calendar_provenance(cal, report_path)
    assert res_off["verified"] is True, res_off["failures"]
    assert all(s["raw_source"] == "archive" for s in res_off["sources"])
    # finalize_trace 之后即使只剩合并索引（p1a_transactions.json），trace 绑定仍可核对。
    p1a_trace.finalize_trace(trace)
    for p in trace.glob("transactions-*.jsonl"):
        p.unlink()
    res_idx = cp.verify_calendar_provenance(cal, report_path, trace_dir=trace)
    assert res_idx["verified"] is True, res_idx["failures"]
    assert len(res_idx["trace_bindings"]) == 3 and all(b["found"] for b in res_idx["trace_bindings"])
    # 空 trace 目录：绑定缺失必须 fail-closed。
    empty = tmp_path / "empty_trace"
    empty.mkdir()
    res_empty = cp.verify_calendar_provenance(cal, report_path, trace_dir=empty)
    assert res_empty["verified"] is False
    assert sum(1 for f in res_empty["failures"] if f.startswith("trace_binding_missing:")) == 3


# ---------------------------------------------------------------------------
# 3) 失败如实记录 / fail-closed
# ---------------------------------------------------------------------------

def test_v465_capture_records_http_failure_truthfully_and_fails_closed(tmp_path, monkeypatch, site):
    pages = default_pages()
    pages["/gov/content.htm"] = (503, {"Content-Type": "text/plain"}, "service unavailable".encode("utf-8"))
    srv, base = site(pages)
    cal = _make_calendar(tmp_path, base)
    trace = tmp_path / "trace"
    _install_trace(monkeypatch, trace)
    cap = cp.capture_calendar_sources(trace_dir=trace, calendar_path=cal, timeout=5)
    by_role = {s["role"]: s for s in cap["sources"]}
    bad = by_role["govcn_holiday_notice"]
    assert bad["fetch"]["ok"] is False
    assert bad["fetch"]["http_status"] == 503
    assert bad["fetch"]["error"]["type"] == "HTTPError"
    assert bad["fetch"]["wire_bytes"] == len(b"service unavailable")
    assert bad["fetch"]["raw_sha256"] == cp._sha(b"service unavailable")
    assert bad["raw_file"]["name"].endswith(".bin")
    assert (trace / "calendar_sources" / "raw" / bad["raw_file"]["name"]).read_bytes() == b"service unavailable"
    assert bad["fetch"]["trace"]["raw_response_sha256"] == bad["fetch"]["raw_sha256"]
    # 其它两个源成功，失败源不被伪造成 ok。
    assert by_role["sse_annual_closures"]["fetch"]["ok"] is True
    assert by_role["chinaclear_settlement_notice"]["fetch"]["ok"] is True

    report_path = tmp_path / "report" / REPORT_NAME
    rep = cp.build_calendar_provenance(calendar_path=cal, report_path=report_path, trace_dir=trace)
    assert rep["verification"]["verified"] is False
    assert "source_fetch_failed:govcn_holiday_notice" in rep["verification"]["failures"]
    # 2027 没有可用来源 → 无依据年份 + 日历差异。
    assert any(f.startswith("no_official_source_for_year:2027") for f in rep["verification"]["failures"])
    assert rep["comparison"]["match"] is False and rep["comparison"]["difference_count"] > 0
    # 失败尝试也没有被丢弃：trace 里 3 条事务，gov 是 503。
    txns = _txns(trace)
    assert len(txns) == 3
    gov_tx = [t for t in txns if t["endpoint"] == base + "/gov/content.htm"][0]
    assert gov_tx["http_status"] == 503
    res = cp.verify_calendar_provenance(cal, report_path, trace_dir=trace)
    assert res["verified"] is False
    assert "source_fetch_failed:govcn_holiday_notice" in res["failures"]


def test_v465_capture_network_error_recorded_not_fabricated(tmp_path, monkeypatch, site):
    _srv, base = site()
    cal = _make_calendar(tmp_path, base)
    obj = json.loads(cal.read_text(encoding="utf-8"))
    # 端口 1：连接被拒绝（真实 urllib 网络异常路径，非 HTTPError）。
    obj["markets"]["cn"]["source_urls"] = ["http://127.0.0.1:1/sse/closed/"]
    cal.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    trace = tmp_path / "trace"
    _install_trace(monkeypatch, trace)
    cap = cp.capture_calendar_sources(trace_dir=trace, calendar_path=cal, timeout=2)
    assert len(cap["sources"]) == 1
    f = cap["sources"][0]["fetch"]
    assert f["ok"] is False and f["http_status"] is None
    assert f["error"]["type"] in ("URLError", "ConnectionRefusedError", "ConnectionResetError", "TimeoutError", "OSError")
    assert f["wire_bytes"] == 0 and f["raw_sha256"] == cp._sha(b"")
    assert cap["sources"][0]["raw_file"] is None
    # trace 也记录了这次失败尝试（不是成功）。
    txns = _txns(trace)
    assert len(txns) == 1 and txns[0]["http_status"] is None and txns[0]["error_type"]


def test_v465_capture_retries_transient_failure_and_keeps_failed_attempts(tmp_path, monkeypatch, site):
    calls = {"n": 0}

    def flaky_gov(_path):
        calls["n"] += 1
        if calls["n"] <= 2:
            return 503, {"Content-Type": "text/plain"}, b"try later"
        return 200, {"Content-Type": "text/html"}, gov_html().encode("utf-8")

    pages = default_pages()
    pages["/gov/content.htm"] = (200, {}, flaky_gov)
    srv, base = site(pages)
    cal = _make_calendar(tmp_path, base)
    trace = tmp_path / "trace"
    _install_trace(monkeypatch, trace)
    cap = cp.capture_calendar_sources(
        trace_dir=trace, calendar_path=cal, timeout=5, retries=2, retry_delay=0.01)
    by_role = {s["role"]: s for s in cap["sources"]}
    gov = by_role["govcn_holiday_notice"]
    assert gov["fetch"]["ok"] is True and gov["fetch"]["http_status"] == 200
    assert [a["http_status"] for a in gov["attempts"]] == [503, 503, 200]
    assert srv.requests.count("/gov/content.htm") == 3
    gov_tx = [t for t in _txns(trace) if t["endpoint"] == base + "/gov/content.htm"]
    assert len(gov_tx) == 3
    assert sorted(t["http_status"] for t in gov_tx) == [200, 503, 503]
    # 最终成功的真实抓取才能生成 verified 报告；早先失败仍是 trace 中的真实回执。
    report_path = tmp_path / "report" / REPORT_NAME
    rep = cp.build_calendar_provenance(calendar_path=cal, report_path=report_path, trace_dir=trace)
    assert rep["verification"]["verified"] is True, rep["verification"]["failures"]


# ---------------------------------------------------------------------------
# 4) 篡改 / hash 变化 / 版本不符
# ---------------------------------------------------------------------------

def test_v465_verify_detects_calendar_session_tamper(tmp_path, monkeypatch, site):
    b = _baseline(tmp_path, monkeypatch, site)
    cal, report_path, trace = b["cal"], b["report_path"], b["trace"]
    assert cp.verify_calendar_provenance(cal, report_path, trace_dir=trace)["verified"] is True
    obj = json.loads(cal.read_text(encoding="utf-8"))
    target = [s for s in obj["markets"]["cn"]["sessions"] if s["date"] == "2026-12-18"][0]
    assert target["is_open"] is True
    target["is_open"] = False
    target["session_type"] = "closed"
    bad_cal = tmp_path / "bad_calendar.json"
    bad_cal.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    res = cp.verify_calendar_provenance(bad_cal, report_path, trace_dir=trace)
    assert res["verified"] is False
    assert "calendar_file_changed" in res["failures"]
    assert "calendar_sessions_changed" in res["failures"]
    assert any(f.startswith("calendar_differs_from_derivation") for f in res["failures"])
    assert res["difference_count"] == 1
    diff = [d for d in res["differences"] if d["date"] == "2026-12-18"][0]
    assert diff["type"] == "state_mismatch"
    assert diff["calendar_is_open"] is False and diff["derived_is_open"] is True
    # 去掉一天：缺日检测。
    obj2 = json.loads(cal.read_text(encoding="utf-8"))
    obj2["markets"]["cn"]["sessions"] = [s for s in obj2["markets"]["cn"]["sessions"] if s["date"] != "2026-12-18"]
    missing_cal = tmp_path / "missing_calendar.json"
    missing_cal.write_text(json.dumps(obj2, ensure_ascii=False), encoding="utf-8")
    res2 = cp.verify_calendar_provenance(missing_cal, report_path)
    assert res2["verified"] is False
    assert any(d["type"] == "missing_in_calendar" and d["date"] == "2026-12-18" for d in res2["differences"])


def test_v465_verify_detects_report_and_archive_tamper(tmp_path, monkeypatch, site):
    b = _baseline(tmp_path, monkeypatch, site)
    cal, report_path = b["cal"], b["report_path"]
    # (a) 改报告字段但不重算自哈希 → report_hash_mismatch（且不继续用当前规则解释）。
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["evidence"]["claim_note"] = "forged"
    forged = tmp_path / "forged_report.json"
    forged.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    res = cp.verify_calendar_provenance(cal, forged)
    assert res["verified"] is False and "report_hash_mismatch" in res["failures"]
    # (b) 篡改报告旁归档 raw 文件一个字节 → raw hash 与 pin 不符。
    raw_file = b["report"]["sources"][0]["raw_file"]["name"]
    arch = report_path.parent / "calendar_sources" / "raw" / raw_file
    orig = arch.read_bytes()
    arch.write_bytes(orig + b" ")
    res = cp.verify_calendar_provenance(cal, report_path)
    assert res["verified"] is False
    assert any(f.startswith("raw_hash_mismatch:") for f in res["failures"])
    arch.write_bytes(orig)
    assert cp.verify_calendar_provenance(cal, report_path)["verified"] is True
    # (c) 自洽伪造：改 report pin 的 raw_sha256（并重算自哈希）→ 归档 raw 与 pin 不符。
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["sources"][0]["fetch"]["raw_sha256"] = "0" * 64
    forged2 = tmp_path / "forged_report2.json"
    forged2.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    obj = _resha(forged2)
    assert obj["canonical_payload_sha256"]
    # 归档旁目录仍在原 report 目录；forged2 在 tmp_path 根，没有 calendar_sources → archive_missing。
    res = cp.verify_calendar_provenance(cal, forged2)
    assert res["verified"] is False
    # 放到原 report 目录，确保命中 archive 且 hash 不符。
    forged3 = report_path.parent / "forged_report3.json"
    forged3.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    res = cp.verify_calendar_provenance(cal, forged3)
    assert res["verified"] is False
    assert any(f.startswith("raw_hash_mismatch:") for f in res["failures"])
    # (d) 自洽伪造 derivation hash → report_derivation_mismatch / report_hash_chain_mismatch。
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["derivation"]["derived_canonical_sha256"] = "1" * 64
    forged4 = report_path.parent / "forged_report4.json"
    forged4.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    _resha(forged4)
    res = cp.verify_calendar_provenance(cal, forged4)
    assert res["verified"] is False
    assert "report_derivation_mismatch" in res["failures"]
    assert "report_hash_chain_mismatch" in res["failures"]


def test_v465_verify_detects_trace_hash_change_and_later_failure(tmp_path, monkeypatch, site):
    b = _baseline(tmp_path, monkeypatch, site)
    cal, report_path, trace1 = b["cal"], b["report_path"], b["trace"]
    # 新抓取：页面内容变了（追加一个注释也算变化）→ 新 trace 的 pin 与旧报告不同。
    srv2 = b["srv"]
    srv2.routes["/sse/closed/"] = (200, {"Content-Type": "text/html"},
                                   (sse_html() + "<!-- updated -->").encode("utf-8"))
    trace2 = tmp_path / "trace2"
    p1a_trace.uninstall()
    cap2 = cp.capture_calendar_sources(trace_dir=trace2, calendar_path=cal, timeout=5)
    assert any(s["fetch"]["ok"] for s in cap2["sources"])
    res = cp.verify_calendar_provenance(cal, report_path, trace_dir=trace2)
    assert res["verified"] is False
    assert "trace_hash_changed:sse_annual_closures" in res["failures"]
    # 旧 trace 仍然校验通过（报告 pin 的是旧页面）。
    assert cp.verify_calendar_provenance(cal, report_path, trace_dir=trace1)["verified"] is True
    # 在旧 trace 里追加同一 URL 的更晚失败尝试 → 最新事务失败，fail-closed。
    sse_url = cap2["sources"][0]["url"]
    fake = {
        "txn_id": "later-failed-attempt", "endpoint": sse_url, "url_path": "/sse/closed/",
        "http_status": None, "business_status": "network_error", "error_type": "URLError",
        "started_at": "2099-01-01T00:00:00+00:00", "ts_utc": "2099-01-01T00:00:00+00:00",
        "raw_response_sha256": cp._sha(b""), "raw_response_bytes": 0, "raw_path": "",
        "attempt_index": 2, "raw_redacted": False,
    }
    (trace1 / "transactions-999999.jsonl").write_text(json.dumps(fake) + "\n", encoding="utf-8")
    res2 = cp.verify_calendar_provenance(cal, report_path, trace_dir=trace1)
    assert res2["verified"] is False
    assert any(f.startswith("trace_latest_fetch_failed:sse_annual_closures") for f in res2["failures"])


def test_v465_version_and_missing_report_guards(tmp_path, monkeypatch, site):
    # 没有报告：fail-closed。
    cal = _make_calendar(tmp_path, "http://127.0.0.1:9")
    res = cp.verify_calendar_provenance(cal, tmp_path / "nope.json")
    assert res["verified"] is False and "report_missing" in res["failures"]
    b = _baseline(tmp_path, monkeypatch, site)
    report_path = b["report_path"]
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["rule_version"] = "iia-cn-calendar-derivation/999"
    forged = report_path.parent / "rule_mismatch.json"
    forged.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    _resha(forged)
    res = cp.verify_calendar_provenance(b["cal"], forged)
    assert res["verified"] is False
    assert "rule_version_mismatch" in res["failures"]
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["parser_version"] = "iia-calendar-html-parser/999"
    forged2 = report_path.parent / "parser_mismatch.json"
    forged2.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    _resha(forged2)
    res = cp.verify_calendar_provenance(b["cal"], forged2)
    assert res["verified"] is False and "parser_version_mismatch" in res["failures"]


# ---------------------------------------------------------------------------
# 5) 解析失败 / 规则冲突 / 调休规则 / gzip
# ---------------------------------------------------------------------------

def test_v465_parse_failure_fails_closed(tmp_path, monkeypatch, site):
    pages = default_pages()
    pages["/gov/content.htm"] = (200, {"Content-Type": "text/html"}, b"<html><body><h1>no holiday notice here</h1></body></html>")
    _srv, base = site(pages)
    cal = _make_calendar(tmp_path, base)
    trace = tmp_path / "trace"
    _install_trace(monkeypatch, trace)
    cp.capture_calendar_sources(trace_dir=trace, calendar_path=cal, timeout=5)
    report_path = tmp_path / "report" / REPORT_NAME
    rep = cp.build_calendar_provenance(calendar_path=cal, report_path=report_path, trace_dir=trace)
    assert rep["verification"]["verified"] is False
    assert any(f.startswith("parse_failed:govcn_holiday_notice") for f in rep["verification"]["failures"])
    assert rep["sources"][2]["parse"]["ok"] is False
    assert rep["evidence"]["state_council_rule_derived_years"] == []
    res = cp.verify_calendar_provenance(cal, report_path, trace_dir=trace)
    assert res["verified"] is False


def test_v465_govcn_day_count_mismatch_and_weekday_mismatch_fail_closed(tmp_path, monkeypatch, site):
    # 共N天与日期范围不一致 → 解析失败（不静默接受）。
    pages = default_pages()
    pages["/gov/content.htm"] = (200, {"Content-Type": "text/html"},
                                 gov_html().replace("共3天。", "共4天。", 1).encode("utf-8"))
    _srv, base = site(pages)
    cal = _make_calendar(tmp_path, base)
    trace = tmp_path / "trace_count"
    p1a_trace.uninstall()
    cp.capture_calendar_sources(trace_dir=trace, calendar_path=cal, timeout=5)
    rep = cp.build_calendar_provenance(calendar_path=cal, report_path=tmp_path / "r1" / REPORT_NAME, trace_dir=trace)
    assert rep["verification"]["verified"] is False
    assert any("stated 共4天 but parsed 3 dates" in f for f in rep["verification"]["failures"])
    # 星期与日期不一致 → 解析失败。
    pages2 = default_pages()
    pages2["/gov/content.htm"] = (200, {"Content-Type": "text/html"},
                                  gov_html().replace("1月1日（周五）", "1月1日（周四）", 1).encode("utf-8"))
    _srv2, base2 = site(pages2)
    (tmp_path / "wd").mkdir(exist_ok=True)
    cal2 = _make_calendar(tmp_path / "wd", base2)
    trace2 = tmp_path / "trace_wd"
    p1a_trace.uninstall()
    cp.capture_calendar_sources(trace_dir=trace2, calendar_path=cal2, timeout=5)
    rep2 = cp.build_calendar_provenance(calendar_path=cal2, report_path=tmp_path / "r2" / REPORT_NAME, trace_dir=trace2)
    assert rep2["verification"]["verified"] is False
    assert any("weekday mismatch" in f for f in rep2["verification"]["failures"])


def test_v465_partial_szse_notice_conflict_detected(tmp_path, monkeypatch, site):
    pages = default_pages()
    # 把深交所通知的休市区间改成 9/25-9/29（把 9/28、9/29 也关掉，和交易所年度安排冲突）。
    raw_szse = szse_html()
    old_end = "<span>9</span><span>月</span><span>27</span>日（星期<span>日</span>）"
    new_end = "<span>9</span><span>月</span><span>29</span>日（星期<span>二</span>）"
    assert old_end in raw_szse
    pages["/szse/notice.html"] = (200, {"Content-Type": "text/html"},
                                  raw_szse.replace(old_end, new_end).encode("utf-8"))
    _srv, base = site(pages)
    cal = _make_calendar(tmp_path, base, source_names=["sse", "szse", "gov"])
    trace = tmp_path / "trace"
    _install_trace(monkeypatch, trace)
    cp.capture_calendar_sources(trace_dir=trace, calendar_path=cal, timeout=5)
    rep = cp.build_calendar_provenance(calendar_path=cal, report_path=tmp_path / "report" / REPORT_NAME, trace_dir=trace)
    assert rep["verification"]["verified"] is False
    fails = rep["verification"]["failures"]
    assert "partial_notice_conflict:szse_closure_notice:2026-09-28" in fails
    assert "partial_notice_conflict:szse_closure_notice:2026-09-29" in fails
    cc = rep["derivation"]["years"]["2026"]["cross_checks"][0]
    assert cc["ok"] is False and cc["mismatches"] == ["2026-09-28", "2026-09-29"]


def test_v465_gzip_wire_bytes_preserved_and_verified_without_preinstalled_trace(tmp_path, site):
    pages = default_pages()
    gz = gzip.compress(gov_html().encode("utf-8"))
    pages["/gov/content.htm"] = (200, {"Content-Type": "text/html", "Content-Encoding": "gzip"}, gz)
    _srv, base = site(pages)
    cal = _make_calendar(tmp_path, base)
    trace = tmp_path / "trace_gzip"
    # 不预先安装 p1a_trace：capture_calendar_sources(trace_dir=...) 自己配置并恢复。
    assert p1a_trace.install_from_env() is False
    cap = cp.capture_calendar_sources(trace_dir=trace, calendar_path=cal, timeout=5)
    assert p1a_trace.install_from_env() is False  # 退出后恢复（env 为空 → 不安装）
    gov = [s for s in cap["sources"] if s["role"] == "govcn_holiday_notice"][0]
    f = gov["fetch"]
    assert f["ok"] is True
    assert f["raw_sha256"] == cp._sha(gz) and f["wire_bytes"] == len(gz)
    assert f["decoded_sha256"] == cp._sha(gov_html().encode("utf-8"))
    assert f["decoded_sha256"] != f["raw_sha256"]
    stored = (trace / "calendar_sources" / "raw" / gov["raw_file"]["name"]).read_bytes()
    assert stored == gz and stored[:2] == b"\x1f\x8b"
    assert f["trace"]["raw_response_sha256"] == cp._sha(gz)
    tx = [t for t in _txns(trace) if t["endpoint"] == base + "/gov/content.htm"][0]
    assert tx["raw_response_sha256"] == cp._sha(gz)
    assert tx["raw_decoded_sha256"] == cp._sha(gov_html().encode("utf-8"))
    rep = cp.build_calendar_provenance(calendar_path=cal, report_path=tmp_path / "report" / REPORT_NAME, trace_dir=trace)
    assert rep["verification"]["verified"] is True, rep["verification"]["failures"]
    assert cp.verify_calendar_provenance(cal, tmp_path / "report" / REPORT_NAME)["verified"] is True
    assert cp.verify_calendar_provenance(cal, tmp_path / "report" / REPORT_NAME, trace_dir=trace)["verified"] is True


def test_v465_capture_archive_dir_only_and_unknown_source_kind(tmp_path, monkeypatch, site):
    srv, base = site()
    cal = _make_calendar(tmp_path, base)
    arc = tmp_path / "arc"
    # 不传 trace_dir，只传 archive_dir：仍真实抓取 + 归档；无 trace 绑定时 build/verify 离线可用。
    cap = cp.capture_calendar_sources(calendar_path=cal, timeout=5, archive_dir=arc)
    assert all(s["fetch"]["ok"] for s in cap["sources"])
    assert cap["trace_dir"] is None
    assert all("trace" not in s["fetch"] for s in cap["sources"])
    rep = cp.build_calendar_provenance(calendar_path=cal, report_path=tmp_path / "report" / REPORT_NAME, archive_dir=arc)
    assert rep["verification"]["verified"] is True, rep["verification"]["failures"]
    assert cp.verify_calendar_provenance(cal, tmp_path / "report" / REPORT_NAME)["verified"] is True
    # 未知来源 URL → unsupported；不能凭空当官方源 → 对应年份无依据，fail-closed。
    obj = json.loads(cal.read_text(encoding="utf-8"))
    obj["markets"]["cn"]["source_urls"] = [base + "/unknown.html"]
    unknown_cal = tmp_path / "unknown_cal.json"
    unknown_cal.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    srv.routes["/unknown.html"] = (200, {"Content-Type": "text/html"}, b"<html><body>hello</body></html>")
    cap2 = cp.capture_calendar_sources(calendar_path=unknown_cal, timeout=5, archive_dir=tmp_path / "arc2")
    assert cap2["sources"][0]["kind"] == "unsupported"
    rep2 = cp.build_calendar_provenance(calendar_path=unknown_cal, report_path=tmp_path / "report2" / REPORT_NAME, archive_dir=tmp_path / "arc2")
    assert rep2["verification"]["verified"] is False
    assert any(f.startswith("parse_failed:unsupported_source") for f in rep2["verification"]["failures"])


# ---------------------------------------------------------------------------
# 6) 既有 official_calendar API 兼容 / 真实网络（默认 skip）
# ---------------------------------------------------------------------------

def test_v465_official_calendar_api_unchanged():
    assert official_calendar.load("cn") is not None
    prov = official_calendar.provenance("cn")
    assert prov["complete_open_dates"] is True
    assert len(prov["source_urls"]) == 4
    assert prov["coverage_start"] == "2026-01-01" and prov["coverage_end"] == "2027-12-31"
    cal = official_calendar.load("cn")
    assert len(cal.open_dates) == 485
    assert official_calendar.status("cn", __import__("datetime").date(2026, 12, 18)) == "open"


@pytest.mark.skipif(
    not (__import__("os").environ.get("IIA_CALENDAR_LIVE") or "").strip(),
    reason="真实官方页面抓取仅在 IIA_CALENDAR_LIVE=1 时运行（CI 默认离线）",
)
def test_v465_live_official_sources_capture_build_verify(tmp_path):
    trace = tmp_path / "live_trace"
    cap = cp.capture_calendar_sources(trace_dir=trace, timeout=30)
    ok = [s for s in cap["sources"] if s["fetch"]["ok"]]
    assert len(ok) == len(cap["sources"]), [(s["url"], s["fetch"].get("error")) for s in cap["sources"]]
    for s in cap["sources"]:
        assert s["fetch"]["http_status"] == 200
        assert s["fetch"]["raw_sha256"] == s["fetch"]["trace"]["raw_response_sha256"]
    report_path = tmp_path / "live_report" / REPORT_NAME
    rep = cp.build_calendar_provenance(calendar_path=CAL_SRC, report_path=report_path, trace_dir=trace)
    assert rep["verification"]["verified"] is True, rep["verification"]["failures"]
    assert rep["comparison"]["match"] is True and rep["comparison"]["difference_count"] == 0
    assert rep["evidence"]["exchange_annual_notice_years"] == [2026]
    assert rep["evidence"]["state_council_rule_derived_years"] == [2027]
    assert cp.verify_calendar_provenance(CAL_SRC, report_path, trace_dir=trace)["verified"] is True
    assert cp.verify_calendar_provenance(CAL_SRC, report_path)["verified"] is True
