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
import hashlib
import html
import json
import pathlib
import re
import sys
import time
import urllib.parse
import urllib.request
from typing import Any

import config
import source_rules

CACHE_DIR = config.CACHE_DIR / "candidate_b"
SCHEMA = "iia-candidate-b/1"
SSE_URL = "https://query.sse.com.cn/commonSoaQuery.do"
SZSE_URL = "https://www.szse.cn/api/report/ShowReport/data"
SSE_REFERER = "https://www.sse.com.cn/assortment/fund/etf/list/"
SZSE_REFERER = "https://fund.szse.cn/marketdata/etf/"


def _canonical_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _fetch_bytes(url: str, headers: dict[str, str], *, timeout: int = 30) -> bytes:
    last: Exception | None = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **headers})
            return urllib.request.urlopen(req, timeout=timeout).read()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < 2:
                time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"candidate B fetch failed: {type(last).__name__}: {last}")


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


def refresh_cn(*, timeout: int = 30) -> dict[str, Any]:
    """v457：从交易所官方 ETF 目录刷新独立候选 B 快照（SSE + SZSE）。

    SSE: commonSoaQuery FUND_LIST 给出 fundCode/INDEX_CODE/INDEX_NAME/listingDate；
    SZSE: ShowReport fund_etf 列表给出 ETF 代码与拟合指数（nhzs=指数代码 指数简称）。
    来源与理杏仁跟踪基金 A 独立；下载原始响应并保存 raw/canonical 双 hash。
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now().astimezone()
    sse_url = SSE_URL + "?" + urllib.parse.urlencode(
        {"sqlId": "FUND_LIST", "fundType": "00", "subClass": ""})
    sse_raw = _fetch_bytes(sse_url, {"Referer": SSE_REFERER}, timeout=timeout)
    sse_obj = json.loads(sse_raw.decode("utf-8"))
    sse_rows = sse_obj.get("result") or []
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
        u = SZSE_URL + "?" + urllib.parse.urlencode(
            {"SHOWTYPE": "JSON", "CATALOGID": "fund_etf", "TABKEY": "tab1", "PAGENO": str(page)})
        raw = _fetch_bytes(u, {"Referer": SZSE_REFERER}, timeout=timeout)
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
                })
            else:
                unmapped.add(code)
        page += 1
    for idx in list(by_index):
        by_index[idx].sort(key=lambda x: x["stockCode"])
    core = {
        "schema": SCHEMA,
        "source": "official_exchange_etf_catalog:SSE_FUND_LIST+SZSE_fund_etf",
        "fetched_at": now.isoformat(timespec="seconds"),
        "coverage": {"cn": {
            "sse_rows": len(sse_rows), "szse_rows": szse_rows_total,
            "page_count": len(szse_pages), "as_of": meta.get("subname") or now.date().isoformat(),
            "index_count": len(by_index), "fund_count": len(master),
            "unmapped_count": len(unmapped),
        }},
        "terms": "交易所官网公开 ETF 目录快照；仅作独立候选全集/跟踪指数映射，不替代基金合同",
        "source_urls": [SSE_URL, SZSE_URL],
        "by_index": by_index,
        "exchange_master": sorted(master),
        "unmapped": sorted(unmapped),
        "raw_sha256": {"sse_fund_list": hashlib.sha256(sse_raw).hexdigest(),
                       "szse_fund_etf_pages": szse_hashes},
    }
    core["canonical_payload_sha256"] = _canonical_hash(core)
    # 原始响应留档，供独立复核 raw hash（不进入报告交付包）。
    (CACHE_DIR / "raw_cn_sse_fund_list.json").write_bytes(sse_raw)
    (CACHE_DIR / "raw_cn_szse_fund_etf_pages.json").write_text(
        json.dumps(szse_pages, ensure_ascii=False), encoding="utf-8")
    dst = _path("cn")
    tmp = dst.with_name(dst.name + ".tmp")
    tmp.write_text(json.dumps(core, ensure_ascii=False, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    tmp.replace(dst)
    return provenance("cn") | {"fetched_at": core["fetched_at"],
                              "canonical_payload_sha256": core["canonical_payload_sha256"]}


def _path(area: str) -> pathlib.Path:
    return CACHE_DIR / f"{area}.json"


def load(area: str) -> dict[str, Any] | None:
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
    stored = obj.get("canonical_payload_sha256")
    if stored:
        body = {k: v for k, v in obj.items() if k != "canonical_payload_sha256"}
        if _canonical_hash(body) != stored:
            return None
    return obj


def rows_for(area: str, index_code: str) -> list[dict[str, Any]] | None:
    """返回该指数的 B 源候选基金记录；B 源不可用返回 None（区别于明确空表 []）。"""
    obj = load(area)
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


def candidates(area: str, index_code: str, *, as_of: Any = None) -> dict[str, Any]:
    """把 A/B 记录并集并做（可选）PIT 过滤。

    返回 ``{available, rows, union, confirmed_empty}``。B 不可用时 ``available=False``，
    ``confirmed_empty`` 恒为 False（不得证明无 ETF）。
    """
    obj = load(area)
    brows = rows_for(area, index_code)
    if obj is None or brows is None:
        return {"available": False, "rows": [], "union": None, "confirmed_empty": False}
    cutoff = as_of if as_of not in (None, "") else None
    b_codes = [{"code": r.get("stockCode"), **{k: r.get(k) for k in
                ("listing_date", "delist_date", "tracking_valid_from", "tracking_valid_to")}}
               for r in brows if r.get("stockCode")]
    u = source_rules.candidate_union([], b_codes, as_of=cutoff)
    keep = set(u.codes)
    rows = [r for r in brows if str(r.get("stockCode")) in keep]
    return {"available": True, "rows": rows, "union": u,
            "confirmed_empty": (not brows) or (not rows and bool(cutoff))}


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
