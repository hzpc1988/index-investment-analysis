# -*- coding: utf-8 -*-
"""共享日频派生缓存：扩展分位 + 分区 mask。

设计原则：
- 缓存键 = 市场/代码；签名 = 日期 + PE/PB/PS 值序列摘要。
- 任何历史回补/修订导致签名改变，自动重算。
- 只缓存 pcts/masks，不缓存 DailyPoint；报告仍按原数据重建。
"""
from __future__ import annotations

import gzip
import hashlib
import os
import pickle
from typing import Any

import config
from stats import percentile

_CACHE_ROOT = config.CACHE_DIR / "derived" / "pcts"
_FIELDS = (("PE", "pe"), ("PB", "pb"), ("PS", "ps"))
_DEP_HASH = hashlib.sha256()
for _rel in ("contracts.py", "stats/percentile.py", "stats/market_data.py"):
    _fp = config.BASE_DIR / _rel
    if _fp.is_file():
        _DEP_HASH.update(_rel.encode()); _DEP_HASH.update(_fp.read_bytes())


def _signature(daily: list[Any]) -> str:
    h = hashlib.sha256(b"valuation-order-v3-day-window\n" + _DEP_HASH.hexdigest().encode())
    for p in daily:
        h.update(str(getattr(p, "date", ""))[:10].encode())
        for _, fld in _FIELDS:
            v = getattr(p, fld, None)
            h.update(b"|" + (b"" if v is None else repr(float(v)).encode()))
        h.update(b"\n")
    return h.hexdigest()


def _path(key: str):
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in key)
    return _CACHE_ROOT / f"{safe}.pkl"


def _expanding(values: list[float]) -> list[float | None]:
    return percentile.expanding_percentiles(values)


def _expanding_missing(vals: list[float | None]) -> list[float | None]:
    """不做任何填充；缺失日分位 None。"""
    return percentile.expanding_percentiles_missing(vals)


def compute(daily: list[Any]) -> tuple[dict[str, list[float | None]], dict[str, list[bool]]]:
    pcts: dict[str, list[float | None]] = {}
    masks: dict[str, list[bool]] = {}
    for label, fld in _FIELDS:
        vals = [getattr(p, fld, None) for p in daily]
        seq = _expanding_missing(vals)
        pcts[label] = seq
        masks[label] = percentile.zone_gate_mask(seq)
    return pcts, masks


def cached(daily: list[Any], key: str | None = None
           ) -> tuple[dict[str, list[float | None]], dict[str, list[bool]]]:
    if not key or not daily:
        return compute(daily)
    sig = _signature(daily)
    path = _path(key)
    try:
        if path.is_file():
            try:
                with gzip.open(path, "rb") as f:
                    obj = pickle.load(f)
            except OSError:
                with path.open("rb") as f:
                    obj = pickle.load(f)
            if isinstance(obj, dict) and obj.get("sig") == sig:
                return obj["pcts"], obj["masks"]
    except Exception:  # noqa: BLE001
        pass
    pcts, masks = compute(daily)
    try:
        _CACHE_ROOT.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        with gzip.open(tmp, "wb") as f:
            pickle.dump({"sig": sig, "pcts": pcts, "masks": masks}, f, protocol=4)
        tmp.replace(path)
    except OSError:
        pass
    return pcts, masks
