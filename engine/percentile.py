#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑤ 统计层：扩张窗口估值分位

口径来源：架构论证方案.md §1.1 第 2 条、§3.1、§3.2、Q1、Q2
  - 分位 = (秩 − 1) / (n − 1)，并列取平均秩，不删数据
  - 窗口 = 100 个交易日，扩张（从第 100 个交易日起每天一个分位）
  - 最小值必为 0.0，最大值必为 1.0（等价 Excel PERCENTRANK.INC）

本模块不取数、不做 IO，纯函数，可单测。
"""
from __future__ import annotations

from typing import Iterable, List, Optional

WINDOW = 100  # Q2：窗口 100 交易日，本方案自定义，须在报告中标注


def avg_rank(series: List[float], i: int) -> float:
    """series[i] 在 series[:i+1] 中的平均秩（1 起，并列取平均）。"""
    x = series[i]
    less = 0
    equal = 0
    for y in series[: i + 1]:
        if y < x:
            less += 1
        elif y == x:
            equal += 1
    # 并列占据 less+1 .. less+equal，平均 = less + (equal+1)/2
    return less + (equal + 1) / 2.0


def percentile_inc(series: List[float], i: int) -> Optional[float]:
    """第 i 个点在其扩张窗口内的分位，返回 [0,1]。前 WINDOW-1 个点返回 None。"""
    if i + 1 < WINDOW:
        return None
    n = i + 1
    if n == 1:
        return 0.0
    return (avg_rank(series, i) - 1) / (n - 1)


def expanding_percentiles(values: Iterable[float]) -> List[Optional[float]]:
    """全序列的扩张分位（O(n²)，557 指数日频数据量下可接受，先正确后优化）。"""
    s = list(values)
    return [percentile_inc(s, i) for i in range(len(s))]


# ---------- 五档分区 §3.2：左开右闭 + bisect_right ----------
ZONES = [
    ("低区", 0.00, 0.20),
    ("次低区", 0.20, 0.35),
    ("中区", 0.35, 0.65),
    ("次高区", 0.65, 0.80),
    ("高区", 0.80, 1.00),
]
_BINS = [z[2] for z in ZONES]


def zone_of(pct: float) -> str:
    """pct ∈ [0,1] → 五档名称。

    §3.2 定义区间为：低区【0，20%】/ 次低区 (20，35%】/ 中区 (35，65%】/
    次高区 (65%，80%】/ 高区 (80%，100%】。
    即【0,20] 闭、其后左开右闭 —— 20% 属低区，20.01% 属次低区。

    实现：用「严格大于」比较值本身，而非 bisect_right 落在共享端点。
    """
    if pct is None:
        raise ValueError("分位为 None，前 100 个交易日无分位")
    # 逐档判断：pct <= 该档上界 → 归该档
    for name, _, hi in ZONES:
        if pct <= hi:
            return name
    return ZONES[-1][0]


def buy_window(pct: float, width: float = 0.01):
    """§3.12 买入区间：最新估值分位 ±1 个百分点。"""
    return max(0.0, pct - width), min(1.0, pct + width)
