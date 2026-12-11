# -*- coding: utf-8 -*-
"""功能一逐指数数据集缓存。

只缓存 load_one 的结果（dates/pcts/masks/values），不缓存 HTML。
签名来自源缓存事实：meta 的 rows_hash/last_data_date，缺失时退回 size/mtime。
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import pathlib
import pickle
from typing import Any

import config
import data_source

#: 功能一计算逻辑版本；只在该逻辑变化时手工递增。
DIST_RULE_VERSION = "1"
CACHE_DIR = config.CACHE_DIR / "derived" / "distribution"


def _path(area: str, code: str) -> pathlib.Path:
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in f"{area}_{code}")
    return CACHE_DIR / f"{safe}.pkl.gz"


def _source(area: str, code: str, kind: str) -> dict[str, Any]:
    try:
        p = pathlib.Path(data_source._cache_path(kind, area, code))
        st = p.stat()
    except Exception:
        return {"kind": kind, "missing": True}
    base = {"kind": kind, "size": st.st_size, "mtime": st.st_mtime_ns}
    meta = pathlib.Path(str(p) + ".meta.json")
    try:
        m = json.loads(meta.read_text(encoding="utf-8"))
        mt = meta.stat().st_mtime_ns
        # meta 比数据旧 => 上次写入中断，meta 不可信，只认 stat。
        if mt < st.st_mtime_ns:
            return {**base, "meta_stale": True}
        return {**base, "hash": str(m.get("rows_hash") or ""),
                "last": str(m.get("last_data_date") or ""),
                "meta_mtime": mt}
    except (OSError, ValueError):
        return base


def _logic_hash() -> str:
    """distribution + 共享统计模块任一变化即失效。"""
    try:
        import inspect
        import distribution
        base = pathlib.Path(inspect.getsourcefile(distribution)).resolve().parent
        from logic_hash import logic_hash_file
        h = hashlib.sha256(
            logic_hash_file(pathlib.Path(inspect.getsourcefile(distribution))).encode("utf-8"))
        for rel in ("contracts.py", "config.py", "data_source.py", "stats/percentile.py",
                    "stats/market_data.py", "stats/criteria.py", "stats/stats_hold.py"):
            fp = base / rel
            if fp.is_file():
                h.update(rel.encode()); h.update(fp.read_bytes())
        return h.hexdigest()
    except Exception:
        return DIST_RULE_VERSION


def signature(area: str, code: str, launch: str | None, metrics: list[str],
              end: str | None) -> str:
    payload = {
        "logic": _logic_hash(),
        "rule": DIST_RULE_VERSION,
        "area": area,
        "code": code,
        "launch": launch or "",
        "metrics": list(metrics),
        "end": end or "",
        "fundamental": _source(area, code, "fundamental"),
        "raw": _source(area, code, "raw_fundamental"),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def load(area: str, code: str, sig: str):
    try:
        p = _path(area, code)
        with gzip.open(p, "rb") as f:
            obj = pickle.load(f)
        if not isinstance(obj, dict) or obj.get("sig") != sig:
            return None
        payload = obj.get("payload")
        if payload is not None:
            if hashlib.sha256(payload).hexdigest() != obj.get("sha256"):
                return None
            return pickle.loads(payload)
        # 兼容 v341 及更早的 value 格式。
        return obj.get("value")
    except Exception:  # noqa: BLE001
        pass
    return None


def save(area: str, code: str, sig: str, value) -> None:
    try:
        p = _path(area, code)
        p.parent.mkdir(parents=True, exist_ok=True)
        payload = pickle.dumps(value, protocol=5)
        tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
        with gzip.open(tmp, "wb") as f:
            pickle.dump({"sig": sig, "sha256": hashlib.sha256(payload).hexdigest(),
                         "payload": payload}, f, protocol=5)
        tmp.replace(p)
    except Exception:  # noqa: BLE001
        pass
