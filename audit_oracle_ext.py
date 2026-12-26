#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v464 独立 oracle 扩展：ETF 全量 / C6 parts 派生 / A 排序速度 / C4-C5 明细。

本模块是 ``audit_oracle`` 的纯函数扩展，只依赖标准库；**不导入** ``screen``、
``etf_data``、``stats.criteria``、``stats.percentile`` 或任何生产取数/计算/
渲染模块，也不做 IO、不联网。调用方负责把冻结的 ``results.json``、
``claims.json`` 与（可选）``oracle_inputs.json.gz`` 解码后传入。

四个检查的边界与独立性
----------------------
``oracle.etf_full``
    覆盖**全部有/无 etf_decision 的行**，不只入选行。用独立 Decimal 从候选
    原始 ``shares_raw_text``（万份）与 ``nav_raw_value`` 复算
    ``raw_wan * 10000 * nav``，再核对每个候选的 ``size_yuan`` /
    ``size_exact_yi`` / ``size_yi`` / ``size`` / ``shares`` / ``nav``、
    ``oracle_other_checks``、``verification_state``、``oracle_size_yuan``、
    qualified/unknown 列表及顺序、``unknown_count``（存在时）、
    ``size_max_proven`` / threats / selected_code / oracle 对象，以及
    ``etf_decision.status/reason`` 与行终态/否决原因的一致性。
    没有 etf_decision 的行只核对行结构不变量与 ``candidate_source_status``
    的合法值/配对关系（缺失 candidate_source_status 的旧夹具按 legacy 跳过）。

``oracle.c6_parts_derived``
    只用冻结的 ``metric_pairs`` / ``periods`` / ``gap_states`` /
    ``anomaly_periods`` 与 ``oracle_inputs`` 做**派生输入自洽**检查：
    * 逐指标用 Decimal 重算 ``(cur-prev)/abs(prev)*100`` 并按生产文案格式
      核对 ``parts``（+x.xx%、缺数据、未上升、上期为0 不适用等分支）；
    * 独立复算 ``interval_quarters``、``missing_quarters`` 与
      ``oracle_inputs.confirmed_decline / missing_fields / period_gap /
      gap_states / g_anomaly`` 的派生一致性；
    * 核对 ``periods`` 两期端点、``anomaly_periods`` 来自两期端点。
    这**不是**原始财务 oracle：``metric_pairs.prev/current`` 本身来自生产
    财务归一化，原始财报点未冻结，无法独立复算（见 ``unsupported``）。

``oracle.a_speed``
    只用行内 ``low_metrics`` 与 ``c4[m].best_pair / quarters[].ev_mean_net /
    true_median_net``，独立实现 ``screen._a_speed`` 公式：
    每块 ``(1+ev)**(1/n)-1``，所有低区指标 × best_pair 的净期望季化均值
    与真实中位季化均值等权平均；对入选行逐行比对 ``row.a_speed``（绝对容差
    1e-9），非入选行按生产契约核对恒为 0.0。绝不把生产 ``a_speed`` 当输入。
    ``build_a_speed_inputs(results)`` 返回归一化后的最小输入集；生产后续若
    精简 results 行，必须额外冻结其中字段（尤其是 c4 quarters 的
    ``ev_mean_net`` / ``true_median_net``，以及 low_metrics / best_pair / quarter 号）。

``oracle.c4_c5_details``
    用行内 c4/c5 明细做可独立复核的部分：
    * 季度聚合恒等式：n=win_n+loss_n+zero_n、win_rate=win_n/n、cost=年费*N/4+交易
      成本、avg_ret=ev_mean、ev_*_net=ev_*-cost、plr/plr_med 由均值/中位导出、
      n=0 季度字段全空；flags 精确按 sample_days / pl_inf / c4 窗口截断推导；
    * ``best_pair`` 由季度 ``ev_mean_net>0 且 ev_med_net>0`` 的连续两季独立重算，
      ``passed`` / ``reason`` 随之核对；
    * c4 的 ``current_pct`` / ``window`` 与窗口截断 flags 独立重算；c5 的
      current_pct/window 必须为空；
    * ``c4_metrics`` / ``c5_metrics`` 与入选行 a_speed 依赖（非 None 的 c4 指标
      集合 == low_metrics、通过标记等）；
    * 可选 ``oracle_inputs``（即 oracle_inputs.json.gz 解码对象或其 ``series``）：
      独立重算扩张分位（平均秩、100 日暖机、缺失不填充）与分区 gate mask，
      精确核对 ``row.gate`` 摘要；用冻结的日频估值日期序列独立展开持有期，
      核对 ``sample_days`` / 每季 ``n`` 的**上界**与空样本/无未来数据/无有效
      分区三类空结果原因。**精确**交易数仍依赖未冻结的日频收盘价 cp/r_cp
      （缺价格会剔掉交易），因此只做上界核对并在 unsupported 标明
      ``requires_raw_returns``（需原始日频价格序列）；绝不把生产结果当下界或伪造精确通过。
    无法从现有冻结字段复核的收益统计一律标 ``requires_raw_returns``。

聚合入口 :func:`evaluate_ext_oracles` 返回::

    {
      "schema": "iia-oracle-ext/1",
      "ok": bool,
      "checks": [{"id","ok","bad","detail"}, ...],
      "coverage": {<check id>: {...计数...}, ...},
      "unsupported": [{"leaf","status","detail"}, ...],
    }

``claims`` 可选：提供时额外核对 claims.counts 与 rows 重算、claims.thresholds
与 results.params 的一致性（check id ``oracle.ext_claims``），并把 claims
阈值作为参数一致性输入。``oracle_inputs`` 是可选 keyword-only 参数；不传时
c4/c5 仍做全部确定性恒等式核对，但信号日上界/ gate 精确核对会标为
``requires_oracle_inputs_series``（不算失败），lead 在审计里已有 pct_ev，
应当传入以获得完整覆盖。
"""
from __future__ import annotations

import bisect
import calendar
import datetime as dt
import functools
import math
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN, localcontext
from typing import Any

from calc_oracle import C5_REASON_MISSING_PARENT_EQUITY
import financial_fields

__all__ = [
    "SCHEMA",
    "ETF_MIN_YUAN",
    "LOW_ZONE",
    "CURRENT_WINDOW",
    "DEFAULT_MAX_QUARTERS",
    "DEFAULT_TRADE_COST",
    "SIZE_MAX_UNPROVEN_LABEL",
    "build_a_speed_inputs",
    "evaluate_etf_full",
    "evaluate_c6_parts_derived",
    "evaluate_a_speed",
    "evaluate_c4_c5_details",
    "evaluate_ext_oracles",
]

SCHEMA = "iia-oracle-ext/1"

ETF_MIN_YUAN = Decimal("200000000")
_ONE_YI = Decimal("100000000")
_WAN = Decimal("10000")
LOW_ZONE = 0.20
CURRENT_WINDOW = 0.025
DEFAULT_MAX_QUARTERS = 8
DEFAULT_TRADE_COST = 0.001
VALUATION_WINDOW = 100
SIZE_MAX_UNPROVEN_LABEL = "未证实为该指数规模最大的合格 ETF"

C6_LABELS: dict[str, str] = dict(financial_fields.METRIC_LABELS)

_ETF_STATUSES = ("pass", "reject", "unjudged")
_ETF_PRUNED_TEXT = "规模比已选ETF小，其他没查；不等于不合格。"

#: screen.screen_one 写入候选来源状态的全部合法值。
_CANDIDATE_SOURCE_STATUSES = frozenset({
    "A+B",
    "A_single_source_nonempty",
    "A+B_confirmed_empty",
    "A_empty_hk_out_of_scope",
    "A+B_historical_pit_partial",
    "A_confirmed_empty_B_unavailable",
})

_EMPTY_CANDIDATE_FAIL_REASON = {
    "A+B_confirmed_empty": "no_etf_listed",
    "A_empty_hk_out_of_scope": "hk_etf_out_of_scope",
    "A_confirmed_empty_B_unavailable": "candidate_unverified",
}

_NON_EMPTY_CONFLICT_REASONS = frozenset({
    "no_etf_listed",
    "hk_etf_out_of_scope",
    "candidate_unverified",
    "etf_terminated_liquidated",
    "etf_liquidated",
})

_ETF_FAIL_REASONS = frozenset({
    "size_below_2yi",
    "etf_premium_over_5",
    "etf_not_tradable",
    "etf_data_incomplete",
    "etf_price_stale",
    "size_fetch_failed",
    "no_etf_listed",
    "hk_etf_out_of_scope",
    "candidate_unverified",
})

_C5_FAIL_REASON_NO_PAIR = (
    "N=1..8 中无连续 2 季同时满足 净期望(均值)>0 且 净期望(中位)>0"
)
_C4_C5_EMPTY_REASONS = (
    "无日频或分位数据",
    "没有已进入分区的有效分位",
    "低区样本为空",
    "样本存在，但无足够未来数据形成持有期",
)


# ------------------------------------------------------------------ 通用工具
def _rows_of(results: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    if not isinstance(results, Mapping):
        raise TypeError("results 必须是 Mapping")
    rows = results.get("rows")
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
        raise ValueError("results.rows 必须是行序列")
    return list(rows)


def _row_key(row: Mapping[str, Any]) -> str:
    return f"{row.get('area')}:{row.get('code')}"


def _finite_number(value: Any) -> float | None:
    """把 JSON 数值/Decimal/数值字符串转成有限 float；其它返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        out = float(value)
    elif isinstance(value, Decimal):
        out = float(value)
    elif isinstance(value, str):
        try:
            out = float(value.strip())
        except (TypeError, ValueError):
            return None
    else:
        return None
    return out if math.isfinite(out) else None


def _close(a: Any, b: Any, *, abs_tol: float = 1e-12, rel_tol: float = 1e-12) -> bool:
    """有限数值比较；None 对 None 为真；NaN/Inf 一律假。"""
    if a is None or b is None:
        return a is None and b is None
    fa, fb = _finite_number(a), _finite_number(b)
    if fa is None or fb is None:
        return False
    return math.isclose(fa, fb, rel_tol=rel_tol, abs_tol=abs_tol)


def _number_param(params: Mapping[str, Any], name: str, default: float) -> float:
    value = params.get(name, default)
    if isinstance(value, bool):
        return default
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def _int_param(params: Mapping[str, Any], name: str, default: int) -> int:
    value = params.get(name, default)
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _strict_decimal(value: Any) -> Decimal | None:
    """同 calc_oracle 的原始输入口径：float 拒绝，其它不可解析返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float):
        raise TypeError("不接受二进制 float，只能传 Decimal/str/int 原始值")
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
        raise TypeError(f"类型不支持：{type(value).__name__}")
    return d if d.is_finite() else None


def _decimal_strlike(value: Any) -> Decimal | None:
    """解析结果里已序列化的数值（允许 float 经 str 还原），非法返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    try:
        d = Decimal(str(value).strip().replace(",", ""))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _num_or_none(value: Any) -> tuple[bool, Decimal | None]:
    """(是否合法数值或 None, Decimal|None)；bool/非数值字符串判非法。"""
    if value is None:
        return True, None
    if isinstance(value, bool):
        return False, None
    if isinstance(value, (int, float, Decimal)):
        d = Decimal(str(value))
        return (d.is_finite(), d if d.is_finite() else None)
    return False, None


# ------------------------------------------------------------------ ETF oracle
def _etf_raw_values(candidate: Mapping[str, Any]) -> tuple[Any, Any]:
    """与生产相同的证据优先级：原始文本优先，缺失时退回数值再转字符串。"""
    raw = candidate.get("shares_raw_text")
    if raw is None:
        raw = candidate.get("shares_raw_value")
        if isinstance(raw, float):
            raw = str(raw)
    nav = candidate.get("nav_raw_value")
    if nav is None:
        nav = candidate.get("nav")
        if isinstance(nav, float):
            nav = str(nav)
    return raw, nav


def _etf_is_fresh(candidate: Mapping[str, Any]) -> bool:
    return (
        candidate.get("data_fresh") is True
        and not str(candidate.get("fresh_reason") or "").strip()
        and str(candidate.get("trade_date") or "").strip()
        and str(candidate.get("nav_date") or "").strip()
        and str(candidate.get("shares_date") or "").strip()
    )


def _etf_other_checks(candidate: Mapping[str, Any]) -> str:
    """独立实现生产 oracle_other_checks：fresh→unknown，L1/L2→fail，L3/L4→pass。"""
    if candidate.get("lifecycle_disqualified") is True:
        return "fail"
    fresh = _etf_is_fresh(candidate)
    tier = str(candidate.get("tier") or "")
    if not fresh:
        return "unknown"
    if tier in ("L1", "L2"):
        return "fail"
    if tier in ("L3", "L4"):
        return "pass"
    return "unknown"


def _etf_candidate_view(candidate: Mapping[str, Any]) -> dict[str, Any]:
    raw, nav = _etf_raw_values(candidate)
    error: str | None = None
    try:
        raw_d = _strict_decimal(raw)
        nav_d = _strict_decimal(nav)
    except TypeError as exc:
        error = str(exc)
        raw_d = nav_d = None
    size: Decimal | None = None
    if (
        raw_d is not None
        and nav_d is not None
        and raw_d > 0
        and nav_d > 0
    ):
        digits = len(raw_d.as_tuple().digits) + len(nav_d.as_tuple().digits) + 16
        with localcontext() as ctx:
            ctx.prec = max(32, digits)
            size = raw_d * _WAN * nav_d
    other = _etf_other_checks(candidate)
    pruned = (candidate.get("verification_state") == "not_evaluated"
              or candidate.get("pruned") is True)
    size_window_valid = candidate.get("size_window_valid", True) is not False
    if pruned:
        state = "not_evaluated"
    elif other == "fail":
        state = "disqualified"
    # 明确否决优先：规模已知且≤2亿元时，即使其它硬条件未知也判不合格；
    # 已被明确淘汰者不再列为未知规模威胁。
    elif size_window_valid and size is not None and size <= ETF_MIN_YUAN:
        state = "disqualified"
    elif size is None:
        state = "unknown"
    elif other == "unknown":
        state = "unknown"
    else:
        state = "qualified"
    return {
        "code": str(candidate.get("code") or ""),
        "raw": candidate,
        "raw_dec": raw_d,
        "nav_dec": nav_d,
        "size": size,
        "other_checks": other,
        "state": state,
        "stale": not _etf_is_fresh(candidate),
        "error": error,
        "pruned": pruned,
    }


def _etf_tie_view(candidate: Mapping[str, Any]) -> dict[str, Any]:
    """独立重算同规模择优输入（只在规模严格相等时使用）。"""
    fee = candidate.get("fee")
    fee_ok = (candidate.get("fee_complete") is True and fee is not None
              and not candidate.get("fee_missing_components"))
    fee_d = _decimal_strlike(fee) if fee_ok else None
    if fee_d is None:
        fee_ok = False
    prem = candidate.get("premium_pct")
    prem_d = _decimal_strlike(prem) if prem is not None else None
    if prem_d is not None:
        prem_d = abs(prem_d)
    amt_d = _decimal_strlike(candidate.get("amount_avg_20d"))
    return {
        "fee_ok": bool(fee_ok),
        "fee": fee_d,
        "premium_abs": prem_d,
        "premium_basis": str(candidate.get("premium_basis") or ""),
        "amount_avg_20d": amt_d,
        "shares_date": str(candidate.get("shares_date") or "")[:10],
        "nav_date": str(candidate.get("nav_date") or "")[:10],
        "trade_date": str(candidate.get("trade_date") or "")[:10],
    }


def _etf_view_cmp(a: Mapping[str, Any], b: Mapping[str, Any]) -> int:
    """合格候选排序：未舍入规模降序 → 费率升序 → 折溢价绝对值升序 → 20日日均成交额降序 → 代码升序。"""
    sa, sb = a.get("size"), b.get("size")
    if sa != sb:
        return -1 if sa > sb else 1
    ta, tb = _etf_tie_view(a["raw"]), _etf_tie_view(b["raw"])
    code_cmp = (a["code"] > b["code"]) - (a["code"] < b["code"])
    # 同口径同日才可启动全序；异日数字相等不比较经济同规模。
    if not (ta["shares_date"] and ta["nav_date"]
            and ta["shares_date"] == tb["shares_date"]
            and ta["nav_date"] == tb["nav_date"]):
        return code_cmp
    # 关键费率缺失不跳项用后项定胜负；软项缺失不默认更差，只按代码兜底。
    if not (ta["fee_ok"] and tb["fee_ok"]):
        return code_cmp
    if ta["fee_ok"] and tb["fee_ok"] and ta["fee"] != tb["fee"]:
        return -1 if ta["fee"] < tb["fee"] else 1
    if not (ta["trade_date"] and ta["trade_date"] == tb["trade_date"]
            and ta["nav_date"] == tb["nav_date"]
            and ta["premium_abs"] is not None and tb["premium_abs"] is not None):
        return code_cmp
    if (ta["premium_abs"] is not None and tb["premium_abs"] is not None
            and ta["premium_basis"] == tb["premium_basis"]
            and ta["premium_abs"] != tb["premium_abs"]):
        return -1 if ta["premium_abs"] < tb["premium_abs"] else 1
    if not (ta["trade_date"] and ta["trade_date"] == tb["trade_date"]
            and ta["amount_avg_20d"] is not None and tb["amount_avg_20d"] is not None):
        return code_cmp
    if (ta["amount_avg_20d"] is not None and tb["amount_avg_20d"] is not None
            and ta["amount_avg_20d"] != tb["amount_avg_20d"]):
        return -1 if ta["amount_avg_20d"] > tb["amount_avg_20d"] else 1
    return code_cmp


def _etf_candidate_issues(
    candidate: Mapping[str, Any], view: Mapping[str, Any]
) -> list[str]:
    """核对单个候选已冻结的分类与规模派生字段。"""
    issues: list[str] = []
    code = str(view["code"] or "")
    label = f"候选 {code or '?'}"
    if not code:
        issues.append("候选 code 为空")
    if view["error"]:
        issues.append(f"{label} 原始输入非法：{view['error']}")
    raw_unit = candidate.get("shares_raw_unit")
    if raw_unit is not None and str(raw_unit) != "万份":
        issues.append(
            f"{label} shares_raw_unit={raw_unit!r} 非“万份”，raw*10000*nav 公式不适用"
        )
    got_other = candidate.get("oracle_other_checks")
    if got_other is not None and got_other != view["other_checks"]:
        issues.append(
            f"{label} oracle_other_checks={got_other!r} != {view['other_checks']!r}"
        )
    if candidate.get("verification_state") != view["state"]:
        issues.append(
            f"{label} verification_state={candidate.get('verification_state')!r} "
            f"!= {view['state']!r}"
        )
    size = view["size"]
    got_sy = _decimal_strlike(candidate.get("size_yuan"))
    if size is None:
        if candidate.get("size_yuan") is not None:
            issues.append(f"{label} size_yuan 应为空（原始规模不可算）")
    elif got_sy is None or got_sy != size:
        issues.append(f"{label} size_yuan={candidate.get('size_yuan')!r} != {size}")
    if size is None:
        if candidate.get("size_exact_yi") is not None:
            issues.append(f"{label} size_exact_yi 应为空")
    else:
        want_yi = size / _ONE_YI
        got_yi = _decimal_strlike(candidate.get("size_exact_yi"))
        if got_yi is None or got_yi != want_yi:
            issues.append(
                f"{label} size_exact_yi={candidate.get('size_exact_yi')!r} != {want_yi}"
            )
    want_float_yi = None if size is None else round(float(size / _ONE_YI), 6)
    if not _close(candidate.get("size_yi"), want_float_yi, abs_tol=1e-9, rel_tol=0.0):
        issues.append(
            f"{label} size_yi={candidate.get('size_yi')!r} != {want_float_yi!r}"
        )
    if not _close(candidate.get("size"), want_float_yi, abs_tol=1e-9, rel_tol=0.0):
        issues.append(
            f"{label} size={candidate.get('size')!r} != {want_float_yi!r}"
        )
    if "oracle_size_yuan" in candidate:
        got_oracle = _decimal_strlike(candidate.get("oracle_size_yuan"))
        if size is None:
            if candidate.get("oracle_size_yuan") is not None:
                issues.append(f"{label} oracle_size_yuan 应为空")
        elif got_oracle is None or got_oracle != size:
            issues.append(
                f"{label} oracle_size_yuan={candidate.get('oracle_size_yuan')!r} "
                f"!= {size}"
            )
    nav_d = view["nav_dec"]
    if "nav" in candidate:
        want_nav = None if nav_d is None else float(nav_d)
        if not _close(candidate.get("nav"), want_nav, abs_tol=1e-12, rel_tol=1e-12):
            issues.append(f"{label} nav={candidate.get('nav')!r} != {want_nav!r}")
    raw_d = view["raw_dec"]
    if "shares" in candidate:
        want_shares = None if raw_d is None else float(raw_d) * 10000.0
        if not _close(
            candidate.get("shares"), want_shares, abs_tol=1e-6, rel_tol=1e-12
        ):
            issues.append(
                f"{label} shares={candidate.get('shares')!r} != {want_shares!r}"
            )
    if "shares_raw_value" in candidate and raw_d is not None:
        if not _close(
            candidate.get("shares_raw_value"),
            float(raw_d),
            abs_tol=1e-12,
            rel_tol=1e-12,
        ):
            issues.append(
                f"{label} shares_raw_value={candidate.get('shares_raw_value')!r} "
                f"!= {float(raw_d)!r}"
            )
    return issues


def _etf_oracle_object_issues(
    dec: Mapping[str, Any],
    *,
    status: str,
    reason: str | None = None,
    selected_code: str | None = None,
    size: Decimal | None = None,
    threats: list[str] | None = None,
) -> list[str]:
    issues: list[str] = []
    oracle = dec.get("oracle")
    if not isinstance(oracle, Mapping):
        return ["etf_decision.oracle 缺失或非 mapping"]
    if oracle.get("decision") != status:
        issues.append(
            f"etf_decision.oracle.decision={oracle.get('decision')!r} != {status!r}"
        )
    if reason is not None and oracle.get("reason") != reason:
        issues.append(
            f"etf_decision.oracle.reason={oracle.get('reason')!r} != {reason!r}"
        )
    if oracle.get("selected_code") != selected_code:
        issues.append(
            f"etf_decision.oracle.selected_code={oracle.get('selected_code')!r} "
            f"!= {selected_code!r}"
        )
    if threats is not None and list(oracle.get("threats") or []) != list(threats):
        issues.append(
            f"etf_decision.oracle.threats={oracle.get('threats')!r} != {threats!r}"
        )
    if status == "pass" and size is not None:
        got = _decimal_strlike(oracle.get("size_yuan"))
        if got is None or got != size:
            issues.append(
                f"etf_decision.oracle.size_yuan={oracle.get('size_yuan')!r} != {size}"
            )
    return issues


def _no_decision_row_issues(row: Mapping[str, Any]) -> tuple[list[str], bool]:
    """没有 etf_decision 的行：结构不变量 + candidate_source_status 配对。"""
    issues: list[str] = []
    if row.get("etf") is not None:
        issues.append("无 etf_decision 但 row.etf 非空")
    etfs = row.get("etfs")
    if etfs not in (None, []):
        issues.append("无 etf_decision 但 row.etfs 非空")
    if bool(row.get("size_max_proven")):
        issues.append("无 etf_decision 但 size_max_proven=True")
    if str(row.get("size_max_label") or ""):
        issues.append("无 etf_decision 但 size_max_label 非空")
    for field in ("c4", "c5", "c6", "c4_metrics", "c5_metrics"):
        value = row.get(field)
        if value:
            issues.append(f"无 etf_decision 但 {field} 非空")
    speed = row.get("a_speed", 0.0)
    if speed is not None and not _close(speed, 0.0, abs_tol=0.0, rel_tol=0.0):
        issues.append(f"无 etf_decision 但 a_speed={speed!r} 非 0")
    cs = row.get("candidate_source_status")
    cs_checked = False
    if isinstance(cs, str) and cs.strip():
        cs_checked = True
        if cs not in _CANDIDATE_SOURCE_STATUSES:
            issues.append(f"candidate_source_status 非法：{cs!r}")
        else:
            expected_fail = _EMPTY_CANDIDATE_FAIL_REASON.get(cs)
            fail_reason = str(row.get("fail_reason") or "")
            fail_code = str(row.get("fail_reason_code") or "")
            if expected_fail is not None:
                effective = fail_code or fail_reason
                if effective != expected_fail:
                    issues.append(
                        f"candidate_source_status={cs} 与 fail_reason={fail_reason!r} 不匹配"
                    )
                elif fail_code and (not fail_reason.strip() or fail_reason == expected_fail):
                    issues.append(
                        f"candidate_source_status={cs} 的对外 fail_reason 仍是内部原因码"
                    )
            elif (fail_code or fail_reason) in _NON_EMPTY_CONFLICT_REASONS:
                issues.append(
                    f"candidate_source_status={cs} 但 fail_reason={fail_reason!r}"
                )
            expected_unverified = cs in (
                "A_single_source_nonempty",
                "A+B_historical_pit_partial",
                "A_confirmed_empty_B_unavailable",
            )
            if bool(row.get("candidate_unverified")) != expected_unverified:
                issues.append(
                    f"candidate_source_status={cs} 与 candidate_unverified="
                    f"{row.get('candidate_unverified')!r} 不一致"
                )
    elif row.get("status") == "selected" and cs is not None:
        issues.append("selected 行缺少 candidate_source_status")
    return issues, cs_checked


def _decision_row_issues(
    row: Mapping[str, Any],
    dec: Mapping[str, Any],
    unknown_field_state: dict[str, int],
) -> tuple[list[str], dict[str, int]]:
    issues: list[str] = []
    counts = {"candidates": 0, "pass": 0, "reject": 0, "unjudged": 0}
    etfs = row.get("etfs")
    if not isinstance(etfs, list) or not etfs:
        return ["etf_decision 存在但 etfs 为空/非法"], counts
    views: list[dict[str, Any]] = []
    for index, candidate in enumerate(etfs):
        if not isinstance(candidate, Mapping):
            issues.append(f"etfs[{index}] 非 mapping")
            continue
        view = _etf_candidate_view(candidate)
        views.append(view)
        issues.extend(_etf_candidate_issues(candidate, view))
        if view["pruned"]:
            # 提前停止深查的候选只可记统一短句，不得写成合格/不合格；规模与
            # 同口径同日证据另在 pass 分支核对。
            if candidate.get("verification_state") != "not_evaluated":
                issues.append(f"候选 {view['code']} 提前停止深查但 verification_state 非 not_evaluated")
            if candidate.get("verification_reason") != _ETF_PRUNED_TEXT:
                issues.append(f"候选 {view['code']} 提前停止深查的对外说明不是统一短句")
            if candidate.get("verification_label") != _ETF_PRUNED_TEXT:
                issues.append(f"候选 {view['code']} 提前停止深查的对外标签不是统一短句")
    counts["candidates"] = len(etfs)
    if len(views) != len(etfs):
        return issues, counts
    codes = [str(v["code"] or "") for v in views]
    if len(set(codes)) != len(codes):
        issues.append("候选 code 重复")

    active = [v for v in views if not v["pruned"]]
    pruned_views = [v for v in views if v["pruned"]]
    qualified = [v for v in active if v["state"] == "qualified"]
    unknown = [v for v in active if v["state"] == "unknown"]
    disqualified = [v for v in active if v["state"] == "disqualified"]
    qcodes = [
        v["code"]
        for v in sorted(qualified, key=functools.cmp_to_key(_etf_view_cmp))
    ]
    ucodes = sorted(v["code"] for v in unknown)
    dcodes = sorted(v["code"] for v in disqualified)

    if dec.get("qualified_candidates") != qcodes:
        issues.append(
            f"qualified_candidates={dec.get('qualified_candidates')!r} != {qcodes!r}"
        )
    if dec.get("unknown_candidates") != ucodes:
        issues.append(
            f"unknown_candidates={dec.get('unknown_candidates')!r} != {ucodes!r}"
        )
    if "unknown_count" in dec:
        unknown_field_state["present"] += 1
        got_count = dec.get("unknown_count")
        if (
            isinstance(got_count, bool)
            or not isinstance(got_count, int)
            or got_count != len(ucodes)
        ):
            issues.append(
                f"unknown_count={got_count!r} != len(unknown_candidates)={len(ucodes)}"
            )
    else:
        unknown_field_state["missing"] += 1

    status = dec.get("status")
    if status not in _ETF_STATUSES:
        issues.append(f"etf_decision.status 非法：{status!r}")
        return issues, counts
    counts[status] += 1
    row_status = row.get("status")
    fail_reason = str(row.get("fail_reason") or "")
    fail_code = str(row.get("fail_reason_code") or "")
    row_etf = row.get("etf")
    is_etf_fail = fail_reason in _ETF_FAIL_REASONS or fail_code in _ETF_FAIL_REASONS

    if status == "pass":
        if not qualified:
            issues.append("pass 但无合格候选")
        else:
            best = sorted(qualified, key=functools.cmp_to_key(_etf_view_cmp))[0]
            best_size = best["size"]
            best_code = best["code"]
            def _unknown_threat(v: Mapping[str, Any]) -> bool:
                if v["size"] is None or best_size is None:
                    return True
                if v["size"] < best_size:
                    tv, tb = _etf_tie_view(v["raw"]), _etf_tie_view(best["raw"])
                    return not (tv["shares_date"] and tv["nav_date"]
                                and tv["shares_date"] == tb["shares_date"]
                                and tv["nav_date"] == tb["nav_date"])
                return True
            threats = sorted(
                v["code"]
                for v in unknown
                if _unknown_threat(v)
            )
            # 只有同口径同日、未舍入规模严格更小的提前停止深查证据才可成立。
            _list_ok = dec.get("list_confirmed", True) is not False
            for v in pruned_views:
                tv, tb = _etf_tie_view(v["raw"]), _etf_tie_view(best["raw"])
                if not _list_ok:
                    issues.append(f"候选 {v['code']} 名单未完全确认却提前停止深查")
                if v["size"] is None or best_size is None or v["size"] >= best_size:
                    issues.append(
                        f"候选 {v['code']} 提前停止深查但未舍入规模未严格小于 {best_code}")
                if not (tv["shares_date"] and tv["nav_date"]
                        and tv["shares_date"] == tb["shares_date"]
                        and tv["nav_date"] == tb["nav_date"]):
                    issues.append(
                        f"候选 {v['code']} 与 {best_code} 的份额/净值实际日期并非同口径同日")
                basis = v["raw"].get("prune_basis")
                if not isinstance(basis, Mapping):
                    issues.append(f"候选 {v['code']} 提前停止深查缺少 prune_basis 证据")
                else:
                    if basis.get("reason") != "same_caliber_dates_size_strictly_smaller_than_qualified_best":
                        issues.append(f"候选 {v['code']} prune_basis.reason 非法")
                    if str(basis.get("best_code") or "") != str(best_code):
                        issues.append(f"候选 {v['code']} prune_basis.best_code 非已选最优")
                    if _decimal_strlike(basis.get("best_size_yuan")) != best_size:
                        issues.append(f"候选 {v['code']} prune_basis.best_size_yuan 与已选规模不符")
                    if _decimal_strlike(basis.get("candidate_size_yuan")) != v["size"]:
                        issues.append(f"候选 {v['code']} prune_basis.candidate_size_yuan 与候选规模不符")
                    for side, tvv in (("candidate", tv), ("best", tb)):
                        for field in ("shares_date", "nav_date"):
                            if str(basis.get(f"{side}_{field}") or "")[:10] != tvv[field]:
                                issues.append(
                                    f"候选 {v['code']} prune_basis.{side}_{field} 与冻结字段不符")
            if isinstance(dec.get("pruned_candidates"), list):
                want_pruned = sorted(v["code"] for v in pruned_views)
                if sorted(str(x) for x in dec.get("pruned_candidates") or []) != want_pruned:
                    issues.append(
                        f"pruned_candidates={dec.get('pruned_candidates')!r} != {want_pruned!r}")
            # 跟踪ETF名单未完全确认时，生产必须降为“未证实绝对最大”。
            if dec.get("list_confirmed") is False and bool(dec.get("size_max_proven")):
                issues.append("list_confirmed=False 却声称 size_max_proven=True")
            proven = (not threats) and dec.get("list_confirmed") is not False
            if str(dec.get("reason") or "") != "":
                issues.append(f"pass 决策 reason 应为空：{dec.get('reason')!r}")
            if dec.get("selected_code") != best_code:
                issues.append(
                    f"selected_code={dec.get('selected_code')!r} != {best_code!r}"
                )
            if bool(dec.get("size_max_proven")) != proven:
                issues.append(
                    f"size_max_proven={dec.get('size_max_proven')!r} != {proven}"
                )
            if bool(row.get("size_max_proven")) != proven:
                issues.append(
                    f"row.size_max_proven={row.get('size_max_proven')!r} != {proven}"
                )
            if row_etf != best["raw"]:
                issues.append("row.etf 不是 oracle 选出的最大合格候选对象")
            want_label = "" if proven else SIZE_MAX_UNPROVEN_LABEL
            if str(row.get("size_max_label") or "") != want_label:
                issues.append(
                    f"size_max_label={row.get('size_max_label')!r} != {want_label!r}"
                )
            issues.extend(_etf_oracle_object_issues(
                dec,
                status="pass",
                reason=(
                    "qualified_max_proven" if proven else "qualified_max_unproven"
                ),
                selected_code=best_code,
                size=best_size,
                threats=threats,
            ))
            if row_status == "selected":
                if fail_reason:
                    issues.append(f"selected 行 fail_reason 非空：{fail_reason!r}")
            elif row_status in ("rejected", "unjudged"):
                if is_etf_fail:
                    issues.append(
                        f"ETF pass 但行终态={row_status} 且 fail_reason={fail_reason!r}"
                    )
            else:
                issues.append(f"ETF pass 但行 status 非法：{row_status!r}")
    elif status == "reject":
        if qualified or unknown:
            issues.append("reject 但存在 qualified/unknown 候选分类")
        if dec.get("list_confirmed") is False:
            issues.append("reject 但候选名单未完全确认")
        if dec.get("selected_code") is not None:
            issues.append(f"reject 但 selected_code={dec.get('selected_code')!r}")
        if bool(dec.get("size_max_proven")):
            issues.append("reject 但 size_max_proven=True")
        if bool(row.get("size_max_proven")) or str(row.get("size_max_label") or ""):
            issues.append("reject 但 row.size_max_proven/size_max_label 非空")
        expected_reject_fail = dec.get("reason_text") or dec.get("reason")
        if row_status != "rejected" or fail_reason != expected_reject_fail:
            issues.append(
                f"reject 行终态不一致：row={row_status}/{fail_reason!r} "
                f"dec={status}/{dec.get('reason')!r}"
            )
        if not disqualified:
            issues.append("reject 但无不合格候选")
        else:
            lifecycle = [
                v for v in disqualified
                if v["raw"].get("lifecycle_disqualified") is True
            ]
            if lifecycle:
                best = sorted(lifecycle, key=lambda v: v["code"])[0]
            else:
                best = sorted(
                    disqualified,
                    key=lambda v: (
                        -(v["size"] if v["size"] is not None else Decimal(0)),
                        v["code"],
                    ),
                )[0]
            if row_etf != best["raw"]:
                issues.append("reject 时 row.etf 不是 oracle 选出的最大不合格候选对象")
            if lifecycle:
                want_reason = str(
                    best["raw"].get("lifecycle_reject_reason_code")
                    or "etf_terminated_liquidated"
                )
            else:
                tier = str(best["raw"].get("tier") or "")
                want_reason = {
                    "L2": "etf_premium_over_5",
                    "L1": "etf_not_tradable",
                }.get(tier, "size_below_2yi")
            if dec.get("reason") != want_reason:
                issues.append(
                    f"reject reason={dec.get('reason')!r} != {want_reason!r}"
                )
        oracle_obj = dec.get("oracle")
        if isinstance(oracle_obj, Mapping) and "size_yuan" in oracle_obj:
            issues.append("reject oracle 对象不应带 size_yuan")
        issues.extend(_etf_oracle_object_issues(
            dec,
            status="reject",
            reason="all_disqualified",
            selected_code=None,
            threats=[],
        ))
    else:  # unjudged
        if qualified:
            issues.append("unjudged 但存在合格候选")
        if dec.get("selected_code") is not None:
            issues.append(f"unjudged 但 selected_code={dec.get('selected_code')!r}")
        if bool(dec.get("size_max_proven")) or bool(row.get("size_max_proven")):
            issues.append("unjudged 但 size_max_proven=True")
        if str(row.get("size_max_label") or ""):
            issues.append("unjudged 但 size_max_label 非空")
        unknown_raw = [
            v["raw"]
            for v in views
            if v["state"] == "unknown"
        ]
        if not unknown:
            issues.append("unjudged 但无 unknown 候选")
        if unknown:
            stale_only = all(v["stale"] for v in unknown)
            want_reason = "etf_price_stale" if stale_only else "etf_data_incomplete"
            want_oracle_reason = "no_qualified_with_unknown"
        else:
            # 仅已知候选不达标且名单不完整：不得 reject，统一资料不全。
            want_reason = "list_unconfirmed"
            want_oracle_reason = "list_unconfirmed"
            if dec.get("list_confirmed") is not False:
                issues.append("unjudged 但无 unknown 且名单已确认完整（应 reject）")
        if dec.get("reason") != want_reason:
            issues.append(
                f"unjudged reason={dec.get('reason')!r} != {want_reason!r}"
            )
        expected_etf = unknown_raw[0] if unknown_raw else None if want_reason == "list_unconfirmed" else row_etf
        if row_etf != expected_etf:
            issues.append("unjudged 时 row.etf 不是原始顺序首个 unknown 候选")
        reason_text = dec.get("reason_text")
        if isinstance(reason_text, str) and reason_text.strip():
            if (row_status != "unjudged" or fail_reason != reason_text
                    or (fail_code or str(dec.get("reason") or "")) != dec.get("reason")):
                issues.append(
                    f"unjudged 行终态不一致：row={row_status}/{fail_reason!r} "
                    f"dec={status}/{dec.get('reason')!r}/{reason_text!r}"
                )
        elif row_status != "unjudged" or fail_reason != dec.get("reason"):
            issues.append(
                f"unjudged 行终态不一致：row={row_status}/{fail_reason!r} "
                f"dec={status}/{dec.get('reason')!r}"
            )
        issues.extend(_etf_oracle_object_issues(
            dec,
            status="unjudged",
            reason=want_oracle_reason,
            selected_code=None,
            threats=[],
        ))
    return issues, counts


def evaluate_etf_full(
    results: Mapping[str, Any], claims: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """A) 独立核对全量 ETF 候选分类/规模/最大选择/threat/终态。"""
    rows = _rows_of(results)
    params = results.get("params") if isinstance(results.get("params"), Mapping) else {}
    bad: list[str] = []
    pre_issues: list[str] = []
    min_size_yi = _number_param(params, "etf_size_min_yi", 2.0)
    if not _close(min_size_yi, 2.0, abs_tol=1e-12, rel_tol=0.0):
        pre_issues.append(
            f"params.etf_size_min_yi={params.get('etf_size_min_yi')!r} != 2.0（冻结阈值）"
        )
    if isinstance(claims, Mapping):
        thresholds = claims.get("thresholds")
        if isinstance(thresholds, Mapping) and "etf_size_min_yi" in thresholds:
            if not _close(
                thresholds.get("etf_size_min_yi"), 2.0, abs_tol=1e-12, rel_tol=0.0
            ):
                pre_issues.append(
                    "claims.thresholds.etf_size_min_yi="
                    f"{thresholds.get('etf_size_min_yi')!r} != 2.0"
                )
    if pre_issues:
        bad.append("；".join(pre_issues))

    unknown_field_state = {"present": 0, "missing": 0}
    decision_counts = {"pass": 0, "reject": 0, "unjudged": 0}
    candidate_total = 0
    with_decision = 0
    without_decision = 0
    cs_checked = 0
    legacy_cs_missing = 0
    bad_rows: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            bad.append(f"行不是 mapping：{type(row).__name__}")
            continue
        key = _row_key(row)
        dec = row.get("etf_decision")
        if isinstance(dec, Mapping) and dec:
            with_decision += 1
            issues, counts = _decision_row_issues(row, dec, unknown_field_state)
            candidate_total += counts["candidates"]
            for name in decision_counts:
                decision_counts[name] += counts[name]
            if issues:
                bad_rows.add(key)
                bad.append(f"{key}: " + "；".join(issues))
        else:
            without_decision += 1
            issues, checked = _no_decision_row_issues(row)
            if checked:
                cs_checked += 1
            else:
                legacy_cs_missing += 1
            if issues:
                bad_rows.add(key)
                bad.append(f"{key}: " + "；".join(issues))

    unsupported: list[dict[str, str]] = [
        {
            "leaf": "etfs[].verification_reason / etf_decision.note",
            "status": "not_applicable",
            "detail": "中文解释文案不参与独立复算；分类、规模、最大/threat/终态已核对。",
        }
    ]
    if unknown_field_state["missing"]:
        unsupported.append({
            "leaf": "etf_decision.unknown_count",
            "status": "not_frozen",
            "detail": (
                f"v463 冻结结果有 {unknown_field_state['missing']} 行未写 unknown_count；"
                "oracle 按 len(unknown_candidates) 派生，仅在字段存在时核对。"
                "建议生产补 unknown_count，届时本检查自动覆盖。"
            ),
        })

    coverage = {
        "required": len(rows),
        "covered": len(rows) - len(bad_rows),
        "rows": len(rows),
        "rows_ok": len(rows) - len(bad_rows),
        "with_etf_decision": with_decision,
        "without_etf_decision": without_decision,
        "candidate_source_status_checked": cs_checked,
        "legacy_rows_without_candidate_source_status": legacy_cs_missing,
        "candidates": candidate_total,
        "decisions": decision_counts,
        "unknown_count_field_present": unknown_field_state["present"],
        "unknown_count_derived_only": unknown_field_state["missing"],
    }
    return {
        "id": "oracle.etf_full",
        "ok": not bad,
        "bad": bad,
        "detail": {
            "scope": "全部行：112 个 etf_decision 候选分类/Decimal规模/最大/threat/终态 + 无决策行结构不变量",
            "decisions": decision_counts,
            "candidates": candidate_total,
            "unknown_count_note": "字段缺失时按 unknown_candidates 长度派生，不伪造已冻结字段",
        },
        "coverage": coverage,
        "unsupported": unsupported,
    }


# ------------------------------------------------------------------ C6 oracle
def _quarter_index(value: Any) -> int:
    if not isinstance(value, str):
        raise TypeError("报告期必须是 ISO 日期字符串")
    day = dt.date.fromisoformat(value)
    return day.year * 4 + (day.month - 1) // 3


def _quarter_end_from_index(qidx: int) -> str:
    year, q0 = divmod(qidx, 4)
    month = q0 * 3 + 3
    day = 31 if month in (3, 12) else 30
    return dt.date(year, month, day).isoformat()


def _missing_quarter_ends(prev_period: str, cur_period: str) -> list[str]:
    """严格按自然季度序号算 (prev, cur) 之间缺失的季末日期。"""
    a, b = _quarter_index(prev_period), _quarter_index(cur_period)
    if b - a <= 1:
        return []
    return [_quarter_end_from_index(q) for q in range(a + 1, b)]


def _c6_part_text(metric: str, prev: Decimal | None, cur: Decimal | None) -> str:
    """按生产文案口径生成单指标 parts 文本（Decimal 算术 + ROUND_HALF_EVEN）。"""
    label = C6_LABELS.get(metric)
    if label is None:
        raise ValueError(f"未知指标 {metric!r}")
    if prev is None or cur is None:
        return f"{label}：缺数据"
    if prev == 0:
        return f"{label}：未上升" if cur <= prev else f"{label}：上升（上期为0，%不适用）"
    with localcontext() as ctx:
        ctx.prec = 50
        chg = (cur - prev) / abs(prev) * Decimal("100")
        quant = chg.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    text = f"{quant:+.2f}%"
    return f"{label}：{text}"


def evaluate_c6_parts_derived(results: Mapping[str, Any]) -> dict[str, Any]:
    """B) 用冻结 metric_pairs/gap_states/anomaly_periods 重算 c6.parts 与派生字段。"""
    rows = _rows_of(results)
    bad: list[str] = []
    bad_rows: set[str] = set()
    rows_with_c6 = 0
    with_pairs = 0
    early_anomaly = 0
    early_insufficient = 0
    skipped_no_pairs = 0
    skipped_rows: list[str] = []
    metrics_checked = 0
    parts_ok_rows = 0
    periods_checked = 0

    for row in rows:
        if not isinstance(row, Mapping):
            continue
        c6 = row.get("c6")
        if not isinstance(c6, Mapping) or not c6:
            continue
        key = _row_key(row)
        rows_with_c6 += 1
        issues: list[str] = []
        oi_raw = c6.get("oracle_inputs")
        oi = oi_raw if isinstance(oi_raw, Mapping) else {}
        pairs_raw = c6.get("metric_pairs")
        pairs = pairs_raw if isinstance(pairs_raw, Mapping) else {}
        parts = c6.get("parts")

        periods_ok = False
        periods: list[str] = []
        raw_periods = c6.get("periods")
        if "periods" in c6:
            if (
                not isinstance(raw_periods, list)
                or len(raw_periods) != 2
                or not all(isinstance(x, str) for x in raw_periods)
            ):
                issues.append(f"c6.periods 非法：{raw_periods!r}")
            else:
                periods = list(raw_periods)
                try:
                    gap = _quarter_index(periods[1]) - _quarter_index(periods[0])
                except (TypeError, ValueError):
                    issues.append(f"c6.periods 不是合法 ISO 日期：{periods!r}")
                else:
                    periods_checked += 1
                    periods_ok = True
                    if gap < 1:
                        issues.append(f"interval_quarters 非法：期末早于/等于期初 {periods!r}")
                    if c6.get("interval_quarters") != gap:
                        issues.append(
                            f"interval_quarters={c6.get('interval_quarters')!r} != {gap}"
                        )
                    want_missing = _missing_quarter_ends(periods[0], periods[1])
                    if c6.get("missing_quarters") != want_missing:
                        issues.append(
                            f"missing_quarters={c6.get('missing_quarters')!r} "
                            f"!= {want_missing!r}"
                        )
                    if oi:
                        if oi.get("period_gap") != gap:
                            issues.append(
                                f"oracle_inputs.period_gap={oi.get('period_gap')!r} != {gap}"
                            )
                        gs_oi = oi.get("gap_states")
                        if not isinstance(gs_oi, list) or any(
                            not isinstance(s, str) for s in gs_oi
                        ):
                            issues.append("oracle_inputs.gap_states 必须是 list[str]")
                            gs_oi = []
                        if len(gs_oi) != len(want_missing):
                            issues.append(
                                f"oracle_inputs.gap_states 长度 {len(gs_oi)} "
                                f"!= 缺失季度数 {len(want_missing)}"
                            )
                        if "gap_states" in c6:
                            c6_gs = c6.get("gap_states")
                            if not isinstance(c6_gs, list) or list(c6_gs) != list(gs_oi):
                                issues.append(
                                    f"c6.gap_states={c6_gs!r} != oracle_inputs.gap_states={gs_oi!r}"
                                )
                        elif gs_oi:
                            issues.append("c6 缺 gap_states 但 oracle_inputs.gap_states 非空")
                        if not want_missing and gs_oi:
                            issues.append("无缺失季度但 oracle_inputs.gap_states 非空")

        anomaly = c6.get("anomaly_periods")
        if anomaly is not None:
            if not isinstance(anomaly, list) or any(
                not isinstance(x, str) for x in anomaly
            ):
                issues.append(f"anomaly_periods 非法：{anomaly!r}")
            elif periods_ok and any(x not in periods for x in anomaly):
                issues.append(f"anomaly_periods={anomaly!r} 不在两期端点 {periods!r} 中")
        if oi and bool(oi.get("g_anomaly")) != bool(anomaly):
            issues.append(
                f"oracle_inputs.g_anomaly={oi.get('g_anomaly')!r} "
                f"与 anomaly_periods={anomaly!r} 不一致"
            )
        if "passed" in c6 and "status" in c6:
            if bool(c6.get("passed")) != (c6.get("status") == "pass"):
                issues.append(
                    f"c6.passed={c6.get('passed')!r} 与 status={c6.get('status')!r} 不一致"
                )

        if not pairs:
            if oi.get("g_anomaly"):
                early_anomaly += 1
                if parts not in (None, {}):
                    issues.append("g_anomaly 早退行的 parts 应为空")
                if not anomaly:
                    issues.append("g_anomaly=True 但缺 anomaly_periods 证据")
            elif oi.get("insufficient_periods"):
                early_insufficient += 1
                if parts not in (None, {}):
                    issues.append("insufficient_periods 早退行的 parts 应为空")
                if periods_ok:
                    issues.append("insufficient_periods 行不应有 periods")
            else:
                skipped_no_pairs += 1
                skipped_rows.append(key)
            if issues:
                bad_rows.add(key)
                bad.append(f"{key}: " + "；".join(issues))
            continue

        with_pairs += 1
        if oi.get("g_anomaly"):
            issues.append("g_anomaly 行不应有 metric_pairs")
        if oi.get("insufficient_periods"):
            issues.append("insufficient_periods 行不应有 metric_pairs")
        if not isinstance(parts, Mapping):
            issues.append("metric_pairs 存在但 c6.parts 缺失/非 mapping")
        else:
            want_keys = set(str(k) for k in pairs.keys())
            got_keys = set(str(k) for k in parts.keys())
            if got_keys != want_keys:
                issues.append(
                    f"parts 指标集合 {sorted(got_keys)!r} != metric_pairs {sorted(want_keys)!r}"
                )
            row_parts_ok = got_keys == want_keys
            missing_any = False
            decline_any = False
            for metric in sorted(want_keys):
                pair = pairs.get(metric)
                label = C6_LABELS.get(metric)
                if label is None:
                    issues.append(f"metric_pairs 含未知指标 {metric!r}")
                    row_parts_ok = False
                    continue
                if not isinstance(pair, Mapping):
                    issues.append(f"metric_pairs.{metric} 非 mapping")
                    row_parts_ok = False
                    continue
                if "prev" not in pair or "current" not in pair:
                    issues.append(f"metric_pairs.{metric} 缺 prev/current")
                    row_parts_ok = False
                    continue
                ok_prev, prev = _num_or_none(pair.get("prev"))
                ok_cur, cur = _num_or_none(pair.get("current"))
                if not ok_prev or not ok_cur:
                    issues.append(f"metric_pairs.{metric} prev/current 非数值")
                    row_parts_ok = False
                    continue
                if prev is None or cur is None:
                    missing_any = True
                else:
                    metrics_checked += 1
                    if cur <= prev:
                        decline_any = True
                try:
                    want = _c6_part_text(metric, prev, cur)
                    if metric == "PB" and (prev is None or cur is None) and oi.get("missing_parent_equity"):
                        want = C5_REASON_MISSING_PARENT_EQUITY
                except Exception as exc:  # noqa: BLE001
                    issues.append(f"parts.{metric} 无法重算：{type(exc).__name__}: {exc}")
                    row_parts_ok = False
                    continue
                got = parts.get(metric)
                if got != want:
                    issues.append(f"parts.{metric}={got!r} != {want!r}")
                    row_parts_ok = False
            if oi:
                if bool(oi.get("missing_fields")) != missing_any:
                    issues.append(
                        f"oracle_inputs.missing_fields={oi.get('missing_fields')!r} "
                        f"!= 端点缺值复算 {missing_any}"
                    )
                if bool(oi.get("confirmed_decline")) != decline_any:
                    issues.append(
                        f"oracle_inputs.confirmed_decline={oi.get('confirmed_decline')!r} "
                        f"!= 端点不上升复算 {decline_any}"
                    )
            if row_parts_ok:
                parts_ok_rows += 1
        if issues:
            bad_rows.add(key)
            bad.append(f"{key}: " + "；".join(issues))

    unsupported: list[dict[str, str]] = [
        {
            "leaf": "c6.metric_pairs.prev/current（原始财务端点）",
            "status": "requires_raw_financials",
            "detail": (
                "results 只冻结了归一化后的 float 端点，没有可见日截断后的原始财报点/"
                "PE-PB-PS 财务口径；本 oracle 只验证 parts/period/gap/oracle_inputs "
                "由 metric_pairs 派生是否自洽，不声称验证原始财务数值。"
            ),
        },
        {
            "leaf": "c6.streaks / c6.detail / c6.verification",
            "status": "requires_raw_financials",
            "detail": (
                "连涨季数、detail 文案与缺口核查证据需完整可见日财务序列/fs_gaps 回执；"
                "当前仅核对 parts 叶子与两期端点/gap 派生。"
            ),
        },
    ]
    if skipped_no_pairs:
        unsupported.append({
            "leaf": "c6.parts（无 metric_pairs 的行）",
            "status": "not_applicable",
            "detail": (
                f"{len(skipped_rows)} 行有 c6 但无 metric_pairs（非 anomaly/insufficient "
                "早退，旧夹具或字段缺省）：无法由派生输入重算，已跳过并记入 coverage，不伪造通过。"
            ),
        })

    coverage = {
        "required": rows_with_c6,
        "covered": rows_with_c6 - len(bad_rows),
        "rows_with_c6": rows_with_c6,
        "rows_with_metric_pairs": with_pairs,
        "rows_early_anomaly": early_anomaly,
        "rows_early_insufficient": early_insufficient,
        "rows_skipped_no_metric_pairs": skipped_no_pairs,
        "skipped_no_metric_pairs": skipped_rows[:50],
        "metrics_checked": metrics_checked,
        "parts_ok_rows": parts_ok_rows,
        "periods_checked": periods_checked,
    }
    return {
        "id": "oracle.c6_parts_derived",
        "ok": not bad,
        "bad": bad,
        "detail": {
            "scope": "派生输入自洽：metric_pairs→parts/两期值/gap_states/anomaly_periods/oracle_inputs；不是原始财务 oracle",
            "metrics_checked": metrics_checked,
            "parts_ok_rows": parts_ok_rows,
        },
        "coverage": coverage,
        "unsupported": unsupported,
    }


# ------------------------------------------------------------------ A speed oracle
def build_a_speed_inputs(results: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """仅抽取 ``_a_speed`` 公式所需输入（绝不含生产 a_speed）。

    返回 ``{area:code: {"low_metrics": [...], "metrics": {m: {
    "best_pair": [n1, n2], "quarters": {str(n): {"ev_mean_net": v,
    "true_median_net": v}}}}}}``。生产后续若精简 results 行，需要把返回结构中
    这些字段（尤其 c4 quarters 的 ``ev_mean_net`` / ``true_median_net`` 与
    ``best_pair`` / ``low_metrics``）额外冻结；当前 v463 已包含在
    ``row.c4`` / ``row.low_metrics`` 中，无需新增文件。
    """
    out: dict[str, dict[str, Any]] = {}
    for row in _rows_of(results):
        if not isinstance(row, Mapping):
            continue
        low = [str(m) for m in (row.get("low_metrics") or [])]
        c4 = row.get("c4") if isinstance(row.get("c4"), Mapping) else {}
        metrics: dict[str, Any] = {}
        for metric in low:
            block = c4.get(metric)
            if not isinstance(block, Mapping):
                continue
            pair = list(block.get("best_pair") or [])
            qmap = {
                q.get("quarter"): q
                for q in (block.get("quarters") or [])
                if isinstance(q, Mapping)
            }
            quarters: dict[str, Any] = {}
            for n in pair:
                q = qmap.get(n)
                if isinstance(q, Mapping):
                    quarters[str(n)] = {
                        "ev_mean_net": q.get("ev_mean_net"),
                        "true_median_net": q.get("true_median_net"),
                    }
            metrics[metric] = {"best_pair": pair, "quarters": quarters}
        out[_row_key(row)] = {"low_metrics": low, "metrics": metrics}
    return out


def _a_speed_from_inputs(inputs: Mapping[str, Any]) -> tuple[float, dict[str, Any]]:
    means: list[float] = []
    medians: list[float] = []
    blocks = 0
    for metric in inputs.get("low_metrics") or []:
        c = (inputs.get("metrics") or {}).get(metric) or {}
        pair = c.get("best_pair") or []
        if not isinstance(pair, list):
            raise ValueError(f"{metric}.best_pair 必须是 list")
        qmap = c.get("quarters") or {}
        for n in pair:
            if isinstance(n, bool) or not isinstance(n, int) or n <= 0:
                raise ValueError(f"{metric}.best_pair 含非法季度 N={n!r}")
            q = qmap.get(str(n)) if isinstance(qmap, Mapping) else None
            if not isinstance(q, Mapping):
                continue
            ev = q.get("ev_mean_net")
            if ev is not None:
                base = 1.0 + float(ev)
                if base > 0:
                    means.append(base ** (1.0 / n) - 1.0)
            tm = q.get("true_median_net")
            if tm is not None:
                base = 1.0 + float(tm)
                if base > 0:
                    medians.append(base ** (1.0 / n) - 1.0)
            blocks += 1
    cmean = sum(means) / len(means) if means else 0.0
    tmean = sum(medians) / len(medians) if medians else 0.0
    return (cmean + tmean) / 2.0, {
        "c4_mean_blocks": len(means),
        "c4_median_blocks": len(medians),
        "pair_blocks": blocks,
    }


def evaluate_a_speed(results: Mapping[str, Any]) -> dict[str, Any]:
    """C) 独立重算入选行 a_speed（容差 1e-9）并核对非入选行恒为 0.0。"""
    rows = _rows_of(results)
    inputs = build_a_speed_inputs(results)
    bad: list[str] = []
    selected_required = 0
    selected_covered = 0
    selected_skipped: list[str] = []
    nonselected_checked = 0
    max_abs_diff = 0.0
    per_row: dict[str, float] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        key = _row_key(row)
        status = row.get("status")
        reported = row.get("a_speed", 0.0)
        if status == "selected":
            selected_required += 1
            inp = inputs.get(key) or {}
            has_c4 = isinstance(row.get("c4"), Mapping) and bool(row.get("c4"))
            if not inp.get("metrics") and not has_c4:
                # 旧夹具（delivery_fixture）没有 c4 季度明细：只能跳过并记覆盖缺口。
                selected_skipped.append(key)
                continue
            try:
                expected, detail = _a_speed_from_inputs(inp)
            except Exception as exc:  # noqa: BLE001
                bad.append(f"{key}: a_speed 输入非法：{type(exc).__name__}: {exc}")
                continue
            if not inp.get("metrics"):
                selected_skipped.append(key)
                bad.append(f"{key}: 入选行有 c4 但缺 best_pair/quarters 明细，无法独立复核 a_speed")
                continue
            if _finite_number(reported) is None:
                bad.append(f"{key}: row.a_speed 非数值：{reported!r}")
                continue
            diff = abs(float(reported) - expected)
            max_abs_diff = max(max_abs_diff, diff)
            if diff > 1e-9:
                bad.append(
                    f"{key}: a_speed={reported!r} != 独立重算 {expected!r}（|diff|={diff:.3g} > 1e-9）"
                )
            else:
                selected_covered += 1
            per_row[key] = expected
        else:
            nonselected_checked += 1
            if reported is None:
                bad.append(f"{key}: 非入选行缺 a_speed 字段")
            elif not _close(reported, 0.0, abs_tol=0.0, rel_tol=0.0):
                bad.append(
                    f"{key}: 非入选行 a_speed={reported!r} 应为 0.0"
                )

    unsupported: list[dict[str, str]] = [
        {
            "leaf": "a_speed 的输入本身（c4 quarters ev_mean_net / true_median_net）",
            "status": "requires_raw_returns",
            "detail": (
                "a_speed 聚合公式已独立重算；其输入来自 c4 季度净期望/真实中位数，"
                "原始季度收益序列未冻结，输入本身的收益层复算归 c4/c5 明细 oracle "
                "的 requires_raw_returns 范围。"
            ),
        }
    ]
    if selected_skipped:
        unsupported.append({
            "leaf": "入选行 a_speed（缺 c4 季度明细）",
            "status": "not_applicable",
            "detail": (
                f"{len(selected_skipped)} 个入选行没有 c4/best_pair/quarters 明细"
                "（多为旧夹具）：无法独立复算，已记入 coverage.selected_skipped，不伪造通过。"
            ),
        })
    coverage = {
        "required": selected_required,
        "covered": selected_covered,
        "selected_required": selected_required,
        "selected_covered": selected_covered,
        "selected_skipped_missing_inputs": selected_skipped[:50],
        "selected_skipped_count": len(selected_skipped),
        "nonselected_zero_checked": nonselected_checked,
        "max_abs_diff": max_abs_diff,
        "tolerance": 1e-9,
    }
    return {
        "id": "oracle.a_speed",
        "ok": not bad,
        "bad": bad,
        "detail": {
            "scope": "入选行由 c4 季度净期望/真实中位独立重算 a_speed；非入选行按契约核对 0.0",
            "max_abs_diff": max_abs_diff,
            "recomputed": per_row,
        },
        "coverage": coverage,
        "unsupported": unsupported,
    }


# ------------------------------------------------------------------ C4/C5 oracle
def _add_months(day: dt.date, months: int) -> dt.date:
    year = day.year + (day.month - 1 + months) // 12
    month = (day.month - 1 + months) % 12 + 1
    return dt.date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _expanding_percentiles_missing(
    values: Sequence[Any],
) -> list[float | None]:
    """独立扩张分位：PC估值排序（非负在前、负值在后、同号升序；key=(x<0,x)）、
    平均秩、100 日暖机、缺失与零值不填充。"""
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
            out.append(None)      # PE/PB/PS 倍数为 0 无定义：按缺失跳过、不排最低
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


def _gate_mask(pcts: Sequence[float | None]) -> list[bool]:
    out = [False] * len(pcts)
    seen_lo = seen_hi = False
    for i, p in enumerate(pcts):
        if p is None:
            continue
        if p <= LOW_ZONE:
            seen_lo = True
        if p > 0.80:
            seen_hi = True
        out[i] = (i >= VALUATION_WINDOW - 1) and seen_lo and seen_hi
    return out


def _gate_summary(
    pcts: Sequence[float | None], mask: Sequence[bool]
) -> dict[str, Any]:
    valid = 0
    seen_lo = seen_hi = False
    for p in pcts:
        if p is None:
            continue
        valid += 1
        if p <= LOW_ZONE:
            seen_lo = True
        if p > 0.80:
            seen_hi = True
    first = next((i for i, v in enumerate(mask) if v), None)
    return {
        "ready": bool(mask[-1]) if mask else False,
        "first_active": first,
        "valid": valid,
        "seen_low": seen_lo,
        "seen_high": seen_hi,
        "warmup": VALUATION_WINDOW,
        "low": LOW_ZONE,
        "high": 0.80,
        "active_days": sum(1 for x in mask if x),
    }


def _series_map_from(oracle_inputs: Any) -> Mapping[str, Any] | None:
    if oracle_inputs is None:
        return None
    if not isinstance(oracle_inputs, Mapping):
        raise TypeError("oracle_inputs 必须是 Mapping（oracle_inputs.json 解码对象或 series）")
    inner = oracle_inputs.get("series")
    if isinstance(inner, Mapping):
        return inner
    return oracle_inputs


def _trade_exists_by_day(
    days: Sequence[dt.date], max_quarters: int
) -> tuple[list[bool], list[list[bool]]]:
    """按生产 TradingCalendar 口径：T+1 买入、买入日+3N 自然月顺延，算交易是否存在。"""
    n = len(days)
    any_exists = [False] * n
    q_exists = [[False] * (max_quarters + 1) for _ in range(n)]
    for i, day in enumerate(days):
        buy_i = bisect.bisect_right(days, day)
        if buy_i >= n:
            continue
        buy = days[buy_i]
        for q in range(1, max_quarters + 1):
            raw_exit = _add_months(buy, 3 * q)
            exit_i = bisect.bisect_left(days, raw_exit)
            if exit_i < n:
                q_exists[i][q] = True
                any_exists[i] = True
    return any_exists, q_exists


def _check_entry_identities(
    row: Mapping[str, Any],
    src: str,
    metric: str,
    value: Mapping[str, Any],
    *,
    max_quarters: int,
    annual_fee: float | None,
    trade_cost: float,
    low_zone: float,
    width: float,
    flags_ok_expected: set[str] | None,
) -> tuple[list[str], bool]:
    """核对单条 c4/c5 明细的内部恒等式；返回 (问题, 是否含 quarters 明细)。"""
    issues: list[str] = []
    if not isinstance(value, Mapping):
        return [f"{src}.{metric} 非 mapping"], False
    if "quarters" not in value and "best_pair" not in value:
        return [], False
    qs_raw = value.get("quarters")
    if not isinstance(qs_raw, list):
        issues.append(f"{src}.{metric}.quarters 非 list")
        return issues, True
    quarters = qs_raw
    if quarters:
        if len(quarters) != max_quarters:
            issues.append(
                f"{src}.{metric}.quarters 长度 {len(quarters)} != max_quarters={max_quarters}"
            )
        for index, q in enumerate(quarters):
            if not isinstance(q, Mapping):
                issues.append(f"{src}.{metric}.quarters[{index}] 非 mapping")
                continue
            if q.get("quarter") != index + 1:
                issues.append(
                    f"{src}.{metric}.quarters[{index}].quarter={q.get('quarter')!r} != {index + 1}"
                )
        for q in quarters:
            if not isinstance(q, Mapping):
                continue
            qi = q.get("quarter")
            qlabel = f"{src}.{metric}.Q{qi}"
            n = q.get("n")
            if isinstance(n, bool) or not isinstance(n, int) or n < 0:
                issues.append(f"{qlabel}.n 非法：{n!r}")
                continue
            win_n, loss_n, zero_n = q.get("win_n"), q.get("loss_n"), q.get("zero_n")
            if any(
                isinstance(x, bool) or not isinstance(x, int) or x < 0
                for x in (win_n, loss_n, zero_n)
            ):
                issues.append(f"{qlabel} win_n/loss_n/zero_n 非法")
                continue
            if n != win_n + loss_n + zero_n:
                issues.append(
                    f"{qlabel}.n={n} != win_n+loss_n+zero_n={win_n + loss_n + zero_n}"
                )
            if n == 0:
                for field in (
                    "win_rate",
                    "cost",
                    "ev_mean",
                    "ev_med",
                    "ev_mean_net",
                    "ev_med_net",
                    "true_median_net",
                ):
                    if q.get(field) is not None:
                        issues.append(f"{qlabel}.{field} 应在 n=0 时为空")
                if q.get("pl_inf"):
                    issues.append(f"{qlabel}.pl_inf 应在 n=0 时为 False")
                continue
            if not _close(q.get("win_rate"), win_n / n, abs_tol=1e-12, rel_tol=1e-12):
                issues.append(
                    f"{qlabel}.win_rate={q.get('win_rate')!r} != {win_n / n!r}"
                )
            if annual_fee is None:
                issues.append(f"{qlabel} 无法核对 cost：row.etf.fee 缺失")
            else:
                want_cost = annual_fee * (qi / 4.0) + trade_cost
                if not _close(q.get("cost"), want_cost, abs_tol=1e-12, rel_tol=1e-12):
                    issues.append(f"{qlabel}.cost={q.get('cost')!r} != {want_cost!r}")
            if not _close(q.get("avg_ret"), q.get("ev_mean"), abs_tol=1e-12, rel_tol=1e-12):
                issues.append(
                    f"{qlabel}.avg_ret={q.get('avg_ret')!r} != ev_mean={q.get('ev_mean')!r}"
                )
            ev_mean, cost = q.get("ev_mean"), q.get("cost")
            if ev_mean is not None and cost is not None:
                if not _close(
                    q.get("ev_mean_net"), ev_mean - cost, abs_tol=1e-12, rel_tol=1e-12
                ):
                    issues.append(
                        f"{qlabel}.ev_mean_net={q.get('ev_mean_net')!r} != ev_mean-cost="
                        f"{ev_mean - cost!r}"
                    )
            ev_med = q.get("ev_med")
            if ev_med is not None and cost is not None:
                if not _close(
                    q.get("ev_med_net"), ev_med - cost, abs_tol=1e-12, rel_tol=1e-12
                ):
                    issues.append(
                        f"{qlabel}.ev_med_net={q.get('ev_med_net')!r} != ev_med-cost="
                        f"{ev_med - cost!r}"
                    )
            wm, lm = q.get("win_mean"), q.get("loss_mean")
            if win_n > 0 and loss_n > 0:
                if wm is None or lm is None or lm == 0:
                    issues.append(f"{qlabel} 同时有盈有亏时均值缺失/亏损均值=0")
                else:
                    if not _close(q.get("plr"), abs(wm / lm), abs_tol=1e-9, rel_tol=1e-9):
                        issues.append(
                            f"{qlabel}.plr={q.get('plr')!r} != |win_mean/loss_mean|={abs(wm / lm)!r}"
                        )
            elif win_n > 0 and loss_n == 0:
                if q.get("plr") is not None or q.get("pl_inf") is not True:
                    issues.append(f"{qlabel} 全胜时 plr 应为 None 且 pl_inf=True")
            elif win_n == 0 and loss_n > 0:
                if not _close(q.get("plr"), 0.0, abs_tol=1e-12, rel_tol=0.0):
                    issues.append(f"{qlabel}.plr 应为 0.0（无盈利样本）")
                if q.get("pl_inf") is not False:
                    issues.append(f"{qlabel}.pl_inf 应为 False")
            wmed, lmed = q.get("win_median"), q.get("loss_median")
            if win_n > 0 and loss_n > 0 and wmed is not None and lmed not in (None, 0):
                if not _close(
                    q.get("plr_med"), abs(wmed / lmed), abs_tol=1e-9, rel_tol=1e-9
                ):
                    issues.append(
                        f"{qlabel}.plr_med={q.get('plr_med')!r} != |win_median/loss_median|="
                        f"{abs(wmed / lmed)!r}"
                    )
            elif win_n > 0 and loss_n == 0:
                if q.get("plr_med") is not None:
                    issues.append(f"{qlabel}.plr_med 全胜时应为 None")
            elif win_n == 0 and loss_n > 0:
                if not _close(q.get("plr_med"), 0.0, abs_tol=1e-12, rel_tol=0.0):
                    issues.append(f"{qlabel}.plr_med 应为 0.0（无盈利样本）")

    # best_pair / passed / reason 独立重算
    by_q = {q.get("quarter"): q for q in quarters if isinstance(q, Mapping)}
    want_pair: list[int] | None = None
    for n in range(1, max_quarters):
        a = by_q.get(n) or {}
        b = by_q.get(n + 1) or {}
        a_mean, a_med = a.get("ev_mean_net"), a.get("ev_med_net")
        b_mean, b_med = b.get("ev_mean_net"), b.get("ev_med_net")
        ok_a = (
            isinstance(a_mean, (int, float))
            and not isinstance(a_mean, bool)
            and a_mean > 0
            and isinstance(a_med, (int, float))
            and not isinstance(a_med, bool)
            and a_med > 0
        )
        ok_b = (
            isinstance(b_mean, (int, float))
            and not isinstance(b_mean, bool)
            and b_mean > 0
            and isinstance(b_med, (int, float))
            and not isinstance(b_med, bool)
            and b_med > 0
        )
        if ok_a and ok_b:
            want_pair = [n, n + 1]
            break
    if value.get("best_pair") != want_pair:
        issues.append(
            f"{src}.{metric}.best_pair={value.get('best_pair')!r} != {want_pair!r}"
        )
    if bool(value.get("passed")) != (want_pair is not None):
        issues.append(
            f"{src}.{metric}.passed={value.get('passed')!r} != {want_pair is not None}"
        )
    if want_pair is not None:
        want_reason = f"N={want_pair[0]}~{want_pair[1]} 达标"
        if value.get("reason") != want_reason:
            issues.append(
                f"{src}.{metric}.reason={value.get('reason')!r} != {want_reason!r}"
            )
    elif quarters:
        if value.get("reason") != _C5_FAIL_REASON_NO_PAIR:
            issues.append(
                f"{src}.{metric}.reason={value.get('reason')!r} != {_C5_FAIL_REASON_NO_PAIR!r}"
            )
    else:
        reason = value.get("reason")
        if not isinstance(reason, str) or not reason:
            issues.append(f"{src}.{metric}.reason 空样本早退时不能为空")
        else:
            known_early = reason in _C4_C5_EMPTY_REASONS or reason.startswith(
                "展开持有期失败："
            )
            if not known_early:
                issues.append(f"{src}.{metric}.reason 未知空样本早退原因：{reason!r}")

    # sample_days / clips / years 基本形状与上下界
    sd, clips, years = (
        value.get("sample_days"),
        value.get("clips"),
        value.get("years"),
    )
    ints_ok = all(
        isinstance(x, int) and not isinstance(x, bool) and x >= 0
        for x in (sd, clips, years)
    )
    if not ints_ok:
        issues.append(
            f"{src}.{metric} sample_days/clips/years 必须是非负整数："
            f"{sd!r}/{clips!r}/{years!r}"
        )
    else:
        if quarters:
            max_n = max((q.get("n") or 0) for q in quarters if isinstance(q, Mapping))
            if sd < max_n:
                issues.append(f"{src}.{metric}.sample_days={sd} < max(quarter.n)={max_n}")
            if sd < 1:
                issues.append(f"{src}.{metric}.quarters 非空但 sample_days=0")
            if clips < 1 or clips > sd:
                issues.append(
                    f"{src}.{metric}.clips={clips} 不在 [1, sample_days={sd}]"
                )
            if years < 1 or years > sd:
                issues.append(
                    f"{src}.{metric}.years={years} 不在 [1, sample_days={sd}]"
                )
        else:
            if sd or clips or years:
                issues.append(
                    f"{src}.{metric} 空样本早退时 sample_days/clips/years 应为 0："
                    f"{sd}/{clips}/{years}"
                )
        # flags 精确推导
        want_flags: set[str] = set()
        if quarters:
            if sd < 30:
                want_flags.add("sample_negligible")
            elif sd < 100:
                want_flags.add("sample_thin")
            if any(isinstance(q, Mapping) and q.get("pl_inf") for q in quarters):
                want_flags.add("pl_inf")
        else:
            reason = str(value.get("reason") or "")
            if reason == "低区样本为空":
                want_flags.add("sample_empty")
            elif reason.startswith("样本存在，但无足够未来数据"):
                want_flags.add("no_forward")
        if flags_ok_expected:
            want_flags |= set(flags_ok_expected)
        got_flags = value.get("flags")
        if not isinstance(got_flags, list) or set(got_flags) != want_flags:
            issues.append(
                f"{src}.{metric}.flags={got_flags!r} != {sorted(want_flags)!r}"
            )

    if src == "c4":
        cur_row = (row.get("current_pcts") or {}).get(metric)
        v_cur = value.get("current_pct")
        if v_cur is not None:
            if cur_row is None:
                issues.append(f"{src}.{metric}.current_pct 非空但行 current_pcts 缺失")
            elif not _close(v_cur, cur_row, abs_tol=0.0, rel_tol=0.0):
                issues.append(
                    f"{src}.{metric}.current_pct={v_cur!r} != row.current_pcts={cur_row!r}"
                )
        elif value.get("window") is not None:
            issues.append(f"{src}.{metric} current_pct=None 但 window 非空")
        if v_cur is not None and cur_row is not None:
            want_window = [
                max(0.0, cur_row - width),
                min(low_zone, cur_row + width),
            ]
            got_window = value.get("window")
            if (
                not isinstance(got_window, list)
                or len(got_window) != 2
                or not _close(got_window[0], want_window[0], abs_tol=0.0, rel_tol=0.0)
                or not _close(got_window[1], want_window[1], abs_tol=0.0, rel_tol=0.0)
            ):
                issues.append(
                    f"{src}.{metric}.window={got_window!r} != {want_window!r}"
                )
    else:
        if value.get("current_pct") is not None or value.get("window") is not None:
            issues.append(
                f"c5.{metric} current_pct/window 应为 None："
                f"{value.get('current_pct')!r}/{value.get('window')!r}"
            )
    return issues, True


def evaluate_c4_c5_details(
    results: Mapping[str, Any], *, oracle_inputs: Any = None
) -> dict[str, Any]:
    """D) c4/c5 明细可独立复核部分 + 可选 oracle_inputs 的 gate/信号日上界。"""
    rows = _rows_of(results)
    params = results.get("params") if isinstance(results.get("params"), Mapping) else {}
    series_map = _series_map_from(oracle_inputs)
    max_quarters = _int_param(params, "max_quarters", DEFAULT_MAX_QUARTERS)
    trade_cost = _number_param(params, "trade_cost", DEFAULT_TRADE_COST)
    low_zone = LOW_ZONE
    width = CURRENT_WINDOW
    bad: list[str] = []
    bad_rows: set[str] = set()
    entries_c4 = entries_c5 = detailed_entries = early_entries = 0
    quarters_checked = 0
    shallow_skipped = 0
    rows_with_details = 0
    gate_checked = 0
    bounds_checked = 0
    early_reasons_checked = 0
    missing_series: list[str] = []
    param_prechecked = False
    gate_seen: set[tuple[int, str]] = set()

    for row_index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            continue
        key = _row_key(row)
        c4 = row.get("c4") if isinstance(row.get("c4"), Mapping) else {}
        c5 = row.get("c5") if isinstance(row.get("c5"), Mapping) else {}
        if not c4 and not c5:
            continue
        row_issues: list[str] = []
        row_detailed = False
        row_entries: list[tuple[str, str, Mapping[str, Any]]] = []
        etf = row.get("etf") if isinstance(row.get("etf"), Mapping) else {}
        fee = _finite_number(etf.get("fee"))
        annual_fee = fee / 100.0 if fee is not None else None
        low_metrics = [str(m) for m in (row.get("low_metrics") or [])]
        current_pcts = row.get("current_pcts") if isinstance(row.get("current_pcts"), Mapping) else {}

        for src, block in (("c4", c4), ("c5", c5)):
            for metric, value in block.items():
                if value is None:
                    if src == "c4" and metric in ("PE", "PB", "PS"):
                        if metric in low_metrics:
                            row_issues.append(
                                f"c4.{metric} 为 None 但该指标在 low_metrics 中"
                            )
                    continue
                if not isinstance(value, Mapping):
                    row_issues.append(f"{src}.{metric} 非 mapping")
                    continue
                if "quarters" not in value and "best_pair" not in value:
                    shallow_skipped += 1
                    if src == "c4":
                        entries_c4 += 1
                    else:
                        entries_c5 += 1
                    continue
                row_detailed = True
                row_entries.append((src, str(metric), value))
                if src == "c4":
                    entries_c4 += 1
                else:
                    entries_c5 += 1

        if not row_detailed:
            if row_issues:
                bad_rows.add(key)
                bad.append(f"{key}: " + "；".join(row_issues))
            continue
        rows_with_details += 1
        if not param_prechecked:
            param_prechecked = True
            if not _close(low_zone, 0.20, abs_tol=1e-12, rel_tol=0.0):
                row_issues.append(f"冻结低区阈值应为 0.20，实际 {low_zone!r}")
            if abs(width - CURRENT_WINDOW) > 1e-15:
                row_issues.append(f"冻结窗口半宽应为 0.025，实际 {width!r}")
            raw_low = params.get("low_zone")
            if raw_low is not None and not _close(raw_low, LOW_ZONE, abs_tol=1e-12, rel_tol=0.0):
                row_issues.append(
                    f"params.low_zone={raw_low!r} != {LOW_ZONE}（c4/c5 代码常量）"
                )
            raw_width = params.get("current_window")
            if raw_width is not None and not _close(
                raw_width, CURRENT_WINDOW, abs_tol=1e-12, rel_tol=0.0
            ):
                row_issues.append(
                    f"params.current_window={raw_width!r} != {CURRENT_WINDOW}（c4 代码常量）"
                )

        # 行级 c4/c5 指标集合与候选通过标记
        if row_detailed:
            non_null_c4 = {
                str(m)
                for m, v in c4.items()
                if isinstance(v, Mapping)
            }
            if low_metrics and non_null_c4 != set(low_metrics):
                row_issues.append(
                    f"c4 非空指标集合 {sorted(non_null_c4)!r} != low_metrics {sorted(low_metrics)!r}"
                )
            if current_pcts:
                want_low = [
                    m
                    for m in ("PE", "PB", "PS")
                    if current_pcts.get(m) is not None
                    and float(current_pcts[m]) <= LOW_ZONE
                ]
                if want_low != low_metrics:
                    row_issues.append(
                        f"low_metrics={low_metrics!r} != 由 current_pcts 复算 {want_low!r}"
                    )
            if c5 and set(c5) != {"PE", "PB", "PS"}:
                row_issues.append(f"c5 指标集合应为 PE/PB/PS，实际 {sorted(c5)!r}")
            c4_metrics = [str(m) for m in (row.get("c4_metrics") or [])]
            c5_metrics = [str(m) for m in (row.get("c5_metrics") or [])]
            if c4_metrics:
                if c4_metrics != low_metrics:
                    row_issues.append(
                        f"c4_metrics={c4_metrics!r} != low_metrics={low_metrics!r}"
                    )
                for m in c4_metrics:
                    block = c4.get(m)
                    if not isinstance(block, Mapping) or block.get("passed") is not True:
                        row_issues.append(f"c4_metrics 含 {m} 但 c4.{m}.passed 非 True")
                if c5_metrics != ["PE", "PB", "PS"]:
                    row_issues.append(f"c5_metrics={c5_metrics!r} != PE/PB/PS")
                for m in ("PE", "PB", "PS"):
                    block = c5.get(m)
                    if not isinstance(block, Mapping) or block.get("passed") is not True:
                        row_issues.append(f"c5_metrics 含三者但 c5.{m}.passed 非 True")
                if not row.get("c6"):
                    row_issues.append("c4_metrics/c5_metrics 非空但 c6 为空")
            elif c5_metrics:
                row_issues.append("c5_metrics 非空但 c4_metrics 为空")
            if row.get("status") == "selected":
                if c4_metrics != low_metrics:
                    row_issues.append("selected 行 c4_metrics 应等于 low_metrics")
                if c5_metrics != ["PE", "PB", "PS"]:
                    row_issues.append("selected 行 c5_metrics 应为 PE/PB/PS")

        # 逐条明细内部恒等式
        for src, metric, value in row_entries:
            if isinstance(value.get("quarters"), list):
                if value["quarters"]:
                    detailed_entries += 1
                    quarters_checked += len(value["quarters"])
                else:
                    early_entries += 1
            trunc_flags: set[str] = set()
            if src == "c4":
                cur_row = current_pcts.get(metric)
                if cur_row is not None:
                    if float(cur_row) - width < 0:
                        trunc_flags.add("window_left_truncated")
                    if float(cur_row) + width > LOW_ZONE:
                        trunc_flags.add("window_right_truncated")
            entry_issues, _ = _check_entry_identities(
                row,
                src,
                metric,
                value,
                max_quarters=max_quarters,
                annual_fee=annual_fee,
                trade_cost=trade_cost,
                low_zone=low_zone,
                width=width,
                flags_ok_expected=trunc_flags,
            )
            row_issues.extend(entry_issues)

        # 可选的冻结序列：gate 精确复算 + 信号日/每季 n 的上界 + 空结果原因
        if series_map is not None:
            ev = series_map.get(key)
            if not isinstance(ev, Mapping):
                missing_series.append(key)
                row_issues.append("oracle_inputs 缺少该行序列，无法核对 gate/signal 上界")
            else:
                dates_raw = ev.get("dates")
                ev_series = ev.get("series")
                dates: list[dt.date] = []
                dates_ok = isinstance(dates_raw, list) and isinstance(ev_series, Mapping)
                if dates_ok:
                    try:
                        dates = [dt.date.fromisoformat(str(s)[:10]) for s in dates_raw]
                    except (TypeError, ValueError):
                        dates_ok = False
                if not dates_ok or not dates:
                    row_issues.append("oracle_inputs.dates 非法")
                else:
                    days = sorted(set(dates))
                    pos_map = {d: i for i, d in enumerate(days)}
                    any_exists, q_exists = _trade_exists_by_day(days, max_quarters)
                    metric_cache: dict[str, tuple[list[float | None], list[bool]]] = {}
                    for metric in ("PE", "PB", "PS"):
                        vals = ev_series.get(metric)
                        if not isinstance(vals, list) or len(vals) != len(dates):
                            continue
                        try:
                            pcts = _expanding_percentiles_missing(vals)
                        except Exception as exc:  # noqa: BLE001
                            row_issues.append(
                                f"oracle_inputs.{metric} 分位复算失败：{type(exc).__name__}: {exc}"
                            )
                            continue
                        mask = _gate_mask(pcts)
                        metric_cache[metric] = (pcts, mask)
                        gate = (row.get("gate") or {}).get(metric) if isinstance(row.get("gate"), Mapping) else None
                        if isinstance(gate, Mapping) and (row_index, metric) not in gate_seen:
                            gate_seen.add((row_index, metric))
                            gate_checked += 1
                            want_gate = _gate_summary(pcts, mask)
                            for gk, gv in want_gate.items():
                                if gate.get(gk) != gv:
                                    row_issues.append(
                                        f"gate.{metric}.{gk}={gate.get(gk)!r} != {gv!r}"
                                    )
                    missing_metrics = sorted({
                        metric for _, metric, _ in row_entries
                        if metric not in metric_cache
                    })
                    for metric in missing_metrics:
                        row_issues.append(
                            f"oracle_inputs.series 缺少 {metric} 序列，无法核对 gate/signal"
                        )
                    for src, metric, value in row_entries:
                        if metric not in metric_cache:
                            continue
                        pcts, mask = metric_cache[metric]
                        cur_row = current_pcts.get(metric)
                        if cur_row is None:
                            continue
                        cur = float(cur_row)
                        sig_pos: list[int] = []
                        if src == "c4":
                            lo = max(0.0, cur - width)
                            hi = min(LOW_ZONE, cur + width)
                            for i, p in enumerate(pcts):
                                if p is None or not mask[i]:
                                    continue
                                if lo <= p <= hi:
                                    pos = pos_map.get(dates[i])
                                    if pos is not None:
                                        sig_pos.append(pos)
                        else:
                            for i, p in enumerate(pcts):
                                if p is None or not mask[i]:
                                    continue
                                if p <= LOW_ZONE:
                                    pos = pos_map.get(dates[i])
                                    if pos is not None:
                                        sig_pos.append(pos)
                        sig_pos = sorted(set(sig_pos))
                        sim_counts = {
                            q: sum(1 for pos in sig_pos if q_exists[pos][q])
                            for q in range(1, max_quarters + 1)
                        }
                        sim_active = [pos for pos in sig_pos if any_exists[pos]]
                        sim_sd = len(sim_active)
                        prod_sd = value.get("sample_days")
                        bounds_checked += 1
                        if isinstance(prod_sd, int) and prod_sd > sim_sd:
                            row_issues.append(
                                f"{src}.{metric}.sample_days={prod_sd} > 全价格存在时"
                                f"信号日上界 {sim_sd}"
                            )
                        for q in value.get("quarters") or []:
                            if not isinstance(q, Mapping):
                                continue
                            qn = q.get("n")
                            qnum = q.get("quarter")
                            if (
                                isinstance(qn, int)
                                and isinstance(qnum, int)
                                and qn > sim_counts.get(qnum, 0)
                            ):
                                row_issues.append(
                                    f"{src}.{metric}.Q{qnum}.n={qn} > 全价格存在时"
                                    f"上界 {sim_counts.get(qnum, 0)}"
                                )
                        if not (value.get("quarters") or []):
                            early_reasons_checked += 1
                            valid_gated = any(
                                p is not None and mask[i] for i, p in enumerate(pcts)
                            )
                            if not valid_gated:
                                want_early = "没有已进入分区的有效分位"
                            elif not sig_pos:
                                want_early = "低区样本为空"
                            elif sim_sd == 0:
                                want_early = "样本存在，但无足够未来数据形成持有期"
                            else:
                                want_early = None
                            if want_early is not None and value.get("reason") != want_early:
                                row_issues.append(
                                    f"{src}.{metric}.reason={value.get('reason')!r} "
                                    f"!= 由冻结序列复算 {want_early!r}"
                                )

        if row_issues:
            bad_rows.add(key)
            bad.append(f"{key}: " + "；".join(row_issues))

    unsupported: list[dict[str, str]] = [
        {
            "leaf": (
                "c4/c5.quarters[].{win_rate,plr,plr_med,win_mean,loss_mean,"
                "win_median,loss_median,avg_ret,ev_mean,ev_med,ev_mean_net,"
                "ev_med_net,true_median_net,avg_total_ret,avg_div,val_contrib_mean,"
                "val_contrib_share,fund_contrib_mean,residual_mean,price_contrib_mean,"
                "actual_price_mean}"
            ),
            "status": "requires_raw_returns",
            "detail": (
                "只核对内部恒等式（win_rate=win_n/n、cost=年费*N/4+交易成本、"
                "avg_ret=ev_mean、净=毛-cost、plr 由均值/中位导出、best_pair 由净期望"
                "符号导出）；原始季度收益/全收益/归因序列未冻结，不能从日频价量重算。"
            ),
        },
        {
            "leaf": "c4/c5.sample_days / clips / years / quarters[].n 的精确值",
            "status": (
                "requires_raw_returns" if series_map is not None
                else "requires_oracle_inputs_series"
            ),
            "detail": (
                "传入 oracle_inputs 时已独立复算扩张分位、分区 gate、持有期日历，"
                "核对 sample_days 与每季 n 的**上界**及三类空结果原因（精确交易数还"
                "取决于未冻结的日频 cp/r_cp：缺价格会剔除交易）；未传 oracle_inputs 时"
                "只能核对内部上下界(sample_days>=max(n), clips/years<=sample_days)。"
            ),
        },
    ]
    if missing_series:
        unsupported.append({
            "leaf": "c4/c5 的 oracle_inputs 行序列",
            "status": "not_applicable",
            "detail": (
                f"oracle_inputs 缺少 {len(missing_series)} 个有 c4/c5 明细的行序列："
                + "、".join(missing_series[:10])
            ),
        })
    if shallow_skipped:
        unsupported.append({
            "leaf": "c4/c5 无 quarters/best_pair 的浅条目",
            "status": "not_applicable",
            "detail": (
                f"{shallow_skipped} 个 c4/c5 条目只有 passed/reason（旧夹具格式），"
                "无 quarters/best_pair/current_pct 明细，已跳过内部复算并记入 coverage。"
            ),
        })

    coverage = {
        "required": rows_with_details,
        "covered": rows_with_details - len(bad_rows),
        "rows_with_details": rows_with_details,
        "c4_entries": entries_c4,
        "c5_entries": entries_c5,
        "detailed_entries": detailed_entries,
        "early_return_entries": early_entries,
        "quarters_checked": quarters_checked,
        "shallow_entries_skipped": shallow_skipped,
        "oracle_inputs_provided": series_map is not None,
        "gate_summaries_checked": gate_checked,
        "signal_bound_entries_checked": bounds_checked,
        "early_return_reasons_recomputed": early_reasons_checked,
        "missing_oracle_input_rows": len(missing_series),
    }
    return {
        "id": "oracle.c4_c5_details",
        "ok": not bad,
        "bad": bad,
        "detail": {
            "scope": "c4/c5 季度聚合恒等式 + best_pair/passed/reason/flags/window + 指标集合；可选 oracle_inputs 的 gate 上界核对",
            "field_status": {
                "best_pair": "derived_verified_from_published_net_expectation",
                "quarter_aggregates": "internal_identities_verified",
                "raw_quarter_return_statistics": "requires_raw_returns",
                "sample_days_clips_years_exact": (
                    "upper_bound_verified_requires_raw_price_series"
                    if series_map is not None
                    else "internal_bounds_only_requires_oracle_inputs_series"
                ),
            },
        },
        "coverage": coverage,
        "unsupported": unsupported,
    }


# ------------------------------------------------------------------ claims check
_CLAIM_THRESHOLD_KEYS = (
    "low_zone",
    "zone_gate_low",
    "zone_gate_high",
    "max_quarters",
    "current_window",
    "etf_size_min_yi",
    "min_low_metrics",
    "trade_cost",
    "require_c5_fin_growth",
)


def _claims_check(
    results: Mapping[str, Any], claims: Mapping[str, Any]
) -> dict[str, Any]:
    """可选：claims.counts/thresholds 与 rows/results.params 的一致性。"""
    rows = _rows_of(results)
    bad: list[str] = []
    derived = {"total": len(rows), "selected": 0, "rejected": 0, "unjudged": 0}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        status = row.get("status")
        if status in ("selected", "rejected", "unjudged"):
            derived[status] += 1
        else:
            bad.append(f"行 status 非法：{status!r}")
    derived["judged"] = derived["selected"] + derived["rejected"]
    counts = claims.get("counts")
    if not isinstance(counts, Mapping):
        bad.append("claims.counts 缺失/非 mapping")
    else:
        for name in ("total", "selected", "rejected", "unjudged", "judged"):
            if name in counts and counts.get(name) != derived[name]:
                bad.append(
                    f"claims.counts.{name}={counts.get(name)!r} != rows 重算 {derived[name]}"
                )
    results_counts = results.get("counts")
    if isinstance(results_counts, Mapping):
        for name in ("total", "selected", "rejected", "unjudged", "judged"):
            if name in results_counts and results_counts.get(name) != derived[name]:
                bad.append(
                    f"results.counts.{name}={results_counts.get(name)!r} != rows 重算 {derived[name]}"
                )
    thresholds = claims.get("thresholds")
    params = results.get("params") if isinstance(results.get("params"), Mapping) else {}
    if not isinstance(thresholds, Mapping):
        bad.append("claims.thresholds 缺失/非 mapping")
    else:
        for name in _CLAIM_THRESHOLD_KEYS:
            if name not in thresholds or name not in params:
                continue
            a, b = thresholds.get(name), params.get(name)
            if isinstance(a, bool) or isinstance(b, bool):
                same = a is b
            elif isinstance(a, (int, float)) and isinstance(b, (int, float)):
                same = _close(a, b, abs_tol=1e-12, rel_tol=1e-12)
            else:
                same = a == b
            if not same:
                bad.append(
                    f"claims.thresholds.{name}={a!r} != results.params.{name}={b!r}"
                )
    return {
        "id": "oracle.ext_claims",
        "ok": not bad,
        "bad": bad,
        "detail": {
            "scope": "claims.counts 与 rows 重算、claims.thresholds 与 results.params 一致性",
            "derived_counts": derived,
        },
        "coverage": {"required": 1, "covered": 0 if bad else 1},
        "unsupported": [],
    }


# ------------------------------------------------------------------ 聚合入口
def evaluate_ext_oracles(
    results: Mapping[str, Any],
    claims: Mapping[str, Any] | None = None,
    *,
    oracle_inputs: Any = None,
) -> dict[str, Any]:
    """聚合四个 P0 扩展 oracle，返回可直接包装的 checks/coverage/unsupported。

    ``oracle_inputs``：可选，``oracle_inputs.json.gz`` 解码后的对象（含
    ``series``）或其 ``series`` 映射。传入后 c4/c5 额外做 gate 精确复算与
    signal 上界核对；不传则这些叶子标 ``requires_oracle_inputs_series``。
    """
    if not isinstance(results, Mapping):
        raise TypeError("results 必须是 Mapping")
    sub_results = [
        evaluate_etf_full(results, claims),
        evaluate_c6_parts_derived(results),
        evaluate_a_speed(results),
        evaluate_c4_c5_details(results, oracle_inputs=oracle_inputs),
    ]
    if claims is not None:
        if not isinstance(claims, Mapping):
            raise TypeError("claims 必须是 Mapping 或 None")
        sub_results.append(_claims_check(results, claims))
    checks: list[dict[str, Any]] = []
    coverage: dict[str, Any] = {}
    unsupported: list[dict[str, str]] = []
    for item in sub_results:
        checks.append({
            "id": item["id"],
            "ok": bool(item["ok"]),
            "bad": list(item.get("bad") or []),
            "detail": item.get("detail") or {},
        })
        coverage[item["id"]] = item.get("coverage") or {}
        unsupported.extend(item.get("unsupported") or [])
    return {
        "schema": SCHEMA,
        "ok": all(c["ok"] for c in checks),
        "checks": checks,
        "coverage": coverage,
        "unsupported": unsupported,
    }
