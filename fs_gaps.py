# -*- coding: utf-8 -*-
"""目标指数、目标报告期的理杏仁季度缺口核查（只查有缺口的指数，不扫全市场）。

核查只说明理杏仁开放接口对“该指数、该季度报告期”没有返回财务记录；
不等于指数成分公司未披露，也不等于其它数据源没有。
"""
from __future__ import annotations

import datetime as dt
import threading

import config

GAP_MARKER = "核查理杏仁季度数据未披露。系最新报告期日期较上一期报告期日期环比"
_CACHE: dict[tuple, tuple[str, str]] = {}
_LOCK = threading.Lock()


def _quarter_idx(d: dt.date | str) -> int:
    if isinstance(d, str):
        d = dt.date.fromisoformat(d[:10])
    return d.year * 4 + (d.month - 1) // 3


def quarter_end(qidx: int) -> dt.date:
    year, q0 = divmod(qidx, 4)
    month = q0 * 3 + 3
    return dt.date(year, month, 31 if month in (3, 12) else 30)


def missing_quarter_ends(prev_period, cur_period) -> list[dt.date]:
    """两个实际报告期之间缺失的自然季度末（不含两端）。"""
    a, b = _quarter_idx(prev_period), _quarter_idx(cur_period)
    if b - a <= 1:
        return []
    return [quarter_end(q) for q in range(a + 1, b)]


def _period_of_row(row) -> str:
    for k in ("standardDate", "date", "period"):
        v = row.get(k) if isinstance(row, dict) else None
        if v:
            return str(v)[:10]
    return ""


def verify_missing_quarters(ds, code: str, area: str, missing_periods,
                            *, fs_table_type: str | None = None,
                            metrics=None) -> dict:
    """逐季度定向请求理杏仁；仅把明确无记录的季度判为 verified。"""
    from data_source import _NoData

    route = config.route_of(area) if area else config.route_of_code(code)
    subtype = fs_table_type or route.fs_subtype
    url = route.fs_url_for(subtype)
    use_metrics = list(metrics or route.fin_metrics)
    verified: list[str] = []
    found: list[dict] = []
    unverified: list[dict] = []
    checked: list[str] = []
    for raw_p in missing_periods:
        p = raw_p if isinstance(raw_p, dt.date) else dt.date.fromisoformat(str(raw_p)[:10])
        iso = p.isoformat()
        checked.append(iso)
        key = (code, area, subtype, iso, tuple(use_metrics))
        with _LOCK:
            hit = _CACHE.get(key)
        if hit is not None:
            kind, detail = hit
            if kind == "verified":
                verified.append(iso)
            elif kind == "found":
                found.append({"period": iso, "detail": detail})
            else:
                unverified.append({"period": iso, "reason": detail})
            continue
        q_start = dt.date(p.year, p.month - 2, 1)
        try:
            obj = ds._call(url, lambda tok, p=p, q_start=q_start: {
                "token": tok, "stockCodes": [code],
                "startDate": q_start.isoformat(), "endDate": p.isoformat(),
                "metricsList": use_metrics,
            })
            rows = obj.get("data") or []
            if isinstance(rows, dict):
                rows = [rows]
            hits = [r for r in rows if isinstance(r, dict) and _period_of_row(r) == iso]
            if hits:
                detail = hits[0].get("reportType") or "record present"
                found.append({"period": iso, "detail": f"found:{detail}"})
                with _LOCK:
                    _CACHE[key] = ("found", f"found:{detail}")
            else:
                verified.append(iso)
                with _LOCK:
                    _CACHE[key] = ("verified", "no_record")
        except _NoData:
            verified.append(iso)
            with _LOCK:
                _CACHE[key] = ("verified", "no_data")
        except Exception as e:  # noqa: BLE001 - 核查失败绝不冒充“未披露”
            reason = f"{type(e).__name__}:{str(e)[:120]}"
            unverified.append({"period": iso, "reason": reason})
    return {"source": "lixinger", "code": code, "checked": checked,
            "verified": verified, "found": found, "unverified": unverified,
            "all_verified": bool(checked) and not found and not unverified}
