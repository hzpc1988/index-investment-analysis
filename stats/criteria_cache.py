# -*- coding: utf-8 -*-
"""条件3/4 结果缓存：同一份日频/分位/费率/参数只算一次。

键：市场/代码；签名覆盖日频估值、点位、全收益、分位、mask、当前分位、
费率与参数。日频字段与缓存格式都带版本前缀，旧缓存不会误命中。
结果只包含纯统计对象，报告仍按当前行重建。
"""
from __future__ import annotations

import gzip
import hashlib
import os
import pickle
from typing import Any

import config
from stats import criteria

CACHE_VERSION = "criteria-cache-v2"


def _path(area: str, code: str):
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in f"{area}_{code}")
    return config.CACHE_DIR / "derived" / "criteria" / f"{safe}.pkl"


def _sig(daily: list[Any], pcts: dict, masks: dict, current: dict,
         annual_fee: float, params: dict) -> str:
    h = hashlib.sha256()
    h.update(CACHE_VERSION.encode() + b"\n")
    for p in daily:
        h.update(str(getattr(p, "date", ""))[:10].encode())
        # 条件判定用 cp，全收益/分红用 r_cp，估值贡献用 pe/pb/ps；
        # 任一日频字段变化都必须使缓存失效（v489 修复漏 cp/r_cp）。
        for f in ("cp", "r_cp", "pe", "pb", "ps"):
            v = getattr(p, f, None)
            h.update(b"|" + (b"" if v is None else repr(float(v)).encode()))
        h.update(b"\n")
    for m in ("PE", "PB", "PS"):
        h.update(repr(pcts.get(m)).encode())
        h.update(repr(masks.get(m)).encode())
        h.update(repr(current.get(m)).encode())
    h.update(repr(float(annual_fee)).encode())
    h.update(repr(sorted((k, str(v)) for k, v in params.items())).encode())
    return h.hexdigest()


def load(area: str, code: str, daily: list[Any], pcts: dict, masks: dict,
         current: dict, annual_fee: float, params: dict):
    try:
        p = _path(area, code)
        if not p.is_file():
            return None
        sig = _sig(daily, pcts, masks, current, annual_fee, params)
        try:
            with gzip.open(p, "rb") as f:
                obj = pickle.load(f)
        except OSError:
            with p.open("rb") as f:
                obj = pickle.load(f)
        if (isinstance(obj, dict) and obj.get("version") == CACHE_VERSION
                and obj.get("sig") == sig):
            return obj.get("tests")
    except Exception:  # noqa: BLE001
        pass
    return None


def save(area: str, code: str, daily: list[Any], pcts: dict, masks: dict,
         current: dict, annual_fee: float, params: dict, tests: Any) -> None:
    try:
        p = _path(area, code)
        p.parent.mkdir(parents=True, exist_ok=True)
        sig = _sig(daily, pcts, masks, current, annual_fee, params)
        tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
        with gzip.open(tmp, "wb") as f:
            pickle.dump({"version": CACHE_VERSION, "sig": sig, "tests": tests},
                        f, protocol=4)
        tmp.replace(p)
    except Exception:  # noqa: BLE001
        pass


def get_or_compute(area: str, code: str, daily: list[Any], pcts: dict, masks: dict,
                   current: dict, annual_fee: float, params: dict, **kwargs):
    # 额外 kwargs 可能含不可序列化的回调/外部数据，无法安全纳入签名；
    # 生产调用不带 kwargs。带 kwargs 时绕过缓存，避免复用错结果。
    if kwargs:
        return criteria.summary_for_screen(
            daily, pcts, masks, current,
            max_quarters=params["max_quarters"],
            annual_fee=annual_fee,
            trade_cost=params["trade_cost"], **kwargs)
    cached = load(area, code, daily, pcts, masks, current, annual_fee, params)
    if cached is not None:
        return cached
    tests = criteria.summary_for_screen(
        daily, pcts, masks, current,
        max_quarters=params["max_quarters"],
        annual_fee=annual_fee,
        trade_cost=params["trade_cost"], **kwargs)
    save(area, code, daily, pcts, masks, current, annual_fee, params, tests)
    return tests
