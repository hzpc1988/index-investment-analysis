# -*- coding: utf-8 -*-
"""单快照预取：先把日频写到主缓存，再并行计算两个功能。

v299（P1-a）：预取从「单进程线程池」改为「多个子进程 + 分摊令牌桶」。

为什么不是简单加大线程数：`data_source` 的令牌桶是**进程内**的，
线程只会抢同一份配额；而 `json.dumps` / `normalize_daily` / pickle 写都
受 GIL 串行。改子进程后：
  · 全局限流仍是 36 次/2 秒——每个子进程只拿 `36 // procs` 次/2 秒，
    合计不超过原上限，不靠超发换速度；
  · 每个子进程负责一批互不重叠的代码，各写各的缓存（原子名含 PID），
    同一只指数只抓一次，不会出现跨进程重复日频。

注入 fake `data_source.DataSource`（单测）时自动退回线程实现。
"""
from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import os
import pathlib
import shutil
import subprocess
import sys
import threading
import uuid

import config
import data_source
import etf_data
import index_universe

BASE = pathlib.Path(__file__).resolve().parent


def _start(info) -> dt.date:
    raw = str(getattr(info, "launch_date", "") or "")[:10]
    try:
        return max(dt.date.fromisoformat(raw), dt.date(2000, 1, 1))
    except ValueError:
        return dt.date(2000, 1, 1)


def _real_data_source() -> bool:
    """当前 `data_source.DataSource` 是不是生产实现（而不是测试 fake）。"""
    return getattr(data_source.DataSource, "__module__", "") == "data_source"


def _process_count(workers: int) -> int:
    """预取进程数：受 CPU 与 workers 上限约束，至少 1。"""
    cpu = os.cpu_count() or 2
    return max(1, min(4, cpu // 2 or 1, max(1, workers)))


# ---------------------------------------------------------------- 线程回退
def _warm_threads(items, end: dt.date, workers: int) -> dict:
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
    return {"total": len(items), "ok": ok, "failed": failed}


# ---------------------------------------------------------------- 子进程预取
def run_shard(in_path: str, out_path: str) -> int:
    """子进程入口：处理一个分片，写回 JSON 结果。不打印进度（避免管道背压）。

    分片内部再用少量线程隐藏网络 RTT；令牌桶仍按进程均摊，总速率不变。
    """
    payload = json.loads(pathlib.Path(in_path).read_text(encoding="utf-8"))
    data_source.BUCKET = data_source.TokenBucket(
        int(payload["calls"]), float(payload["period"]))
    ds = data_source.DataSource(use_cache=True, allow_degraded=True)
    items = payload["items"]
    threads = max(1, min(int(payload.get("threads", 1)), len(items) or 1))

    def _one(item):
        area, code, start, end = item
        try:
            r = ds.fetch_fundamental(code, dt.date.fromisoformat(start),
                                     dt.date.fromisoformat(end), area=area)
            return [area, code, bool(r.ok), r.reason or ""]
        except Exception as e:  # noqa: BLE001
            return [area, code, False, f"{type(e).__name__}: {e}"]

    if threads <= 1:
        out = [_one(it) for it in items]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=threads) as ex:
            out = list(ex.map(_one, items))
    pathlib.Path(out_path).write_text(
        json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return 0


_SHARD_BOOT = ("import sys; from snapshot import run_shard; "
               "sys.exit(run_shard(sys.argv[1], sys.argv[2]))")


def _shards(items, procs: int):
    out = [[] for _ in range(procs)]
    for i, it in enumerate(items):
        out[i % procs].append(it)
    return out


def _warm_subprocesses(items, end: dt.date, procs: int) -> dict:
    """起 procs 个子进程，各处理互不重叠的一批代码；每个子进程均摊令牌桶。"""
    root = config.CACHE_DIR / ".prefetch" / f"{os.getpid()}_{uuid.uuid4().hex[:8]}"
    root.mkdir(parents=True, exist_ok=True)
    calls = max(1, config.RATE_LIMIT_CALLS // procs)
    period = float(config.RATE_LIMIT_PERIOD)
    py = sys.executable
    env = os.environ.copy()
    env["PYTHONPATH"] = str(BASE) + (os.pathsep + env["PYTHONPATH"]
                                     if env.get("PYTHONPATH") else "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    procs_list = []
    for i, shard in enumerate(_shards(items, procs)):
        payload = {"calls": calls, "period": period,
                   "threads": max(1, min(8, len(shard))),
                   "items": [[it.area, it.code, _start(it).isoformat(),
                              end.isoformat()] for it in shard]}
        in_path = root / f"in_{i}.json"
        out_path = root / f"out_{i}.json"
        in_path.write_text(json.dumps(payload, ensure_ascii=False),
                           encoding="utf-8")
        p = subprocess.Popen(
            [py, "-c", _SHARD_BOOT, str(in_path), str(out_path)],
            cwd=str(BASE), env=env, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, text=True, encoding="utf-8",
            errors="replace")
        procs_list.append((p, out_path))

    by_key: dict[tuple[str, str], tuple[bool, str]] = {}
    errors = []
    for p, out_path in procs_list:
        try:
            _out, err = p.communicate(timeout=1800)
        except Exception as e:  # noqa: BLE001
            p.kill()
            errors.append(f"{type(e).__name__}: {e}")
            continue
        if p.returncode != 0:
            errors.append((err or "")[-300:] or f"exit {p.returncode}")
            continue
        try:
            for area, code, good, reason in json.loads(
                    out_path.read_text(encoding="utf-8")):
                by_key[(area, code)] = (bool(good), reason)
        except (OSError, ValueError) as e:
            errors.append(f"读取分片失败：{type(e).__name__}: {e}")
    shutil.rmtree(root, ignore_errors=True)

    ok = 0
    failed = []
    for it in items:
        good, reason = by_key.get((it.area, it.code), (False, "预取结果缺失"))
        if good:
            ok += 1
        else:
            failed.append((it.area, it.code, it.name, reason))
    if errors and len(failed) == len(items):
        raise RuntimeError("；".join(errors[:3]))
    return {"total": len(items), "ok": ok, "failed": failed}


def _warm(items, end: dt.date, workers: int) -> dict:
    """选择预取实现：生产走子进程；测试注入 fake DataSource 时走线程。"""
    procs = _process_count(workers)
    if procs < 2 or not _real_data_source() or len(items) < procs * 4:
        return _warm_threads(items, end, workers)
    try:
        return _warm_subprocesses(items, end, procs)
    except Exception as e:  # noqa: BLE001 - 子进程异常时退回线程，不中断整轮
        print(f"快照预取：子进程模式失败（{type(e).__name__}: {e}），回退线程",
              flush=True)
        return _warm_threads(items, end, workers)


#: 每个市场固定代表性探测，不随机；不足则用实际可用。
_PROBE_CODES = {
    "cn": ("000001", "000300", "399001"),
    "hk": ("HSI", "HSTECH", "1000015"),
    "us": (".INX",),
}


def _meta_path(area: str, code: str) -> pathlib.Path:
    return config.CACHE_DIR / "fundamental" / area / f"{code}.json.meta.json"


def last_data_date(area: str, code: str) -> dt.date | None:
    # 必须走 data_source 的同一套文件名清洗（.INX -> _dot_INX）。
    for kind in ("fundamental", "raw_fundamental"):
        try:
            p = pathlib.Path(str(data_source._cache_path(kind, area, code)) + ".meta.json")
            raw = json.loads(p.read_text(encoding="utf-8"))
            s = str(raw.get("last_data_date") or "")[:10]
            return dt.date.fromisoformat(s) if s else None
        except (OSError, ValueError):
            continue
    return None


def _target_for(area: str, dates: list[dt.date | None], probe_dates: list[dt.date],
                end: dt.date, probe_ok: bool = True, *,
                candidate: dt.date | None = None) -> dt.date:
    """目标日：候选日由市场时钟/权威休市日历确定，probe 只做确认。

    H4：非降级但只到昨日的成功响应不是“休市/无新数据”证据，不得把候选日
    降回 cache_max；保持候选日让 R-06 把昨日旧数据判未判定。
    M3：全部 probe 请求失败时仍回退 cache_max（不推 today）；未确认状态由
    detect_targets 的 LAST_PROBE_UNCONFIRMED/meta/报告显式传播。
    """
    cache_max = max([d for d in dates if d], default=None)
    cand = candidate or end
    if not probe_ok:
        # M-03：探测全失败不得把目标推到 today；有缓存回到缓存末日并明确未确认。
        return cache_max if cache_max is not None else cand
    return cand


def _probe_date(info, end: dt.date) -> tuple[dt.date | None, bool]:
    """只读探测：直接走接口，不写缓存，避免改变 cache 指纹。"""
    try:
        ds = data_source.DataSource(use_cache=True, allow_degraded=True)
        route = config.route_of(info.area)
        start = end - dt.timedelta(days=10)
        obj = ds._call(route.fundamental_url, lambda t: {
            "token": t,
            "stockCodes": [info.code],
            "startDate": start.isoformat(),
            "endDate": end.isoformat(),
            "metricsList": [m for m in ("cp",)
                            if route.has_total_return or m != "r_cp"],
        })
        rows = obj.get("data") or []
        if isinstance(rows, dict):
            rows = [rows]
        dates = [str(r.get("date") or "")[:10] for r in rows if isinstance(r, dict)]
        dates = [dt.date.fromisoformat(x) for x in dates if len(x) == 10]
        return (max(dates) if dates else None), True
    except Exception:
        return None, False


def detect_targets(items=None, end: dt.date | None = None, *,
                   now: dt.datetime | None = None) -> dict[str, dt.date]:
    """按各市场交易日历确定“最新交易日”（显式 ``end`` 时按指定历史交易日）。

    · 显式 end：指定历史交易日；周末/权威休市按该市场日历回退；
    · 默认 end=None：不晚于当前当地日期的最新交易日，盘中可为当天，不要求已收盘；
    · 最新交易日是日历事实，不依赖当日数据是否已发布，也不由 probe 的成功/滞后
      或多少指数更新来改变。日历覆盖外才用 live probe 辅助确认，未确认标未核实；
    · 不再用 cache_max 覆盖日历候选（旧数据由 screen 的 T/T-1/T-2 窗口判旧/资料不全）。
    """
    end_explicit = end is not None
    end = end or dt.date.today()
    if items is None:
        _u = index_universe.get_universe()
        if hasattr(_u, "source"):
            _problems = index_universe.validate_full_universe(_u)
            if _problems:
                raise RuntimeError("指数池不完整，拒绝探测/预热全市场：" +
                                   "；".join(_problems))
        items = list(_u.items)
    by_area: dict[str, list] = {}
    for info in items:
        by_area.setdefault(info.area, []).append(info)
    ds = data_source.DataSource(use_cache=True, allow_degraded=True)
    out: dict[str, dt.date] = {}
    LAST_PROBE_UNCONFIRMED.clear()
    for area, group in by_area.items():
        dates = [last_data_date(area, x.code) for x in group]
        _tst: dict = {}
        if end_explicit:
            # 显式指定日期：按“指定历史交易日”口径解析，不按今天时钟推导。
            candidate = etf_data.resolve_target_date(
                area, end, status=_tst)
        elif now is not None:
            candidate = etf_data.resolve_target_date(
                area, None, today=end, now=now, status=_tst)
        else:
            candidate = etf_data.resolve_target_date(
                area, None, today=end, now=None, status=_tst)
        code_map = {x.code: x for x in group}
        probes = [code_map[c] for c in _PROBE_CODES.get(area, ()) if c in code_map]
        if not probes:
            probes = group[:3]
        probe_dates: list[dt.date] = []
        probe_ok = False
        for info in probes:
            d, ok = _probe_date(info, end)
            probe_ok = probe_ok or ok
            if d:
                probe_dates.append(d)
        cache_max = max([d for d in dates if d], default=None)
        # 日历已确认（官方日历/休市目录/缓存日历）即 T；probe 只作额外旁证，
        # 不得因为当日数据未发布或 probe 未及候选日而把日历上的最新交易日改掉。
        if area == "hk":
            # HK open-day confirmation is only the official calendar.  Live
            # HSI/data probes may be shown for freshness diagnostics but must
            # not turn an unconfirmed date into a confirmed trading day.
            confirmed = bool(_tst.get("confirmed", False))
        else:
            confirmed = bool(_tst.get("confirmed", False)
                             or (probe_ok and any(d >= candidate for d in probe_dates)))
        out[area] = candidate
        if not confirmed:
            LAST_PROBE_UNCONFIRMED.add(area)
        _why = ("" if confirmed else
                "，交易日历未确认（保持候选日）")
        print(f"目标日期 {area}：{out[area]}（缓存 {max([d for d in dates if d], default='—')}，"
              f"探测 {max(probe_dates) if probe_dates else '—'}，候选 {candidate}"
              f"{_why}）", flush=True)
    return out


LAST_PROBE_UNCONFIRMED: set[str] = set()


def _stale_items(items, targets):
    stale = []
    skipped = 0
    for info in items:
        last = last_data_date(info.area, info.code)
        target = targets.get(info.area)
        if target and last and last >= target:
            skipped += 1
        else:
            stale.append(info)
    return stale, skipped


def warm_daily(workers: int = 8, targets: dict[str, dt.date] | None = None) -> dict:
    """单快照预取日频；每个指数只取一次，写完主缓存后由两个功能只读复用。"""
    u = index_universe.get_universe()
    # M-06 同类根因：atlas 预热前不得使用退化/不完整指数池；校验失败直接中止。
    if hasattr(u, "source"):
        _problems = index_universe.validate_full_universe(u)
        if _problems:
            raise RuntimeError("指数池不完整，拒绝预热全市场：" + "；".join(_problems))
    items = list(u.items)
    end = dt.date.today()
    targets = targets or detect_targets(items)
    stale, skipped = _stale_items(items, targets)
    print(f"快照计划：目标 {targets}；跳过 {skipped}/{len(items)}；待补 {len(stale)}", flush=True)
    total_ok = 0
    failed = []
    for area, group in __import__("itertools").groupby(
            sorted(stale, key=lambda x: x.area), key=lambda x: x.area):
        group = list(group)
        r = _warm(group, targets.get(area, end), workers)
        total_ok += r["ok"]
        failed.extend(r["failed"])
    print(f"快照预取：{total_ok}/{len(stale)} 成功；失败 {len(failed)}", flush=True)
    return {"total": len(stale), "ok": total_ok, "failed": failed,
            "skipped": skipped, "targets": {k: str(v) for k, v in targets.items()}}
