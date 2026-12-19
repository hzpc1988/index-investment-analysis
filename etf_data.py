# -*- coding: utf-8 -*-
"""ETF 交易可用性数据：官方份额×最新官方净值的估算基金净资产、管托费、成交额、净值/折溢价。

数据源：沪深交易所正式日度总份额、理杏仁/东方财富官方单位净值与日线。
不猜：取不到就 None；不使用盘中估算值、实时价、腾讯快照份额或场内总市值作门槛。
价格只取目标日已完成交易的收盘价；最新官方净值允许早于目标日，但必须保留真实
nav_date 并明确标记，禁止未来数据。
"""
from __future__ import annotations

import datetime as dt
import functools
import gzip
import hashlib
import json
import os
import pathlib
import threading
import urllib.request

import config

API = "https://open.lixinger.com/api"
# R-05：旧缓存可能是按 today 取数、未按 as_of 截断的结果，升级缓存目录强制重取。
CACHE = config.CACHE_DIR / "etf_metrics" / "v399"
TTL_HOURS = 12
_SHARES_MAP_CACHE: dict[str, dict] = {}
_SHARES_MAP_LOCK = threading.Lock()


def _official_shares_map(target_iso: str, *, force: bool = False) -> dict:
    """取得 ≤target 的官方日度份额（全市场映射）。

    目标日可能只公布了上交所或深交所之一；必须逐日向前补齐缺失代码，不能因
    “目标日有非空映射”就跳过另一交易所。失败/空结果不进入进程缓存。
    """
    with _SHARES_MAP_LOCK:
        if not force and target_iso in _SHARES_MAP_CACHE:
            return _SHARES_MAP_CACHE[target_iso]
        import etf_shares
        rows: dict = {}
        try:
            rows = etf_shares.load_official_shares(target_iso, force=force) or {}
        except Exception:
            rows = {}
        d0 = dt.date.fromisoformat(target_iso)
        # 先合并目标日（优先），再用之前已披露日补齐目标日尚未公布/分页缺失的代码；
        # 日期保留每条记录自己的 shares_date，不把旧日份额标成目标日。
        for back in range(1, 11):
            dp = d0 - dt.timedelta(days=back)
            if dp.weekday() >= 5:
                continue
            try:
                prev = etf_shares.load_official_shares(dp.isoformat()) or {}
            except Exception:
                prev = {}
            added = 0
            for code, rec in prev.items():
                if code not in rows:
                    rows[code] = rec
                    added += 1
            sources = {str(r.get("shares_source") or "") for r in rows.values() if isinstance(r, dict)}
            if rows and added == 0 and {"SSE", "SZSE"}.issubset(sources):
                break
        if rows:
            _SHARES_MAP_CACHE[target_iso] = rows
        return rows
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


def _path(code: str, as_of: str | None = None) -> pathlib.Path:
    return CACHE / f"{code}_{as_of or 'auto'}.json"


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
#: 内置兜底（JSON 权威休市日历缺失/损坏时仍可用；仅含已确认的 2026 年）。
_BUILTIN_MARKET_HOLIDAYS = {
    "cn": frozenset(dt.date(2026, 10, d) for d in range(1, 8)),
    # 2026 NYSE 主要休市日（独立于数据源响应；避免把周五假期当交易日/探针结果）。
    "us": frozenset({
        dt.date(2026, 1, 1), dt.date(2026, 1, 19), dt.date(2026, 2, 16),
        dt.date(2026, 4, 3), dt.date(2026, 5, 25), dt.date(2026, 6, 19),
        dt.date(2026, 7, 3), dt.date(2026, 9, 7), dt.date(2026, 11, 26),
        dt.date(2026, 12, 25),
    }),
}
_BUILTIN_HOLIDAY_THROUGH = {
    "cn": dt.date(2026, 12, 31), "us": dt.date(2026, 12, 31),
}
#: Lead 提供的权威休市日历（exchange_calendars 4.13.4 生成；只读，可缺省）。
_HOLIDAY_FILE = pathlib.Path(__file__).resolve().parent / "market_holidays.json"
_HOLIDAY_FILE_SOURCE = "builtin"
_HOLIDAY_FILE_THROUGH: dict[str, dt.date] = {}


@functools.lru_cache(maxsize=8)
def _load_holiday_catalog(path_str: str, mtime_ns: int,
                          size: int) -> tuple[dict[str, frozenset[dt.date]],
                                              dict[str, dt.date]]:
    """只读加载权威休市 JSON（按路径+mtime+size 做 LRU 缓存）。

    JSON 可缺省/损坏：安全回退内置 2026 表。`through` 之后的日期视为无权威
    休市数据（调用方保持候选/显式目标，由实时确认或 fail-closed 判旧，不瞎猜）。
    """
    holidays: dict[str, set[dt.date]] = {
        a: set(days) for a, days in _BUILTIN_MARKET_HOLIDAYS.items()
    }
    through: dict[str, dt.date] = dict(_BUILTIN_HOLIDAY_THROUGH)
    if path_str:
        try:
            obj = json.loads(pathlib.Path(path_str).read_text(encoding="utf-8"))
            markets = obj.get("markets") if isinstance(obj, dict) else None
            if isinstance(markets, dict):
                for area in ("cn", "hk", "us"):
                    spec = markets.get(area)
                    if not isinstance(spec, dict):
                        continue
                    try:
                        th = dt.date.fromisoformat(str(spec.get("through") or "")[:10])
                        through[area] = th
                    except ValueError:
                        pass
                    hs: set[dt.date] = set()
                    for days in (spec.get("holidays") or {}).values():
                        for s in days or []:
                            try:
                                hs.add(dt.date.fromisoformat(str(s)[:10]))
                            except (TypeError, ValueError):
                                continue
                    if hs:
                        holidays.setdefault(area, set()).update(hs)
        except Exception:  # noqa: BLE001
            # 可缺省/坏文件不得阻断：保留内置 fallback。
            pass
    return ({a: frozenset(v) for a, v in holidays.items()}, through)


def _holiday_catalog() -> tuple[dict[str, frozenset[dt.date]], dict[str, dt.date]]:
    try:
        st = _HOLIDAY_FILE.stat()
        return _load_holiday_catalog(str(_HOLIDAY_FILE), st.st_mtime_ns, st.st_size)
    except OSError:
        return _load_holiday_catalog("", 0, 0)


def _is_known_holiday(area: str, d: dt.date) -> bool:
    """权威已知休市：仅在覆盖 through 内生效；超范围返回 False（fail-closed）。"""
    holidays, through = _holiday_catalog()
    th = through.get(area)
    if th is not None and d > th:
        return False
    return d in holidays.get(area, frozenset())


def _market_holiday_through(area: str) -> dt.date | None:
    return _holiday_catalog()[1].get(area)


#: 兼容查看/旧调试：导入时加载当前权威目录（运行时判定走 _is_known_holiday）。
_KNOWN_MARKET_HOLIDAYS = _holiday_catalog()[0]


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
    """有限 live probe：只确认 candidate 当日是否有真实交易日数据。

    H-04：非降级但只到更早日期（上游尚未发布今日 bar）不能证明休市，
    `from_cache=True` 的派生缓存返回也不构成独立 live 证据；这些情况一律
    返回 None，不能据此把目标降为昨日。只有成功、非降级、非派生缓存且
    `max(dates) == candidate` 才返回 candidate；真实假期由已知休市/权威日历
    证据回退，不靠“较早日期的成功响应”猜测。
    """
    probe_code = code or _PROBE_CODES.get(area)
    if not probe_code or ds is None:
        return None
    try:
        start = candidate - dt.timedelta(days=20)
        res = ds.fetch_fundamental(probe_code, start, candidate, area=area)
        if (not getattr(res, "ok", False)
                or getattr(res, "degraded", False)
                or getattr(res, "from_cache", False)):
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
        if dates and max(dates) == candidate:
            return candidate
        return None
    except Exception:  # noqa: BLE001
        return None


def _previous_known_trading_day(area: str, d: dt.date,
                                cal: list[dt.date]) -> dt.date:
    """严格早于 d 的最近交易日：有覆盖日历用日历，否则跳周末+已知休市。"""
    if any(x > d for x in cal):
        le = [x for x in cal if x < d]
        if le:
            return le[-1]
    x = d - dt.timedelta(days=1)
    while x.weekday() >= 5 or _is_known_holiday(area, x):
        x -= dt.timedelta(days=1)
    return x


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
                        probe=None, status: dict | None = None) -> dt.date:
    """把自然日目标解析为该市场“最近已完成交易日”。

    · 默认（未指定目标）：按市场当地时钟与收盘时刻求候选最近已完成交易日。
      候选在日历/周末/已知休市中（含周五假期后的周末/周一盘前）统一用同一
      交易日回退判定器；未覆盖的普通工作日先查 probe，probe 只可确认候选本身
      （返回 candidate），不能以“成功但更早日期”证明休市（H-04）。没有确认的
      普通工作日保持候选，由 R-06 把昨日旧数据判未判定。
    · 显式截止日：同样检查已知休市/日历覆盖/周末；仅已知休市或周末回退上一
      交易日，普通工作日保留目标日（便于 R-06 拦截真正落后数据）。
    · probe 可选回调 `probe(area, candidate) -> date|None`；产品入口传入真实
      非降级、非派生缓存的 live probe。
    · status 可选可变字典：写入 `{confirmed: bool, reason: str}`，供直接入口
      把本入口 probe 失败/滞后/未确认状态传播到报告。显式目标/日历确认/
      权威休市回退均 confirmed=True；仅候选日缺少独立确认时为 False。
    """
    today = today or dt.date.today()
    try:
        cal = sorted(set(dates if dates is not None
                         else market_trading_dates(area, code=code)))
    except Exception:  # noqa: BLE001
        cal = []

    def _ret(value: dt.date, confirmed: bool, reason: str) -> dt.date:
        if status is not None:
            status.clear()
            status.update({"confirmed": bool(confirmed), "reason": reason})
        return value

    if requested is not None:
        req = requested
        if req in cal:
            return _ret(req, True, "explicit_calendar")
        if any(d > req for d in cal):
            # 日历已覆盖到目标日之后：目标日不在日历中 → 周末/节假日。
            le = [d for d in cal if d <= req]
            return _ret(le[-1] if le else _previous_known_trading_day(area, req, cal),
                        True, "explicit_calendar")
        if req.weekday() >= 5 or _is_known_holiday(area, req):
            return _ret(_previous_known_trading_day(area, req, cal),
                        True, "explicit_holiday_calendar")
        # 显式普通工作日（含今天/历史）：保留目标日，数据未更新时应判旧。
        return _ret(req, True, "explicit")
    # 默认目标：按市场当地日期与收盘时刻确定最近已完成交易日，不能拿缓存末日当目标。
    local_date, before_close = _market_clock(area, today, now)
    candidate = local_date - dt.timedelta(days=1) if before_close else local_date
    if candidate in cal:
        return _ret(candidate, True, "calendar")
    if any(d > candidate for d in cal):
        # 日历已覆盖到候选日之后：候选日不在日历中 → 周末/节假日。
        le = [d for d in cal if d <= candidate]
        return _ret(le[-1] if le else _previous_known_trading_day(area, candidate, cal),
                    True, "calendar_holiday")

    def _confirm(d: dt.date) -> dt.date | None:
        if probe is None:
            return None
        try:
            got = probe(area, d)
        except Exception:  # noqa: BLE001
            return None
        try:
            cd = (got if isinstance(got, dt.date) and not isinstance(got, dt.datetime)
                  else dt.date.fromisoformat(str(got)[:10]))
        except Exception:  # noqa: BLE001
            return None
        # H-04：只能确认候选当日；更早的“成功”响应不构成休市证据。
        return cd if cd == d else None

    if candidate.weekday() >= 5:
        wd = _prev_weekday(candidate)
        if _confirm(wd) is not None:
            return _ret(wd, True, "probe_confirmed")
        if wd in cal:
            return _ret(wd, True, "calendar")
        if _is_known_holiday(area, wd):
            return _ret(_previous_known_trading_day(area, candidate, cal),
                        True, "holiday_calendar")
        # 未覆盖/未知周末：按最近工作日作为待确认交易日（不让旧缓存冻结）。
        return _ret(wd, False, "weekend_unconfirmed")
    if _confirm(candidate) is not None:
        return _ret(candidate, True, "probe_confirmed")
    if _is_known_holiday(area, candidate):
        return _ret(_previous_known_trading_day(area, candidate, cal),
                    True, "holiday_calendar")
    # 无确认且非独立确认休市：保持候选（盘后上游滞后时昨日数据会被判旧/未判定）。
    return _ret(candidate, False, "probe_unconfirmed")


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
    if any(d > target for d in cal):
        le = [d for d in cal if d <= target]
        if le:
            return le[-1]
        return _previous_known_trading_day(area, target, cal)
    if target.weekday() >= 5 or _is_known_holiday(area, target):
        return _previous_known_trading_day(area, target, cal)
    # 日历未覆盖目标的普通工作日：按目标日为交易日要求数据更新到目标日
    # （例如显式 as_of=2026-12-16 只到 12-10 必须判不新鲜）。
    return target


def _apply_freshness(out: dict, target: dt.date, *, area: str,
                     code: str) -> dict:
    """v399：价格必须为目标日收盘；份额用目标日正式披露；净值允许最新已公布滞后并标记。"""
    try:
        expected = expected_trade_date(area, target, code=code)
    except Exception:  # noqa: BLE001
        expected = target
    expected_iso = expected.isoformat()
    trade_date = str(out.get("trade_date") or "")[:10]
    nav_date = str(out.get("nav_date") or "")[:10]
    shares_date = str(out.get("shares_date") or "")[:10]
    bad: list[str] = []
    # 价格只接受目标日已完成收盘；旧价格不能参与规模/折溢价否决。
    if trade_date != expected_iso:
        bad.append(f"trade_date={trade_date or '缺失'}")
    # 份额：交易所最新正式披露的日度总份额（允许目标日正式值尚未发布时用最近已披露值，
    # 但必须保留真实 shares_date，不得写成目标日/未来）。
    if not shares_date or shares_date > expected_iso:
        bad.append(f"shares_date={shares_date or '缺失'}")
    # 净值：最新已公布官方单位净值，允许早于目标日（QDII），但不得缺失或未来。
    if not nav_date or nav_date > expected_iso:
        bad.append(f"nav_date={nav_date or '缺失'}")
    out["expected_trade_date"] = expected_iso
    out["data_fresh"] = not bad
    if nav_date and nav_date <= expected_iso:
        out["nav_date_relation"] = "same_day" if nav_date == expected_iso else "lagged"
        out["nav_lag_days"] = (
            dt.date.fromisoformat(expected_iso) - dt.date.fromisoformat(nav_date)).days
    else:
        out.pop("nav_date_relation", None)
        out.pop("nav_lag_days", None)
    if bad:
        out["fresh_reason"] = "ETF数据不完整或日期不符：" + "；".join(bad)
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
                expired = bool(saved is None or now - saved >= dt.timedelta(hours=TTL_HOURS))
                parts.append(f"{f.name}|{body}|{st.st_mtime_ns}|{int(expired)}")
            except Exception:  # noqa: BLE001
                try:
                    st = f.stat()
                    parts.append(f"{f.name}|raw|{st.st_size}|{st.st_mtime_ns}")
                except Exception:  # noqa: BLE001
                    continue
    return ";".join(parts)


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


def fetch(code: str, *, force: bool = False, as_of: str | None = None,
          area: str | None = None) -> dict:
    """v399：官方日度份额×最新官方净值；不使用盘中估算值、实时价或腾讯快照份额。"""
    as_of_iso = _asof_iso(as_of)
    p = _path(code, as_of_iso)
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
            if dt.datetime.now() - saved < dt.timedelta(hours=TTL_HOURS):
                cached = dict(raw.get("data") or {})
                if cached:
                    _apply_freshness(cached, end_date, area=area, code=code)
                    if cached.get("data_fresh") is not False:
                        return cached
    except Exception:
        pass
    out: dict = {"code": code, "as_of": as_of_iso, "source_warnings": []}
    start = end_date - dt.timedelta(days=370)
    # 1) 正式份额：沪深交易所官方日度总份额（含自己的基准日）；失败不拿其它来源冒充。
    try:
        try:
            shmap = _official_shares_map(end_iso, force=True) if force else _official_shares_map(end_iso)
        except TypeError:
            # 兼容测试/旧调用注入的单参数映射器。
            shmap = _official_shares_map(end_iso)
        sh = shmap.get(code)
        if not sh and code[:1] in "013":
            # 深交所历史目标日：最新列表不含该日，按同一目标日走逐基金历史回退。
            import etf_shares
            sh = etf_shares.get_shares(code, end_iso, official_rows=shmap) or None
        if sh:
            out["shares"] = float(sh["shares"])
            out["shares_date"] = str(sh["shares_date"])[:10]
            out["shares_source"] = str(sh.get("shares_source") or "")
            out["shares_raw_unit"] = "万份"
            out["shares_raw_value"] = sh.get("raw_value")
    except Exception as e:  # noqa: BLE001
        out["source_warnings"].append(f"官方份额:{type(e).__name__}:{e}")
    # 2) 费用（理杏仁收盘后可得字段；失败由网页面费率补，页面只取费率，不取规模）。
    try:
        rows = _post("/cn/fund/fees", {"stockCode": code,
                                       "startDate": start.isoformat(),
                                       "endDate": end_iso}) or []
        rows = _rows_asof(rows, end_iso)
        latest = max(rows, key=lambda r: str(r.get("date") or "")) if rows else {}
        out["manage_fee"] = latest.get("m_f_r")
        out["custody_fee"] = latest.get("c_f_r")
        out["fee_date"] = str(latest.get("date") or "")[:10]
    except Exception as e:  # noqa: BLE001
        out["source_warnings"].append(f"ly fees:{type(e).__name__}")
    # 3) 已完成交易日日线收盘：优先理杏仁，失败用腾讯历史日线（绝不是实时快照）。
    bars = []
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
        out["trade_source"] = "lixinger-candlestick"
    except Exception as e:  # noqa: BLE001
        out["source_warnings"].append(f"ly bars:{type(e).__name__}")
    if not out.get("close") or not out.get("volume"):
        try:
            d = _tencent_daily(code, end_iso) or {}
            if d:
                out.update(d)
                out["trade_source"] = d.get("trade_source") or "tencent-day"
        except Exception as e:  # noqa: BLE001
            out["source_warnings"].append(f"tencent day:{type(e).__name__}")
    # 4) 最新官方单位净值：理杏仁 net-value + 东财 lsjz；只取 <= end_iso 的最大日期。
    navs = []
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
    except Exception as e:  # noqa: BLE001
        out["source_warnings"].append(f"ly nav:{type(e).__name__}")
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
    except Exception as e:  # noqa: BLE001
        out["source_warnings"].append(f"eastmoney nav:{type(e).__name__}")
    # 5) 数值归一和派生指标。规模=官方份额(份)×最新官方单位净值(元/份)的估算基金净资产。
    raw_shares_value, raw_nav_value = out.get("shares"), out.get("nav")
    for k in ("shares", "manage_fee", "custody_fee", "close", "volume", "amount", "nav"):
        if out.get(k) is not None:
            try:
                out[k] = float(out[k])
            except (TypeError, ValueError):
                out[k] = None
    out["size_label"] = "基金净资产规模（估算）"
    shares, nav = out.get("shares"), out.get("nav")
    sd, nd = str(out.get("shares_date") or "")[:10], str(out.get("nav_date") or "")[:10]
    out["size_exact_yi"] = None
    out["size_yuan"] = None
    if shares and nav and shares > 0 and sd and nd and sd <= end_iso and nd <= end_iso:
        out["size_yi"] = round(shares * nav / 1e8, 6)
        out["size_source"] = "沪深交易所正式日度份额×最新官方单位净值（估算）"
        # v428：门槛决策用未舍入 Decimal；原 float size_yi 只保留兼容展示。
        try:
            from decimal import Decimal
            sh_d = Decimal(str(raw_shares_value))
            nav_d = Decimal(str(raw_nav_value))
            if sh_d.is_finite() and nav_d.is_finite() and sh_d > 0 and nav_d > 0:
                sy = sh_d * nav_d
                out["size_yuan"] = str(sy)
                out["size_exact_yi"] = str(sy / Decimal("100000000"))
        except Exception:  # noqa: BLE001
            out["size_exact_yi"] = None
            out["size_yuan"] = None
    else:
        out["size_yi"] = None
        out.pop("size_source", None)
    mf, cf = out.get("manage_fee"), out.get("custody_fee")
    out["fee_complete"] = mf is not None and cf is not None
    out["sales_fee"] = None
    close, nav = out.get("close"), out.get("nav")
    trade_date, nav_date = str(out.get("trade_date") or "")[:10], str(out.get("nav_date") or "")[:10]
    if close and nav and trade_date and nav_date and nav_date <= end_iso:
        out["premium_pct"] = (close / nav - 1.0) * 100.0
        out["premium_reason"] = "official_nav"
        out["premium_basis"] = ("official_nav_same_day" if trade_date == nav_date
                                else "official_nav_lagged")
        out["nav_is_target_day"] = (nav_date == trade_date)
    else:
        out["premium_pct"] = None
        out["premium_reason"] = "nav_missing"
        out["premium_basis"] = None
    _apply_freshness(out, end_date, area=area, code=code)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"saved": dt.datetime.now().isoformat(), "data": out},
                                ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return out


def tier(r: dict) -> str:
    """内部分层：数据日期不符/缺失→未核实；只有完整官方净值（可滞后并标记）才 L4。"""
    if r.get("data_fresh") is False or str(r.get("fresh_reason") or "").strip():
        return "L4-unverified" if r.get("trade_date") else "L0"
    if not r.get("trade_date"):
        if r.get("size_yi") is not None and r.get("fee_complete"):
            return "L4-unverified"
        return "L0"
    if r.get("volume") in (None, 0):
        return "L1"
    p = r.get("premium_pct")
    if p is not None and abs(p) > 5:
        return "L2"
    if r.get("size_yi") is None and r.get("size_exact_yi") is None:
        return "L0"
    try:
        from decimal import Decimal
        if r.get("size_yuan") is not None:
            size_ok = Decimal(str(r["size_yuan"])) > Decimal("200000000")
        elif r.get("size_exact_yi") is not None:
            size_ok = Decimal(str(r["size_exact_yi"])) > Decimal("2")
        else:
            size_ok = float(r.get("size_yi") or 0) > 2.0
    except Exception:  # noqa: BLE001
        return "L0"
    if not size_ok:
        return "L3"
    if not r.get("fee_complete"):
        return "L3.5"
    if p is None:
        return "L4-unverified"
    if r.get("premium_basis") in ("official_nav_same_day", "official_nav_lagged"):
        return "L4"
    return "L4-unverified"
