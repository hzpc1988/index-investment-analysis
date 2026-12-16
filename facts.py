#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""facts.py —— 核心指标事实层（里程碑 1）。

目的：**同一个指标只在这里定义一次**，报告/筛选/分布不再各写一套公式。

本文件只放“事实与公式”，不负责排版、不负责取数。
覆盖里程碑 1 的核心指标：
  · 估值五分区与落区
  · 分区计数/占比
  · 胜率、均值/中位收益、盈亏比
  · 净期望（毛 EV − 成本）
  · XIRR / 同起始买入持有
  · 最新估值与分位
"""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

ZONE_LABELS = ("低区", "次低区", "中区", "次高区", "高区")
ZONE_BOUNDS = (20.0, 35.0, 65.0, 80.0)  # 左闭右开：[0,20],(20,35],(35,65],(65,80],(80,100]


@dataclass(frozen=True)
class FactSpec:
    key: str
    label: str
    unit: str
    formula: str
    window: str
    source: str


FACTS: dict[str, FactSpec] = {
    "valuation.pe": FactSpec("valuation.pe", "PE-TTM", "倍", "pe_ttm.mcw", "时点", "cache/fundamental"),
    "valuation.pb": FactSpec("valuation.pb", "PB-TTM", "倍", "pb.mcw", "时点", "cache/fundamental"),
    "valuation.ps": FactSpec("valuation.ps", "PS-TTM", "倍", "ps_ttm.mcw", "时点", "cache/fundamental"),
    "valuation.pct": FactSpec("valuation.pct", "估值分位", "%", "(rank-1)/(n-1)×100", "扩张窗口", "stats/percentile"),
    "zone.label": FactSpec("zone.label", "估值分区", "档", "pct→[0,20],(20,35],(35,65],(65,80],(80,100]", "当日", "facts.zone_of"),
    "zone.count": FactSpec("zone.count", "分区指数数", "只", "count(zone)", "当日", "facts.zone_counts"),
    "zone.share": FactSpec("zone.share", "分区占比", "%", "count(zone)/sum(count)", "当日", "facts.zone_counts"),
    "hold.win": FactSpec("hold.win", "胜率", "%", "wins/n", "持有N季", "facts.hold_stats"),
    "hold.ret_mean": FactSpec("hold.ret_mean", "收益率(均值)", "%", "mean(returns)", "持有N季", "facts.hold_stats"),
    "hold.ret_median": FactSpec("hold.ret_median", "收益率(中位)", "%", "median(returns)", "持有N季", "facts.hold_stats"),
    "hold.plr_mean": FactSpec("hold.plr_mean", "盈亏比(均值)", "倍", "|mean(wins)/mean(losses)|", "持有N季", "facts.hold_stats"),
    "hold.plr_median": FactSpec("hold.plr_median", "盈亏比(中位)", "倍", "|median(wins)/median(losses)|", "持有N季", "facts.hold_stats"),
    "hold.net_ev": FactSpec("hold.net_ev", "净期望", "%", "p_w×W+p_l×L+p_z×0−cost ≡ mean(all returns)−cost", "持有N季", "facts.net_ev"),
    "backtest.xirr": FactSpec("backtest.xirr", "策略XIRR", "%", "XIRR(cash_flows)", "首笔买入→期末", "facts.xirr"),
    "backtest.bh": FactSpec("backtest.bh", "买入持有(同起始)", "%", "price_end/price_first_buy−1", "首笔买入→期末", "facts.buy_hold"),
}


def zone_index(pct: float) -> int:
    """0–4；端点归左档：20→低区，80→次高区。"""
    if pct <= ZONE_BOUNDS[0]:
        return 0
    if pct <= ZONE_BOUNDS[1]:
        return 1
    if pct <= ZONE_BOUNDS[2]:
        return 2
    if pct <= ZONE_BOUNDS[3]:
        return 3
    return 4


def zone_of(pct: float) -> str:
    return ZONE_LABELS[zone_index(pct)]


def zone_counts(pcts: Iterable[float], gates: Iterable[bool] | None = None) -> list[int]:
    counts = [0, 0, 0, 0, 0]
    gates = list(gates) if gates is not None else [True] * len(list(pcts))
    for p, ok in zip(pcts, gates):
        if p is None or not ok:
            continue
        counts[zone_index(float(p))] += 1
    return counts


def zone_shares(counts: Sequence[int]) -> list[float]:
    total = sum(counts)
    return [c / total for c in counts] if total else [0.0] * 5


def latest_valuation(daily: Sequence[Any]) -> dict[str, Any]:
    """日频序列最后一条的 PE/PB/PS/分位/点位；只读，不改数据。"""
    if not daily:
        return {}
    p = daily[-1]
    return {"date": getattr(p, "date", None), "cp": getattr(p, "cp", None),
            "PE": getattr(p, "pe", None), "PB": getattr(p, "pb", None),
            "PS": getattr(p, "ps", None), "DYR": getattr(p, "dyr", None)}


def median(xs: Sequence[float]) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0


def mean(xs: Sequence[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def hold_stats(returns: Sequence[float]) -> dict[str, float | None]:
    """持有期收益的核心统计；收益率均为小数，不是百分数。"""
    rs = [float(x) for x in returns]
    wins = [x for x in rs if x > 0]
    losses = [x for x in rs if x < 0]
    wm, lm = mean(wins), mean(losses)
    wmed, lmed = median(wins), median(losses)
    plr_mean = abs(wm / lm) if wm is not None and lm not in (None, 0) else None
    plr_med = abs(wmed / lmed) if wmed is not None and lmed not in (None, 0) else None
    return {"n": len(rs), "win_rate": len(wins) / len(rs) if rs else None,
            "ret_mean": mean(rs), "ret_median": median(rs),
            "win_mean": wm, "loss_mean": lm,
            "win_median": wmed, "loss_median": lmed,
            "plr_mean": plr_mean, "plr_median": plr_med}


def net_ev(win_rate: float, win_mean: float | None, loss_mean: float | None,
           cost: float, *, loss_rate: float | None = None,
           zero_rate: float = 0.0) -> float | None:
    """净期望 = p_w×W + p_l×L + p_z×0 − cost。

    · p_l 默认 1−p_w−zero_rate；有零收益样本时必须显式传 loss_rate/zero_rate；
    · 全胜时 W 存在、L 不存在但 p_l=0，L 项按 0 处理，EV = W − cost；
    · 全亏时 L 存在、W 不存在但 p_w=0，W 项按 0 处理，EV = L − cost；
    · 只有“有样本却无法构造期望”才返回 None，不再因单边为空误判不可算。
    """
    p_w = max(0.0, min(1.0, float(win_rate)))
    p_l = (max(0.0, min(1.0, float(loss_rate)))
           if loss_rate is not None else max(0.0, 1.0 - p_w - float(zero_rate)))
    w = win_mean if win_mean is not None else (0.0 if p_w == 0 else None)
    l = loss_mean if loss_mean is not None else (0.0 if p_l == 0 else None)
    if w is None or l is None:
        return None
    return p_w * w + p_l * l - cost


def net_ev_from_returns(returns: Sequence[float], cost: float) -> float | None:
    """与 criteria 完全一致的 EV：全部样本平均收益 − 成本。"""
    rs = [float(x) for x in returns]
    return (sum(rs) / len(rs) - cost) if rs else None


def xirr(flows: Sequence[tuple[dt.date, float]]) -> float | None:
    if not flows or all(f >= 0 for _, f in flows) or all(f <= 0 for _, f in flows):
        return None
    d0 = min(d for d, _ in flows)

    def npv(r: float) -> float:
        return sum(f / (1 + r) ** ((d - d0).days / 365.0) for d, f in flows)

    lo, hi = -0.9999, 10.0
    flo, fhi = npv(lo), npv(hi)
    if flo * fhi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        fm = npv(mid)
        if abs(fm) < 1e-9:
            return mid
        if flo * fm < 0:
            hi, fhi = mid, fm
        else:
            lo, flo = mid, fm
    return (lo + hi) / 2


def buy_hold(price_first: float, price_last: float) -> float | None:
    return price_last / price_first - 1.0 if price_first else None
