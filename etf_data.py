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
import hk_official_calendar as _hk_official

API = "https://open.lixinger.com/api"
# R-05：旧缓存可能是按 today 取数、未按 as_of 截断的结果，升级缓存目录强制重取。
CACHE = config.CACHE_DIR / "etf_metrics" / "v399"
TTL_HOURS = 12
_SHARES_MAP_CACHE: dict[str, dict] = {}
_SHARES_MAP_LOCK = threading.Lock()
_RAW_LOCAL = threading.local()


def _raw_begin() -> None:
    _RAW_LOCAL.hashes = []


def _raw_add(data: bytes) -> None:
    try:
        lst = getattr(_RAW_LOCAL, "hashes", None)
        if lst is None:
            lst = []
            _RAW_LOCAL.hashes = lst
        lst.append(hashlib.sha256(data).hexdigest())
    except Exception:  # noqa: BLE001
        pass


def _raw_take() -> list[str]:
    try:
        lst = list(getattr(_RAW_LOCAL, "hashes", []) or [])
        _RAW_LOCAL.hashes = []
        return lst
    except Exception:  # noqa: BLE001
        return []


def _canonical_hash(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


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
            # 目标日接口失败/尚未披露：同日过期但哈希完整的缓存仍可按真实日期使用；
            # 没有同日缓存时再往下按 T-1/T-2 逐日回退（每条记录保留自己的 shares_date）。
            try:
                rows = etf_shares.load_cached_official_shares(target_iso) or {}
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
                import official_calendar as _ocal
                if _ocal.is_open("cn", dp) is False:
                    continue
            except Exception:  # noqa: BLE001
                pass
            try:
                prev = etf_shares.load_cached_official_shares(dp.isoformat()) or {}
                if not prev:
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
    _raw_add(raw)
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
_PROBE_CODES = {"cn": "000300", "us": ".INX"}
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
                for area in ("cn", "us"):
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
    if area == "hk":
        # v486: HK dates are decided by the official 1990-2027 calendar only.
        # HSI (or any live probe) must never confirm or replace a HK open day.
        return None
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
    """严格早于 d 的最近交易日：HK 只认官方日历，其它市场沿用旧逻辑。"""
    if area == "hk":
        try:
            prev = _hk_official.previous_open(d)
        except Exception:  # noqa: BLE001
            prev = None
        if prev is None:
            raise _hk_official.HKCalendarUncovered(f"no earlier official HK open day before {d}")
        return prev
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

    HK 只返回官方历史日历的 1990-2027 开市日（不读取 HSI 缓存，忽略 code）；
    CN/US 沿用基准指数缓存（cn 000300/000001、us .INX），另可附带同一市场的
    指定 code。缓存按文件状态+函数对象签名失效。
    """
    if area == "hk":
        try:
            cal = _hk_official.load()
            dates = sorted(cal.open_dates) if cal is not None else []
        except Exception:  # noqa: BLE001
            dates = []
        if end is not None:
            dates = [d for d in dates if d <= end]
        return dates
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


def _hk_official_target_date(requested: dt.date | None, *, today: dt.date | None = None,
                             now: dt.datetime | None = None,
                             status: dict | None = None) -> dt.date:
    """Resolve a HK target date exclusively from the official 1990-2027 calendar.

    HK ignores explicit ``dates`` injection, HSI caches, third-party holiday
    tables and live probes.  Requests outside the official coverage fail closed
    with ``HKCalendarUncovered``; a closed target returns the preceding official
    open day, and a target with no earlier official open day is rejected.
    """
    cal = _hk_official.load()
    if cal is None:
        raise _hk_official.HKCalendarUncovered(
            "HK official historical calendar is unavailable"
        )
    if requested is None:
        target, _before_close = _market_clock("hk", today or dt.date.today(), now)
    else:
        target = requested
    if target < cal.coverage_start or target > cal.coverage_end:
        raise _hk_official.HKCalendarUncovered(
            "HK official historical calendar covers "
            f"{cal.coverage_start}..{cal.coverage_end}; refusing {target}"
        )
    if _hk_official.is_open(target) is True:
        if status is not None:
            status.clear()
            status.update({"confirmed": True, "reason": "hk_official_calendar"})
        return target
    prev = _hk_official.previous_open(target)
    if prev is None:
        raise _hk_official.HKCalendarUncovered(
            f"no earlier official HK open day for {target}"
        )
    if status is not None:
        status.clear()
        status.update({"confirmed": True, "reason": "hk_official_calendar_holiday"})
    return prev


def resolve_target_date(area: str, requested: dt.date | None = None, *,
                        code: str | None = None, today: dt.date | None = None,
                        dates: list[dt.date] | None = None,
                        now: dt.datetime | None = None,
                        probe=None, status: dict | None = None) -> dt.date:
    """解析该市场的“最新交易日”（或显式指定的历史交易日）。

    · 默认（未指定目标）：按市场当地日期，取“不晚于当前当地日期”的最近一个
      交易日；盘中可为当天，不要求已收盘。它是日历事实，不代表 T 日数据齐全。
      周末/节假日用官方日历/休市目录回退到此前交易日；日历未覆盖时才用 probe
      确认候选本身（成功但更早日期不能证明休市，H-04）。
    · 显式截止日：同样检查已知休市/日历覆盖/周末；仅已知休市或周末回退上一
      交易日，普通工作日保留指定日（便于 R-06 拦截真正落后数据）。
    · probe 可选回调 `probe(area, candidate) -> date|None`；产品入口传入真实
      非降级、非派生缓存的 live probe。
    · status 可选可变字典：写入 `{confirmed: bool, reason: str}`，供直接入口
      把本入口 probe 失败/滞后/未确认状态传播到报告。显式目标/日历确认/
      权威休市回退均 confirmed=True；仅候选日缺少独立确认时为 False。
    """
    today = today or dt.date.today()
    if area == "hk":
        # v486: official calendar only; ignore dates/code/probe and every
        # third-party or HSI fallback.
        return _hk_official_target_date(
            requested, today=today, now=now, status=status
        )
    try:
        import official_calendar as _ocal
        _ocal_cal = _ocal.load(area)
    except Exception:  # noqa: BLE001
        _ocal_cal = None
    if _ocal_cal is not None and dates is None:
        if requested is not None:
            _st = _ocal.status(area, requested)
            if _st == "closed":
                _prev = _ocal.previous_open(area, requested)
                if _prev is not None:
                    if status is not None:
                        status.clear(); status.update({"confirmed": True, "reason": "official_calendar_holiday"})
                    return _prev
            elif _st == "open":
                if status is not None:
                    status.clear(); status.update({"confirmed": True, "reason": "official_calendar"})
                return requested
        else:
            # 用户最终口径：最新交易日只由当地日期与交易日历决定，盘中可为当天；
            # 是否收盘、数据是否齐全由“最新数据日期”逐指数/指标/字段在明细标注。
            _local_date, _before_close = _market_clock(area, today, now)
            _cand = _local_date
            _st = _ocal.status(area, _cand)
            if _st == "open":
                if status is not None:
                    status.clear(); status.update({"confirmed": True, "reason": "official_calendar"})
                return _cand
            if _st == "closed":
                _prev = _ocal.previous_open(area, _cand)
                if _prev is not None:
                    if status is not None:
                        status.clear(); status.update({"confirmed": True, "reason": "official_calendar_holiday"})
                    return _prev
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
    # 默认目标：按市场当地日期与交易日历取最新交易日（盘中可为当天），
    # 不能拿缓存末日当目标，也不能因未收盘把当天从“最新交易日”中删掉。
    local_date, before_close = _market_clock(area, today, now)
    candidate = local_date
    if candidate in cal:
        return _ret(candidate, True, "calendar")
    if any(d > candidate for d in cal):
        # 日历已覆盖到候选日之后：候选日不在日历中 → 周末/节假日。
        le = [d for d in cal if d <= candidate]
        return _ret(le[-1] if le else _previous_known_trading_day(area, candidate, cal),
                    True, "calendar_holiday")
    # 缓存日历未覆盖候选日（常见于当天）：交易所休市目录有效覆盖内，周末/已知
    # 休市即回退，普通工作日即交易日（日历事实，不再等收盘或等数据更新）。
    try:
        _through = _market_holiday_through(area)
    except Exception:  # noqa: BLE001
        _through = None
    _covered = _through is not None and candidate <= _through
    if candidate.weekday() >= 5 or _is_known_holiday(area, candidate):
        if _covered or _through is None:
            return _ret(_previous_known_trading_day(area, candidate, cal),
                        True, "holiday_calendar")
    elif _covered:
        return _ret(candidate, True, "market_holiday_calendar")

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
    if area == "hk":
        return _hk_official_target_date(target)
    today = today or dt.date.today()
    try:
        import official_calendar as _ocal
        _ocal_cal = _ocal.load(area)
    except Exception:  # noqa: BLE001
        _ocal_cal = None
    if _ocal_cal is not None and dates is None:
        _st = _ocal.status(area, target)
        if _st == "open":
            return target
        if _st == "closed":
            _prev = _ocal.previous_open(area, target)
            if _prev is not None:
                return _prev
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


def _fallback_lag_days(area: str, data_date: dt.date, expected: dt.date) -> int:
    """无官方完整日历时只用周末+已知休市的退市日计数（覆盖外不冒充官方）。

    HK must never use this fallback: it uses the official calendar directly.
    """
    if area == "hk":
        cal = _hk_official.load()
        if cal is None:
            raise _hk_official.HKCalendarUncovered("HK official calendar unavailable")
        import source_rules
        lag = source_rules.trading_day_lag(data_date, expected, cal)
        if lag is None:
            raise _hk_official.HKCalendarUncovered(
                f"HK lag outside official coverage: {data_date}..{expected}"
            )
        return int(lag)
    if data_date > expected:
        return -1
    n = 0
    d = data_date + dt.timedelta(days=1)
    while d <= expected:
        if d.weekday() < 5 and not _is_known_holiday(area, d):
            n += 1
        d += dt.timedelta(days=1)
    return n


def _price_window(area: str, expected: dt.date, code: str) -> list[dt.date]:
    """价格的 T/T-1/T-2 市场交易日窗口；任何异常都只保留 T，绝不扩窗。"""
    try:
        import valuation_window as _vw
        win = _vw.trading_window(area, expected, code=code)
        if win:
            return list(win)
    except _hk_official.HKCalendarUncovered:
        raise
    except Exception:  # noqa: BLE001
        pass
    return [expected]


def _source_state_text(obs: dict | None, key: str, label: str) -> str:
    o = (obs or {}).get(key) or {}
    state = str(o.get("state") or "missing")
    if state == "ok":
        return f"{label} {o.get('date') or '日期缺失'}"
    if state == "error":
        return f"{label}请求失败"
    return f"{label}无返回"


def _etf_sources_text(out: dict) -> str:
    po = out.get("price_observations") or {}
    no = out.get("nav_observations") or {}
    parts = [
        _source_state_text(po, "exchange_eod", "交易所官方日行情"),
        _source_state_text(po, "lixinger_price", "理杏仁日线"),
        _source_state_text(po, "tencent_price", "腾讯日线"),
    ]
    if str((no.get("manager_official") or {}).get("state") or "") in ("ok", "error"):
        parts.insert(3, _source_state_text(no, "manager_official", "管理人官网官方净值"))
    parts.extend([
        _source_state_text(no, "lixinger_net_value", "理杏仁净值"),
        _source_state_text(no, "eastmoney_lsjz", "东方财富净值"),
    ])
    return "来源状态：" + "；".join(parts)


def _nav_sources_text(out: dict) -> str:
    no = out.get("nav_observations") or {}
    parts = []
    if str((no.get("manager_official") or {}).get("state") or "") in ("ok", "error"):
        parts.append(_source_state_text(no, "manager_official", "管理人官网官方净值"))
    parts.extend([
        _source_state_text(no, "lixinger_net_value", "理杏仁净值"),
        _source_state_text(no, "eastmoney_lsjz", "东方财富净值"),
    ])
    return "净值来源状态：" + "；".join(parts)


def _refresh_premium(out: dict, end_iso: str) -> None:
    close, nav = out.get("close"), out.get("nav")
    trade_date = str(out.get("trade_date") or "")[:10]
    nav_date = str(out.get("nav_date") or "")[:10]
    if close and nav and trade_date and nav_date and nav_date <= end_iso:
        out["premium_pct"] = (close / nav - 1.0) * 100.0
        out["premium_reason"] = "official_nav"
        out["premium_basis"] = ("official_nav_same_day" if trade_date == nav_date
                                else "official_nav_lagged")
        if out["premium_basis"] == "official_nav_lagged":
            out["premium_disclosure"] = (
                f"代理折溢价：收盘价日{trade_date}、官方净值日{nav_date}；"
                "跨日配对，不是 T 日真实折溢价；用于 ±5% 门槛时结论对日期配对敏感。"
            )
        else:
            out["premium_disclosure"] = ""
        out["nav_is_target_day"] = (nav_date == trade_date)
    else:
        out["premium_pct"] = None
        out["premium_reason"] = "nav_missing"
        out["premium_basis"] = None
        out["premium_disclosure"] = ""


def _apply_freshness(out: dict, target: dt.date, *, area: str,
                     code: str, is_qdii: bool = False) -> dict:
    """日频官方字段统一 T/T-1/T-2 取最近有效权威值（标最新数据日期）。

    估值另由 valuation_window 处理；这里覆盖 ETF 收盘价/成交量、官方单位净值
    （境内/QDII 统一）与正式日度总份额。T-2 仍无才资料不全；旧日期只写实际
    数据日（T-1/T-2），不写“回退”、不冒充 T 日。双源冲突或腾讯单源一律降级。
    """
    try:
        expected = expected_trade_date(area, target, code=code)
    except _hk_official.HKCalendarUncovered:
        raise
    except Exception:  # noqa: BLE001
        expected = target
    expected_iso = expected.isoformat()
    window = _price_window(area, expected, code)
    window_iso = [d.isoformat() for d in window]
    try:
        import valuation_window as _vw
        price_offset = _vw.window_offset(str(out.get("trade_date") or "")[:10], window) \
            if out.get("trade_date") else None
        labels = tuple(_vw.FALLBACK_LABELS)
    except Exception:  # noqa: BLE001
        price_offset = 0 if str(out.get("trade_date") or "")[:10] == expected_iso else None
        labels = ("T", "T-1", "T-2")
    trade_date = str(out.get("trade_date") or "")[:10]
    nav_date = str(out.get("nav_date") or "")[:10]
    shares_date = str(out.get("shares_date") or "")[:10]
    bad: list[str] = []
    details: list[str] = []
    # 价格：T 优先；T 无权威已完成收盘时只允许回退到 T-1/T-2，且必须仍是权威源。
    if not trade_date:
        bad.append("trade_date=缺失")
        details.append(f"缺少收盘价日期（最新交易日 T={expected_iso}，窗口 {window_iso}）")
    elif price_offset is None:
        bad.append(f"trade_date={trade_date}")
        details.append(
            f"收盘价实际日期 {trade_date} 不在目标窗口 T={expected_iso}、"
            f"T-1/T-2 {window_iso[1:]} 内（{_etf_sources_text(out)}）")
    elif price_offset > 0 and out.get("price_authority_ok") is not True:
        bad.append(f"trade_date={trade_date}")
        details.append(
            f"最近可取收盘价为 {trade_date}，但仅有腾讯日线单源（无硬决策权限）；"
            f"最新交易日 T={expected_iso} 与 T-1/T-2 {window_iso[1:]} 均无可用的权威已完成收盘价"
            f"（{_etf_sources_text(out)}）")
    try:
        import official_calendar as _ocal
        _official_cal = _ocal.load(area)
    except Exception:  # noqa: BLE001
        _official_cal = None
    if area == "hk":
        _official_cal = _hk_official.load()
    _has_official = _official_cal is not None
    # 份额：交易所正式披露；统一 T/T-1/T-2，T-2 仍无才资料不全。
    if not shares_date or shares_date > expected_iso:
        bad.append(f"shares_date={shares_date or '缺失'}")
        details.append(
            f"缺少最新交易日 T={expected_iso} 及之前的正式份额日期"
            "（交易所官方日度份额接口未取得该代码的正式披露记录）"
            if not shares_date else
            f"正式份额日期 {shares_date} 晚于最新交易日 T={expected_iso}")
    else:
        sd = dt.date.fromisoformat(shares_date)
        lag = None
        if _has_official:
            if area == "hk":
                import source_rules
                fs = source_rules.freshness_status(
                    "shares", sd, expected, _official_cal
                )
            else:
                import official_calendar as _ocal
                fs = _ocal.freshness(area, "shares", sd, expected)
            out["shares_freshness"] = fs
            if fs == "fresh":
                lag = 0 if sd == expected else 1
            elif fs == "stale":
                bad.append(f"shares_date={shares_date} 超出T/T-1/T-2窗口")
                details.append(
                    f"正式份额日期 {shares_date} 超出 T/T-1/T-2 窗口"
                    f"（最新交易日 T={expected_iso}，T-2 仍无有效值；最新数据日期 {shares_date}；"
                    "来源：交易所官方日度份额）")
            elif fs != "calendar_unverified":
                bad.append(f"shares_date={shares_date} {fs}")
                details.append(f"正式份额日期 {shares_date} 无法按官方日历确认（{fs}）")
        if lag is None and not _has_official:
            _lag = _fallback_lag_days(area, sd, expected)
            out["shares_lag_days"] = _lag
            if _lag < 0 or _lag > 2:
                bad.append(f"shares_date={shares_date} 超出T/T-1/T-2窗口")
                details.append(
                    f"正式份额日期 {shares_date} 超出 T/T-1/T-2 窗口"
                    f"（最新交易日 T={expected_iso}，T-2 仍无有效值；最新数据日期 {shares_date}；"
                    "来源：交易所官方日度份额）")
    # 净值：官方/镜像；境内与 QDII 统一 T/T-1/T-2。
    if not nav_date or nav_date > expected_iso:
        bad.append(f"nav_date={nav_date or '缺失'}")
        details.append(
            f"缺少最新交易日 T={expected_iso} 及之前的官方单位净值日期"
            f"（{_nav_sources_text(out)}）"
            if not nav_date else
            f"官方单位净值日期 {nav_date} 晚于最新交易日 T={expected_iso}")
    else:
        nd = dt.date.fromisoformat(nav_date)
        nav_max = 2
        if _has_official:
            if area == "hk":
                import source_rules
                fs = source_rules.freshness_status(
                    "nav", nd, expected, _official_cal, qdii=is_qdii
                )
            else:
                import official_calendar as _ocal
                fs = _ocal.freshness(area, "nav", nd, expected, qdii=is_qdii)
            out["nav_freshness"] = fs
            if fs == "stale":
                bad.append(f"nav_date={nav_date} 超出T/T-1/T-2窗口")
                details.append(
                    f"官方单位净值日期 {nav_date} 超出 T/T-1/T-2 窗口"
                    f"（最新交易日 T={expected_iso}，T-2 仍无有效值；最新数据日期 {nav_date}；"
                    f"{_nav_sources_text(out)}）")
            elif fs not in ("fresh", "calendar_unverified"):
                bad.append(f"nav_date={nav_date} {fs}")
                details.append(f"官方单位净值日期 {nav_date} 无法按官方日历确认（{fs}）")
        else:
            _lag = _fallback_lag_days(area, nd, expected)
            out["nav_lag_trading_days"] = _lag
            if _lag < 0 or _lag > nav_max:
                bad.append(f"nav_date={nav_date} 超出T/T-1/T-2窗口")
                details.append(
                    f"官方单位净值日期 {nav_date} 超出 T/T-1/T-2 窗口"
                    f"（最新交易日 T={expected_iso}，T-2 仍无有效值；最新数据日期 {nav_date}；"
                    f"{_nav_sources_text(out)}）")
    # P1b 双源/单源权限结果：冲突或低权限单源不能支撑入选/否决。
    if out.get("price_conflict"):
        bad.append("price_conflict（同日双源价格量化后不相等）")
        details.append("同一交易日交易所官方日行情与另一价格源量化后不相等，价格冲突")
    if out.get("volume_conflict"):
        bad.append("volume_conflict（同日双源成交量统一单位后超1最小单位）")
        details.append("同一交易日双源成交量统一单位后超出容差，成交量冲突")
    if out.get("nav_conflict"):
        bad.append("nav_conflict（同日双源净值量化后不相等）")
        details.append("同一交易日理杏仁与东方财富官方单位净值量化后不相等，净值冲突")
    if out.get("price_authority_ok") is False:
        bad.append("price_source=tencent_single_source（腾讯价格单源无硬决策权限）")
        details.append(
            f"收盘价仅有腾讯日线单源（实际 {trade_date or '缺失'}），腾讯单源无硬决策权限"
            f"（{_etf_sources_text(out)}）")
    out["expected_trade_date"] = expected_iso
    out["price_target_date"] = expected_iso
    out["price_actual_date"] = trade_date or None
    _price_ok = bool(trade_date) and price_offset is not None and (
        (price_offset == 0 and out.get("price_authority_ok") is not False)
        or (price_offset > 0 and out.get("price_authority_ok") is True))
    out["price_fallback"] = bool(_price_ok and price_offset and price_offset > 0)
    if _price_ok:
        out["price_fallback_label"] = (
            labels[price_offset] if price_offset < len(labels) else f"T-{price_offset}")
        if out["price_fallback"]:
            out["price_fallback_reason"] = (
                f"最新交易日 T={expected_iso} 无可用权威收盘价，使用最新数据日期 "
                f"{trade_date}（{out['price_fallback_label']}）已完成收盘价")
        else:
            out.pop("price_fallback_reason", None)
    else:
        out["price_fallback"] = False
        out["price_fallback_label"] = "未取得"
        out.pop("price_fallback_reason", None)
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
        out["fresh_detail"] = "；".join(details) if details else out["fresh_reason"]
    else:
        out.pop("fresh_reason", None)
        out.pop("fresh_detail", None)
    out["tier"] = tier(out)
    return out


def _metric_snapshot_for_day(code: str, day: dt.date) -> tuple[dict, dict] | tuple[None, None]:
    """读取并校验此前为某交易日实际抓取的 ETF 指标快照（仅接受有规范哈希的 v2 快照）。"""
    p = _path(code, day.isoformat())
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        data = raw.get("data") if isinstance(raw, dict) else None
        if not isinstance(data, dict):
            return None, None
        stored = raw.get("canonical_payload_sha256")
        if (raw.get("canonicalization_version") != "iia-etf-metrics/2"
                or not isinstance(stored, str) or not stored
                or _canonical_hash(data) != stored):
            return None, None
        return data, raw
    except Exception:  # noqa: BLE001
        return None, None


def _apply_cached_price_fallback(out: dict, *, end_date: dt.date, area: str,
                                 code: str) -> bool:
    """T 日无权威收盘价时，逐 ETF 回退至 T-1、T-2 的已完成权威收盘快照。

    只取历史快照里的价格/成交量字段（用它的真实 trade_date 与来源），
    份额、官方净值仍用本次目标日口径，不把旧价格冒充 T。只接受
    exchange-eod / lixinger 等有硬决策权限且哈希校验通过的 v2 快照。
    """
    try:
        expected = expected_trade_date(area, end_date, code=code)
    except _hk_official.HKCalendarUncovered:
        raise
    except Exception:  # noqa: BLE001
        expected = end_date
    try:
        import valuation_window as _vw
        window = _vw.trading_window(area, expected, code=code)
        labels = tuple(_vw.FALLBACK_LABELS)
    except _hk_official.HKCalendarUncovered:
        raise
    except Exception:  # noqa: BLE001
        return False
    current_date = str(out.get("trade_date") or "")[:10]
    if current_date == expected.isoformat() and out.get("price_authority_ok") is not False:
        return False
    for offset, day in enumerate(window[1:], start=1):
        data, raw = _metric_snapshot_for_day(code, day)
        if not data:
            continue
        if data.get("price_conflict") or data.get("volume_conflict"):
            continue
        if data.get("price_authority_ok") is not True:
            continue
        if str(data.get("trade_date") or "")[:10] != day.isoformat():
            continue
        if data.get("close") is None or data.get("volume") is None:
            continue
        src = str(data.get("trade_source") or "")
        if not src or src.startswith("tencent"):
            continue
        for k in ("trade_date", "close", "volume", "amount", "trade_source",
                  "price_authority_ok", "price_sources", "price_source_url",
                  "price_check_status", "volume_check_calibration",
                  "price_conflict", "volume_conflict"):
            if k in data:
                out[k] = data[k]
        out["price_authority_ok"] = True
        out["price_conflict"] = False
        out["volume_conflict"] = False
        out["price_fallback_source"] = src
        out["price_fallback_snapshot"] = {
            "saved_at": raw.get("saved_at") or raw.get("saved"),
            "source_as_of": day.isoformat(),
            "canonical_payload_sha256": raw.get("canonical_payload_sha256"),
            "raw_response_sha256": raw.get("raw_response_sha256"),
            "evidence_grade": raw.get("evidence_grade"),
        }
        out["price_fallback_observed"] = data.get("price_observations")
        out["price_fallback_label"] = (
            labels[offset] if offset < len(labels) else f"T-{offset}")
        return True
    return False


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
            _body = urllib.request.urlopen(u, timeout=15).read()
            _raw_add(_body)
            obj = json.loads(_body)
            days = ((obj.get("data") or {}).get(prefix + code) or {}).get("day") or []
            if days:
                usable = [r for r in days if not as_of or str(r[0])[:10] <= end.isoformat()]
                if not usable:
                    return {}
                r = usable[-1]
                return {"trade_date": str(r[0])[:10],
                        "close": float(r[2]) if r[2] else None,
                        # 腾讯 K 线成交量单位为“手”，统一换算为份额（1手=100份）。
                        "volume": float(r[5]) * 100.0 if r[5] else None,
                        "volume_unit": "share",
                        "trade_source": "tencent-day"}
        except Exception:
            pass
    return {}


def _exchange_eod_daily(code: str, as_of: str | None = None) -> dict:
    """v457：交易所官方日行情（SSE/SZSE），价格/成交量权威单源。

    沪市：上交所行情服务 dayk（date,open,high,low,close,volume，volume=份）；
    深市：深交所基金历史行情（date,open,close,low,high,change,pct,volume,amount，
    volume 单位为手，统一 ×100 为份）。官方源可单独支撑 hard decision。
    """
    today = dt.date.today()
    end = today
    if as_of:
        try:
            end = min(today, dt.date.fromisoformat(str(as_of)[:10]))
        except ValueError:
            end = today
    end_iso = end.isoformat()
    headers = {"User-Agent": "Mozilla/5.0"}
    if code[:1] in ("5", "6"):
        u = (f"http://yunhq.sse.com.cn:32041/v1/sh1/dayk/{code}"
             "?begin=0&end=100000&select=date,open,high,low,close,volume")
        try:
            req = urllib.request.Request(u, headers={**headers, "Referer": "https://www.sse.com.cn/"})
            _body = urllib.request.urlopen(req, timeout=20).read()
            _raw_add(_body)
            obj = json.loads(_body)
            best: dict | None = None
            for r in obj.get("kline") or []:
                if not isinstance(r, list) or len(r) < 6 or r[0] is None:
                    continue
                s = str(r[0]).strip()[:8]
                if len(s) != 8 or not s.isdigit():
                    continue
                d = f"{s[:4]}-{s[4:6]}-{s[6:8]}"
                if d > end_iso:
                    continue
                if best is None or d > best["date"]:
                    best = {"date": d, "close": float(r[4]), "volume": float(r[5]),
                            "amount": None, "trade_source": "exchange-eod-sse",
                            "exchange": "sse", "volume_unit": "share",
                            "source_url": "https://yunhq.sse.com.cn:32041/v1/sh1/dayk/"}
            return best or {}
        except Exception:  # noqa: BLE001 - 交给 fetch 统一记 error，不能伪装 missing
            raise
    if code[:2] in ("15", "16"):
        u = (f"https://www.szse.cn/api/market/ssjjhq/getHistoryData?"
             f"cycleType=32&marketId=1&code={code}")
        try:
            req = urllib.request.Request(u, headers={**headers, "Referer": "https://www.szse.cn/"})
            _body = urllib.request.urlopen(req, timeout=20).read()
            _raw_add(_body)
            obj = json.loads(_body)
            best = None
            _rows = (obj.get("data") or {}).get("picupdata") or []
            _amounts: list[float] = []
            for r in _rows:
                if not isinstance(r, list) or len(r) < 9 or not r[0]:
                    continue
                d = str(r[0])[:10]
                if d > end_iso:
                    continue
                if r[8] not in (None, ""):
                    try:
                        _amounts.append(float(r[8]))
                    except (TypeError, ValueError):
                        pass
                if best is None or d > best["date"]:
                    best = {"date": d, "close": float(r[2]),
                            "volume": float(r[7]) * 100.0,
                            "amount": float(r[8]) if r[8] not in (None, "") else None,
                            "trade_source": "exchange-eod-szse",
                            "exchange": "szse", "volume_unit": "share",
                            "source_url": "https://www.szse.cn/api/market/ssjjhq/getHistoryData"}
            if best is not None and _amounts:
                # 固定区间：最近 20 个交易日（含实际价格日）的日均成交额。
                best["amount_avg_20d"] = round(sum(_amounts[-20:]) / len(_amounts[-20:]), 2)
                best["amount_window"] = "20_trading_days"
            return best or {}
        except Exception:  # noqa: BLE001 - 交给 fetch 统一记 error，不能伪装 missing
            raise
    return {}


def fetch(code: str, *, force: bool = False, as_of: str | None = None,
          area: str | None = None, is_qdii: bool = False) -> dict:
    """v399：官方日度份额×最新官方净值；不使用盘中估算值、实时价或腾讯快照份额。"""
    as_of_iso = _asof_iso(as_of)
    _raw_begin()
    p = _path(code, as_of_iso)
    today = dt.date.today()
    try:
        end_date = min(today, dt.date.fromisoformat(as_of_iso)) if as_of_iso else today
    except ValueError:
        end_date = today
    end_iso = end_date.isoformat()
    area = area or _area_of_code(code)
    legacy_data: dict = {}
    try:
        if not force:
            raw = json.loads(p.read_text(encoding="utf-8"))
            saved = dt.datetime.fromisoformat(raw.get("saved_at") or raw.get("saved", ""))
            if saved.tzinfo is None:
                saved = saved.astimezone()
            _now = dt.datetime.now().astimezone()
            ttl_hours = float(raw.get("ttl_hours") or TTL_HOURS)
            if _now - saved < dt.timedelta(hours=ttl_hours):
                cached = dict(raw.get("data") or {})
                if cached:
                    _canon = _canonical_hash(cached)
                    _stored_canon = raw.get("canonical_payload_sha256")
                    _is_v2 = (raw.get("canonicalization_version") == "iia-etf-metrics/2"
                              and _stored_canon is not None)
                    if _is_v2 and _stored_canon != _canon:
                        raise ValueError("etf metrics canonical hash mismatch")
                    if cached.get("shares_raw_text") is None and cached.get("shares_raw_value") is not None:
                        cached["shares_raw_text"] = str(cached.get("shares_raw_value"))
                    if cached.get("nav_raw_value") is None and cached.get("nav") is not None:
                        cached["nav_raw_value"] = str(cached.get("nav"))
                    if _is_v2:
                        cached["cache_receipt"] = {
                            "saved_at": saved.isoformat(),
                            "ttl_hours": ttl_hours,
                            "canonical_payload_sha256": _canon,
                            "raw_response_sha256": raw.get("raw_response_sha256"),
                            "canonicalization_version": raw.get("canonicalization_version"),
                            "evidence_grade": (cached.get("evidence_grade")
                                               or ("normalized_snapshot" if raw.get("raw_response_sha256")
                                                   else "legacy_cache")),
                        }
                        _apply_freshness(cached, end_date, area=area, code=code, is_qdii=is_qdii)
                        if cached.get("data_fresh") is not False:
                            return cached
                    else:
                        # v445 及更早旧格式缓存：仅作为主源失败时的同 TTL 兜底证据，
                        # 不直接冒充已双源对账的新快照；继续尝试实时双源对账。
                        legacy_data = cached
    except Exception as _cache_exc:  # noqa: BLE001
        if os.environ.get("IIA_DEBUG_CACHE"):
            import sys as _sys
            print(f"DBG etf cache ignored: {type(_cache_exc).__name__}: {_cache_exc}", file=_sys.stderr)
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
            out["shares_raw_text"] = str(sh.get("raw_text") or sh.get("raw_value"))
    except Exception as e:  # noqa: BLE001
        out["source_warnings"].append(f"官方份额:{type(e).__name__}:{e}")
    # 2) 费用生效日台账（理杏仁按日历史）。页面快照只在实时/当前实盘兜底。
    try:
        rows = _post("/cn/fund/fees", {"stockCode": code,
                                       "startDate": start.isoformat(),
                                       "endDate": end_iso}) or []
        rows = _rows_asof(rows, end_iso)
        fee_hist = [{"date": str(r.get("date") or "")[:10],
                     "manage": r.get("m_f_r"), "custody": r.get("c_f_r")}
                    for r in sorted(rows, key=lambda r: str(r.get("date") or ""))
                    if str(r.get("date") or "")[:10]]
        out["fee_history"] = fee_hist
        latest = fee_hist[-1] if fee_hist else {}
        out["manage_fee"] = latest.get("manage")
        out["custody_fee"] = latest.get("custody")
        out["fee_date"] = str(latest.get("date") or "")
        out["fee_effective_date"] = out["fee_date"]
        out["fee_source"] = "lixinger-fees" if fee_hist else ""
        out["fee_snapshot_only"] = False
    except Exception as e:  # noqa: BLE001
        if (legacy_data.get("manage_fee") is not None
                and legacy_data.get("custody_fee") is not None):
            out["manage_fee"] = legacy_data.get("manage_fee")
            out["custody_fee"] = legacy_data.get("custody_fee")
            out["fee_date"] = str(legacy_data.get("fee_date") or "")
            out["fee_effective_date"] = out["fee_date"]
            out["fee_history"] = [{"date": out["fee_date"],
                                   "manage": out["manage_fee"],
                                   "custody": out["custody_fee"]}] if out["fee_date"] else []
            out["fee_source"] = "lixinger-fees:legacy_cache"
            out["fee_snapshot_only"] = False
            out["legacy_cache_fallback"] = True
            out["source_warnings"].append(f"ly fees:{type(e).__name__}:legacy_cache_fallback")
        else:
            out["source_warnings"].append(f"ly fees:{type(e).__name__}")
    # 3) 价格双源始终并发检查：理杏仁运营主源 + 腾讯历史日线兜底/对账。
    import source_rules as _sr
    ly_price: dict = {}
    ly_amount_avg: float | None = None
    ly_error = False
    ly_from_legacy = False
    try:
        rows = _post("/cn/fund/candlestick", {"stockCode": code,
                                              "startDate": (end_date - dt.timedelta(days=45)).isoformat(),
                                              "endDate": end_iso}) or []
        rows = _rows_asof(rows, end_iso)
        latest = max(rows, key=lambda r: str(r.get("date") or "")) if rows else {}
        _ly_amounts: list[float] = []
        for _r in rows:
            if not isinstance(_r, dict) or _r.get("amount") in (None, ""):
                continue
            try:
                _ly_amounts.append(float(_r.get("amount")))
            except (TypeError, ValueError):
                continue
        if _ly_amounts:
            # 固定区间：最近 20 个交易日（含实际价格日）的日均成交额。
            ly_amount_avg = round(sum(_ly_amounts[-20:]) / len(_ly_amounts[-20:]), 2)
        if latest:
            ly_price = {"date": str(latest.get("date") or "")[:10],
                        "close": latest.get("close"), "volume": latest.get("volume"),
                        "amount": latest.get("amount")}
    except Exception as e:  # noqa: BLE001
        if (legacy_data.get("trade_source") == "lixinger-candlestick"
                and legacy_data.get("trade_date") and legacy_data.get("close") is not None):
            ly_price = {"date": str(legacy_data.get("trade_date"))[:10],
                        "close": legacy_data.get("close"),
                        "volume": legacy_data.get("volume"),
                        "amount": legacy_data.get("amount")}
            ly_from_legacy = True
            out["legacy_cache_fallback"] = True
            out["legacy_fallback_fields"] = sorted(set(out.get("legacy_fallback_fields") or []) | {"price"})
            out["source_warnings"].append(f"ly bars:{type(e).__name__}:legacy_cache_fallback")
        else:
            ly_error = True
            out["source_warnings"].append(f"ly bars:{type(e).__name__}")
    tx_price: dict = {}
    tx_error = False
    try:
        tx_price = _tencent_daily(code, end_iso) or {}
    except Exception as e:  # noqa: BLE001
        tx_error = True
        out["source_warnings"].append(f"tencent day:{type(e).__name__}")
    if tx_price and not tx_price.get("date") and tx_price.get("trade_date"):
        tx_price = {**tx_price, "date": tx_price.get("trade_date")}
    eod_price: dict = {}
    eod_error = False
    try:
        eod_price = _exchange_eod_daily(code, end_iso) or {}
    except Exception as e:  # noqa: BLE001
        eod_error = True
        out["source_warnings"].append(f"exchange eod:{type(e).__name__}")
    if eod_price and not eod_price.get("date") and eod_price.get("trade_date"):
        eod_price = {**eod_price, "date": eod_price.get("trade_date")}
    ly_ok = bool(ly_price.get("date") and ly_price.get("close") is not None)
    tx_ok = bool(tx_price.get("date") and tx_price.get("close") is not None)
    eod_ok = bool(eod_price.get("date") and eod_price.get("close") is not None)
    out["price_observations"] = {
        "lixinger_price": {"date": ly_price.get("date"), "close": ly_price.get("close"),
                           "state": "ok" if ly_ok else ("error" if ly_error else "missing"),
                           "origin": "legacy_cache" if ly_from_legacy else "live"},
        "tencent_price": {"date": tx_price.get("date") if tx_ok else None,
                          "close": tx_price.get("close") if tx_ok else None,
                          "state": "ok" if tx_ok else ("error" if tx_error else "missing")},
        "exchange_eod": {"date": eod_price.get("date") if eod_ok else None,
                         "close": eod_price.get("close") if eod_ok else None,
                         "state": "ok" if eod_ok else ("error" if eod_error else "missing"),
                         "source": eod_price.get("trade_source"),
                         "source_url": eod_price.get("source_url")},
    }
    if eod_ok:
        # v457：交易所官方日行情是价格/成交量最高权威单源，可单独支撑入选/否决；
        # 同时仍与理杏仁/腾讯同日数据做严格量化对账，发现不一致即阻断。
        out["trade_date"] = eod_price["date"]
        out["close"] = eod_price["close"]
        out["volume"] = eod_price.get("volume")
        out["amount"] = eod_price.get("amount")
        out["trade_source"] = eod_price.get("trade_source") or "exchange-eod"
        out["price_authority_ok"] = True
        out["price_sources"] = ["exchange_eod"]
        out["price_source_url"] = eod_price.get("source_url")
        out["price_conflict"] = False
        out["volume_conflict"] = False
        matched_any = False
        different = False
        if ly_ok:
            out["price_sources"].append("lixinger_price")
            if ly_price["date"] == eod_price["date"]:
                matched_any = True
                if not _sr.price_match(eod_price["close"], ly_price["close"], tick="0.001"):
                    out["price_conflict"] = True
                lv, ev = ly_price.get("volume"), eod_price.get("volume")
                if lv is not None and ev is not None:
                    try:
                        vok = _sr.volume_match(ev, lv, unit_a="share", unit_b="share",
                                               tolerance_min_units=0)
                    except Exception:  # noqa: BLE001
                        vok = False
                    if not vok:
                        out["volume_conflict"] = True
            else:
                different = True
        if tx_ok:
            out["price_sources"].append("tencent_price")
            if tx_price["date"] == eod_price["date"]:
                matched_any = True
                if not _sr.price_match(eod_price["close"], tx_price["close"], tick="0.001"):
                    out["price_conflict"] = True
                ev, tv = eod_price.get("volume"), tx_price.get("volume")
                if ev is not None and tv is not None:
                    try:
                        # 腾讯 K 线成交量按“手”取整，换算成份额后按 1 手最小单位校准。
                        vok = _sr.volume_match(ev, tv, unit_a="share", unit_b="share",
                                               min_unit="lot", lot_size=100,
                                               tolerance_min_units=1)
                    except Exception:  # noqa: BLE001
                        vok = False
                    if not vok:
                        out["volume_conflict"] = True
            else:
                different = True
        out["volume_check_calibration"] = "tencent_lot_rounded_v1"
        if out["price_conflict"] or out["volume_conflict"]:
            out["price_check_status"] = "conflict"
        elif matched_any:
            out["price_check_status"] = "ok"
        elif different:
            out["price_check_status"] = "different_dates"
        else:
            out["price_check_status"] = "single_source_exchange_eod"
    elif ly_ok:
        out["trade_date"] = ly_price["date"]
        out["close"] = ly_price["close"]
        out["volume"] = ly_price.get("volume")
        out["amount"] = ly_price.get("amount")
        out["trade_source"] = "lixinger-candlestick"
        out["price_authority_ok"] = True
        out["price_sources"] = ["lixinger_price"]
        if tx_ok:
            out["price_sources"].append("tencent_price")
            if tx_price["date"] == ly_price["date"]:
                pok = _sr.price_match(ly_price["close"], tx_price["close"], tick="0.001")
                out["price_check_status"] = "ok" if pok else "conflict"
                out["price_conflict"] = not pok
                lv, tv = ly_price.get("volume"), tx_price.get("volume")
                if lv is not None and tv is not None:
                    try:
                        vok = _sr.volume_match(lv, tv, unit_a="share", unit_b="share",
                                               tolerance_min_units=0)
                    except Exception:  # noqa: BLE001
                        vok = False
                    out["volume_check_status"] = "ok" if vok else "conflict"
                    out["volume_conflict"] = not vok
                else:
                    out["volume_check_status"] = "missing"
            else:
                out["price_check_status"] = "different_dates"
                out["price_conflict"] = False
        else:
            out["price_check_status"] = "single_source"
            out["price_conflict"] = False
            if tx_error:
                out["price_source_error"] = "tencent_price:error"
    elif tx_ok:
        # 腾讯单独到达：可用于展示/兜底线索，但单源权限禁止支撑入选或否决。
        out["trade_date"] = tx_price["date"]
        out["close"] = tx_price["close"]
        out["volume"] = tx_price.get("volume")
        out["amount"] = tx_price.get("amount")
        out["trade_source"] = tx_price.get("trade_source") or "tencent-day"
        out["price_sources"] = ["tencent_price"]
        out["price_check_status"] = "single_source"
        out["price_authority_ok"] = False
        out["price_conflict"] = False
        if ly_error:
            out["price_source_error"] = "lixinger_price:error"
    else:
        out["price_check_status"] = "missing"
        out["price_conflict"] = False
    # 同规模择优第3项：同一固定区间（最近20个交易日）的日均成交额；
    # 缺值不填零，不参与比较（继续走代码兜底）。
    if ly_amount_avg is not None:
        out["amount_avg_20d"] = ly_amount_avg
        out["amount_window"] = "20_trading_days"
        out["amount_avg_source"] = "lixinger-candlestick"
    elif eod_ok and eod_price.get("amount_avg_20d") is not None:
        out["amount_avg_20d"] = eod_price.get("amount_avg_20d")
        out["amount_window"] = eod_price.get("amount_window") or "20_trading_days"
        out["amount_avg_source"] = eod_price.get("trade_source") or "exchange-eod"
    # 4) 最新官方单位净值双源始终检查：理杏仁 net-value + 东财 lsjz。
    ly_nav: dict = {}
    ly_nav_error = False
    ly_nav_from_legacy = False
    try:
        rows = _post("/cn/fund/net-value", {"stockCode": code,
                                              "startDate": (end_date - dt.timedelta(days=15)).isoformat(),
                                              "endDate": end_iso}) or []
        rows = _rows_asof(rows, end_iso)
        latest = max(rows, key=lambda r: str(r.get("date") or "")) if rows else {}
        if latest:
            ly_nav = {"date": str(latest.get("date") or "")[:10],
                      "value": latest.get("netValue")}
    except Exception as e:  # noqa: BLE001
        if (legacy_data.get("nav_source") == "lixinger-net-value"
                and legacy_data.get("nav_date") and legacy_data.get("nav") is not None):
            ly_nav = {"date": str(legacy_data.get("nav_date"))[:10],
                      "value": legacy_data.get("nav_raw_value") or legacy_data.get("nav")}
            ly_nav_from_legacy = True
            out["legacy_cache_fallback"] = True
            out["legacy_fallback_fields"] = sorted(set(out.get("legacy_fallback_fields") or []) | {"nav"})
            out["source_warnings"].append(f"ly nav:{type(e).__name__}:legacy_cache_fallback")
        else:
            ly_nav_error = True
            out["source_warnings"].append(f"ly nav:{type(e).__name__}")
    em_nav: dict = {}
    em_nav_error = False
    try:
        import urllib.parse
        q = urllib.parse.urlencode({"fundCode": code, "pageIndex": 1, "pageSize": 5,
                                    "startDate": (end_date - dt.timedelta(days=15)).isoformat(),
                                    "endDate": end_iso})
        req = urllib.request.Request("https://api.fund.eastmoney.com/f10/lsjz?" + q,
                                     headers={"User-Agent": "Mozilla/5.0",
                                              "Referer": "https://fundf10.eastmoney.com/"})
        _body = urllib.request.urlopen(req, timeout=15).read()
        _raw_add(_body)
        obj = json.loads(_body)
        rows = [r for r in ((obj.get("Data") or {}).get("LSJZList") or [])
                if isinstance(r, dict)
                and str(r.get("FSRQ") or "")[:10]
                and str(r.get("FSRQ") or "")[:10] <= end_iso]
        if rows:
            latest = max(rows, key=lambda r: str(r.get("FSRQ") or ""))
            em_nav = {"date": str(latest.get("FSRQ") or "")[:10],
                      "value": latest.get("DWJZ")}
    except Exception as e:  # noqa: BLE001
        em_nav_error = True
        out["source_warnings"].append(f"eastmoney nav:{type(e).__name__}")
    ly_nav_ok = bool(ly_nav.get("date") and ly_nav.get("value") not in (None, ""))
    em_nav_ok = bool(em_nav.get("date") and em_nav.get("value") not in (None, ""))
    out["nav_observations"] = {
        "lixinger_net_value": {"date": ly_nav.get("date"), "value": ly_nav.get("value"),
                               "state": "ok" if ly_nav_ok else ("error" if ly_nav_error else "missing"),
                               "origin": "legacy_cache" if ly_nav_from_legacy else "live"},
        "eastmoney_lsjz": {"date": em_nav.get("date"),
                           "value": em_nav.get("value") if em_nav_ok else None,
                           "state": "ok" if em_nav_ok else ("error" if em_nav_error else "missing")},
    }
    out["nav_conflict"] = False
    if ly_nav_ok and em_nav_ok:
        out["nav_sources"] = ["lixinger_net_value", "eastmoney_lsjz"]
        if ly_nav["date"] == em_nav["date"]:
            nm = _sr.nav_match(ly_nav["value"], em_nav["value"], precision=4)
            if nm:
                out["nav_date"] = ly_nav["date"]
                out["nav"] = ly_nav["value"]
                out["nav_raw_value"] = str(ly_nav["value"])
                out["nav_source"] = "lixinger-net-value"
                out["nav_source_status"] = "ok"
            else:
                out["nav_conflict"] = True
                out["nav_date"] = ly_nav["date"]
                out["nav"] = None
                out["nav_raw_value"] = None
                out["nav_source"] = "conflict"
                out["nav_source_status"] = "conflict"
                out["nav_source_error"] = ("lixinger_net_value != eastmoney_lsjz "
                                           "(精度4 quantize 后不等)")
        elif ly_nav["date"] > em_nav["date"]:
            out["nav_date"] = ly_nav["date"]; out["nav"] = ly_nav["value"]
            out["nav_raw_value"] = str(ly_nav["value"])
            out["nav_source"] = "lixinger-net-value"
            out["nav_source_status"] = "different_dates"
        else:
            out["nav_date"] = em_nav["date"]; out["nav"] = em_nav["value"]
            out["nav_raw_value"] = str(em_nav["value"])
            out["nav_source"] = "eastmoney-lsjz"
            out["nav_source_status"] = "different_dates"
    elif ly_nav_ok:
        out["nav_date"] = ly_nav["date"]; out["nav"] = ly_nav["value"]
        out["nav_raw_value"] = str(ly_nav["value"])
        out["nav_source"] = "lixinger-net-value"
        out["nav_source_status"] = "single_source"
        out["nav_sources"] = ["lixinger_net_value"]
        if em_nav_error:
            out["nav_source_error"] = "eastmoney_lsjz:error"
    elif em_nav_ok:
        out["nav_date"] = em_nav["date"]; out["nav"] = em_nav["value"]
        out["nav_raw_value"] = str(em_nav["value"])
        out["nav_source"] = "eastmoney-lsjz"
        out["nav_source_status"] = "single_source"
        out["nav_sources"] = ["eastmoney_lsjz"]
        if ly_nav_error:
            out["nav_source_error"] = "lixinger_net_value:error"
    else:
        out["nav_source_status"] = "missing"
        out["nav_sources"] = []
    # 4b) 基金管理人官网官方单位净值：官方来源优先，第三方仅作交叉核对。
    #     官方快照在仓内可复核；没有核实到管理人/托管人官方值时不冒充官方。
    try:
        import official_nav as _onav
        _off = _onav.fetch_official_nav(code, end_iso, live=True)
        _off_ok = bool(_off.get("ok") and _off.get("date") and _off.get("value") is not None)
        _off_err = _off.get("errors") or []
        out.setdefault("nav_observations", {})["manager_official"] = {
            "date": _off.get("date") if _off_ok else None,
            "value": _off.get("value") if _off_ok else None,
            "state": "ok" if _off_ok else ("error" if _off_err else "missing"),
            "origin": _off.get("access") or "none",
            "manager": _off.get("manager"),
            "source_url": _off.get("source_url"),
            "evidence_file": _off.get("evidence_file"),
            "evidence_sha256": _off.get("evidence_sha256"),
            "errors": list(_off_err),
        }
        out["nav_observations"]["custodian_official"] = _off.get("custodian") or {
            "state": "optional_not_required",
            "optional": True,
            "reason": "托管人官网为可选补充来源，不要求取得",
        }
        if _off_ok:
            _off_d = str(_off.get("date") or "")[:10]
            _off_v = str(_off.get("value"))
            _conflict = bool(out.get("nav_conflict"))
            for _third in (ly_nav, em_nav):
                if not (_third and _third.get("date") and _third.get("value") is not None):
                    continue
                if str(_third.get("date"))[:10] != _off_d:
                    continue
                try:
                    if not _sr.nav_match(_off_v, _third.get("value"), precision=4):
                        _conflict = True
                except Exception:  # noqa: BLE001
                    _conflict = True
            out["nav_conflict"] = _conflict
            out["nav_date"] = _off_d
            out["nav"] = _off_v
            out["nav_raw_value"] = _off_v
            out["nav_source"] = "manager-official"
            out["nav_source_status"] = "official" if not _conflict else "conflict"
            out["nav_sources"] = ["manager_official"]
            out["nav_official"] = True
            out["nav_official_manager"] = _off.get("manager")
            out["nav_official_access"] = _off.get("access")
            out["nav_official_evidence"] = _off.get("evidence_file")
            out["nav_official_evidence_sha256"] = _off.get("evidence_sha256")
            out["nav_cross_checks"] = [
                {"source": name, "date": rec.get("date"), "value": rec.get("value")}
                for name, rec in (("lixinger_net_value", ly_nav), ("eastmoney_lsjz", em_nav))
                if rec and rec.get("date") and rec.get("value") is not None
            ]
            if _conflict:
                out["nav_source_error"] = (
                    "manager_official 与同日第三方核对值量化后不相等；"
                    "官方值保留，冲突使本次不硬判")
        elif _off_err:
            out["nav_source_error"] = "manager_official:" + ";".join(str(x) for x in _off_err[:3])
    except Exception as e:  # noqa: BLE001
        out.setdefault("nav_observations", {})["manager_official"] = {
            "date": None, "value": None, "state": "error",
            "errors": [f"{type(e).__name__}: {e}"]}
        out["source_warnings"].append(f"official nav:{type(e).__name__}")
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
    _refresh_premium(out, end_iso)
    _apply_freshness(out, end_date, area=area, code=code, is_qdii=is_qdii)
    # T 日没有权威已完成收盘价时，逐 ETF 只回退到 T-1/T-2 的已抓取权威收盘快照；
    # 份额/官方净值仍按目标日口径，不用旧价格冒充 T，也不放宽价格权限。
    if out.get("data_fresh") is not True and (
            out.get("price_authority_ok") is False
            or out.get("price_fallback_label") != "T"):
        if _apply_cached_price_fallback(out, end_date=end_date, area=area, code=code):
            _refresh_premium(out, end_iso)
            _apply_freshness(out, end_date, area=area, code=code, is_qdii=is_qdii)
        else:
            try:
                import valuation_window as _vw
                _win = _vw.trading_window(area, expected_trade_date(area, end_date, code=code),
                                          code=code)
                _extra = (f"已检查 T-1/T-2 {[d.isoformat() for d in _win[1:]]}，"
                          "均无可用且哈希校验通过的权威收盘价快照")
            except _hk_official.HKCalendarUncovered:
                raise
            except Exception:  # noqa: BLE001
                _extra = "已检查 T-1/T-2，均无可用且哈希校验通过的权威收盘价快照"
            _fd = str(out.get("fresh_detail") or out.get("fresh_reason") or "").strip()
            if _extra not in _fd:
                out["fresh_detail"] = f"{_fd}；{_extra}" if _fd else _extra
    out["evidence_grade"] = ("snapshot_with_legacy_primary"
                             if out.get("legacy_cache_fallback") else "normalized_snapshot")
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        _now = dt.datetime.now().astimezone()
        _raw_hashes = _raw_take()
        _canon = _canonical_hash(out)
        _raw_hash = (hashlib.sha256(json.dumps(_raw_hashes, separators=(",", ":")).encode()).hexdigest()
                     if _raw_hashes else None)
        _payload = {
            "saved": _now.isoformat(), "saved_at": _now.isoformat(timespec="seconds"),
            "ttl_hours": TTL_HOURS, "canonicalization_version": "iia-etf-metrics/2",
            "canonical_payload_sha256": _canon,
            "raw_response_sha256": _raw_hash,
            "raw_response_hashes": _raw_hashes,
            "evidence_grade": (out.get("evidence_grade")
                               or ("normalized_snapshot" if _raw_hash else "legacy_cache")),
            "data": out,
        }
        p.write_text(json.dumps(_payload,
                                ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return out


_SIZE_PROBE_CACHE: dict[tuple[str, str | None], dict] = {}


def fetch_size(code: str, *, force: bool = False, as_of: str | None = None,
               area: str | None = None, is_qdii: bool = False) -> dict:
    """条件2规模预取：只取正式份额 + 官方单位净值，估算同口径规模。

    不取价格/成交量/费率，不做资格判定。返回的 ``size_probe`` 标明净值权威等级：
    ``manager_official``（管理人官网官方值）或 ``dual_third_party_match``（两独立
    第三方官方净值镜像同日量化一致）才可作“可核实规模”用于提前停止深查；单源第三方、
    冲突、缓存旧值都不构成规模上界（调用方按未知规模处理）。
    """
    as_of_iso = _asof_iso(as_of)
    cache_key = (str(code), as_of_iso)
    if not force and cache_key in _SIZE_PROBE_CACHE:
        return json.loads(json.dumps(_SIZE_PROBE_CACHE[cache_key], ensure_ascii=False))
    today = dt.date.today()
    try:
        end_date = min(today, dt.date.fromisoformat(as_of_iso)) if as_of_iso else today
    except ValueError:
        end_date = today
    end_iso = end_date.isoformat()
    out: dict = {"code": code, "as_of": as_of_iso, "source_warnings": [],
                 "size_probe": {"nav_authority": "missing", "conflict": False}}
    # 1) 交易所正式日度总份额（与完整 fetch 完全同一入口/同一日期语义）。
    try:
        try:
            shmap = _official_shares_map(end_iso, force=True) if force else _official_shares_map(end_iso)
        except TypeError:
            shmap = _official_shares_map(end_iso)
        sh = shmap.get(code)
        if not sh and code[:1] in "013":
            import etf_shares
            sh = etf_shares.get_shares(code, end_iso, official_rows=shmap) or None
        if sh:
            out["shares"] = float(sh["shares"])
            out["shares_date"] = str(sh["shares_date"])[:10]
            out["shares_source"] = str(sh.get("shares_source") or "")
            out["shares_raw_unit"] = "万份"
            out["shares_raw_value"] = sh.get("raw_value")
            out["shares_raw_text"] = str(sh.get("raw_text") or sh.get("raw_value"))
    except Exception as e:  # noqa: BLE001
        out["source_warnings"].append(f"官方份额:{type(e).__name__}:{e}")

    # 2) 官方单位净值：管理人官网优先；再取两第三方镜像交叉核对（仅作核对/兜底）。
    off_ok = False
    try:
        import official_nav as _onav
        off = _onav.fetch_official_nav(code, end_iso, live=True)
        off_ok = bool(off.get("ok") and off.get("date") and off.get("value") is not None)
        if off_ok:
            out["nav"] = str(off.get("value"))
            out["nav_date"] = str(off.get("date"))[:10]
            out["nav_raw_value"] = str(off.get("value"))
            out["nav_source"] = "manager-official"
            out["nav_official_access"] = off.get("access")
            out["nav_official_evidence"] = off.get("evidence_file")
    except Exception as e:  # noqa: BLE001
        out["source_warnings"].append(f"official nav:{type(e).__name__}")

    ly_nav: dict = {}
    em_nav: dict = {}
    try:
        rows = _post("/cn/fund/net-value", {"stockCode": code,
                                            "startDate": (end_date - dt.timedelta(days=15)).isoformat(),
                                            "endDate": end_iso}) or []
        rows = _rows_asof(rows, end_iso)
        latest = max(rows, key=lambda r: str(r.get("date") or "")) if rows else {}
        if latest:
            ly_nav = {"date": str(latest.get("date") or "")[:10], "value": latest.get("netValue")}
    except Exception:  # noqa: BLE001
        pass
    try:
        import urllib.parse
        q = urllib.parse.urlencode({"fundCode": code, "pageIndex": 1, "pageSize": 5,
                                    "startDate": (end_date - dt.timedelta(days=15)).isoformat(),
                                    "endDate": end_iso})
        req = urllib.request.Request("https://api.fund.eastmoney.com/f10/lsjz?" + q,
                                     headers={"User-Agent": "Mozilla/5.0",
                                              "Referer": "https://fundf10.eastmoney.com/"})
        body = urllib.request.urlopen(req, timeout=15).read()
        _raw_add(body)
        obj = json.loads(body)
        rows = [r for r in ((obj.get("Data") or {}).get("LSJZList") or [])
                if isinstance(r, dict) and str(r.get("FSRQ") or "")[:10]
                and str(r.get("FSRQ") or "")[:10] <= end_iso]
        if rows:
            latest = max(rows, key=lambda r: str(r.get("FSRQ") or ""))
            em_nav = {"date": str(latest.get("FSRQ") or "")[:10], "value": latest.get("DWJZ")}
    except Exception:  # noqa: BLE001
        pass

    import source_rules as _sr
    authority = "missing"
    conflict = False
    if off_ok:
        authority = "manager_official"
        for third in (ly_nav, em_nav):
            if (third and third.get("date") and third.get("value") is not None
                    and str(third["date"])[:10] == str(out.get("nav_date") or "")[:10]):
                try:
                    if not _sr.nav_match(out["nav_raw_value"], third["value"], precision=4):
                        conflict = True
                except Exception:  # noqa: BLE001
                    conflict = True
    else:
        ly_ok = bool(ly_nav.get("date") and ly_nav.get("value") not in (None, ""))
        em_ok = bool(em_nav.get("date") and em_nav.get("value") not in (None, ""))
        if ly_ok and em_ok:
            if ly_nav["date"] == em_nav["date"]:
                try:
                    same = _sr.nav_match(ly_nav["value"], em_nav["value"], precision=4)
                except Exception:  # noqa: BLE001
                    same = False
                if same:
                    out["nav"] = str(ly_nav["value"])
                    out["nav_date"] = ly_nav["date"]
                    out["nav_raw_value"] = str(ly_nav["value"])
                    out["nav_source"] = "verified-dual-third-party"
                    authority = "dual_third_party_match"
                else:
                    conflict = True
            else:
                newest = ly_nav if ly_nav["date"] > em_nav["date"] else em_nav
                out["nav"] = str(newest["value"])
                out["nav_date"] = newest["date"]
                out["nav_raw_value"] = str(newest["value"])
                out["nav_source"] = "single-third-party-different-dates"
                authority = "single_third_party"
        elif ly_ok:
            out["nav"] = str(ly_nav["value"]); out["nav_date"] = ly_nav["date"]
            out["nav_raw_value"] = str(ly_nav["value"]); out["nav_source"] = "single-third-party"
            authority = "single_third_party"
        elif em_ok:
            out["nav"] = str(em_nav["value"]); out["nav_date"] = em_nav["date"]
            out["nav_raw_value"] = str(em_nav["value"]); out["nav_source"] = "single-third-party"
            authority = "single_third_party"
    out["size_probe"] = {"nav_authority": authority, "conflict": conflict,
                         "nav_date": out.get("nav_date"), "shares_date": out.get("shares_date"),
                         "shares_source": out.get("shares_source")}
    # 3) 同口径规模：正式份额（万份×10000）× 官方单位净值（元/份）。
    try:
        from decimal import Decimal
        raw_sh = out.get("shares_raw_value")
        raw_nav = out.get("nav_raw_value")
        if raw_sh is not None and raw_nav is not None and not conflict:
            sy = Decimal(str(raw_sh)) * Decimal("10000") * Decimal(str(raw_nav))
            if sy.is_finite() and sy > 0:
                out["size_yuan"] = str(sy)
                out["size_exact_yi"] = str(sy / Decimal("100000000"))
                out["size_yi"] = round(float(sy / Decimal("100000000")), 6)
                out["size_source"] = ("交易所正式日度份额×管理人官网官方单位净值（估算）"
                                      if authority == "manager_official"
                                      else "交易所正式日度份额×双源一致官方净值镜像（估算）")
    except Exception:  # noqa: BLE001
        pass
    _SIZE_PROBE_CACHE[cache_key] = json.loads(json.dumps(out, ensure_ascii=False))
    return out


def tier(r: dict) -> str:
    """内部分层：数据日期不符/缺失→未核实；只有完整官方净值（可滞后并标记）才 L4。"""
    if r.get("data_fresh") is False or str(r.get("fresh_reason") or "").strip():
        return "L4-unverified" if r.get("trade_date") else "L0"
    if not r.get("trade_date"):
        if r.get("size_yi") is not None and r.get("fee_complete"):
            return "L4-unverified"
        return "L0"
    if r.get("volume") == 0:
        return "L1"
    if r.get("volume") is None:
        # v3.0：成交量 None 是缺失（资料不全），只有 0 且有行情才是停牌候选。
        return "L4-unverified"
    p = r.get("premium_pct")
    if p is not None and abs(p) > 5:
        return "L2"
    if r.get("size_yi") is None and r.get("size_exact_yi") is None:
        return "L0"
    try:
        from decimal import Decimal
        import calc_oracle as _co
        _raw = r.get("shares_raw_text")
        if _raw is None and r.get("shares_raw_value") is not None:
            _raw = str(r.get("shares_raw_value"))
        _nav = r.get("nav_raw_value")
        if _nav is None and r.get("nav") is not None:
            _nav = str(r.get("nav"))
        _sy = _co.etf_size_yuan(_raw, _nav) if _raw is not None and _nav is not None else None
        if _sy is not None:
            size_ok = _co.etf_size_passes_min(_sy)
        elif r.get("size_yuan") is not None:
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
