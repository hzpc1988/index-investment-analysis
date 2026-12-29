#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v466 单指数报告 P0 冻结输入 + 独立 oracle（纯函数，不做 IO/联网）。

本模块只做两件事：

``build_inputs``
    把 ``run.py`` 单指数生成时的**原始输入**冻结成可移植 JSON 结构：截断后
    完整日频 ``dates/cp/r_cp/pe/pb/ps/dyr``（原始、缺失保留 null）、as-of 过滤
    前的规整财务点、实际送入财务计算的可见点、缺口核验观测、回测策略参数。
    只做形状归一（date → ISO、数值 → float/None），**不做任何分位/回测/财务
    计算，也不回抄报告输出值**。

``evaluate``
    只用冻结输入独立复算，与 ``number_manifest.json`` 中报告的数字核对：

    * 估值：PE/PB/PS/DYR/cp 的**最后有效值**；PE/PB/PS 完整扩张分位历史
      （PC估值排序：非负值在前、负值在后、同号内升序，负值按更高估值处理；
      累计 100 个有效观测暖机、缺失/零值保留 None、并列取平均秩）
      及 DYR 自然序（取负）完整历史；三项估值指标必须齐全。
    * 回测：按原始日频价格、估值序列与冻结策略参数**完整重放** T 日信号 /
      T+1 日收盘成交状态机，从重放得到的带日期现金流独立求 XIRR（不信任
      自报 flows），并复算 ``bh_same_start`` / ``annualized_bh`` /
      ``invested`` / ``peak_net`` / ``recovered`` / ``market_value`` /
      ``pnl``。P50 中位、可比性、同号负值倒数式、缺收盘价顺延、
      ``zone_ready`` 门控均按生产口径独立实现。
    * 财务：独立做 ``visible_from <= cutoff`` 的 PIT 过滤；从冻结的缺口观测
      独立校验 reportType 白名单/日期/哈希/evidence_id，并在有原始响应时
      重分类 B/C/H/D 后按白名单路径重建 B 类回填；独立识别 G 类异常期；
      重建自然季度骨架、两期环比/状态/标记与 20 季暖机分位，与
      ``FinSummary`` 核对 latest / qoq / status / marker / pct / 季数等。

独立性：本模块**不导入** run / report / stats.percentile / stats.backtest /
stats.fundamentals / fs_gaps / contracts 等任何生产取数、归一化、统计或
渲染模块；只复用此前已独立的 ``audit_oracle`` 的分位历史与 XIRR 纯函数，
以及纯字段映射表 ``financial_fields``（无生产计算逻辑）；其余全部只用标准库
重新实现。调用方负责读文件并把 dict 传入。
"""
from __future__ import annotations

import bisect
import datetime as dt
import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

import audit_oracle as AO
import financial_fields

__all__ = [
    "SCHEMA_INPUTS",
    "SCHEMA_EXT",
    "SCHEMA_AUDIT",
    "VALUATION_METRICS",
    "VALUATION_WINDOW",
    "FIN_FIELDS",
    "BT_FIELDS",
    "build_inputs",
    "freeze_fin_summary",
    "pct_history_digest",
    "replay_backtest",
    "evaluate",
]

SCHEMA_INPUTS = "iia-single-oracle-inputs/1"
SCHEMA_EXT = "iia-single-oracle-ext/1"
SCHEMA_AUDIT = "iia-single-oracle-audit/1"

#: 报告必须齐全的三项估值指标（PE/PB/PS）。
VALUATION_METRICS: tuple[str, ...] = ("PE", "PB", "PS")
#: 估值/自然序分位窗口均为 100；PE/PB/PS 按累计有效观测暖机（audit_oracle），
#: DYR 自然序路径仍按交易日位置暖机（与 stats.percentile.WINDOW 同窗口、独立常量）。
VALUATION_WINDOW = 100
#: 财务暖机 20 个自然季度（第 21 季起出分位）；与 stats.fundamentals 同口径。
FIN_WARMUP_QUARTERS = 20
FIN_FIELDS: tuple[str, ...] = ("np_ttm", "equity", "revenue_ttm")
FIN_LABELS = {
    financial_fields.INTERNAL_FIELDS[metric]: financial_fields.METRIC_LABELS[metric]
    for metric in financial_fields.METRICS
}
BT_METRIC_FIELDS = {"PE": "pe", "PB": "pb", "PS": "ps", "DYR": "dyr"}
#: 生产回测常量（run.py 恒传这些值；不得由可篡改的冻结输入自报）。
BT_MIN_DAYS = 100
BT_PRODUCTION_BOUNDS: tuple[float, float, float, float] = (20.0, 35.0, 65.0, 80.0)
BT_PRODUCTION_METRICS: tuple[str, ...] = ("PE", "PB", "PS")
BT_ZONE_WARMUP = 100
BT_ZONE_LOW = 0.20
BT_ZONE_HIGH = 0.80
#: 旧 CN 默认别名；实际证据 id 必须按冻结输入的 area 取 financial_fields.fin_metrics(area)。
GAP_QUERY_METRICS: tuple[str, ...] = financial_fields.fin_metrics("cn")
#: 与 fs_gaps._usable_point 一致的定期报告类型白名单。
_REPORT_TYPES_BY_MONTH: dict[int, frozenset[str]] = {
    3: frozenset({"first_quarterly_report", "first_quarter_report",
                  "quarterly_report"}),
    6: frozenset({"interim_report", "semiannual_report", "quarterly_report"}),
    9: frozenset({"third_quarterly_report", "third_quarter_report",
                  "quarterly_report"}),
    12: frozenset({"annual_report", "quarterly_report"}),
}
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_EVIDENCE_ID_RE = re.compile(r"^[0-9a-f]{16}$")
#: 回测摘要里逐字段独立复算并核对的范围（来自 run.py 的 number_manifest.backtest）。
BT_FIELDS: tuple[str, ...] = (
    "xirr", "bh_same_start", "annualized_bh", "invested", "peak_net",
    "recovered", "market_value", "pnl",
)
GAP_MARKER = "核查理杏仁季度数据未披露。系最新报告期日期较上一期报告期日期环比"
#: 与 fs_gaps.detect_financial_anomalies 相同的异常期说明（只用于审计详情）。
ANOMALY_REASON = "相邻实际报告期营收TTM、净资产、净利润TTM同时下滑>50%，疑似样本/口径/单位断点"

_DAILY_KEYS = ("cp", "r_cp", "pe", "pb", "ps", "dyr")
_FIN_COMPARE_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("latest", ("latest", "quarters", "first_period", "last_period")),
    ("qoq", ("latest_qoq", "latest_base_sign")),
    ("status_marker", ("latest_qoq_status", "latest_qoq_marker",
                       "latest_prev_period", "latest_gap_quarters",
                       "latest_span_quarters")),
    ("pct", ("latest_pct", "enough_for_percentile", "first_pct_quarter",
             "n_percentile")),
)
_FIN_FLOAT_FIELDS = frozenset({"latest", "latest_qoq", "latest_pct"})


# ------------------------------------------------------------------ 基础类型转换
def _finite_number(value: Any) -> float | None:
    """JSON/数值字符串 → 有限 float；None/空串/NaN/Inf/非法 → None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        x = float(value)
    elif isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            x = float(s)
        except (TypeError, ValueError):
            return None
    else:
        return None
    if not math.isfinite(x):
        return None
    return x


def _attr(obj: Any, name: str) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name)
    return getattr(obj, name, None)


def _iso_date(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    s = str(value).strip()
    if len(s) < 10:
        return None
    try:
        return dt.date.fromisoformat(s[:10]).isoformat()
    except ValueError:
        return None


def _as_date(value: Any) -> dt.date | None:
    iso = _iso_date(value)
    return dt.date.fromisoformat(iso) if iso else None


def _quarter_index(d: dt.date) -> int:
    return d.year * 4 + (d.month - 1) // 3


def _quarter_end(q: int) -> dt.date:
    year, q0 = divmod(q, 4)
    month = q0 * 3 + 3
    return dt.date(year, month, 31 if month in (3, 12) else 30)


def _close_num(a: Any, b: Any, *, abs_tol: float = 1e-9,
               rel_tol: float = 1e-9) -> bool:
    """两侧都是 None 为真；仅一侧 None/非法/NaN 为假；否则按容差比。"""
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return False
    fa = _finite_number(a)
    fb = _finite_number(b)
    if fa is None or fb is None:
        return False
    return math.isclose(fa, fb, rel_tol=rel_tol, abs_tol=abs_tol)


# ------------------------------------------------------------------ 冻结输入构造
def _freeze_point(point: Any, *, source: str = "") -> dict[str, Any]:
    row = {
        "period": _iso_date(_attr(point, "period")),
        "visible_from": _iso_date(_attr(point, "visible_from")),
        "report_type": (str(_attr(point, "report_type"))
                        if _attr(point, "report_type") not in (None, "") else None),
        "np_ttm": _finite_number(_attr(point, "np_ttm")),
        "equity": _finite_number(_attr(point, "equity")),
        "revenue_ttm": _finite_number(_attr(point, "revenue_ttm")),
    }
    if source:
        row["source"] = source
    return row


def _json_plain(value: Any) -> Any:
    """确认可 JSON 往返的纯数据副本（用于冻结缺口 usable_rows 原始行）。"""
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))


def _compact_gap(gap: Any) -> dict[str, Any]:
    if not isinstance(gap, Mapping):
        return {"state": "", "detail": "", "report_type": "", "report_date": "",
                "usable_rows": [], "raw_rows": None, "raw_sha256": "",
                "evidence_id": "", "raw_response": None}
    rows = gap.get("usable_rows") or []
    raw_response = gap.get("raw_response")
    return {
        "state": str(gap.get("state") or ""),
        "detail": str(gap.get("detail") or ""),
        "report_type": str(gap.get("report_type") or ""),
        "report_date": str(gap.get("report_date") or ""),
        "usable_rows": _json_plain(rows) if rows else [],
        "raw_rows": gap.get("raw_rows"),
        "raw_sha256": str(gap.get("raw_sha256") or ""),
        "evidence_id": str(gap.get("evidence_id") or ""),
        # fs_gaps 现随 gap_results 携带完整原始响应；旧输入缺省 None 时
        # 保持兼容，提供时供 oracle 重算规范哈希并独立重分类 B/C/H/D。
        "raw_response": (_json_plain(raw_response)
                         if raw_response is not None else None),
    }


def _freeze_daily(daily: Sequence[Any]) -> dict[str, list[Any]]:
    dates: list[str] = []
    cols: dict[str, list[float | None]] = {k: [] for k in _DAILY_KEYS}
    for i, row in enumerate(daily):
        iso = _iso_date(_attr(row, "date"))
        if iso is None:
            raise ValueError(f"daily[{i}] 缺合法 date，无法冻结原始输入")
        dates.append(iso)
        for key in _DAILY_KEYS:
            cols[key].append(_finite_number(_attr(row, key)))
    return {"dates": dates, **cols}


def _default_strategy() -> dict[str, str]:
    return {
        "signal": "T日收盘估值分位与P50；T+1日收盘成交",
        "buy": "pct<=buy_max(默认L1) 且P50与估值同号非零且zone_ready：份额=P50/v_now；同号负值倒数式=v_now/P50；金额=份额×当日收盘价",
        "sell": "pct>sell_min(默认L4) 且有持仓且可比：份额=min(v_now/P50,持仓)；同号负值倒数式=min(P50/v_now,持仓)；金额=份额×当日收盘价",
                    "p50": "截至当日(含)有效估值的P50中位：PC估值排序(非负在前、负值在后)取中间偏低；DYR取负后自然序、偶数取中间两值平均",
        "missing_price": "缺cp日不成交；待执行信号顺延到下一有效收盘价日，若当日产生新信号则以最新信号覆盖；缺价日照常参与分位/暖机/门控",
        "zone_ready": "满 zone_gate.warmup 个交易日后，历史分位曾<=low且曾>high（先后不限），自满足当日起生效",
        "terminal": "期末持仓按最后有效收盘价计市值，作为最后一笔正现金流参与XIRR",
    }


def _freeze_backtest(backtest: Mapping[str, Any] | None) -> dict[str, Any]:
    src = dict(backtest or {})
    bounds = src.get("bounds") or list(BT_PRODUCTION_BOUNDS)
    zone = src.get("zone_gate") or {}
    strategy = _default_strategy()
    if isinstance(src.get("strategy"), Mapping):
        strategy.update({str(k): str(v) for k, v in src["strategy"].items()})
    return {
        "enabled": bool(src.get("enabled", True)),
        "display": bool(src.get("display", True)),
        "bounds": [float(x) for x in bounds],
        "min_days": int(src.get("min_days", BT_MIN_DAYS)),
        "buy_max": (None if src.get("buy_max") is None
                    else float(src["buy_max"])),
        "sell_min": (None if src.get("sell_min") is None
                     else float(src["sell_min"])),
        "metrics": [str(m) for m in (src.get("metrics") or list(BT_PRODUCTION_METRICS))],
        "zone_gate": {
            "warmup": int(zone.get("warmup", BT_ZONE_WARMUP)),
            "low": float(zone.get("low", BT_ZONE_LOW)),
            "high": float(zone.get("high", BT_ZONE_HIGH)),
        },
        "strategy": strategy,
    }


def build_inputs(
    *,
    area: str,
    code: str,
    name: str = "",
    as_of: Any,
    cutoff: Any = None,
    synthetic: bool = False,
    offline: bool = False,
    fs_table_type: str | None = None,
    request: Mapping[str, Any] | None = None,
    daily: Sequence[Any],
    fin_raw: Sequence[Any] | None = None,
    fin_used: Sequence[Any] | None = None,
    fin_trimmed: int = 0,
    gap_results: Mapping[str, Any] | None = None,
    backtest: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """由 run.py 的实际输入对象构造冻结输入（只做形状归一，不做计算）。

    ``fin_raw`` 是 **as-of 过滤前**的规整财务点（可含 visible_from > cutoff 的
    未来才披露记录，供 oracle 独立复核 PIT 过滤）；``fin_used`` 是实际送入
    ``stats.fundamentals.build`` 的可见点（含缺口 B 类回填）。只传 ``fin_used``
    时按无额外回填的离线/合成路径处理。
    """
    as_of_iso = _iso_date(as_of)
    if not as_of_iso:
        raise ValueError("build_inputs: as_of 必须是合法日期")
    cutoff_iso = _iso_date(cutoff) or as_of_iso
    daily_obj = _freeze_daily(daily)
    raw_list = list(fin_raw) if fin_raw is not None else list(fin_used or [])
    used_list = list(fin_used or [])
    raw_points = [_freeze_point(p, source="raw") for p in raw_list]
    raw_keys = {(p["period"], p["visible_from"]) for p in raw_points}
    used_points = []
    for p in used_list:
        row = _freeze_point(p)
        key = (row["period"], row["visible_from"])
        row["source"] = "raw" if key in raw_keys else "gap_backfill"
        used_points.append(row)
    gaps = {}
    for iso in sorted((gap_results or {}).keys()):
        gaps[str(iso)[:10]] = _compact_gap((gap_results or {}).get(iso))
    req = dict(request or {})
    return {
        "schema": SCHEMA_INPUTS,
        "area": str(area),
        "code": str(code),
        "name": str(name or ""),
        "as_of": as_of_iso,
        "cutoff": cutoff_iso,
        "mode": {"synthetic": bool(synthetic), "offline": bool(offline)},
        "fs_table_type": (str(fs_table_type)
                          if fs_table_type not in (None, "") else None),
        "request": {"start": _iso_date(req.get("start")),
                    "end": _iso_date(req.get("end"))},
        "daily": daily_obj,
        "financial": {
            "raw_points": raw_points,
            "used_points": used_points,
            "fin_trimmed": int(fin_trimmed),
            "gap_results": gaps,
        },
        "backtest": _freeze_backtest(backtest),
    }


def freeze_fin_summary(summaries: Sequence[Any]) -> dict[str, dict[str, Any]]:
    """把生产 FinSummary 对象冻结为 number_manifest.fin 的纯 dict（只导出报告值）。"""
    out: dict[str, dict[str, Any]] = {}
    for s in summaries or []:
        fld = str(_attr(s, "field") or "")
        if not fld:
            continue
        span = _attr(s, "latest_span_quarters")
        first_q = _attr(s, "first_pct_quarter")
        out[fld] = {
            "label": str(_attr(s, "label") or FIN_LABELS.get(fld, "")),
            "quarters": int(_attr(s, "quarters") or 0),
            "first_period": _iso_date(_attr(s, "first_period")),
            "last_period": _iso_date(_attr(s, "last_period")),
            "latest": _finite_number(_attr(s, "latest")),
            "latest_pct": _finite_number(_attr(s, "latest_pct")),
            "latest_qoq": _finite_number(_attr(s, "latest_qoq")),
            "latest_base_sign": int(_attr(s, "latest_base_sign") or 0),
            "latest_qoq_status": str(_attr(s, "latest_qoq_status") or ""),
            "latest_qoq_marker": str(_attr(s, "latest_qoq_marker") or ""),
            "latest_prev_period": _iso_date(_attr(s, "latest_prev_period")),
            "latest_gap_quarters": [_iso_date(x) for x in
                                    (_attr(s, "latest_gap_quarters") or [])],
            "latest_span_quarters": (None if span is None else int(span)),
            "first_pct_quarter": (None if first_q is None else int(first_q)),
            "n_percentile": int(_attr(s, "n_percentile") or 0),
            "enough_for_percentile": bool(_attr(s, "enough_for_percentile")),
        }
    return out


def pct_history_digest(series: Sequence[float | None]) -> str:
    """完整分位历史的规范 JSON（紧凑、键序无关的列表）SHA-256。

    run.py 用它对生产 ``pcts``/``chart_pct`` 取摘要写入
    ``number_manifest.latest.pct_history_sha256``；oracle 用同一函数对自己
    逐日独立复算的完整历史取摘要并比对，避免只核末值而漏掉历史篡改。
    """
    normalized: list[float | None] = []
    for i, value in enumerate(series):
        if value is None:
            normalized.append(None)
            continue
        x = _finite_number(value)
        if x is None:
            raise ValueError(f"pct_history_digest: series[{i}] 非有限数值")
        normalized.append(x)
    payload = json.dumps(normalized, ensure_ascii=False, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


# ------------------------------------------------------------------ 估值分位
def natural_percentile_history(values: Sequence[float | None],
                               *, window: int = VALUATION_WINDOW
                               ) -> list[float | None]:
    """自然升序的完整扩张分位历史（缺失保留 None、按交易日暖机）。

    用于 DYR（取负后“越大越便宜”）：第 ``window`` 个交易日起出分位，
    只用当日及以前的有效观测；并列取平均秩 ``(rank-1)/(n-1)``。
    独立实现（标准库 bisect），不导入生产 ``stats.percentile``。
    """
    out: list[float | None] = []
    ordered: list[float] = []
    for day, value in enumerate(values):
        if value is None:
            out.append(None)
            continue
        x = _finite_number(value)
        if x is None:
            raise ValueError(f"natural_percentile_history: values[{day}] 非有限数值")
        bisect.insort_left(ordered, x)
        n = len(ordered)
        if day + 1 < window or n < 2:
            out.append(None)
            continue
        lo = bisect.bisect_left(ordered, x)
        hi = bisect.bisect_right(ordered, x)
        rank = (lo + 1 + hi) / 2.0
        out.append((rank - 1.0) / (n - 1.0))
    return out


def _last_present(values: Sequence[Any]) -> Any:
    for value in reversed(values):
        if value is not None:
            return value
    return None


def _last_present_index(values: Sequence[Any]) -> int | None:
    for i in range(len(values) - 1, -1, -1):
        if values[i] is not None:
            return i
    return None


# ------------------------------------------------------------------ 回测重放
def _valuation_median(values: Sequence[float]) -> float | None:
    """PC估值排序（非负在前、负值在后）中位；偶数取中间偏低；零值按无效缺失跳过（同生产口径）。"""
    xs = sorted((float(v) for v in values if v is not None and float(v) != 0.0),
                key=lambda x: (x < 0.0, x))
    if not xs:
        return None
    return xs[(len(xs) - 1) // 2]


def _natural_median(values: Sequence[float]) -> float | None:
    """自然升序中位；偶数取中间两值平均（DYR 取负后使用）。"""
    xs = sorted(float(v) for v in values if v is not None)
    if not xs:
        return None
    mid = len(xs) // 2
    return xs[mid] if len(xs) % 2 else (xs[mid - 1] + xs[mid]) / 2.0


def _zone_gate_mask(pcts: Sequence[float | None], *, warmup: int,
                    low: float, high: float) -> list[bool]:
    """五分区进入条件：满 warmup 交易日后历史分位曾<=low 且曾>high（先后不限）。"""
    n = len(pcts)
    out = [False] * n
    seen_lo = seen_hi = False
    for i, p in enumerate(pcts):
        if p is None:
            continue
        if p <= low:
            seen_lo = True
        if p > high:
            seen_hi = True
        out[i] = (i >= warmup - 1) and seen_lo and seen_hi
    return out


def _bt_comparable(p50: Any, v_now: Any) -> bool:
    if p50 is None or v_now is None:
        return False
    if p50 == 0 or v_now == 0:
        return False
    return (p50 > 0) == (v_now > 0)


def _bt_buy_ratio(p50: float, v_now: float) -> float:
    return (v_now / p50) if p50 < 0 else (p50 / v_now)


def _bt_sell_ratio(p50: float, v_now: float) -> float:
    return (p50 / v_now) if p50 < 0 else (v_now / p50)


def _bt_action(pct: float, buy_max: float, sell_min: float) -> str:
    if pct <= buy_max:
        return "买入"
    if pct > sell_min:
        return "卖出"
    return "持有"


def replay_backtest(daily: Mapping[str, Any], metric: str,
                    params: Mapping[str, Any]) -> dict[str, Any]:
    """由冻结日频/策略参数完整重放一个口径的估值分位纪律策略。

    返回 dict：``produced`` + ``xirr/bh_same_start/annualized_bh/invested/
    peak_net/recovered/market_value/pnl`` + 重放现金流 ``flows``（带日期）与
    首买日/末日/自然日跨度等证据。样本不足 ``min_days+1`` 时 ``produced=False``。
    """
    if metric not in BT_METRIC_FIELDS:
        raise ValueError(f"replay_backtest: 未知口径 {metric!r}")
    dates = list(daily["dates"])
    cps = list(daily["cp"])
    n = len(dates)
    if len(cps) != n:
        raise ValueError("daily.cp 与 daily.dates 长度不一致")
    fld = BT_METRIC_FIELDS[metric]
    raw_series = list(daily[fld])
    if len(raw_series) != n:
        raise ValueError(f"daily.{fld} 与 daily.dates 长度不一致")
    invert = metric == "DYR" or metric in (params.get("invert") or [])
    vals: list[float | None] = []
    for v in raw_series:
        x = _finite_number(v)
        if x is None or (not invert and x == 0.0):
            vals.append(None)
        else:
            vals.append(x)
    min_days = int(params.get("min_days", 100))
    bounds = params.get("bounds") or [20.0, 35.0, 65.0, 80.0]
    b = [float(x) for x in bounds]
    if (len(b) != 4 or any(not (0.0 < x < 100.0) for x in b)
            or not all(x < y for x, y in zip(b, b[1:]))):
        raise ValueError(f"回测边界非法：{bounds!r}")
    if n < min_days + 1:
        return {"produced": False, "metric": metric,
                "reason": f"样本 {n} 个交易日，不足门槛 {min_days + 1} 日"}

    if invert:
        pct_seq = natural_percentile_history(
            [None if v is None else -v for v in vals])
    else:
        pct_seq = AO.full_valuation_percentiles_missing(vals)
    pct_by_pos = {i: p * 100.0 for i, p in enumerate(pct_seq) if p is not None}

    eff_idx = [i for i, v in enumerate(vals) if v is not None]
    eff_vals = [(-vals[i] if invert else vals[i]) for i in eff_idx]
    p50_by_pos: dict[int, float] = {}
    for pos, i in enumerate(eff_idx):
        window = eff_vals[:pos + 1]
        med = _natural_median(window) if invert else _valuation_median(window)
        if med is not None:
            p50_by_pos[i] = med

    zg = params.get("zone_gate") or {}
    warmup = int(zg.get("warmup", 100))
    low = float(zg.get("low", 0.20))
    high = float(zg.get("high", 0.80))
    if metric == "DYR":
        # 生产单指数回测只为 PE/PB/PS 构造 zone_ready；DYR 缺省视为 True。
        zone_ready = [True] * n
    else:
        # run.py 的 zone_masks 取自未经回测去零的原始日频估值列分位；
        # 回测内部用于交易信号的 pct_seq 另把 PE/PB/PS==0 视为缺失。
        # 两者口径不同，门控必须按生产 run 的含 0 原列独立重算。
        raw_ranks = [_finite_number(v) for v in raw_series]
        zone_pct_seq = AO.full_valuation_percentiles_missing(raw_ranks)
        zone_ready = _zone_gate_mask(zone_pct_seq, warmup=warmup, low=low,
                                     high=high)
    buy_max = b[0] if params.get("buy_max") is None else float(params["buy_max"])
    sell_min = b[3] if params.get("sell_min") is None else float(params["sell_min"])

    shares = 0.0
    invested = 0.0
    recovered = 0.0
    peak_net = 0.0
    flows: list[tuple[dt.date, float]] = []
    pending: dict[str, Any] | None = None
    last_valid_price: float | None = None
    priced_rows: list[tuple[dt.date, float]] = []
    p50_blocked = 0
    zero_hold_days = 0
    last_date: dt.date | None = None
    last_market_value = 0.0

    for i in range(n):
        iso = str(dates[i])[:10]
        d = dt.date.fromisoformat(iso)
        raw_cp = cps[i]
        price_now: float | None = None
        if raw_cp is not None:
            cp_f = _finite_number(raw_cp)
            if cp_f is not None and cp_f > 0:
                price_now = cp_f
        price_missing = price_now is None
        if price_missing:
            mark_price = last_valid_price if last_valid_price is not None else 0.0
        else:
            last_valid_price = price_now
            mark_price = price_now
            priced_rows.append((d, price_now))

        raw = vals[i]
        pct = pct_by_pos.get(i)
        p50 = p50_by_pos.get(i)

        # 先执行昨日信号：成交价 = 今日有效收盘价；缺价日不成交且 pending 保留。
        if pending is not None and price_now is not None:
            sig = pending
            pending = None
            if sig["act"] == "买入" and _bt_comparable(sig["p50"], sig["v_now"]):
                d_sh = _bt_buy_ratio(sig["p50"], sig["v_now"])
                amount = d_sh * price_now
                if d_sh > 0:
                    shares += d_sh
                    invested += amount
                    flows.append((d, -amount))
            elif (sig["act"] == "卖出" and shares > 0
                  and _bt_comparable(sig["p50"], sig["v_now"])):
                d_sh = -min(_bt_sell_ratio(sig["p50"], sig["v_now"]), shares)
                amount = abs(d_sh) * price_now
                shares += d_sh
                recovered += amount
                flows.append((d, amount))
                if shares <= 1e-12:
                    shares = 0.0

        # 再产生今日信号，留给下一交易日执行（最后一日不产生信号）。
        ready = bool(zone_ready[i])
        if (i + 1 < n and i + 1 >= min_days and ready
                and pct is not None and p50 is not None and raw is not None):
            v_now = (-raw) if invert else raw
            act = _bt_action(pct, buy_max, sell_min)
            if act in ("买入", "卖出"):
                if _bt_comparable(p50, v_now):
                    pending = {"act": act, "date": d, "pct": pct,
                               "p50": p50, "v_now": v_now}
                else:
                    p50_blocked += 1

        market_value = shares * mark_price
        net = invested - recovered
        if net > peak_net:
            peak_net = net
        if shares == 0.0:
            zero_hold_days += 1
        last_date = d
        last_market_value = market_value

    # 期末持仓按最后有效收盘价计市值，作为最后一笔正现金流。
    if last_date is not None and last_market_value > 0:
        flows.append((last_date, last_market_value))
    xirr = AO.xirr(flows)

    p1 = priced_rows[-1][1] if priced_rows else None
    last_priced_date = priced_rows[-1][0] if priced_rows else None
    first_buy = next((d for d, f in flows if f < 0), None)
    bh_same_start: float | None = None
    calendar_days = 0
    if first_buy is not None and p1 is not None:
        start_price = next((p for dd, p in priced_rows if dd == first_buy), None)
        if start_price is not None and start_price > 0:
            bh_same_start = p1 / start_price - 1.0
            if last_priced_date is not None:
                calendar_days = (last_priced_date - first_buy).days
    annualized_bh = AO.annualized_return(bh_same_start, calendar_days)
    pnl = last_market_value - (invested - recovered)
    return {
        "produced": True,
        "metric": metric,
        "xirr": xirr,
        "bh_same_start": bh_same_start,
        "annualized_bh": annualized_bh,
        "invested": invested,
        "peak_net": peak_net,
        "recovered": recovered,
        "market_value": last_market_value,
        "pnl": pnl,
        "shares": shares,
        "flows": [[d.isoformat(), float(f)] for d, f in flows],
        "flow_count": len(flows),
        "first_buy_date": first_buy.isoformat() if first_buy is not None else None,
        "last_date": last_priced_date.isoformat() if last_priced_date else None,
        "calendar_days": calendar_days,
        "p50_blocked": p50_blocked,
        "zero_hold_days": zero_hold_days,
        "n_rows": n,
    }


# ------------------------------------------------------------------ 财务独立重建
def _dig(obj: Any, path: Sequence[str]) -> Any:
    cur = obj
    for seg in path:
        if not isinstance(cur, Mapping) or seg not in cur:
            return None
        cur = cur[seg]
    return cur


def _raw_period_iso(row: Mapping[str, Any]) -> str:
    """同 fs_gaps._period_of_row：取首个非空的报告期字段并截前 10 位。"""
    for key in ("standardDate", "date", "period"):
        value = row.get(key)
        if value:
            return str(value)[:10]
    return ""


def _raw_fin_values(row: Mapping[str, Any], area: str) -> tuple[Any, Any, Any]:
    """按 area 的字段映射从原始 q.* 行独立提取（PE, PB, PS）原值。"""
    def pick(metric: str) -> Any:
        for path in financial_fields.paths_for(area, metric):
            value = _finite_number(_dig(row, path.split(".")))
            if value is not None:
                return value
        return None

    return pick("PE"), pick("PB"), pick("PS")


def _fs_row_problem(row: Any, period_iso: str, cutoff_iso: str | None,
                    area: str = "cn") -> str:
    """独立复刻 fs_gaps._usable_point 的行级资格检查；空串表示可用。"""
    if not isinstance(row, Mapping):
        return "行不是 mapping"
    period = _as_date(period_iso)
    if period is None or _raw_period_iso(row) != period_iso:
        return "报告期不匹配"
    rt = str(row.get("reportType") or "")
    allowed = _REPORT_TYPES_BY_MONTH.get(period.month, frozenset())
    if rt not in allowed:
        return f"报告类型不匹配:{rt or '缺失'}"
    visible = _as_date(row.get("reportDate"))
    if visible is None or visible.year < 1990:
        return "reportDate非法"
    if cutoff_iso is not None:
        cutoff = _as_date(cutoff_iso)
        if cutoff is None or visible > cutoff:
            return "reportDate晚于数据截止日"
    # 报告期只从 standardDate/date 取；period 别名不算。
    row_period = _iso_date(row.get("standardDate")) or _iso_date(row.get("date"))
    if row_period != period_iso:
        return "报告期日期不匹配"
    np_ttm, equity, revenue_ttm = _raw_fin_values(row, area)
    values = (np_ttm, equity, revenue_ttm)
    if all(v is None for v in values):
        return "理杏仁有记录但所需财务字段缺失/不可用"
    return ""


def _parse_fs_row(row: Any, *, period_iso: str | None = None,
                  cutoff_iso: str | None = None,
                  area: str = "cn") -> dict[str, Any] | None:
    """按冻结的缺口原始行独立提取财务点（含报告类型/日期/期间资格检查）。"""
    if not isinstance(row, Mapping):
        return None
    wanted = period_iso or _raw_period_iso(row)
    if not wanted or _fs_row_problem(row, wanted, cutoff_iso, area):
        return None
    visible = _iso_date(row.get("reportDate"))
    assert visible is not None
    np_ttm, equity, revenue_ttm = _raw_fin_values(row, area)
    rt = row.get("reportType") or row.get("report_type") or None
    return {"period": wanted, "visible_from": visible,
            "report_type": str(rt) if rt not in (None, "") else None,
            "np_ttm": np_ttm, "equity": equity, "revenue_ttm": revenue_ttm}


def _canonical_json_sha256(value: Any) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _expected_gap_evidence_id(*, area: str, code: str, subtype: str,
                              iso: str, cutoff_iso: str, state: str,
                              raw_sha256: str) -> str:
    """复算 fs_gaps.verify_missing_quarters 的 evidence_id。"""
    key = (code, area, subtype, iso,
           financial_fields.fin_metrics(area), cutoff_iso)
    return hashlib.sha256(
        f"{key}|{state}|{raw_sha256}".encode("utf-8")).hexdigest()[:16]


def _derive_gap_b_from_rows(rows: Sequence[Any], iso: str, cutoff_iso: str,
                            area: str = "cn"
                            ) -> tuple[str, Mapping[str, Any] | None]:
    """从完整原始响应 data 独立重分类所选行是否符合生产 B 类口径。"""
    hits: list[tuple[Mapping[str, Any], str]] = []
    for row in rows:
        if not isinstance(row, Mapping) or _raw_period_iso(row) != iso:
            continue
        hits.append((row, _fs_row_problem(row, iso, cutoff_iso, area)))
    if not hits:
        period = _as_date(iso)
        return (("H" if period is not None and period.month in (6, 12) else "E"),
                None)
    usable = [(row, why) for row, why in hits if not why]
    if not usable:
        return "C", None
    chosen, _ = min(usable, key=lambda item: str(
        item[0].get("reportDate") or ""))
    empties = [row for row, why in hits if why and "字段" in why]
    if empties:
        earlier = min(empties, key=lambda row: str(row.get("reportDate") or ""))
        if str(earlier.get("reportDate") or "") < str(
                chosen.get("reportDate") or ""):
            return "C", None
    return "B", chosen


def _gap_b_envelope_issues(*, area: Any, code: Any, subtype: Any,
                           cutoff_iso: str, gap_results: Mapping[str, Any]
                           ) -> list[str]:
    """校验 B 类回填的可验证信封：行资格、元数据、哈希与 evidence_id。"""
    issues: list[str] = []
    area_s = str(area or "")
    code_s = str(code or "")
    subtype_s = str(subtype or "")
    for iso in sorted(gap_results.keys()):
        g = gap_results.get(iso)
        if not isinstance(g, Mapping):
            issues.append(f"{iso}: gap 结果不是 mapping")
            continue
        state = str(g.get("state") or "")
        if state not in ("B", "C", "E", "H", "D"):
            issues.append(f"{iso}: 非法缺口状态 {state!r}")
            continue
        raw_sha_pre = str(g.get("raw_sha256") or "")
        raw_response_pre = g.get("raw_response")
        if raw_response_pre is None and (
                state == "B" or _SHA256_RE.fullmatch(raw_sha_pre)):
            issues.append(
                f"{iso}: {state} 带原始响应哈希但缺 raw_response，"
                "无法独立重算哈希/重分类")
        if state != "B":
            # 非 B 状态不新增财务点，但若冻结信封带证据字段也要自洽；
            # 旧测试夹具仅 {"state": "E"} 时仍保持兼容。
            raw_sha = str(g.get("raw_sha256") or "")
            evidence_id = str(g.get("evidence_id") or "")
            if raw_sha and not _SHA256_RE.fullmatch(raw_sha):
                issues.append(f"{iso}: {state} raw_sha256 非法")
            if evidence_id and not _EVIDENCE_ID_RE.fullmatch(evidence_id):
                issues.append(f"{iso}: {state} evidence_id 非法")
            if evidence_id and area_s and code_s and subtype_s:
                want = _expected_gap_evidence_id(
                    area=area_s, code=code_s, subtype=subtype_s, iso=iso,
                    cutoff_iso=cutoff_iso, state=state, raw_sha256=raw_sha)
                if evidence_id != want:
                    issues.append(f"{iso}: {state} evidence_id 与冻结元数据不一致")
            elif evidence_id and not (area_s and code_s and subtype_s):
                issues.append(f"{iso}: 缺 area/code/fs_table_type，无法复核 {state} evidence_id")
            if state in ("C", "E", "H") and raw_response_pre is not None:
                if not isinstance(raw_response_pre, Mapping):
                    issues.append(f"{iso}: {state} raw_response 不是对象")
                elif not _SHA256_RE.fullmatch(raw_sha):
                    issues.append(f"{iso}: {state} raw_response 缺合法 raw_sha256")
                else:
                    try:
                        got_sha = _canonical_json_sha256(raw_response_pre)
                    except (TypeError, ValueError) as exc:
                        issues.append(
                            f"{iso}: {state} raw_response 不可规范化（{type(exc).__name__}）")
                    else:
                        if got_sha != raw_sha:
                            issues.append(
                                f"{iso}: {state} raw_sha256 与 raw_response 重算不一致")
                        data = raw_response_pre.get("data") or []
                        if isinstance(data, Mapping):
                            data = [data]
                        if not isinstance(data, list):
                            issues.append(f"{iso}: {state} raw_response.data 不是列表")
                        else:
                            raw_rows = g.get("raw_rows")
                            if (isinstance(raw_rows, int)
                                    and not isinstance(raw_rows, bool)
                                    and raw_rows != len(data)):
                                issues.append(
                                    f"{iso}: {state} raw_rows 与 raw_response.data 长度不一致")
                            derived_state, _ = _derive_gap_b_from_rows(
                                data, iso, cutoff_iso, area_s)
                            if derived_state != state:
                                issues.append(
                                    f"{iso}: raw_response 独立重分类={derived_state}，"
                                    f"与冻结 state={state} 不一致")
            continue
        raw_sha = str(g.get("raw_sha256") or "")
        evidence_id = str(g.get("evidence_id") or "")
        raw_rows = g.get("raw_rows")
        rows = g.get("usable_rows")
        if not _SHA256_RE.fullmatch(raw_sha):
            issues.append(f"{iso}: B 缺合法 raw_sha256")
        if not _EVIDENCE_ID_RE.fullmatch(evidence_id):
            issues.append(f"{iso}: B 缺合法 evidence_id")
        if (not isinstance(raw_rows, int) or isinstance(raw_rows, bool)
                or raw_rows < 1):
            issues.append(f"{iso}: B raw_rows 必须为正整数")
        if not isinstance(rows, list) or len(rows) != 1:
            issues.append(f"{iso}: B usable_rows 必须恰为所选的一行")
            continue
        row = rows[0]
        problem = _fs_row_problem(row, iso, cutoff_iso, area_s)
        if problem:
            issues.append(f"{iso}: B 原始行无效（{problem}）")
            continue
        assert isinstance(row, Mapping)
        actual_type = str(row.get("reportType") or "")
        if str(g.get("report_type") or "") != actual_type:
            issues.append(f"{iso}: B report_type 与所选行不一致")
        actual_date = _iso_date(row.get("reportDate")) or ""
        meta_date = str(g.get("report_date") or "")[:10]
        if meta_date != actual_date:
            issues.append(f"{iso}: B report_date 与所选行不一致")
        if isinstance(raw_rows, int) and raw_rows < len(rows):
            issues.append(f"{iso}: B raw_rows 小于 usable_rows 数")
        if not (area_s and code_s and subtype_s):
            issues.append(f"{iso}: 缺 area/code/fs_table_type，无法复核 B evidence_id")
        elif _SHA256_RE.fullmatch(raw_sha) and _EVIDENCE_ID_RE.fullmatch(evidence_id):
            want = _expected_gap_evidence_id(
                area=area_s, code=code_s, subtype=subtype_s, iso=iso,
                cutoff_iso=cutoff_iso, state="B", raw_sha256=raw_sha)
            if evidence_id != want:
                issues.append(f"{iso}: B evidence_id 与冻结查询元数据/哈希不一致")
        raw_response = g.get("raw_response")
        if raw_response is not None:
            if not isinstance(raw_response, Mapping):
                issues.append(f"{iso}: B raw_response 不是对象")
                continue
            try:
                got_sha = _canonical_json_sha256(raw_response)
            except (TypeError, ValueError) as exc:
                issues.append(f"{iso}: B raw_response 不可规范化（{type(exc).__name__}）")
                continue
            if raw_sha and got_sha != raw_sha:
                issues.append(f"{iso}: B raw_sha256 与 raw_response 重算不一致")
            data = raw_response.get("data") or []
            if isinstance(data, Mapping):
                data = [data]
            if not isinstance(data, list):
                issues.append(f"{iso}: B raw_response.data 不是列表")
                continue
            if isinstance(raw_rows, int) and raw_rows != len(data):
                issues.append(f"{iso}: B raw_rows 与 raw_response.data 长度不一致")
            chosen = _parse_fs_row(row, period_iso=iso,
                                   cutoff_iso=cutoff_iso, area=area_s)
            derived_state, derived_row = _derive_gap_b_from_rows(
                data, iso, cutoff_iso, area_s)
            if (derived_state != "B" or derived_row is None
                    or derived_row != row or chosen is None):
                issues.append(
                    f"{iso}: raw_response 独立重分类非B或所选行非最早可用版本")
    return issues


def _point_key(point: Mapping[str, Any]) -> tuple[Any, ...]:
    return (str(point.get("period") or ""), str(point.get("visible_from") or ""),
            (str(point.get("report_type")) if point.get("report_type") not in
             (None, "") else None),
            _finite_number(point.get("np_ttm")),
            _finite_number(point.get("equity")),
            _finite_number(point.get("revenue_ttm")))


def _reconstruct_fin_points(fin_section: Mapping[str, Any], cutoff_iso: str,
                            area: str = "cn"
                            ) -> tuple[list[dict[str, Any]], list[Any], list[Any], list[Any]]:
    """独立重建：可见原始点 + 仅从冻结 gap_results 的 B 类 usable_rows 回填。"""
    raw_points = list(fin_section.get("raw_points") or [])
    cutoff_d = _as_date(cutoff_iso)
    if cutoff_d is None:
        raise ValueError("cutoff 非法")
    visible_raw: list[Any] = []
    excluded_raw: list[Any] = []
    for p in raw_points:
        vd = _as_date(p.get("visible_from"))
        if vd is not None and vd <= cutoff_d:
            visible_raw.append(p)
        else:
            excluded_raw.append(p)
    existing_periods = {p.get("period") for p in visible_raw}
    expected = [dict(p) for p in visible_raw]
    gap_results = fin_section.get("gap_results") or {}
    if isinstance(gap_results, Mapping):
        for iso in sorted(gap_results.keys()):
            g = gap_results.get(iso)
            if not isinstance(g, Mapping) or g.get("state") != "B":
                continue
            if iso in existing_periods:
                continue
            rows = g.get("usable_rows") or []
            if not rows:
                continue
            for row in rows:
                p = _parse_fs_row(row, period_iso=iso, cutoff_iso=cutoff_iso,
                                  area=area)
                if p is None:
                    continue
                if p["period"] == iso and _as_date(p["visible_from"]) <= cutoff_d:
                    expected.append(p)
    return expected, visible_raw, excluded_raw, raw_points


def _detect_anomaly_periods(points: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """独立复刻异常规则：相邻实际报告期三指标同时 >50% 下滑（均>0），
    自首个异常期起向后的实际报告期全部打标（防未来回归）。"""
    by_period: dict[str, Mapping[str, Any]] = {}
    for p in points:
        per = p.get("period")
        if per is None:
            continue
        cur = by_period.get(per)
        if cur is None or str(p.get("visible_from") or "") < str(cur.get("visible_from") or ""):
            by_period[per] = p
    actual = [by_period[k] for k in sorted(by_period)]
    flagged: dict[str, str] = {}
    for prev, cur in zip(actual, actual[1:]):
        vals = [(_finite_number(prev.get(f)), _finite_number(cur.get(f)))
                for f in FIN_FIELDS]
        if all(a is not None and b is not None and a > 0 and b > 0
               and (b / a) < 0.5 for a, b in vals):
            if not flagged:
                flagged[str(cur["period"])] = ANOMALY_REASON
    if flagged:
        first = min(flagged)
        for p in actual:
            if str(p["period"]) >= first:
                flagged[str(p["period"])] = ANOMALY_REASON
    return flagged


def _fin_quarter_points(points: Sequence[Mapping[str, Any]],
                        anomaly_periods: set[str],
                        gap_results: Mapping[str, Any]) -> list[dict[str, Any]]:
    """独立重建自然季度骨架 + 两期环比/状态/标记（v403 口径）。"""
    by_period: dict[str, Mapping[str, Any]] = {}
    for p in points:
        per = str(p.get("period") or "")
        cur = by_period.get(per)
        if cur is None or str(p.get("visible_from") or "") < str(cur.get("visible_from") or ""):
            by_period[per] = p
    if not by_period:
        return []
    by_quarter: dict[int, Mapping[str, Any]] = {}
    for per in sorted(by_period):
        p = by_period[per]
        d = _as_date(per)
        if d is None:
            continue
        q = _quarter_index(d)
        cur = by_quarter.get(q)
        if cur is None or str(p.get("visible_from") or "") < str(cur.get("visible_from") or ""):
            by_quarter[q] = p
    if not by_quarter:
        return []
    out: list[dict[str, Any]] = []
    first_q, last_q = min(by_quarter), max(by_quarter)
    for q in range(first_q, last_q + 1):
        p = by_quarter.get(q)
        if p is None:
            per = _quarter_end(q).isoformat()
            out.append({
                "period": per, "visible_from": per, "placeholder": True,
                "values": {f: None for f in FIN_FIELDS},
                "qoq": {f: None for f in FIN_FIELDS},
                "base_sign": {f: 0 for f in FIN_FIELDS},
                "percentile": {f: None for f in FIN_FIELDS},
                "first_pct_index": {}, "prev_period": None,
                "gap_quarters": [], "span_quarters": 1,
                "qoq_status": "", "qoq_marker": "",
            })
        else:
            out.append({
                "period": str(p.get("period")), "visible_from": str(p.get("visible_from")),
                "placeholder": False,
                "values": {f: _finite_number(p.get(f)) for f in FIN_FIELDS},
                "qoq": {f: None for f in FIN_FIELDS},
                "base_sign": {f: 0 for f in FIN_FIELDS},
                "percentile": {f: None for f in FIN_FIELDS},
                "first_pct_index": {}, "prev_period": None,
                "gap_quarters": [], "span_quarters": 1,
                "qoq_status": "", "qoq_marker": "",
            })
    for qp in out:
        if not qp["placeholder"] and qp["period"] in anomaly_periods:
            for f in FIN_FIELDS:
                qp["values"][f] = None

    verified_missing = {str(iso)[:10] for iso, r in (gap_results or {}).items()
                        if isinstance(r, Mapping) and r.get("state") == "E"}
    previous: dict[str, Any] | None = None
    for cur in out:
        if cur["placeholder"]:
            continue
        if previous is None:
            previous = cur
            continue
        prev = previous
        prev_date = _as_date(prev["period"])
        cur_date = _as_date(cur["period"])
        assert prev_date is not None and cur_date is not None
        dq = _quarter_index(cur_date) - _quarter_index(prev_date)
        missing = [_quarter_end(q).isoformat()
                   for q in range(_quarter_index(prev_date) + 1,
                                  _quarter_index(cur_date))]
        cur["prev_period"] = prev["period"]
        cur["gap_quarters"] = missing
        cur["span_quarters"] = dq
        states = [str((gap_results.get(m) or {}).get("state") or "")
                  if isinstance(gap_results.get(m), Mapping) else ""
                  for m in missing]
        allowed = True
        if cur["period"] in anomaly_periods:
            cur["qoq_status"] = "data_quality_anomaly"
            allowed = False
        elif dq == 1:
            cur["qoq_status"] = "normal_qoq"
        elif dq > 4:
            cur["qoq_status"] = "span_over_12m"
            allowed = False
        elif any(s == "H" for s in states):
            cur["qoq_status"] = "core_report_unavailable"
            allowed = False
        elif any(s == "C" for s in states):
            cur["qoq_status"] = "record_field_missing"
            allowed = False
        elif missing and all(m in verified_missing for m in missing):
            cur["qoq_status"] = "verified_missing_quarter"
            cur["qoq_marker"] = GAP_MARKER
        else:
            cur["qoq_status"] = "missing_quarter_unverified"
            allowed = False
        for f in FIN_FIELDS:
            if not allowed:
                cur["qoq"][f] = None
                cur["base_sign"][f] = 0
                continue
            a = prev["values"].get(f)
            b = cur["values"].get(f)
            if a is None or b is None or a == 0:
                cur["qoq"][f] = None
                cur["base_sign"][f] = 0
            else:
                cur["base_sign"][f] = 1 if a > 0 else -1
                cur["qoq"][f] = (b - a) / abs(a) * 100.0
        previous = cur
    return out


def _fin_add_percentiles(points: list[dict[str, Any]]) -> None:
    """20 个自然季度暖机、第 21 季起出分位；扩张窗口、平均秩（同自然升序）。"""
    if not points:
        return
    base_q = _quarter_index(_as_date(points[0]["period"]))
    for f in FIN_FIELDS:
        seen: list[float] = []
        first_qpos: int | None = None
        for qp in points:
            qp["percentile"][f] = None
            qp["first_pct_index"].pop(f, None)
            v = qp["values"].get(f)
            if v is None:
                continue
            seen.append(float(v))
            qpos = _quarter_index(_as_date(qp["period"])) - base_q
            if qpos < FIN_WARMUP_QUARTERS or len(seen) < 2:
                continue
            x = seen[-1]
            less = equal = 0
            for y in seen:
                if y < x:
                    less += 1
                elif y == x:
                    equal += 1
            pct = (less + (equal + 1) / 2.0 - 1.0) / (len(seen) - 1.0)
            qp["percentile"][f] = pct
            if first_qpos is None:
                first_qpos = qpos
                qp["first_pct_index"][f] = qpos


def _fin_summaries(points: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """独立 FinSummary：字段默认值与生产 summarize 一致。"""
    out: dict[str, dict[str, Any]] = {}
    for f in FIN_FIELDS:
        s: dict[str, Any] = {
            "field": f, "label": FIN_LABELS[f], "quarters": 0,
            "first_period": None, "last_period": None,
            "latest": None, "latest_pct": None, "latest_qoq": None,
            "latest_base_sign": 0, "latest_qoq_status": "",
            "latest_qoq_marker": "", "latest_prev_period": None,
            "latest_gap_quarters": [], "latest_span_quarters": None,
            "first_pct_quarter": None, "n_percentile": 0,
            "enough_for_percentile": False,
        }
        valid = [qp for qp in points if qp["values"].get(f) is not None]
        if not valid:
            out[f] = s
            continue
        s["quarters"] = len(valid)
        s["first_period"] = valid[0]["period"]
        s["last_period"] = valid[-1]["period"]
        last = valid[-1]
        s["latest"] = last["values"].get(f)
        s["latest_pct"] = last["percentile"].get(f)
        s["latest_qoq"] = last["qoq"].get(f)
        s["latest_base_sign"] = last["base_sign"].get(f, 0)
        s["latest_qoq_status"] = last["qoq_status"]
        s["latest_qoq_marker"] = (last["qoq_marker"]
                                  if s["latest_qoq"] is not None else "")
        s["latest_prev_period"] = last["prev_period"]
        s["latest_gap_quarters"] = list(last["gap_quarters"])
        s["latest_span_quarters"] = last["span_quarters"]
        s["enough_for_percentile"] = s["latest_pct"] is not None
        fis = [qp["first_pct_index"].get(f) for qp in points
               if qp["first_pct_index"].get(f) is not None]
        s["first_pct_quarter"] = (fis[0] + 1) if fis else None
        s["n_percentile"] = sum(1 for qp in points
                                if qp["percentile"].get(f) is not None)
        out[f] = s
    return out


def _anomaly_application_issues(
        anomaly_periods: set[str],
        quarters: Sequence[Mapping[str, Any]]) -> list[str]:
    """核对 G 类异常识别结果确实落到季度骨架（清值、状态、向后传播）。"""
    issues: list[str] = []
    actual_periods = {str(qp.get("period")) for qp in quarters
                      if not qp.get("placeholder")}
    missing = sorted(anomaly_periods - actual_periods)
    if missing:
        issues.append(f"异常期不在季度骨架中: {missing}")
    if anomaly_periods and not actual_periods:
        issues.append("识别到异常期但季度骨架为空")
    first = min(anomaly_periods) if anomaly_periods else None
    for qp in quarters:
        if qp.get("placeholder"):
            continue
        per = str(qp.get("period"))
        vals = qp.get("values") or {}
        is_anom = per in anomaly_periods
        if is_anom:
            if any(vals.get(f) is not None for f in FIN_FIELDS):
                issues.append(f"{per}: 异常期数值未清空")
            if qp.get("qoq_status") != "data_quality_anomaly":
                issues.append(f"{per}: 异常期状态非 data_quality_anomaly")
        elif first is not None and per >= first:
            issues.append(f"{per}: 首个异常期之后的实际期未继续打标")
    return list(dict.fromkeys(issues))


def _fin_equal(field_name: str, expected: Any, got: Any) -> bool:
    if isinstance(expected, list) or isinstance(got, list):
        if not (isinstance(expected, list) and isinstance(got, list)):
            return False
        return [str(x) for x in expected] == [str(x) for x in got]
    if isinstance(expected, bool) or isinstance(got, bool):
        return expected is got
    if field_name in _FIN_FLOAT_FIELDS:
        return _close_num(expected, got, abs_tol=1e-9, rel_tol=1e-9)
    return expected == got


# ------------------------------------------------------------------ 主审计入口
def _finalize(checks: list[dict[str, Any]], items: list[dict[str, Any]],
              details: dict[str, Any]) -> dict[str, Any]:
    counts = {"required": 0, "covered": 0, "unsupported": 0,
              "uncovered": 0, "not_applicable": 0}
    by_domain: dict[str, dict[str, int]] = {}
    for it in items:
        st = it["status"]
        dom = str(it.get("domain") or "general")
        if dom not in by_domain:
            by_domain[dom] = {"required": 0, "covered": 0, "unsupported": 0,
                              "uncovered": 0, "not_applicable": 0}
        if st in ("covered", "unsupported", "uncovered"):
            counts["required"] += 1
            by_domain[dom]["required"] += 1
        counts[st] = counts.get(st, 0) + 1
        by_domain[dom][st] = by_domain[dom].get(st, 0) + 1
    cov_ok = (counts["required"] > 0
              and counts["covered"] == counts["required"]
              and counts["unsupported"] == 0
              and counts["uncovered"] == 0)
    checks.append({
        "id": "single.ext.coverage", "ok": bool(cov_ok), "domain": "coverage",
        "required": counts["required"], "covered": counts["covered"],
        "unsupported": counts["unsupported"], "uncovered": counts["uncovered"],
    })
    coverage = {
        "required": counts["required"], "covered": counts["covered"],
        "unsupported": counts["unsupported"], "uncovered": counts["uncovered"],
        "not_applicable": counts["not_applicable"],
        "items": items, "by_domain": by_domain,
    }
    unsupported = [{"id": it["id"], "domain": it["domain"],
                    "detail": it["detail"]}
                   for it in items if it["status"] == "unsupported"]
    result: dict[str, Any] = {
        "schema": SCHEMA_EXT,
        "ok": bool(checks) and all(bool(c.get("ok")) for c in checks),
        "checks": checks,
        "coverage": coverage,
        "unsupported": unsupported,
    }
    result.update(details)
    return result


def evaluate(inputs: Mapping[str, Any], reported: Mapping[str, Any]) -> dict[str, Any]:
    """由冻结输入独立复算并核对 number_manifest（纯函数，无 IO）。

    返回 ``{"schema": "iia-single-oracle-ext/1", "ok": bool, "checks": [...],
    "coverage": {"required","covered","unsupported","uncovered","items",
    "by_domain"}, "unsupported": [...], "valuation": {...}, "backtest": {...},
    "financial": {...}}``。
    """
    checks: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []
    details: dict[str, Any] = {"valuation": {}, "backtest": {}, "financial": {}}

    def add_check(cid: str, ok: bool, domain: str, **extra: Any) -> None:
        row: dict[str, Any] = {"id": cid, "ok": bool(ok), "domain": domain}
        row.update(extra)
        checks.append(row)

    def add_item(cid: str, domain: str, status: str, detail: str = "") -> None:
        items.append({"id": cid, "domain": domain, "status": status,
                      "detail": detail})

    if not isinstance(inputs, Mapping) or inputs.get("schema") != SCHEMA_INPUTS:
        add_check("single.ext.inputs_schema", False, "inputs",
                  error="冻结输入不是 Mapping 或 schema 不是 " + SCHEMA_INPUTS)
        add_item("oracle.inputs", "inputs", "uncovered", "冻结输入 schema 非法")
        return _finalize(checks, items, details)
    if not isinstance(reported, Mapping):
        reported = {}

    # ---------------- 输入完整性
    input_issues: list[str] = []
    daily = inputs.get("daily")
    if not isinstance(daily, Mapping):
        input_issues.append("daily 不是 mapping")
        daily = {}
    dates = daily.get("dates")
    if not isinstance(dates, list) or not dates:
        input_issues.append("daily.dates 缺失或为空")
        dates = []
    n_days = len(dates)
    parsed_dates: list[dt.date | None] = [_as_date(x) for x in dates]
    if dates and any(d is None for d in parsed_dates):
        input_issues.append("daily.dates 含非法日期")
    if dates and _iso_date(dates[0]) != dates[0]:
        input_issues.append("daily.dates 非 ISO YYYY-MM-DD")
    if all(d is not None for d in parsed_dates):
        if any(parsed_dates[i] >= parsed_dates[i + 1] for i in range(len(parsed_dates) - 1)):
            input_issues.append("daily.dates 非严格升序/含重复")
    for key in _DAILY_KEYS:
        col = daily.get(key)
        if not isinstance(col, list):
            input_issues.append(f"daily.{key} 缺失或不是 list")
            continue
        if len(col) != n_days:
            input_issues.append(f"daily.{key} 长度 {len(col)} != dates {n_days}")
        for i, v in enumerate(col):
            if v is not None and (_finite_number(v) is None
                                  or isinstance(v, bool)):
                input_issues.append(f"daily.{key}[{i}] 非有限数值: {v!r}")
                break
    as_of = _iso_date(inputs.get("as_of"))
    cutoff = _iso_date(inputs.get("cutoff")) or as_of
    if not as_of:
        input_issues.append("as_of 非法")
    elif dates and as_of != dates[-1]:
        input_issues.append(f"as_of {as_of!r} != 日频末日 {dates[-1]!r}")
    if not cutoff or _as_date(cutoff) is None:
        input_issues.append("cutoff 非法")
    elif as_of and cutoff != as_of:
        input_issues.append(f"cutoff {cutoff!r} != as_of {as_of!r}")

    fin_section = inputs.get("financial")
    if not isinstance(fin_section, Mapping):
        input_issues.append("financial 不是 mapping")
        fin_section = {}
    for name_of_list in ("raw_points", "used_points"):
        pts = fin_section.get(name_of_list)
        if not isinstance(pts, list):
            input_issues.append(f"financial.{name_of_list} 缺失或不是 list")
    raw_points_raw = fin_section.get("raw_points") if isinstance(fin_section.get("raw_points"), list) else []
    used_points_raw = fin_section.get("used_points") if isinstance(fin_section.get("used_points"), list) else []
    for name_of_list, plist in (("raw_points", raw_points_raw),
                                ("used_points", used_points_raw)):
        for i, p in enumerate(plist):
            if not isinstance(p, Mapping):
                input_issues.append(f"{name_of_list}[{i}] 不是 mapping")
                break
            if _as_date(p.get("period")) is None or _as_date(p.get("visible_from")) is None:
                input_issues.append(f"{name_of_list}[{i}] period/visible_from 非法")
                break
            for f in FIN_FIELDS:
                v = p.get(f)
                if v is not None and _finite_number(v) is None:
                    input_issues.append(f"{name_of_list}[{i}].{f} 非有限数值")
                    break
    if not isinstance(fin_section.get("gap_results", {}), Mapping):
        input_issues.append("financial.gap_results 不是 mapping")
    if not isinstance(fin_section.get("fin_trimmed", 0), int):
        input_issues.append("financial.fin_trimmed 不是 int")

    bt_params = inputs.get("backtest")
    if not isinstance(bt_params, Mapping):
        input_issues.append("backtest 不是 mapping")
        bt_params = {}
    bt_keys = {"enabled", "display", "bounds", "min_days", "buy_max",
               "sell_min", "metrics", "zone_gate", "strategy"}
    if set(bt_params) != bt_keys:
        missing = sorted(bt_keys - set(bt_params))
        extra = sorted(set(bt_params) - bt_keys)
        input_issues.append(
            f"backtest 键集合必须为生产 schema；缺={missing}，多={extra}")
    # 以下常量由 run.py 固定传入。不得信任可被联合篡改的冻结参数来降低
    # 审计要求：enabled/min_days 决定适用性，bounds/zone/strategy 决定交易。
    if bt_params.get("enabled") is not True:
        input_issues.append("backtest.enabled 必须为生产固定值 True")
    md = bt_params.get("min_days")
    if (isinstance(md, bool) or not isinstance(md, int)
            or md != BT_MIN_DAYS):
        input_issues.append(
            f"backtest.min_days 必须为生产固定值 {BT_MIN_DAYS}: {md!r}")
    bt_metrics = bt_params.get("metrics")
    if (not isinstance(bt_metrics, list)
            or tuple(bt_metrics) != BT_PRODUCTION_METRICS):
        input_issues.append(
            f"backtest.metrics 必须为生产固定值 {list(BT_PRODUCTION_METRICS)}: {bt_metrics!r}")
    bnds = bt_params.get("bounds")
    if not isinstance(bnds, list) or len(bnds) != 4:
        input_issues.append("backtest.bounds 必须是 4 个数")
    else:
        numeric = all(isinstance(x, (int, float)) and not isinstance(x, bool)
                      and math.isfinite(float(x)) for x in bnds)
        if (not numeric
                or tuple(float(x) for x in bnds) != BT_PRODUCTION_BOUNDS):
            input_issues.append(
                f"backtest.bounds 必须为生产固定边界 {list(BT_PRODUCTION_BOUNDS)}: {bnds!r}")
    if bt_params.get("buy_max") is not None or bt_params.get("sell_min") is not None:
        input_issues.append("backtest.buy_max/sell_min 必须为生产固定值 None")
    zg = bt_params.get("zone_gate")
    if not isinstance(zg, Mapping):
        input_issues.append("backtest.zone_gate 不是 mapping")
    else:
        if set(zg) != {"warmup", "low", "high"}:
            input_issues.append(
                f"backtest.zone_gate 键集合必须为 warmup/low/high: {sorted(zg)}")
        warm = zg.get("warmup")
        low = zg.get("low")
        high = zg.get("high")
        zone_ok = (
            isinstance(warm, int) and not isinstance(warm, bool)
            and warm == BT_ZONE_WARMUP
            and isinstance(low, (int, float)) and not isinstance(low, bool)
            and isinstance(high, (int, float)) and not isinstance(high, bool)
            and math.isfinite(float(low)) and math.isfinite(float(high))
            and float(low) == BT_ZONE_LOW and float(high) == BT_ZONE_HIGH
        )
        if not zone_ok:
            input_issues.append(
                "backtest.zone_gate 必须为生产固定值 "
                f"{BT_ZONE_WARMUP}/{BT_ZONE_LOW}/{BT_ZONE_HIGH}: {zg!r}")
    if bt_params.get("strategy") != _default_strategy():
        input_issues.append("backtest.strategy 与生产固定策略说明不一致")

    add_check("single.ext.inputs", not input_issues, "inputs",
              **({"issues": input_issues} if input_issues else {}))
    if input_issues:
        add_item("oracle.inputs", "inputs", "uncovered",
                 "冻结输入结构非法：" + "；".join(input_issues[:3]))
        return _finalize(checks, items, details)
    add_item("oracle.inputs", "inputs", "covered",
             "schema/日频数组/日期升序/财务点/回测参数结构完整")
    details["inputs"] = {
        "schema": inputs.get("schema"), "area": inputs.get("area"),
        "code": inputs.get("code"), "as_of": as_of, "cutoff": cutoff,
        "mode": inputs.get("mode"), "days": n_days,
    }

    # ---------------- 1) 估值：最后有效值 + 完整扩张分位历史
    latest_part = reported.get("latest")
    if not isinstance(latest_part, Mapping):
        latest_part = {}
    pct_rep = latest_part.get("pct")
    if not isinstance(pct_rep, Mapping):
        pct_rep = {}
    digest_rep = latest_part.get("pct_history_sha256")
    if not isinstance(digest_rep, Mapping):
        digest_rep = {}
    val_latest_issues: list[str] = []
    val_hist_issues: list[str] = []
    val_details: dict[str, Any] = {}
    for label, fld in (("PE", "pe"), ("PB", "pb"), ("PS", "ps"),
                       ("DYR", "dyr"), ("cp", "cp")):
        vals = daily.get(fld) or []
        expected = _last_present(vals)
        li = _last_present_index(vals)
        ldate = dates[li] if li is not None and li < len(dates) else None
        val_details.setdefault(label, {})["last_valid"] = expected
        val_details[label]["date"] = ldate
        item_id = f"valuation.latest.{label}"
        if label in VALUATION_METRICS and _finite_number(expected) is None:
            val_latest_issues.append(f"{label}: input_last_valid_missing")
            add_item(item_id, "valuation", "uncovered",
                     f"三项核心估值之一 {label} 无最后有效有限值")
            continue
        if label not in latest_part:
            add_item(item_id, "valuation", "uncovered",
                     "number_manifest.latest 缺该字段")
            val_latest_issues.append(f"{label}: manifest_missing")
            continue
        got = latest_part.get(label)
        if not _close_num(expected, got, abs_tol=1e-9, rel_tol=1e-9):
            val_latest_issues.append(
                f"{label}: reported={got!r} != 最后有效值 {expected!r} (date={ldate})")
            add_item(item_id, "valuation", "uncovered",
                     f"最后有效值不一致（独立值 {expected!r} @ {ldate}）")
        else:
            add_item(item_id, "valuation", "covered",
                     f"最后有效值一致（{label} @ {ldate}）")

    for metric, fld in (("PE", "pe"), ("PB", "pb"), ("PS", "ps")):
        hist = AO.full_valuation_percentiles_missing(daily[fld])
        last_pct = _last_present(hist)
        digest = pct_history_digest(hist)
        val_details[metric]["pct_history"] = {
            "last": last_pct, "digest_sha256": digest,
            "non_null": sum(1 for x in hist if x is not None),
            "points": len(hist),
        }
        pct_item = f"valuation.pct.{metric}"
        if _finite_number(last_pct) is None:
            val_latest_issues.append(f"{metric}.pct: oracle_missing")
            add_item(pct_item, "valuation", "uncovered",
                     "完整扩张历史没有非空有效分位")
        elif metric not in pct_rep:
            add_item(pct_item, "valuation", "uncovered",
                     "number_manifest.latest.pct 缺三项指标之一")
            val_latest_issues.append(f"{metric}.pct: manifest_missing")
        else:
            got = pct_rep.get(metric)
            if not _close_num(last_pct, got, abs_tol=1e-9, rel_tol=0.0):
                val_latest_issues.append(
                    f"{metric}.pct: reported={got!r} != oracle={last_pct!r}")
                add_item(pct_item, "valuation", "uncovered",
                         "最新分位与完整历史末值不一致")
            else:
                add_item(pct_item, "valuation", "covered",
                         f"最新分位=完整扩张历史最后非空值（非空 {val_details[metric]['pct_history']['non_null']}/{len(hist)} 点）")
        hist_item = f"valuation.pct_history.{metric}"
        want = digest_rep.get(metric)
        if not isinstance(want, str) or not want:
            add_item(hist_item, "valuation", "uncovered",
                     "number_manifest.latest.pct_history_sha256 缺该指标")
            val_hist_issues.append(f"{metric}.pct_history: manifest_missing")
        elif want != digest:
            val_hist_issues.append(
                f"{metric}.pct_history: reported_sha256={want!r} != oracle={digest!r}")
            add_item(hist_item, "valuation", "uncovered",
                     "完整分位历史摘要不一致（可能历史被改）")
        else:
            add_item(hist_item, "valuation", "covered",
                     f"完整扩张分位历史 {len(hist)} 点逐日复算摘要一致")

    # DYR：报告未单独发布分位，但适用口径的完整自然序历史仍由 oracle 独立算出。
    dyr_rank = [None if v is None else -float(v) for v in (daily.get("dyr") or [])]
    dyr_hist = natural_percentile_history(dyr_rank)
    dyr_last_pct = _last_present(dyr_hist)
    val_details["DYR"]["pct_history"] = {
        "last": dyr_last_pct, "digest_sha256": pct_history_digest(dyr_hist),
        "non_null": sum(1 for x in dyr_hist if x is not None),
        "points": len(dyr_hist), "order": "natural(-DYR)",
    }
    # 用自然升序的平均秩定义对末个有效点做独立慢算自检，避免该证据项恒 covered。
    last_dyr_idx = _last_present_index(dyr_rank)
    dyr_slow_last: float | None = None
    if (last_dyr_idx is not None
            and last_dyr_idx + 1 >= VALUATION_WINDOW):
        ys = [float(v) for v in dyr_rank[:last_dyr_idx + 1]
              if v is not None]
        if len(ys) >= 2:
            x_last = ys[-1]
            less = sum(1 for y in ys if y < x_last)
            equal = sum(1 for y in ys if y == x_last)
            dyr_slow_last = (
                less + (equal + 1) / 2.0 - 1.0) / (len(ys) - 1.0)
    dyr_history_ok = (
        len(dyr_hist) == n_days
        and _close_num(dyr_last_pct, dyr_slow_last,
                       abs_tol=1e-12, rel_tol=0.0)
    )
    if not dyr_history_ok:
        val_hist_issues.append("DYR.history: 独立慢算自检不一致")
    dyr_item_status = "covered" if dyr_history_ok else "uncovered"
    if "DYR" in pct_rep:
        got = pct_rep.get("DYR")
        if not _close_num(dyr_last_pct, got, abs_tol=1e-9, rel_tol=0.0):
            val_latest_issues.append(
                f"DYR.pct: reported={got!r} != oracle={dyr_last_pct!r}")
            add_item("valuation.pct.DYR", "valuation", "uncovered",
                     "DYR 最新分位（若报告）与自然序完整历史末值不一致")
            dyr_item_status = "uncovered"
        else:
            add_item("valuation.pct.DYR", "valuation", "covered",
                     "DYR 最新分位（若报告）与自然序完整历史末值一致")
    add_item("valuation.pct_history.DYR", "valuation", dyr_item_status,
             "DYR 取负后自然序完整扩张分位历史已独立复算并通过慢算自检"
             if dyr_history_ok else "DYR 历史自检失败")

    add_check("single.ext.valuation.latest", not val_latest_issues, "valuation",
              **({"issues": val_latest_issues} if val_latest_issues else {}))
    add_check("single.ext.valuation.pct_history", not val_hist_issues, "valuation",
              **({"issues": val_hist_issues} if val_hist_issues else {}))
    details["valuation"] = val_details

    # ---------------- 2) 回测：完整状态机重放
    reported_bt = reported.get("backtest")
    if not isinstance(reported_bt, Mapping):
        reported_bt = {}
    metrics = [str(m) for m in bt_metrics]
    # 适用性只由生产固定门槛与交易日数决定，不由冻结输入自报开关决定。
    replayable = n_days >= BT_MIN_DAYS + 1
    bt_details: dict[str, Any] = {}
    details["backtest"] = bt_details

    if replayable:
        expected_set = set(metrics)
        got_set = set(str(k) for k in reported_bt.keys())
        if expected_set == got_set:
            add_item("backtest.applicability", "backtest", "covered",
                     f"报告回测口径与冻结策略一致: {sorted(expected_set)}")
        else:
            add_item("backtest.applicability", "backtest", "uncovered",
                     f"报告回测口径 {sorted(got_set)} != 应产出 {sorted(expected_set)}")
            add_check("single.ext.backtest.applicability", False, "backtest",
                      issues=[f"reported={sorted(got_set)} expected={sorted(expected_set)}"])
        for metric in metrics:
            if metric not in reported_bt:
                for f in BT_FIELDS:
                    add_item(f"backtest.{metric}.{f}", "backtest", "uncovered",
                             "number_manifest.backtest 缺该口径")
                add_check(f"single.ext.backtest.{metric}", False, "backtest",
                          issues=["number_manifest.backtest 缺该口径，无法对账"])
                continue
            try:
                rep = replay_backtest(daily, metric, bt_params)
            except Exception as exc:  # noqa: BLE001
                for f in BT_FIELDS:
                    add_item(f"backtest.{metric}.{f}", "backtest", "unsupported",
                             f"回测重放失败：{type(exc).__name__}: {exc}")
                add_check(f"single.ext.backtest.{metric}", False, "backtest",
                          issues=[f"replay_exception: {type(exc).__name__}: {exc}"])
                continue
            if not rep.get("produced"):
                for f in BT_FIELDS:
                    add_item(f"backtest.{metric}.{f}", "backtest", "unsupported",
                             str(rep.get("reason") or "回测未产出"))
                add_check(f"single.ext.backtest.{metric}", False, "backtest",
                          issues=[str(rep.get("reason") or "回测未产出")])
                continue
            row_rep = reported_bt.get(metric)
            issues: list[str] = []
            if not isinstance(row_rep, Mapping):
                issues.append("reported backtest metric 不是 mapping")
                row_rep = {}
            for f in BT_FIELDS:
                item_id = f"backtest.{metric}.{f}"
                if f not in row_rep:
                    add_item(item_id, "backtest", "uncovered",
                             "number_manifest.backtest 缺该字段")
                    issues.append(f"{f}: manifest_missing")
                    continue
                expected = rep.get(f)
                got = row_rep.get(f)
                if not _close_num(expected, got, abs_tol=1e-7, rel_tol=1e-9):
                    issues.append(f"{f}: reported={got!r} != oracle={expected!r}")
                    add_item(item_id, "backtest", "uncovered",
                             f"独立重放不一致（oracle={expected!r}）")
                else:
                    add_item(item_id, "backtest", "covered", f"独立重放一致（{f}）")
            add_check(f"single.ext.backtest.{metric}", not issues, "backtest",
                      **({"issues": issues} if issues else {}))
            bt_details[metric] = {
                k: rep.get(k) for k in BT_FIELDS
            }
            bt_details[metric].update({
                "flows_count": rep.get("flow_count"),
                "first_buy_date": rep.get("first_buy_date"),
                "last_date": rep.get("last_date"),
                "calendar_days": rep.get("calendar_days"),
                "shares": rep.get("shares"),
                "zero_hold_days": rep.get("zero_hold_days"),
                "p50_blocked": rep.get("p50_blocked"),
                "flows": rep.get("flows"),
            })
        for metric in sorted(got_set - expected_set):
            add_item(f"backtest.{metric}.unexpected", "backtest", "unsupported",
                     "报告出现冻结策略未包含的回测口径，无法独立重放")
        if expected_set == got_set:
            add_check("single.ext.backtest.applicability", True, "backtest")
    else:
        why = f"日频样本 {n_days} 日不足生产固定门槛 {BT_MIN_DAYS + 1} 日"
        if not reported_bt:
            add_item("backtest.applicability", "backtest", "covered",
                     f"{why}；报告 backtest 为空（正确）")
            add_check("single.ext.backtest.applicability", True, "backtest",
                      note=why)
        else:
            add_item("backtest.applicability", "backtest", "uncovered",
                     f"{why}，但报告 backtest 非空: {sorted(reported_bt.keys())}")
            add_check("single.ext.backtest.applicability", False, "backtest",
                      issues=[f"{why} 但报告 backtest 非空: {sorted(reported_bt.keys())}"])
        for metric in metrics:
            for f in BT_FIELDS:
                add_item(f"backtest.{metric}.{f}", "backtest", "not_applicable",
                         why)

    # ---------------- 3) 财务：PIT / 缺口回填 / 异常 / 季度口径 / FinSummary
    fin_issues_pit: list[str] = []
    fin_issues_gap: list[str] = []
    cutoff_iso = cutoff or as_of or ""
    cutoff_d = _as_date(cutoff_iso)
    raw_points = list(raw_points_raw)
    used_points = list(used_points_raw)
    assert cutoff_d is not None
    gap_results = fin_section.get("gap_results") or {}
    fin_issues_gap.extend(_gap_b_envelope_issues(
        area=inputs.get("area"), code=inputs.get("code"),
        subtype=inputs.get("fs_table_type"), cutoff_iso=cutoff_iso,
        gap_results=gap_results))
    expected_points, visible_raw, excluded_raw, _ = _reconstruct_fin_points(
        fin_section, cutoff_iso, area=str(inputs.get("area") or "cn"))
    for p in used_points:
        vd = _as_date(p.get("visible_from"))
        if vd is None or vd > cutoff_d:
            fin_issues_pit.append(
                f"used_point {p.get('period')} visible_from={p.get('visible_from')} > cutoff {cutoff_iso}")
    trimmed = fin_section.get("fin_trimmed", 0)
    if isinstance(trimmed, int) and trimmed != len(excluded_raw):
        fin_issues_pit.append(
            f"fin_trimmed={trimmed} != raw_points 中晚于 cutoff 的条数 {len(excluded_raw)}")
    exp_sorted = sorted(_point_key(p) for p in expected_points)
    used_sorted = sorted(_point_key(p) for p in used_points)
    if exp_sorted != used_sorted:
        exp_set = set(exp_sorted)
        used_set = set(used_sorted)
        missing = sorted(exp_set - used_set)[:3]
        extra = sorted(used_set - exp_set)[:3]
        fin_issues_gap.append(
            f"used_points 与独立重建不一致：expected={len(exp_sorted)} used={len(used_sorted)} "
            f"缺 {len(exp_set - used_set)} 条（如 {missing!r}），多 {len(used_set - exp_set)} 条（如 {extra!r}）")
    pit_ok = not fin_issues_pit
    gap_ok = not fin_issues_gap
    add_check("single.ext.fin.pit", pit_ok, "financial",
              **({"issues": fin_issues_pit} if fin_issues_pit else {}))
    add_item("fin.pit_visibility", "financial",
             "covered" if pit_ok else "uncovered",
             (f"raw={len(raw_points)} 可见={len(visible_raw)} "
              f"剔除={len(excluded_raw)} used={len(used_points)}; cutoff={cutoff_iso}")
             if pit_ok else "PIT 可见性核对失败：" + "；".join(fin_issues_pit[:2]))
    add_check("single.ext.fin.gap_backfill", gap_ok, "financial",
              **({"issues": fin_issues_gap} if fin_issues_gap else {}))
    add_item("fin.gap_backfill", "financial",
             "covered" if gap_ok else "uncovered",
             (f"仅从经白名单/日期/哈希校验的 B 类 usable_rows 重建回填；"
              f"used={len(used_points)} expected={len(expected_points)}")
             if gap_ok else "B 回填/缺口证据核对失败：" + "；".join(fin_issues_gap[:2]))

    anomalies = _detect_anomaly_periods(expected_points)
    anomaly_periods = set(anomalies.keys())
    quarters = _fin_quarter_points(
        expected_points, anomaly_periods,
        gap_results)
    _fin_add_percentiles(quarters)
    expected_summary = _fin_summaries(quarters) if quarters else {}
    anomaly_rule_issues = _anomaly_application_issues(
        anomaly_periods, quarters)
    details["financial"] = {
        "raw_points": len(raw_points), "visible_raw": len(visible_raw),
        "used_points": len(used_points), "expected_points": len(expected_points),
        "anomaly_periods": sorted(anomaly_periods),
        "quarters": len(quarters),
        "summary": expected_summary,
    }

    reported_fin = reported.get("fin")
    fin_map_ok = isinstance(reported_fin, Mapping)
    for fld in FIN_FIELDS:
        expected = expected_summary.get(fld)
        item_issues: list[str] = []
        if expected is None:
            # 该字段无任何有效观测：生产 summarize 仍会返回默认摘要（若 pts 非空）；
            # quarters 为空（无任何财务点）时生产 fin_summary=[]，manifest.fin={}。
            for group, keys in _FIN_COMPARE_GROUPS:
                iid = f"fin.{fld}.{group}"
                if fin_map_ok and fld not in reported_fin:
                    add_item(iid, "financial", "covered",
                             "无有效财务观测/无财务点，报告未输出该字段摘要（正确）")
                else:
                    add_item(iid, "financial", "uncovered",
                             "number_manifest.fin 缺该字段摘要")
                    item_issues.append(f"{group}: manifest field_missing")
            add_check(f"single.ext.fin.{fld}", not item_issues, "financial",
                      **({"issues": item_issues} if item_issues else {}))
            if item_issues:
                anomaly_rule_issues.extend(
                    f"{fld}: {msg}" for msg in item_issues)
            continue
        got_field = reported_fin.get(fld) if fin_map_ok else None
        for group, keys in _FIN_COMPARE_GROUPS:
            iid = f"fin.{fld}.{group}"
            if not isinstance(got_field, Mapping):
                add_item(iid, "financial", "uncovered",
                         "number_manifest.fin 缺该字段摘要")
                item_issues.append(f"{group}: manifest field_missing")
                continue
            missing_keys = [key for key in keys if key not in got_field]
            if missing_keys:
                for key in missing_keys:
                    item_issues.append(f"{key}: manifest_missing")
                add_item(iid, "financial", "uncovered",
                         "number_manifest.fin 缺子键: " + ",".join(missing_keys))
                continue
            group_issues: list[str] = []
            for key in keys:
                exp_v = expected.get(key)
                got_v = got_field.get(key)
                if not _fin_equal(key, exp_v, got_v):
                    group_issues.append(
                        f"{key}: reported={got_v!r} != oracle={exp_v!r}")
            item_issues.extend(group_issues)
            if not group_issues:
                add_item(iid, "financial", "covered",
                         f"独立重建 FinSummary.{group} 全部 {len(keys)} 个子键并核对")
            else:
                add_item(iid, "financial", "uncovered",
                         "；".join(group_issues[:2]))
        add_check(f"single.ext.fin.{fld}", not item_issues, "financial",
                  **({"issues": item_issues} if item_issues else {}))
        if item_issues:
            anomaly_rule_issues.extend(
                f"{fld}: {msg}" for msg in item_issues)

    anomaly_ok = not anomaly_rule_issues
    add_check("single.ext.fin.anomaly_rules", anomaly_ok, "financial",
              **({"issues": anomaly_rule_issues} if anomaly_rule_issues else {}))
    add_item("fin.anomaly_rules", "financial",
             "covered" if anomaly_ok else "uncovered",
             (f"独立识别异常期 {sorted(anomaly_periods)}（三指标同相邻期>50%下滑；"
              "首异常起向后打标）且财务摘要核对反映该规则")
             if anomaly_ok else "异常规则应用或摘要核对失败：" + "；".join(anomaly_rule_issues[:2]))
    return _finalize(checks, items, details)
