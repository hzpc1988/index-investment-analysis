# -*- coding: utf-8 -*-
"""ETF 交易可用性数据：规模、管托费、成交额、净值/折溢价。

数据源：理杏仁开放平台（需 token）。
不猜：取不到就 None；折溢价只在价格/净值同日时才算数。
"""
from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
import os
import pathlib
import urllib.request

import config

API = "https://open.lixinger.com/api"
# R-05：旧缓存可能是按 today 取数、未按 as_of 截断的结果，升级缓存目录强制重取。
CACHE = config.CACHE_DIR / "etf_metrics" / "v394"
TTL_HOURS = 12
try:
    CACHE.mkdir(parents=True, exist_ok=True)
except Exception:
    pass


def _post(path: str, payload: dict):
    tok = config.read_token()
    if not tok:
        return None
    payload = {**payload, "token": tok}
    req = urllib.request.Request(
        API + path, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    obj = json.loads(raw)
    return obj.get("data") if obj.get("code") == 1 else None


def _latest(rows, key: str):
    vals = [r for r in (rows or []) if isinstance(r, dict) and r.get(key) is not None]
    return max(vals, key=lambda r: str(r.get("date") or "")) if vals else None


def _asof_iso(as_of) -> str | None:
    """规范化 as_of 为 YYYY-MM-DD；非法值视为未指定（按今天，已受 <= today 约束）。"""
    if not as_of:
        return None
    try:
        return dt.date.fromisoformat(str(as_of)[:10]).isoformat()
    except ValueError:
        return None


def _rows_asof(rows, cutoff: str) -> list[dict]:
    """R-05：只保留日期 <= cutoff 的行；无日期/非法日期在给定 cutoff 时丢弃。"""
    out: list[dict] = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        d = str(r.get("date") or "")[:10]
        if d and d <= cutoff:
            out.append(r)
    return out


def _path(code: str, mode: str, as_of: str | None = None) -> pathlib.Path:
    return CACHE / f"{code}_{mode}_{as_of or 'auto'}.json"


#: 各市场实际交易日历的本地基准（来自已缓存主日频，独立于待校验 ETF 的行情）。
_MARKET_BENCHMARKS = {
    "cn": ("000300", "000001"),
    "hk": ("HSI",),
    "us": (".INX",),
}
_CAL_CACHE: dict[tuple, tuple] = {}


def clear_market_calendar_cache() -> None:
    _CAL_CACHE.clear()


def _prev_weekday(d: dt.date) -> dt.date:
    d -= dt.timedelta(days=1)
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


def _clock() -> dt.datetime:
    """当前时钟（测试可 monkeypatch）；默认系统本地时间。"""
    return dt.datetime.now()


_MARKET_TZ = {"cn": "Asia/Shanghai", "hk": "Asia/Hong_Kong",
              "us": "America/New_York"}
_MARKET_CLOSE = {"cn": (15, 0), "hk": (16, 0), "us": (16, 0)}
#: 无 tzdata 时的固定/规则时区回退（中国/香港无夏令时；美国东部按法定 DST 界）。
_PROBE_CODES = {"cn": "000300", "hk": "HSI", "us": ".INX"}
#: 纯函数无 probe 时的已知休市兜底（仅覆盖已确认的 2026 国庆区间；
#: 其他年份/市场由产品路径的 live probe 或数据源取数确认，不盲猜为交易日）。
_KNOWN_MARKET_HOLIDAYS = {
    "cn": frozenset(dt.date(2026, 10, d) for d in range(1, 8)),
}


def _us_eastern_offset_hours(utc: dt.datetime) -> int:
    """美国东部夏令时（无 tzdata 回退）：3 月第二个周日 07:00 UTC 至
    11 月第一个周日 06:00 UTC 为 UTC-4，其余 UTC-5。"""
    y = utc.year
    def _nth_sunday(month: int, n: int) -> dt.date:
        first = dt.date(y, month, 1)
        offset = (6 - first.weekday()) % 7
        return first + dt.timedelta(days=offset + 7 * (n - 1))
    start = dt.datetime.combine(_nth_sunday(3, 2), dt.time(7, 0),
                                tzinfo=dt.timezone.utc)
    end = dt.datetime.combine(_nth_sunday(11, 1), dt.time(6, 0),
                              tzinfo=dt.timezone.utc)
    return -4 if start <= utc < end else -5


def _fallback_market_local(area: str, now: dt.datetime) -> dt.datetime:
    """不依赖 IANA/tzdata 的安全时区回退（naive now 按宿主机本地时区转 UTC）。"""
    try:
        aware = now if now.tzinfo is not None else now.astimezone()
        utc = aware.astimezone(dt.timezone.utc)
    except Exception:  # noqa: BLE001
        utc = now.replace(tzinfo=dt.timezone.utc) if now.tzinfo is None else now
    offset = 8 if area in ("cn", "hk") else _us_eastern_offset_hours(utc)
    return utc + dt.timedelta(hours=offset)


def _market_clock(area: str, today: dt.date,
                  now: dt.datetime | None = None) -> tuple[dt.date, bool]:
    """返回 (该市场本地日期, 是否仍在收盘前)。

    若测试只替换了 date.today（now 的日期与 today 不一致），按当日盘前处理，
    避免用未同步替换的真实时钟决定交易日。
    """
    now = now or _clock()
    if now.date() != today:
        return today, True
    close = _MARKET_CLOSE.get(area, (15, 0))
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(_MARKET_TZ.get(area, "Asia/Shanghai"))
        aware = now if now.tzinfo is not None else now.astimezone()
        local = aware.astimezone(tz)
        return local.date(), (local.hour, local.minute) < close
    except Exception:  # noqa: BLE001
        try:
            local = _fallback_market_local(area, now)
            return local.date(), (local.hour, local.minute) < close
        except Exception:  # noqa: BLE001
            return today, True


def probe_market_last_trading_day(area: str, candidate: dt.date, *,
                                  ds=None, code: str | None = None
                                  ) -> dt.date | None:
    """S1：有限 live probe，确认 <= candidate 的实际最后交易日。

    用该市场基准指数请求一个短窗口日频：成功且非降级时返回实际末个交易日；
    网络失败、降级缓存、空数据或未来异常日期返回 None（调用方保守处理）。
    数据源真实返回（如假期仅到 09-30）即为权威证据，能区分假期与未更新。
    """
    probe_code = code or _PROBE_CODES.get(area)
    if not probe_code or ds is None:
        return None
    try:
        start = candidate - dt.timedelta(days=20)
        res = ds.fetch_fundamental(probe_code, start, candidate, area=area)
        if not getattr(res, "ok", False) or getattr(res, "degraded", False):
            return None
        dates: list[dt.date] = []
        for p in getattr(res, "daily", None) or []:
            v = p.get("date") if isinstance(p, dict) else getattr(p, "date", None)
            if isinstance(v, dt.datetime):
                v = v.date()
            if isinstance(v, dt.date):
                dates.append(v)
            elif isinstance(v, str):
                try:
                    dates.append(dt.date.fromisoformat(v[:10]))
                except ValueError:
                    pass
        if not dates:
            for row in getattr(res, "data", None) or []:
                if isinstance(row, dict):
                    try:
                        dates.append(dt.date.fromisoformat(str(row.get("date") or "")[:10]))
                    except ValueError:
                        pass
        dates = [d for d in dates if d <= candidate]
        return max(dates) if dates else None
    except Exception:  # noqa: BLE001
        return None


def _last_cal_day_on_or_before(area: str, d: dt.date,
                               cal: list[dt.date]) -> dt.date:
    """在已知历史日历覆盖范围内按真实交易日回退；未覆盖的工作日视为交易日。"""
    if d in cal:
        return d
    if any(x > d for x in cal):
        le = [x for x in cal if x <= d]
        return le[-1] if le else _prev_weekday(d)
    if d.weekday() >= 5:
        return _prev_weekday(d)
    return d


def _area_of_code(code: str) -> str:
    """ETF/基金代码所属市场：目前 etf_data 的理杏仁基金接口只覆盖 A 股基金。"""
    return "cn"


def market_trading_dates(area: str, *, end: dt.date | None = None,
                         code: str | None = None) -> list[dt.date]:
    """从本地已缓存日频读取该市场实际交易日；无缓存返回空列表。

    以基准指数（cn 000300/000001、hk HSI、us .INX）的缓存日频为准，
    另可附带同一市场的指定 code（如单测/指数自身缓存）。缓存按文件状态+函数对象
    签名失效，避免测试替换 `_read_cache` 后命中旧日历。
    """
    try:
        import data_source as ds
    except Exception:  # noqa: BLE001
        return []
    codes = list(_MARKET_BENCHMARKS.get(area, ()))
    if code and code not in codes:
        codes.append(code)
    sig_parts: list[tuple] = [("_read_cache_id", id(ds._read_cache))]
    for c in codes:
        try:
            p = pathlib.Path(str(ds._cache_path("fundamental", area, c)))
            st = p.stat()
            sig_parts.append((c, str(p), st.st_mtime_ns, st.st_size))
        except Exception:  # noqa: BLE001
            sig_parts.append((c, None, None, None))
    key = (area, tuple(codes))
    cached = _CAL_CACHE.get(key)
    if cached is not None and cached[0] == tuple(sig_parts):
        all_dates = cached[1]
    else:
        dates: set[dt.date] = set()
        for c in codes:
            try:
                raw = ds._read_cache("fundamental", area, c, ttl=float("inf"))
                rows = (raw or {}).get("data") or []
            except Exception:  # noqa: BLE001
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                try:
                    d = dt.date.fromisoformat(str(row.get("date") or "")[:10])
                except ValueError:
                    continue
                dates.add(d)
        all_dates = sorted(dates)
        _CAL_CACHE[key] = (tuple(sig_parts), all_dates)
    if end is None:
        return list(all_dates)
    return [d for d in all_dates if d <= end]


def resolve_target_date(area: str, requested: dt.date | None = None, *,
                        code: str | None = None, today: dt.date | None = None,
                        dates: list[dt.date] | None = None,
                        now: dt.datetime | None = None,
                        probe=None) -> dt.date:
    """把自然日目标解析为该市场“最近已完成交易日”。

    · 默认（未指定目标）：按市场当地时钟与本市场收盘时刻求“最近已完成交易日”。
      日历覆盖范围内遇周末/节假日回退上一交易日；缓存未覆盖的候选工作日默认视为
      待确认新交易日（避免冻结缓存末日），可由 `probe(area, candidate) -> date|None`
      返回实际最后交易日（假期得到节前日、新交易日得到新日期）；产品入口传入基于
      数据源的 live probe。纯函数无 probe 时对已知休市（内置 2026 国庆区间）回退
      最近已知交易日，其余未知工作日按交易日保守尝试取数（fail-closed，不静默成功）。
    · 显式截止日：周末/已知假期回退上一交易日；普通工作日保留目标日
      （便于 R-06 继续拦截真正落后数据）。
    """
    today = today or dt.date.today()
    try:
        cal = sorted(set(dates if dates is not None
                         else market_trading_dates(area, code=code)))
    except Exception:  # noqa: BLE001
        cal = []
    if requested is not None:
        req = requested
        if req > today:
            return _prev_weekday(req) if req.weekday() >= 5 else req
        if req in cal:
            return req
        if any(d > req for d in cal):
            # 日历已覆盖到目标日之后：目标日不在日历中 → 周末/节假日。
            le = [d for d in cal if d <= req]
            return le[-1] if le else _prev_weekday(req)
        if req.weekday() >= 5:
            return _prev_weekday(req)
        # 显式普通工作日（含今天/历史）：保留目标日，数据未更新时应判旧。
        return req
    # 默认目标：按市场当地日期与收盘时刻确定最近已完成交易日，不能拿缓存末日当目标。
    local_date, before_close = _market_clock(area, today, now)
    candidate = local_date - dt.timedelta(days=1) if before_close else local_date
    if candidate in cal:
        return candidate
    if any(d > candidate for d in cal):
        # 日历已覆盖到候选日之后：候选日不在日历中 → 周末/节假日。
        le = [d for d in cal if d <= candidate]
        return le[-1] if le else _prev_weekday(candidate)
    if candidate.weekday() >= 5:
        wd = _prev_weekday(candidate)
        if wd in cal:
            return wd
        if wd in _KNOWN_MARKET_HOLIDAYS.get(area, frozenset()):
            le = [d for d in cal if d <= wd]
            return le[-1] if le else _prev_weekday(wd)
        # 未覆盖的周末：最近工作日按待确认交易日处理（不冻结缓存日历末日）。
        return wd
    # 候选是普通工作日且日历未覆盖（既非周末也无未来日期证明）：
    # 先让产品提供的 probe 以实际数据确认（假期 -> 节前日；新交易日 -> 新日期）。
    le = [d for d in cal if d <= candidate]
    if probe is not None:
        try:
            confirmed = probe(area, candidate)
        except Exception:  # noqa: BLE001
            confirmed = None
        if confirmed is not None:
            try:
                cd = (confirmed if isinstance(confirmed, dt.date)
                      and not isinstance(confirmed, dt.datetime)
                      else dt.date.fromisoformat(str(confirmed)[:10]))
            except Exception:  # noqa: BLE001
                cd = None
            if cd is not None and cd <= candidate:
                # 探测到的实际交易日不得早于已知缓存日历最后交易日（避免旧源拖回）。
                return max(cd, le[-1]) if le else cd
    if candidate in _KNOWN_MARKET_HOLIDAYS.get(area, frozenset()):
        return le[-1] if le else _prev_weekday(candidate)
    # 无 probe/探测失败且非已知休市：按待确认的普通交易日处理，让取数主动尝试新日；
    # 若源端无新数据/降级，由 screen_one / load_one 的 R-06 新鲜度与降级检查拦截。
    return candidate


def expected_trade_date(area: str, target: dt.date, *,
                        code: str | None = None,
                        today: dt.date | None = None,
                        dates: list[dt.date] | None = None) -> dt.date:
    """给定截止目标日，返回该市场最近应有交易日（价格/净值/折溢价新鲜度下界）。"""
    today = today or dt.date.today()
    try:
        cal = sorted(set(dates if dates is not None
                         else market_trading_dates(area, code=code)))
    except Exception:  # noqa: BLE001
        cal = []
    if target in cal:
        return target
    if target.weekday() >= 5:
        le = [d for d in cal if d <= target]
        return le[-1] if le else _prev_weekday(target)
    if any(d > target for d in cal):
        le = [d for d in cal if d <= target]
        if le:
            return le[-1]
        return _prev_weekday(target)
    # 日历未覆盖目标的普通工作日：按目标日为交易日要求数据更新到目标日
    # （例如显式 as_of=2026-12-16 只到 12-10 必须判不新鲜）。
    return target


def _apply_freshness(out: dict, target: dt.date, *, area: str,
                     code: str) -> dict:
    """H-03/R1：按市场交易日历重新计算价格/净值/折溢价/规模新鲜度与 tier。"""
    try:
        expected = expected_trade_date(area, target, code=code)
    except Exception:  # noqa: BLE001
        expected = target
    expected_iso = expected.isoformat()
    dates = {k: str(out.get(k) or "")[:10]
             for k in ("trade_date", "nav_date", "premium_date", "size_date")}
    stale_keys: list[str] = []
    for k, v in dates.items():
        if (not v or v < expected_iso):
            stale_keys.append(k)
    out["expected_trade_date"] = expected_iso
    out["data_fresh"] = not stale_keys
    if stale_keys:
        out["fresh_reason"] = (
            f"ETF行情/净值/折溢价/规模未达最近交易日 {expected_iso}（"
            + "、".join(f"{k}={dates.get(k) or '缺失'}" for k in stale_keys) + "）")
    else:
        out.pop("fresh_reason", None)
    out["tier"] = tier(out)
    return out


def metric_cache_state(codes: list[str]) -> str:
    """R4：返回与给定 ETF 代码相关的指标缓存文件状态签名。

    包含有效数据体、mtime 与 TTL 过期状态；无关/历史孤儿文件不进入。
    """
    parts: list[str] = []
    now = dt.datetime.now()
    for code in sorted({str(c) for c in codes if c}):
        for f in sorted(CACHE.glob(f"{code}_*.json")):
            try:
                st = f.stat()
                obj = json.loads(f.read_text(encoding="utf-8"))
                data = obj.get("data") if isinstance(obj, dict) else obj
                body = hashlib.sha256(json.dumps(
                    data, sort_keys=True, ensure_ascii=False,
                    separators=(",", ":")).encode()).hexdigest()
                try:
                    saved = dt.datetime.fromisoformat(str(obj.get("saved") or ""))
                except Exception:  # noqa: BLE001
                    saved = None
                ttl = dt.timedelta(seconds=60) if "_intraday_" in f.name else dt.timedelta(hours=TTL_HOURS)
                expired = bool(saved is None or now - saved >= ttl)
                parts.append(f"{f.name}|{body}|{st.st_mtime_ns}|{int(expired)}")
            except Exception:  # noqa: BLE001
                try:
                    st = f.stat()
                    parts.append(f"{f.name}|raw|{st.st_size}|{st.st_mtime_ns}")
                except Exception:  # noqa: BLE001
                    continue
    return ";".join(parts)


def _tencent_live(code: str) -> dict:
    """腾讯快照：price/iopv/shares/asof。免费、批量、仅快照。"""
    prefix = "sh" if code[:1] in ("5", "6") else "sz"
    try:
        u = f"https://qt.gtimg.cn/q={prefix}{code}"
        raw = urllib.request.urlopen(urllib.request.Request(
            u, headers={"User-Agent": "Mozilla/5.0"}), timeout=10).read()
        txt = raw.decode("gbk", "replace")
        a = txt.split("~")
        if len(a) < 79:
            return {}
        out = {"live_price": float(a[3]) if a[3] else None,
               "live_iopv": float(a[78]) if a[78] else None,
               "live_asof": str(a[30] or ""),
               "shares": float(a[72]) if a[72] else None,
               "quote_source": "tencent-snapshot"}
        if out["live_price"] and out["live_iopv"]:
            out["live_premium_pct"] = (out["live_price"] / out["live_iopv"] - 1) * 100
        if out["shares"] and out["live_price"]:
            out["live_size_yi"] = out["shares"] * out["live_price"] / 1e8
        return out
    except Exception:
        return {}


def _tencent_daily(code: str, as_of: str | None = None) -> dict:
    prefix = "sh" if code[:1] in ("5", "6") else "sz"
    today = dt.date.today()
    end = today
    if as_of:
        try:
            end = min(today, dt.date.fromisoformat(str(as_of)[:10]))
        except ValueError:
            end = today
    u = (f"https://web.ifzq.gtimg.cn/appstock/app/kline/kline?"
         f"param={prefix}{code},day,{(end - dt.timedelta(days=20)).isoformat()},"
         f"{end.isoformat()},30")
    for _ in range(2):
        try:
            obj = json.loads(urllib.request.urlopen(u, timeout=15).read())
            days = ((obj.get("data") or {}).get(prefix + code) or {}).get("day") or []
            if days:
                usable = [r for r in days if not as_of or str(r[0])[:10] <= end.isoformat()]
                if not usable:
                    return {}
                r = usable[-1]
                return {"trade_date": str(r[0])[:10],
                        "close": float(r[2]) if r[2] else None,
                        "volume": float(r[5]) if r[5] else None,
                        "trade_source": "tencent-day"}
        except Exception:
            pass
    return {}


def fetch(code: str, *, force: bool = False, mode: str = "auto",
          as_of: str | None = None, area: str | None = None) -> dict:
    as_of_iso = _asof_iso(as_of)
    p = _path(code, mode, as_of_iso)
    today = dt.date.today()
    try:
        end_date = min(today, dt.date.fromisoformat(as_of_iso)) if as_of_iso else today
    except ValueError:
        end_date = today
    end_iso = end_date.isoformat()
    area = area or _area_of_code(code)
    try:
        if not force:
            raw = json.loads(p.read_text(encoding="utf-8"))
            saved = dt.datetime.fromisoformat(raw.get("saved", ""))
            ttl = dt.timedelta(seconds=60) if mode == "intraday" else dt.timedelta(hours=TTL_HOURS)
            if dt.datetime.now() - saved < ttl:
                cached = dict(raw.get("data") or {})
                if cached:
                    # H-03：缓存命中也要按当前目标日重新校验新鲜度；旧的半缓存不得 12h 直返。
                    _apply_freshness(cached, end_date, area=area, code=code)
                    if cached.get("data_fresh") is not False:
                        return cached
    except Exception:
        pass
    out: dict = {"code": code, "mode": mode, "as_of": as_of_iso}
    start = end_date - dt.timedelta(days=370)
    # R-05：实时快照只在显式盘中模式拉取，且必须与目标截止日同日才允许用于覆盖。
    live: dict = {}
    if mode == "intraday":
        _live = _tencent_live(code) or {}
        _live_day = str(_live.get("live_asof") or "").replace("-", "")[:8]
        if _live_day and _live_day == end_date.strftime("%Y%m%d"):
            live = _live
    # 所有来源统一按 as_of 截断：请求窗口以 as_of 结尾，返回行再按日期硬截断。
    try:
        rows = _post("/cn/fund/hot/f_as", {"stockCodes": [code], "pageIndex": 0}) or []
        if isinstance(rows, dict):
            rows = [rows]
        def _fas_date(r):
            return str(r.get("fet_as_d") or r.get("f_tas_d") or "")[:10]
        rows = [r for r in rows if isinstance(r, dict)
                and _fas_date(r) and _fas_date(r) <= end_iso]
        row = max(rows, key=_fas_date) if rows else {}
        out["size"] = row.get("fet_as") or row.get("f_tas")
        out["size_date"] = _fas_date(row)
    except Exception:
        pass
    try:
        rows = _post("/cn/fund/fees", {"stockCode": code,
                                       "startDate": start.isoformat(),
                                       "endDate": end_iso}) or []
        rows = _rows_asof(rows, end_iso)
        latest = max(rows, key=lambda r: str(r.get("date") or "")) if rows else {}
        out["manage_fee"] = latest.get("m_f_r")
        out["custody_fee"] = latest.get("c_f_r")
        out["fee_date"] = str(latest.get("date") or "")[:10]
    except Exception:
        pass
    bars = []
    navs = []
    try:
        rows = bars = _post("/cn/fund/candlestick", {"stockCode": code,
                                              "startDate": (end_date - dt.timedelta(days=15)).isoformat(),
                                              "endDate": end_iso}) or []
        rows = _rows_asof(rows, end_iso)
        bars = rows
        latest = max(rows, key=lambda r: str(r.get("date") or "")) if rows else {}
        out["trade_date"] = str(latest.get("date") or "")[:10]
        out["close"] = latest.get("close")
        out["volume"] = latest.get("volume")
        out["amount"] = latest.get("amount")
    except Exception:
        pass
    if not out.get("close") or not out.get("volume"):
        out.update(_tencent_daily(code, end_iso))
    try:
        rows = navs = _post("/cn/fund/net-value", {"stockCode": code,
                                             "startDate": (end_date - dt.timedelta(days=15)).isoformat(),
                                             "endDate": end_iso}) or []
        rows = _rows_asof(rows, end_iso)
        navs = rows
        latest = max(rows, key=lambda r: str(r.get("date") or "")) if rows else {}
        out["nav_date"] = str(latest.get("date") or "")[:10]
        out["nav"] = latest.get("netValue")
        out["nav_source"] = "lixinger-net-value"
    except Exception:
        pass
    # 理杏仁净值可能滞后；以东财最新公布净值为准补同日。
    try:
        import urllib.parse
        q = urllib.parse.urlencode({"fundCode": code, "pageIndex": 1, "pageSize": 5,
                                    "startDate": (end_date - dt.timedelta(days=15)).isoformat(),
                                    "endDate": end_iso})
        req = urllib.request.Request("https://api.fund.eastmoney.com/f10/lsjz?" + q,
                                     headers={"User-Agent": "Mozilla/5.0",
                                              "Referer": "https://fundf10.eastmoney.com/"})
        obj = json.loads(urllib.request.urlopen(req, timeout=15).read())
        rows = [r for r in ((obj.get("Data") or {}).get("LSJZList") or [])
                if isinstance(r, dict)
                and str(r.get("FSRQ") or "")[:10]
                and str(r.get("FSRQ") or "")[:10] <= end_iso]
        if rows:
            latest = max(rows, key=lambda r: str(r.get("FSRQ") or ""))
            d = str(latest.get("FSRQ") or "")[:10]
            v = latest.get("DWJZ")
            if d > str(out.get("nav_date") or ""):
                out["nav_date"] = d
                out["nav"] = float(v) if v not in (None, "") else None
                out["nav_source"] = "eastmoney-lsjz"
    except Exception:
        pass
    for k in ("size", "manage_fee", "custody_fee", "close", "volume", "amount", "nav"):
        if out.get(k) is not None:
            try:
                out[k] = float(out[k])
            except (TypeError, ValueError):
                out[k] = None
    size = out.get("size")
    out["size_yi"] = size / 1e8 if isinstance(size, (int, float)) else None
    mf, cf = out.get("manage_fee"), out.get("custody_fee")
    out["fee_complete"] = mf is not None and cf is not None
    out["sales_fee"] = None  # 理杏仁 fees 不提供销售服务费
    close, nav = out.get("close"), out.get("nav")
    if close and nav and out.get("trade_date") and out.get("trade_date") == out.get("nav_date"):
        out["premium_pct"] = (close / nav - 1.0) * 100.0
        out["premium_reason"] = "same_day"
        out["premium_basis"] = "same_day_nav"
        out["premium_date"] = out.get("trade_date")
    else:
        # 同日净值未出：用最近一个价格/净值同日的对子，明示为参考。
        pair = {}
        bmap = {str(b.get("date") or "")[:10]: b for b in bars if b.get("date")}
        nmap = {str(n.get("date") or "")[:10]: n for n in navs if n.get("date")}
        for d in sorted(set(bmap) & set(nmap), reverse=True):
            c, nv = bmap[d].get("close"), nmap[d].get("netValue")
            if c and nv:
                pair = {"date": d, "close": float(c), "nav": float(nv)}
                break
        if pair:
            out["premium_pct"] = (pair["close"] / pair["nav"] - 1.0) * 100.0
            out["premium_reason"] = "last_same_day"
            out["premium_basis"] = "last_same_day_nav"
            out["premium_date"] = pair["date"]
        elif close and nav:
            # 无同日对：用最新价格/最新净值做代理，必须标明跨日。
            out["premium_pct"] = (float(close) / float(nav) - 1.0) * 100.0
            out["premium_reason"] = "cross_day_proxy"
            out["premium_basis"] = "cross_day_proxy"
            out["premium_date"] = out.get("nav_date")
        else:
            out["premium_pct"] = None
            out["premium_reason"] = "nav_missing"
    # R-05：默认 postclose/auto 永远以官方同日净值为准，不得被实时 IOPV 覆盖；
    # 只有显式 intraday 且快照日==目标截止日时才采用实时值（上面已过滤 live）。
    if mode == "intraday" and live:
        out.update({k: live.get(k) for k in
                    ("live_price", "live_iopv", "live_asof", "live_premium_pct",
                     "live_size_yi", "shares") if live.get(k) is not None})
        if live.get("live_premium_pct") is not None:
            out["premium_pct"] = float(live["live_premium_pct"])
            out["premium_basis"] = "iopv_live"
            out["premium_reason"] = "intraday_iopv"
            out["premium_date"] = end_iso
        if live.get("live_size_yi") is not None:
            out["size_yi"] = float(live["live_size_yi"])
            out["size"] = out["size_yi"] * 1e8
            out["size_source"] = "tencent-shares*price"
            out["size_asof"] = live.get("live_asof")
            out["size_date"] = end_iso
    _apply_freshness(out, end_date, area=area, code=code)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"saved": dt.datetime.now().isoformat(), "data": out},
                                ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return out


def tier(r: dict) -> str:
    """L0-L4；缺失字段一律不冒充通过。"""
    if r.get("data_fresh") is False or str(r.get("fresh_reason") or "").strip():
        # H-03：行情/净值/折溢价未达最近交易日，不得给 L4 或据此做失败定性。
        return "L4-unverified" if r.get("trade_date") else "L0"
    if not r.get("trade_date"):
        # 没有行情数据 ≠ 停牌；规模/费率齐全时标未核实候选，不直接判 L1。
        if r.get("size_yi") is not None and r.get("fee_complete"):
            return "L4-unverified"
        return "L0"
    if r.get("volume") in (None, 0):
        return "L1"
    p = r.get("premium_pct")
    if p is not None and abs(p) > 5:
        return "L2"
    if r.get("size_yi") is None:
        return "L0"
    if r.get("size_yi") < 2:
        return "L3"
    if not r.get("fee_complete"):
        return "L3.5"
    if p is None:
        return "L4-unverified"
    basis = r.get("premium_basis")
    if basis == "same_day_nav":
        return "L4"
    if basis == "last_same_day_nav":
        return "L4-ref"
    if basis == "cross_day_proxy":
        return "L4-proxy"
    # 未知/缺 basis（包括 iopv_live、旧缓存缺字段）：不得默认当成 L4。
    return "L4-unverified"
