#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P0 独立计算 oracle：只表达冻结后的决策真值表。

本模块刻意不导入项目内的取数、归一化、筛选、财务或报告模块，也不读写缓存。
它只接收已经确定的状态/原始字符串，使用标准库与 ``Decimal`` 给出期望结果，
供独立审计与生产结果做差分。这里不是第二套生产实现，不生成文案。

ETF 真值表（v3.0 P0）：
* 规模：``raw_wan * 10000 * nav`` 元，严格 ``> 200000000`` 才合格；
* 不合格的明确证据一票即为 disqualified；其它非规模项无法核实为 unknown；
* qualified 中规模（未舍入）严格最大者胜；只有规模严格相同、且份额/净值实际
  日期也相同（同口径同日）才依次比较：双方完整可核实的综合年费率低 →
  同口径同日折溢价绝对值小 → 同一固定区间（20 个交易日，同日截止）日均成交额
  大 → 基金代码升序兜底；异日数字相等不启用全序，直接按代码兜底并标不可比；
* unknown 若规模未知、规模 >= best，或规模虽小但份额/净值实际日期与 best
  并非同口径同日，都是“未证实为最大”的威胁；只有规模已被核实、与 best
  同口径同日且未舍入严格更小（按规模主序不可能胜出）才不是威胁。有合格候选
  时仍可 pass，只在名单完整且无威胁时 ``size_max_proven=True``；
* 无 qualified 但有 unknown → unjudged；全部明确不合格时，只有跟踪 ETF 名单
  经两源确认完整才 reject；名单不完整（``list_confirmed=False``）且已知候选
  全不达标 → unjudged，不以已知候选全不达标冒充全名单否决。名单不完整不是
  整只直接 unjudged：已知候选有合格仍 pass，只在无法排除未知更大威胁时
  ``size_max_proven=False``。

C5 真值表（v3.0 P0）：
* 财务报告不足两期最优先（直接标“财务报告不足两期”，不比较）；
* A股/港股缺财报权益字段直接标“缺财报权益字段”，不比较、不通过；美股维持既有规则与受控总权益回退；
* 其余情形 G 异常先于缺口与下降判断；
* 季度距离 >4（至少缺 4 个季度）先于所有缺口状态和端点下降判断；
* H 优先于其它缺口状态；存在任一非 C/E 状态 → 资料不全（未核实）；
* 可评估路径（正常、纯 C、纯 E）先看任一指标已确认下降/持平 → rejected；
* 再处理 C → unjudged，最后处理字段缺失 → unjudged；否则 pass。
"""
from __future__ import annotations

import functools
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any

__all__ = [
    "ETF_MIN_YUAN",
    "STATUS_PASS",
    "STATUS_UNJUDGED",
    "STATUS_REJECT",
    "STATUS_REJECTED",
    "OracleInputError",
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
    "etf_size_yuan",
    "etf_size_passes_min",
    "classify_etf_candidate",
    "EtfCandidate",
    "EtfDecision",
    "decide_etf",
    "etf_same_size_dates",
    "etf_unknown_is_threat",
    "C5State",
    "C5Expectation",
    "evaluate_c5",
    "c5_expectation",
]


ETF_MIN_YUAN = Decimal("200000000")
_ONE_YI = Decimal("100000000")
_WAN = Decimal("10000")

STATUS_PASS = "pass"
STATUS_UNJUDGED = "unjudged"
STATUS_REJECT = "reject"          # ETF 决策
STATUS_REJECTED = "rejected"      # C5 决策

# ETF 最终决策的结构性原因；不与生产的中文文案耦合。
ETF_PASS_PROVEN = "qualified_max_proven"
ETF_PASS_UNPROVEN = "qualified_max_unproven"
ETF_UNJUDGED_EMPTY = "no_candidates"
ETF_UNJUDGED_UNKNOWN = "no_qualified_with_unknown"
ETF_UNJUDGED_LIST_UNCONFIRMED = "list_unconfirmed"
ETF_REJECT_ALL = "all_disqualified"

# C5 与生产 c5_financial_growth 的 status/reason 契约一致。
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

_OTHER_CHECKS = frozenset({"pass", "unknown", "fail"})


class OracleInputError(ValueError):
    """调用方给了 oracle 无法安全解释的输入。"""


def _to_decimal(value: Any, *, name: str) -> Decimal | None:
    """把外部原始值转成有限 Decimal；不允许二进制 float 偷渡进门槛。

    缺失/空串/非法字符串/NaN/Infinity 返回 None（由上层归为 unknown）。
    bool 与 float 不是合法数值输入；其它对象类型抛 TypeError。
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float):
        raise TypeError(f"{name} 不接受 float，只能传 Decimal/str/int 原始值")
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
    """官方份额原始“万份” × 10000 × 单位净值，返回未舍入的元。

    任一输入缺失、非有限、非正或不可解析 → None（不是 0，也不是否决）。
    """
    raw = _to_decimal(raw_wan, name="raw_wan")
    unit_nav = _to_decimal(nav, name="nav")
    if raw is None or unit_nav is None or raw <= 0 or unit_nav <= 0:
        return None
    digits = len(raw.as_tuple().digits) + len(unit_nav.as_tuple().digits) + 16
    with localcontext() as ctx:
        # 保证规范化乘积不被调用方的 Decimal context 截断。
        ctx.prec = max(32, digits)
        return raw * _WAN * unit_nav


def etf_size_passes_min(size_yuan: Any) -> bool:
    """严格 > 2 亿元；=2 亿以及任何低于阈值的精确值都不合格。"""
    size = _to_decimal(size_yuan, name="size_yuan")
    if size is None:
        raise OracleInputError("size_yuan 必须是非空有限 Decimal/字符串")
    return size > ETF_MIN_YUAN


def _check_other_checks(value: str) -> str:
    if not isinstance(value, str) or value not in _OTHER_CHECKS:
        raise OracleInputError(
            f"other_checks 必须是 {sorted(_OTHER_CHECKS)} 之一，得到 {value!r}")
    return value


def classify_etf_candidate(
    raw_wan: Any,
    nav: Any,
    *,
    other_checks: str = "pass",
    size_window_valid: bool = True,
) -> tuple[str, Decimal | None]:
    """只按规模门槛把候选分类成 qualified / unknown / disqualified。

    ``other_checks`` 是**规模之外**的硬条件聚合状态，不允许调用方把规模
    判断结果塞进来：``pass`` 表示其它条件均已核实通过，``fail`` 表示存在
    明确失败，``unknown`` 表示其它条件资料不全。

    返回的 ``size`` 是用于比较的未舍入精确规模（无法计算时为 None）。
    """
    _check_other_checks(other_checks)
    size = etf_size_yuan(raw_wan, nav)
    if other_checks == "fail":
        return "disqualified", size
    # 明确否决优先：规模已知且≤2亿元时，即使其它硬条件尚未核实，也直接
    # 明确不合格；已被硬条件淘汰者不得再作为未知规模威胁。
    if size_window_valid and size is not None and not etf_size_passes_min(size):
        return "disqualified", size
    if size is None:
        return "unknown", None
    if other_checks == "unknown":
        return "unknown", size
    return "qualified", size


@dataclass(frozen=True)
class EtfCandidate:
    """oracle 的 ETF 输入：原始份额/净值 + 非规模条件聚合状态。

    不接收生产算好的 float 规模或最终 qualified 标签，确保门槛由 oracle
    自己从原始值独立判一次。
    """

    code: str
    raw_wan: Decimal | str | int | None = None
    nav: Decimal | str | int | None = None
    other_checks: str = "pass"
    # 同规模择优输入（都在规模严格相同时才比较；缺失/不完整跳过该步）。
    fee_pct: Decimal | str | int | None = None
    fee_comparable: bool = False
    premium_abs: Decimal | str | int | None = None
    premium_basis: str = ""
    amount_avg_20d: Decimal | str | int | None = None
    # 判定“同口径同日”的真实字段日期；不同日/缺失时不得启动全序。
    shares_date: str = ""
    nav_date: str = ""
    trade_date: str = ""
    # 规模所用份额/净值是否都在同一目标 T 的 T/T-1/T-2 窗口内；仅此时才可
    # 以“规模≤2亿元”作为独立明确否决，旧日期规模不能当硬失败证据。
    size_window_valid: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.code, str) or not self.code.strip():
            raise OracleInputError("ETF code 必须是非空字符串")
        if self.code != self.code.strip():
            raise OracleInputError("ETF code 不能带首尾空白")
        _check_other_checks(self.other_checks)
        if not isinstance(self.fee_comparable, bool):
            raise TypeError("fee_comparable 必须是 bool")
        if not isinstance(self.premium_basis, str):
            raise TypeError("premium_basis 必须是 str")
        for _dn in ("shares_date", "nav_date", "trade_date"):
            if not isinstance(getattr(self, _dn), str):
                raise TypeError(f"{_dn} 必须是 str")
        if not isinstance(self.size_window_valid, bool):
            raise TypeError("size_window_valid 必须是 bool")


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


def _coerce_candidate(value: EtfCandidate | Mapping[str, Any]) -> EtfCandidate:
    if isinstance(value, EtfCandidate):
        return value
    if isinstance(value, Mapping):
        try:
            return EtfCandidate(**dict(value))
        except TypeError as exc:
            raise OracleInputError(f"无效 ETF 候选字段：{exc}") from exc
    raise TypeError(f"ETF 候选类型不支持：{type(value).__name__}")


def etf_same_size_dates(a: EtfCandidate, b: EtfCandidate) -> bool:
    """规模比较的份额、净值实际日期是否同口径同日且均已核实。"""
    return bool(
        a.shares_date and a.nav_date
        and a.shares_date == b.shares_date
        and a.nav_date == b.nav_date
    )


def etf_unknown_is_threat(
    candidate: EtfCandidate,
    size: Decimal | None,
    best: EtfCandidate,
    best_size: Decimal,
) -> bool:
    """未完成资格核验的候选是否仍可能胜过已核实最优者。

    只有“规模已核实、与最优者同口径同日、未舍入规模严格更小”才能证明它
    按规模主序不可能胜出；异日、未知规模、同规模（可能靠费率/折溢价/成交额
    胜出）或更大规模都仍是威胁。该函数不修改候选分类。
    """
    if size is None:
        return True
    if size < best_size:
        return not etf_same_size_dates(candidate, best)
    return True


def decide_etf(
    candidates: Iterable[EtfCandidate | Mapping[str, Any]],
    *,
    list_confirmed: bool = True,
) -> EtfDecision:
    """按冻结决策表汇总单个指数的全部 ETF 候选。

    ``other_checks`` 的输入边界与 :func:`classify_etf_candidate` 相同。
    返回的代码列表均按代码排序，qualified 为最大优先顺序；重复代码拒绝。
    ``list_confirmed=False`` 表示跟踪 ETF 名单未由两源确认完整：无合格但有
    unknown 或仅已知候选不达标时仍为 unjudged，不做绝对否决；有合格候选可
    pass，但一律 ``size_max_proven=False``。
    """
    if not isinstance(list_confirmed, bool):
        raise TypeError("list_confirmed 必须是 bool")
    rows = [_coerce_candidate(c) for c in candidates]
    if not rows:
        return EtfDecision(STATUS_UNJUDGED, ETF_UNJUDGED_EMPTY)

    seen: set[str] = set()
    qualified: list[tuple[EtfCandidate, Decimal]] = []
    unknown: list[tuple[EtfCandidate, Decimal | None]] = []
    disqualified: list[EtfCandidate] = []

    for c in rows:
        if c.code in seen:
            raise OracleInputError(f"ETF 候选代码重复：{c.code}")
        seen.add(c.code)
        state, size = classify_etf_candidate(
            c.raw_wan, c.nav, other_checks=c.other_checks,
            size_window_valid=c.size_window_valid)
        if state == "qualified":
            assert size is not None
            qualified.append((c, size))
        elif state == "unknown":
            unknown.append((c, size))
        else:
            disqualified.append(c)

    def _cmp(a: tuple[EtfCandidate, Decimal], b: tuple[EtfCandidate, Decimal]) -> int:
        ca, sa = a
        cb, sb = b
        if sa != sb:
            return -1 if sa > sb else 1
        # 同口径同日才可启动同规模全序；异日数字相等只能标不可比/代码兜底。
        _code_cmp = (ca.code > cb.code) - (ca.code < cb.code)
        if not etf_same_size_dates(ca, cb):
            return _code_cmp
        # 关键费率缺失：不得跳项用后面的折溢价/成交额定胜负。
        if not (ca.fee_comparable and cb.fee_comparable):
            return _code_cmp
        if ca.fee_comparable and cb.fee_comparable:
            fa = _to_decimal(ca.fee_pct, name="fee_pct")
            fb = _to_decimal(cb.fee_pct, name="fee_pct")
            if fa is not None and fb is not None and fa != fb:
                return -1 if fa < fb else 1
        # 折溢价必须同口径且同一实际交易日（trade_date/nav_date 都相同）。
        _same_premium_dates = bool(
            ca.trade_date and ca.nav_date
            and ca.trade_date == cb.trade_date and ca.nav_date == cb.nav_date
        )
        pa = _to_decimal(ca.premium_abs, name="premium_abs")
        pb = _to_decimal(cb.premium_abs, name="premium_abs")
        if not (_same_premium_dates and pa is not None and pb is not None):
            return _code_cmp
        if (pa is not None and pb is not None
                and ca.premium_basis == cb.premium_basis and pa != pb):
            return -1 if pa < pb else 1
        # 软项成交额：缺值/不同截止日不能默认更差，只按代码兜底。
        aa = _to_decimal(ca.amount_avg_20d, name="amount_avg_20d")
        ab = _to_decimal(cb.amount_avg_20d, name="amount_avg_20d")
        if not (ca.trade_date and ca.trade_date == cb.trade_date
                and aa is not None and ab is not None):
            return _code_cmp
        if aa is not None and ab is not None and aa != ab:
            return -1 if aa > ab else 1
        return _code_cmp

    qualified_ranked = sorted(qualified, key=functools.cmp_to_key(_cmp))
    qualified_codes = tuple(c.code for c, _ in qualified_ranked)
    unknown_codes = tuple(sorted(c.code for c, _ in unknown))
    disqualified_codes = tuple(sorted(c.code for c in disqualified))

    if qualified:
        best, best_size = qualified_ranked[0]
        threats = tuple(sorted(
            c.code for c, size in unknown
            if etf_unknown_is_threat(c, size, best, best_size)
        ))
        proven = list_confirmed and not threats
        return EtfDecision(
            status=STATUS_PASS,
            reason=ETF_PASS_PROVEN if proven else ETF_PASS_UNPROVEN,
            selected_code=best.code,
            size_yuan=best_size,
            size_max_proven=proven,
            qualified_codes=qualified_codes,
            unknown_codes=unknown_codes,
            disqualified_codes=disqualified_codes,
            threats=threats,
        )

    if unknown:
        return EtfDecision(
            status=STATUS_UNJUDGED,
            reason=ETF_UNJUDGED_UNKNOWN,
            qualified_codes=qualified_codes,
            unknown_codes=unknown_codes,
            disqualified_codes=disqualified_codes,
        )

    if not list_confirmed:
        return EtfDecision(
            status=STATUS_UNJUDGED,
            reason=ETF_UNJUDGED_LIST_UNCONFIRMED,
            qualified_codes=qualified_codes,
            unknown_codes=unknown_codes,
            disqualified_codes=disqualified_codes,
        )

    return EtfDecision(
        status=STATUS_REJECT,
        reason=ETF_REJECT_ALL,
        disqualified_codes=disqualified_codes,
    )


@dataclass(frozen=True)
class C5State:
    """C5 的纯状态输入。

    quarter_gap：最新实际报告期与上一实际报告期的自然季度差（相邻=1）。
        ``gap > 4`` 即超过 12 个月；等价于至少缺 4 个季度。
    gap_states：自上期起逐季的缺失期核验状态（每个缺失季度一项），
        长度必须等于 quarter_gap - 1。状态 C/E 可参与分类；H 与任何
        其它非 C/E 状态分别落入核心期不可得、季度缺失未核实。
    confirmed_decline：任一当前低分位财务指标已确认“不大于上期”（含持平）。
    missing_fields：任一当前低分位财务指标至少一端缺值。
    missing_parent_equity：A股/港股当前低分位指标需要财报权益字段但确实缺失。
    """

    g_anomaly: bool = False
    insufficient_periods: bool = False
    gap_pending: bool = False
    quarter_gap: int = 1
    gap_states: tuple[str, ...] = ()
    confirmed_decline: bool = False
    missing_fields: bool = False
    missing_parent_equity: bool = False

    def __post_init__(self) -> None:
        for name in ("g_anomaly", "insufficient_periods", "gap_pending",
                    "confirmed_decline", "missing_fields", "missing_parent_equity"):
            if not isinstance(getattr(self, name), bool):
                raise TypeError(f"{name} 必须是 bool")
        if (not isinstance(self.quarter_gap, int)
                or isinstance(self.quarter_gap, bool)
                or self.quarter_gap < 1):
            raise OracleInputError("quarter_gap 必须是 >=1 的整数")
        if isinstance(self.gap_states, (str, bytes)):
            raise OracleInputError("gap_states 必须是状态序列，不能是字符串")
        states = tuple(self.gap_states)
        if any(not isinstance(s, str) or not s for s in states):
            raise OracleInputError("gap_states 每项必须是非空状态字符串")
        if len(states) != self.quarter_gap - 1:
            raise OracleInputError(
                f"quarter_gap={self.quarter_gap} 需要 {self.quarter_gap - 1} 个"
                f"缺失季度状态，实际 {len(states)} 个")
        object.__setattr__(self, "gap_states", states)


@dataclass(frozen=True)
class C5Expectation:
    status: str
    reason: str


def evaluate_c5(state: C5State) -> C5Expectation:
    """根据冻结优先级返回 expected status/reason（不读原始数据、不算数值）。"""
    if not isinstance(state, C5State):
        raise TypeError("state 必须是 C5State")

    # 0) 方案 §8.4 第 2 步：数据不足两期先于一切（包括 G 异常）。
    if state.insufficient_periods:
        return C5Expectation(STATUS_UNJUDGED, C5_REASON_INSUFFICIENT_PERIODS)

    # 0b) A股/港股真正缺财报权益字段：直接标记，不计算、不比较、不通过。
    if state.missing_parent_equity:
        return C5Expectation(STATUS_UNJUDGED, C5_REASON_MISSING_PARENT_EQUITY)

    # 1) 在排除不足两期/缺财报权益字段后，G 异常先于缺口与下降判断。
    if state.g_anomaly:
        return C5Expectation(STATUS_UNJUDGED, C5_REASON_ANOMALY)

    # 2) 先于任何缺口状态/端点下降：超过 12 个月不可比。
    if state.quarter_gap > 4:
        return C5Expectation(STATUS_UNJUDGED, C5_REASON_GAP_OVER_12M)

    # 3b) 尚未执行缺失季度定向核查：资料不全，不能假设已披露或跨期。
    if state.gap_pending:
        return C5Expectation(STATUS_UNJUDGED, C5_REASON_GAP_PENDING)

    # 3) 缺口状态优先级：H；任一非 C/E（含 D、B 等）；C；全 E。
    states = state.gap_states
    if state.quarter_gap > 1:
        if "H" in states:
            return C5Expectation(STATUS_UNJUDGED, C5_REASON_CORE_UNAVAILABLE)
        if any(s not in ("C", "E") for s in states):
            return C5Expectation(STATUS_UNJUDGED, C5_REASON_GAP_UNVERIFIED)

    # 4) 可评估路径（正常、C、E）先看已确认下降；任一不上升就否决。
    if state.confirmed_decline:
        return C5Expectation(STATUS_REJECTED, C5_REASON_DECLINE)

    # 5) C 资料不全；之后再是字段缺失。
    if state.quarter_gap > 1 and "C" in states:
        return C5Expectation(STATUS_UNJUDGED, C5_REASON_RECORD_UNUSABLE)
    if state.missing_fields:
        return C5Expectation(STATUS_UNJUDGED, C5_REASON_FIELD_MISSING)
    return C5Expectation(STATUS_PASS, "")


def c5_expectation(
    *,
    g_anomaly: bool = False,
    gap_states: Iterable[str] = (),
    confirmed_decline: bool = False,
    missing_fields: bool = False,
) -> C5Expectation:
    """便捷入口：由缺失季度状态的数量推导 quarter_gap = len(states)+1。"""
    if isinstance(gap_states, (str, bytes)):
        raise OracleInputError("gap_states 必须是状态序列，不能是字符串")
    states = tuple(gap_states)
    return evaluate_c5(C5State(
        g_anomaly=g_anomaly,
        quarter_gap=len(states) + 1,
        gap_states=states,
        confirmed_decline=confirmed_decline,
        missing_fields=missing_fields,
    ))
