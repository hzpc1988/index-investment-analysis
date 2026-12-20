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
import json
import pathlib
from typing import Any

import config
import source_rules

CACHE_DIR = config.CACHE_DIR / "candidate_b"
SCHEMA = "iia-candidate-b/1"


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
            "unmapped_count": len(unmapped(area))}
