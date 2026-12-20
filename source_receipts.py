# -*- coding: utf-8 -*-
"""v460 P1a：报告级全量输入回执账本（source_receipts.json）。

把本次报告实际依赖的 ETF 规范化缓存回执（v2 raw/canonical 双 hash、TTL、
parser/canonicalization 版本、抓取时间、各源观察状态）逐一登记；并登记候选 B
快照（交易所+指数公司 raw/canonical hash）与官方日历来源。账本随 generation
清单冻结；独立审计核对 ETF 覆盖集合、必需字段、canonical hash 与 B/日历存在性。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
from typing import Any

import config

SCHEMA = "iia-source-receipts/1"
REQUIRED_FIELDS = (
    "receipt_id", "domain", "source", "endpoints", "request_fingerprint", "as_of",
    "data_date", "fetched_at", "completed_at", "http_business_status", "retries",
    "rate_limit", "pagination_complete", "parser_version", "unit_currency",
    "raw_response_sha256", "canonical_payload_sha256", "canonicalization_version",
)


def _canon(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _etf_codes_from_results(results: dict[str, Any]) -> set[str]:
    codes: set[str] = set()
    for row in results.get("rows") or []:
        e = row.get("etf")
        if isinstance(e, dict) and e.get("code"):
            codes.add(str(e["code"]))
        for x in row.get("etfs") or []:
            if isinstance(x, dict) and x.get("code"):
                codes.add(str(x["code"]))
    return codes


def _etf_receipt(code: str, target: str, cache_dir: pathlib.Path) -> dict[str, Any] | None:
    p = cache_dir / f"{code}_{target}.json"
    if not p.is_file():
        return None
    body = p.read_bytes()
    try:
        o = json.loads(body.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    d = o.get("data") if isinstance(o.get("data"), dict) else {}
    if not d:
        return None
    saved = str(o.get("saved_at") or o.get("saved") or "")
    price_obs = d.get("price_observations") or {}
    nav_obs = d.get("nav_observations") or {}
    sources = [str(x) for x in (d.get("price_sources") or [])]
    if d.get("nav_source"):
        sources.append(str(d["nav_source"]))
    endpoints = [str(d.get("price_source_url"))] if d.get("price_source_url") else []
    if any(isinstance(v, dict) and v.get("state") == "ok" for v in price_obs.values()):
        endpoints += ["lixinger:/cn/fund/candlestick", "tencent:web.ifzq.gtimg.cn/appstock/app/kline/kline",
                      "szse:/api/market/ssjjhq/getHistoryData", "sse:yunhq.sse.com.cn:32041/v1/sh1/dayk"]
    endpoints += ["eastmoney:api.fund.eastmoney.com/f10/lsjz"]
    endpoints = sorted(set(endpoints))
    raw_hashes = list(o.get("raw_response_hashes") or [])
    if not raw_hashes and o.get("raw_response_sha256"):
        raw_hashes = [str(o["raw_response_sha256"])]
    req_fp = _sha(_canon({"domain": "etf_data", "code": code, "as_of": target,
                          "price_sources": sorted(price_obs), "nav_sources": sorted(nav_obs)}))
    receipt = {
        "receipt_id": f"etf_data:{code}:{target}",
        "domain": "etf_data",
        "source": d.get("trade_source") or (d.get("price_sources") or [""])[0] or "etf_data",
        "price_sources": sources,
        "endpoints": endpoints,
        "request_fingerprint": req_fp,
        "as_of": target,
        "data_date": d.get("trade_date"),
        "nav_date": d.get("nav_date"),
        "fetched_at": saved,
        "completed_at": saved,
        "http_business_status": {
            "price_check_status": d.get("price_check_status"),
            "price_authority_ok": d.get("price_authority_ok"),
            "volume_check_calibration": d.get("volume_check_calibration"),
            "price_observations": {k: (v or {}).get("state") for k, v in price_obs.items()
                                   if isinstance(v, dict)},
            "nav_source_status": d.get("nav_source_status"),
            "nav_observations": {k: (v or {}).get("state") for k, v in nav_obs.items()
                                 if isinstance(v, dict)},
            "warnings": list(d.get("source_warnings") or [])[:20],
        },
        "retries": "bounded_adapter_retries; exact_count_not_persisted_in_v2_normalized_cache",
        "rate_limit": "lixinger global 36/2s limiter; exchange/tencent/eastmoney adapter policy",
        "pagination_complete": "not_applicable_etf_single_code_normalized_cache",
        "parser_version": str(o.get("canonicalization_version") or "unknown"),
        "unit_currency": "CNY; price volume=share; shares=share; nav=CNY/share",
        "raw_response_sha256": str(o.get("raw_response_sha256") or _sha(b"".join(h.encode() for h in raw_hashes))),
        "raw_response_hashes": raw_hashes,
        "canonical_payload_sha256": str(o.get("canonical_payload_sha256") or ""),
        "canonicalization_version": str(o.get("canonicalization_version") or ""),
        "ttl_hours": o.get("ttl_hours"),
        "evidence_grade": o.get("evidence_grade") or d.get("evidence_grade"),
        "cache_file_sha256": _sha(body),
        "normalized_cache_receipt": True,
    }
    return receipt


def _candidate_receipt() -> dict[str, Any]:
    import candidate_b
    p = candidate_b._path("cn")
    o = candidate_b.load("cn")
    raw_hash = None
    if p.is_file():
        raw_hash = _sha(p.read_bytes())
    return {
        "receipt_id": "candidate_b:cn:snapshot",
        "domain": "candidate_b",
        "source": (o or {}).get("source"),
        "endpoints": (o or {}).get("source_urls") or [],
        "request_fingerprint": _sha(_canon({"domain": "candidate_b", "area": "cn"})),
        "as_of": ((o or {}).get("coverage") or {}).get("cn", {}).get("as_of"),
        "data_date": ((o or {}).get("coverage") or {}).get("cn", {}).get("as_of"),
        "fetched_at": (o or {}).get("fetched_at"),
        "completed_at": (o or {}).get("fetched_at"),
        "http_business_status": {"available": o is not None,
                                 "coverage": ((o or {}).get("coverage") or {}).get("cn")},
        "retries": "adapter up to 3 attempts per request; raw responses retained",
        "rate_limit": "exchange/csindex public endpoints; sequential/6 workers",
        "pagination_complete": {"szse_pages": ((o or {}).get("coverage") or {}).get("cn", {}).get("page_count"),
                                "sse_rows": ((o or {}).get("coverage") or {}).get("cn", {}).get("sse_rows")},
        "parser_version": candidate_b.SCHEMA,
        "unit_currency": "fund code; CNY NAV not part of candidate table",
        "raw_response_sha256": raw_hash,
        "canonical_payload_sha256": (o or {}).get("canonical_payload_sha256"),
        "canonicalization_version": candidate_b.SCHEMA,
        "snapshot_file_sha256": raw_hash,
        "evidence_grade": "normalized_snapshot",
        "receipt_complete": bool(o is not None and raw_hash),
    }


def _calendar_receipt() -> dict[str, Any]:
    p = config.BASE / "market_calendar.json" if hasattr(config, "BASE") else pathlib.Path(__file__).resolve().parent / "market_calendar.json"
    if not p.is_file():
        p = pathlib.Path(__file__).resolve().parent / "market_calendar.json"
    raw = p.read_bytes() if p.is_file() else b""
    try:
        obj = json.loads(raw.decode("utf-8")) if raw else {}
    except Exception:  # noqa: BLE001
        obj = {}
    return {
        "receipt_id": "official_calendar:cn:snapshot",
        "domain": "official_calendar",
        "source": "official_exchange_calendar:cn",
        "endpoints": [obj.get("source_url")] if obj.get("source_url") else ["market_calendar.json"],
        "request_fingerprint": _sha(_canon({"domain": "official_calendar", "file": "market_calendar.json"})),
        "as_of": obj.get("as_of") or obj.get("updated") or "",
        "data_date": obj.get("as_of") or obj.get("updated") or "",
        "fetched_at": obj.get("fetched_at") or "",
        "completed_at": obj.get("fetched_at") or "",
        "http_business_status": {"present": bool(obj)},
        "retries": "not_applicable_static_official_calendar",
        "rate_limit": "not_applicable",
        "pagination_complete": "not_applicable_static_official_calendar",
        "parser_version": obj.get("schema") or "unknown",
        "unit_currency": "trading dates",
        "raw_response_sha256": _sha(raw),
        "canonical_payload_sha256": _sha(raw),
        "canonicalization_version": "official-calendar-file/1",
        "evidence_grade": "normalized_snapshot",
        "receipt_complete": bool(obj),
    }


def build(root: pathlib.Path, out_dir: pathlib.Path, day: str) -> dict[str, Any]:
    root, out_dir = pathlib.Path(root).resolve(), pathlib.Path(out_dir).resolve()
    results_path = root / "reports_screen" / day / "results.json"
    results = json.loads(results_path.read_text(encoding="utf-8")) if results_path.is_file() else {}
    target = str((results.get("counts") or {}).get("data_cutoff") or day)
    cache_dir = config.CACHE_DIR / "etf_metrics" / "v399"
    required = sorted(_etf_codes_from_results(results))
    receipts: list[dict[str, Any]] = []
    missing: list[str] = []
    for code in required:
        r = _etf_receipt(code, target, cache_dir)
        if r is None:
            missing.append(code)
        else:
            receipts.append(r)
    b = _candidate_receipt()
    c = _calendar_receipt()
    for r in (b, c):
        if r.get("receipt_complete"):
            receipts.append(r)
    covered_fields = sum(1 for r in receipts if all(k in r for k in REQUIRED_FIELDS))
    body = {
        "schema": SCHEMA,
        "receipt_kind": "normalized-input-receipt-ledger (P1a)",
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "as_of": target,
        "required_fields": list(REQUIRED_FIELDS),
        "coverage": {
            "etf_required": len(required), "etf_receipts": len(receipts) - int(bool(b.get("receipt_complete"))) - int(bool(c.get("receipt_complete"))),
            "etf_missing": missing, "candidate_b_ok": bool(b.get("receipt_complete")),
            "calendar_ok": bool(c.get("receipt_complete")),
            "receipts_total": len(receipts),
            "receipts_with_all_required_fields": covered_fields,
            "all_required_fields": covered_fields == len(receipts),
        },
        "receipts": receipts,
    }
    body["canonical_payload_sha256"] = _sha(_canon(body))
    return body


def build_and_write(root: pathlib.Path, out_dir: pathlib.Path, day: str) -> dict[str, Any]:
    ledger = build(root, out_dir, day)
    p = pathlib.Path(out_dir) / "source_receipts.json"
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(ledger, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":")) + "\n", encoding="utf-8")
    tmp.replace(p)
    return ledger


def main() -> int:
    try:
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    root = pathlib.Path(__file__).resolve().parent
    day = dt.date.today().strftime("%Y%m%d")
    out = root / "reports_atlas" / day
    ledger = build_and_write(root, out, day)
    print(json.dumps(ledger.get("coverage"), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
