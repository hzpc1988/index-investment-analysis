# -*- coding: utf-8 -*-
"""功能二 · 条件 3/4 纯函数（§四 4.5/4.6）。

只吃「已算好的日频 + 分位 + 分区掩码」，不取数、不做 IO、不写文案。
条件 3 与条件 4 共用一个底层：按低区分位样本展开 1~8 季度持有期，
统计每个 N 的胜率与均值盈亏比，判断是否存在连续 2 个 N 达标。

口径：
  · 买入 = 信号日之后第一个交易日收盘（T+1），见 §3.4；
  · 持有 N 季度 = 买入日 + 3N 自然月并顺延到下一交易日，见 §3.3；
  · 收益用简单价格收益；胜率/盈亏比口径见 §3.13、§4.5。
"""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field
from typing import Any, Sequence

from stats import stats_hold
from stats.percentile import zone_index
from stats.tradingcal import TradingCalendar

MAX_QUARTERS = 8
LOW_ZONE = 0.20
CURRENT_WINDOW = 0.025         # 条件 3：当前分位单边半宽 2.5 个百分点
TRADE_COST = 0.001   # 买卖一次千分之一
PLR_INF_CAP = 99.0
MIN_LOSSES_DISPLAY = 5
#: 盈亏比要可信，至少要有 5 笔亏损样本；否则 99 封顶/无亏损会假性通过
SAMPLE_THIN = 100
SAMPLE_NEGLIGIBLE = 30


@dataclass
class QuarterStat:
    quarter: int
    n: int = 0
    win_rate: float | None = None
    plr: float | None = None          # 均值口径：平均盈利 / 平均亏损
    plr_med: float | None = None      # 中位数口径：盈利中位数 / 亏损中位数
    win_mean: float | None = None
    loss_mean: float | None = None
    win_median: float | None = None
    loss_median: float | None = None
    pl_inf: bool = False
    avg_ret: float | None = None
    win_n: int = 0
    loss_n: int = 0
    zero_n: int = 0
    #: 全收益（含分红）均值；仅展示，不参与条件判定
    avg_total_ret: float | None = None
    #: 条件3/4：成本与净期望（净 = 毛 EV − 管理/托管/销售服务/其他费用×N/4 − 0.1% 交易成本）
    cost: float | None = None
    ev_mean: float | None = None
    ev_med: float | None = None
    ev_mean_net: float | None = None
    ev_med_net: float | None = None
    #: 全部样本收益的真实中位数 − 成本；只展示，不参与当前判定
    true_median_net: float | None = None
    #: 逐笔（全收益−点位收益）均值；仅展示分红，不参与判定
    avg_div: float | None = None
    #: 持有期估值倍数对数变化均值；仅展示，不参与判定
    val_contrib_mean: float | None = None
    #: 估值对数变化 / 价格对数收益；仅展示，不参与判定
    val_contrib_share: float | None = None
    #: 真实财报基本面对数变化均值：净利润TTM / 权益（时点）/ 营业总收入TTM
    #: （具体原始字段按 area 由 financial_fields 映射）
    fund_contrib_mean: float | None = None
    #: 真实价格对数收益 − 估值贡献 − 真实基本面贡献
    residual_mean: float | None = None
    #: 同一归因样本上的平均价格对数收益；用于核对
    price_contrib_mean: float | None = None
    #: 同一归因样本上的平均**实际价格收益**（简单收益 cp1/cp0−1）
    actual_price_mean: float | None = None

    def ok(self) -> bool:
        # 条件3/4 通过标准：均值口径与中位数口径的**净期望都 >0**
        return (self.ev_mean_net is not None and self.ev_mean_net > 0
                and self.ev_med_net is not None and self.ev_med_net > 0)

    def as_dict(self) -> dict[str, Any]:
        return {"quarter": self.quarter, "n": self.n,
                "win_rate": self.win_rate, "plr": self.plr,
                "plr_med": self.plr_med, "win_mean": self.win_mean,
                "loss_mean": self.loss_mean, "win_median": self.win_median,
                "loss_median": self.loss_median, "pl_inf": self.pl_inf, "avg_ret": self.avg_ret,
                "win_n": self.win_n, "loss_n": self.loss_n,
                "zero_n": self.zero_n, "avg_total_ret": self.avg_total_ret,
                "avg_div": self.avg_div, "val_contrib_mean": self.val_contrib_mean,
                "val_contrib_share": self.val_contrib_share,
                "fund_contrib_mean": self.fund_contrib_mean,
                "residual_mean": self.residual_mean,
                "price_contrib_mean": self.price_contrib_mean,
                "actual_price_mean": self.actual_price_mean, "cost": self.cost,
                "ev_mean": self.ev_mean, "ev_med": self.ev_med,
                "ev_mean_net": self.ev_mean_net, "ev_med_net": self.ev_med_net,
                "true_median_net": self.true_median_net}


@dataclass
class TestResult:
    """一次条件 3/4 检验的完整事实。"""
    passed: bool = False
    reason: str = ""
    quarters: list[QuarterStat] = field(default_factory=list)
    best_pair: tuple[int, int] | None = None
    sample_days: int = 0
    clips: int = 0
    years: int = 0
    current_pct: float | None = None
    window: tuple[float, float] | None = None
    flags: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed, "reason": self.reason,
            "best_pair": list(self.best_pair) if self.best_pair else None,
            "sample_days": self.sample_days, "clips": self.clips,
            "years": self.years, "current_pct": self.current_pct,
            "window": list(self.window) if self.window else None,
            "flags": list(self.flags),
            "quarters": [q.as_dict() for q in self.quarters],
        }


def _pct_by_date(index: int, daily: Sequence[Any],
                 pcts: Sequence[float | None]) -> dict[dt.date, float]:
    out: dict[dt.date, float] = {}
    for i in range(min(len(daily), len(pcts))):
        p = pcts[i]
        if p is not None:
            out[daily[i].date] = float(p)
    return out


def _clips(dates: Sequence[dt.date], all_dates: Sequence[dt.date]) -> int:
    """样本落在时间上的独立片段数（相邻交易日算同一片段）。"""
    if not dates:
        return 0
    pos = {d: i for i, d in enumerate(all_dates)}
    idx = sorted(pos[d] for d in dates if d in pos)
    if not idx:
        return 0
    clips = 1
    for a, b in zip(idx, idx[1:]):
        if b != a + 1:
            clips += 1
    return clips


def _trade_return(t: stats_hold.Trade) -> float:
    """持有期收益：条件判定统一用指数点位收益（与功能一一致）。

    分红/全收益只作为展示字段（QuarterStat.avg_total_ret），不进入 EV 判定；
    港美股无 r_cp 时也不会用价格收益静默替代全收益。
    """
    # 条件判定统一用指数点位收益（价格收益），与功能一统计口径一致。
    # 分红/全收益只作为展示字段（QuarterStat.avg_total_ret），不进判定。
    return t.simple_price


def _quarter_stats(trades: Sequence[stats_hold.Trade],
                   max_quarters: int = MAX_QUARTERS,
                   *, annual_fee: float = 0.0,
                   trade_cost: float = TRADE_COST) -> dict[int, QuarterStat]:
    """annual_fee 为小数（0.006 = 0.6%/年）；trade_cost 为一次买卖成本。"""
    out: dict[int, QuarterStat] = {}
    for q in range(1, max_quarters + 1):
        rs = [_trade_return(t) for t in trades if t.quarters == q]
        st = QuarterStat(quarter=q, n=len(rs))
        if rs:
            wins = [r for r in rs if r > 0]
            losses = [r for r in rs if r < 0]
            st.win_n, st.loss_n, st.zero_n = len(wins), len(losses), len(rs) - len(wins) - len(losses)
            st.win_rate = len(wins) / len(rs)
            st.avg_ret = sum(rs) / len(rs)
            st.cost = annual_fee * (q / 4.0) + trade_cost
            p_w = len(wins) / len(rs)
            p_l = len(losses) / len(rs)
            w_mean = sum(wins) / len(wins) if wins else None
            l_mean = sum(losses) / len(losses) if losses else None
            # EV 是“全部样本的平均收益”，不是“必须同时有盈有亏”。
            # 全胜时没有亏损样本，平均亏损是空集均值（不存在），但它的概率为 0，
            # 对期望的贡献就是 0；直接用平均收益即可，不能把 EV 标成不可算。
            st.ev_mean = sum(rs) / len(rs)
            w_med = stats_hold.median(wins) if wins else None
            l_med = stats_hold.median(losses) if losses else None
            if w_med is not None and l_med is not None:
                st.ev_med = p_w * w_med + p_l * l_med
            elif w_med is not None:
                st.ev_med = w_med
            elif l_med is not None:
                st.ev_med = l_med
            else:
                st.ev_med = 0.0
            if st.ev_mean is not None:
                st.ev_mean_net = st.ev_mean - st.cost
            if st.ev_med is not None:
                st.ev_med_net = st.ev_med - st.cost
            if rs:
                st.true_median_net = stats_hold.median(rs) - st.cost
            with_total = [t for t in trades
                          if t.quarters == q and t.simple_total is not None]
            totals = [t.simple_total for t in with_total]
            st.avg_total_ret = (sum(totals) / len(totals)) if totals else None
            divs = [t.simple_total - t.simple_price for t in with_total]
            st.avg_div = (sum(divs) / len(divs)) if divs else None
            win_mean = (sum(wins) / len(wins)) if wins else None
            loss_mean = (sum(losses) / len(losses)) if losses else None
            st.win_mean, st.loss_mean = win_mean, loss_mean
            st.win_median, st.loss_median = w_med, l_med
            if win_mean is not None and loss_mean is not None and loss_mean != 0:
                st.plr = abs(win_mean / loss_mean)
            elif wins and not losses:
                # 无亏损样本时盈亏比分母为 0，数学上是无穷大，不是 99/100；
                # 保留 None，由展示层写“∞/不适用”，不做魔法封顶。
                st.plr = None
                st.pl_inf = True
            elif not wins and losses:
                st.plr = 0.0
            if w_med is not None and l_med is not None and l_med != 0:
                st.plr_med = abs(w_med / l_med)
            elif wins and not losses:
                st.plr_med = None
            elif not wins and losses:
                st.plr_med = 0.0
        out[q] = st
    return out


def _best_pair(qs: dict[int, QuarterStat], max_quarters: int) -> tuple[int, int] | None:
    for n in range(1, max_quarters):
        a, b = qs.get(n), qs.get(n + 1)
        if a and b and a.ok() and b.ok():
            return n, n + 1
    return None


def test_low_zone(
    daily: Sequence[Any],
    pcts: Sequence[float | None],
    gate_mask: Sequence[bool] | None = None,
    *,
    current_pct: float | None = None,
    window: tuple[float, float] | None = None,
    max_quarters: int = MAX_QUARTERS,
    low: float = LOW_ZONE,
    annual_fee: float = 0.0,
    trade_cost: float = TRADE_COST,
    value_field: str | None = None,
    fundamental_lookup=None,
) -> TestResult:
    """条件 3/4：低区样本（条件3再按当前分位 w=2.5pp 窗口过滤）的 1~8 季度检验。

    `pcts` 为原始扩张分位；`gate_mask` 为 None 时视为全部可用（测试/离线用）。
    `window=None` → 条件 4（全部低区）；给 `window=(lo,hi)` → 条件 3（按当前分位过滤）。
    """
    if not daily or not pcts:
        return TestResult(reason="无日频或分位数据")
    n = min(len(daily), len(pcts))
    gated: list[float | None] = []
    for i in range(n):
        p = pcts[i]
        ok = p is not None and (gate_mask is None or (i < len(gate_mask) and gate_mask[i]))
        gated.append(float(p) if ok else None)
    if all(v is None for v in gated):
        return TestResult(reason="没有已进入分区的有效分位")

    pct_map = _pct_by_date(n, daily, gated)
    if window is not None:
        # 窗口上界严格卡 20%：q_t 必须仍属于低区；上界 20%、下界 0% 截断。
        sample_dates = {d for d, p in pct_map.items()
                        if window[0] <= p <= window[1]}
    else:
        sample_dates = {d for d, p in pct_map.items() if p <= low}
    if not sample_dates:
        return TestResult(reason="低区样本为空", current_pct=current_pct,
                          window=window, flags=["sample_empty"])

    cal = TradingCalendar(d.date for d in daily[:n])
    try:
        trades_by_zone = stats_hold.collect_trades(
            daily[:n], gated, cal,
            zone_index_fn=zone_index, max_quarters=max_quarters,
            mask=lambda d, p: d in sample_dates)
    except Exception as e:  # noqa: BLE001 - 数据不足/日历异常 → 未判定
        return TestResult(reason=f"展开持有期失败：{type(e).__name__}: {e}",
                          current_pct=current_pct, window=window)
    trades = [t for z in trades_by_zone.values() for t in z]
    if not trades:
        return TestResult(reason="样本存在，但无足够未来数据形成持有期",
                          current_pct=current_pct, window=window,
                          flags=["no_forward"])
    qs = _quarter_stats(trades, max_quarters=max_quarters,
                        annual_fee=annual_fee, trade_cost=trade_cost)
    if value_field:
        by_date = {p.date: p for p in daily[:n]}
        for q, st in qs.items():
            vals = []
            sum_v = 0.0
            gross = 0.0
            factual_vals = []
            residual_vals = []
            common_v = []
            common_f = []
            common_r = []
            common_simple = []
            for tr in trades:
                if tr.quarters != q:
                    continue
                p0, p1 = by_date.get(tr.buy_date), by_date.get(tr.exit_date)
                if p0 is None or p1 is None:
                    continue
                v0, v1 = getattr(p0, value_field, None), getattr(p1, value_field, None)
                if v0 and v1 and v0 > 0 and v1 > 0:
                    v = math.log(v1 / v0)
                    vals.append(v)
                    if tr.ret_price is not None and abs(tr.ret_price) > 1e-12:
                        f = tr.ret_price - v
                        sum_v += v
                        gross += abs(v) + abs(f)
                    # 真实财报：买入/退出日当时可见的最新报告值
                    if fundamental_lookup is not None:
                        fv0 = fundamental_lookup(tr.buy_date)
                        fv1 = fundamental_lookup(tr.exit_date)
                        if fv0 and fv1 and fv0 > 0 and fv1 > 0:
                            factual = math.log(fv1 / fv0)
                            factual_vals.append(factual)
                            if tr.ret_price is not None:
                                common_v.append(v)
                                common_f.append(factual)
                                common_r.append(tr.ret_price)
                                common_simple.append(tr.simple_price)
                                residual_vals.append(tr.ret_price - v - factual)
            if vals:
                st.val_contrib_mean = sum(vals) / len(vals)
            if gross:
                st.val_contrib_share = sum_v / gross
            if common_f:
                n_common = len(common_f)
                st.val_contrib_mean = sum(common_v) / n_common
                st.fund_contrib_mean = sum(common_f) / n_common
                st.price_contrib_mean = sum(common_r) / n_common
                st.actual_price_mean = sum(common_simple) / n_common
                st.residual_mean = sum(residual_vals) / n_common
    dates = sorted({t.signal_date for t in trades})
    all_dates = [p.date for p in daily[:n]]
    res = TestResult(
        passed=False,
        quarters=[qs[q] for q in range(1, max_quarters + 1)],
        sample_days=len(dates),
        clips=_clips(dates, all_dates),
        years=len({d.year for d in dates}),
        current_pct=current_pct,
        window=window,
    )
    if res.sample_days < SAMPLE_NEGLIGIBLE:
        res.flags.append("sample_negligible")
    elif res.sample_days < SAMPLE_THIN:
        res.flags.append("sample_thin")
    if any(q.pl_inf for q in res.quarters):
        res.flags.append("pl_inf")
    pair = _best_pair(qs, max_quarters)
    if pair is None:
        res.reason = "N=1..8 中无连续 2 季同时满足 净期望(均值)>0 且 净期望(中位)>0"
        return res
    res.passed = True
    res.best_pair = pair
    res.reason = f"N={pair[0]}~{pair[1]} 达标"
    return res


def current_window(pct: float, width: float = CURRENT_WINDOW) -> tuple[float, float]:
    """条件 3 窗口：当前分位单边半宽 width，且上界严格卡在 20% 低区。

    例：p=19%, w=2.5% → (16.5%, 20%)；p=0.5% → (0%, 3.0%)。
    边界截断由调用方在结果中标注“单边截断”。
    """
    lo = max(0.0, pct - width)
    hi = min(LOW_ZONE, pct + width)
    return (lo, hi)


def summary_for_screen(daily: Sequence[Any],
                       pcts: dict[str, Sequence[float | None]],
                       gate_masks: dict[str, Sequence[bool]],
                       current_pcts: dict[str, float | None],
                       *,
                       max_quarters: int = MAX_QUARTERS,
                       annual_fee: float = 0.0,
                       trade_cost: float = TRADE_COST,
                       fundamental_lookup: dict[str, Any] | None = None) -> dict[str, Any]:
    """把 PE/PB/PS 的条件 3/4 结果收成一个 dict，供 screen.py 判定。"""
    out: dict[str, Any] = {}
    for m in ("PE", "PB", "PS"):
        seq = pcts.get(m) or []
        mask = gate_masks.get(m) or []
        cur = current_pcts.get(m)
        low = cur is not None and cur <= LOW_ZONE
        c5 = test_low_zone(daily, seq, mask, max_quarters=max_quarters,
                           annual_fee=annual_fee, trade_cost=trade_cost,
                           value_field={"PE": "pe", "PB": "pb", "PS": "ps"}[m],
                           fundamental_lookup=(fundamental_lookup or {}).get(m))
        c4 = (test_low_zone(daily, seq, mask, current_pct=cur,
                            window=current_window(cur), max_quarters=max_quarters,
                            annual_fee=annual_fee, trade_cost=trade_cost,
                            value_field={"PE": "pe", "PB": "pb", "PS": "ps"}[m],
                            fundamental_lookup=(fundamental_lookup or {}).get(m))
              if low else None)
        if c4 is not None and cur is not None:
            if cur - CURRENT_WINDOW < 0:
                c4.flags.append("window_left_truncated")
            if cur + CURRENT_WINDOW > LOW_ZONE:
                c4.flags.append("window_right_truncated")
        out[m] = {"current_pct": cur, "low": low,
                  "c4": c4.as_dict() if c4 else None,
                  "c5": c5.as_dict(), "_c4": c4, "_c5": c5}
    return out
