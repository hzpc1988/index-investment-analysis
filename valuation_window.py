# -*- coding: utf-8 -*-
"""估值取数日期窗口：最新交易日 T 起，至多回退 2 个市场交易日。

规则（用户口径）：
  - T 为对应市场按官方/该市场交易日历、不晚于当前当地日期的最新交易日；
    盘中可为当天，不要求已收盘。T 是日历事实，不代表 T 日数据已经齐全；
    历史指定日期时对外叫“指定历史交易日”；
  - 按该市场交易日历取 T-1、T-2（不是自然日）；
  - 每只指数、每个指标（PE/PB/PS）在 [T, T-1, T-2] 内找最近一个有有效数值的
    交易日；T 有就用 T，否则 T-1，再否则 T-2；
  - T-2 仍无有效值 → 停止，不向 T-3 继续回退，标记
    “T/T-1/T-2均无有效数据”，该指标无有效值（资料不全）；
  - 取到的值必须归到实际日期；对外明细只写“最新数据日期 YYYY-MM-DD（T-1/T-2）”
    （即该字段实际采用值所属日，不晚于该市场最新交易日），不写“回退”，不冒充 T 日。
    不得把旧值冒充 T 日，也不得把盘中未完成/实时估值当作日终成品。

本模块只做日期/取值判定，不写盘、不取数。A 股/美股沿用既有的
official_calendar / exchange_calendars 快照和工作日兜底；港股 1990–2027
只使用 hk_official_calendar 的官方历史日历。港股在覆盖外直接返回未知/
空窗口，绝不回退到第三方库或 HSI 观测日。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import math
import pathlib
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

METRICS: tuple[str, ...] = ("PE", "PB", "PS")
METRIC_FIELDS: dict[str, str] = {"PE": "pe", "PB": "pb", "PS": "ps"}
WINDOW_SIZE = 3
MAX_FALLBACK = 2
EMPTY_REASON = "T/T-1/T-2均无有效数据"
FALLBACK_LABELS: tuple[str, ...] = ("T", "T-1", "T-2")

_EXCHANGE_CAL_CACHE: dict[str, tuple[dt.date, dt.date, frozenset[dt.date], str] | None] = {}
_BENCHMARK_OPEN: dict[str, dict[str, Any]] = {}


def register_benchmark_open(observed: Mapping[str, Any]) -> None:
    """Register market-benchmark observed dates as open-day evidence for historical
    A-share fallback only; the HK HSI registration path is disabled in v486.
    observed: {area: {"code": str, "name": str, "dates": iterable[date|str]}}
    """
    for area, item in (observed or {}).items():
        if str(area) == "hk":
            _BENCHMARK_OPEN.pop("hk", None)
            continue
        if not isinstance(item, Mapping):
            continue
        dates = {_as_date(x) for x in (item.get("dates") or [])}
        dates.discard(None)
        if dates:
            _BENCHMARK_OPEN[str(area)] = {
                "code": str(item.get("code") or ""),
                "name": str(item.get("name") or ""),
                "dates": frozenset(dates),
                "start": min(dates), "end": max(dates),
            }


def _exchange_calendar(area: str) -> tuple[dt.date, dt.date, frozenset[dt.date], str] | None:
    """Historical exchange calendar from the repo's exchange_calendars snapshot.

    This is a declarative exchange calendar (holidays, not inferred from index
    observations) and is NOT claimed to be an official exchange notice. CN
    official_calendar (2026-2027) takes precedence where it covers the date.
    """
    if area in _EXCHANGE_CAL_CACHE:
        return _EXCHANGE_CAL_CACHE[area]
    res = None
    try:
        p = pathlib.Path(__file__).resolve().parent / "market_holidays.json"
        obj = json.loads(p.read_text(encoding="utf-8"))
        spec = (obj.get("markets") or {}).get(area) or {}
        hol = spec.get("holidays") or {}
        years = sorted(int(y) for y in hol if str(y).isdigit())
        if years and spec.get("through"):
            hols = frozenset(dt.date.fromisoformat(str(x)[:10])
                             for vals in hol.values() for x in (vals or []))
            res = (dt.date(min(years), 1, 1), dt.date.fromisoformat(str(spec["through"])[:10]),
                   hols, str(obj.get("source") or "exchange_calendars"))
    except Exception:  # noqa: BLE001
        res = None
    _EXCHANGE_CAL_CACHE[area] = res
    return res


def market_open_state(area: str, day: Any) -> tuple[bool | None, str]:
    """Deterministic A/H market-open gate for default chart/stats-day.

    A-share keeps the existing official_calendar → exchange_calendars →
    benchmark chain. Hong Kong uses only the official historical calendar for
    1990-2027; its uncovered dates return None (unknown) and never fall back to
    exchange_calendars or HSI benchmark observations.
    """
    d = _as_date(day)
    if d is None:
        return None, "invalid"
    if area == "hk":
        try:
            import hk_official_calendar as _hkcal
            hk_cal = _hkcal.load()
            if hk_cal is not None and hk_cal.coverage_start <= d <= hk_cal.coverage_end:
                return (d in hk_cal.open_dates, "hk_official_history")
        except Exception:  # noqa: BLE001
            pass
        return (None, "uncovered")
    try:
        import official_calendar as _ocal
        cal = _ocal.load(area)
    except Exception:  # noqa: BLE001
        cal = None
    if cal is not None and cal.coverage_start <= d <= cal.coverage_end:
        return (d in cal.open_dates, "official_calendar")
    ext = _exchange_calendar(area)
    if ext and ext[0] <= d <= ext[1]:
        return (d.weekday() < 5 and d not in ext[2], "exchange_calendars:" + ext[3])
    bm = _BENCHMARK_OPEN.get(area)
    if bm is not None:
        return (d in bm["dates"],
                f"benchmark_observation:{area}={bm['code']} {bm['name']}")
    return (None, "uncovered")


def market_open(area: str, day: Any) -> bool | None:
    return market_open_state(area, day)[0]


def market_open_coverage() -> dict[str, Any]:
    """Coverage actually used by the gate, for manifests/audit (not report text)."""
    try:
        import official_calendar as _ocal
    except Exception:  # noqa: BLE001
        _ocal = None
    out: dict[str, Any] = {}
    for area in ("cn", "hk"):
        item: dict[str, Any] = {}
        if area == "hk":
            # v486: production HK coverage is official-history only.
            try:
                import hk_official_calendar as _hkcal
                hkc = _hkcal.load()
                if hkc is not None:
                    prov = _hkcal.provenance()
                    item["official_history_calendar"] = {
                        "coverage": [str(hkc.coverage_start), str(hkc.coverage_end)],
                        "source": hkc.source,
                        "source_evidence": prov.get("source_evidence"),
                        "file_sha256": prov.get("file_sha256"),
                        "official_verified_years": prov.get("official_verified_years") or [],
                        "evidence_partial_years": prov.get("evidence_partial_years") or [],
                        "daily_open_days_verified_years": prov.get(
                            "daily_open_days_verified_years"
                        ) or [],
                        "meaning": ("official historical HK open-day calendar used by production "
                                    "for 1990-2027; no exchange_calendars or HSI fallback"),
                    }
            except Exception:  # noqa: BLE001
                pass
            out[area] = item
            continue
        ext = _exchange_calendar(area)
        item.update({"exchange_calendar": list(map(str, ext[:2])) if ext else None,
                     "exchange_source": ext[3] if ext else None})
        try:
            cal = _ocal.load(area) if _ocal is not None else None
            if cal is not None:
                item["official_coverage"] = [str(cal.coverage_start), str(cal.coverage_end)]
        except Exception:  # noqa: BLE001
            pass
        bm = _BENCHMARK_OPEN.get(area)
        if bm is not None:
            item["benchmark_evidence"] = {
                "code": bm["code"], "name": bm["name"],
                "observed_start": str(bm["start"]), "observed_end": str(bm["end"]),
                "observed_days": len(bm["dates"]),
                "meaning": "actual benchmark index daily observation date; not official calendar",
            }
        out[area] = item
    return out


def _as_date(value: Any) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value or "")[:10])
    except (TypeError, ValueError):
        return None


def _previous_from_dates(dates: Iterable[Any] | None, current: dt.date) -> dt.date | None:
    vals: list[dt.date] = []
    for raw in dates or []:
        d = _as_date(raw)
        if d is not None and d < current:
            vals.append(d)
    return max(vals) if vals else None


def _official_previous(area: str, current: dt.date) -> dt.date | None:
    if area == "hk":
        try:
            import hk_official_calendar as _hkcal
            prev = _hkcal.previous_open(current)
        except Exception:  # noqa: BLE001
            prev = None
        d = _as_date(prev) if prev is not None else None
        return d if d is not None and d < current else None
    try:
        import official_calendar
        prev = official_calendar.previous_open(area, current)
    except Exception:  # noqa: BLE001
        return None
    d = _as_date(prev) if prev is not None else None
    return d if d is not None and d < current else None


def _market_calendar_previous(area: str, current: dt.date,
                              code: str | None) -> dt.date | None:
    if area == "hk":
        return None
    try:
        import etf_data
        dates = etf_data.market_trading_dates(area, end=current, code=code)
    except Exception:  # noqa: BLE001
        return None
    return _previous_from_dates(dates, current)


def _fallback_previous(area: str, current: dt.date) -> dt.date | None:
    """最终兜底：跳过周末与已知休市（不把自然日当交易日）。"""
    if area == "hk":
        return None
    try:
        import etf_data
        d = _as_date(etf_data._previous_known_trading_day(area, current, []))
        if d is not None and d < current:
            return d
    except Exception:  # noqa: BLE001
        pass
    d = current - dt.timedelta(days=1)
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


def trading_window(area: str, target: dt.date | str, *, code: str | None = None,
                   dates: Sequence[Any] | None = None) -> list[dt.date]:
    """返回 [T, T-1, T-2]（该市场交易日，不是自然日），绝不扩展到 T-3。

    dates 可用于测试/离线显式注入交易日历；未提供时依次尝试
    A 股/美股：official_calendar.previous_open → etf_data.market_trading_dates
    → 工作日兜底；港股：只用 1990–2027 官方历史日历，覆盖外/非开市日返回空窗口。
    若显式 dates 不足，返回实际能取到的较短列表，不猜日期。
    """
    t = _as_date(target)
    if t is None:
        raise ValueError(f"非法最新交易日：{target!r}")
    if area == "hk":
        # v486: a HK trading window exists only inside the official coverage and
        # only when T itself is an official open day.  Explicit dates cannot
        # bypass the official calendar.
        try:
            import hk_official_calendar as _hkcal
            _hkc = _hkcal.load()
            if _hkc is None:
                raise _hkcal.HKCalendarUncovered("HK official calendar unavailable")
            if t < _hkc.coverage_start or t > _hkc.coverage_end:
                raise _hkcal.HKCalendarUncovered(
                    "HK official historical calendar covers "
                    f"{_hkc.coverage_start}..{_hkc.coverage_end}; refusing {t}"
                )
            if _hkcal.is_open(t) is not True:
                raise _hkcal.HKCalendarUncovered(
                    f"HK target {t} is not an official open day"
                )
        except ImportError as exc:
            raise ValueError("HK official calendar unavailable") from exc
    out = [t]
    explicit = list(dates) if dates is not None else None
    for _ in range(MAX_FALLBACK):
        cur = out[-1]
        if area == "hk":
            prev = _official_previous(area, cur)
        elif explicit is not None:
            prev = _previous_from_dates(explicit, cur)
        else:
            prev = _official_previous(area, cur)
            if prev is None:
                if area == "hk":
                    # No HSI / weekend fallback for HK, including at the 1990 and
                    # 2027 coverage boundaries.
                    break
                prev = _market_calendar_previous(area, cur, code)
            if prev is None:
                prev = _fallback_previous(area, cur)
        if prev is None or prev >= cur:
            break
        out.append(prev)
    return out


def window_offset(value: Any, window: Sequence[dt.date]) -> int | None:
    """value 在 [T,T-1,T-2] 中的偏移（0/1/2）；不在窗口返回 None。"""
    d = _as_date(value)
    if d is None:
        return None
    for i, x in enumerate(window):
        if d == _as_date(x):
            return i
    return None


def actual_date_label(value: Any, window: Sequence[Any]) -> str:
    """最新数据日期在 [T,T-1,T-2] 窗口内的标记：T / T-1 / T-2；窗外返回空。"""
    off = window_offset(value, window)
    if off is None:
        return ""
    if off < len(FALLBACK_LABELS):
        return FALLBACK_LABELS[off]
    return f"T-{off}"


def date_mode(explicit: bool | None = None) -> str:
    """本次对外日期口径：``latest``=最新交易日，``historical``=指定历史交易日。

    atlas 显式 ``--data-end`` 时写 ``IIA_DATE_MODE=historical``；直接入口只设置了
    ``IIA_DATA_END`` 且不是自动探测时同样视为历史快照。缺省为最新交易日模式。
    """
    env = str(os.environ.get("IIA_DATE_MODE") or "").strip().lower()
    if env in ("latest", "historical"):
        return env
    if explicit:
        return "historical"
    _per_area = any(os.environ.get(f"IIA_DATA_END_{a}") for a in ("CN", "HK", "US"))
    if ((os.environ.get("IIA_DATA_END") or _per_area)
            and os.environ.get("IIA_TARGETS_FROM_AUTO") != "1"):
        return "historical"
    return "latest"


def area_date_fact(area_label: str, count: Any, trading_day: Any,
                   window: Sequence[Any] | None = None, *,
                   unconfirmed: bool = False, mode: str = "latest") -> str:
    """报告头事实句：A股（520）最新交易日 2026-12-25；
    历史模式：A股（520）指定历史交易日 2026-12-24。

    页头只写最新交易日（或指定历史交易日）；具体指数/指标/字段实际采用值所属日
    是“最新数据日期”，只在明细标，不放在页头冒充交易日。仅日历未确认时在
    交易日旁追加短标记“交易日未核实”。"""
    day_s = str(trading_day or "—")
    label = "指定历史交易日" if mode == "historical" else "最新交易日"
    fact = f"{area_label}（{count}）{label} {day_s}"
    return fact + ("，交易日未核实" if unconfirmed else "")


def valid_number(value: Any) -> bool:
    """有效数值：非 None、非 bool、可转 float 且有限（负值也是有效估值）。"""
    if value is None or isinstance(value, bool):
        return False
    try:
        x = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(x)


def latest_valid_in_window(dates: Sequence[Any], values: Sequence[Any],
                           window: Sequence[dt.date]
                           ) -> tuple[dt.date | None, int | None, int | None]:
    """在窗口内按 T→T-1→T-2 找最近一个有有效数值的日期。

    返回 (实际日期, 在该序列中的下标, 窗口偏移)；窗口内无有效值返回
    (None, None, None)，不再向 T-3 找。
    """
    pos: dict[dt.date, int] = {}
    for i, raw in enumerate(dates or []):
        d = _as_date(raw)
        if d is not None and d not in pos:
            pos[d] = i
    vals = values or []
    for offset, day in enumerate(window):
        idx = pos.get(day)
        if idx is None or idx >= len(vals):
            continue
        if not valid_number(vals[idx]):
            continue
        return day, idx, offset
    return None, None, None


def pick_metrics(daily: Sequence[Any], window: Sequence[dt.date]
                 ) -> dict[str, dict[str, Any]]:
    """按指标独立在窗口内取最近有效值，返回每指标日期/值/下标/回退标记。"""
    date_index: dict[dt.date, int] = {}
    for i, p in enumerate(daily):
        d = _as_date(getattr(p, "date", None))
        if d is not None and d not in date_index:
            date_index[d] = i
    out: dict[str, dict[str, Any]] = {}
    for metric in METRICS:
        field = METRIC_FIELDS[metric]
        rec: dict[str, Any] = {
            "metric": metric, "date": None, "value": None, "index": None,
            "offset": None, "fallback": False, "label": "无有效数据",
            "reason": EMPTY_REASON,
        }
        for offset, day in enumerate(window):
            idx = date_index.get(day)
            if idx is None:
                continue
            value = getattr(daily[idx], field, None)
            if not valid_number(value):
                continue
            label = (FALLBACK_LABELS[offset] if offset < len(FALLBACK_LABELS)
                     else f"T-{offset}")
            rec = {
                "metric": metric, "date": day.isoformat(),
                "value": float(value), "index": idx, "offset": offset,
                "fallback": offset != 0, "label": label,
                "reason": "" if offset == 0 else label,
            }
            break
        out[metric] = rec
    return out


def fallback_summary(picks: Mapping[str, Mapping[str, Any]], target: Any,
                     *, mode: str = "latest") -> str:
    """生成报告可读的最新数据日期说明；只有非 T 取值或缺失指标才出现文字。"""
    parts: list[str] = []
    for metric in METRICS:
        rec = picks.get(metric) or {}
        if rec.get("date") is None:
            parts.append(f"{metric} {EMPTY_REASON}（资料不全）")
        elif rec.get("fallback"):
            parts.append(f"{metric} {rec.get('date')}（{rec.get('label')}）")
    if not parts:
        return ""
    t = _as_date(target)
    word = "指定历史交易日" if mode == "historical" else "最新交易日"
    return f"估值最新数据日期（{word} T={t.isoformat() if t else target}）：" + "；".join(parts)


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def valid_fallback_row(row: Any, window: Sequence[dt.date]) -> bool:
    """行级检查：data_end 在 T-2 窗口内且带有合法、一致的每指标日期元数据。

    只对 data_end < T 的行要求显式元数据（旧缓存没有元数据不能冒充回退）；
    data_end == T 的行由调用方按原规则处理。任何指标日期不得晚于 data_end，
    不得晚于 T；至少有一个指标有实际取值。
    """
    if not window:
        return False
    tgt = window[0].isoformat()
    end = str(_get(row, "data_end", "") or "")[:10]
    allowed = {d.isoformat() for d in window}
    if not end or end not in allowed:
        return False
    if end == tgt:
        return True
    if str(_get(row, "target_date", "") or "")[:10] not in ("", tgt):
        return False
    dates = _get(row, "metric_dates", None)
    details = _get(row, "metric_detail", None)
    if not isinstance(dates, Mapping) or not isinstance(details, Mapping):
        return False
    if set(dates) != set(METRICS) or set(details) != set(METRICS):
        return False
    any_valid = False
    for metric in METRICS:
        det = details.get(metric)
        if not isinstance(det, Mapping):
            return False
        d = dates.get(metric)
        if d is None:
            if det.get("date") is not None:
                return False
            if det.get("reason") != EMPTY_REASON:
                return False
            continue
        ds = str(d)[:10]
        if ds not in allowed or ds > end:
            return False
        if str(det.get("date") or "")[:10] != ds:
            return False
        if bool(det.get("fallback")) != (ds != tgt):
            return False
        if bool(det.get("fallback")) and str(det.get("label") or "") not in ("T-1", "T-2"):
            return False
        any_valid = True
    return any_valid
