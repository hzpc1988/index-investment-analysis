#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v3.0 独立审计 oracle 的纯函数层。

本模块只依赖 Python 标准库与独立 oracle :mod:`calc_oracle`；不导入任何生产
取数、归一化、统计、计算或渲染模块，不做 IO、不联网。它提供审计器对生产
关键值做独立复算所需的纯函数，并把 ``results.json`` 中冻结的
``oracle_inputs`` 证据原样适配给 ``calc_oracle`` 的冻结真值表。

口径来源（这里是独立复算，不调用生产实现）：

* :func:`latest_valuation_percentile` —— ``stats/percentile.py`` 的PC估值排序
  （非负在前、负值在后）、平均秩、100 点暖机、扩张窗口；
* :func:`xirr` —— ``stats/backtest.py::_xirr`` 的区间二分法；
* :func:`same_start_buy_hold` —— ``stats/backtest.py`` 的 ``bh_same_start``；
* :func:`annualized_return` —— ``report_backtest.annualized_return``
  （365 日/年）；
* :func:`close_enough` —— 方案 §8.3 的数值容差比较；
* :func:`quarter_index` —— 自然季度序号；
* C5 / ETF 适配器 —— 只校验证据结构并交给 ``calc_oracle``，不重复业务判断。
"""
from __future__ import annotations

import bisect
import datetime as dt
import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

import calc_oracle

__all__ = [
    "VALUATION_WINDOW",
    "C5_EVIDENCE_FIELDS",
    "latest_valuation_percentile",
    "latest_valuation_percentile_missing",
    "latest_available_valuation_percentile_missing",
    "xirr",
    "same_start_buy_hold",
    "annualized_return",
    "close_enough",
    "quarter_index",
    "derive_c5_oracle_state",
    "evaluate_c5_from_evidence",
    "evaluate_etf_from_evidence",
]


#: 与 ``stats.percentile.WINDOW`` 一致的暖机门槛：第 100 个点才出第一个分位。
VALUATION_WINDOW = 100

#: ``c6.oracle_inputs`` 的冻结字段集（缺任何一项都视为证据不完整）。
C5_EVIDENCE_FIELDS: tuple[str, ...] = (
    "g_anomaly",
    "insufficient_periods",
    "confirmed_decline",
    "missing_fields",
    "period_gap",
    "gap_states",
)

_C5_BOOL_FIELDS = (
    "g_anomaly",
    "insufficient_periods",
    "confirmed_decline",
    "missing_fields",
)

_ETF_EVIDENCE_FIELDS = ("code", "raw_wan", "nav", "other_checks")
_ETF_OPTIONAL_EVIDENCE_FIELDS = (
    "fee_pct", "fee_comparable", "premium_abs", "premium_basis", "amount_avg_20d",
    "shares_date", "nav_date", "trade_date",
    "size_window_valid",
)

_XIRR_LOW = -0.9999
_XIRR_HIGH = 10.0
_XIRR_MAX_ITER = 200
_XIRR_NPV_TOL = 1e-9


def latest_valuation_percentile(values: Sequence[float]) -> float | None:
    """返回扩张窗口序列最后一个点的估值分位（0–1 小数域）。

    与 ``stats/percentile.py::valuation_percentile_inc`` 同口径：

* PC估值排序 ``key = (x < 0, x)``：非负值在前、负值在后，同号内升序
      （即 ``5 < 10 < -20 < -5``）；
    * 并列取平均秩：并列值占据 ``less+1 … less+equal``，秩为
      ``less + (equal + 1) / 2``；
    * ``pct = (rank - 1) / (n - 1)``，其中 ``n = len(values)``；
    * 前 99 个点不出分位（``n < 100`` 或空序列返回 ``None``）；满 100 点后
      是**扩张窗口**（使用序列全部点到当前点），不是只保留最近 100 个的
      滚动窗口。

    任一元素为 ``None``、NaN 或 0、或 ``values`` 本身为 ``None`` 时抛
    ``ValueError``（先逐项校验，短序列里的坏数据也不静默当作 ``None``）。
    PE/PB/PS 倍数为 0 无定义（无法计算），不得排最低；缺失感知路径
    ``latest_valuation_percentile_missing`` 才把 0 当缺失跳过。

    独立实现：排序后的 ``(x < 0, x)`` 键列表 + ``bisect`` 找并列区间。
    """
    if values is None:
        raise ValueError("values 不能为 None；估值分位不接受缺失序列")
    xs: list[float] = []
    for index, value in enumerate(values):
        if value is None:
            raise ValueError(
                f"values[{index}] 是 None；估值分位不接受缺失值")
        x = float(value)
        if math.isnan(x):
            raise ValueError(
                f"values[{index}] 是 NaN；估值分位不接受缺失值")
        if x == 0.0:
            raise ValueError(
                f"values[{index}] 是 0；PE/PB/PS 倍数为 0 无定义（无法计算）")
        xs.append(x)

    n = len(xs)
    if n < VALUATION_WINDOW:
        return None

    ordered = sorted((x < 0.0, x) for x in xs)
    last = xs[-1]
    key = (last < 0.0, last)
    lo = bisect.bisect_left(ordered, key)
    hi = bisect.bisect_right(ordered, key)
    rank = (lo + 1 + hi) / 2.0
    return (rank - 1.0) / (n - 1.0)


def latest_valuation_percentile_missing(values: Sequence[float | None]) -> float | None:
    """缺失不填充的扩张分位最后值；与 ``expanding_percentiles_missing`` 同口径。

    暖机按原始交易日位置（第 100 个交易日才出分位）；缺失日不进入排序，
    也不前填/后填。最后一点缺失或尚未满 100 个交易日返回 None。
    """
    if values is None:
        raise ValueError("values 不能为 None")
    ordered: list[tuple[bool, float]] = []
    result: float | None = None
    for day, value in enumerate(values):
        if value is None:
            result = None
            continue
        x = float(value)
        if math.isnan(x):
            raise ValueError(f"values[{day}] 是 NaN；估值分位不接受缺失值")
        if x == 0.0:
            result = None
            continue
        key = (x < 0.0, x)
        bisect.insort_left(ordered, key)
        n = len(ordered)
        if day + 1 < VALUATION_WINDOW or n < 2:
            result = None
            continue
        lo = bisect.bisect_left(ordered, key)
        hi = bisect.bisect_right(ordered, key)
        rank = (lo + 1 + hi) / 2.0
        result = (rank - 1.0) / (n - 1.0)
    return result


def latest_available_valuation_percentile_missing(
        values: Sequence[float | None]) -> float | None:
    """返回缺失不填充扩张分位序列中最后一个非 None 值（单指数报告口径）。"""
    if values is None:
        raise ValueError("values 不能为 None")
    ordered: list[tuple[bool, float]] = []
    result: float | None = None
    for day, value in enumerate(values):
        if value is None:
            continue
        x = float(value)
        if math.isnan(x):
            raise ValueError(f"values[{day}] 是 NaN；估值分位不接受缺失值")
        if x == 0.0:
            continue
        key = (x < 0.0, x)
        bisect.insort_left(ordered, key)
        n = len(ordered)
        if day + 1 < VALUATION_WINDOW or n < 2:
            continue
        lo = bisect.bisect_left(ordered, key)
        hi = bisect.bisect_right(ordered, key)
        rank = (lo + 1 + hi) / 2.0
        result = (rank - 1.0) / (n - 1.0)
    return result


def full_valuation_percentiles_missing(values: Sequence[float | None]) -> list[float | None]:
    """v460 P1a：独立复算整条扩张窗口分位历史（逐日，不是只取末值）。

    与 ``full_valuation_percentiles_missing`` 同口径（生产实现为
    ``stats.percentile.expanding_percentiles_missing``）：按交易日位置暖机 100 日，
    缺失日输出 None 且不进入排序，不填充未来值；并列取平均秩。
    返回与输入等长的 list；任何 NaN/非法值直接抛 ValueError。
    """
    if values is None:
        raise ValueError("values 不能为 None")
    out: list[float | None] = []
    ordered: list[tuple[bool, float]] = []
    for day, value in enumerate(values):
        if value is None:
            out.append(None)
            continue
        x = float(value)
        if math.isnan(x):
            raise ValueError(f"values[{day}] 是 NaN")
        if x == 0.0:
            out.append(None)
            continue
        key = (x < 0.0, x)
        bisect.insort_left(ordered, key)
        n = len(ordered)
        if day + 1 < VALUATION_WINDOW or n < 2:
            out.append(None)
            continue
        lo = bisect.bisect_left(ordered, key)
        hi = bisect.bisect_right(ordered, key)
        rank = (lo + 1 + hi) / 2.0
        out.append((rank - 1.0) / (n - 1.0))
    return out


def xirr(flows: Iterable[tuple[dt.date, float]]) -> float | None:
    """按日期顺序的资金流求年化内部收益率（与 ``stats/backtest.py::_xirr`` 同语义）。

    ``NPV(rate) = Σ f / (1 + rate) ** ((d - d0).days / 365.0)``，其中 ``d0``
    是第一笔资金流的日期（不是今天）。空输入或全部资金流同号（含全 0）返回
    ``None``；在区间 ``[-0.9999, 10.0]`` 两端 NPV 同号（乘积 > 0）返回
    ``None``；否则二分最多 200 次，某次 ``|NPV(mid)| < 1e-9`` 立即返回
    ``mid``，迭代结束返回最终中点。输入应为 ``(datetime.date, float)`` 的
    可迭代对象，且已按日期升序排列（本函数不重排、不校验顺序）。
    """
    items = list(flows)
    if not items:
        return None
    d0 = items[0][0]
    if all(f >= 0 for _, f in items) or all(f <= 0 for _, f in items):
        return None

    def npv(rate: float) -> float:
        return sum(
            f / (1.0 + rate) ** ((d - d0).days / 365.0) for d, f in items
        )

    lo, hi = _XIRR_LOW, _XIRR_HIGH
    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo * f_hi > 0:
        return None
    for _ in range(_XIRR_MAX_ITER):
        mid = (lo + hi) / 2.0
        f_mid = npv(mid)
        if abs(f_mid) < _XIRR_NPV_TOL:
            return mid
        if f_lo * f_mid < 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2.0


def same_start_buy_hold(
    last_price: float | None, first_buy_price: float | None
) -> float | None:
    """同起始买入持有累计收益 ``last_price / first_buy_price - 1``。

    与 ``stats/backtest.py`` 的 ``bh_same_start = p1 / 首笔买入日点位 - 1``
    同式。任一价格缺失（``None``）、非有限或非正数返回 ``None``；不把 0
    或负数当价格参与除法。
    """
    if last_price is None or first_buy_price is None:
        return None
    last = float(last_price)
    first = float(first_buy_price)
    if not (math.isfinite(last) and math.isfinite(first)):
        return None
    if last <= 0.0 or first <= 0.0:
        return None
    return last / first - 1.0


def annualized_return(cum: float | None, calendar_days: int) -> float | None:
    """累计收益 → 年化收益（365 日/年），语义同 ``report_backtest.annualized_return``。

    ``calendar_days`` 必须是自然日跨度（不是交易日数）。累计收益 ``cum``
    缺失、``calendar_days <= 0`` 或 ``cum <= -1.0`` 返回 ``None``；否则
    ``(1 + cum) ** (365.0 / calendar_days) - 1``。
    """
    if cum is None or calendar_days <= 0 or cum <= -1.0:
        return None
    return (1.0 + cum) ** (365.0 / calendar_days) - 1.0


def close_enough(
    a: float | None,
    b: float | None,
    *,
    abs_tol: float = 1e-6,
    rel_tol: float = 1e-6,
) -> bool:
    """按方案 §8.3 的容差比较两个数是否“够接近”。

    * 两者都为 ``None`` → ``True``；仅一个为 ``None`` → ``False``；
    * 任一为 NaN / +Inf / -Inf → ``False``（包括 ``inf`` 与 ``inf`` 比较）；
    * 其余使用 ``math.isclose``：``|a - b| <= max(rel_tol * max(|a|, |b|),
      abs_tol)``，默认 ``abs_tol = rel_tol = 1e-6``。

    方案 §8.3 的专用调用方式：

    * 分位（``abs <= 1e-9``）：``close_enough(a, b, abs_tol=1e-9, rel_tol=0.0)``；
    * 财务比率（``rel <= 1e-9``）：``close_enough(a, b, abs_tol=0.0, rel_tol=1e-9)``。
    """
    if a is None or b is None:
        return a is None and b is None
    fa = float(a)
    fb = float(b)
    if not (math.isfinite(fa) and math.isfinite(fb)):
        return False
    return math.isclose(fa, fb, rel_tol=rel_tol, abs_tol=abs_tol)


def quarter_index(period: str) -> int:
    """ISO 报告期日期（``YYYY-MM-DD``）→ 自然季度序号 ``year*4 + (month-1)//3``。

    例如 ``2024-03-31`` → ``2024*4``，``2024-04-01`` → ``2024*4 + 1``。
    非字符串抛 ``TypeError``；不是合法 ISO 日期抛 ``ValueError``。
    """
    if not isinstance(period, str):
        raise TypeError("period 必须是 ISO 日期字符串")
    try:
        day = dt.date.fromisoformat(period)
    except ValueError as exc:
        raise ValueError(f"period 不是合法 ISO 日期：{period!r}") from exc
    return day.year * 4 + (day.month - 1) // 3


def _c5_oracle_inputs(c6: Mapping[str, Any]) -> Mapping[str, Any]:
    """取出并校验 ``c6.oracle_inputs``；只做结构与类型校验，不解读业务。"""
    if not isinstance(c6, Mapping):
        raise TypeError("c6 必须是 Mapping（results.json 的一行 c6 对象）")
    if "oracle_inputs" not in c6:
        raise ValueError("c6 缺少 oracle_inputs 证据，无法独立复算 C5")
    evidence = c6["oracle_inputs"]
    if not isinstance(evidence, Mapping):
        raise ValueError("c6.oracle_inputs 必须是 Mapping")
    missing = [name for name in C5_EVIDENCE_FIELDS if name not in evidence]
    if missing:
        raise ValueError(
            "c6.oracle_inputs 缺少字段：" + "、".join(missing))
    for name in _C5_BOOL_FIELDS:
        if not isinstance(evidence[name], bool):
            raise ValueError(f"c6.oracle_inputs.{name} 必须是 bool")
    period_gap = evidence["period_gap"]
    if isinstance(period_gap, bool) or not isinstance(period_gap, int):
        raise ValueError("c6.oracle_inputs.period_gap 必须是 int")
    gap_states = evidence["gap_states"]
    if not isinstance(gap_states, (list, tuple)):
        raise ValueError("c6.oracle_inputs.gap_states 必须是 list[str]")
    if any(not isinstance(state, str) for state in gap_states):
        raise ValueError("c6.oracle_inputs.gap_states 每项必须是 str")
    return evidence


def derive_c5_oracle_state(c6: Mapping[str, Any]) -> dict[str, Any]:
    """校验 ``c6.oracle_inputs`` 并返回 ``calc_oracle.C5State`` 的 6 个关键字参数。

    输入是 ``results.json`` 里的一行 c6 对象，必须包含（v3.0 起生产写入的）
    ``oracle_inputs``::

        {
            "g_anomaly": bool,
            "insufficient_periods": bool,
            "confirmed_decline": bool,
            "missing_fields": bool,
            "period_gap": int,
            "gap_states": list[str],
        }

    只校验类型并原样抽取为 ``C5State`` 参数：``period_gap`` → ``quarter_gap``，
    ``gap_states`` → tuple，其余同名传递（含 ``insufficient_periods``）。
    不重做任何业务判断；``quarter_gap >= 1``、``len(gap_states) ==
    quarter_gap - 1`` 等结构约束由 ``C5State`` 自己校验。缺字段或类型不符
    抛 ``ValueError``；``c6`` 非 Mapping 抛 ``TypeError``。
    """
    evidence = _c5_oracle_inputs(c6)
    gap_pending = evidence.get("gap_pending", False)
    if not isinstance(gap_pending, bool):
        raise ValueError("c6.oracle_inputs.gap_pending 必须是 bool")
    missing_equity = evidence.get("missing_parent_equity", False)
    if not isinstance(missing_equity, bool):
        raise ValueError("c6.oracle_inputs.missing_parent_equity 必须是 bool")
    out = {
        "g_anomaly": evidence["g_anomaly"],
        "insufficient_periods": evidence["insufficient_periods"],
        "gap_pending": gap_pending,
        "quarter_gap": evidence["period_gap"],
        "gap_states": tuple(evidence["gap_states"]),
        "confirmed_decline": evidence["confirmed_decline"],
        "missing_fields": evidence["missing_fields"],
    }
    if missing_equity:
        out["missing_parent_equity"] = True
    return out


def evaluate_c5_from_evidence(c6: Mapping[str, Any]) -> calc_oracle.C5Expectation:
    """从 c6 冻结证据构造 ``C5State``，直接返回 ``calc_oracle.evaluate_c5`` 的期望。"""
    state = calc_oracle.C5State(**derive_c5_oracle_state(c6))
    return calc_oracle.evaluate_c5(state)


def evaluate_etf_from_evidence(
    candidates: Iterable[Mapping[str, Any]],
    *,
    list_confirmed: bool = True,
) -> calc_oracle.EtfDecision:
    """把 ETF 候选证据交给 ``calc_oracle.decide_etf`` 并原样返回其决策。

    每项必须是含 ``code, raw_wan, nav, other_checks`` 的 mapping；缺字段抛
    ``ValueError``。只把四个证据字段及同口径同日比较字段传入 ``calc_oracle``；
    ``raw_wan`` / ``nav`` 不做任何转换，仍由 ``calc_oracle`` 按原始类型
    （str / int / Decimal）做精确比较，float 会被 ``calc_oracle`` 拒绝。
    ``list_confirmed`` 由调用方按冻结的名单完整性证据传入；缺省 True。
    """
    rows: list[dict[str, Any]] = []
    for index, candidate in enumerate(candidates):
        if not isinstance(candidate, Mapping):
            raise ValueError(f"candidates[{index}] 必须是 Mapping")
        missing = [name for name in _ETF_EVIDENCE_FIELDS if name not in candidate]
        if missing:
            raise ValueError(
                f"candidates[{index}] 缺少字段：" + "、".join(missing))
        row = {name: candidate[name] for name in _ETF_EVIDENCE_FIELDS}
        for name in _ETF_OPTIONAL_EVIDENCE_FIELDS:
            if name in candidate:
                row[name] = candidate[name]
        rows.append(row)
    return calc_oracle.decide_etf(rows, list_confirmed=list_confirmed)
