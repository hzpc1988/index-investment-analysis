# -*- coding: utf-8 -*-
"""功能二 · 条件 4/5 纯函数（§四 4.5/4.6）。

只吃「已算好的日频 + 分位 + 分区掩码」，不取数、不做 IO、不写文案。
条件 4 与条件 5 共用一个底层：按低区分位样本展开 1~12 季度持有期，
统计每个 N 的胜率与均值盈亏比，判断是否存在连续 2 个 N 达标。

口径：
  · 买入 = 信号日之后第一个交易日收盘（T+1），见 §3.4；
  · 持有 N 季度 = 买入日 + 3N 自然月并顺延到下一交易日，见 §3.3；
  · 收益用简单价格收益；胜率/盈亏比口径见 §3.13、§4.5。
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any, Sequence

from stats import stats_hold
from stats.percentile import zone_index
from stats.tradingcal import TradingCalendar

MAX_QUARTERS = 12
LOW_ZONE = 0.20
CURRENT_WINDOW = 0.01          # 条件 4：当前分位 ±1 个百分点
WIN_THRESHOLD = 0.60
PLR_THRESHOLD = 1.5
PLR_INF_CAP = 99.0
#: 盈亏比要可信，至少要有 5 笔亏损样本；否则 99 封顶/无亏损会假性通过
MIN_LOSSES_FOR_PLR = 5
SAMPLE_THIN = 100
SAMPLE_NEGLIGIBLE = 30


@dataclass
class QuarterStat:
    quarter: int
    n: int = 0
    win_rate: float | None = None
    plr: float | None = None
    pl_inf: bool = False
    avg_ret: float | None = None
    win_n: int = 0
    loss_n: int = 0
    zero_n: int = 0

    def ok(self) -> bool:
        return (self.win_rate is not None and self.win_rate > WIN_THRESHOLD
                and self.plr is not None and self.plr > PLR_THRESHOLD
                and self.loss_n >= MIN_LOSSES_FOR_PLR)

    def as_dict(self) -> dict[str, Any]:
        return {"quarter": self.quarter, "n": self.n,
                "win_rate": self.win_rate, "plr": self.plr,
                "pl_inf": self.pl_inf, "avg_ret": self.avg_ret,
                "win_n": self.win_n, "loss_n": self.loss_n,
                "zero_n": self.zero_n}


@dataclass
class TestResult:
    """一次条件 4/5 检验的完整事实。"""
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
    """持有期收益：有全收益用全收益（含分红），没有 r_cp 时退回价格收益。

    §4 的统计与功能一“用户 5 指标”不同：功能二明确要求“收益含分红”，
    港美股无 r_cp 时才用价格收益；不能用价格收益静默替代全收益。
    """
    total = t.simple_total
    return total if total is not None else t.simple_price


def _quarter_stats(trades: Sequence[stats_hold.Trade],
                   max_quarters: int = MAX_QUARTERS) -> dict[int, QuarterStat]:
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
            win_mean = (sum(wins) / len(wins)) if wins else None
            loss_mean = (sum(losses) / len(losses)) if losses else None
            if win_mean is not None and loss_mean is not None and loss_mean != 0:
                st.plr = abs(win_mean / loss_mean)
            elif wins and not losses:
                st.plr = PLR_INF_CAP
                st.pl_inf = True
            elif not wins and losses:
                st.plr = 0.0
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
) -> TestResult:
    """条件 4/5：低区样本（可再按当前分位 ±1pp 过滤）的 1~12 季度检验。

    `pcts` 为原始扩张分位；`gate_mask` 为 None 时视为全部可用（测试/离线用）。
    `window=None` → 条件 5（全部低区）；给 `window=(lo,hi)` → 条件 4（按当前分位过滤）。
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
        sample_dates = {d for d, p in pct_map.items()
                        if p <= low and window[0] <= p <= window[1]}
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
    qs = _quarter_stats(trades, max_quarters=max_quarters)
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
    if any(t.simple_total is None for t in trades):
        res.flags.append("price_only_fallback")
    pair = _best_pair(qs, max_quarters)
    if pair is None:
        # 区分“统计不达标”与“亏损样本不足，盈亏比不可信”
        lenient = None
        for n in range(1, max_quarters):
            a, b = qs.get(n), qs.get(n + 1)
            if (a and b and a.win_rate is not None and a.win_rate > WIN_THRESHOLD
                    and a.plr is not None and a.plr > PLR_THRESHOLD
                    and b.win_rate is not None and b.win_rate > WIN_THRESHOLD
                    and b.plr is not None and b.plr > PLR_THRESHOLD):
                lenient = (n, n + 1)
                break
        if lenient is not None:
            res.flags.append("pl_insufficient")
            res.reason = (f"N={lenient[0]}~{lenient[1]} 胜率/盈亏比表面达标，"
                          f"但亏损样本 <{MIN_LOSSES_FOR_PLR} 笔，盈亏比不可信")
        else:
            res.reason = "N=1..12 中无连续 2 季同时 胜率>60% 且 盈亏比>1.5"
        return res
    res.passed = True
    res.best_pair = pair
    res.reason = f"N={pair[0]}~{pair[1]} 达标"
    return res


def current_window(pct: float, width: float = CURRENT_WINDOW) -> tuple[float, float]:
    """条件 4 窗口：当前分位 ±1 个百分点（小数域）。"""
    return (max(0.0, pct - width), min(1.0, pct + width))


def summary_for_screen(daily: Sequence[Any],
                       pcts: dict[str, Sequence[float | None]],
                       gate_masks: dict[str, Sequence[bool]],
                       current_pcts: dict[str, float | None],
                       *,
                       max_quarters: int = MAX_QUARTERS) -> dict[str, Any]:
    """把 PE/PB/PS 的条件 3/4/5 结果收成一个 dict，供 screen.py 判定。"""
    out: dict[str, Any] = {}
    for m in ("PE", "PB", "PS"):
        seq = pcts.get(m) or []
        mask = gate_masks.get(m) or []
        cur = current_pcts.get(m)
        low = cur is not None and cur <= LOW_ZONE
        c5 = test_low_zone(daily, seq, mask, max_quarters=max_quarters)
        c4 = (test_low_zone(daily, seq, mask, current_pct=cur,
                            window=current_window(cur), max_quarters=max_quarters)
              if low else None)
        out[m] = {"current_pct": cur, "low": low,
                  "c4": c4.as_dict() if c4 else None,
                  "c5": c5.as_dict(), "_c4": c4, "_c5": c5}
    return out
