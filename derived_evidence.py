# -*- coding: utf-8 -*-
"""派生证据只留承诺（v501）。

`history_percentiles_full.json.gz` 可由冻结的 `oracle_inputs.json.gz` 确定性
重建。新版本报告不再保存完整派生文件，只保存包含内容 SHA-256 的小引用文件；
审计独立重算派生内容并核对哈希。旧版本报告仍按旧文件读取。
"""
from __future__ import annotations

import gzip
import hashlib
import json
import pathlib
from typing import Any

HISTORY_FULL_ROLE = "screen/history_percentiles_full.json.gz"
HISTORY_REF_ROLE = "screen/history_percentiles_full.ref.json"
HISTORY_REF_FILENAME = "history_percentiles_full.ref.json"
HISTORY_REF_SCHEMA = "iia-derived-history-percentiles-ref/1"
HISTORY_SCHEMA = "iia-screen-history-percentiles/1"
DERIVED_MIN_VERSION = 501


def should_derive(role: str, version: int | None) -> bool:
    return bool(version is not None and version >= DERIVED_MIN_VERSION
                and role == HISTORY_FULL_ROLE)


def make_history_ref(src: pathlib.Path) -> dict[str, Any]:
    """读取生产生成的派生文件，生成只含承诺的引用对象。"""
    src = pathlib.Path(src)
    raw = gzip.decompress(src.read_bytes())
    obj = json.loads(raw.decode("utf-8"))
    if not isinstance(obj, dict) or obj.get("schema") != HISTORY_SCHEMA:
        raise RuntimeError("history_percentiles_full schema 非法")
    content_sha = hashlib.sha256(raw).hexdigest()
    series = obj.get("series") if isinstance(obj.get("series"), dict) else {}
    return {
        "schema": HISTORY_REF_SCHEMA,
        "role": HISTORY_FULL_ROLE,
        "content_sha256": content_sha,
        "content_bytes": len(raw),
        "window": obj.get("window", 100),
        "series_count": len(series),
        "source_role": "screen/oracle_inputs.json.gz",
        "note": "派生历史分位不存储完整值；由冻结 oracle_inputs 独立重算并核对内容哈希",
    }


def history_content_bytes(series_map: dict[str, Any], compute) -> bytes:
    """按生产写入格式重建派生内容（调用方传入独立分位计算函数）。"""
    hist: dict[str, dict[str, list[Any]]] = {}
    for key in sorted(series_map):
        ev = series_map.get(key) or {}
        metrics: dict[str, list[Any]] = {}
        for metric, vals in (ev.get("series") or {}).items():
            if isinstance(vals, list) and vals:
                metrics[metric] = compute(vals)
        if metrics:
            hist[key] = metrics
    obj = {"schema": HISTORY_SCHEMA, "window": 100, "series": hist}
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")
