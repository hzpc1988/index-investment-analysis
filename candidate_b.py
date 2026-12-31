# -*- coding: utf-8 -*-
"""v450 P1b-0/P1b-2：独立候选 B 源（指数公司/基金管理人产品表）与 PIT 装载。

P1b-0 可行性闸门未达标（没有可核验的独立 B 源）时，本模块返回 ``available=False``：
候选 A 单源空结果不得判 ``no_etf_listed``，只能 ``candidate_unverified``（资料不全）。
若部署方提供独立产品表快照 ``cache/candidate_b/<area>.json``（记录来源、抓取时间、
条款/覆盖率与逐指数基金映射），才可用于 A∪B 并集、unmapped 与历史 PIT 过滤。
本模块只读本地冻结/缓存数据，不联网、不编造来源。
"""
from __future__ import annotations

import datetime as dt
import collections
from concurrent.futures import ThreadPoolExecutor, as_completed
import gzip
import hashlib
import html
import json
import pathlib
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import config
import source_rules

CACHE_DIR = config.CACHE_DIR / "candidate_b"
SCHEMA = "iia-candidate-b/1"
SSE_URL = "https://query.sse.com.cn/commonSoaQuery.do"
SZSE_URL = "https://www.szse.cn/api/report/ShowReport/data"
SZSE_HTTP_URL = "http://www.szse.cn/api/report/ShowReport/data"
SSE_REFERER = "https://www.sse.com.cn/assortment/fund/etf/list/"
SZSE_REFERER = "https://fund.szse.cn/marketdata/etf/"
CSINDEX_BASE = "https://www.csindex.com.cn/csindex-home"
CSINDEX_REFERER = "https://www.csindex.com.cn/zh-CN/indices/index-detail/"
GATE_PATH = pathlib.Path(__file__).resolve().parent / "docs" / "p1b0_candidate_b_feasibility.json"
GATE_SCHEMA = "iia-p1b0-candidate-b-feasibility/1"
CANDIDATE_B_TTL_HOURS = 24


def _history_dir() -> pathlib.Path:
    return CACHE_DIR / "history"


def _gate_matches(obj: dict[str, Any], gate: Any) -> bool:
    """gate 必须与这份快照的规范哈希和抓取时间对齐（历史归档也同样校验）。"""
    stored = obj.get("canonical_payload_sha256")
    return (isinstance(gate, dict) and gate.get("schema") == GATE_SCHEMA
            and gate.get("market") == "cn" and gate.get("status") == "approved"
            and gate.get("canonical_payload_sha256") == stored
            and gate.get("snapshot_fetched_at") == obj.get("fetched_at"))


def _snapshot_valid(obj: Any) -> bool:
    if not isinstance(obj, dict) or obj.get("schema") != SCHEMA:
        return False
    for k in ("source", "fetched_at", "by_index", "coverage"):
        if not obj.get(k):
            return False
    if not isinstance(obj.get("by_index"), dict):
        return False
    if (not isinstance(obj.get("queried_indices"), list)
            or not isinstance(obj.get("exchange_master"), list)
            or not isinstance(obj.get("unmapped"), list)):
        return False
    stored = obj.get("canonical_payload_sha256")
    if not stored:
        return False
    body = {k: v for k, v in obj.items() if k != "canonical_payload_sha256"}
    return _canonical_hash(body) == stored


def _archive_current_snapshot(area: str = "cn") -> None:
    """刷新前把当前快照与其 gate 一并归档，供后续目标日按 T-1/T-2 逐指数回退。"""
    p = _path(area)
    try:
        if not p.is_file() or not GATE_PATH.is_file():
            return
        old_bytes = p.read_bytes()
        gate_bytes = GATE_PATH.read_bytes()
        old = json.loads(old_bytes.decode("utf-8"))
        gate = json.loads(gate_bytes.decode("utf-8"))
        if not _snapshot_valid(old) or not _gate_matches(old, gate):
            return
        snap_as_of = str((((old.get("coverage") or {}).get("cn") or {}).get("as_of")) or "")[:10]
        if not snap_as_of:
            return
        hd = _history_dir()
        hd.mkdir(parents=True, exist_ok=True)
        snap_target = hd / f"{area}_{snap_as_of}.json"
        gate_target = hd / f"{area}_{snap_as_of}.gate.json"
        if snap_target.is_file():
            try:
                if snap_target.read_bytes() == old_bytes:
                    return
            except Exception:  # noqa: BLE001
                pass
        for target, data in ((snap_target, old_bytes), (gate_target, gate_bytes)):
            tmp = target.with_name(target.name + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(target)
    except Exception:  # noqa: BLE001
        return


def _snapshot_for_day(area: str, day_iso: str) -> dict[str, Any] | None:
    """取覆盖日期恰为 day_iso 的快照：优先当前快照，其次刷新时归档的历史快照。"""
    candidates = [( _path(area), GATE_PATH)]
    hd = _history_dir()
    candidates.append((hd / f"{area}_{day_iso}.json", hd / f"{area}_{day_iso}.gate.json"))
    for sp, gp in candidates:
        try:
            if not sp.is_file() or not gp.is_file():
                continue
            obj = json.loads(sp.read_text(encoding="utf-8"))
            gate = json.loads(gp.read_text(encoding="utf-8"))
            if not _snapshot_valid(obj) or not _gate_matches(obj, gate):
                continue
            snap_as_of = str((((obj.get("coverage") or {}).get("cn") or {}).get("as_of")) or "")[:10]
            if snap_as_of != day_iso:
                continue
            return obj
        except Exception:  # noqa: BLE001
            continue
    return None


def _atomic_json(path: pathlib.Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    tmp.replace(path)


def build_feasibility_gate(obj: dict[str, Any]) -> dict[str, Any]:
    """v461：由真实快照生成 P1b-0 可行性闸门（与快照同源、不可手工漂移）。"""
    cov = ((obj.get("coverage") or {}).get("cn") or {})
    basis = collections.Counter(r.get("pit_basis") for v in (obj.get("by_index") or {}).values() for r in v)
    dated = collections.Counter(r.get("pit_basis") for v in (obj.get("by_index") or {}).values()
                               for r in v if r.get("listing_date"))
    return {
        "schema": GATE_SCHEMA, "market": "cn", "status": "approved",
        "as_of": cov.get("as_of"), "snapshot_fetched_at": obj.get("fetched_at"),
        "source_components": obj.get("components"), "independent_of_lixinger": True,
        "sources": {
            "exchange_etf_catalog": {
                "publisher": "上海证券交易所、深圳证券交易所",
                "endpoints": [SSE_URL, *(cov.get("szse_endpoints") or [SZSE_URL])],
                "mapping": "SSE FUND_LIST INDEX_CODE/listingDate；SZSE fund_etf 拟合指数 nhzs；SZSE 1000_lf(selectJjlb=ETF) ssrq 上市日期",
                "coverage": {"sse_rows": cov.get("sse_rows"), "szse_rows": cov.get("szse_rows"),
                             "szse_listing_rows": cov.get("szse_listing_rows"),
                             "szse_listing_pages": cov.get("szse_listing_page_count"),
                             "szse_transport": cov.get("szse_transport"),
                             "szse_https_fallback_reason": cov.get("szse_https_fallback_reason")},
                "transport": {"sse": "https", "szse": cov.get("szse_transport"),
                              "szse_https_fallback_reason": cov.get("szse_https_fallback_reason")},
                "terms": "交易所官网公开 ETF 目录；独立核验/候选全集映射，不替代基金合同",
            },
            "csindex_fund_product_table": {
                "publisher": "中证指数有限公司",
                "endpoints": [CSINDEX_BASE + "/index-list/queryByIndexCode/{index_code}"],
                "mapping": "indexCode → 相关产品；仅 fundType/fundTypeEn=ETF；productCode/交易所/管理人",
                "coverage": {"queried_indices": cov.get("index_company_queried"),
                             "ok": cov.get("index_company_ok"), "errors": cov.get("index_company_error_count"),
                             "indices_with_etf": cov.get("index_company_index_count"),
                             "etf_rows": cov.get("index_company_etf_rows"),
                             "negative_indices": cov.get("index_company_negative_indices")},
                "terms": "中证指数官网公开相关产品查询；独立候选/跟踪关系交叉核验，不替代基金合同",
            },
        },
        "coverage": {"exchange_fund_count": cov.get("exchange_fund_count"),
                     "merged_index_count": cov.get("index_count"),
                     "merged_rows_total": cov.get("pit_rows_total"),
                     "unmapped_count": cov.get("unmapped_count"),
                     "index_company_non_exchange_rows": cov.get("index_company_non_exchange_rows"),
                     "queried_indices_count": len(obj.get("queried_indices") or [])},
        "pit": {"rows_dated": cov.get("pit_rows_dated"), "rows_missing": cov.get("pit_rows_missing"),
                "listing_date_coverage_complete": cov.get("pit_rows_missing") == 0,
                "delist_tracking_history_available": False,
                "historical_pit_complete": False,
                "basis_counts": dict(dated), "schema_basis_counts": dict(basis),
                "policy": "上市日来自交易所官方目录；当前快照不含退市日/跟踪关系历史，历史 as_of 不得声称候选全集完整，缺存续证据时 confirmed_empty=false 并标 pit_unverified；仅当 as_of 等于快照日时可视为当前存续目录完整"},
        "raw_sha256": obj.get("raw_sha256"),
        "canonical_payload_sha256": obj.get("canonical_payload_sha256"),
        "source_urls": obj.get("source_urls"),
        "verdict": "交易所官方目录 + 中证指数独立产品表两类来源；unmapped 显式保留；current-day 可用，历史 PIT 仅上市日覆盖、存续完整未声称",
    }


def write_feasibility_gate(obj: dict[str, Any]) -> pathlib.Path:
    gate = build_feasibility_gate(obj)
    _atomic_json(GATE_PATH, gate)
    return GATE_PATH


def _canonical_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


class CandidateBFetchError(RuntimeError):
    """候选 B 抓取失败；保留最后一次底层异常，供传输层回退判定（不吞掉错误）。"""

    def __init__(self, message: str, cause: BaseException | None = None):
        super().__init__(message)
        self.cause = cause


def _fetch_bytes(url: str, headers: dict[str, str], *, timeout: int = 30,
                 deadline: float | None = None) -> bytes:
    last: Exception | None = None
    for attempt in range(3):
        _timeout: float = float(timeout)
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 1.0:
                raise CandidateBFetchError(
                    f"candidate B fetch deadline exceeded: {type(last).__name__ if last else 'timeout'}")
            _timeout = min(_timeout, remaining)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **headers})
            return urllib.request.urlopen(req, timeout=_timeout).read()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < 2:
                if deadline is not None and time.monotonic() + 0.5 * (attempt + 1) >= deadline - 1.0:
                    break
                time.sleep(0.5 * (attempt + 1))
    raise CandidateBFetchError(f"candidate B fetch failed: {type(last).__name__}: {last}", last)


def _szse_https_fallback_allowed(exc: BaseException) -> bool:
    """深交所 HTTPS 仅在传输/协议层失败时允许回退到同域官方 HTTP 入口。

    - 源端明确返回的 HTTP 状态错误（4xx/5xx）不得回退，保持 fail-closed；
    - 证书身份校验失败不得降级为明文；
    - 仅连接被关闭/重置、超时、协议中断等（如 2026-12-29 实测的
      ``RemoteDisconnected``：TLS 握手完成后服务端零字节关闭）才允许回退。
    """
    import http.client
    import ssl

    cause = exc.cause if isinstance(exc, CandidateBFetchError) else exc
    if isinstance(cause, urllib.error.HTTPError):
        return False
    if isinstance(cause, ssl.SSLCertVerificationError):
        return False
    if isinstance(cause, urllib.error.URLError):
        reason = cause.reason
        if isinstance(reason, (ssl.SSLCertVerificationError, urllib.error.HTTPError)):
            return False
        return isinstance(reason, (OSError, http.client.HTTPException, ssl.SSLError, str))
    return isinstance(cause, (http.client.HTTPException, ConnectionError, TimeoutError,
                              OSError, ssl.SSLError))


def _index_token(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    tok = re.split(r"[\s,，;；/]+", text)[0].strip().upper()
    return tok or None


def _strip_tags(value: Any) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", str(value or ""))).strip()


def _iso_listing(value: Any) -> str:
    s = re.sub(r"\D", "", str(value or ""))
    if len(s) == 8:
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return ""


def refresh_cn(*, timeout: int = 30, csindex: bool = True,
               index_codes: list[str] | tuple[str, ...] | None = None,
               deadline_seconds: float | None = None) -> dict[str, Any]:
    """v457/v460：刷新独立候选 B 快照（交易所 ETF 目录 + 指数公司产品表）。

    SSE: commonSoaQuery FUND_LIST 给出 fundCode/INDEX_CODE/INDEX_NAME/listingDate；
    SZSE: ShowReport fund_etf 列表给出 ETF 代码与拟合指数（nhzs=指数代码 指数简称）。
    中证指数官网 queryByIndexCode/<code> 给出该指数的全部相关产品（含 fundType=ETF、
    productCode、inceptionDate、fundManager），作为独立的指数公司产品表 B 源。
    来源与理杏仁跟踪基金 A 独立；下载原始响应并保存 raw/canonical 双 hash。
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now().astimezone()
    deadline = (time.monotonic() + float(deadline_seconds)
                if deadline_seconds is not None and deadline_seconds > 0 else None)

    def _get(url: str, headers: dict[str, str]) -> bytes:
        if deadline is None:
            return _fetch_bytes(url, headers, timeout=timeout)
        return _fetch_bytes(url, headers, timeout=timeout, deadline=deadline)

    sse_url = SSE_URL + "?" + urllib.parse.urlencode(
        {"sqlId": "FUND_LIST", "fundType": "00", "subClass": ""})
    sse_raw = _get(sse_url, {"Referer": SSE_REFERER})
    sse_obj = json.loads(sse_raw.decode("utf-8"))
    sse_rows = sse_obj.get("result") or []
    if not isinstance(sse_rows, list) or not sse_rows:
        raise RuntimeError("SSE FUND_LIST 返回空结果/非法，拒绝生成候选 B 快照")
    _sse_total = (sse_obj.get("pageHelp") or {}).get("total")
    if _sse_total is not None and len(sse_rows) != int(_sse_total):
        raise RuntimeError(f"SSE FUND_LIST 不完整：rows={len(sse_rows)} total={_sse_total}")
    # v483：深交所同域 HTTPS 入口在 2026-12-29 实测 TLS 握手成功后零字节关闭
    # （Python/OpenSSL、curl/Schannel、Node 均复现；HTTP/2 亦同），但其官方 HTTP
    # 入口返回同一最新目录（fund_etf 79 页/787 条、1000_lf 40 页/787 条）。
    # 仅传输层失败时回退到同域官方 HTTP，并如实记录 transport/endpoint/reason。
    szse_used: list[str] = []
    szse_scheme = {"value": "https"}
    szse_fallback_reason = ""

    def _szse_fetch(params: dict[str, str]) -> bytes:
        nonlocal szse_fallback_reason
        query = "?" + urllib.parse.urlencode(params)
        if szse_scheme["value"] == "https":
            try:
                raw = _get(SZSE_URL + query, {"Referer": SZSE_REFERER})
                if SZSE_URL not in szse_used:
                    szse_used.append(SZSE_URL)
                return raw
            except CandidateBFetchError as exc:
                if not _szse_https_fallback_allowed(exc):
                    raise
                cause = exc.cause
                szse_fallback_reason = f"{type(cause).__name__}: {str(cause)[:160]}"
                szse_scheme["value"] = "http"
        raw = _get(SZSE_HTTP_URL + query, {"Referer": SZSE_REFERER})
        if SZSE_HTTP_URL not in szse_used:
            szse_used.append(SZSE_HTTP_URL)
        return raw

    by_index: dict[str, list[dict[str, Any]]] = {}
    master: set[str] = set()
    unmapped: set[str] = set()
    for r in sse_rows:
        if not isinstance(r, dict):
            continue
        code = str(r.get("fundCode") or "").strip()
        if len(code) != 6 or not code.isdigit():
            continue
        name = _strip_tags(r.get("fundAbbr") or r.get("secNameFull") or code)
        master.add(code)
        idx = _index_token(r.get("INDEX_CODE"))
        if idx:
            by_index.setdefault(idx, []).append({
                "stockCode": code, "name": name, "shortName": name,
                "exchange": "sh", "listing_date": _iso_listing(r.get("listingDate")),
                "index_code": idx, "index_name": _strip_tags(r.get("INDEX_NAME")),
                "sources": ["exchange_catalog"],
                "pit_basis": "listingDate" if _iso_listing(r.get("listingDate")) else "missing",
            })
        else:
            unmapped.add(code)
    szse_pages: list[str] = []
    szse_hashes: list[str] = []
    meta: dict[str, Any] = {}
    page = 1
    pages: int | None = None
    szse_rows_total = 0
    while pages is None or page <= pages:
        raw = _szse_fetch({"SHOWTYPE": "JSON", "CATALOGID": "fund_etf",
                           "TABKEY": "tab1", "PAGENO": str(page)})
        szse_hashes.append(hashlib.sha256(raw).hexdigest())
        text = raw.decode("utf-8")
        szse_pages.append(text)
        obj = json.loads(text)
        rec = obj[0] if isinstance(obj, list) and obj else {}
        md = rec.get("metadata") or {}
        if not meta:
            meta = {k: md.get(k) for k in ("subname", "pagecount", "recordcount", "pagesize")}
            pages = int(md.get("pagecount") or 0)
        for r in rec.get("data") or []:
            if not isinstance(r, dict):
                continue
            m = re.search(r"\b(\d{6})\b", str(r.get("sys_key") or ""))
            if not m:
                continue
            code = m.group(1)
            master.add(code)
            szse_rows_total += 1
            nm = re.search(r"<u>(.*?)</u>", str(r.get("kzjcurl") or ""), re.S)
            name = _strip_tags(nm.group(1) if nm else r.get("kzjcurl") or code)
            idx = _index_token(r.get("nhzs"))
            if idx:
                by_index.setdefault(idx, []).append({
                    "stockCode": code, "name": name, "shortName": name,
                    "exchange": "sz", "listing_date": "",
                    "index_code": idx, "index_name": str(r.get("nhzs") or "").strip(),
                    "sources": ["exchange_catalog"], "pit_basis": "missing",
                })
            else:
                unmapped.add(code)
        page += 1
    if not szse_pages or not pages or len(szse_pages) != pages:
        raise RuntimeError("SZSE fund_etf 分页不完整")
    if szse_rows_total <= 0 or szse_rows_total != int(meta.get("recordcount") or -1):
        raise RuntimeError(f"SZSE fund_etf 记录不完整：rows={szse_rows_total} recordcount={meta.get('recordcount')}")
    # v460：深交所基金列表（1000_lf，selectJjlb=ETF）含 ssrq 上市日期；
    # 用于补齐 fund_etf 目录缺失的 listing_date，使 PIT 覆盖完整。
    szse_listing_map: dict[str, str] = {}
    szse_listing_pages: list[str] = []
    szse_listing_hashes: list[str] = []
    szse_listing_total = 0
    lf_page = 1
    lf_pages: int | None = None
    while lf_pages is None or lf_page <= lf_pages:
        raw = _szse_fetch({"SHOWTYPE": "JSON", "CATALOGID": "1000_lf", "TABKEY": "tab1",
                           "PAGENO": str(lf_page), "selectJjlb": "ETF"})
        szse_listing_hashes.append(hashlib.sha256(raw).hexdigest())
        text = raw.decode("utf-8")
        szse_listing_pages.append(text)
        obj = json.loads(text)
        rec = obj[0] if isinstance(obj, list) and obj else {}
        md = rec.get("metadata") or {}
        if lf_pages is None:
            lf_pages = int(md.get("pagecount") or 0)
        for r in rec.get("data") or []:
            if not isinstance(r, dict):
                continue
            m = re.search(r"\b(\d{6})\b", str(r.get("sys_key") or ""))
            if not m:
                continue
            ssrq = str(r.get("ssrq") or "").strip()[:10]
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", ssrq):
                szse_listing_map[m.group(1)] = ssrq
                szse_listing_total += 1
        lf_page += 1
    if not szse_listing_pages or not lf_pages or len(szse_listing_pages) != lf_pages:
        raise RuntimeError("SZSE 1000_lf 分页不完整")
    if szse_listing_total <= 0:
        raise RuntimeError("SZSE 1000_lf 无有效上市日期")
    for _rows in by_index.values():
        for _r in _rows:
            if (_r.get("exchange") == "sz" and not _r.get("listing_date")
                    and str(_r.get("stockCode")) in szse_listing_map):
                _r["listing_date"] = szse_listing_map[str(_r["stockCode"])]
                _r["pit_basis"] = "szse_ssrq"
    exchange_by_index = {k: [dict(x) for x in v] for k, v in by_index.items()}
    exchange_by_code = {str(r["stockCode"]): {"exchange": r.get("exchange"),
                                               "listing_date": r.get("listing_date") or "",
                                               "pit_basis": r.get("pit_basis") or "missing"}
                        for rows in exchange_by_index.values() for r in rows}
    exchange_index_by_code = {str(r["stockCode"]): k
                              for k, rows in exchange_by_index.items() for r in rows}
    csindex_by_index: dict[str, list[dict[str, Any]]] = {}
    csindex_hashes: dict[str, str] = {}
    csindex_raw_text: dict[str, str] = {}
    csindex_errors: list[str] = []
    csindex_queried = 0
    if csindex:
        if index_codes is None:
            import index_universe
            index_codes = [x.code for x in index_universe.get_universe().items
                           if getattr(x, "area", "") == "cn"]
        codes = [str(c).strip() for c in (index_codes or []) if str(c).strip()]
        csindex_queried = len(codes)
        def _one(code: str) -> tuple[str, bytes]:
            u = f"{CSINDEX_BASE}/index-list/queryByIndexCode/{urllib.parse.quote(code)}"
            return code, _get(u, {"Referer": CSINDEX_REFERER + code,
                                  "Accept": "application/json"})
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = {ex.submit(_one, c): c for c in codes}
            for fut in as_completed(futs):
                code = futs[fut]
                try:
                    _, raw = fut.result()
                    csindex_hashes[code] = hashlib.sha256(raw).hexdigest()
                    text = raw.decode("utf-8")
                    csindex_raw_text[code] = text
                    obj = json.loads(text)
                    if str(obj.get("code")) != "200":
                        raise ValueError(f"code={obj.get('code')}")
                    for r in obj.get("data") or []:
                        if not isinstance(r, dict):
                            continue
                        ftype = f"{r.get('fundTypeEn') or ''} {r.get('fundType') or ''}"
                        if "ETF" not in ftype.upper():
                            continue
                        pc = str(r.get("productCode") or "").strip()
                        if len(pc) != 6 or not pc.isdigit():
                            continue
                        idx = _index_token(r.get("indexCode")) or code.upper()
                        exchange = "sh" if "上海" in str(r.get("exchange") or "") or "Shanghai" in str(r.get("exchangeEn") or "") else (
                            "sz" if "深圳" in str(r.get("exchange") or "") or "Shenzhen" in str(r.get("exchangeEn") or "") else "")
                        csindex_by_index.setdefault(idx, []).append({
                            "stockCode": pc, "name": str(r.get("fundName") or pc),
                            "shortName": str(r.get("fundName") or pc),
                            "exchange": exchange,
                            "listing_date": str(r.get("inceptionDate") or "")[:10],
                            "index_code": idx,
                            "index_name": str(r.get("indexNameCn") or r.get("indexName") or ""),
                            "fund_manager": str(r.get("fundManager") or ""),
                            "sources": ["csindex_product_table"],
                            "pit_basis": "inceptionDate" if r.get("inceptionDate") else "missing",
                        })
                except Exception as exc:  # noqa: BLE001
                    csindex_errors.append(f"{code}:{type(exc).__name__}:{str(exc)[:80]}")
        if csindex_queried and (csindex_errors or len(csindex_hashes) != csindex_queried):
            raise RuntimeError(f"中证产品表查询不完整：ok={len(csindex_hashes)}/{csindex_queried} errors={csindex_errors[:3]}")
    queried_indices = sorted(csindex_hashes)
    cs_etf_indices = set(csindex_by_index)
    cs_negative_indices = sorted(set(queried_indices) - cs_etf_indices)
    # 合并：交易所目录是上市全集；指数公司产品表补足跟踪关系/成立日并作为独立第二类 B 源。
    merged: dict[str, dict[str, dict[str, Any]]] = {
        k: {str(x["stockCode"]): dict(x) for x in v} for k, v in by_index.items()}
    non_exchange_cs_rows: list[dict[str, Any]] = []
    cs_alias_conflicts: list[dict[str, Any]] = []
    for idx, rows in csindex_by_index.items():
        bucket = merged.setdefault(idx, {})
        for r in rows:
            code = str(r["stockCode"])
            if code not in master:
                # 指数公司产品表可能含已成立但尚未在交易所上市的 ETF：
                # 不作为交易所可交易候选，仅保留为独立产品表线索。
                non_exchange_cs_rows.append({**r, "index_code": idx})
                continue
            _ex_idx = exchange_index_by_code.get(code)
            if _ex_idx is not None and _ex_idx != idx:
                # 交易所拟合指数与中证产品表 indexCode 冲突/别名：不默认重复挂两个桶。
                cs_alias_conflicts.append({"stockCode": code, "exchange_index": _ex_idx,
                                           "csindex_index": idx})
                continue
            if code in bucket:
                ex = bucket[code]
                srcs = list(dict.fromkeys([*(ex.get("sources") or ["exchange_catalog"]),
                                           *(r.get("sources") or ["csindex_product_table"])]))
                ex["sources"] = srcs
                ex["index_company_name"] = r.get("name")
                ex["fund_manager"] = r.get("fund_manager") or ex.get("fund_manager") or ""
                if not ex.get("listing_date") and r.get("listing_date"):
                    ex["listing_date"] = r["listing_date"]
                    ex["pit_basis"] = "csindex_inceptionDate"
            else:
                exinfo = exchange_by_code.get(code) or {}
                newr = dict(r)
                if exinfo.get("listing_date"):
                    newr["listing_date"] = exinfo["listing_date"]
                    newr["pit_basis"] = exinfo.get("pit_basis") or "exchange_listing_date"
                newr["exchange"] = exinfo.get("exchange") or r.get("exchange") or ""
                bucket[code] = newr
    by_index = {k: sorted(v.values(), key=lambda x: str(x["stockCode"])) for k, v in merged.items()}
    all_rows = [r for v in by_index.values() for r in v]
    for r in all_rows:
        r.setdefault("sources", ["exchange_catalog"])
        r.setdefault("pit_basis", "listingDate" if r.get("listing_date") else "missing")
    pit_dated = sum(1 for r in all_rows if r.get("listing_date"))
    pit_missing = len(all_rows) - pit_dated
    mapped_codes = {str(r["stockCode"]) for r in all_rows}
    unmapped = {str(c) for c in master if str(c) not in mapped_codes}
    cs_codes = sorted({str(r["stockCode"]) for v in csindex_by_index.values() for r in v})
    for idx in list(by_index):
        by_index[idx].sort(key=lambda x: x["stockCode"])
    try:
        import etf_data as _etf_data
        _coverage_asof = _etf_data.resolve_target_date(
            "cn", today=now.date(), now=now).isoformat()
    except Exception:  # noqa: BLE001
        _coverage_asof = now.date().isoformat()
    core = {
        "schema": SCHEMA,
        "source": "official_exchange_etf_catalog:SSE_FUND_LIST+SZSE_fund_etf+SZSE_fund_list_1000_lf+csindex:queryByIndexCode",
        "fetched_at": now.isoformat(timespec="seconds"),
        "coverage": {"cn": {
            "sse_rows": len(sse_rows), "szse_rows": szse_rows_total,
            "page_count": len(szse_pages), "as_of": _coverage_asof,
            "szse_listing_page_count": len(szse_listing_pages),
            "szse_listing_rows": szse_listing_total,
            "szse_listing_dated": len(szse_listing_map),
            "szse_transport": "+".join("https" if u == SZSE_URL else "http" for u in szse_used),
            "szse_endpoints": list(szse_used),
            "szse_https_fallback_reason": szse_fallback_reason,
            "index_count": len(by_index), "fund_count": len(master),
            "unmapped_count": len(unmapped),
            "exchange_fund_count": len(master),
            "index_company_queried": csindex_queried,
            "index_company_ok": len(csindex_hashes),
            "index_company_errors": csindex_errors[:10],
            "index_company_error_count": len(csindex_errors),
            "index_company_index_count": len(csindex_by_index),
            "index_company_etf_rows": sum(len(v) for v in csindex_by_index.values()),
            "index_company_etf_count": len(cs_codes),
            "index_company_non_exchange_rows": len(non_exchange_cs_rows),
            "index_company_negative_indices": len(cs_negative_indices),
            "csindex_alias_conflict_count": len(cs_alias_conflicts),
            "pit_rows_total": len(all_rows), "pit_rows_dated": pit_dated,
            "pit_rows_missing": pit_missing,
            "listing_date_coverage_complete": pit_missing == 0,
            "delist_tracking_history_available": False,
            "historical_pit_complete": False,
            "pit_missing_basis": "仅验证交易所上市日覆盖；当前目录不含退市日/跟踪关系历史，历史 as_of 不声称候选全集完整",
        }},
        "terms": "交易所官网公开 ETF 目录 + 中证指数官网公开相关产品表快照；仅作独立候选全集/跟踪指数映射/成立日 PIT 近似，不替代基金合同",
        "source_urls": [SSE_URL, *(szse_used or [SZSE_URL]),
                        CSINDEX_BASE + "/index-list/queryByIndexCode/{index_code}"],
        "components": {
            "exchange_etf_catalog": {"publisher": "上海证券交易所/深圳证券交易所",
                                     "independence": "交易所官方 ETF 上市目录，独立于理杏仁",
                                     "rows": {"sse": len(sse_rows), "szse": szse_rows_total},
                                     "listing_date_source": "SSE listingDate + SZSE 1000_lf ssrq",
                                     "listing_pages": len(szse_listing_pages),
                                     "transport": {
                                         "sse": "https",
                                         "szse": "+".join("https" if u == SZSE_URL else "http"
                                                          for u in szse_used),
                                         "szse_https_fallback_reason": szse_fallback_reason}},
            "csindex_product_table": {"publisher": "中证指数有限公司",
                                      "independence": "指数公司官方相关产品表，独立于理杏仁与交易所目录",
                                      "queried_indices": csindex_queried, "ok": len(csindex_hashes),
                                      "errors": len(csindex_errors), "etf_rows": sum(len(v) for v in csindex_by_index.values()),
                                      "etf_codes": len(cs_codes)},
        },
        "by_index": by_index,
        "queried_indices": queried_indices,
        "csindex_alias_conflicts": cs_alias_conflicts,
        "exchange_by_index": exchange_by_index,
        "csindex_by_index": csindex_by_index,
        "exchange_master": sorted(master),
        "index_company_master": cs_codes,
        "index_company_non_exchange": non_exchange_cs_rows,
        "unmapped": sorted(unmapped),
        "raw_sha256": {"sse_fund_list": hashlib.sha256(sse_raw).hexdigest(),
                       "szse_fund_etf_pages": szse_hashes,
                       "szse_fund_list_pages": szse_listing_hashes,
                       "csindex_query_by_index_code": csindex_hashes},
    }
    core["canonical_payload_sha256"] = _canonical_hash(core)
    # 原始响应留档，供独立复核 raw hash（不进入报告交付包）。
    (CACHE_DIR / "raw_cn_sse_fund_list.json").write_bytes(sse_raw)
    (CACHE_DIR / "raw_cn_szse_fund_etf_pages.json").write_text(
        json.dumps(szse_pages, ensure_ascii=False), encoding="utf-8")
    (CACHE_DIR / "raw_cn_szse_fund_list_pages.json").write_text(
        json.dumps(szse_listing_pages, ensure_ascii=False), encoding="utf-8")
    with gzip.open(CACHE_DIR / "raw_cn_csindex_products.json.gz", "wt", encoding="utf-8") as f:
        json.dump(csindex_raw_text, f, ensure_ascii=False)
    # 新快照落盘前保留上一份快照+gate，后续目标日可按 T-1/T-2 逐指数回退。
    _archive_current_snapshot("cn")
    dst = _path("cn")
    tmp = dst.with_name(dst.name + ".tmp")
    tmp.write_text(json.dumps(core, ensure_ascii=False, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    tmp.replace(dst)
    write_feasibility_gate(core)
    return provenance("cn") | {"fetched_at": core["fetched_at"],
                              "canonical_payload_sha256": core["canonical_payload_sha256"]}


def _path(area: str) -> pathlib.Path:
    return CACHE_DIR / f"{area}.json"


def _snapshot_as_of(obj: dict[str, Any]) -> str:
    try:
        return str((((obj.get("coverage") or {}).get("cn") or {}).get("as_of")) or "")[:10]
    except Exception:  # noqa: BLE001
        return ""


def same_day_verified(area: str = "cn", target_date: Any = None, *,
                      now: dt.datetime | None = None,
                      max_age_hours: float = 24.0) -> bool:
    """当前有效快照是否覆盖 ``target_date`` 且为当天已核验抓取。

    只读本地快照与 gate；不联网、不写盘。用于“同日已核验快照默认跳过刷新”。
    """
    try:
        p = _path(area)
        if not p.is_file() or not GATE_PATH.is_file():
            return False
        obj = json.loads(p.read_text(encoding="utf-8"))
        gate = json.loads(GATE_PATH.read_text(encoding="utf-8"))
        if not _snapshot_valid(obj) or not _gate_matches(obj, gate):
            return False
        as_of = _snapshot_as_of(obj)
        day = str(target_date)[:10] if target_date is not None else ""
        if not day or as_of != day:
            return False
        fetched = dt.datetime.fromisoformat(str(obj.get("fetched_at") or ""))
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=dt.datetime.now().astimezone().tzinfo)
        now_dt = now or dt.datetime.now().astimezone()
        age = (now_dt - fetched).total_seconds()
        return -900.0 <= age <= max_age_hours * 3600.0
    except Exception:  # noqa: BLE001
        return False


def expected_raw_sha256(area: str = "cn") -> set[str]:
    """当前快照声明的候选 B 原始响应 SHA-256 全集（只读）。"""
    out: set[str] = set()
    try:
        obj = json.loads(_path(area).read_text(encoding="utf-8"))
        rs = obj.get("raw_sha256") or {}
        if isinstance(rs.get("sse_fund_list"), str):
            out.add(rs["sse_fund_list"])
        for k in ("szse_fund_etf_pages", "szse_fund_list_pages", "szse_fund_list"):
            v = rs.get(k)
            if isinstance(v, list):
                out.update(str(x) for x in v if isinstance(x, str) and len(x) == 64)
        if isinstance(rs.get("csindex_query_by_index_code"), dict):
            out.update(str(x) for x in rs["csindex_query_by_index_code"].values()
                       if isinstance(x, str) and len(x) == 64)
    except Exception:  # noqa: BLE001
        pass
    return out


def load(area: str, *, as_of: Any = None) -> dict[str, Any] | None:
    """读取独立 B 源快照；不存在/不完整返回 None（P1b-0 闸门 fail-closed）。"""
    p = _path(area)
    if not p.is_file():
        return None
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(obj, dict) or obj.get("schema") != SCHEMA:
        return None
    # 必须声明独立发布方/来源、快照时间与覆盖范围；缺一项不得进入实现。
    for k in ("source", "fetched_at", "by_index", "coverage"):
        if not obj.get(k):
            return None
    if not isinstance(obj.get("by_index"), dict):
        return None
    if (not isinstance(obj.get("queried_indices"), list)
            or not isinstance(obj.get("exchange_master"), list)
            or not isinstance(obj.get("unmapped"), list)):
        return None
    stored = obj.get("canonical_payload_sha256")
    if not stored:
        return None
    body = {k: v for k, v in obj.items() if k != "canonical_payload_sha256"}
    if _canonical_hash(body) != stored:
        return None
    # v461：TTL + P1b-0 闸门运行时强校验（gate 必须与快照 hash/fetched_at 对齐）。
    try:
        fetched = dt.datetime.fromisoformat(str(obj.get("fetched_at")))
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=dt.timezone.utc)
        age_h = (dt.datetime.now(dt.timezone.utc) - fetched.astimezone(dt.timezone.utc)).total_seconds() / 3600.0
        if age_h > CANDIDATE_B_TTL_HOURS or age_h < -0.25:
            # v471：当前快照过期时仍然拒绝；但若调用方要的是“该快照自身的
            # as_of 历史日”（如回退到上一交易日），这份快照正是最近可得的
            # 独立 B 源数据，允许按同 as_of 使用，历史 PIT 仍按原规则标记。
            _snap_as_of = str((((obj.get("coverage") or {}).get("cn") or {}).get("as_of")) or "")[:10]
            _cutoff = str(as_of)[:10] if as_of not in (None, "") else None
            if not (_cutoff and _snap_as_of and _cutoff == _snap_as_of):
                return None
    except Exception:  # noqa: BLE001
        return None
    try:
        gate = json.loads(GATE_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if (not isinstance(gate, dict) or gate.get("schema") != GATE_SCHEMA
            or gate.get("market") != "cn" or gate.get("status") != "approved"
            or gate.get("canonical_payload_sha256") != stored
            or gate.get("snapshot_fetched_at") != obj.get("fetched_at")):
        return None
    return obj


def rows_for(area: str, index_code: str, *, as_of: Any = None) -> list[dict[str, Any]] | None:
    """返回该指数的 B 源候选基金记录；B 源不可用返回 None（区别于明确空表 []）。"""
    obj = load(area, as_of=as_of)
    if obj is None:
        return None
    val = (obj.get("by_index") or {}).get(str(index_code))
    if val is None:
        return []
    if isinstance(val, list):
        out = []
        for x in val:
            if isinstance(x, dict) and x.get("stockCode"):
                out.append(x)
            elif isinstance(x, str) and x:
                out.append({"stockCode": x, "name": x, "shortName": x, "exchange": ""})
        return out
    return []


def _legacy_candidates(area: str, index_code: str, *, as_of: Any = None) -> dict[str, Any]:
    """旧版按单一当前快照做 PIT 同 as_of 查询（窗口内没有快照时保留原兼容行为）。"""
    cutoff = str(as_of)[:10] if as_of not in (None, "") else None
    obj = load(area, as_of=cutoff)
    brows = rows_for(area, index_code, as_of=cutoff)
    if obj is None or brows is None:
        return {"available": False, "rows": [], "union": None, "confirmed_empty": False}
    snap_as_of = str((((obj.get("coverage") or {}).get("cn") or {}).get("as_of")) or "")[:10]
    queried = {str(x).upper() for x in (obj.get("queried_indices") or [])}
    historical_complete = cutoff is None or (bool(snap_as_of) and cutoff == snap_as_of)
    b_codes = [{"code": r.get("stockCode"), **{k: r.get(k) for k in
                ("listing_date", "delist_date", "tracking_valid_from", "tracking_valid_to")}}
               for r in brows if r.get("stockCode")]
    if historical_complete:
        # 当前快照日：当前存续目录可代表该日；缺键仅在该指数有显式成功负证据时可确认空。
        u = source_rules.candidate_union([], b_codes, as_of=None)
        rows = [r for r in brows
                if not cutoff or not r.get("listing_date") or str(r.get("listing_date"))[:10] <= cutoff]
        confirmed_empty = (not brows and str(index_code).upper() in queried)
        pit_unverified: tuple[str, ...] = ()
    else:
        # 历史日：缺退市日/跟踪有效期历史，不声称全集完整；PIT 排除全部也不得确认空。
        u = source_rules.candidate_union([], b_codes, as_of=cutoff)
        keep = set(u.codes)
        rows = [r for r in brows if str(r.get("stockCode")) in keep]
        confirmed_empty = False
        pit_unverified = tuple(u.pit_unverified_codes)
    return {"available": True, "rows": rows, "union": u,
            "confirmed_empty": confirmed_empty, "historical_complete": historical_complete,
            "snapshot_as_of": snap_as_of, "pit_unverified_codes": pit_unverified}


def _candidates_from_snapshot(obj: dict[str, Any], index_code: str, day_iso: str,
                              offset: int) -> dict[str, Any] | None:
    """单份快照内按指数取候选；既不在 by_index 也无显式查询负证据时返回 None（未覆盖）。"""
    val = (obj.get("by_index") or {}).get(str(index_code))
    queried = {str(x).upper() for x in (obj.get("queried_indices") or [])}
    if val is None and str(index_code).upper() not in queried:
        return None
    brows: list[dict[str, Any]] = []
    if isinstance(val, list):
        for x in val:
            if isinstance(x, dict) and x.get("stockCode"):
                brows.append(x)
            elif isinstance(x, str) and x:
                brows.append({"stockCode": x, "name": x, "shortName": x, "exchange": ""})
    b_codes = [{"code": r.get("stockCode"), **{k: r.get(k) for k in
                ("listing_date", "delist_date", "tracking_valid_from", "tracking_valid_to")}}
               for r in brows if r.get("stockCode")]
    u = source_rules.candidate_union([], b_codes, as_of=None)
    rows = [r for r in brows
            if not r.get("listing_date") or str(r.get("listing_date"))[:10] <= day_iso]
    confirmed_empty = (not brows and str(index_code).upper() in queried)
    label = "T" if offset == 0 else f"T-{offset}"
    return {"available": True, "rows": rows, "union": u,
            "confirmed_empty": confirmed_empty, "historical_complete": True,
            "snapshot_as_of": day_iso, "fallback": offset > 0,
            "fallback_label": label, "fallback_offset": offset,
            "pit_unverified_codes": ()}


def candidates(area: str, index_code: str, *, as_of: Any = None) -> dict[str, Any]:
    """把 A/B 记录并集并做 PIT 过滤；候选 B 快照按 T/T-1/T-2 逐指数回退。

    返回 ``{available, rows, union, confirmed_empty, snapshot_as_of, fallback_label}``。
    B 不可用时 ``available=False``，``confirmed_empty`` 恒为 False（不得证明无 ETF）。
    窗口内有快照时只使用 T→T-1→T-2 的实际覆盖快照；取到旧日期时显式标
    ``fallback=True`` / ``fallback_label``，不冒充 T。T-2 仍无覆盖才返回未确认。
    """
    cutoff = str(as_of)[:10] if as_of not in (None, "") else None
    if cutoff:
        window: list[dt.date] = []
        try:
            import valuation_window as _vw
            target = dt.date.fromisoformat(cutoff)
            window = list(_vw.trading_window(area, target)) if area == "cn" else [target]
        except Exception:  # noqa: BLE001
            window = []
        snaps = [(i, d, _snapshot_for_day(area, d.isoformat()))
                 for i, d in enumerate(window)]
        if any(x[2] is not None for x in snaps):
            available_dates = [d.isoformat() for _, d, o in snaps if o is not None]
            for offset, day, obj in snaps:
                if obj is None:
                    continue
                got = _candidates_from_snapshot(obj, index_code, day.isoformat(), offset)
                if got is not None:
                    got["checked_snapshots"] = available_dates[:offset + 1]
                    return got
            return {"available": True, "rows": [], "union": None,
                    "confirmed_empty": False, "historical_complete": True,
                    "snapshot_as_of": "", "fallback": False, "fallback_label": "",
                    "fallback_offset": None, "pit_unverified_codes": (),
                    "checked_snapshots": available_dates,
                    "checked_window": [d.isoformat() for d in window]}
    return _legacy_candidates(area, index_code, as_of=as_of)


def exchange_master(area: str) -> list[str]:
    obj = load(area)
    if not obj:
        return []
    return sorted({str(x) for x in (obj.get("exchange_master") or []) if x})


def unmapped(area: str) -> tuple[str, ...]:
    obj = load(area)
    if not obj:
        return ()
    mapped: set[str] = set()
    for items in (obj.get("by_index") or {}).values():
        for r in items or []:
            if isinstance(r, dict) and r.get("stockCode"):
                mapped.add(str(r["stockCode"]))
            elif isinstance(r, str):
                mapped.add(r)
    return source_rules.unmapped_funds(obj.get("exchange_master") or [], mapped)


def provenance(area: str) -> dict[str, Any]:
    obj = load(area)
    if not obj:
        return {"available": False, "reason": "无独立候选 B 源快照（P1b-0 未达标）"}
    return {"available": True, "source": obj.get("source"),
            "fetched_at": obj.get("fetched_at"), "coverage": obj.get("coverage"),
            "terms": obj.get("terms"), "unmapped": list(unmapped(area))[:50],
            "unmapped_count": len(unmapped(area)),
            "source_urls": obj.get("source_urls") or [],
            "raw_sha256": obj.get("raw_sha256"),
            "canonical_payload_sha256": obj.get("canonical_payload_sha256")}


def main(argv: list[str] | None = None) -> int:
    import argparse
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="v3.0 P1b 独立候选 B 源（交易所官方 ETF 目录）")
    ap.add_argument("--refresh", choices=["cn"], help="从交易所官方目录刷新候选 B 快照")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    if a.refresh == "cn":
        info = refresh_cn()
        print(json.dumps(info, ensure_ascii=False)[:1200])
        return 0
    print(json.dumps({"cn": provenance("cn")}, ensure_ascii=False)[:1200])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
