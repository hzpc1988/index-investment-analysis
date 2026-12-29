#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# PC估值排序：非负值在前、负值在后、同号内升序；负值按更高估值处理。
"""⑤ 统计层 · 扩张窗口估值分位

口径来源：指数投资分析Skill方案.md §1.1 第 2 条、§3.1、§3.2、Q1、Q2

  - 分位 = (秩 − 1) / (n − 1)，**并列取平均秩、不删数据**
  - 估值暖机按累计有效观测计：PE/PB/PS 各指标自身累计满 100 个有效观测
    （非缺失、非零）才出第一个分位；行数/日历天数本身不再单独作为门槛
  - PC估值排序下不等价于 Excel `PERCENTRANK.INC`；仅全非负序列的端点形式相似
  - 绝不用未来数据：第 i 个点的分位只用 series[0..i]
  - PC估值排序：非负值在前、负值在后，同号内数值升序；
    `5 < 10 < -20 < -5`。负值不删、按更高估值处理。
  - 零值边界：PE/PB/PS 倍数为 0 无定义（无法计算），属估值层无效值，
    不排最低、不进排序/分位/中位；`contracts.normalize_daily` 已把 0 转缺失，
    估值层仍会兜底。**净利润为 0 是有效财务事实，财务原值不经过本模块，
    也不得因 PE 分母为 0 而删除或改写。**
  - 有效样本：PE/PB/PS 的正式分位路径按累计有效观测暖机；99 个有效观测仍无分位，
    第 100 个有效观测出首个分位，此后用截至当日的全部有效观测（101、102…）重算。
    缺失与 0 不占有效观测、不参与排序；不按日历补空行。DYR 等非估值自然序路径
    仍保留原有“行位置+至少2个有效观测”规则，不因估值新规改变。

⚠️ 关于实现方式与 §3.2 伪码的关系
---------------------------------
方案 §3.2 给的伪码是 `zone = bisect_right([0,20,35,65,80,100], pct)`。
实测该伪码与方案**文字定义**冲突（详见 stats/test_stats.py::test_bisect_pseudo_code_is_wrong）：

    bisect_right(bins, 20)  → 2（次低区），方案文字要求 20 属低区
    bisect_right(bins, 100) → 6（越界），方案文字要求 100 属高区

按甲方约束「施工以方案为准，不得改变方案框架与细节」，本模块：
  · **执行方案文字定义**（§1.1 第 4 条「左开右闭」+ §3.2 正文三个端点举例）
  · **不采用** §3.2 伪码
  · 冲突已如实记录在 `论证过程记录.md`，等待甲方裁定，施工方不擅自改方案

本模块不取数、不做 IO，纯函数，可单测。
"""
from __future__ import annotations

import math
from bisect import bisect_left, bisect_right, insort_left
from typing import Iterable, List, Optional, Sequence

#: Q2：窗口 100 交易日。本方案自定义口径，报告须标注
WINDOW = 100

#: 数值域约定：本模块全部函数接受 **[0, 1]** 小数域，不接受 0–100 百分数域。
DOMAIN = (0.0, 1.0)


# ---------------------------------------------------------------- 秩与分位

def valuation_key(value: float) -> tuple[bool, float]:
    """PC估值排序：非负值在前、负值在后；同号内数值升序。

    即 5 < 10 < -20 < -5。负值不剔除，按更高估值处理。

    PE/PB/PS 倍数为 0 时无定义（无法计算），不是「最便宜」；本函数直接
    拒绝 0，避免任何直接调用把 0 排到最低。缺失请先用
    :func:`expanding_percentiles_missing` 的 missing-aware 路径。
    """
    x = float(value)
    if x != x or not math.isfinite(x):
        raise ValueError("PC估值排序不接受 NaN/无穷")
    if x == 0.0:
        raise ValueError("PE/PB/PS 倍数为 0 无定义（无法计算），不得参与 PC估值排序")
    return (x < 0, x)


def avg_rank(series: Sequence[float], i: int) -> float:
    """自然升序的**平均秩**（1 起，并列取平均）；仅财务分位/兼容使用。

    并列占据秩位 `less+1 … less+equal`，其平均 = `less + (equal+1)/2`。

    有问题就报错，不静默：None / NaN 一律抛 ValueError。
    （旧版把 NaN 当作「等于当前值」计入 equal，会让含缺失的序列整体拉向 50%，
      这是静默的错误答案——比崩溃危险得多。）
    """
    if i < 0 or i >= len(series):
        raise IndexError(f"下标越界：i={i}, len={len(series)}")
    x = float(series[i])
    if x != x:
        raise ValueError(f"series[{i}] 是 NaN，请在数据层过滤后再算分位")

    less = equal = 0
    for j in range(i + 1):
        y = float(series[j])
        if y != y:
            raise ValueError(f"series[{j}] 是 NaN（计算第 {i} 个点的分位时遇到），请先在数据层过滤")
        if y < x:
            less += 1
        elif y == x:
            equal += 1
    return less + (equal + 1) / 2.0


def valuation_avg_rank(series: Sequence[float], i: int) -> float:
    """按 PC估值排序（非负在前、负值在后）计算平均秩。

    这是稠密序列原语：0 不是合法估值倍数，遇到即报错（不会把 0 排最低）。
    """
    if i < 0 or i >= len(series):
        raise IndexError(f"下标越界：i={i}, len={len(series)}")
    x = float(series[i])
    if x != x:
        raise ValueError(f"series[{i}] 是 NaN，请在数据层过滤后再算分位")
    kx = valuation_key(x)
    less = equal = 0
    for j in range(i + 1):
        y = float(series[j])
        if y != y:
            raise ValueError(f"series[{j}] 是 NaN（计算第 {i} 个点的分位时遇到），请先在数据层过滤")
        ky = valuation_key(y)
        if ky < kx:
            less += 1
        elif ky == kx:
            equal += 1
    return less + (equal + 1) / 2.0


def percentile_inc(series: Sequence[float], i: int) -> Optional[float]:
    """自然升序分位；仅财务指标使用。估值分位用 valuation_percentile_inc。

    前 `WINDOW-1` 个点（窗口不足 100 个交易日）返回 None。

    §1.1 第 2 条读法：第 100 个交易日该日分位 = **前 100 日（含当日）**中的排名，
    即 n = 100 而非 101。所以 `i+1 < WINDOW` 返回 None。
    """
    if i + 1 < WINDOW:
        return None
    n = i + 1
    return (avg_rank(series, i) - 1) / (n - 1)


def valuation_percentile_inc(series: Sequence[float], i: int) -> Optional[float]:
    """按 PC估值排序计算稠密序列单点分位。

    稠密序列无缺失/零值，前 ``i+1`` 个点即前 ``i+1`` 个有效观测；累计有效观测
    不足 100 时返回 None。正式带缺失/零值路径见 ``expanding_percentiles_missing``。
    """
    n = i + 1
    if n < WINDOW:
        return None
    return (valuation_avg_rank(series, i) - 1) / (n - 1)


def expanding_percentiles(values: Iterable[float]) -> List[Optional[float]]:
    """全序列的扩张分位。

    通用稠密数值原语（不做缺失/零值过滤，调用方必须先剔除或确认无数值 0）。
    PE/PB/PS 的正式路径是 :func:`expanding_percentiles_missing`（0 视为缺失）。
    ``valuation_key`` 对 0 报错，因此本函数遇到 0 也会抛 ValueError，
    不会把 0 排成最低估值。

    复杂度 O(n²)。实测沪深300 单序列（4797 点）约 0.22s，557 指数 × 3 指标
    在分钟量级，P0/P1 阶段可接受。
    """
    s = [float(v) for v in values]
    for k, v in enumerate(s):
        if v != v:
            raise ValueError(f"序列第 {k} 个值是 NaN；分位不接受缺失值，请在数据层处理")
    return [valuation_percentile_inc(s, i) for i in range(len(s))]


def expanding_percentiles_natural(values: Iterable[float]) -> List[Optional[float]]:
    """自然升序分位；仅用于 DYR 等“越大越便宜”的非估值指标。"""
    s = [float(v) for v in values]
    for k, v in enumerate(s):
        if v != v:
            raise ValueError(f"序列第 {k} 个值是 NaN；分位不接受缺失值")
    return [percentile_inc(s, i) for i in range(len(s))]


def expanding_percentiles_natural_missing(values: Sequence[float | None]) -> List[Optional[float]]:
    """自然升序 + 缺失不填充；仅 DYR 等越大越便宜的指标使用。"""
    out: List[Optional[float]] = []
    ordered: List[float] = []
    for day, v in enumerate(values):
        if v is None:
            out.append(None)
            continue
        x = float(v)
        insort_left(ordered, x)
        n = len(ordered)
        if day + 1 < WINDOW or n < 2:
            out.append(None)
            continue
        lo = bisect_left(ordered, x)
        hi = bisect_right(ordered, x)
        rank = (lo + 1 + hi) / 2.0
        out.append((rank - 1.0) / (n - 1.0))
    return out


def valuation_median(values: Sequence[float]) -> Optional[float]:
    """PC估值排序中位；偶数取中间偏低；零值按无效缺失跳过。"""
    xs = sorted((float(v) for v in values if v is not None and float(v) != 0.0),
                key=valuation_key)
    if not xs:
        return None
    return xs[(len(xs) - 1) // 2]


# ---------------------------------------------------------------- 五档分区

#: §1.1 第 4 条 / §3.2 / Q3：左开右闭，端点归左档
ZONES: tuple[tuple[str, float, float], ...] = (
    ("低区",   0.00, 0.20),
    ("次低区", 0.20, 0.35),
    ("中区",   0.35, 0.65),
    ("次高区", 0.65, 0.80),
    ("高区",   0.80, 1.00),
)

ZONE_NAMES: tuple[str, ...] = tuple(z[0] for z in ZONES)


def zone_index(pct: float) -> int:
    """分位 → 档序号 1~5。**端点归左档**：0.20→1、0.35→2、0.65→3、0.80→4、1.0→5。

    实现用百分数域 `pct*100` 再比整数上界，避开了 0.2 这类二进制浮点无法精确
    表示导致的边界抖动（`0.2+1e-16 > 0.2` 会把本该归低区的点推到次低区）。
    """
    if pct is None:
        raise ValueError("分位为 None（前 WINDOW-1 个交易日无分位），不能分档")
    x = float(pct)
    if x != x:
        raise ValueError("分位为 NaN，不能分档——NaN 曾被静默判成「高区」，那是错的")
    if not (0.0 <= x <= 1.0):
        raise ValueError(f"分位 {x} 超出 [0,1] 值域；本模块只接受小数域，不接受百分数域")
    p100 = x * 100.0
    for idx, (_, _, hi) in enumerate(ZONES, start=1):
        if p100 <= hi * 100.0 + 1e-9:
            return idx
    return len(ZONES)


def zone_of(pct: float) -> str:
    """分位 → 档名称（低区/次低区/中区/次高区/高区）。"""
    return ZONE_NAMES[zone_index(pct) - 1]


def expanding_percentiles_missing(values: Sequence[float | None]) -> List[Optional[float]]:
    """不做填充的扩张分位；缺失点保持 None，避免未来值前填。

    PE/PB/PS 正式路径：0 视为无效（无定义/无法计算），按缺失跳过、不排最低；
    负值保留。暖机按**累计有效观测数**计：该指标自身非缺失、非零的观测达到
    100 个才出第一个分位；不足 100 时即使行数已过 100 也返回 None。缺失与 0
    不占有效观测、不补空行。达到后扩张使用截至当日的全部有效观测重算。
    """
    from bisect import bisect_left, bisect_right, insort_left
    out: List[Optional[float]] = []
    ordered: List[tuple[bool, float]] = []
    for day, v in enumerate(values):
        if v is None:
            out.append(None)
            continue
        x = float(v)
        if x != x or not math.isfinite(x):
            raise ValueError(f"序列第 {day} 个值不是有限数：{v!r}")
        if x == 0.0:
            # 0 是估值层无效值（无定义），不得排最低；净利润为 0 是财务事实，
            # 不经过本函数，也不得因此被删改。
            out.append(None)
            continue
        k = valuation_key(x)
        insort_left(ordered, k)
        n = len(ordered)
        # 第8次定稿：累计有效观测满100才出首个分位；有效不足时日历行再多也不出。
        if n < WINDOW:
            out.append(None)
            continue
        lo = bisect_left(ordered, k)
        hi = bisect_right(ordered, k)
        rank = (lo + 1 + hi) / 2.0
        out.append((rank - 1.0) / (n - 1.0))
    return out


def zone_gate_mask(
    pcts: Sequence[float | None],
    *,
    warmup: int = WINDOW,
    low: float = 0.20,
    high: float = 0.80,
) -> list[bool]:
    """估值五分区「进入条件」（v100 用户方案）。

    满 ``warmup`` 个交易日后，历史分位**曾 ≤ low** 且**曾 > high**（先后不限）才分区；
    满足当天起（含当天）分区生效。未满足的交易日一律 return False（不分区）。

    边界按方案文字：≤20% 算低区、>80% 算高区；high 用严格大于（与 zone_index 一致）。
    只依赖过去与当天数据，不使用未来。
    """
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


def zone_gate_status(
    pcts: Sequence[float | None],
    *,
    warmup: int = WINDOW,
    low: float = 0.20,
    high: float = 0.80,
) -> dict[str, object]:
    """进入条件的状态摘要（供报告/预检用，不含未来数据）。"""
    mask = zone_gate_mask(pcts, warmup=warmup, low=low, high=high)
    seen_lo = seen_hi = False
    first = None
    valid = 0
    for i, p in enumerate(pcts):
        if p is None:
            continue
        valid += 1
        if p <= low:
            seen_lo = True
        if p > high:
            seen_hi = True
        if first is None and mask[i]:
            first = i
    return {
        "ready": bool(mask[-1]) if mask else False,
        "first_active": first,
        "valid": valid,
        "seen_low": seen_lo,
        "seen_high": seen_hi,
        "warmup": warmup,
        "low": low,
        "high": high,
        "active_days": sum(1 for x in mask if x),
    }


def buy_window(pct: float, width: float = 0.025) -> tuple[float, float]:
    """§3.12 / Q15 / Q31 买入区间：**最新估值分位 ±2.5 个百分点**。

    是分位上的 ±2.5 个百分点（20% → [17.5%, 22.5%]），**不是估值数值的 ±2.5%**。
    端点截断到 [0,1]，并做十进制取整以消除浮点尾差
    （避免 `0.2+0.01 = 0.21000000000000002` 这类值导致边界交易日被漏掉）。
    """
    if pct is None:
        raise ValueError("分位为 None，无法计算买入区间")
    x = float(pct)
    if not (0.0 <= x <= 1.0):
        raise ValueError(f"分位 {x} 超出 [0,1] 值域")
    lo = round(max(0.0, x - width), 10)
    hi = round(min(1.0, x + width), 10)
    return lo, hi


def in_buy_window(pct: float, center: float, width: float = 0.025) -> bool:
    """`pct` 是否落在以 `center` 为中心的买入区间内（闭区间）。"""
    lo, hi = buy_window(center, width)
    y = round(float(pct), 10)
    return lo <= y <= hi


# ---------------------------------------------------------------- 兼容旧伪码（仅供测试比对）

def _bisect_pseudo_code(pct_0_100: float) -> int:
    """逐字复刻 §3.2 伪码，**仅供 test 证明它是错的**，生产代码不调用。"""
    return bisect_right([0, 20, 35, 65, 80, 100], pct_0_100)


# ---------------------------------------------------------------- 统计工具

def mean(values: Sequence[float]) -> Optional[float]:
    """算术平均；空序列返回 None（不返回 0，0 会被读成「收益为 0」）。"""
    xs = [float(v) for v in values if v is not None]
    return sum(xs) / len(xs) if xs else None


def median(values: Sequence[float]) -> Optional[float]:
    """中位数（偶数个取中间两个的平均）；空序列返回 None。"""
    xs = sorted(float(v) for v in values if v is not None)
    n = len(xs)
    if n == 0:
        return None
    mid = n // 2
    return xs[mid] if n % 2 else (xs[mid - 1] + xs[mid]) / 2.0


def stdev(values: Sequence[float]) -> Optional[float]:
    """**样本**标准差（n−1 分母，§3.13「收益标准差 σ」）。

    单个样本返回 None——样本标准差在 n=1 时无定义，不能报 0。
    """
    xs = [float(v) for v in values if v is not None]
    n = len(xs)
    if n < 2:
        return None
    m = sum(xs) / n
    return math.sqrt(sum((v - m) ** 2 for v in xs) / (n - 1))


# PC估值排序的正式代码别名（不改变现有函数行为）。
pc_valuation_order = valuation_key
