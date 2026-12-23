# -*- coding: utf-8 -*-
"""目标指数、目标报告期的理杏仁缺口核验状态机（只查有缺口的指数）。

状态 A/D 为失败/未核实；B 为查到并验真的可用记录（由 resolve_financial_gaps 回填重算）；
C 为有记录但所需字段缺失/不可用；E 为确认理杏仁无非核心季报记录（仅缺Q1/Q3，6个月）；
G 为数值序列质量异常；H 为核心半年报/年报期缺失。标签仅说明理杏仁指数口径，不是发行人未披露。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
import threading

import config

GAP_MARKER = "核查理杏仁季度数据未披露。系最新报告期日期较上一期报告期日期环比"
DATA_ANOMALY_LABEL = "数据异常待核/口径断点"
LEDGER_DIR = config.CACHE_DIR / "fs_gaps"
_CACHE: dict[tuple, dict] = {}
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


def _date_ok(v, as_of) -> dt.date | None:
    try:
        d = dt.date.fromisoformat(str(v or "")[:10])
    except ValueError:
        return None
    if d.year < 1990 or (as_of is not None and d > as_of):
        return None
    return d


def _usable_point(row, period: dt.date, as_of: dt.date | None, code: str, area: str = "cn"):
    """返回(valid FinPoint|None, 原因)。只用原始定期报告、reportDate≤cutoff、最早可见版本。"""
    import contracts
    if _period_of_row(row) != period.isoformat():
        return None, "报告期不匹配"
    rt = str(row.get("reportType") or "")
    month = period.month
    allowed_types = {3: {"first_quarterly_report", "first_quarter_report", "quarterly_report"},
                     6: {"interim_report", "semiannual_report", "quarterly_report"},
                     9: {"third_quarterly_report", "third_quarter_report", "quarterly_report"},
                     12: {"annual_report", "quarterly_report"}}.get(month, set())
    if allowed_types and rt not in allowed_types:
        return None, f"报告类型不匹配:{rt or '缺失'}"
    rd = _date_ok(row.get("reportDate"), as_of)
    if rd is None:
        return None, "reportDate非法或晚于数据截止日"
    pts, _ = contracts.normalize_fin([row], code=code, area=area)
    pts = [p for p in pts if p.period == period]
    if not pts or not any(getattr(pts[0], f) is not None for f in ("np_ttm", "equity", "revenue_ttm")):
        return None, "理杏仁有记录但所需财务字段缺失/不可用"
    return pts[0], ""


def _append_ledger(entry: dict) -> None:
    try:
        with _LOCK:
            LEDGER_DIR.mkdir(parents=True, exist_ok=True)
            with (LEDGER_DIR / "evidence.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass


def verify_missing_quarters(ds, code: str, area: str, missing_periods,
                            *, fs_table_type: str | None = None, metrics=None,
                            as_of=None, allow_backfill: bool = True) -> dict:
    """逐期定向查询；B 返回原始可用行；C 记录存在但字段不可用；D 未核实；
    E 确认理杏仁无非核心季报记录（只缺Q1/Q3）；H 核心半年报/年报期缺失。"""
    from data_source import _NoData
    asof = _date_ok(as_of, None) if as_of is not None else None
    route = config.route_of(area) if area else config.route_of_code(code)
    area = route.area
    subtype = fs_table_type or route.fs_subtype
    url = route.fs_url_for(subtype)
    use_metrics = list(metrics or route.fin_metrics)
    verified, found, unverified, results = [], [], [], {}
    checked = []
    for raw_p in missing_periods:
        p = raw_p if isinstance(raw_p, dt.date) else dt.date.fromisoformat(str(raw_p)[:10])
        iso = p.isoformat(); checked.append(iso)
        core = p.month in (6, 12)
        key = (code, area, subtype, iso, tuple(use_metrics), asof.isoformat() if asof else None)
        with _LOCK:
            cached = _CACHE.get(key)
        if cached is not None:
            res = cached
        else:
            res = {"period": iso, "state": "D", "detail": "", "usable_rows": [],
                   "report_type": "", "report_date": "", "evidence_id": ""}
            # v465：随 evidence 持久化本次查询的原始观测。非空行必须保留整包原始
            # data 行（不只 usable_rows/state），否则独立 oracle 无法重分类 B/C/H/D；
            # 空响应仍沿用既有 outcome=empty 语义（E/核心 H 的判定不变）。
            observation: dict = {}
            q_start = dt.date(p.year, p.month - 2, 1)
            body = {"stockCodes": [code], "startDate": q_start.isoformat(),
                    "endDate": p.isoformat(), "metricsList": use_metrics}
            try:
                obj = ds._call(url, lambda tok, body=body: {**body, "token": tok})
                rows = obj.get("data") or []
                if isinstance(rows, dict):
                    rows = [rows]
                raw_hash = hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
                # v470 B5：随 gap_results 返回冻结的完整原始响应对象（含原样 data），供
                # single_oracle_ext._compact_gap 重算 raw_sha256 并独立重分类 B/C/H/D。
                # raw_hash 正是对同一 obj 的 canonical（sort_keys、默认分隔符）哈希；
                # raw_rows 仍等于归一化后的候选行数（list data 时即 len(data)）。
                res["raw_response"] = obj
                hits = [r for r in rows if isinstance(r, dict) and _period_of_row(r) == iso]
                if hits:
                    # 同一报告期多版本：仅在可见且为正式期报的版本中取 reportDate 最早者。
                    cand = []
                    for r in hits:
                        pt, why = _usable_point(r, p, asof, code, area=area)
                        cand.append((r, pt, why))
                    usable = [(r, pt) for r, pt, why in cand if pt is not None]
                    if usable:
                        r, pt = min(usable, key=lambda rp: str(rp[0].get("reportDate") or ""))
                        # 若存在更早披露的不可用空壳，则不能用更晚重述版回填；
                        empties = [r0 for r0, pt0, why0 in cand if pt0 is None and "字段" in why0]
                        if empties and str(min(empties, key=lambda r0: str(r0.get("reportDate") or "")).get("reportDate") or "") < str(r.get("reportDate") or ""):
                            res["state"] = "C"; res["detail"] = "理杏仁有记录但存在更早空壳/仅后续重述版，不可用于回填"
                        else:
                            res["state"] = "B"; res["detail"] = "有效定期报告原版"; res["usable_rows"] = [r]
                            res["report_type"] = str(r.get("reportType") or "")
                            res["report_date"] = str(r.get("reportDate") or "")[:10]
                    else:
                        res["state"] = "C"
                        res["detail"] = cand[0][2] or "理杏仁有记录但所需财务字段缺失/不可用"
                else:
                    res["state"] = "H" if core else "E"
                    res["detail"] = "核心定期报告期不可得（理杏仁季度查询无记录）" if core else "理杏仁该季度查询无记录"
                    if not core:
                        verified.append(iso)
                res["raw_sha256"] = raw_hash; res["raw_rows"] = len(rows)
                res["url"] = url; res["fs_table_type"] = subtype
                if rows:
                    # 非空候选行连同完整原始响应对象冻结，保证后续可校验
                    # raw_sha256 ↔ raw_response ↔ rows 的绑定关系。
                    observation = {"outcome": "rows", "rows": rows,
                                   "raw_response": obj}
                else:
                    observation = {"outcome": "empty"}
            except _NoData:
                res["state"] = "H" if core else "E"
                res["detail"] = "核心定期报告期不可得（理杏仁无数据）" if core else "理杏仁该季度查询无数据"
                if not core:
                    verified.append(iso)
                res["url"] = url; res["fs_table_type"] = subtype
                observation = {"outcome": "no_data"}
            except Exception as e:  # noqa: BLE001 - 失败绝不冒充未披露
                res["state"] = "D"; res["detail"] = f"{type(e).__name__}:{str(e)[:160]}"
                observation = {"outcome": "error", "error_detail": res["detail"]}
            res["evidence_id"] = hashlib.sha256(f"{key}|{res['state']}|{res.get('raw_sha256','')}".encode()).hexdigest()[:16]
            _append_ledger({"ts": dt.datetime.now().isoformat(timespec="seconds"),
                            "code": code, "area": area, "subtype": subtype, "period": iso,
                            "state": res["state"], "detail": res["detail"],
                            "url": url, "metrics_count": len(use_metrics),
                            "metrics": list(use_metrics), "as_of": str(as_of),
                            "raw_sha256": res.get("raw_sha256",""), "raw_rows": res.get("raw_rows"),
                            "evidence_id": res["evidence_id"], **observation})
            with _LOCK:
                _CACHE[key] = res
        results[iso] = res
        if res["state"] in ("C", "H"):
            found.append({"period": iso, "detail": res["detail"], "state": res["state"]})
        elif res["state"] == "D":
            unverified.append({"period": iso, "reason": res["detail"]})
        # verified list was filled on fresh E only; rebuild from results for cache hits
    verified = [iso for iso, r in results.items() if r["state"] == "E"]
    return {"source": "lixinger", "code": code, "checked": checked,
            "verified": verified, "found": found, "unverified": unverified,
            "results": results,
            "all_verified": bool(checked) and all(r["state"] == "E" for r in results.values())}


def resolve_financial_gaps(ds, code: str, area: str, fin_points,
                           *, fs_table_type: str | None = None, metrics=None,
                           as_of=None, max_rounds: int = 8):
    """有缺口才定向查；B 可用记录回填、归并、循环重查直至缺口闭合；返回(合并后点, 核查结果)。"""
    import contracts
    area = config.route_of(area).area if area else config.route_of_code(code).area
    pts = [p for p in fin_points if as_of is None or p.visible_from <= as_of]
    all_results: dict[str, dict] = {}
    for _ in range(max_rounds):
        per = sorted({p.period for p in pts})
        gaps = []
        for a, b in zip(per, per[1:]):
            gaps.extend(missing_quarter_ends(a, b))
        gaps = [d for d in sorted(set(gaps)) if d.isoformat() not in all_results or all_results[d.isoformat()]["state"] == "D"]
        if not gaps:
            break
        vr = verify_missing_quarters(ds, code, area, gaps, fs_table_type=fs_table_type,
                                     metrics=metrics, as_of=as_of)
        all_results.update(vr["results"])
        added = []
        existing = {p.period for p in pts}
        for iso, r in vr["results"].items():
            if r["state"] == "B" and r.get("usable_rows") and dt.date.fromisoformat(iso) not in existing:
                for row in r["usable_rows"]:
                    newpts, _ = contracts.normalize_fin([row], code=code, area=area)
                    for np in newpts:
                        if np.period == dt.date.fromisoformat(iso) and (as_of is None or np.visible_from <= as_of):
                            added.append(np)
        if not added:
            break
        pts.extend(added)
    return sorted(pts, key=lambda p: (p.period, p.visible_from)), all_results


def detect_financial_anomalies(fin_points) -> dict[dt.date, str]:
    """识别疑似样本/口径/单位断点：相邻实际期间营收TTM、净资产、净利润TTM同时>50%下滑；
    从首次异常期起向后的报告期全部打标，防未来回归。仅作质量待核，不据此定业绩下降。"""
    pts = [p for p in fin_points if p.period is not None]
    by: dict[dt.date, object] = {}
    for p in pts:
        old = by.get(p.period)
        vf = getattr(p, "visible_from", None)
        old_vf = getattr(old, "visible_from", None) if old is not None else None
        if old is None or (vf is not None and (old_vf is None or vf < old_vf)):
            by[p.period] = p
    actual = [p for _, p in sorted(by.items())]
    flagged: dict[dt.date, str] = {}
    reason = "相邻实际报告期营收TTM、净资产、净利润TTM同时下滑>50%，疑似样本/口径/单位断点"
    for prev, cur in zip(actual, actual[1:]):
        vals = [(getattr(prev, f), getattr(cur, f)) for f in ("revenue_ttm", "equity", "np_ttm")]
        if all(a is not None and b is not None and a > 0 and b > 0 and (b / a) < 0.5 for a, b in vals):
            if not flagged:
                flagged[cur.period] = reason
    if flagged:
        first = min(flagged)
        for p in actual:
            if p.period >= first:
                flagged[p.period] = reason
    return flagged
