#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第二套不共用生产代码的验算程序（唯一一份）。

用途：发布/验收/显式审计时独立复算；不参与生成报告，不导入生产
``stats.percentile``、``calc_oracle`` 或 ``screen``。

- 扩张分位：用坐标压缩 + Fenwick 树计数（生产用有序列表 + bisect），
  算法和数据结构不同，用于抓同源实现看不出的错。
- ETF 资格/择优：按附录 E.3.6 规则独立实现，返回自有结果对象。
- 条件5（内部字段 c6）：按冻结优先级独立判定，不调用生产判定。
"""
from __future__ import annotations

import functools
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any

__all__ = [
    "ReferenceInputError",
    "WINDOW",
    "expanding_percentiles_missing",
    "etf_size_yuan",
    "classify_etf_candidate",
    "EtfDecision",
    "decide_etf",
    "compare_etf_tie",
    "C5Result",
    "evaluate_c5",
    "STATUS_PASS",
    "STATUS_UNJUDGED",
    "STATUS_REJECT",
    "STATUS_REJECTED",
    "ETF_PASS_PROVEN",
    "ETF_PASS_UNPROVEN",
    "ETF_UNJUDGED_EMPTY",
    "ETF_UNJUDGED_UNKNOWN",
    "ETF_UNJUDGED_LIST_UNCONFIRMED",
    "ETF_REJECT_ALL",
    "C5_REASON_ANOMALY",
    "C5_REASON_GAP_OVER_12M",
    "C5_REASON_CORE_UNAVAILABLE",
    "C5_REASON_GAP_UNVERIFIED",
    "C5_REASON_DECLINE",
    "C5_REASON_RECORD_UNUSABLE",
    "C5_REASON_FIELD_MISSING",
    "C5_REASON_MISSING_PARENT_EQUITY",
    "C5_REASON_INSUFFICIENT_PERIODS",
    "C5_REASON_GAP_PENDING",
]

WINDOW = 100
ETF_MIN_YUAN = Decimal("200000000")

STATUS_PASS = "pass"
STATUS_UNJUDGED = "unjudged"
STATUS_REJECT = "reject"
STATUS_REJECTED = "rejected"

ETF_PASS_PROVEN = "qualified_max_proven"
ETF_PASS_UNPROVEN = "qualified_max_unproven"
ETF_UNJUDGED_EMPTY = "no_candidates"
ETF_UNJUDGED_UNKNOWN = "no_qualified_with_unknown"
ETF_UNJUDGED_LIST_UNCONFIRMED = "list_unconfirmed"
ETF_REJECT_ALL = "all_disqualified"

C5_REASON_ANOMALY = "财务数据异常待核"
C5_REASON_GAP_OVER_12M = "跨报告期超过12个月"
C5_REASON_CORE_UNAVAILABLE = "核心定期报告期不可得"
C5_REASON_GAP_UNVERIFIED = "季度数据缺失未核实"
C5_REASON_DECLINE = "条件5_财务未上升"
C5_REASON_RECORD_UNUSABLE = "理杏仁季度记录字段缺失/不可用"
C5_REASON_FIELD_MISSING = "财务字段缺失"
C5_REASON_MISSING_PARENT_EQUITY = "缺财报权益字段"
C5_REASON_INSUFFICIENT_PERIODS = "财务报告不足两期"
C5_REASON_GAP_PENDING = "季度缺口待核查"


class ReferenceInputError(ValueError):
    """第二套验算程序无法安全解释输入。"""


# ---------------------------------------------------------------- 扩张分位
def expanding_percentiles_missing(
        values: Sequence[float | None], *, warmup: int = WINDOW
) -> list[float | None]:
    """扩张分位：PC 排序、平均秩、累计有效观测暖机、缺失/0 不参与。"""
    if values is None:
        raise ReferenceInputError("values 不能为 None")
    if isinstance(warmup, bool) or not isinstance(warmup, int) or warmup < 2:
        raise ReferenceInputError("warmup 必须是 >=2 的整数")
    clean: list[float | None] = []
    for day, value in enumerate(values):
        if value is None:
            clean.append(None)
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
            raise ReferenceInputError(f"values[{day}] 非数字：{value!r}")
        x = float(value)
        if not math.isfinite(x):
            raise ReferenceInputError(f"values[{day}] 不是有限数：{value!r}")
        clean.append(None if x == 0.0 else x)
    keys = sorted({(x < 0.0, x) for x in clean if x is not None})
    pos = {k: i + 1 for i, k in enumerate(keys)}
    size = len(keys)
    tree = [0] * (size + 1)

    def add(i: int) -> None:
        while i <= size:
            tree[i] += 1
            i += i & -i

    def prefix(i: int) -> int:
        total = 0
        while i > 0:
            total += tree[i]
            i -= i & -i
        return total

    out: list[float | None] = []
    n = 0
    for x in clean:
        if x is None:
            out.append(None)
            continue
        i = pos[(x < 0.0, x)]
        add(i)
        n += 1
        if n < warmup:
            out.append(None)
            continue
        less = prefix(i - 1)
        equal = prefix(i) - less
        rank = (less + 1 + less + equal) / 2.0
        out.append((rank - 1.0) / (n - 1.0))
    return out


def natural_percentile_history(values: Sequence[float | None], *,
                               window: int = WINDOW) -> list[float | None]:
    """自然升序的完整扩张分位历史（按交易日位置暖机；DYR 路径）。

    与 PC 估值路径不同：不跳过 0、不按有效观测数暖机，而是第 window 个
    交易日才出首个分位；缺失日保留 None。仍用 Fenwick 树计数实现。
    """
    clean: list[float | None] = []
    for day, value in enumerate(values):
        if value is None:
            clean.append(None)
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
            raise ReferenceInputError(f"values[{day}] 非有限数值：{value!r}")
        x = float(value)
        if not math.isfinite(x):
            raise ReferenceInputError(f"values[{day}] 非有限数值：{value!r}")
        clean.append(x)
    keys = sorted({x for x in clean if x is not None})
    pos = {k: i + 1 for i, k in enumerate(keys)}
    size = len(keys)
    tree = [0] * (size + 1)

    def add(i: int) -> None:
        while i <= size:
            tree[i] += 1
            i += i & -i

    def prefix(i: int) -> int:
        total = 0
        while i > 0:
            total += tree[i]
            i -= i & -i
        return total

    out: list[float | None] = []
    n = 0
    for day, x in enumerate(clean):
        if x is None:
            out.append(None)
            continue
        i = pos[x]
        add(i)
        n += 1
        if day + 1 < window or n < 2:
            out.append(None)
            continue
        less = prefix(i - 1)
        equal = prefix(i) - less
        rank = (less + 1 + less + equal) / 2.0
        out.append((rank - 1.0) / (n - 1.0))
    return out


# ---------------------------------------------------------------- 数值转换
def _dec(value: Any, *, name: str) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float):
        raise TypeError(f"{name} 不接受 float，只能传 Decimal/str/int")
    if isinstance(value, Decimal):
        d = value
    elif isinstance(value, int):
        d = Decimal(value)
    elif isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text:
            return None
        try:
            d = Decimal(text)
        except InvalidOperation:
            return None
    else:
        raise TypeError(f"{name} 类型不支持：{type(value).__name__}")
    return d if d.is_finite() else None


def etf_size_yuan(raw_wan: Any, nav: Any) -> Decimal | None:
    raw = _dec(raw_wan, name="raw_wan")
    unit = _dec(nav, name="nav")
    if raw is None or unit is None or raw <= 0 or unit <= 0:
        return None
    digits = len(raw.as_tuple().digits) + len(unit.as_tuple().digits) + 16
    with localcontext() as ctx:
        ctx.prec = max(32, digits)
        return raw * Decimal(10000) * unit


def _check_other(value: Any) -> str:
    if value not in ("pass", "unknown", "fail"):
        raise ReferenceInputError(f"other_checks 非法：{value!r}")
    return str(value)


def classify_etf_candidate(raw_wan: Any, nav: Any, *, other_checks: str = "pass",
                           size_window_valid: bool = True) -> tuple[str, Decimal | None]:
    _check_other(other_checks)
    if not isinstance(size_window_valid, bool):
        raise TypeError("size_window_valid 必须是 bool")
    size = etf_size_yuan(raw_wan, nav)
    if other_checks == "fail":
        return "disqualified", size
    if size_window_valid and size is not None and size <= ETF_MIN_YUAN:
        return "disqualified", size
    if size is None:
        return "unknown", None
    if other_checks == "unknown":
        return "unknown", size
    return "qualified", size


@dataclass(frozen=True)
class EtfDecision:
    status: str
    reason: str
    selected_code: str | None = None
    size_yuan: Decimal | None = None
    size_max_proven: bool = False
    qualified_codes: tuple[str, ...] = ()
    unknown_codes: tuple[str, ...] = ()
    disqualified_codes: tuple[str, ...] = ()
    threats: tuple[str, ...] = ()


def _same_size_dates(ta: Mapping[str, Any], tb: Mapping[str, Any]) -> bool:
    return bool(ta.get("shares_date") and ta.get("nav_date")
                and ta.get("shares_date") == tb.get("shares_date")
                and ta.get("nav_date") == tb.get("nav_date"))


def compare_etf_tie(sa: Decimal | None, ta: Mapping[str, Any], code_a: str,
                    sb: Decimal | None, tb: Mapping[str, Any], code_b: str) -> int:
    """按附录 E.3.6 比较两个合格候选；返回 -1/0/1（a 在 b 前为 -1）。"""
    if sa != sb:
        if sa is None:
            return 1
        if sb is None:
            return -1
        return -1 if sa > sb else 1
    code_cmp = (code_a > code_b) - (code_a < code_b)
    if not _same_size_dates(ta, tb):
        return code_cmp
    if not (ta.get("fee_ok") and tb.get("fee_ok")):
        return code_cmp
    fa, fb = ta.get("fee"), tb.get("fee")
    if ta.get("fee_ok") and tb.get("fee_ok") and fa is not None and fb is not None and fa != fb:
        return -1 if fa < fb else 1
    if not (ta.get("trade_date") and ta.get("trade_date") == tb.get("trade_date")
            and ta.get("nav_date") == tb.get("nav_date")
            and ta.get("premium_abs") is not None and tb.get("premium_abs") is not None):
        return code_cmp
    pa, pb = ta.get("premium_abs"), tb.get("premium_abs")
    if (ta.get("premium_basis") == tb.get("premium_basis")
            and pa is not None and pb is not None and pa != pb):
        return -1 if pa < pb else 1
    if not (ta.get("trade_date") and ta.get("trade_date") == tb.get("trade_date")
            and ta.get("amount_avg_20d") is not None and tb.get("amount_avg_20d") is not None):
        return code_cmp
    aa, ab = ta.get("amount_avg_20d"), tb.get("amount_avg_20d")
    if aa is not None and ab is not None and aa != ab:
        return -1 if aa > ab else 1
    return code_cmp


def _tie_of(c: Mapping[str, Any]) -> dict[str, Any]:
    fee_ok = bool(c.get("fee_comparable") is True)
    fee = _dec(c.get("fee_pct"), name="fee_pct") if fee_ok else None
    premium = _dec(c.get("premium_abs"), name="premium_abs")
    if premium is not None:
        premium = abs(premium)
    return {
        "fee_ok": bool(fee_ok and fee is not None),
        "fee": fee if fee_ok else None,
        "premium_abs": premium,
        "premium_basis": str(c.get("premium_basis") or ""),
        "amount_avg_20d": _dec(c.get("amount_avg_20d"), name="amount_avg_20d"),
        "shares_date": str(c.get("shares_date") or ""),
        "nav_date": str(c.get("nav_date") or ""),
        "trade_date": str(c.get("trade_date") or ""),
    }


def decide_etf(candidates: Iterable[Mapping[str, Any]], *,
               list_confirmed: bool = True) -> EtfDecision:
    if not isinstance(list_confirmed, bool):
        raise TypeError("list_confirmed 必须是 bool")
    rows = list(candidates)
    if not rows:
        return EtfDecision(STATUS_UNJUDGED, ETF_UNJUDGED_EMPTY)
    seen: set[str] = set()
    qualified: list[tuple[str, Decimal, dict[str, Any]]] = []
    unknown: list[tuple[str, Decimal | None, dict[str, Any]]] = []
    disqualified: list[str] = []
    for index, c in enumerate(rows):
        if not isinstance(c, Mapping):
            raise ReferenceInputError(f"candidates[{index}] 必须是 Mapping")
        code = c.get("code")
        if not isinstance(code, str) or not code.strip() or code != code.strip():
            raise ReferenceInputError(f"candidates[{index}].code 非法：{code!r}")
        if code in seen:
            raise ReferenceInputError(f"ETF 候选代码重复：{code}")
        seen.add(code)
        tie = _tie_of(c)
        if not isinstance(c.get("fee_comparable", False), bool):
            raise TypeError("fee_comparable 必须是 bool")
        if not isinstance(c.get("premium_basis", ""), str):
            raise TypeError("premium_basis 必须是 str")
        for _dn in ("shares_date", "nav_date", "trade_date"):
            if not isinstance(c.get(_dn, ""), str):
                raise TypeError(f"{_dn} 必须是 str")
        state, size = classify_etf_candidate(
            c.get("raw_wan"), c.get("nav"),
            other_checks=_check_other(c.get("other_checks", "pass")),
            size_window_valid=c.get("size_window_valid", True))
        if state == "qualified":
            assert size is not None
            qualified.append((code, size, tie))
        elif state == "unknown":
            unknown.append((code, size, tie))
        else:
            disqualified.append(code)

    # 插入排序（候选量小），与生产 cmp_to_key+sorted 写法不同。
    ordered: list[tuple[str, Decimal, dict[str, Any]]] = []
    for item in qualified:
        pos = 0
        while pos < len(ordered):
            other = ordered[pos]
            cmp = compare_etf_tie(item[1], item[2], item[0],
                                  other[1], other[2], other[0])
            if cmp < 0:
                break
            pos += 1
        ordered.insert(pos, item)

    q_codes = tuple(x[0] for x in ordered)
    u_codes = tuple(sorted(x[0] for x in unknown))
    d_codes = tuple(sorted(disqualified))
    if ordered:
        best_code, best_size, best_tie = ordered[0]
        threats: list[str] = []
        for code, size, tie in unknown:
            if size is None:
                threats.append(code)
            elif size < best_size:
                if not _same_size_dates(tie, best_tie):
                    threats.append(code)
            else:
                threats.append(code)
        threats_t = tuple(sorted(threats))
        proven = list_confirmed and not threats_t
        return EtfDecision(
            status=STATUS_PASS,
            reason=ETF_PASS_PROVEN if proven else ETF_PASS_UNPROVEN,
            selected_code=best_code,
            size_yuan=best_size,
            size_max_proven=proven,
            qualified_codes=q_codes,
            unknown_codes=u_codes,
            disqualified_codes=d_codes,
            threats=threats_t,
        )
    if unknown:
        return EtfDecision(STATUS_UNJUDGED, ETF_UNJUDGED_UNKNOWN,
                           qualified_codes=q_codes, unknown_codes=u_codes,
                           disqualified_codes=d_codes)
    if not list_confirmed:
        return EtfDecision(STATUS_UNJUDGED, ETF_UNJUDGED_LIST_UNCONFIRMED,
                           qualified_codes=q_codes, unknown_codes=u_codes,
                           disqualified_codes=d_codes)
    return EtfDecision(STATUS_REJECT, ETF_REJECT_ALL,
                       disqualified_codes=d_codes)


# ---------------------------------------------------------------- 条件5（c6）
@dataclass(frozen=True)
class C5Result:
    status: str
    reason: str


def evaluate_c5(*, g_anomaly: bool = False, insufficient_periods: bool = False,
                gap_pending: bool = False, quarter_gap: int = 1,
                gap_states: Sequence[str] = (),
                confirmed_decline: bool = False, missing_fields: bool = False,
                missing_parent_equity: bool = False) -> C5Result:
    for name, value in (
            ("g_anomaly", g_anomaly),
            ("insufficient_periods", insufficient_periods),
            ("gap_pending", gap_pending),
            ("confirmed_decline", confirmed_decline),
            ("missing_fields", missing_fields),
            ("missing_parent_equity", missing_parent_equity)):
        if not isinstance(value, bool):
            raise TypeError(f"{name} 必须是 bool")
    if (not isinstance(quarter_gap, int) or isinstance(quarter_gap, bool)
            or quarter_gap < 1):
        raise ReferenceInputError("quarter_gap 必须是 >=1 的整数")
    if isinstance(gap_states, (str, bytes)):
        raise ReferenceInputError("gap_states 必须是状态序列")
    states = tuple(gap_states)
    if any(not isinstance(s, str) or not s for s in states):
        raise ReferenceInputError("gap_states 每项必须是非空状态字符串")
    if len(states) != quarter_gap - 1:
        raise ReferenceInputError(
            f"quarter_gap={quarter_gap} 需要 {quarter_gap - 1} 个缺失季度状态")

    # 判定顺序与冻结规则一致，但由本模块独立书写，不调用 calc_oracle。
    if insufficient_periods:
        return C5Result(STATUS_UNJUDGED, C5_REASON_INSUFFICIENT_PERIODS)
    if missing_parent_equity:
        return C5Result(STATUS_UNJUDGED, C5_REASON_MISSING_PARENT_EQUITY)
    if g_anomaly:
        return C5Result(STATUS_UNJUDGED, C5_REASON_ANOMALY)
    if quarter_gap > 4:
        return C5Result(STATUS_UNJUDGED, C5_REASON_GAP_OVER_12M)
    if gap_pending:
        return C5Result(STATUS_UNJUDGED, C5_REASON_GAP_PENDING)
    if quarter_gap > 1:
        if any(s == "H" for s in states):
            return C5Result(STATUS_UNJUDGED, C5_REASON_CORE_UNAVAILABLE)
        if any(s not in ("C", "E") for s in states):
            return C5Result(STATUS_UNJUDGED, C5_REASON_GAP_UNVERIFIED)
    if confirmed_decline:
        return C5Result(STATUS_REJECTED, C5_REASON_DECLINE)
    if quarter_gap > 1 and any(s == "C" for s in states):
        return C5Result(STATUS_UNJUDGED, C5_REASON_RECORD_UNUSABLE)
    if missing_fields:
        return C5Result(STATUS_UNJUDGED, C5_REASON_FIELD_MISSING)
    return C5Result(STATUS_PASS, "")
