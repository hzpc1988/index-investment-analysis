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
        if (isinstance(e, dict) and e.get("code")
                and e.get("lifecycle_disqualified") is not True
                and e.get("pruned") is not True
                and e.get("verification_state") != "not_evaluated"):
            codes.add(str(e["code"]))
        for x in row.get("etfs") or []:
            if (isinstance(x, dict) and x.get("code")
                    and x.get("lifecycle_disqualified") is not True
                    and x.get("pruned") is not True
                    and x.get("verification_state") != "not_evaluated"):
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
    endpoints: list[str] = []
    _po = price_obs if isinstance(price_obs, dict) else {}
    _states = {k: str((v or {}).get("state") or "") for k, v in _po.items() if isinstance(v, dict)}
    if _states.get("lixinger_price") in ("ok", "error"):
        endpoints.append("lixinger:/cn/fund/candlestick")
    if _states.get("tencent_price") in ("ok", "error"):
        endpoints.append("tencent:web.ifzq.gtimg.cn/appstock/app/kline/kline")
    if _states.get("exchange_eod") in ("ok", "error"):
        endpoints.append(str((_po.get("exchange_eod") or {}).get("source_url") or "exchange:eod"))
    _warn = " ".join(str(x) for x in (d.get("source_warnings") or []))
    if "ly fees:" in _warn:
        endpoints.append("lixinger:/cn/fund/fees")
    if "ly nav:" in _warn or _states.get("lixinger_net_value") in ("ok", "error"):
        endpoints.append("lixinger:/cn/fund/net-value")
    if "eastmoney nav:" in _warn or any(str((v or {}).get("state")) in ("ok", "error")
                                         for k, v in (nav_obs if isinstance(nav_obs, dict) else {}).items()
                                         if isinstance(v, dict) and "eastmoney" in str(k)):
        endpoints.append("eastmoney:api.fund.eastmoney.com/f10/lsjz")
    if d.get("shares_source"):
        endpoints.append(f"exchange-shares:{d.get('shares_source')}")
    if d.get("fee_source"):
        endpoints.append(f"fee-source:{d.get('fee_source')}")
    endpoints = sorted(set(endpoints))
    raw_hashes = list(o.get("raw_response_hashes") or [])
    if not raw_hashes:
        return None
    primary_raw = raw_hashes[0]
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
        "retries": "exact_count_not_persisted_in_v2_normalized_cache (bounded adapter retries)",
        "rate_limit": "lixinger global 36/2s limiter; exchange/tencent/eastmoney adapter policy",
        "pagination_complete": "not_applicable_etf_single_code_normalized_cache",
        "parser_version": str(o.get("canonicalization_version") or "unknown"),
        "unit_currency": "CNY; price volume=share; shares=share; nav=CNY/share",
        "raw_response_sha256": primary_raw,
        "raw_response_hashes": raw_hashes,
        "raw_response_aggregate_sha256": o.get("raw_response_sha256"),
        "canonical_payload_sha256": str(o.get("canonical_payload_sha256") or ""),
        "canonicalization_version": str(o.get("canonicalization_version") or ""),
        "ttl_hours": o.get("ttl_hours"),
        "evidence_grade": o.get("evidence_grade") or d.get("evidence_grade"),
        "cache_file_sha256": _sha(body),
        "normalized_cache_receipt": True,
    }
    return receipt


def _candidate_receipt(as_of: str | None = None) -> dict[str, Any]:
    import candidate_b
    p = candidate_b._path("cn")
    # 候选 B 允许按 T/T-1/T-2 使用历史快照：回执必须绑定实际使用的那份快照，
    # 不能拿“当前快照必须够新”去要求一个按规则回退的历史快照。先按 as_of
    # 走 candidate_b 的正式加载（含 TTL/闸门校验）；当前快照不匹配时再读
    # 历史归档，并同样校验快照规范哈希与 gate。
    o = candidate_b.load("cn", as_of=as_of) if as_of else candidate_b.load("cn")
    _fallback_snapshot = False
    if o is None and as_of:
        _hd = candidate_b._history_dir()
        _sp = _hd / f"cn_{as_of}.json"
        _gp = _hd / f"cn_{as_of}.gate.json"
        try:
            _o = json.loads(_sp.read_text(encoding="utf-8"))
            _g = json.loads(_gp.read_text(encoding="utf-8"))
            if candidate_b._snapshot_valid(_o) and candidate_b._gate_matches(_o, _g):
                o = _o
                p = _sp
                _fallback_snapshot = True
        except Exception:  # noqa: BLE001
            o = None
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
        "candidate_b_snapshot_as_of": str((((o or {}).get("coverage") or {}).get("cn") or {}).get("as_of") or "")[:10],
        "candidate_b_fallback_snapshot": _fallback_snapshot,
        "evidence_grade": "normalized_snapshot",
        "receipt_complete": bool(o is not None and raw_hash),
    }


def _calendar_receipt() -> dict[str, Any]:
    import official_calendar
    p = official_calendar.calendar_path()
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
        "as_of": f"{((obj.get('markets') or {}).get('cn') or {}).get('coverage_start')}..{((obj.get('markets') or {}).get('cn') or {}).get('coverage_end')}",
        "data_date": ((obj.get('markets') or {}).get('cn') or {}).get('coverage_end') or "",
        "fetched_at": obj.get("generated_at") or "",
        "completed_at": obj.get("generated_at") or "",
        "http_business_status": {"present": bool(obj), "valid": official_calendar.load("cn") is not None},
        "retries": "not_applicable_static_official_calendar",
        "rate_limit": "not_applicable",
        "pagination_complete": "not_applicable_static_official_calendar",
        "parser_version": obj.get("schema") or "unknown",
        "unit_currency": "trading dates",
        "raw_response_sha256": _sha(raw),
        "canonical_payload_sha256": _sha(raw),
        "canonicalization_version": "official-calendar-file/1",
        "evidence_grade": "normalized_snapshot",
        "receipt_complete": bool(obj) and official_calendar.load("cn") is not None,
    }


def build(root: pathlib.Path, out_dir: pathlib.Path, day: str) -> dict[str, Any]:
    root, out_dir = pathlib.Path(root).resolve(), pathlib.Path(out_dir).resolve()
    results_path = root / "reports_screen" / day / "results.json"
    results = json.loads(results_path.read_text(encoding="utf-8")) if results_path.is_file() else {}
    _counts = results.get("counts") or {}
    target = str(_counts.get("data_cutoff") or day)
    _area_end = _counts.get("conservative_data_end_by_area") or {}
    cache_dir = config.CACHE_DIR / "etf_metrics" / "v399"
    # v461：按每行 data_end/area 实际缓存目标日匹配，不能拿全局 data_cutoff 匹配所有市场。
    expected: dict[str, str] = {}
    for row in results.get("rows") or []:
        # ETF 数据按目标交易日 T（target_date）抓取并写入缓存；行情实际日期
        # （data_end）可晚于/早于 T（如盘前 T-1）。回执必须匹配缓存 as_of。
        _t = str(row.get("target_date") or row.get("data_end")
                 or _area_end.get(row.get("area")) or target)
        e = row.get("etf")
        if (isinstance(e, dict) and e.get("code")
                and e.get("lifecycle_disqualified") is not True
                and e.get("pruned") is not True
                and e.get("verification_state") != "not_evaluated"):
            expected[str(e["code"])] = _t
        for x in row.get("etfs") or []:
            if (isinstance(x, dict) and x.get("code")
                    and x.get("lifecycle_disqualified") is not True
                    and x.get("pruned") is not True
                    and x.get("verification_state") != "not_evaluated"):
                expected[str(x["code"])] = _t
    required = sorted(expected)
    receipts: list[dict[str, Any]] = []
    missing: list[str] = []
    for code in required:
        r = _etf_receipt(code, expected[code], cache_dir)
        if r is None:
            missing.append(f"{code}@{expected[code]}")
        else:
            receipts.append(r)
    _cb_dates = sorted({str(row.get("candidate_b_date") or "")[:10]
                        for row in results.get("rows") or []
                        if str(row.get("candidate_b_date") or "").strip()})
    b = _candidate_receipt(_cb_dates[0] if len(_cb_dates) == 1 else None)
    if not b.get("receipt_complete") and _cb_dates:
        for _d in _cb_dates:
            b = _candidate_receipt(_d)
            if b.get("receipt_complete"):
                break
    if isinstance(b, dict):
        b["candidate_b_snapshot_dates_used"] = _cb_dates
    c = _calendar_receipt()
    for r in (b, c):
        if r.get("receipt_complete"):
            receipts.append(r)
    covered_fields = sum(1 for r in receipts if all(k in r for k in REQUIRED_FIELDS))
    body = {
        "schema": SCHEMA,
        "receipt_kind": "normalized-snapshot-input-receipt-ledger (not raw HTTP transaction trace)",
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "as_of": target,
        "etf_target_by_code": expected,
        "required_fields": list(REQUIRED_FIELDS),
        "coverage": {
            "etf_required": len(required), "etf_receipts": len(receipts) - int(bool(b.get("receipt_complete"))) - int(bool(c.get("receipt_complete"))),
            "etf_missing": missing, "candidate_b_ok": bool(b.get("receipt_complete")),
            "calendar_ok": bool(c.get("receipt_complete")),
            "receipts_total": len(receipts),
            "receipts_with_all_required_fields": covered_fields,
            "all_required_fields": covered_fields == len(receipts),
            "scope": "etf_data + candidate_b + official_calendar normalized receipts",
            "all_report_inputs_covered": False,
            "note": "本账本不冒充全来源 P1a 原始 HTTP 回执：指数估值/财务/distribution 输入回执未在此账本；retry/rate_limit 为策略记录，逐次 HTTP trace 未保存",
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
