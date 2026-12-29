# -*- coding: utf-8 -*-
"""v483：港股历史官方开市日历（生产读取）。

数据文件 ``market_calendar_hk.json`` 由官方历史开市日历证据包
``official_evidence/calendar_history`` 的 ``official_open_days`` 生成，覆盖
2001-01-01 至 2019-12-31 的逐日开市/休市。它只承担港股 2020 年前的生产
开市判断（2020 年起仍使用仓内 exchange_calendars 快照）；1997–2000 不在
覆盖内，保持生产不可比并仍由原路径处理。

与 ``official_calendar.py``（A 股 2026–2027 官方日历）相同，本模块只做
装载、校验和查询，不抓取、不写盘。任何缺口/重复/不连续都会返回
``None``，由调用方回退，绝不把缺失日当作休市。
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
DEFAULT_PATH = BASE / "market_calendar_hk.json"
SCHEMA = "iia-official-hk-calendar/1"
_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_CAL_CACHE: dict[tuple[str, int, int], source_rules.OfficialCalendar | None] = {}


def calendar_path() -> pathlib.Path:
    env = os.environ.get("IIA_HK_OFFICIAL_CALENDAR", "").strip()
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
        if not isinstance(obj, dict) or obj.get("schema") != SCHEMA:
            obj = {}
    except Exception:  # noqa: BLE001
        obj = {}
    _CACHE[key] = obj
    return obj


def load() -> source_rules.OfficialCalendar | None:
    """返回逐日连续完整的港股历史官方日历；文件缺失/损坏返回 None。"""
    path = calendar_path()
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_mtime_ns, st.st_size)
    if key in _CAL_CACHE:
        return _CAL_CACHE[key]
    obj = _load_file(path)
    cal: source_rules.OfficialCalendar | None = None
    try:
        sessions = obj.get("sessions")
        if not isinstance(sessions, list) or not sessions:
            raise ValueError("missing sessions")
        opens: list[dt.date] = []
        start = dt.date.fromisoformat(str(obj.get("coverage_start"))[:10])
        end = dt.date.fromisoformat(str(obj.get("coverage_end"))[:10])
        if start > end:
            raise ValueError("bad coverage")
        expected = (end - start).days + 1
        prev: dt.date | None = None
        seen: set[dt.date] = set()
        for s in sessions:
            if not isinstance(s, dict):
                raise ValueError("bad session")
            d = dt.date.fromisoformat(str(s.get("date"))[:10])
            if d < start or d > end or d in seen:
                raise ValueError("session outside coverage or duplicate")
            if prev is not None and (d - prev).days != 1:
                raise ValueError("sessions not contiguous")
            seen.add(d)
            prev = d
            if s.get("is_open") is True:
                if d.weekday() >= 5:
                    raise ValueError("weekend open date")
                opens.append(d)
        if len(seen) != expected or prev != end:
            raise ValueError("incomplete coverage")
        cal = source_rules.OfficialCalendar(
            open_dates=frozenset(opens), coverage_start=start, coverage_end=end,
            market="hk", source=str(obj.get("source") or "hk_official_history"),
        )
    except Exception:  # noqa: BLE001
        cal = None
    _CAL_CACHE[key] = cal
    return cal


def coverage() -> tuple[dt.date, dt.date] | None:
    cal = load()
    return (cal.coverage_start, cal.coverage_end) if cal else None


def is_open(day: dt.date) -> bool | None:
    cal = load()
    if cal is None:
        return None
    st = source_rules.calendar_status(day, cal)
    if st == source_rules.CALENDAR_UNVERIFIED:
        return None
    return st == source_rules.CALENDAR_OPEN


def status(day: dt.date) -> str:
    cal = load()
    if cal is None:
        return source_rules.CALENDAR_UNVERIFIED
    return source_rules.calendar_status(day, cal)


def previous_open(day: dt.date) -> dt.date | None:
    cal = load()
    if cal is None or day < cal.coverage_start or day > cal.coverage_end:
        return None
    earlier = [x for x in cal.open_dates if x < day]
    return max(earlier) if earlier else None


def sha256() -> str:
    path = calendar_path()
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def provenance() -> dict[str, Any]:
    obj = _load_file(calendar_path())
    cal = load()
    return {
        "source": obj.get("source"),
        "source_evidence": obj.get("source_evidence"),
        "source_urls": obj.get("source_urls") or [],
        "coverage_start": obj.get("coverage_start"),
        "coverage_end": obj.get("coverage_end"),
        "official_verified_years": obj.get("official_verified_years") or [],
        "evidence_partial_years": obj.get("evidence_partial_years") or [],
        "evidence_manifest_canonical_sha256": obj.get("evidence_manifest_canonical_sha256"),
        "file_sha256": sha256(),
        "complete_open_dates": cal is not None,
        "validation": "sessions_contiguous_unique_daily_full_coverage" if cal is not None
        else "invalid_calendar",
    }
