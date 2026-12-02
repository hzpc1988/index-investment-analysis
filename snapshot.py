# -*- coding: utf-8 -*-
"""单快照预取：先把日频写到主缓存，再并行计算两个功能。"""
from __future__ import annotations

import concurrent.futures
import datetime as dt
import threading

import data_source
import index_universe


def _start(info) -> dt.date:
    raw = str(getattr(info, "launch_date", "") or "")[:10]
    try:
        return max(dt.date.fromisoformat(raw), dt.date(2000, 1, 1))
    except ValueError:
        return dt.date(2000, 1, 1)


def warm_daily(workers: int = 8) -> dict:
    """单进程预取日频；每线程独立 DataSource，进程共享令牌桶。"""
    u = index_universe.get_universe()
    items = list(u.items)
    end = dt.date.today()
    tls = threading.local()
    ok = 0
    failed = []

    def _ds():
        if not hasattr(tls, "ds"):
            tls.ds = data_source.DataSource(use_cache=True, allow_degraded=True)
        return tls.ds

    def _one(info):
        try:
            r = _ds().fetch_fundamental(info.code, _start(info), end, area=info.area)
            return info, bool(r.ok), (r.reason or "")
        except Exception as e:  # noqa: BLE001
            return info, False, f"{type(e).__name__}: {e}"

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for info, good, reason in ex.map(_one, items):
            if good:
                ok += 1
            else:
                failed.append((info.area, info.code, info.name, reason))
    print(f"快照预取：{ok}/{len(items)} 成功；失败 {len(failed)}", flush=True)
    return {"total": len(items), "ok": ok, "failed": failed}
