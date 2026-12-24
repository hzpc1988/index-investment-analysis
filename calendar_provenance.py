# -*- coding: utf-8 -*-
"""v465 P1a-calendar：官方交易日历的原始来源回执 + 确定性重建/校验。

背景：v450 起 `market_calendar.json` 是本地静态派生文件（沪深 2026-2027 逐日
sessions），p1a_raw_receipts 只能给它一个 `static_file` receipt，无法回答
“这份日历到底来自哪一版官方页面、该页面当前是否仍是同一内容”。

本模块做三件事（只依赖标准库 + 既有 p1a_trace 记录器）：

1. ``capture_calendar_sources``：用 ``urllib.request.urlopen`` 真实抓取
   ``market_calendar.json["markets"][area]["source_urls"]`` 的每一页；保存 HTTP
   状态 / 最终 URL / Content-Type / Content-Encoding / wire bytes 长度与
   SHA-256 / 原始 wire bytes 归档 / 可提取文本 / 错误；当进程里装有
   ``p1a_trace`` 记录器（或显式传 ``trace_dir``）时，把每个源绑定到落盘的
   trace 事务（txn_id、raw_path、raw_response_sha256）。失败如实记录，不伪造。
2. ``build_calendar_provenance``：从归档的原始 bytes 确定性解析
   - 上交所“年度休市安排”页（2026 全年休市安排，逐节日区间/周末休市/开市日）；
   - 深交所休市通知（当前 URL 只覆盖 2026 年中秋节、国庆节，作为交叉核对）；
   - 中国政府网国务院办公厅节假日安排通知（当前 URL 为 2027 年，作为 2027 年
     休市日期的推导依据）；
   再按显式规则（``DERIVATION_SPEC``，规则版本 ``RULE_VERSION``）推出
   2026-01-01..2027-12-31 全部 730 天的 is_open/session_type，与
   ``market_calendar.json`` 逐日比对，输出 ``calendar_provenance_report``：
   源 URL/抓取状态/raw hash、解析结果与原文摘录、规则版本、生成日历 canonical
   hash、与 market_calendar 的差异、证据边界（哪些年有交易所年度公告、哪些年
   只能用国务院节假日通知 + 显式规则推导）。
3. ``verify_calendar_provenance``：不联网的 fail-closed 复核。校验报告自哈希、
   规则/解析器版本、calendar 文件与 sessions canonical hash、每个源 raw hash 与
   报告 pin 一致（给了 ``trace_dir`` 时必须找到该 URL 的最新 trace 事务且其
   wire hash == pin、raw 文件存在且哈希一致；否则用报告旁的归档 raw 文件）、
   重新解析/重新推导并与报告及当前 ``market_calendar.json`` 比对。抓取失败、
   hash 变化、解析失败、差异、归档缺失、报告被改都返回 verified=False。

证据边界（如实披露，不冒充）：
* 抓取时上交所年度休市安排页只列 2026 年；2027 年在源清单里没有交易所年度休市
  公告。2027 开市日由国务院办公厅 2027 年节假日安排通知 + 显式交换规则
  （周末休市；节假日“放假”区间休市；周末调休“上班”日仍休市）推导，不能称为
  “交易所 2027 年休市公告已逐条核验”。报告中 ``evidence`` 与 warnings 会明确
  标出；``exchange_annual_notice_covers_claimed_years`` 为 False。
* 深交所当前 URL 只是 2026 年中秋节、国庆节通知（部分节日），只用于交叉核对
  其休市/开市日期，不作为全年推导依据。2027 年没有深交所公告。
* 页面是静态 HTML，直接解析；若站点改版/动态渲染则解析失败 → fail-closed。
* 本模块不替代 p1a_raw_receipts 的 ledger；它只产出一个可独立复核的
  ``calendar_provenance_report.json`` + 官方页面 raw 归档，供 lead 接入 ledger/
  audit。

接入建议（由 lead 决定是否实施；本模块不改 p1a_raw_receipts.py）：
* atlas 在 ``p1a_trace.finalize_trace`` 之后、``p1a_raw_receipts.build`` 之前：
  ``capture_calendar_sources(trace_dir=...)`` → ``build_calendar_provenance``
  写到 ``<out>/calendar_provenance_report.json``（同时镜像 calendar_sources/ 归档）。
* p1a_raw_receipts.build：把这 3 个源各自的 trace 成功事务登记为 calendar 源回执
  （domain 如 ``official_calendar_source``，保留 endpoint/http_status/raw hash/
  raw path/attempt），再登记一个派生回执绑定 report 文件 sha256、
  ``calendar_file_sha256``、``calendar_canonical_sha256`` 与 3 个源 receipt_id；
  ``p1a_complete`` 从“静态文件 hash”升级为“provenance verified”。
* report_audit：审核子进程对 out 里的 report 调 ``verify_calendar_provenance``
  （离线用 report 旁 calendar_sources/ 归档即可），失败或 evidence 边界字段
  缺失即 audit fail；报告/归档随 out 快照一起入 manifest。
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import gzip
import hashlib
import html
import json
import os
import pathlib
import re
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from typing import Any, Iterable, Iterator, Mapping

SCHEMA = "iia-calendar-provenance-report/1"
CAPTURE_SCHEMA = "iia-calendar-source-capture/1"
VERIFY_SCHEMA = "iia-calendar-provenance-verification/1"
RULE_VERSION = "iia-cn-calendar-derivation/2"
PARSER_VERSION = "iia-calendar-html-parser/2"
REPORT_FILENAME = "calendar_provenance_report.json"
ARCHIVE_DIRNAME = "calendar_sources"
RAW_DIRNAME = "raw"
TEXT_DIRNAME = "text"
CAPTURE_FILENAME = "capture.json"
DEFAULT_TIMEOUT = 20.0
MAX_DIFFERENCES = 200
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

#: 显式、可审计的推导规则（版本随规则变更递增；报告内嵌一份，便于离线审计）。
DERIVATION_SPEC: dict[str, Any] = {
    "version": RULE_VERSION,
    "rules": {
        "weekend_closed": {
            "id": "weekend_closed",
            "text": "周六、周日一律休市；国务院通知里的周末“上班”（调休）不改变交易所周末休市。",
        },
        "exchange_notice": {
            "id": "exchange_closure_notice_full_year",
            "text": "若抓到的交易所年度休市安排覆盖某年（上交所“年度休市安排”页），该年休市日 = 周末 ∪ 公告所列休市日期（含“另外…为周末休市”的日期）；其余工作日开市；公告“起照常开市”的日期必须开市。",
        },
        "state_council_fallback": {
            "id": "state_council_holiday_schedule_plus_weekend",
            "text": "若某年没有交易所年度休市公告，则用国务院办公厅该年部分节假日安排通知：休市日 = 周末 ∪ 通知所列“放假”日期范围（含调休放假日）；其余工作日开市；周末调休“上班”日仍按周末休市。该年属于规则推导，不能称为交易所休市公告逐条核验。",
        },
        "partial_exchange_notice": {
            "id": "partial_exchange_notice_crosscheck_only",
            "text": "只覆盖个别节日的交易所公告（如深交所 2026 年中秋节、国庆节通知）只作交叉核对，不作为全年推导来源；其公告休市日期必须休市、“起照常开市”日期必须开市、“另外…为周末休市”日期必须休市。",
        },
        "chinaclear_notice": {
            "id": "chinaclear_settlement_notice_holiday_closures_crosscheck_only",
            "text": "中国结算“部分节假日休市期间证券资金清算交收安排的通知”列出节假日休市区间（含双休日，含配套清算交收日说明），但不是全年逐日交易日历，只作为官方原文交叉核对：其列明的节假日休市区间内的工作日必须休市，且与上交所年度休市安排的工作日休市集合核对一致；不能单独充当全年逐日交易日序列。来源优先级：官方交易所/证监会/中国结算原文 ＞ 东方财富/同花顺核对。",
        },
        "open_definition": {
            "id": "open_iff_weekday_and_not_closed",
            "text": "is_open = 该日是工作日 且 不在该年休市集合；session_type = 开市取 full，休市取 closed。",
        },
    },
}


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canon(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _atomic_write(path: pathlib.Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    try:
        tmp.write_bytes(data)
        if path.exists():
            try:
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _write_json(path: pathlib.Path, obj: Any) -> None:
    _atomic_write(path, json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True).encode("utf-8") + b"\n")


def _add_unique(items: list[str], message: str) -> None:
    if message not in items:
        items.append(message)


def _base_dir() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parent


def _default_calendar_path() -> pathlib.Path:
    try:
        import official_calendar
        return pathlib.Path(official_calendar.calendar_path())
    except Exception:  # noqa: BLE001 - 独立使用时退回同目录默认文件名
        return _base_dir() / "market_calendar.json"


def _resolve_calendar_path(calendar_path: Any) -> pathlib.Path:
    if calendar_path is None:
        return _default_calendar_path()
    return pathlib.Path(calendar_path).expanduser().resolve()


def _calendar_label(path: pathlib.Path) -> str:
    try:
        return path.resolve().relative_to(_base_dir()).as_posix()
    except Exception:  # noqa: BLE001
        return str(path)


def _date_iter(start: dt.date, end: dt.date) -> Iterator[dt.date]:
    d = start
    while d <= end:
        yield d
        d += dt.timedelta(days=1)


def _strip_ws(text: str) -> str:
    return re.sub(r"\s+", "", text)


# ---------------------------------------------------------------------------
# HTML → 文本（保留块级换行；去掉 script/style；实体反转义）
# ---------------------------------------------------------------------------

_BLOCK_TAGS = frozenset({
    "p", "div", "br", "tr", "li", "ul", "ol", "table", "h1", "h2", "h3", "h4",
    "h5", "h6", "section", "article", "header", "footer", "td", "th", "dd", "dt", "dl",
})


def html_to_text(raw_html: str) -> str:
    """确定性 HTML→文本：块级标签成行，行内标签直接拼接（如 <span>202</span>6）。"""
    s = re.sub(r"(?s)<!--.*?-->", " ", raw_html)
    s = re.sub(r"(?is)<(script|style|noscript)\b[^>]*>.*?</\1\s*>", "\n", s)

    def _repl(m: re.Match[str]) -> str:
        tag = m.group(1).lower()
        return "\n" if tag in _BLOCK_TAGS else ""

    s = re.sub(r"(?i)</?([a-zA-Z][\w:.-]*)\b[^>]*>", _repl, s)
    s = html.unescape(s)
    out: list[str] = []
    for line in s.splitlines():
        line = line.replace("\xa0", " ").replace("\u3000", " ")
        line = re.sub(r"[ \t\r\f\v]+", " ", line).strip()
        if line:
            out.append(line)
    return "\n".join(out)


# ---------------------------------------------------------------------------
# 原始 wire bytes → 文本
# ---------------------------------------------------------------------------

_META_CHARSET_RE = re.compile(rb"charset\s*=\s*[\"']?\s*([A-Za-z0-9._-]+)", re.I)


def _charset_from_content_type(content_type: str) -> str:
    m = re.search(r"charset\s*=\s*[\"']?\s*([A-Za-z0-9._-]+)", content_type or "", re.I)
    return m.group(1).strip().lower() if m else ""


def _decode_transfer(raw: bytes, content_encoding: str) -> tuple[bytes | None, str | None]:
    enc = (content_encoding or "").strip().lower()
    if enc in ("", "identity"):
        return raw, None
    if enc == "gzip":
        try:
            return gzip.decompress(raw), None
        except Exception as exc:  # noqa: BLE001
            return None, f"content_encoding_decode_failed:gzip:{type(exc).__name__}"
    if enc == "deflate":
        for fn in (zlib.decompress, lambda b: zlib.decompress(b, -zlib.MAX_WBITS)):
            try:
                return fn(raw), None
            except Exception:  # noqa: BLE001
                continue
        return None, "content_encoding_decode_failed:deflate"
    return None, f"unsupported_content_encoding:{enc}"


def _wire_to_text(raw: bytes, content_encoding: str, content_type: str) -> tuple[str | None, str | None]:
    """返回 (html_to_text 后的文本, error)。error 非空时文本不可用（fail-closed）。"""
    data, err = _decode_transfer(raw, content_encoding)
    if err or data is None:
        return None, err or "content_encoding_decode_failed"
    charset = _charset_from_content_type(content_type)
    if not charset:
        m = _META_CHARSET_RE.search(data[:8192])
        if m:
            try:
                charset = m.group(1).decode("ascii").strip().lower()
            except Exception:  # noqa: BLE001
                charset = ""
    candidates = [charset] if charset else []
    for alt in ("utf-8", "gb18030"):
        if alt not in candidates:
            candidates.append(alt)
    text = None
    for enc in candidates:
        try:
            text = data.decode(enc)
            break
        except (UnicodeDecodeError, LookupError):
            continue
    if text is None:
        return None, "text_decode_failed"
    return html_to_text(text), None


# ---------------------------------------------------------------------------
# 来源分类 / 抓取
# ---------------------------------------------------------------------------

def _kind_from_url(url: str) -> str:
    try:
        parts = urllib.parse.urlsplit(str(url))
    except Exception:  # noqa: BLE001
        return "unsupported"
    host = (parts.hostname or "").lower()
    path = (parts.path or "").lower()
    # 官方域名优先；离线镜像/mock 用同形状路径（/sse/、/szse/、/chinaclear/、/gov/）时按路径归类。
    if host.endswith("sse.com.cn") or "/sse/" in path or "dealinstruc/closed" in path:
        return "sse_annual_schedule"
    if host.endswith("chinaclear.cn") or "/chinaclear/" in path:
        return "chinaclear_settlement_notice"
    if host.endswith("szse.cn") or "/szse/" in path:
        return "szse_closure_notice"
    # 证监会官网域名同样以 gov.cn 结尾，必须在国务院通知判断之前识别；本地离线
    # mock 用 /csrc/ 路径形状。证监会年度放假和休市安排通知是独立官方来源，
    # 不得归入国务院节假日通知或冒充深交所回执。
    if host.endswith("csrc.gov.cn") or "/csrc/" in path:
        return "csrc_holiday_notice"
    if host.endswith("gov.cn") or "/gov/" in path or "zhengce" in path:
        return "state_council_holiday_notice"
    return "unsupported"


_ROLE_BY_KIND = {
    "sse_annual_schedule": "sse_annual_closures",
    "chinaclear_settlement_notice": "chinaclear_settlement_notice",
    "szse_closure_notice": "szse_closure_notice",
    "csrc_holiday_notice": "csrc_holiday_notice",
    "state_council_holiday_notice": "govcn_holiday_notice",
    "unsupported": "unsupported_source",
}

_EXCHANGE_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Accept-Encoding": "identity",
    "Connection": "close",
    "Cache-Control": "no-cache",
}


def _header_subset(headers: Any) -> dict[str, str]:
    names = ("content-type", "content-encoding", "content-length", "etag", "last-modified", "date", "server")
    out: dict[str, str] = {}
    if headers is None:
        return out
    for name in names:
        try:
            val = headers.get(name)
        except Exception:  # noqa: BLE001
            val = None
        if val:
            out[name] = str(val)[:300]
    return out


def _fetch_calendar_url(url: str, *, timeout: float, user_agent: str) -> tuple[dict[str, Any], bytes, str | None, str | None]:
    """抓取单个源。永远不抛异常；返回 (fetch_meta, wire_bytes, extracted_text, text_error)。"""
    started_at = _utc_now()
    t0 = time.monotonic()
    fetch: dict[str, Any] = {
        "ok": False, "http_status": None, "final_url": url,
        "content_type": "", "content_encoding": "", "http_headers": {},
        "wire_bytes": 0, "raw_sha256": _sha(b""), "decoded_bytes": None, "decoded_sha256": None,
        "text_chars": None, "text_sha256": None, "text_error": None,
        "fetched_at": started_at, "elapsed_ms": 0.0, "error": None,
    }
    raw = b""
    err: dict[str, str] | None = None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": user_agent, **_EXCHANGE_HEADERS}, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None)
            if status is None:
                try:
                    status = resp.getcode()
                except Exception:  # noqa: BLE001
                    status = None
            fetch["http_status"] = int(status) if status is not None else None
            try:
                fetch["final_url"] = str(resp.geturl())
            except Exception:  # noqa: BLE001
                pass
            hdrs = getattr(resp, "headers", None)
            if hdrs is None:
                try:
                    hdrs = resp.info()
                except Exception:  # noqa: BLE001
                    hdrs = None
            fetch["http_headers"] = _header_subset(hdrs)
            fetch["content_type"] = fetch["http_headers"].get("content-type", "")
            fetch["content_encoding"] = fetch["http_headers"].get("content-encoding", "")
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        fetch["http_status"] = int(getattr(exc, "code", 0) or 0) or None
        try:
            fetch["final_url"] = str(exc.geturl() or url)
        except Exception:  # noqa: BLE001
            pass
        fetch["http_headers"] = _header_subset(getattr(exc, "headers", None) or getattr(exc, "hdrs", None))
        fetch["content_type"] = fetch["http_headers"].get("content-type", "")
        fetch["content_encoding"] = fetch["http_headers"].get("content-encoding", "")
        try:
            body = exc.read()
            raw = body if isinstance(body, (bytes, bytearray)) else b""
            raw = bytes(raw)
        except Exception:  # noqa: BLE001
            raw = b""
        err = {"type": "HTTPError", "message": f"HTTP {fetch['http_status']}: {getattr(exc, 'reason', '')}"[:400]}
    except Exception as exc:  # noqa: BLE001 - 网络/超时/TLS/读中断：如实记录
        err = {"type": type(exc).__name__, "message": str(exc)[:400]}
    elapsed = round((time.monotonic() - t0) * 1000.0, 3)
    raw = bytes(raw) if isinstance(raw, (bytes, bytearray)) else b""
    fetch["elapsed_ms"] = elapsed
    fetch["wire_bytes"] = len(raw)
    fetch["raw_sha256"] = _sha(raw)
    decoded, dec_err = _decode_transfer(raw, fetch["content_encoding"])
    text: str | None = None
    text_err: str | None = None
    if decoded is not None:
        fetch["decoded_bytes"] = len(decoded)
        fetch["decoded_sha256"] = _sha(decoded)
        text, text_err = _wire_to_text(raw, fetch["content_encoding"], fetch["content_type"])
    else:
        text_err = dec_err
    if text is not None:
        fetch["text_chars"] = len(text)
        fetch["text_sha256"] = _sha(text.encode("utf-8"))
    else:
        fetch["text_error"] = text_err or "text_unavailable"
    fetch["ok"] = bool(
        err is None and isinstance(fetch["http_status"], int)
        and 200 <= fetch["http_status"] < 300 and len(raw) > 0
    )
    fetch["error"] = err
    return fetch, raw, text, text_err


_RETRYABLE_HTTP_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})


def _retryable_calendar_fetch(fetch: Mapping[str, Any]) -> bool:
    """仅临时性失败可重试：网络/超时（无 HTTP 状态）或 408/425/429/5xx。

    4xx 等确定性拒绝不重试；每次重试都是真实 HTTP 请求，原失败尝试仍由 trace 保留。
    """
    if fetch.get("ok") is True:
        return False
    status = fetch.get("http_status")
    if status is None:
        return True
    return isinstance(status, int) and status in _RETRYABLE_HTTP_STATUS


def _trace_txn_files(trace_dir: Any) -> list[pathlib.Path]:
    try:
        return sorted(p for p in pathlib.Path(trace_dir).glob("transactions-*.jsonl") if p.is_file())
    except OSError:
        return []


def _read_trace_transactions(trace_dir: Any, *, include_index: bool = True) -> list[dict[str, Any]]:
    txs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in _trace_txn_files(trace_dir):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            if isinstance(obj, dict):
                txs.append(obj)
                tid = str(obj.get("txn_id") or "")
                if tid:
                    seen.add(tid)
    if include_index:
        # finalize_trace 之后仍保留 jsonl；若只剩合并索引（p1a_transactions.json）也认。
        idx_path = pathlib.Path(trace_dir) / "p1a_transactions.json"
        if idx_path.is_file():
            try:
                idx = json.loads(idx_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                idx = {}
            rows = idx.get("transactions") if isinstance(idx, dict) else None
            if isinstance(rows, list):
                for obj in rows:
                    if not isinstance(obj, dict):
                        continue
                    tid = str(obj.get("txn_id") or "")
                    if tid and tid in seen:
                        continue
                    txs.append(obj)
                    if tid:
                        seen.add(tid)
    return txs


def _norm_url(url: Any) -> str:
    return str(url or "").strip().rstrip("/")


def _txn_sort_key(tx: Mapping[str, Any]) -> tuple[str, str]:
    return (str(tx.get("started_at") or tx.get("ts_utc") or ""), str(tx.get("txn_id") or ""))


def _txns_for_url(txs: Iterable[dict[str, Any]], url: str) -> list[dict[str, Any]]:
    target = _norm_url(url)
    found = [t for t in txs if _norm_url(t.get("endpoint")) == target]
    found.sort(key=_txn_sort_key)
    return found


def _txn_ok(tx: Mapping[str, Any]) -> bool:
    status = tx.get("http_status")
    return bool(isinstance(status, int) and 200 <= status < 300 and not tx.get("error_type"))


def _trace_summary(tx: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "txn_id": tx.get("txn_id"),
        "http_status": tx.get("http_status"),
        "business_status": tx.get("business_status"),
        "error_type": tx.get("error_type") or "",
        "raw_response_sha256": tx.get("raw_response_sha256"),
        "raw_response_bytes": tx.get("raw_response_bytes"),
        "raw_path": tx.get("raw_path"),
        "raw_redacted": bool(tx.get("raw_redacted")),
        "started_at": tx.get("started_at") or tx.get("ts_utc"),
        "attempt_index": tx.get("attempt_index"),
    }


@contextlib.contextmanager
def _trace_context(trace_dir: Any) -> Iterator[str | None]:
    """显式 trace_dir 时临时把 p1a_trace 配置到该目录执行抓取，结束后恢复原状态。

    trace_dir=None 时不动环境：若调用方已通过 IIA_P1A_TRACE_DIR 安装了记录器，
    urllib 请求仍会被自动记录。
    """
    if trace_dir is None:
        yield os.environ.get("IIA_P1A_TRACE_DIR", "").strip() or None
        return
    try:
        import p1a_trace
    except Exception:  # noqa: BLE001 - 无记录器时仍可抓取，只是没有 trace 绑定
        yield None
        return
    old = os.environ.get(p1a_trace.TRACE_ENV)
    path = str(pathlib.Path(trace_dir).expanduser().resolve())
    os.environ[p1a_trace.TRACE_ENV] = path
    try:
        try:
            p1a_trace.install_from_env()
        except Exception:  # noqa: BLE001
            pass
        yield path
    finally:
        if old is None:
            os.environ.pop(p1a_trace.TRACE_ENV, None)
        else:
            os.environ[p1a_trace.TRACE_ENV] = old
        try:
            p1a_trace.install_from_env()
        except Exception:  # noqa: BLE001
            pass


def capture_calendar_sources(
    trace_dir: Any = None,
    timeout: float = DEFAULT_TIMEOUT,
    calendar_path: Any = None,
    *,
    area: str = "cn",
    archive_dir: Any = None,
    source_urls: Iterable[str] | None = None,
    user_agent: str | None = None,
    retries: int = 0,
    retry_delay: float = 1.0,
    reuse_scope: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """真实抓取 calendar 的官方 source_urls，落盘原始 wire bytes + 文本 + 抓取元数据。

    * ``trace_dir``：若给出，临时把 p1a_trace 记录器配置到该目录（请求由 urllib
      发出、被记录器透明落盘到 ``transactions-<pid>.jsonl`` 与 ``raw/<txn>.bin``），
      并在每个源记录 ``fetch.trace``（txn_id / raw_path / raw_response_sha256 等）。
      未给出时依赖调用方已设置的 ``IIA_P1A_TRACE_DIR``（有则同样绑定）。
    * ``archive_dir``：原始 bytes 归档目录；缺省为 ``<trace_dir>/calendar_sources``。
    * ``retries``：临时性失败（网络断开/超时、408/425/429/5xx）后的真实重试次数，
      默认 0（不重试）。每次尝试都会经过 urllib 并由 p1a_trace 如实记录成败；
      最终 ``fetch`` 是最后一次尝试，``attempts`` 保留每次尝试摘要。
    * 返回 capture manifest（同时写到 ``<archive_dir>/capture.json``）。
      任何单个源失败都如实写入 ``fetch.ok=False``、``fetch.error`` 与已收到的
      wire bytes；不会伪造 200/内容，也不会把失败吞成成功。
    """
    cal_path = _resolve_calendar_path(calendar_path)
    try:
        cal_bytes = cal_path.read_bytes()
        cal_obj = json.loads(cal_bytes.decode("utf-8"))
    except Exception:  # noqa: BLE001
        cal_bytes, cal_obj = b"", {}
    spec = ((cal_obj.get("markets") or {}).get(area) or {}) if isinstance(cal_obj, dict) else {}
    urls = [str(u) for u in source_urls] if source_urls is not None else [str(u) for u in (spec.get("source_urls") or [])]
    optional_urls = ([] if source_urls is not None
                     else [str(u) for u in (spec.get("optional_source_urls") or []) if str(u) not in set(urls)])
    if not urls:
        raise ValueError(f"no source_urls for area {area!r} in {cal_path}")
    if archive_dir is None:
        if trace_dir is None:
            raise ValueError("capture_calendar_sources requires trace_dir or archive_dir")
        archive_dir = pathlib.Path(trace_dir) / ARCHIVE_DIRNAME
    arc = pathlib.Path(archive_dir).expanduser().resolve()
    raw_dir = arc / RAW_DIRNAME
    text_dir = arc / TEXT_DIRNAME
    raw_dir.mkdir(parents=True, exist_ok=True)
    text_dir.mkdir(parents=True, exist_ok=True)
    # 新一次捕获的归档目录只保留本次 capture 的原始字节/文本，清除旧代遗留文件
    # （旧报告封存备份由调用方的回滚机制负责恢复）。
    for _d in (raw_dir, text_dir):
        for _p in list(_d.iterdir()):
            if _p.is_file():
                try:
                    os.chmod(_p, stat.S_IWRITE | stat.S_IREAD)
                except OSError:
                    pass
                try:
                    _p.unlink()
                except OSError:
                    pass
    for _nm in (CAPTURE_FILENAME, "reuse_authorization.json",
                "atlas_history_reuse_authorization.json", "calendar_source_reuse_authorization.json",
                "historical_archive_reuse_authorization.json"):
        _p = arc / _nm
        if _p.is_file():
            try:
                os.chmod(_p, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
            try:
                _p.unlink()
            except OSError:
                pass

    max_attempts = max(1, int(retries) + 1)
    delay = max(0.0, float(retry_delay))
    entries: list[dict[str, Any]] = []
    effective_trace: str | None = None
    manifest_reuse_auth: dict[str, Any] | None = None
    with _trace_context(trace_dir) as td:
        effective_trace = td
        used_roles: set[str] = set()
        for idx, url in enumerate(urls + optional_urls):
            kind = _kind_from_url(url)
            role = _ROLE_BY_KIND.get(kind, "unsupported_source")
            if role in used_roles:
                role = f"{role}-{idx + 1}"
            used_roles.add(role)
            is_optional = url in set(optional_urls)
            attempts: list[dict[str, Any]] = []
            for attempt in range(max_attempts):
                fetch, raw, text, _text_err = _fetch_calendar_url(
                    url, timeout=float(timeout), user_agent=user_agent or DEFAULT_USER_AGENT)
                attempts.append({
                    "attempt": attempt + 1, "ok": fetch.get("ok"),
                    "http_status": fetch.get("http_status"),
                    "error_type": (fetch.get("error") or {}).get("type"),
                    "error": (fetch.get("error") or {}).get("message"),
                    "wire_bytes": fetch.get("wire_bytes"),
                    "raw_sha256": fetch.get("raw_sha256"),
                    "elapsed_ms": fetch.get("elapsed_ms"),
                })
                if (fetch.get("ok") is True or attempt + 1 >= max_attempts
                        or not _retryable_calendar_fetch(fetch)):
                    break
                if delay > 0:
                    time.sleep(delay * (2 ** attempt))
            fetch["attempts"] = len(attempts)
            # 交易所“年度休市安排”页在年末可能切换为下一年度（例如 2026-12-24
            # 抓到的页面只剩 2027 年安排，且单日休市还不在旧解析器的“区间”语法内）。
            # 只要本轮页面不能覆盖 market_calendar 声明的 official_verified_years，
            # 就把本轮页面视为不可用作该年度来源，转走下方“历史真实 raw 复用”：
            # 原失败尝试仍保留 attempts，历史 raw 只能逐条命中授权白名单且标
            # reused=true/fresh=false，绝不冒充本轮新抓取。
            if fetch.get("ok") is True and role == "sse_annual_closures":
                try:
                    _cal_obj = json.loads(cal_path.read_text(encoding="utf-8"))
                    _declared = [
                        int(y) for y in (((_cal_obj.get("markets") or {}).get(area) or {})
                                         .get("official_verified_years") or [])
                    ]
                    # SSE 年度页只承担最早一个声明年度（次年被国务院放假通知覆盖）；
                    # 页面切到下一年度时，最早年度就缺源，必须走历史 raw 复用。
                    _need_years = {min(_declared)} if _declared else set()
                except Exception:  # noqa: BLE001
                    _need_years = set()
                _covered_years: set[int] = set()
                _cover_err: str | None = None
                try:
                    _live_parsed = _parse_sse_annual(text or "")
                    _covered_years = {int(y) for y in (_live_parsed.get("years") or [])}
                except Exception as _parse_exc:  # noqa: BLE001
                    _cover_err = f"{type(_parse_exc).__name__}: {_parse_exc}"
                if _need_years and not _need_years.issubset(_covered_years):
                    fetch["ok"] = False
                    fetch["error"] = {
                        "type": "source_year_not_covered",
                        "message": (f"本轮官方页面仅覆盖 {sorted(_covered_years)} 年，"
                                    f"缺少 {sorted(_need_years - _covered_years)} 年"
                                    + (f"；{_cover_err}" if _cover_err else "")),
                    }
            # 通用连续授权历史留档复用（仅本轮真实抓取失败且显式传入 report_key scope
            # 时才尝试）：先做真实 HTTP 尝试并保留失败 attempts；本轮成功时不会走到
            # 这里（实时成功优先）。复用绝不把历史 200 当成本轮新抓取。
            reuse_denied: str | None = None
            if fetch.get("ok") is not True and reuse_scope is not None:
                try:
                    import historical_archive_reuse as _HAR
                    _rr = _HAR.try_reuse_calendar_source(
                        cal_path.parent, url=url, role=role, use_scope=reuse_scope)
                except Exception as _reuse_exc:  # noqa: BLE001 - 任何不满足一律拒绝复用
                    reuse_denied = str(_reuse_exc) or type(_reuse_exc).__name__
                else:
                    _reused_raw = bytes(_rr["raw"])
                    _reuse = _rr["reuse"]
                    _hist = _reuse.get("original_fetch") or {}
                    _ct = str(_hist.get("content_type") or "text/html")
                    _ce = str(_hist.get("content_encoding") or "")
                    _text, _text_err = _wire_to_text(_reused_raw, _ce, _ct)
                    _dec, _dec_err = _decode_transfer(_reused_raw, _ce)
                    _text_bytes = _text.encode("utf-8") if _text is not None else None
                    _reused_sha = _sha(_reused_raw)
                    _reuse["archive"]["file"] = f"raw/{role}-{_reused_sha[:16]}.bin"
                    fetch = {
                        "ok": True,
                        "reused": True,
                        "fresh": False,
                        "transport": _HAR.REUSE_TRANSPORT,
                        "provenance_label": _HAR.REUSE_LABEL,
                        # 200 是历史原始响应的观测值（http_status_origin 明示来源）；
                        # 本轮真实 HTTP 尝试均为失败，保留在 attempts。
                        "http_status": int(_hist.get("http_status") or 200),
                        "http_status_origin": "historical_capture:" + str(_hist.get("started_at") or ""),
                        "final_url": url,
                        "content_type": _ct,
                        "content_encoding": _ce,
                        "http_headers": ({"content-type": _ct} if _ct else {}),
                        "wire_bytes": len(_reused_raw),
                        "raw_sha256": _reused_sha,
                        "decoded_bytes": len(_dec) if _dec is not None else None,
                        "decoded_sha256": _sha(_dec) if _dec is not None else None,
                        "text_chars": len(_text) if _text is not None else None,
                        "text_sha256": _sha(_text_bytes) if _text_bytes is not None else None,
                        "text_error": _text_err,
                        "fetched_at": str(_hist.get("started_at") or ""),
                        "reused_at": _utc_now(),
                        "elapsed_ms": 0.0,
                        "error": None,
                        "attempts": len(attempts),
                        "reuse": _reuse,
                        "fresh_fetch_failure": {
                            "attempts": len(attempts),
                            "http_status": attempts[-1].get("http_status") if attempts else None,
                            "error_type": attempts[-1].get("error_type") if attempts else None,
                            "error": attempts[-1].get("error") if attempts else None,
                        },
                    }
                    raw = _reused_raw
                    text = _text
                    _atomic_write(arc / _HAR.BUNDLE_AUTH_FILENAME, _rr["auth_bytes"])
                    manifest_reuse_auth = {
                        "file": _HAR.BUNDLE_AUTH_FILENAME,
                        "sha256": _sha(_rr["auth_bytes"]),
                        "authorization_id": _reuse.get("authorization_id"),
                    }
                    if effective_trace:
                        _ldir = pathlib.Path(effective_trace) / "raw"
                        _ldir.mkdir(parents=True, exist_ok=True)
                        _lname = f"reuse-{role}-{_reused_sha[:16]}.bin"
                        _lp = _ldir / _lname
                        if not _lp.is_file() or _sha(_lp.read_bytes()) != _reused_sha:
                            _atomic_write(_lp, _reused_raw)
                        _reuse["ledger_raw_path"] = f"raw/{_lname}"
            sha = fetch["raw_sha256"]
            stem = f"{role}-{sha[:16]}"
            raw_file: dict[str, Any] | None = None
            text_file: dict[str, Any] | None = None
            if raw:
                name = f"{stem}.bin"
                _atomic_write(raw_dir / name, raw)
                raw_file = {"name": name, "sha256": sha, "bytes": len(raw)}
            if text is not None:
                tname = f"{stem}.txt"
                tbytes = text.encode("utf-8")
                _atomic_write(text_dir / tname, tbytes)
                text_file = {"name": tname, "sha256": _sha(tbytes), "chars": len(text)}
            if effective_trace and fetch.get("reused") is not True:
                txs = _txns_for_url(_read_trace_transactions(effective_trace, include_index=False), url)
                if txs:
                    latest = txs[-1]
                    summary = _trace_summary(latest)
                    summary["hash_matches_capture"] = bool(latest.get("raw_response_sha256") == sha)
                    fetch["trace"] = summary
            _entry = {
                "role": role, "kind": kind, "url": url, "fetch": fetch,
                "raw_file": raw_file, "text_file": text_file,
                "attempts": attempts,
                "optional": bool(is_optional),
            }
            if reuse_denied is not None:
                _entry["reuse_denied"] = reuse_denied
            entries.append(_entry)
    manifest: dict[str, Any] = {
        "schema": CAPTURE_SCHEMA,
        "captured_at": _utc_now(),
        "area": area,
        "calendar_path": _calendar_label(cal_path),
        "calendar_file_sha256": _sha(cal_bytes),
        "source_urls": urls,
        "trace_dir": str(pathlib.Path(effective_trace).resolve()) if effective_trace else None,
        "archive_dir": str(arc),
        "timeout_seconds": float(timeout),
        "user_agent": user_agent or DEFAULT_USER_AGENT,
        "sources": entries,
    }
    if optional_urls:
        manifest["optional_source_urls"] = optional_urls
    if manifest_reuse_auth is not None:
        manifest["reuse_authorization"] = manifest_reuse_auth
    _write_json(arc / CAPTURE_FILENAME, manifest)
    return manifest


# ---------------------------------------------------------------------------
# 解析：三份官方页面 → 结构化事实（全部是原始字节的纯函数）
# ---------------------------------------------------------------------------

class _ParseError(ValueError):
    pass


_CN_WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_WD = "一二三四五六日天"
_RANGE_RE = re.compile(
    r"(\d{1,2})月(\d{1,2})日(?:[（(]星期[" + _WD + r"][）)])?至"
    r"(?:(\d{1,2})月)?(\d{1,2})日(?:[（(]星期[" + _WD + r"][）)])?休市"
)
_RESUME_RE = re.compile(
    r"(\d{1,2})月(\d{1,2})日(?:[（(]星期[" + _WD + r"][）)])?起?照常开市"
)
_EXTRA_WEEKEND_RE = re.compile(r"另外[，,]([^。；]*)为周末休市")
_MONTH_DAY_RE = re.compile(r"(\d{1,2})月(\d{1,2})日")
_WEEKDAY_PAREN_RE = re.compile(r"(\d{1,2})月(\d{1,2})日[（(]星期([" + _WD + r"])[）)]")
_GOV_WEEKDAY_PAREN_RE = re.compile(r"(\d{1,2})月(\d{1,2})日[（(][^）)]*?周([" + _WD + r"])[）)]")


def _date_range(year: int, m1: int, d1: int, m2: int | None, d2: int) -> tuple[dt.date, dt.date]:
    try:
        start = dt.date(year, m1, d1)
        if m2 is not None and m2 < m1:
            end = dt.date(year + 1, m2, d2)
        else:
            end = dt.date(year, m2 if m2 is not None else m1, d2)
    except ValueError as exc:
        raise _ParseError(f"invalid date: {exc}") from exc
    if end < start:
        raise _ParseError(f"date range end before start: {start}..{end}")
    return start, end


def _check_exchange_weekdays(compact: str, year: int) -> int:
    checked = 0
    for m in _WEEKDAY_PAREN_RE.finditer(compact):
        try:
            d = dt.date(year, int(m.group(1)), int(m.group(2)))
        except ValueError as exc:
            raise _ParseError(f"invalid weekday date: {exc}") from exc
        if _CN_WEEKDAY[m.group(3)] != d.weekday():
            raise _ParseError(f"weekday mismatch: {d.isoformat()} is not 星期{m.group(3)}")
        checked += 1
    return checked


def _parse_exchange_block(name: str, year: int, body: str) -> dict[str, Any]:
    """解析一段交易所休市安排的正文（上交所年度表行 / 深交所通知“一、休市安排”）。"""
    compact = _strip_ws(body)
    ranges: list[dict[str, str]] = []
    for m in _RANGE_RE.finditer(compact):
        start, end = _date_range(year, int(m.group(1)), int(m.group(2)),
                                 int(m.group(3)) if m.group(3) else None, int(m.group(4)))
        ranges.append({"start": start.isoformat(), "end": end.isoformat(), "reason": name})
    if not ranges:
        raise _ParseError(f"{name}: no 休市 date range found")
    weekday_checked = _check_exchange_weekdays(compact, year)
    extras: list[str] = []
    for em in _EXTRA_WEEKEND_RE.finditer(compact):
        for md in _MONTH_DAY_RE.finditer(em.group(1)):
            d = dt.date(year, int(md.group(1)), int(md.group(2)))
            if d.weekday() < 5:
                raise _ParseError(f"{name}: '周末休市' date {d.isoformat()} is not a weekend")
            extras.append(d.isoformat())
    resume: list[str] = []
    for rm in _RESUME_RE.finditer(compact):
        d = dt.date(year, int(rm.group(1)), int(rm.group(2)))
        resume.append(d.isoformat())
    return {
        "name": name,
        "year": year,
        "closure_ranges": ranges,
        "extra_weekend_closures": sorted(set(extras)),
        "resume_dates": sorted(set(resume)),
        "weekday_consistency_checked": weekday_checked,
    }


def _parse_sse_annual(text: str) -> dict[str, Any]:
    """上交所“年度休市安排”页：按 ``<year>年休市安排`` 分节 + 表格行 ``节日：/正文``。"""
    heads = list(re.finditer(r"(?m)^\s*(\d{4})年休市安排\s*$", text))
    if not heads:
        raise _ParseError("no '<year>年休市安排' heading found")
    sections: list[dict[str, Any]] = []
    for i, m in enumerate(heads):
        year = int(m.group(1))
        chunk = text[m.end(): heads[i + 1].start() if i + 1 < len(heads) else len(text)]
        cut = re.search(r"(?m)^\s*(相关公告|相关链接)\s*$", chunk)
        if cut:
            chunk = chunk[:cut.start()]
        lines = [ln.strip() for ln in chunk.splitlines() if ln.strip()]
        holidays: list[dict[str, Any]] = []
        j = 0
        while j < len(lines):
            hm = re.match(r"^([\u4e00-\u9fff]{2,6})：$", lines[j])
            if hm and j + 1 < len(lines):
                name = hm.group(1)
                parts = [lines[j + 1]]
                k = j + 2
                while k < len(lines) and not re.match(r"^([\u4e00-\u9fff]{2,6})：$", lines[k]):
                    parts.append(lines[k])
                    k += 1
                body = "".join(parts)
                if "休市" in body:
                    rec = _parse_exchange_block(name, year, body)
                    rec["excerpt"] = body
                    rec["excerpt_sha256"] = _sha(body.encode("utf-8"))
                    holidays.append(rec)
                j = k
            else:
                j += 1
        if not holidays:
            raise _ParseError(f"no holiday rows parsed in {year}年休市安排")
        sections.append({"year": year, "holidays": holidays})
    return {
        "ok": True, "kind": "sse_annual_schedule", "error": None,
        "sections": sections, "years": [s["year"] for s in sections], "warnings": [],
    }


def _parse_szse_notice(text: str) -> dict[str, Any]:
    """深交所休市通知：标题取年份与节日范围，“一、休市安排”段取区间/开市日/周末休市。"""
    compact = _strip_ws(text)
    tm = re.search(r"关于(\d{4})年(.+?)休市安排的通知", compact)
    if not tm:
        raise _ParseError("no '关于<year>年...休市安排的通知' title found")
    year = int(tm.group(1))
    scope = tm.group(2)
    bm = re.search(r"一、休市安排(.+?)(?:二、|$)", compact)
    body = bm.group(1) if bm else compact
    rec = _parse_exchange_block(scope, year, body)
    rec["excerpt"] = body[:600]
    rec["excerpt_sha256"] = _sha(body[:600].encode("utf-8"))
    return {
        "ok": True, "kind": "szse_closure_notice", "error": None,
        "year": year, "scope": scope, "holidays": [rec], "warnings": [],
    }


_CSRC_HOLIDAYS = ("元旦", "春节", "清明节", "劳动节", "端午节", "中秋节", "国庆节")
_CSRC_MARK_RE = re.compile(
    r"(?:[一二三四五六七八九十]+、|（[一二三四五六七八九十]+）)"
    r"(元旦|春节|清明节|劳动节|端午节|中秋节|国庆节)[：:]"
)
_CSRC_NEXT_SECTION_RE = re.compile(
    r"(?:[一二三四五六七八九十]+、|（[一二三四五六七八九十]+）)"
    r"(?!(?:元旦|春节|清明节|劳动节|端午节|中秋节|国庆节)[：:])"
)


def _parse_csrc_notice(text: str) -> dict[str, Any]:
    """证监会《关于YYYY年部分节假日放假和休市安排的通知》官方原文解析。

    通知正文按“一、元旦：…休市…起照常开市”等七个节假日列示全年（或部分）
    休市安排；本解析器只接受原文明确列出的 7 个节假日休市区间，非证监会该
    标题原文一律解析失败，不拿二手转引/交易所转述冒充证监会原文。
    """
    compact = _strip_ws(text)
    tm = re.search(r"关于(\d{4})年部分节假日放假和休市安排的通知", compact)
    if not tm:
        raise _ParseError("no CSRC holiday/closure notice title found")
    year = int(tm.group(1))
    body_start = compact.find("通知如下")
    body = compact[body_start:] if body_start >= 0 else compact
    matches = list(_CSRC_MARK_RE.finditer(body))
    if not matches:
        raise _ParseError("no numbered holiday rows found in CSRC notice")
    holidays: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, m in enumerate(matches):
        name = m.group(1)
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        chunk = body[m.end():end]
        cut = _CSRC_NEXT_SECTION_RE.search(chunk)
        if cut:
            chunk = chunk[:cut.start()]
        if name in seen:
            raise _ParseError(f"duplicate CSRC holiday row: {name}")
        seen.add(name)
        rec = _parse_exchange_block(name, year, chunk)
        rec["excerpt"] = chunk[:600]
        rec["excerpt_sha256"] = _sha(chunk[:600].encode("utf-8"))
        holidays.append(rec)
    if set(seen) != set(_CSRC_HOLIDAYS) or len(holidays) != len(_CSRC_HOLIDAYS):
        raise _ParseError(
            f"CSRC holiday set incomplete: parsed={sorted(seen)} expected={sorted(_CSRC_HOLIDAYS)}")
    doc_no = ""
    dm = re.search(r"(证监办发[〔(（]\d{4}[〕)）]\d+号)", compact)
    if dm:
        doc_no = dm.group(1)
    return {
        "ok": True, "kind": "csrc_holiday_notice", "error": None,
        "year": year, "scope": "部分节假日放假和休市安排",
        "document_number": doc_no,
        "holidays": holidays,
        # 与上交所年度表同形，供 _derive 的年度休市推导/交叉核对统一消费。
        "sections": [{"year": year, "holidays": holidays}],
        "warnings": [
            "evidence_boundary:CSRC annual holiday/closure notice is used as an official "
            "full-year holiday closure schedule when parsed; it is not a substitute for the "
            "exchange's own SSE/SZSE notices and never impersonates SZSE receipts",
        ],
    }


_CHINACLEAR_HOLIDAY_RE = re.compile(
    r"[一二三四五六七八九十]+、([\u4e00-\u9fff]{2,4})休市(\d+)天（含双休日，"
    r"(\d{4})年(\d{1,2})月(\d{1,2})日至(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日）"
)
_CHINACLEAR_EXPECTED_HOLIDAYS = {"元旦", "春节", "清明节", "劳动节", "端午节", "中秋节", "国庆节"}


def _parse_chinaclear_notice(text: str) -> dict[str, Any]:
    """中国结算通知：只解析“一、元旦休市N天（含双休日，YYYY年M月D日至…）”的节假日休市区间。

    该通知不是全年逐日交易日序列；它给出各节假日含双休日的休市区间及配套清算交收
    日期说明。解析只提取原文明确列出的节假日区间，校验“休市N天”与区间自然日数一致，
    并要求七个节假日齐全；不编造任何未列出的交易日/交收日字段。
    """
    compact = _strip_ws(text)
    tm = re.search(r"中国结算关于(\d{4})年部分节假日休市期间证券资金清算交收安排的通知", compact)
    if not tm:
        raise _ParseError("no ChinaClear holiday settlement notice title found")
    year = int(tm.group(1))
    holidays: list[dict[str, Any]] = []
    seen: set[str] = set()
    for m in _CHINACLEAR_HOLIDAY_RE.finditer(compact):
        name = m.group(1)
        stated = int(m.group(2))
        y1, m1, d1 = int(m.group(3)), int(m.group(4)), int(m.group(5))
        y2 = int(m.group(6)) if m.group(6) else y1
        m2, d2 = int(m.group(7)), int(m.group(8))
        if y1 != year or y2 != year:
            raise _ParseError(f"{name}: holiday range year mismatch (notice {year}, range {y1}-{y2})")
        if name in seen:
            raise _ParseError(f"duplicate ChinaClear holiday row: {name}")
        start, end = _date_range(year, m1, d1, m2, d2)
        computed = (end - start).days + 1
        if computed != stated:
            raise _ParseError(f"{name}: stated 休市{stated}天 but range has {computed} days")
        seen.add(name)
        holidays.append({
            "name": name, "year": year,
            "stated_days": stated, "computed_days": computed, "days_consistent": True,
            "closure_ranges": [{"start": start.isoformat(), "end": end.isoformat(), "reason": name}],
            "excerpt": m.group(0),
            "excerpt_sha256": _sha(m.group(0).encode("utf-8")),
        })
    if set(seen) != _CHINACLEAR_EXPECTED_HOLIDAYS:
        raise _ParseError(
            f"ChinaClear holiday set incomplete: parsed={sorted(seen)} expected={sorted(_CHINACLEAR_EXPECTED_HOLIDAYS)}")
    if len(holidays) != len(_CHINACLEAR_EXPECTED_HOLIDAYS):
        raise _ParseError("ChinaClear holiday rows duplicate/extra")
    notice_date = ""
    dm = re.search(r"发布时间[：:](\d{4}-\d{1,2}-\d{1,2})", compact)
    if dm:
        notice_date = dm.group(1)
    return {
        "ok": True, "kind": "chinaclear_settlement_notice", "error": None,
        "year": year, "scope": "部分节假日休市期间证券资金清算交收安排",
        "notice_date": notice_date,
        "holidays": holidays,
        "warnings": [
            "evidence_boundary:ChinaClear notice lists holiday closure/settlement arrangements only; "
            "not a full-year daily trading calendar and used as official text cross-check only",
        ],
    }


def _parse_gov_holiday(name: str, year: int, body: str) -> dict[str, Any]:
    """解析国务院通知里单个节日的正文（已去空白）。"""
    ranges: list[dict[str, str]] = []
    date_set: set[dt.date] = set()
    for m in re.finditer(
        r"(\d{1,2})月(\d{1,2})日(?:[（(][^）)]*[）)])?至(?:(\d{1,2})月)?(\d{1,2})日(?:[（(][^）)]*[）)])?放假",
        body,
    ):
        start, end = _date_range(year, int(m.group(1)), int(m.group(2)),
                                 int(m.group(3)) if m.group(3) else None, int(m.group(4)))
        ranges.append({"start": start.isoformat(), "end": end.isoformat(), "reason": name})
        date_set.update(_date_iter(start, end))
    for m in re.finditer(r"(\d{1,2})月(\d{1,2})日(?:[（(][^）)]*[）)])?放假", body):
        d = dt.date(year, int(m.group(1)), int(m.group(2)))
        date_set.add(d)
        iso = d.isoformat()
        if not any(r["start"] <= iso <= r["end"] for r in ranges):
            ranges.append({"start": iso, "end": iso, "reason": name})
    if not ranges:
        raise _ParseError(f"{name}: no 放假 date found")
    # 个位数/中文星期一致性校验：X月Y日（...周Z）
    wd_checked = 0
    for m in _GOV_WEEKDAY_PAREN_RE.finditer(body):
        try:
            d = dt.date(year, int(m.group(1)), int(m.group(2)))
        except ValueError as exc:
            raise _ParseError(f"invalid weekday date: {exc}") from exc
        if _CN_WEEKDAY[m.group(3)] != d.weekday():
            raise _ParseError(f"weekday mismatch: {d.isoformat()} is not 周{m.group(3)}")
        wd_checked += 1
    makeup: list[str] = []
    for sentence in re.split(r"[。；]", body):
        if "上班" not in sentence:
            continue
        for md in _MONTH_DAY_RE.finditer(sentence):
            try:
                makeup.append(dt.date(year, int(md.group(1)), int(md.group(2))).isoformat())
            except ValueError as exc:
                raise _ParseError(f"invalid makeup workday: {exc}") from exc
    stated = None
    sm = re.search(r"共(\d+)天", body)
    if sm:
        stated = int(sm.group(1))
        if stated != len(date_set):
            raise _ParseError(f"{name}: stated 共{stated}天 but parsed {len(date_set)} dates")
    return {
        "name": name, "year": year,
        "holiday_ranges": ranges,
        "makeup_workdays": sorted(set(makeup)),
        "stated_days": stated,
        "computed_days": len(date_set),
        "days_consistent": (stated == len(date_set)) if stated is not None else None,
        "weekday_consistency_checked": wd_checked,
        "excerpt": body,
        "excerpt_sha256": _sha(body.encode("utf-8")),
    }


def _parse_govcn_notice(text: str) -> dict[str, Any]:
    """国务院办公厅“关于YYYY年部分节假日安排的通知”：逐节日解析放假区间与调休上班日。"""
    compact_all = _strip_ws(text)
    tm = re.search(r"关于(\d{4})年部分节假日安排的通知", compact_all)
    if not tm:
        raise _ParseError("no '关于<year>年部分节假日安排的通知' title found")
    year = int(tm.group(1))
    holidays: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line in text.splitlines():
        c = _strip_ws(line)
        m = re.match(r"^[一二三四五六七八九十]+、([\u4e00-\u9fff]{2,4})：(.+)$", c)
        if not m or "放假" not in c:
            continue
        name, body = m.group(1), m.group(2)
        if name in seen:
            raise _ParseError(f"duplicate holiday row: {name}")
        seen.add(name)
        holidays.append(_parse_gov_holiday(name, year, body))
    if len(holidays) < 5:
        raise _ParseError(f"only {len(holidays)} holiday rows parsed in {year} notice")
    return {
        "ok": True, "kind": "state_council_holiday_notice", "error": None,
        "year": year, "holidays": holidays, "warnings": [],
    }


def _parse_source(kind: str, text: str) -> dict[str, Any]:
    try:
        if kind == "sse_annual_schedule":
            return _parse_sse_annual(text)
        if kind == "chinaclear_settlement_notice":
            return _parse_chinaclear_notice(text)
        if kind == "szse_closure_notice":
            return _parse_szse_notice(text)
        if kind == "csrc_holiday_notice":
            return _parse_csrc_notice(text)
        if kind == "state_council_holiday_notice":
            return _parse_govcn_notice(text)
        return {"ok": False, "kind": kind, "error": "unsupported_source_kind"}
    except _ParseError as exc:
        return {"ok": False, "kind": kind, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - 解析失败必须 fail-closed 而非崩溃/冒充成功
        return {"ok": False, "kind": kind, "error": f"{type(exc).__name__}: {exc}"}


# ---------------------------------------------------------------------------
# 逐日推导（显式规则） + 与 market_calendar 比对
# ---------------------------------------------------------------------------

def canonical_sessions_sha256(sessions: Iterable[Mapping[str, Any]]) -> str:
    """生成日历 canonical hash：按日期排序的 ``date\\topen|closed\\tsession_type``。"""
    rows: list[tuple[str, bool, str]] = []
    for s in sessions:
        if not isinstance(s, Mapping):
            continue
        rows.append((str(s.get("date") or "")[:10], s.get("is_open") is True, str(s.get("session_type") or "")))
    rows.sort(key=lambda r: r[0])
    payload = "\n".join(f"{d}\t{'open' if o else 'closed'}\t{t}" for d, o, t in rows) + "\n"
    return _sha(payload.encode("utf-8"))


def _calendar_sessions(cal_obj: Any, area: str) -> tuple[list[dict[str, Any]] | None, dict[str, Any]]:
    spec = ((cal_obj.get("markets") or {}).get(area) if isinstance(cal_obj, dict) else None) or {}
    if not isinstance(spec, dict):
        return None, {}
    sessions = spec.get("sessions")
    if not isinstance(sessions, list) or not sessions:
        return None, spec
    out: list[dict[str, Any]] = []
    for s in sessions:
        if not isinstance(s, dict) or not s.get("date"):
            return None, spec
        out.append({
            "date": str(s.get("date"))[:10],
            "is_open": s.get("is_open") is True,
            "session_type": str(s.get("session_type") or ""),
        })
    return out, spec


def _year_signature(section: Mapping[str, Any]) -> str:
    """用于重复年度公告一致性比较：只留日期事实，不含摘录文本。"""
    rows: list[tuple[str, tuple[str, str]]] = []
    for h in section.get("holidays") or []:
        rows.append((str(h.get("name") or ""), tuple(sorted(
            (str(r.get("start")), str(r.get("end"))) for r in (h.get("closure_ranges") or [])))))
    return json.dumps(sorted(rows), ensure_ascii=False)


def _ints(value: Any) -> list[int]:
    out: list[int] = []
    if isinstance(value, (list, tuple)):
        for v in value:
            try:
                out.append(int(v))
            except Exception:  # noqa: BLE001
                continue
    return out


def _derive(parsed_sources: list[dict[str, Any]], coverage_start: dt.date, coverage_end: dt.date) -> dict[str, Any]:
    """按显式规则从已解析的官方事实推出 sessions；返回 derivation + failures + warnings。"""
    failures: list[str] = []
    warnings: list[str] = []
    exchange_annual: dict[int, tuple[dict[str, Any], dict[str, Any]]] = {}
    regulator_annual: dict[int, tuple[dict[str, Any], dict[str, Any]]] = {}
    state_council: dict[int, tuple[dict[str, Any], dict[str, Any]]] = {}
    partial: list[dict[str, Any]] = []
    chinaclear: list[dict[str, Any]] = []
    for src in parsed_sources:
        role = src["role"]
        p = src.get("parse") or {}
        if not p.get("ok"):
            if src.get("optional") is True:
                _add_unique(warnings, f"optional_source_parse_failed:{role}")
            elif src.get("failure_tolerated") is True:
                pass  # _analyze 已按 tolerated 记录警告；不阻断其他官方来源补足
            else:
                _add_unique(failures, f"parse_failed:{role}")
            continue
        kind = p.get("kind")
        if kind == "sse_annual_schedule":
            for section in p.get("sections") or []:
                y = int(section["year"])
                if y in exchange_annual:
                    if _year_signature(exchange_annual[y][1]) != _year_signature(section):
                        _add_unique(failures, f"conflicting_exchange_annual_schedule:{y}")
                    continue
                exchange_annual[y] = (src, section)
        elif kind == "csrc_holiday_notice":
            for section in p.get("sections") or []:
                y = int(section["year"])
                if y in regulator_annual:
                    if _year_signature(regulator_annual[y][1]) != _year_signature(section):
                        _add_unique(failures, f"conflicting_csrc_holiday_schedule:{y}")
                    continue
                regulator_annual[y] = (src, section)
        elif kind == "szse_closure_notice":
            partial.append(src)
        elif kind == "chinaclear_settlement_notice":
            chinaclear.append(src)
        elif kind == "state_council_holiday_notice":
            y = int(p["year"])
            if y in state_council:
                if _canon(state_council[y][1]) != _canon(p):
                    _add_unique(failures, f"conflicting_state_council_notice:{y}")
                continue
            state_council[y] = (src, p)
        else:
            _add_unique(warnings, f"source_not_used_by_derivation:{role}:{kind}")

    years_needed = list(range(coverage_start.year, coverage_end.year + 1))
    basis: dict[int, dict[str, Any]] = {}
    years_out: dict[str, Any] = {}
    for y in years_needed:
        entry: dict[str, Any] | None = None
        if y in exchange_annual:
            src, section = exchange_annual[y]
            closure_dates: set[dt.date] = set()
            reasons: dict[dt.date, str] = {}
            closure_ranges: list[dict[str, str]] = []
            extras: list[str] = []
            resume: list[str] = []
            for h in section.get("holidays") or []:
                for rg in h.get("closure_ranges") or []:
                    closure_ranges.append({"start": str(rg["start"]), "end": str(rg["end"]), "reason": str(rg.get("reason") or h.get("name"))})
                    try:
                        rs, re_ = dt.date.fromisoformat(str(rg["start"])), dt.date.fromisoformat(str(rg["end"]))
                    except ValueError:
                        _add_unique(failures, f"bad_closure_range:{y}:{rg}")
                        continue
                    for d in _date_iter(rs, re_):
                        closure_dates.add(d)
                        reasons.setdefault(d, str(h.get("name") or ""))
                extras.extend(str(x) for x in (h.get("extra_weekend_closures") or []))
                resume.extend(str(x) for x in (h.get("resume_dates") or []))
            for iso in resume:
                try:
                    d = dt.date.fromisoformat(iso)
                except ValueError:
                    _add_unique(failures, f"bad_resume_date:{y}:{iso}")
                    continue
                if d.weekday() >= 5 or d in closure_dates:
                    _add_unique(failures, f"exchange_resume_date_not_open:{iso}")
            method = "exchange_annual_closure_schedule"
            rule_id = "exchange_closure_notice_full_year"
            evidence_grade = "exchange_official_closure_schedule"
            entry = {
                "year": y, "method": method, "rule_id": rule_id,
                "used_sources": [src["role"]],
                "evidence_grade": evidence_grade,
                "closure_ranges": closure_ranges,
                "extra_weekend_closures": sorted(set(extras)),
                "resume_dates": sorted(set(resume)),
                "weekday_closures": [
                    {"date": d.isoformat(), "reason": reasons.get(d, "")}
                    for d in sorted(closure_dates) if d.weekday() < 5
                ],
                "closure_source_dates": len(closure_dates),
            }
            basis[y] = {"closure_dates": closure_dates, "reasons": reasons, "method": method,
                        "used_sources": [src["role"]], "rule_id": rule_id}
        elif y in regulator_annual:
            # 证监会年度放假和休市安排通知：当上交所年度公告缺席时作为独立官方
            # 全年休市依据；与上交所同时存在时只作交叉核对（见下方）。
            src, section = regulator_annual[y]
            closure_dates = set()
            reasons = {}
            closure_ranges = []
            extras = []
            resume = []
            for h in section.get("holidays") or []:
                for rg in h.get("closure_ranges") or []:
                    closure_ranges.append({"start": str(rg["start"]), "end": str(rg["end"]),
                                           "reason": str(rg.get("reason") or h.get("name"))})
                    try:
                        rs, re_ = dt.date.fromisoformat(str(rg["start"])), dt.date.fromisoformat(str(rg["end"]))
                    except ValueError:
                        _add_unique(failures, f"bad_closure_range:{y}:{rg}")
                        continue
                    for d in _date_iter(rs, re_):
                        closure_dates.add(d)
                        reasons.setdefault(d, str(h.get("name") or ""))
                extras.extend(str(x) for x in (h.get("extra_weekend_closures") or []))
                resume.extend(str(x) for x in (h.get("resume_dates") or []))
            for iso in resume:
                try:
                    d = dt.date.fromisoformat(iso)
                except ValueError:
                    _add_unique(failures, f"bad_resume_date:{y}:{iso}")
                    continue
                if d.weekday() >= 5 or d in closure_dates:
                    _add_unique(failures, f"csrc_resume_date_not_open:{iso}")
            method = "csrc_annual_holiday_schedule"
            rule_id = "csrc_annual_closure_notice_full_year"
            evidence_grade = "csrc_official_holiday_closure_schedule"
            entry = {
                "year": y, "method": method, "rule_id": rule_id,
                "used_sources": [src["role"]],
                "evidence_grade": evidence_grade,
                "closure_ranges": closure_ranges,
                "extra_weekend_closures": sorted(set(extras)),
                "resume_dates": sorted(set(resume)),
                "weekday_closures": [
                    {"date": d.isoformat(), "reason": reasons.get(d, "")}
                    for d in sorted(closure_dates) if d.weekday() < 5
                ],
                "closure_source_dates": len(closure_dates),
            }
            basis[y] = {"closure_dates": closure_dates, "reasons": reasons, "method": method,
                        "used_sources": [src["role"]], "rule_id": rule_id}
        elif y in state_council:
            src, p = state_council[y]
            closure_dates = set()
            reasons = {}
            closure_ranges = []
            makeup: list[str] = []
            for h in p.get("holidays") or []:
                for rg in h.get("holiday_ranges") or []:
                    closure_ranges.append({"start": str(rg["start"]), "end": str(rg["end"]), "reason": str(rg.get("reason") or h.get("name"))})
                    try:
                        rs, re_ = dt.date.fromisoformat(str(rg["start"])), dt.date.fromisoformat(str(rg["end"]))
                    except ValueError:
                        _add_unique(failures, f"bad_holiday_range:{y}:{rg}")
                        continue
                    for d in _date_iter(rs, re_):
                        closure_dates.add(d)
                        reasons.setdefault(d, str(h.get("name") or ""))
                makeup.extend(str(x) for x in (h.get("makeup_workdays") or []))
            for iso in makeup:
                try:
                    d = dt.date.fromisoformat(iso)
                except ValueError:
                    _add_unique(failures, f"bad_makeup_workday:{y}:{iso}")
                    continue
                if d in closure_dates:
                    _add_unique(failures, f"makeup_workday_inside_holiday:{iso}")
            method = "state_council_holiday_schedule_plus_exchange_weekend_rule"
            rule_id = "state_council_holiday_schedule_plus_weekend"
            evidence_grade = "state_council_official_holidays_plus_declared_exchange_rule"
            entry = {
                "year": y, "method": method, "rule_id": rule_id,
                "used_sources": [src["role"]],
                "evidence_grade": evidence_grade,
                "closure_ranges": closure_ranges,
                "extra_weekend_closures": [],
                "resume_dates": [],
                "makeup_workdays": sorted(set(makeup)),
                "makeup_workdays_remain_closed": sorted({x for x in makeup if dt.date.fromisoformat(x).weekday() >= 5}),
                "weekday_closures": [
                    {"date": d.isoformat(), "reason": reasons.get(d, "")}
                    for d in sorted(closure_dates) if d.weekday() < 5
                ],
                "closure_source_dates": len(closure_dates),
            }
            basis[y] = {"closure_dates": closure_dates, "reasons": reasons, "method": method,
                        "used_sources": [src["role"]], "rule_id": rule_id}
        else:
            _add_unique(failures, f"no_official_source_for_year:{y}")
        if entry is not None:
            years_out[str(y)] = entry

    # 若同一年既有交易所年度公告又有国务院通知，额外核对国务院“放假”日期均被交易所公告关闭。
    for y, (src, p) in state_council.items():
        if y not in basis or basis[y]["method"] not in (
                "exchange_annual_closure_schedule", "csrc_annual_holiday_schedule"):
            continue
        mism: list[str] = []
        for h in p.get("holidays") or []:
            for rg in h.get("holiday_ranges") or []:
                for d in _date_iter(dt.date.fromisoformat(rg["start"]), dt.date.fromisoformat(rg["end"])):
                    if d.weekday() < 5 and d not in basis[y]["closure_dates"]:
                        mism.append(d.isoformat())
        if mism:
            for iso in mism:
                _add_unique(failures, f"state_council_holiday_not_closed_by_exchange:{iso}")
        years_out[str(y)].setdefault("cross_checks", []).append({
            "source": src["role"], "type": "state_council_holidays_subset_of_exchange_closures",
            "checked": sum(1 for h in (p.get("holidays") or []) for rg in (h.get("holiday_ranges") or [])),
            "mismatches": mism, "ok": not mism,
        })

    # 证监会年度通知与上交所年度公告同时存在时，逐日交叉核对两会休市集合
    # （仅工作日休市；周末休市由各自显式规则叠加）。
    for y, (src, p) in regulator_annual.items():
        if y not in basis:
            continue
        csrc_closure: set[dt.date] = set()
        for h in p.get("holidays") or []:
            for rg in h.get("closure_ranges") or []:
                try:
                    csrc_closure.update(_date_iter(dt.date.fromisoformat(str(rg["start"])),
                                                   dt.date.fromisoformat(str(rg["end"]))))
                except ValueError:
                    continue
        csrc_weekdays = {d for d in csrc_closure if d.weekday() < 5 and d.year == y}
        basis_weekdays = {d for d in basis[y]["closure_dates"] if d.weekday() < 5 and d.year == y}
        mism = sorted(d.isoformat() for d in (csrc_weekdays ^ basis_weekdays))
        if mism and "csrc_holiday_notice" not in basis[y].get("used_sources", []):
            for iso in mism:
                _add_unique(failures, f"csrc_holiday_notice_conflict:{iso}")
        years_out.setdefault(str(y), {}).setdefault("cross_checks", []).append({
            "source": src["role"],
            "type": "csrc_annual_holiday_weekday_closures_equal_derived",
            "checked_weekdays": len(csrc_weekdays),
            "derived_weekdays": len(basis_weekdays),
            "mismatches": mism,
            "ok": not mism,
        })

    # 部分年度交易所通知（深交所）只做交叉核对
    for src in partial:
        p = src["parse"]
        if not p.get("ok"):
            continue
        y = int(p.get("year") or 0)
        role = src["role"]
        scope = p.get("scope") or ""
        _add_unique(warnings, f"partial_exchange_notice_crosscheck_only:{role}:{y}年{scope}")
        if y not in basis:
            _add_unique(failures, f"partial_notice_year_not_derived:{role}:{y}")
            continue
        b = basis[y]
        mismatches: list[str] = []
        checked = 0
        for h in p.get("holidays") or []:
            for rg in h.get("closure_ranges") or []:
                for d in _date_iter(dt.date.fromisoformat(rg["start"]), dt.date.fromisoformat(rg["end"])):
                    checked += 1
                    if d.weekday() < 5 and d not in b["closure_dates"]:
                        mismatches.append(d.isoformat())
            for iso in h.get("extra_weekend_closures") or []:
                checked += 1
                d = dt.date.fromisoformat(iso)
                if d.weekday() < 5 and d not in b["closure_dates"]:
                    mismatches.append(iso)
            for iso in h.get("resume_dates") or []:
                checked += 1
                d = dt.date.fromisoformat(iso)
                if d.weekday() >= 5 or d in b["closure_dates"]:
                    mismatches.append(iso)
        mismatches = sorted(set(mismatches))
        for iso in mismatches:
            _add_unique(failures, f"partial_notice_conflict:{role}:{iso}")
        years_out.setdefault(str(y), {}).setdefault("cross_checks", []).append({
            "source": role, "type": "partial_exchange_notice_dates",
            "scope": scope, "checked": checked, "mismatches": mismatches, "ok": not mismatches,
        })

    # 中国结算官方通知（2026）：节假日休市区间只作官方原文交叉核对，不作为全年逐日推导依据。
    for src in chinaclear:
        p = src["parse"]
        if not p.get("ok"):
            continue
        y = int(p.get("year") or 0)
        role = src["role"]
        scope = p.get("scope") or ""
        _add_unique(warnings, f"chinaclear_settlement_notice_crosscheck_only:{role}:{y}年{scope}")
        if y not in basis:
            _add_unique(warnings, f"chinaclear_notice_year_not_derived:{role}:{y}")
            continue
        b = basis[y]
        mismatches: list[str] = []
        checked_weekdays = 0
        noticed_weekdays: set[str] = set()
        for h in p.get("holidays") or []:
            for rg in h.get("closure_ranges") or []:
                for d in _date_iter(dt.date.fromisoformat(rg["start"]), dt.date.fromisoformat(rg["end"])):
                    if d.weekday() >= 5:
                        continue
                    checked_weekdays += 1
                    noticed_weekdays.add(d.isoformat())
                    if d not in b["closure_dates"]:
                        mismatches.append(d.isoformat())
        # 同一年派生出的工作日休市也应全部被该官方通知的节假日区间覆盖
        # （2026 上交所年度安排 19 个工作日休市 == 中国结算通知区间内 19 个工作日）。
        derived_weekdays = {d.isoformat() for d in b["closure_dates"] if d.weekday() < 5 and d.year == y}
        missing_from_notice = sorted(derived_weekdays - noticed_weekdays)
        mismatches = sorted(set(mismatches))
        for iso in mismatches:
            _add_unique(failures, f"chinaclear_notice_conflict:{role}:{iso}")
        for iso in missing_from_notice:
            _add_unique(failures, f"chinaclear_notice_missing_derived_closure:{role}:{iso}")
        years_out.setdefault(str(y), {}).setdefault("cross_checks", []).append({
            "source": role,
            "type": "chinaclear_settlement_notice_weekday_closures_equal_derived",
            "scope": scope,
            "checked_weekdays": checked_weekdays,
            "derived_weekdays": len(derived_weekdays),
            "mismatches": mismatches,
            "missing_from_notice": missing_from_notice,
            "ok": not mismatches and not missing_from_notice,
        })

    derived_sessions: list[dict[str, Any]] = []
    missing_years: set[int] = set()
    for d in _date_iter(coverage_start, coverage_end):
        y = d.year
        b = basis.get(y)
        if b is None:
            if y not in missing_years:
                missing_years.add(y)
                _add_unique(failures, f"no_official_source_for_year:{y}")
            is_open = False
        else:
            is_open = d.weekday() < 5 and d not in b["closure_dates"]
        derived_sessions.append({
            "date": d.isoformat(), "is_open": is_open,
            "session_type": "full" if is_open else "closed",
        })

    for y in years_needed:
        key = str(y)
        if key not in years_out:
            continue
        days = [s for s in derived_sessions if s["date"].startswith(f"{y}-")]
        years_out[key]["days_in_coverage"] = len(days)
        years_out[key]["open_days"] = sum(1 for s in days if s["is_open"])
        years_out[key]["closed_days"] = sum(1 for s in days if not s["is_open"])
        if years_out[key]["method"] == "state_council_holiday_schedule_plus_exchange_weekend_rule":
            _add_unique(warnings, f"state_council_rule_derived:{y}:no exchange annual closure notice in captured sources; derived from State Council holiday notice under declared exchange weekend/makeup rule")

    open_dates = [s["date"] for s in derived_sessions if s["is_open"]]
    derivation: dict[str, Any] = {
        "rule_version": RULE_VERSION,
        "rules_ref": "derivation_spec.rules",
        "years": years_out,
        "derived_sessions_count": len(derived_sessions),
        "derived_open_days": len(open_dates),
        "derived_closed_days": len(derived_sessions) - len(open_dates),
        "derived_canonical_sha256": canonical_sessions_sha256(derived_sessions),
        "derived_open_dates_sha256": _sha(("\n".join(open_dates) + "\n").encode("utf-8")),
    }
    return {
        "derivation": derivation, "derived_sessions": derived_sessions,
        "failures": failures, "warnings": warnings,
    }


def _analyze(
    area: str, cal_bytes: bytes, cal_obj: Any, raw_sources: list[dict[str, Any]],
) -> dict[str, Any]:
    """核心确定性函数：原始 bytes + 当前 calendar → 源解析/推导/逐日差异/证据边界。"""
    failures: list[str] = []
    warnings: list[str] = []
    cal_sessions, spec = _calendar_sessions(cal_obj, area)
    tolerated_roles = {str(x) for x in (spec.get("tolerated_failure_roles") or [])}
    if cal_sessions is None:
        _add_unique(failures, "calendar_sessions_invalid")
        cal_sessions = []
    try:
        coverage_start = dt.date.fromisoformat(str(spec.get("coverage_start"))[:10])
        coverage_end = dt.date.fromisoformat(str(spec.get("coverage_end"))[:10])
    except Exception:  # noqa: BLE001
        coverage_start = dt.date.fromisoformat(cal_sessions[0]["date"]) if cal_sessions else dt.date(2026, 1, 1)
        coverage_end = dt.date.fromisoformat(cal_sessions[-1]["date"]) if cal_sessions else dt.date(2027, 12, 31)
        _add_unique(failures, "calendar_coverage_invalid")
    if coverage_start > coverage_end:
        _add_unique(failures, "calendar_coverage_invalid")
    declared_urls = [str(u) for u in (spec.get("source_urls") or [])]
    declared_optional = [str(u) for u in (spec.get("optional_source_urls") or [])]
    captured_required = [str(s.get("url") or "") for s in raw_sources if s.get("optional") is not True]
    captured_optional = [str(s.get("url") or "") for s in raw_sources if s.get("optional") is True]
    urls_match = (len(declared_urls) == len(captured_required)
                  and len(set(declared_urls)) == len(declared_urls)
                  and set(declared_urls) == set(captured_required)
                  and len(set(captured_optional)) == len(captured_optional)
                  and set(captured_optional) <= set(declared_optional))
    if not urls_match:
        _add_unique(failures, "calendar_source_urls_mismatch")

    sources_out: list[dict[str, Any]] = []
    parsed_for_derive: list[dict[str, Any]] = []
    for i, item in enumerate(raw_sources):
        url = str(item.get("url") or "")
        kind = str(item.get("kind") or _kind_from_url(url))
        role = str(item.get("role") or f"source_{i}")
        optional = item.get("optional") is True
        failure_tolerated = bool(role in tolerated_roles)
        fetch = dict(item.get("fetch") or {})
        raw = item.get("raw_bytes") or b""
        if not isinstance(raw, (bytes, bytearray)):
            raw = b""
        raw = bytes(raw)
        parse: dict[str, Any]
        if not fetch.get("ok"):
            if optional:
                _add_unique(warnings, f"optional_source_fetch_failed:{role}")
            elif failure_tolerated:
                _add_unique(warnings, f"source_fetch_failed_tolerated:{role}:"
                                      f"{((fetch.get('error') or {}).get('type') if isinstance(fetch.get('error'), Mapping) else '')}")
            else:
                _add_unique(failures, f"source_fetch_failed:{role}")
            parse = {"ok": False, "kind": kind, "error": "fetch_failed"}
        elif not raw:
            if optional:
                _add_unique(warnings, f"optional_source_empty_body:{role}")
            elif failure_tolerated:
                _add_unique(warnings, f"source_empty_body_tolerated:{role}")
            else:
                _add_unique(failures, f"source_empty_body:{role}")
            parse = {"ok": False, "kind": kind, "error": "empty_body"}
        elif _sha(raw) != fetch.get("raw_sha256"):
            _add_unique(failures, f"raw_hash_mismatch:{role}")
            parse = {"ok": False, "kind": kind, "error": "raw_hash_mismatch"}
        else:
            text, text_err = _wire_to_text(raw, str(fetch.get("content_encoding") or ""),
                                           str(fetch.get("content_type") or ""))
            if text is None:
                if optional:
                    _add_unique(warnings, f"optional_source_text_decode_failed:{role}:{text_err}")
                elif failure_tolerated:
                    _add_unique(warnings, f"source_text_decode_failed_tolerated:{role}:{text_err}")
                else:
                    _add_unique(failures, f"text_decode_failed:{role}:{text_err}")
                parse = {"ok": False, "kind": kind, "error": text_err or "text_decode_failed"}
            else:
                parse = _parse_source(kind, text)
                if not parse.get("ok"):
                    if optional:
                        _add_unique(warnings, f"optional_source_parse_failed:{role}:{parse.get('error')}")
                    elif failure_tolerated:
                        _add_unique(warnings, f"source_parse_failed_tolerated:{role}:{parse.get('error')}")
                    else:
                        _add_unique(failures, f"parse_failed:{role}:{parse.get('error')}")
        _is_reused = fetch.get("reused") is True
        if _is_reused:
            _rs = fetch.get("reuse") if isinstance(fetch.get("reuse"), Mapping) else {}
            _add_unique(warnings, f"historical_archive_reuse:{role}:{_rs.get('authorization_id')}:non_fresh_source")
        out_src = {
            "role": role, "kind": kind, "url": url,
            "fetch": fetch, "raw_file": dict(item.get("raw_file") or {}),
            "parse": parse,
            "optional": bool(optional),
            "failure_tolerated": bool(failure_tolerated),
            "provenance": "historical_archive_reuse" if _is_reused else "fresh_http_this_run",
            "provenance_label": (str(fetch.get("provenance_label") or "历史真实留档复用（非本轮新抓取）")
                                 if _is_reused else "本轮真实 HTTP 抓取"),
        }
        sources_out.append(out_src)
        parsed_for_derive.append(out_src)

    derived = _derive(parsed_for_derive, coverage_start, coverage_end)
    for f in derived["failures"]:
        _add_unique(failures, f)
    for w in derived["warnings"]:
        _add_unique(warnings, w)
    derived_sessions = derived["derived_sessions"]

    # 逐日比对 market_calendar
    cal_map = {s["date"]: s for s in cal_sessions}
    der_map = {s["date"]: s for s in derived_sessions}
    diffs: list[dict[str, Any]] = []
    for d in sorted(set(cal_map) | set(der_map)):
        c = cal_map.get(d)
        x = der_map.get(d)
        if c is None:
            diffs.append({"date": d, "type": "missing_in_calendar", "derived_is_open": x["is_open"]})
        elif x is None:
            diffs.append({"date": d, "type": "missing_in_derivation", "calendar_is_open": c["is_open"]})
        elif bool(c["is_open"]) != bool(x["is_open"]) or c["session_type"] != x["session_type"]:
            diffs.append({
                "date": d, "type": "state_mismatch",
                "calendar_is_open": c["is_open"], "derived_is_open": x["is_open"],
                "calendar_session_type": c["session_type"], "derived_session_type": x["session_type"],
            })
    if cal_sessions and (cal_sessions[0]["date"] != coverage_start.isoformat()
                         or cal_sessions[-1]["date"] != coverage_end.isoformat()):
        _add_unique(failures, "calendar_coverage_mismatch")
    cal_canon = canonical_sessions_sha256(cal_sessions)
    der_canon = derived["derivation"]["derived_canonical_sha256"]
    match = (len(diffs) == 0 and len(cal_sessions) == len(derived_sessions))
    if not match:
        _add_unique(failures, f"calendar_differs_from_derivation:{len(diffs)}")
    comparison: dict[str, Any] = {
        "coverage_start": coverage_start.isoformat(),
        "coverage_end": coverage_end.isoformat(),
        "calendar_session_count": len(cal_sessions),
        "derived_session_count": len(derived_sessions),
        "match": match,
        "difference_count": len(diffs),
        "differences": diffs[:MAX_DIFFERENCES],
        "differences_truncated": len(diffs) > MAX_DIFFERENCES,
        "calendar_canonical_sha256": cal_canon,
        "derived_canonical_sha256": der_canon,
        "calendar_generated_at": cal_obj.get("generated_at") if isinstance(cal_obj, dict) else None,
        "calendar_source": spec.get("source"),
        "calendar_source_urls": declared_urls,
        "calendar_official_verified_years": _ints(spec.get("official_verified_years")),
        "calendar_description": cal_obj.get("description") if isinstance(cal_obj, dict) else None,
    }

    years_out = derived["derivation"]["years"]
    exchange_years = sorted(int(y) for y, v in years_out.items()
                            if v.get("method") == "exchange_annual_closure_schedule")
    state_years = sorted(int(y) for y, v in years_out.items()
                         if v.get("method") == "state_council_holiday_schedule_plus_exchange_weekend_rule")
    partial_years = sorted({int(s["parse"]["year"]) for s in sources_out
                            if s["parse"].get("ok") and s["parse"].get("kind") == "szse_closure_notice"
                            and s["parse"].get("year")})
    csrc_years = sorted({int(s["parse"]["year"]) for s in sources_out
                         if s["parse"].get("ok") and s["parse"].get("kind") == "csrc_holiday_notice"
                         and s["parse"].get("year")})
    csrc_used_years = sorted(int(y) for y, v in years_out.items()
                             if v.get("method") == "csrc_annual_holiday_schedule")
    chinaclear_years = sorted({int(s["parse"]["year"]) for s in sources_out
                               if s["parse"].get("ok") and s["parse"].get("kind") == "chinaclear_settlement_notice"
                               and s["parse"].get("year")})
    claimed = _ints(spec.get("official_verified_years"))
    missing_exchange = [y for y in claimed if y not in exchange_years]
    for y in missing_exchange:
        _add_unique(warnings, f"exchange_annual_notice_missing_for_claimed_year:{y}:{years_out.get(str(y), {}).get('method', 'no_basis')}")
    reused_evidence: list[dict[str, Any]] = []
    for _s in sources_out:
        _f = _s.get("fetch") if isinstance(_s.get("fetch"), Mapping) else {}
        if _f.get("reused") is not True:
            continue
        _r = _f.get("reuse") if isinstance(_f.get("reuse"), Mapping) else {}
        _o = _r.get("original_fetch") if isinstance(_r.get("original_fetch"), Mapping) else {}
        reused_evidence.append({
            "role": _s.get("role"), "url": _s.get("url"),
            "label": "历史真实留档复用（非本轮新抓取）",
            "fresh": False, "reused": True,
            "authorization_id": _r.get("authorization_id"),
            "authorized_by": _r.get("authorized_by"),
            "authorized_at": _r.get("authorized_at"),
            "use_scope": dict(_r.get("use_scope") or {}) if isinstance(_r.get("use_scope"), Mapping) else {},
            "original_txn_id": _o.get("txn_id"),
            "original_raw_path": _o.get("raw_path"),
            "original_fetched_at": _o.get("started_at"),
            "raw_sha256": _f.get("raw_sha256"),
        })
    registry = [r for r in (spec.get("official_source_registry") or []) if isinstance(r, Mapping)]
    declared_unavailable = [{
        "role": str(r.get("role") or ""),
        "url": r.get("url"),
        "status": str(r.get("status") or ""),
        "reason": str(r.get("reason") or ""),
        "official_title": r.get("official_title"),
        "document_number": r.get("document_number"),
    } for r in registry if not r.get("url") or str(r.get("status") or "").startswith("official_url_")]
    configured_roles = [str(s.get("role") or "") for s in sources_out]
    failed_sources = [{
        "role": str(s.get("role") or ""),
        "http_status": (s.get("fetch") or {}).get("http_status"),
        "ok": bool((s.get("fetch") or {}).get("ok")),
        "reused": bool((s.get("fetch") or {}).get("reused")),
        "failure_tolerated": bool(s.get("failure_tolerated")),
        "attempts": (s.get("fetch") or {}).get("attempts"),
        "error_type": (((s.get("fetch") or {}).get("error") or {}).get("type")
                       if isinstance((s.get("fetch") or {}).get("error"), Mapping) else ""),
    } for s in sources_out if not (s.get("fetch") or {}).get("ok")
        or (s.get("fetch") or {}).get("reused") is True]
    evidence: dict[str, Any] = {
        "claimed_official_verified_years": claimed,
        "exchange_annual_notice_years": exchange_years,
        "state_council_rule_derived_years": state_years,
        "exchange_partial_notice_years": partial_years,
        "csrc_annual_notice_years": csrc_years,
        "csrc_annual_notice_used_years": csrc_used_years,
        "chinaclear_notice_years": chinaclear_years,
        "chinaclear_notice_usage": "official_text_cross_check_only_not_full_year_trading_sequence",
        "configured_official_source_roles": configured_roles,
        "official_source_registry": registry,
        "declared_unavailable_official_sources": declared_unavailable,
        "tolerated_failure_roles": sorted(tolerated_roles),
        "failed_or_reused_sources": failed_sources,
        "exchange_annual_notice_covers_claimed_years": len(missing_exchange) == 0,
        "missing_exchange_annual_notice_for_claimed_years": missing_exchange,
        "disclosure": (
            "交易所年度休市公告逐条覆盖的年份见 exchange_annual_notice_years；其余年份由国务院办公厅"
            "节假日安排通知 + 显式周末/调休规则推导（state_council_rule_derived_years），"
            "不能称为“交易所休市公告已逐条核验”。中国结算 2026 年节假日休市期间证券资金清算交收安排通知"
            "只列出节假日休市区间及配套交收安排，不是全年逐日交易日序列，仅用于官方原文交叉核对"
            "（其区间内工作日休市集合与上交所年度安排 2026 年工作日休市集合一致）；"
            "深交所休市通知与上交所年度安排、中国证监会年度放假和休市安排通知、中国结算通知同为配置"
            "官方来源：每次运行都真实尝试深交所并保留成功/失败尝试；深交所不可达时由其他官方来源"
            "补足（其公告只覆盖部分节日，失败不阻断已由其他官方来源完成并校验的日历推导；"
            "失败尝试仍记录在 sources/attempts 与 P1a 回执中）。证监会通知如已配置真实官方 URL "
            "并抓取成功则纳入官方原文核对/推导；未找到官方原文时只在配置注册表声明并记录原因，"
            "绝不以二手公告冒充证监会原文。"
            "来源优先级：官方交易所/证监会/中国结算原文 ＞ 东方财富/同花顺核对。"
            "historical_archive_reuse 列出经用户持续授权（可重复使用、不消费、不自动失效）、"
            "且原始字节 SHA-256 已逐条复核的历史真实留档复用来源；它们不是本轮新抓取，fresh=false。"
        ),
        "historical_archive_reuse": reused_evidence,
    }
    return {
        "sources": sources_out,
        "derivation": derived["derivation"],
        "comparison": comparison,
        "evidence": evidence,
        "failures": failures,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# build：从 capture 归档生成 report + 报告旁 raw 归档
# ---------------------------------------------------------------------------

def _copy_bundle(src_arc: pathlib.Path, dst_arc: pathlib.Path, capture: Mapping[str, Any],
                 raw_sources: list[dict[str, Any]]) -> None:
    dst_arc.mkdir(parents=True, exist_ok=True)
    (dst_arc / RAW_DIRNAME).mkdir(parents=True, exist_ok=True)
    (dst_arc / TEXT_DIRNAME).mkdir(parents=True, exist_ok=True)
    for _extra in (CAPTURE_FILENAME, "historical_archive_reuse_authorization.json"):
        try:
            if (src_arc / _extra).is_file() and (src_arc / _extra).resolve() != (dst_arc / _extra).resolve():
                _atomic_write(dst_arc / _extra, (src_arc / _extra).read_bytes())
        except OSError:
            pass
    for item in raw_sources:
        name = str((item.get("raw_file") or {}).get("name") or "")
        raw = item.get("raw_bytes") or b""
        if name and raw:
            target = dst_arc / RAW_DIRNAME / name
            if not target.is_file() or target.read_bytes() != raw:
                _atomic_write(target, raw)
    for s in capture.get("sources") or []:
        tf = s.get("text_file")
        if isinstance(tf, dict) and tf.get("name"):
            sp = src_arc / TEXT_DIRNAME / str(tf["name"])
            dp = dst_arc / TEXT_DIRNAME / str(tf["name"])
            if sp.is_file() and not dp.is_file():
                _atomic_write(dp, sp.read_bytes())


def build_calendar_provenance(
    calendar_path: Any = None,
    report_path: Any = None,
    trace_dir: Any = None,
    *,
    area: str = "cn",
    archive_dir: Any = None,
    capture: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """从 capture 归档（默认 ``<trace_dir>/calendar_sources``）生成 provenance report。

    不联网；若给了 ``report_path`` 则写报告并把 raw/文本归档镜像到
    ``<report_dir>/calendar_sources``，使离线 ``verify_calendar_provenance`` 可复核。
    """
    cal_path = _resolve_calendar_path(calendar_path)
    cal_bytes = cal_path.read_bytes()
    cal_obj = json.loads(cal_bytes.decode("utf-8"))
    if capture is None:
        if archive_dir is None:
            if trace_dir is None:
                raise ValueError("build_calendar_provenance requires archive_dir, trace_dir or capture")
            archive_dir = pathlib.Path(trace_dir) / ARCHIVE_DIRNAME
        arc = pathlib.Path(archive_dir).expanduser().resolve()
        cap_path = arc / CAPTURE_FILENAME
        if not cap_path.is_file():
            raise FileNotFoundError(f"capture manifest not found: {cap_path}")
        capture = json.loads(cap_path.read_text(encoding="utf-8"))
    else:
        arc = pathlib.Path(archive_dir).expanduser().resolve() if archive_dir is not None else None
        if arc is None and capture.get("archive_dir"):
            arc = pathlib.Path(str(capture["archive_dir"])).expanduser().resolve()

    raw_sources: list[dict[str, Any]] = []
    for item in capture.get("sources") or []:
        rf = dict(item.get("raw_file") or {})
        name = str(rf.get("name") or "")
        raw = b""
        if arc is not None and name:
            rp = arc / RAW_DIRNAME / name
            if rp.is_file():
                raw = rp.read_bytes()
        raw_sources.append({
            "role": item.get("role"), "kind": item.get("kind"), "url": item.get("url"),
            "fetch": item.get("fetch"), "raw_file": rf, "raw_bytes": raw,
            "optional": bool(item.get("optional")),
        })
    analysis = _analyze(area, cal_bytes, cal_obj, raw_sources)
    failures = list(analysis["failures"])
    warnings = list(analysis["warnings"])
    if arc is None:
        _add_unique(failures, "archive_dir_unresolved")
    else:
        for s in raw_sources:
            rf = s.get("raw_file") or {}
            if not rf:
                continue
            if not s.get("raw_bytes"):
                _add_unique(failures, f"archive_missing:{s['role']}")
            elif _sha(s["raw_bytes"]) != rf.get("sha256"):
                _add_unique(failures, f"archive_hash_mismatch:{s['role']}")
        if capture.get("calendar_file_sha256") and capture["calendar_file_sha256"] != _sha(cal_bytes):
            _add_unique(failures, "capture_calendar_changed_since_capture")
        # 历史留档复用：build 阶段也独立核对授权副本 + 原始字节哈希/历史事务，
        # 未授权/哈希不符时报告 verification.verified 直接为 False。
        for _src in analysis["sources"]:
            _sf = _src.get("fetch") if isinstance(_src.get("fetch"), Mapping) else {}
            if _sf.get("reused") is not True:
                continue
            try:
                import historical_archive_reuse as _HAR
                _rf, _rw, _ = _HAR.verify_calendar_source_reuse(
                    _src, bundle_dir=arc, root=cal_path.parent)
                for _x in _rf:
                    _add_unique(failures, _x)
                for _x in _rw:
                    _add_unique(warnings, _x)
            except Exception as _reuse_exc:  # noqa: BLE001
                _add_unique(failures, f"reuse_verification_exception:{type(_reuse_exc).__name__}")

    comp = analysis["comparison"]
    report: dict[str, Any] = {
        "schema": SCHEMA,
        "report_kind": "official_calendar_provenance",
        "generated_at": _utc_now(),
        "area": area,
        "rule_version": RULE_VERSION,
        "parser_version": PARSER_VERSION,
        "calendar_path": _calendar_label(cal_path),
        "calendar_file_sha256": _sha(cal_bytes),
        "calendar_canonical_sha256": comp["calendar_canonical_sha256"],
        "calendar_generated_at": comp["calendar_generated_at"],
        "calendar_source": comp["calendar_source"],
        "calendar_source_urls": comp["calendar_source_urls"],
        "calendar_official_verified_years": comp["calendar_official_verified_years"],
        "sources": analysis["sources"],
        "derivation_spec": DERIVATION_SPEC,
        "derivation": analysis["derivation"],
        "comparison": comp,
        "evidence": analysis["evidence"],
        "verification": {
            "verified": not failures,
            "failures": failures,
            "warnings": warnings,
            "verified_at": _utc_now(),
        },
        "archive": {
            "dir": ARCHIVE_DIRNAME, "raw_dir": RAW_DIRNAME,
            "text_dir": TEXT_DIRNAME, "capture": CAPTURE_FILENAME,
        },
        "capture": {
            "captured_at": capture.get("captured_at"),
            "trace_dir": capture.get("trace_dir"),
            "timeout_seconds": capture.get("timeout_seconds"),
            "source_urls": capture.get("source_urls"),
            "optional_source_urls": capture.get("optional_source_urls"),
            "reuse_authorization": capture.get("reuse_authorization"),
        },
    }
    if report_path is not None:
        report_path = pathlib.Path(report_path).expanduser().resolve()
        bundle = report_path.parent / ARCHIVE_DIRNAME
        if arc is not None:
            _copy_bundle(arc, bundle, capture, raw_sources)
        else:
            bundle.mkdir(parents=True, exist_ok=True)
        report["archive"]["dir"] = ARCHIVE_DIRNAME
    else:
        report["archive"]["dir"] = str(arc) if arc is not None else ""
    report["canonical_payload_sha256"] = _sha(_canon(report))
    if report_path is not None:
        _write_json(report_path, report)
    return report


def public_optional_sources(cal_report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """可选来源（如深交所）的确定性摘要：如实记录成功/失败，但不计入必需源覆盖。"""
    out: list[dict[str, Any]] = []
    for s in (cal_report.get("sources") if isinstance(cal_report, Mapping) else []) or []:
        if not isinstance(s, Mapping) or s.get("optional") is not True:
            continue
        f = s.get("fetch") if isinstance(s.get("fetch"), Mapping) else {}
        err = f.get("error") if isinstance(f.get("error"), Mapping) else {}
        out.append({
            "role": str(s.get("role") or ""),
            "url": str(s.get("url") or ""),
            "optional": True,
            "ok": bool(f.get("ok")),
            "http_status": f.get("http_status"),
            "error_type": str(err.get("type") or ""),
            "raw_sha256": f.get("raw_sha256"),
            "reused": f.get("reused") is True,
        })
    return out


def public_tolerated_sources(cal_report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """配置为必需尝试但允许在其它官方来源补足时失败的官方来源摘要。

    与 legacy ``optional_source_urls`` 不同：这些来源在 ``source_urls`` 中、每次
    运行真实尝试，失败时保留 attempts/HTTP 状态/错误并进入 P1a 覆盖审计；仅当
    其余官方来源已经完整推导并通过逐日校验时才不阻断。"""
    out: list[dict[str, Any]] = []
    for s in (cal_report.get("sources") if isinstance(cal_report, Mapping) else []) or []:
        if not isinstance(s, Mapping) or s.get("failure_tolerated") is not True:
            continue
        if s.get("optional") is True:
            continue
        f = s.get("fetch") if isinstance(s.get("fetch"), Mapping) else {}
        err = f.get("error") if isinstance(f.get("error"), Mapping) else {}
        out.append({
            "role": str(s.get("role") or ""),
            "url": str(s.get("url") or ""),
            "optional": False,
            "failure_tolerated": True,
            "ok": bool(f.get("ok")),
            "http_status": f.get("http_status"),
            "error_type": str(err.get("type") or ""),
            "raw_sha256": f.get("raw_sha256"),
            "reused": f.get("reused") is True,
            "attempts": f.get("attempts"),
        })
    return out


# ---------------------------------------------------------------------------
# verify：离线 fail-closed 复核
# ---------------------------------------------------------------------------

def _report_bundle_dir(report: Mapping[str, Any], report_path: pathlib.Path) -> pathlib.Path | None:
    arc = report.get("archive") if isinstance(report.get("archive"), Mapping) else {}
    d = str(arc.get("dir") or ARCHIVE_DIRNAME)
    if not d:
        return None
    p = pathlib.Path(d)
    return p if p.is_absolute() else (report_path.parent / p)


def _trace_binding_check(txs: list[dict[str, Any]], trace_dir: pathlib.Path, src: Mapping[str, Any],
                         fetched_raw_sha: str) -> tuple[list[str], dict[str, Any]]:
    """核对报告 pin 的源在 trace 中的最新事务；返回 (failures, binding summary)。"""
    fails: list[str] = []
    role = str(src.get("role") or "")
    url = str(src.get("url") or "")
    matches = _txns_for_url(txs, url)
    binding: dict[str, Any] = {"role": role, "url": url, "total_transactions": len(matches), "found": bool(matches)}
    if not matches:
        fails.append(f"trace_binding_missing:{role}")
        return fails, binding
    latest = matches[-1]
    binding.update(_trace_summary(latest))
    binding["attempt_index"] = latest.get("attempt_index")
    if not _txn_ok(latest):
        fails.append(f"trace_latest_fetch_failed:{role}:http_status={latest.get('http_status')}")
    elif latest.get("raw_response_sha256") != fetched_raw_sha:
        fails.append(f"trace_hash_changed:{role}")
    elif not latest.get("raw_path"):
        fails.append(f"trace_raw_missing:{role}")
    else:
        rp = trace_dir / str(latest["raw_path"])
        if not rp.is_file():
            fails.append(f"trace_raw_missing:{role}")
        else:
            stored = rp.read_bytes()
            stored_sha = _sha(stored)
            if latest.get("raw_redacted"):
                expect = str(latest.get("raw_stored_sha256") or "")
                if expect and stored_sha != expect:
                    fails.append(f"trace_raw_hash_mismatch:{role}")
                elif stored_sha != fetched_raw_sha and not expect:
                    fails.append(f"trace_raw_hash_mismatch:{role}")
            elif stored_sha != fetched_raw_sha:
                fails.append(f"trace_raw_hash_mismatch:{role}")
    return fails, binding


def verify_calendar_provenance(
    calendar_path: Any = None,
    report_path: Any = None,
    trace_dir: Any = None,
    *,
    area: str | None = None,
) -> dict[str, Any]:
    """不联网复核 calendar ↔ provenance report ↔ 原始源归档/trace。

    返回 verification 结果 dict：``verified``（bool）、``failures``、``warnings``、
    差异、canonical hash、trace 绑定、以及完整 ``report``。任何异常证据都只会让
    verified=False（fail-closed），不会把失败当成功。
    """
    checked_at = _utc_now()
    cal_path = _resolve_calendar_path(calendar_path)
    if report_path is None:
        report_path = cal_path.parent / REPORT_FILENAME
    report_path = pathlib.Path(report_path).expanduser().resolve()
    failures: list[str] = []
    warnings: list[str] = []
    result: dict[str, Any] = {
        "schema": VERIFY_SCHEMA,
        "checked_at": checked_at,
        "verified": False,
        "status": "unverified",
        "failures": failures,
        "warnings": warnings,
        "report_path": str(report_path),
        "trace_dir": str(pathlib.Path(trace_dir).expanduser().resolve()) if trace_dir is not None else None,
        "calendar_path": str(cal_path),
        "report": None,
    }

    def _finish() -> dict[str, Any]:
        for w in warnings:
            _add_unique(result["warnings"], w)
        result["verified"] = not failures
        result["status"] = "verified" if result["verified"] else "unverified"
        return result

    if not report_path.is_file():
        _add_unique(failures, "report_missing")
        return _finish()
    report_bytes = report_path.read_bytes()
    result["report_file_sha256"] = _sha(report_bytes)
    try:
        report = json.loads(report_bytes.decode("utf-8"))
    except Exception:  # noqa: BLE001
        _add_unique(failures, "report_invalid_json")
        return _finish()
    if not isinstance(report, dict):
        _add_unique(failures, "report_not_object")
        return _finish()
    result["report"] = report
    if report.get("schema") != SCHEMA:
        _add_unique(failures, "report_schema_mismatch")
        return _finish()
    body = {k: v for k, v in report.items() if k != "canonical_payload_sha256"}
    if report.get("canonical_payload_sha256") != _sha(_canon(body)):
        _add_unique(failures, "report_hash_mismatch")
    if report.get("rule_version") != RULE_VERSION:
        _add_unique(failures, "rule_version_mismatch")
    if report.get("parser_version") != PARSER_VERSION:
        _add_unique(failures, "parser_version_mismatch")
    if failures:
        # 版本不确定/报告被改时不强行用当前解析器解释旧报告。
        return _finish()

    stored_v = report.get("verification") if isinstance(report.get("verification"), Mapping) else {}
    stored_failures = [str(x) for x in (stored_v.get("failures") or [])]
    for f in stored_failures:
        _add_unique(failures, f)
    if stored_v.get("verified") is not True and not stored_failures:
        _add_unique(failures, "report_build_not_verified")
    for w in stored_v.get("warnings") or []:
        _add_unique(warnings, str(w))

    if not cal_path.is_file():
        _add_unique(failures, "calendar_missing")
        return _finish()
    cal_bytes = cal_path.read_bytes()
    result["calendar_file_sha256"] = _sha(cal_bytes)
    if _sha(cal_bytes) != report.get("calendar_file_sha256"):
        _add_unique(failures, "calendar_file_changed")
    try:
        cal_obj = json.loads(cal_bytes.decode("utf-8"))
    except Exception:  # noqa: BLE001
        _add_unique(failures, "calendar_invalid_json")
        return _finish()
    use_area = area or str(report.get("area") or "cn")
    cal_sessions, _spec = _calendar_sessions(cal_obj, use_area)
    if cal_sessions is None:
        _add_unique(failures, "calendar_sessions_invalid")
        return _finish()
    cur_canon = canonical_sessions_sha256(cal_sessions)
    result["calendar_canonical_sha256"] = cur_canon
    if cur_canon != report.get("calendar_canonical_sha256"):
        _add_unique(failures, "calendar_sessions_changed")

    report_sources = report.get("sources") if isinstance(report.get("sources"), list) else []
    if not report_sources:
        _add_unique(failures, "report_sources_missing")
        return _finish()
    txs: list[dict[str, Any]] = []
    trace_path: pathlib.Path | None = None
    if trace_dir is not None:
        trace_path = pathlib.Path(trace_dir).expanduser().resolve()
        txs = _read_trace_transactions(trace_path)
    bundle = _report_bundle_dir(report, report_path)
    raw_sources: list[dict[str, Any]] = []
    bindings: list[dict[str, Any]] = []
    src_summaries: list[dict[str, Any]] = []
    reused_summaries: list[dict[str, Any]] = []
    result["reused_sources"] = reused_summaries
    for item in report_sources:
        if not isinstance(item, dict):
            _add_unique(failures, "report_source_not_object")
            continue
        role = str(item.get("role") or "")
        url = str(item.get("url") or "")
        optional = item.get("optional") is True
        failure_tolerated = item.get("failure_tolerated") is True
        fetch = item.get("fetch") if isinstance(item.get("fetch"), Mapping) else {}
        fetched_sha = str(fetch.get("raw_sha256") or "")
        rf = item.get("raw_file") if isinstance(item.get("raw_file"), Mapping) else {}
        name = str(rf.get("name") or "")
        if not fetch.get("ok") and not optional and not failure_tolerated:
            _add_unique(failures, f"source_fetch_failed:{role}")
        raw = b""
        raw_from = ""
        arch_raw = b""
        if bundle is not None and name:
            ap = bundle / RAW_DIRNAME / name
            if ap.is_file():
                arch_raw = ap.read_bytes()
        _is_reused = bool(fetch.get("reused") is True
                          or fetch.get("transport") == "historical_archive_reuse")
        if (optional or failure_tolerated) and not fetch.get("ok"):
            # optional(legacy)/必需尝试但允许由其他官方来源补足的来源失败不硬卡；
            # 如实记录 trace/归档中已有的失败尝试（不放宽必需成功源）。
            if trace_path is not None:
                _matches = _txns_for_url(txs, url)
                _bind: dict[str, Any] = {"role": role, "url": url, "optional": bool(optional),
                                         "failure_tolerated": bool(failure_tolerated),
                                         "found": bool(_matches), "fetch_ok": False}
                if _matches:
                    _bind.update(_trace_summary(_matches[-1]))
                bindings.append(_bind)
            if arch_raw:
                raw = arch_raw
                raw_from = ("optional_failed_archive" if optional else "tolerated_failed_archive")
                if _sha(raw) != fetched_sha:
                    _add_unique(failures, f"raw_hash_mismatch:{role}")
        elif _is_reused:
            # 历史留档复用：绝不要求本轮 trace 有新的 HTTP200；独立核对显式
            # 授权快照（含随报告归档的授权副本）+ 历史原始字节 SHA-256 +
            # 历史事务（若原始 trace 在当前 root 可读）。其余来源仍走原严格路径。
            try:
                import historical_archive_reuse as _HAR
                rfails, rwarns, rsummary = _HAR.verify_calendar_source_reuse(
                    item, bundle_dir=bundle, root=cal_path.parent)
                for f in rfails:
                    _add_unique(failures, f)
                for w in rwarns:
                    _add_unique(warnings, w)
            except Exception as exc:  # noqa: BLE001
                rsummary = {"role": role, "url": url, "reused": True, "fresh": False}
                _add_unique(failures, f"reuse_verification_exception:{role}:{type(exc).__name__}")
            if not arch_raw:
                _add_unique(failures, f"archive_missing:{role}")
            else:
                raw = arch_raw
                raw_from = "authorized_archive_reuse"
                if _sha(raw) != fetched_sha:
                    _add_unique(failures, f"raw_hash_mismatch:{role}")
                if len(raw) != int(fetch.get("wire_bytes") or 0):
                    _add_unique(failures, f"archive_bytes_mismatch:{role}")
            binding = {"role": role, "url": url, "reused": True, "fresh": False,
                       "raw_source": raw_from, "raw_bytes": len(raw),
                       "current_trace_binding_skipped": True,
                       **({k: v for k, v in rsummary.items() if k not in ("role", "url")})}
            bindings.append(binding)
            if rsummary:
                reused_summaries.append(dict(rsummary))
        elif trace_path is not None:
            tfails, binding = _trace_binding_check(txs, trace_path, item, fetched_sha)
            for f in tfails:
                _add_unique(failures, f)
            bindings.append(binding)
            # trace 最新成功且 hash==pin 时可用 trace raw 做重新解析；否则退回归档（仅用于诊断，verified 已 False）
            latest_path = binding.get("raw_path")
            use_trace_raw = (binding.get("found") and _txn_ok(binding) and binding.get("raw_response_sha256") == fetched_sha
                             and not binding.get("raw_redacted") and latest_path)
            if use_trace_raw:
                tp = trace_path / str(latest_path)
                if tp.is_file():
                    raw = tp.read_bytes()
                    raw_from = "trace"
                    if _sha(raw) != fetched_sha:
                        _add_unique(failures, f"trace_raw_hash_mismatch:{role}")
            if not raw and arch_raw:
                raw = arch_raw
                raw_from = "archive"
                if _sha(raw) != fetched_sha:
                    _add_unique(failures, f"raw_hash_mismatch:{role}")
            if arch_raw and _sha(arch_raw) != fetched_sha:
                _add_unique(failures, f"archive_hash_mismatch:{role}")
        else:
            if not arch_raw:
                _add_unique(failures, f"archive_missing:{role}")
            else:
                raw = arch_raw
                raw_from = "archive"
                if _sha(raw) != fetched_sha:
                    _add_unique(failures, f"raw_hash_mismatch:{role}")
        if not fetched_sha:
            _add_unique(failures, f"source_raw_sha_missing:{role}")
        raw_sources.append({
            "role": role, "kind": item.get("kind"), "url": url,
            "fetch": dict(fetch), "raw_file": dict(rf), "raw_bytes": raw,
            "optional": bool(optional),
            "failure_tolerated": bool(failure_tolerated),
        })
        src_summaries.append({
            "role": role, "url": url, "fetch_ok": bool(fetch.get("ok")),
            "optional": bool(optional),
            "failure_tolerated": bool(failure_tolerated),
            "http_status": fetch.get("http_status"), "raw_sha256": fetched_sha,
            "wire_bytes": fetch.get("wire_bytes"), "raw_source": raw_from,
            "reused": _is_reused, "fresh": not _is_reused,
            "provenance_label": fetch.get("provenance_label") if _is_reused else "本轮真实 HTTP 抓取",
            **({"http_status_origin": fetch.get("http_status_origin"),
                "authorized_by": ((fetch.get("reuse") or {}).get("authorized_by")),
                "authorized_at": ((fetch.get("reuse") or {}).get("authorized_at")),
                "authorization_id": ((fetch.get("reuse") or {}).get("authorization_id")),
                "original_txn_id": (((fetch.get("reuse") or {}).get("original_fetch") or {}).get("txn_id")),
                "original_fetched_at": (((fetch.get("reuse") or {}).get("original_fetch") or {}).get("started_at")),
                "original_trace_verified": (rsummary or {}).get("original_trace_verified")}
               if _is_reused else {}),
        })

    rebuilt = _analyze(use_area, cal_bytes, cal_obj, raw_sources)
    for f in rebuilt["failures"]:
        _add_unique(failures, f)
    for w in rebuilt["warnings"]:
        _add_unique(warnings, w)
    comp = rebuilt["comparison"]
    result["derived_canonical_sha256"] = rebuilt["derivation"]["derived_canonical_sha256"]
    result["derived_open_dates_sha256"] = rebuilt["derivation"]["derived_open_dates_sha256"]
    result["difference_count"] = comp["difference_count"]
    result["differences"] = comp["differences"]
    result["evidence"] = rebuilt["evidence"]
    result["sources"] = src_summaries
    result["trace_bindings"] = bindings
    if trace_path is not None:
        result["trace_transaction_count"] = len(txs)

    stored_sources = report.get("sources") or []
    for i, src in enumerate(rebuilt["sources"]):
        stored = stored_sources[i] if i < len(stored_sources) and isinstance(stored_sources[i], dict) else {}
        if _canon(src.get("parse")) != _canon(stored.get("parse")):
            _add_unique(failures, f"report_parse_mismatch:{src.get('role')}")
    if _canon(rebuilt["derivation"]) != _canon(report.get("derivation")):
        _add_unique(failures, "report_derivation_mismatch")
    if _canon(rebuilt["comparison"]) != _canon(report.get("comparison")):
        _add_unique(failures, "report_comparison_mismatch")
    if _canon(rebuilt["evidence"]) != _canon(report.get("evidence")):
        _add_unique(failures, "report_evidence_mismatch")
    if not comp.get("match"):
        _add_unique(failures, f"calendar_differs_from_derivation:{comp.get('difference_count')}")
    if comp.get("calendar_canonical_sha256") != report.get("calendar_canonical_sha256") or cur_canon != comp.get("calendar_canonical_sha256"):
        _add_unique(failures, "calendar_canonical_hash_mismatch")
    if (report.get("derivation") or {}).get("derived_canonical_sha256") != report.get("calendar_canonical_sha256"):
        _add_unique(failures, "report_hash_chain_mismatch")
    return _finish()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="v465 official calendar provenance: capture / build / verify")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_cap = sub.add_parser("capture", help="真实抓取 calendar source_urls 并落盘 raw")
    p_cap.add_argument("--calendar", default=None)
    p_cap.add_argument("--trace-dir", default=None)
    p_cap.add_argument("--archive-dir", default=None)
    p_cap.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)

    p_build = sub.add_parser("build", help="从 capture 归档生成 provenance report")
    p_build.add_argument("--calendar", default=None)
    p_build.add_argument("--trace-dir", default=None)
    p_build.add_argument("--archive-dir", default=None)
    p_build.add_argument("--report", required=True)

    p_verify = sub.add_parser("verify", help="离线核验 report ↔ calendar ↔ raw/trace")
    p_verify.add_argument("--calendar", default=None)
    p_verify.add_argument("--report", default=None)
    p_verify.add_argument("--trace-dir", default=None)

    args = parser.parse_args(argv)
    if args.cmd == "capture":
        cap = capture_calendar_sources(trace_dir=args.trace_dir, timeout=args.timeout,
                                       calendar_path=args.calendar, archive_dir=args.archive_dir)
        ok = all(bool((s.get("fetch") or {}).get("ok")) for s in cap.get("sources") or [])
        print(json.dumps({"schema": cap["schema"], "archive_dir": cap["archive_dir"],
                          "sources": [{"role": s["role"], "url": s["url"],
                                       "ok": (s.get("fetch") or {}).get("ok"),
                                       "http_status": (s.get("fetch") or {}).get("http_status"),
                                       "raw_sha256": (s.get("fetch") or {}).get("raw_sha256"),
                                       "wire_bytes": (s.get("fetch") or {}).get("wire_bytes"),
                                       "error": (s.get("fetch") or {}).get("error")}
                                      for s in cap.get("sources") or []]},
                         ensure_ascii=False, indent=1))
        return 0 if ok else 2
    if args.cmd == "build":
        rep = build_calendar_provenance(calendar_path=args.calendar, report_path=args.report,
                                        trace_dir=args.trace_dir, archive_dir=args.archive_dir)
        print(json.dumps({"schema": rep["schema"], "verified": rep["verification"]["verified"],
                          "failures": rep["verification"]["failures"],
                          "warnings": rep["verification"]["warnings"],
                          "calendar_canonical_sha256": rep["calendar_canonical_sha256"],
                          "derived_canonical_sha256": rep["derivation"]["derived_canonical_sha256"],
                          "difference_count": rep["comparison"]["difference_count"],
                          "report": str(pathlib.Path(args.report).resolve())},
                         ensure_ascii=False, indent=1))
        return 0 if rep["verification"]["verified"] else 2
    if args.cmd == "verify":
        res = verify_calendar_provenance(calendar_path=args.calendar, report_path=args.report,
                                         trace_dir=args.trace_dir)
        out = {k: v for k, v in res.items() if k != "report"}
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0 if res.get("verified") else 2
    return 1


if __name__ == "__main__":
    try:
        import config as _config
        _config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(_main())
