# -*- coding: utf-8 -*-
"""v450 P1b：交易所完整年度交易日历装载（is_open/session_type/来源URL/hash）。

与 `source_rules.OfficialCalendar` 对接：只认覆盖期内完整开市日集合，覆盖外
返回 `calendar_unverified`。当前已核验数据集为沪深交易所 2026-2027（官方休市
通知 + 国务院节假日安排，逐日生成全部开市日）。港股/美股未提供官方年度文件
时保持不可用，不拿第三方节假日表冒充官方日历。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
from typing import Any

import source_rules

BASE = pathlib.Path(__file__).resolve().parent
DEFAULT_PATH = BASE / "market_calendar.json"
_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_CAL_CACHE: dict[tuple[str, str, int, int], source_rules.OfficialCalendar | None] = {}
_MISSING = object()


def calendar_path() -> pathlib.Path:
    env = os.environ.get("IIA_OFFICIAL_CALENDAR", "").strip()
    return pathlib.Path(env).expanduser().resolve() if env else DEFAULT_PATH


def _load_file(path: pathlib.Path) -> dict[str, Any]:
    try:
        st = path.stat()
    except OSError:
        return {}
    key = (str(path), st.st_mtime_ns, st.st_size)
    if key in _CACHE:
        return _CACHE[key]
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(obj, dict) or obj.get("schema") != "iia-official-calendar/1":
            obj = {}
    except Exception:  # noqa: BLE001
        obj = {}
    _CACHE[key] = obj
    return obj


def _load_impl(area: str, path: pathlib.Path) -> source_rules.OfficialCalendar | None:
    obj = _load_file(path)
    spec = ((obj.get("markets") or {}).get(area) if obj else None)
    if not isinstance(spec, dict):
        return None
    try:
        sessions = spec.get("sessions") or []
        opens = [dt.date.fromisoformat(str(s.get("date"))[:10])
                 for s in sessions if isinstance(s, dict) and s.get("is_open") is True]
        start = dt.date.fromisoformat(str(spec.get("coverage_start"))[:10])
        end = dt.date.fromisoformat(str(spec.get("coverage_end"))[:10])
        # v461：必须逐日覆盖且无重复/缺口；坏文件不能被当“缺一天=休市”。
        if start > end or not isinstance(sessions, list) or not sessions:
            return None
        expected_days = (end - start).days + 1
        seen: set[dt.date] = set()
        prev: dt.date | None = None
        for s in sessions:
            if not isinstance(s, dict):
                return None
            d = dt.date.fromisoformat(str(s.get("date"))[:10])
            if d < start or d > end or d in seen:
                return None
            if prev is not None and (d - prev).days != 1:
                return None
            seen.add(d)
            prev = d
            if s.get("is_open") is True and str(s.get("session_type") or "") not in ("full", "half", "half_day"):
                # 允许官方文件写 full/half；其它 open session_type 仍可作为开市证据但不强拒。
                pass
        if len(seen) != expected_days or prev != end:
            return None
        return source_rules.OfficialCalendar(
            open_dates=frozenset(opens), coverage_start=start, coverage_end=end,
            market=area, source=str(spec.get("source") or "official"))
    except Exception:  # noqa: BLE001
        return None


def load(area: str = "cn") -> source_rules.OfficialCalendar | None:
    """返回覆盖完整的官方日历对象；未提供/损坏返回 None。

    v486 performance: the parsed calendar is immutable and market_open_state()
    is called repeatedly over thousands of historical dates during oracle
    verification.  Cache the parsed object keyed by the resolved calendar file
    identity (path + nanosecond mtime + size) so year switches or monkeypatched
    calendar files still reload immediately.
    """
    path = calendar_path()
    try:
        st = path.stat()
        key: tuple[str, str, int, int] | None = (
            area, str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        key = None
    if key is not None:
        cached = _CAL_CACHE.get(key, _MISSING)
        if cached is not _MISSING:
            return cached  # type: ignore[return-value]
    result = _load_impl(area, path)
    if key is not None:
        _CAL_CACHE[key] = result
    return result


def coverage(area: str) -> tuple[dt.date, dt.date] | None:
    cal = load(area)
    return (cal.coverage_start, cal.coverage_end) if cal else None


def is_open(area: str, d: dt.date) -> bool | None:
    cal = load(area)
    if cal is None:
        return None
    st = source_rules.calendar_status(d, cal)
    if st == source_rules.CALENDAR_UNVERIFIED:
        return None
    return st == source_rules.CALENDAR_OPEN


def status(area: str, d: dt.date) -> str:
    cal = load(area)
    if cal is None:
        return source_rules.CALENDAR_UNVERIFIED
    return source_rules.calendar_status(d, cal)


def freshness(area: str, kind: str, data_date: Any, expected_date: Any, *,
              qdii: bool = False) -> str:
    cal = load(area)
    if cal is None:
        return source_rules.CALENDAR_UNVERIFIED
    return source_rules.freshness_status(kind, data_date, expected_date, cal, qdii=qdii)


def previous_open(area: str, d: dt.date) -> dt.date | None:
    cal = load(area)
    if cal is None or d < cal.coverage_start or d > cal.coverage_end:
        return None
    earlier = [x for x in cal.open_dates if x < d]
    return max(earlier) if earlier else None


def sha256() -> str:
    path = calendar_path()
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def provenance(area: str) -> dict[str, Any]:
    obj = _load_file(calendar_path())
    spec = ((obj.get("markets") or {}).get(area) if obj else {}) or {}
    _cal = load(area)
    return {"source": spec.get("source"), "source_urls": spec.get("source_urls") or [],
            "official_verified_years": spec.get("official_verified_years") or [],
            "coverage_start": spec.get("coverage_start"), "coverage_end": spec.get("coverage_end"),
            "file_sha256": sha256(), "complete_open_dates": _cal is not None,
            "validation": "sessions_contiguous_unique_daily_full_coverage" if _cal is not None else "invalid_calendar"}
