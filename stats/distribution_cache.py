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
    except Exception:
        return {"kind": kind, "missing": True}
    meta = pathlib.Path(str(p) + ".meta.json")
    try:
        m = json.loads(meta.read_text(encoding="utf-8"))
        return {"kind": kind, "hash": str(m.get("rows_hash") or ""),
                "last": str(m.get("last_data_date") or "")}
    except (OSError, ValueError):
        try:
            st = p.stat()
            return {"kind": kind, "size": st.st_size, "mtime": st.st_mtime_ns}
        except OSError:
            return {"kind": kind, "missing": True}


def _logic_hash() -> str:
    """相关计算函数源码变化时自动失效，避免漏升 DIST_RULE_VERSION。"""
    import inspect
    try:
        import distribution
        names = ("load_one", "_pcts", "_metric_values", "add_counts", "add_medians",
                 "build_rows", "trim_incomplete_tail")
        h = hashlib.sha256()
        for name in names:
            h.update(inspect.getsource(getattr(distribution, name)).encode("utf-8"))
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
        if isinstance(obj, dict) and obj.get("sig") == sig:
            return obj.get("value")
    except Exception:  # noqa: BLE001
        pass
    return None


def save(area: str, code: str, sig: str, value) -> None:
    try:
        p = _path(area, code)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
        with gzip.open(tmp, "wb") as f:
            pickle.dump({"sig": sig, "value": value}, f, protocol=5)
        tmp.replace(p)
    except Exception:  # noqa: BLE001
        pass
