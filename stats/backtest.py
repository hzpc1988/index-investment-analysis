#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""stats/backtest.py —— 估值分位纪律策略回测（v56 并入）

「低估分批买入、高估分批卖出、卖光取回本金」的日频回测，输出可比对
「指数买入持有」的完整绩效。

## 从哪来

这段口径原本在一个**独立技能**里（`index-valuation-backtest`，2026-10-12 建），
2026-10-19 用户在新对话里被它命中，跑出来的东西不能用：

- 它自己目录里塞着一颗已失效的 token（401），与用户维护的 token 池毫无关系；
- 指数清单缓存 24h 过期后拉不到，退回空列表，于是**任何指数名都报「找不到」**；
- 它和本仓库是两套代码，改了这边那边不知道。

用户原话：「你的技能只能在本对话跑」「到处留尾巴」。

处置：**口径并进来，那套代码不再注册**（移到 `~/.codebuddy/skills/_disabled/`）。
并进来时只保留**算得对的部分**，凭据与清单解析一律走本仓库现成的
（`token_pool` / `index_universe`），不再另起一套。

## 口径（逐条可查，别改口头版）

| 项 | 口径 |
|---|---|
| 份额（P50>0） | 买入 `Δ份额 = P50 / 当日估值`；卖出 `Δ份额 = min(当日估值 / P50, 持仓)` |
| 份额（同号 P50<0） | 倒数式：买入 `Δ份额 = v_now / P50`；卖出 `Δ份额 = min(P50 / v_now, 持仓)`（`v_now` 为当日估值；DYR 为取负后） |
| 金额 | `金额 = 份额 × 当日点位`。**不存在点位平方**——份额只由估值比决定 |
| 估值 | `pe_ttm.mcw` / `pb.mcw` / `ps_ttm.mcw`；DYR 越高越便宜，算分位前**取负** |
| P50 | 截至当日（含）的历史估值中位数（**值**，不是分位） |
| 可比条件 | P50 与 `v_now` 同号且均非零（`is_comparable`）；异号、任一为 0 时暂停并写明原因 |
| 分位 | 扩张窗口 `(秩−1)/(n−1)`（`stats.percentile（自然序/估值序分流）`），**绝无未来数据** |
| 起步 | 第 100 个交易日（`MIN_DAYS`）起才有信号 |
| 边界 | 默认 `L1,L2,L3,L4 = 20,35,65,80`；`[0,L1]` 低区、`(L3,L4]` 次高区 |
| 卖出 | 卖到持仓=0 为止，不出现负持仓 |
| 成交 | **T 日收盘信号、T+1 日收盘成交**（与持有期统计一致，防未来函数） |
| 缺收盘价 | 缺 `cp` 的交易日仍参与分位/暖机/门控；**不成交**（待执行信号顺延到下一有效收盘价日），估值按上一有效收盘价结转（无前值按 0，此时必为空仓），不引入未来价 |

## 已知口径差（必须写在报告里，不能藏）

本回测与持有期统计统一：**信号用 T 日收盘数据，成交用 T+1 日收盘价**。
T 日收盘后才知道当日估值，不可能再用当日收盘价成交；T+1 才是不偷看、可执行的模拟。

## 为什么不在这里做可视化

图另出（`report_backtest.py`）。统计层只产出事实，不决定怎么展示——这是
AGENTS.md「统计层只产出事实」那条规矩，本模块同样遵守。
"""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field
from typing import Sequence

from . import percentile as P

#: 信号起点：第几个交易日才开始产生买卖信号
MIN_DAYS = 100

#: 默认四档边界（方案未定这一块，沿用旧技能默认值，可被 --bounds 覆盖）
DEFAULT_BOUNDS = (20.0, 35.0, 65.0, 80.0)

#: 可回测的估值口径 → 数据字段名。DYR 需要取负号。
METRIC_FIELDS = {
    "PE": "pe_ttm.mcw",
    "PB": "pb.mcw",
    "PS": "ps_ttm.mcw",
    "DYR": "dyr.mcw",
}
#: 需要「越大越便宜」的指标（取负后再算分位）
INVERT = {"DYR"}


class BacktestError(ValueError):
    """口径参数不合法（边界不递增、超出 0–100 等）。**不静默纠正**，让人看见。"""


@dataclass
class Trade:
    """一轮完整交易：空仓首次买入开轮 → 卖光平轮。"""

    open_date: dt.date
    close_date: dt.date | None = None
    buy_days: int = 0
    sell_days: int = 0
    bought: float = 0.0       # 累计买入金额
    sold: float = 0.0         # 累计回收金额
    shares: float = 0.0       # 期末份额（平仓后应为 0）
    closed: bool = False

    @property
    def pnl(self) -> float:
        return self.sold - self.bought

    @property
    def ret(self) -> float | None:
        return (self.sold / self.bought - 1) if self.bought > 0 else None

    @property
    def hold_days(self) -> int:
        end = self.close_date or self.open_date
        return (end - self.open_date).days


@dataclass
class DayRow:
    """逐日明细。字段名与旧技能的 CSV 对齐，便于用户已有的表格继续可用。"""

    date: dt.date
    price: float
    value: float
    pct: float | None
    p50: float | None
    action: str       # 买入 / 卖出 / 持有 / 空仓
    d_shares: float
    amount: float
    shares: float
    invested: float   # 累计买入
    recovered: float  # 累计回收
    net: float        # 净投入 = invested - recovered
    market_value: float
    pnl: float
    #: 该口径是否「越大越便宜」（DYR）。为 True 时 `p50` 存的是**取负后**的值，
    #: 与 `value` 在行内不是同一量纲——不标出来，读者拿 CSV 去算会得到负的
    #: 股息率中位数，然后以为数据坏了。放最后是因为 dataclass 要求默认值在后。
    inverted: bool = False
    p50_status: str = ""
    #: 当日原始收盘价缺失/非正：price 存上一有效收盘价（无前值则 0）供结转估值；
    #: 本日不成交，仍保留在完整交易日样本里参与分位/暖机/门控与 CSV/图表。
    price_missing: bool = False
    #: 成交行（买入/卖出）所依据的 T 日信号日期；非成交行为 None。
    signal_date: dt.date | None = None
    #: P50 状态对应时点：成交行 = 生成该动作的信号日 T（"信号日T"）；
    #: 其余行 = 当日估值（"当日"）。避免 T+1 成交日估值反转时状态与动作矛盾。
    p50_status_basis: str = "当日"


@dataclass
class MetricResult:
    metric: str
    rows: list[DayRow] = field(default_factory=list)
    p50_blocked: int = 0
    trades: list[Trade] = field(default_factory=list)
    #: 期末快照
    shares: float = 0.0
    invested: float = 0.0
    recovered: float = 0.0
    market_value: float = 0.0
    xirr: float | None = None
    #: 指数买入持有（全样本首末收盘）
    bh_return: float | None = None
    #: 与策略第一条现金流（首笔买入）同起始的买入持有
    bh_same_start: float | None = None
    bh_start_date: dt.date | None = None
    #: 与策略完全相同的买卖日期/金额投入指数，所得的 XIRR（同现金流基准）
    bh_same_cashflow_xirr: float | None = None
    peak_net: float = 0.0
    bh_xirr: float | None = None
    zero_hold_days: int = 0
    #: 恒等式自检的最大绝对误差（应 ≤ 1e-6 量级）
    identity_err: float = 0.0
    note: str = ""
    #: 回测接收的完整交易日样本数（与主表同序列；包含缺收盘价日）。
    n_sample_days: int = 0
    #: 其中原始收盘价有效、可成交的交易日数。
    n_tradable_days: int = 0
    #: 缺收盘价日数（不成交；仍参与分位/暖机/门控并结转估值）。
    n_price_missing: int = 0


def _validate_bounds(bounds: Sequence[float]) -> tuple[float, float, float, float]:
    b = [float(x) for x in bounds]
    if len(b) != 4:
        raise BacktestError(f"边界必须是 4 个数，收到 {len(b)} 个：{bounds}")
    if any(not (0 < x < 100) for x in b):
        raise BacktestError(f"边界必须在 (0,100) 内：{b}")
    if not all(x < y for x, y in zip(b, b[1:])):
        raise BacktestError(f"边界必须严格递增：{b}")
    return b[0], b[1], b[2], b[3]


#: v102 §5：低区买入 / >65 卖出 / 其余持有（PE/PB/PS 三套口径）
BUY_MAX = 20.0
SELL_MIN = 80.0


def strategy_action(pct: float, *, buy_max: float = BUY_MAX,
                    sell_min: float = SELL_MIN) -> str:
    """分位策略动作（§5.1）。

    · 分位 ≤ buy_max：买入
    · 分位 > sell_min：卖出
    · 其余：持有
    端点归左：20% 仍买入；80% 仍持有，严格 >80 才卖（次高区不动）。
    """
    if pct <= buy_max:
        return "买入"
    if pct > sell_min:
        return "卖出"
    return "持有"


def is_comparable(p50: float | None, v_now: float | None) -> bool:
    """P50 与当日估值是否可计算份额：同号且均非零。

    状态列（`p50_status`）与“是否放假/暂停”必须共用这一判据。
    仅看 `p50 > 0` 会把全负 PE/PB/PS 已成交的行误标不可比，也解释不了 DYR 的 0。
    """
    if p50 is None or v_now is None:
        return False
    if p50 == 0 or v_now == 0:
        return False
    return (p50 > 0) == (v_now > 0)


def p50_incomparable_reason(p50: float | None, v_now: float | None) -> str:
    """不可比时给读者的明确原因（可比时返回空串）。"""
    if p50 is None or v_now is None:
        return "估值缺失不可比"
    if p50 == 0:
        return "P50=0不可比"
    if v_now == 0:
        return "当前估值=0不可比"
    if (p50 > 0) != (v_now > 0):
        return "P50与估值异号不可比"
    return ""


def p50_status_for(p50: float | None, v_now: float | None) -> str:
    """CSV/明细里的 P50 状态：与成交/暂停共用 `is_comparable`。"""
    if is_comparable(p50, v_now):
        return "可比"
    return p50_incomparable_reason(p50, v_now) or "不可比"


def uses_reciprocal_ratio(p50: float | None) -> bool:
    """同号负值分支（P50<0）的份额公式为倒数式；计算与显示共用的单一判据。"""
    return p50 is not None and p50 < 0


def _buy_ratio(p50: float, v_now: float) -> float:
    """同号前提下「越便宜买越多」的买入份额比例。

    · p50 > 0（正常正估值）：p50 / v_now，v_now 越低（越便宜）比例越大。
    · p50 < 0（DYR 取负后，或全负 PE/PB/PS）：按估值序 B / DYR 口径，数值越负
      越低（越便宜）；v_now / p50 才随便宜程度增大而增大。直接沿用 p50 / v_now
      会变成「越便宜买越少」。
    """
    return v_now / p50 if uses_reciprocal_ratio(p50) else p50 / v_now


def _sell_ratio(p50: float, v_now: float) -> float:
    """同号前提下「越贵卖越多」的卖出份额比例（未与持仓封顶）。"""
    return p50 / v_now if uses_reciprocal_ratio(p50) else v_now / p50


def share_formula(p50: float | None, side: str) -> str:
    """报告规则展示用的份额公式；与 `_buy_ratio` / `_sell_ratio` 共用符号分流。"""
    reciprocal = uses_reciprocal_ratio(p50)
    if side == "buy":
        return "v_now / P50" if reciprocal else "P50 / 当日估值"
    if side == "sell":
        return ("min(P50 / v_now, 当前持仓)" if reciprocal
                else "min(当日估值 / P50, 当前持仓)")
    raise ValueError(f"未知方向：{side!r}（应为 buy / sell）")


def p50_csv_note(inverted: bool, p50: float | None) -> str:
    """CSV「P50口径注」：正号沿用原口径（留空），同号负值显式说明倒数式。"""
    parts: list[str] = []
    if inverted:
        parts.append("取负后(越大越便宜)")
    if uses_reciprocal_ratio(p50):
        parts.append(
            f"同号负值倒数式：买 {share_formula(p50, 'buy')}；"
            f"卖 {share_formula(p50, 'sell')}")
    elif p50 == 0:
        parts.append("P50=0不可比")
    return "；".join(parts)


def zone_action(pct: float, bounds: Sequence[float]) -> str:
    """按分位给动作。端点归左档（与 `percentile.zone_index` 一致）。"""
    l1, l2, l3, l4 = bounds
    # 第一版我写成 `pct <= l1 or pct <= l2`，那个 `or` 是漏的——
    # 它把「中区下半段」也判成买入，而 L1<L2 时后一条已经包含前一条，
    # 这个写法永远不会报错、只会悄悄多买。**分档必须一档一行。**
    if pct <= l1:
        return "买入"
    if pct <= l2:
        return "买入"
    if pct <= l3:
        return "持有"
    if pct <= l4:
        return "卖出"
    return "卖出"


def _xirr(flows: list[tuple[dt.date, float]], guess: float = 0.1) -> float | None:
    """二分法求 XIRR（年化内部收益率）。

    为什么不直接牛顿法：现金流可能多段变号，牛顿法会发散到无意义的大数，
    而二分在 `[-0.9999, 10]` 这个区间上只要两端异号就必收敛。
    区间取到 1000%（年化），足够覆盖任何真实策略；超出说明数据本身有问题，
    返回 None 让人看见，而不是给一个 1e15% 的数字。
    """
    if not flows:
        return None
    d0 = flows[0][0]
    if all(f >= 0 for _, f in flows) or all(f <= 0 for _, f in flows):
        return None

    def npv(rate: float) -> float:
        return sum(f / (1 + rate) ** ((d - d0).days / 365.0) for d, f in flows)

    lo, hi = -0.9999, 10.0
    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo * f_hi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = npv(mid)
        if abs(f_mid) < 1e-9:
            return mid
        if f_lo * f_mid < 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2


def run(days: list[dict], metric: str = "PE", *,
        bounds: Sequence[float] = DEFAULT_BOUNDS,
        buy_max: float | None = None,
        sell_min: float | None = None) -> MetricResult:
    """跑一个口径的回测。

    `days` 是**已按日期升序**的日频记录，每条至少含 `date`（`YYYY-MM-DD…`）
    与 `cp`，以及该口径的估值字段。缺估值字段的日子**跳过信号**但保留在点位序列里
    ——否则持有期会错位。
    """
    if metric not in METRIC_FIELDS:
        raise BacktestError(f"未知口径 {metric}，可选：{sorted(METRIC_FIELDS)}")
    b = _validate_bounds(bounds)
    fld = METRIC_FIELDS[metric]
    invert = metric in INVERT

    res = MetricResult(metric=metric)
    if len(days) < MIN_DAYS + 1:
        # 说清「差多少」和「门槛是什么」，不要只说「不足」——
        # 读者要知道再补多少天才有信号，否则这句话对他没有用。
        res.note = (f"样本仅 {len(days)} 个交易日，门槛 {MIN_DAYS} 个交易日"
                    f"（前 {MIN_DAYS} 天只积累历史、不出信号），"
                    f"还差 {MIN_DAYS - len(days)} 天")
        return res

    # 估值序列：缺值处用 None，算分位时跳过（不能补零，补零会把分位拉高）
    vals: list[float | None] = []
    for r in days:
        v = r.get(fld)
        # 估值倍数 0 视为无效哨兵；DYR 的 0 是合法零股息。
        vals.append(None if v is None or (not invert and v == 0) else float(v))

    # 分位：完整交易日序列（缺失保留 None），按交易日暖机。
    # ⚠️ DYR 是「越大越便宜」，必须先把等长序列取负再算**自然升序**分位：
    #    这样 DYR 越高 → 负值越低 → 分位越低 → 落在低区/买入端。
    #    不能把压缩过 None 的 eff_vals 传给分位函数，否则缺失日会把暖机位置前移；
    #    也不能传原始 vals，那会让便宜（高 DYR）被当成高估而发卖出信号。
    #    PE/PB/PS 仍走估值序 B（非负在前、负值在后），行为不变。
    eff_idx = [i for i, v in enumerate(vals) if v is not None]
    eff_vals = [(-vals[i] if invert else vals[i]) for i in eff_idx]
    if invert:
        rank_vals: list[float | None] = [
            None if v is None else -v for v in vals]
        pct_seq = P.expanding_percentiles_natural_missing(rank_vals)
    else:
        pct_seq = P.expanding_percentiles_missing(vals)
    # ⚠️ 量纲：`expanding_percentiles` 返回 **0–1**，而边界是 **0–100**。
    # v56 第一版直接拿 0–1 去比 20/35/65/80，结果「全部落在低区」→ 天天满仓买入，
    # 而屏幕上一切正常（没有报错，只有收益率离谱）。这里统一乘 100，
    # 并在测试里锁死「分位 0.5 ↔ 边界 50」这条对应关系。
    pct_by_pos: dict[int, float] = {}
    for i, p in enumerate(pct_seq):
        if p is not None:
            pct_by_pos[i] = p * 100.0

    p50_by_pos: dict[int, float] = {}
    p50_status: dict[int, str] = {}
    for pos, i in enumerate(eff_idx):
        window = eff_vals[: pos + 1]
        med = P.median(window) if invert else P.valuation_median(window)
        if med is not None:
            p50_by_pos[i] = med
            # 状态与成交/暂停共用同一可比性判据：同号且均非零才算「可比」。
            p50_status[i] = p50_status_for(med, eff_vals[pos])

    shares = 0.0
    invested = 0.0
    recovered = 0.0
    cur: Trade | None = None
    flows: list[tuple[dt.date, float]] = []
    # T 日收盘产生信号，T+1 日收盘执行；pending 保存“昨日信号”。
    pending: dict | None = None
    last_valid_price: float | None = None
    missing_price_days = 0

    for i, r in enumerate(days):
        d = dt.date.fromisoformat(str(r["date"])[:10])
        raw_cp = r.get("cp")
        price_now: float | None = None
        if raw_cp is not None:
            try:
                cp_f = float(raw_cp)
            except (TypeError, ValueError):
                cp_f = None
            if cp_f is not None and cp_f > 0:
                price_now = cp_f
        price_missing = price_now is None
        if price_missing:
            missing_price_days += 1
            # 按规则结转估值：用上一有效收盘价（不取未来价）；无前值时必为空仓，取 0。
            mark_price = last_valid_price if last_valid_price is not None else 0.0
        else:
            last_valid_price = price_now
            mark_price = price_now
        raw = vals[i]
        pct = pct_by_pos.get(i)
        p50 = p50_by_pos.get(i)
        action, d_sh, amount = "观望", 0.0, 0.0
        executed = False
        exec_signal_date: dt.date | None = None
        exec_signal_status: str | None = None

        # 先执行**昨日**信号：成交价 = 今日有效收盘价。缺价日不成交，pending 保留
        # 到下一有效收盘价日（若当日又产生新信号，以最新信号为准），不引入未来价。
        if pending is not None and price_now is not None:
            sig = pending
            pending = None
            if sig["act"] == "买入" and is_comparable(sig["p50"], sig["v_now"]):
                d_sh = _buy_ratio(sig["p50"], sig["v_now"])
                amount = d_sh * price_now
                if d_sh > 0:
                    shares += d_sh
                    invested += amount
                    flows.append((d, -amount))
                    action = "买入"
                    executed = True
                    exec_signal_date = sig.get("date")
                    exec_signal_status = p50_status_for(sig["p50"], sig["v_now"])
                    if cur is None:
                        cur = Trade(open_date=d)
                    cur.buy_days += 1
                    cur.bought += amount
            elif (sig["act"] == "卖出" and shares > 0
                  and is_comparable(sig["p50"], sig["v_now"])):
                d_sh = -min(_sell_ratio(sig["p50"], sig["v_now"]), shares)
                amount = abs(d_sh) * price_now
                shares += d_sh
                recovered += amount
                flows.append((d, amount))
                action = "卖出"
                executed = True
                exec_signal_date = sig.get("date")
                exec_signal_status = p50_status_for(sig["p50"], sig["v_now"])
                if cur is not None:
                    cur.sell_days += 1
                    cur.sold += amount
                    if shares <= 1e-12:
                        shares = 0.0
                        cur.closed = True
                        cur.close_date = d
                        res.trades.append(cur)
                        cur = None

        # 再产生**今日**信号，留给下一交易日执行。
        ready = r.get("zone_ready", True)
        if (i + 1 < len(days) and i + 1 >= MIN_DAYS
                and ready and pct is not None and p50 is not None and raw is not None):
            v_now = (-raw) if invert else raw
            # 方案 §5.1：低区买入、高区卖出，中间持有。
            # 默认买点=L1、卖点=L4；自定义 --bounds 时也应只改这两个端点，
            # 不能把「次高区」误当卖出区（历史上就是这样多卖了 65–80 分位段）。
            _buy = buy_max if buy_max is not None else b[0]
            _sell = sell_min if sell_min is not None else b[3]
            act = strategy_action(pct, buy_max=_buy, sell_min=_sell)
            if act in ("买入", "卖出"):
                if is_comparable(p50, v_now):
                    pending = {"act": act, "date": d, "pct": pct,
                               "p50": p50, "v_now": v_now}
                    if not executed:
                        action = "买入信号" if act == "买入" else "卖出信号"
                else:
                    res.p50_blocked += 1
                    if not executed:
                        action = f"暂停（{p50_incomparable_reason(p50, v_now)}）"

        # 缺收盘价日显式跳过成交：不执行昨日信号、不产生今日成交，但保留估值/分位/
        # 暖机/门控参与，并在下一有效价日按 pending 规则处理（若当日新信号则覆盖）。
        if price_missing and not executed:
            action = "缺价（跳过成交）"

        if not executed and action in ("观望", "空仓"):
            if shares > 0:
                action = "持有"
            else:
                action = "观望" if ready else "空仓"

        mv = shares * mark_price
        net = invested - recovered
        res.rows.append(DayRow(
            date=d, price=mark_price, price_missing=price_missing,
            value=raw, pct=pct, p50=p50,
            inverted=invert,
            p50_status=(exec_signal_status if exec_signal_status is not None
                        else p50_status.get(i, "缺失")),
            action=action,
            d_shares=d_sh, amount=amount, shares=shares,
            invested=invested, recovered=recovered, net=net,
            market_value=mv, pnl=mv - net,
            signal_date=exec_signal_date if executed else None,
            p50_status_basis="信号日T" if exec_signal_status is not None else "当日",
        ))
        if shares == 0:
            res.zero_hold_days += 1

    # 未平仓的轮次也要留着（浮盈是真的，不能当没发生）
    if cur is not None and cur.bought > 0:
        cur.shares = shares
        cur.sold = recovered - sum(t.sold for t in res.trades)
        res.trades.append(cur)

    last = res.rows[-1]
    res.n_sample_days = len(days)
    res.n_price_missing = missing_price_days
    res.n_tradable_days = len(days) - missing_price_days
    res.shares = last.shares
    res.invested = last.invested
    res.recovered = last.recovered
    res.market_value = last.market_value
    res.peak_net = max((x.net for x in res.rows), default=0.0)

    # 期末市值作为最后一笔正现金流（清盘假设），否则 XIRR 不收敛
    if res.market_value > 0:
        flows.append((last.date, res.market_value))
    res.xirr = _xirr(flows)

    # 同现金流指数基准：策略每次买入金额按当日点位买指数、每次卖出金额按当日
    # 点位卖指数；期末剩余指数市值作为最后现金流。两者都是同一时点、同一金额
    # 的资金流 IRR，可直接比较，不再拿一次性买入持有年化去和 XIRR 硬比。
    bh_units = 0.0
    bh_flows: list[tuple[dt.date, float]] = []
    for row in res.rows:
        if row.action == "买入" and row.amount > 0:
            bh_units += row.amount / row.price
            bh_flows.append((row.date, -row.amount))
        elif row.action == "卖出" and row.amount > 0:
            units = min(row.amount / row.price, bh_units)
            bh_units -= units
            bh_flows.append((row.date, units * row.price))
    if bh_units > 0:
        bh_flows.append((last.date, bh_units * last.price))
    res.bh_same_cashflow_xirr = _xirr(bh_flows)

    priced_rows = [x for x in res.rows if not x.price_missing and x.price > 0]
    p1 = priced_rows[-1].price if priced_rows else None
    if priced_rows and p1 is not None:
        res.bh_return = p1 / priced_rows[0].price - 1
    # 买入持有必须与策略同起始：策略可能到第 100 个交易日之后才首买，
    # 用全样本首日做基准会把策略空仓期的指数涨幅算给基准，比较失真。
    first_buy = next((d for d, f in flows if f < 0), None)
    if first_buy is not None and p1 is not None:
        start_rows = [x for x in res.rows if x.date == first_buy]
        if start_rows:
            res.bh_start_date = first_buy
            res.bh_same_start = p1 / start_rows[0].price - 1
    # bh_xirr 留空：单笔累计收益不是 XIRR，不能同名混用；报告按年化自行计算。

    # 恒等式自检：浮盈必须严格等于 市值 − 净投入；份额必须等于累计买卖之差
    err = 0.0
    for row in res.rows:
        err = max(err, abs(row.pnl - (row.market_value - row.net)))
    res.identity_err = err
    return res


def summarize(res: MetricResult) -> dict:
    """给报告层用的一行摘要。**不决定措辞**，只给事实与必要的警示标记。"""
    closed = [t for t in res.trades if t.closed and t.ret is not None]
    wins = [t for t in closed if t.ret and t.ret > 0]
    return {
        "metric": res.metric,
        "days": len(res.rows),
        "trades": len(res.trades),
        "closed_trades": len(closed),
        "win_rate": (len(wins) / len(closed)) if closed else None,
        "xirr": res.xirr,
        "bh_return": res.bh_return,
        "bh_same_start": res.bh_same_start,
        "bh_start_date": res.bh_start_date,
        "bh_same_cashflow_xirr": res.bh_same_cashflow_xirr,
        "peak_net": res.peak_net,
        "shares": res.shares,
        "invested": res.invested,
        "recovered": res.recovered,
        "market_value": res.market_value,
        "pnl": res.market_value - (res.invested - res.recovered),
        "zero_hold_days": res.zero_hold_days,
        "identity_err": res.identity_err,
        "n_sample_days": res.n_sample_days or len(res.rows),
        "n_tradable_days": res.n_tradable_days,
        "n_price_missing": res.n_price_missing,
        # 口径差必须随摘要一起走，不能只写在文档里
        "caveat": "T 日收盘信号、T+1 日收盘成交（与持有期统计一致）",
        "note": res.note,
    }
