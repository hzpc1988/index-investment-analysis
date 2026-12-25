# -*- coding: utf-8 -*-
"""DailyPoint 派生缓存：跳过重复 normalize_daily。

键：市场/代码；签名：raw 缓存 mtime/size + start/end。
只缓存已经规整过的 DailyPoint，原始行仍由 data_source 管。
"""
from __future__ import annotations

import gzip
import os
import pickle
from pathlib import Path
from typing import Any

import config


def _path(area: str, code: str) -> Path:
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in f"{area}_{code}")
    return config.CACHE_DIR / "derived" / "daily" / f"{safe}.pkl"


def _raw_meta(raw_path: Path) -> tuple[str, str]:
    meta = raw_path.with_name(raw_path.name + ".meta.json")
    try:
        import json
        obj = json.loads(meta.read_text(encoding="utf-8"))
        return (str(obj.get("last_data_date") or ""),
                str(obj.get("rows_hash") or ""))
    except Exception:  # noqa: BLE001
        return "", ""


def load(area: str, code: str, start, end, raw_path: Path) -> list[Any] | None:
    p = _path(area, code)
    if not p.is_file() or not raw_path.is_file():
        return None
    try:
        st = raw_path.stat()
        last, rows_hash = _raw_meta(raw_path)
        sig = (st.st_mtime_ns, st.st_size, start.isoformat(), end.isoformat(),
               last, rows_hash)
        try:
            with gzip.open(p, "rb") as f:
                obj = pickle.load(f)
        except OSError:
            with p.open("rb") as f:
                obj = pickle.load(f)
        if isinstance(obj, dict) and obj.get("sig") == sig:
            daily = obj.get("daily")
            # 签名命中但数据末日仍早于请求终点：是旧日频（例如 T-1）被错当成
            # 已覆盖 T。不得返回给调用方冒充最新；交回 data_source 补取。
            if daily:
                got_last = str(getattr(daily[-1], "date", ""))[:10]
                if got_last and got_last < end.isoformat():
                    return None
            return daily
    except Exception:  # noqa: BLE001
        pass
    return None


def save(area: str, code: str, start, end, raw_path: Path, daily: list[Any]) -> None:
    if not daily or not raw_path.is_file():
        return
    p = _path(area, code)
    try:
        st = raw_path.stat()
        last, rows_hash = _raw_meta(raw_path)
        # 并发下 A 可能拿着旧 daily、看到 B 的新 sidecar：最后日期不一致就拒绝落盘。
        got_last = str(getattr(daily[-1], "date", ""))[:10]
        if last and got_last != last:
            return
        # 请求终点 T 尚无日频时，不把仅到 T-1/T-2 的派生缓存按 T 的签名落盘，
        # 否则后续 load 会把重复的旧末日当作已覆盖 T，造成 screen 与分布日期不一致。
        if got_last and got_last < end.isoformat():
            return
        sig = (st.st_mtime_ns, st.st_size, start.isoformat(), end.isoformat(),
               last, rows_hash)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
        with gzip.open(tmp, "wb") as f:
            pickle.dump({"sig": sig, "daily": daily}, f, protocol=4)
        tmp.replace(p)
    except OSError:
        pass
