#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑤ 统计层 · 点位 vs 估值 的相关性与参考区间（模块 3-5）

口径来源：指数投资分析口径规约 §13

**两个口径都要给，缺一个读者就会得出错误结论**：

| 口径 | 定义 | 沪深300 实测 |
|---|---|---|
| 水平值 | corr(cp, 估值) | 0.13~0.40 |
| 变化率 | corr(Δcp, Δ估值) | 0.87~0.96 |

水平值只有 0.1~0.4，是因为点位二十年整体上行（有趋势）、PE 在 10~20 之间来回，
两条线各走各的长趋势。**这个数小不代表两者没关系**，只代表绝对水平不同步。
只报 0.19 会让读者以为「点位与估值基本无关」——而这是错的。

参考区间（§13）：
  · **水平值只报 r 与样本数，不报区间。**
  · **变化率报 95% 参考区间**：按该频率设定的最大滞后阶，对两序列标准化
    乘积序列的自相关平方作加权放大，再对 r 作 Fisher 变换取区间并映回
    合法范围。这只是启发式自相关调整的参考区间，不作统计推断。
  · 区间跨 0 仅表示未显示稳定方向。

⚠️ 这里的自相关是上述标准化乘积序列自身的滞后相关，不是第 5 条持有期
   收益样本之间的自相关（后者在 stats_hold.py），两者不得混谈。
"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field
from typing import Mapping, Sequence

from stats.tradingcal import CORR_MAX_LAGS, FREQUENCIES, resample_last

#: §13：三个倍数 × 两个口径
MULTIPLES = ("PE", "PB", "PS")
MEASURES = ("水平值", "变化率")


def pearson(x: Sequence[float], y: Sequence[float]) -> float | None:
    """皮尔逊相关系数。样本 < 3 或任一侧方差为 0 时返回 None。

    返回 None 而不是 0：0 意味着「测出来不相关」，None 意味着「测不了」，
    两者在报告里必须区分开。
    """
    n = len(x)
    if n != len(y) or n < 3:
        return None
    mx = sum(x) / n
    my = sum(y) / n
    sxx = sum((a - mx) ** 2 for a in x)
    syy = sum((b - my) ** 2 for b in y)
    if sxx <= 0 or syy <= 0:
        return None
    sxy = sum((a - mx) * (b - my) for a, b in zip(x, y))
    return sxy / math.sqrt(sxx * syy)


def diff_log(values: Sequence[float | None]) -> list[float | None]:
    """对数差分 Δln(x)。任一端缺失/非正 → None（保留位置，不压缩序列）。"""
    out: list[float | None] = [None]
    for a, b in zip(values, values[1:]):
        if a is None or b is None or a <= 0 or b <= 0:
            out.append(None)
        else:
            out.append(math.log(b / a))
    return out


@dataclass
class CorrCell:
    """一个 (倍数, 口径, 频率) 格子的结果。"""

    multiple: str
    measure: str
    freq: str
    r: float | None = None
    n: int = 0
    # 启发式自相关调整参考区间：**只有变化率有**（§13）；水平值只报 r 与 n
    ref_low: float | None = None
    ref_high: float | None = None
    ref_scale: float | None = None
    max_lag: int = 0
    note: str = ""

    @property
    def has_ref_interval(self) -> bool:
        return self.ref_low is not None and self.ref_high is not None


# ---------------------------------------------------------------- 启发式自相关调整

def heuristic_autocorr_scale(x: Sequence[float], y: Sequence[float],
                             lags: int) -> tuple[float | None, float | None]:
    """变化率相关的启发式自相关调整尺度（Fisher z 尺度）与自由度。

    做什么：相邻期的涨跌可能互相牵扯（今天涨、明天多半还涨），把这种
    「自己跟自己相关」当成新信息会让区间偏窄。这里按最大滞后阶，对标准化
    乘积序列的自相关平方作加权放大：历史信息重叠越多，参考区间越宽。

    实现：对相关系数 r 用 Fisher z 变换 `z = atanh(r)`，以 1/(n−3) 作为基准方差。
    在**自相关存在**时，有效信息量下降，故把方差乘以启发式「方差膨胀因子」

        VIF = 1 + 2·Σ_{k=1..L} (1 − k/(L+1))·ρ_k²

    其中 ρ_k 为 z 序列（近似为去均值后的乘积序列）的滞后 k 自相关，
    权重 (1−k/(L+1)) 随滞后阶线性递减。
    然后 `scale_z = sqrt(VIF/(n−3))`，区间在 z 尺度上取 ±1.96·scale_z，再 tanh 回 r。

    这是启发式调整，不对应某个已实现的渐近方差估计量；返回的尺度只用于
    构造上述参考区间，不作统计推断。

    为什么在 z 尺度上做而不是直接在 r 上做：r 的分布是有界且偏斜的，
    直接加减会越出 [−1,1]；z 变换后经 tanh 映回，区间落在合法范围。
    """
    n = len(x)
    if n != len(y) or n < 4:
        return None, None
    r = pearson(x, y)
    if r is None:
        return None, None
    # 近似：用 x、y 各自的标准化乘积序列代替 z 序列的自相关
    mx = sum(x) / n
    my = sum(y) / n
    sx = math.sqrt(sum((a - mx) ** 2 for a in x) / n) or 1e-12
    sy = math.sqrt(sum((b - my) ** 2 for b in y) / n) or 1e-12
    u = [((a - mx) / sx) * ((b - my) / sy) for a, b in zip(x, y)]
    mu = sum(u) / n
    u = [v - mu for v in u]
    var_u = sum(v * v for v in u) / n
    if var_u <= 0:
        return None, None

    L = max(1, min(lags, n - 2))
    acc = 0.0
    for k in range(1, L + 1):
        cov = sum(u[i] * u[i - k] for i in range(k, n)) / n
        rho = cov / var_u
        acc += (1.0 - k / (L + 1.0)) * (rho * rho)
    vif = 1.0 + 2.0 * acc

    dof = max(n - 3, 1)
    scale_z = math.sqrt(max(vif, 0.0) / dof)
    return scale_z, float(dof)


def fisher_interval(r: float, scale_z: float, level: float = 0.95) -> tuple[float, float]:
    """Fisher z 尺度上取启发式参考区间再变换回 r。"""
    z = math.atanh(max(min(r, 0.999999), -0.999999))
    # 正态近似 95% → 1.959964；用固定值避免依赖 scipy
    zc = 1.959963985 if abs(level - 0.95) < 1e-9 else 1.959963985
    lo = math.tanh(z - zc * scale_z)
    hi = math.tanh(z + zc * scale_z)
    return lo, hi


# ---------------------------------------------------------------- 主流程

def correlate(dates: Sequence[dt.date],
              series: Mapping[str, Sequence[float | None]],
              *,
              freqs: Sequence[str] = FREQUENCIES,
              ) -> list[CorrCell]:
    """按四频率 × 三倍数 × 两口径 计算全部相关系数。

    `series` 需含 "cp" 与 "PE"/"PB"/"PS" 四条序列，与 `dates` 等长、升序。
    """
    out: list[CorrCell] = []
    for freq in freqs:
        picks = resample_last(dates, freq)
        pos = {d: i for i, d in enumerate(dates)}
        idx = [pos[d] for d in picks]

        cp_lv = [series["cp"][i] for i in idx]
        cp_df = diff_log(cp_lv)
        lags = CORR_MAX_LAGS.get(freq, 1)

        for m in MULTIPLES:
            vals = series.get(m)
            if vals is None:
                out.append(CorrCell(m, "水平值", freq, note="该倍数无数据"))
                out.append(CorrCell(m, "变化率", freq, note="该倍数无数据"))
                continue

            lv = [vals[i] for i in idx]
            # 水平值：对齐非空对
            xa, ya = _paired(cp_lv, lv)
            r_lv = pearson(xa, ya)
            out.append(CorrCell(
                m, "水平值", freq, r=r_lv, n=len(xa),
                note="水平值只报相关与样本数，不报参考区间"))

            # 变化率
            df = diff_log(lv)
            xb, yb = _paired(cp_df, df)
            r_df = pearson(xb, yb)
            cell = CorrCell(m, "变化率", freq, r=r_df, n=len(xb), max_lag=lags)
            if r_df is not None:
                scale_z, _dof = heuristic_autocorr_scale(xb, yb, lags)
                if scale_z is not None:
                    cell.ref_scale = scale_z
                    lo, hi = fisher_interval(r_df, scale_z)
                    cell.ref_low, cell.ref_high = lo, hi
            out.append(cell)
    return out


def _paired(a: Sequence[float | None], b: Sequence[float | None]
            ) -> tuple[list[float], list[float]]:
    xs: list[float] = []
    ys: list[float] = []
    for u, v in zip(a, b):
        if u is None or v is None:
            continue
        xs.append(float(u))
        ys.append(float(v))
    return xs, ys


def build_series(daily: Sequence, ) -> tuple[list[dt.date], dict[str, list[float | None]]]:
    """把 DailyPoint 序列拆成 (dates, {cp, PE, PB, PS})。缺失保持 None。"""
    dates = [p.date for p in daily]
    return dates, {
        "cp": [p.cp for p in daily],
        "PE": [p.pe for p in daily],
        "PB": [p.pb for p in daily],
        "PS": [p.ps for p in daily],
    }


def table(cells: Sequence[CorrCell]) -> dict[str, dict[str, dict[str, float | None]]]:
    """整理成 频率 → 口径 → 倍数 的三层字典，方便直接渲表格。"""
    out: dict[str, dict[str, dict[str, float | None]]] = {}
    for c in cells:
        out.setdefault(c.freq, {}).setdefault(c.measure, {})[c.multiple] = c.r
    return out


def reference_interval_table(cells: Sequence[CorrCell]) -> list[dict[str, object]]:
    """变化率口径的启发式参考区间明细（水平值不进这张表，§13）。"""
    rows: list[dict[str, object]] = []
    for c in cells:
        if c.measure != "变化率":
            continue
        rows.append({
            "倍数": c.multiple, "频率": c.freq, "r": c.r, "n": c.n,
            "最大滞后阶": c.max_lag,
            "95%参考区间下": c.ref_low, "95%参考区间上": c.ref_high,
            # 区间是否跨过 0：跨 0 仅表示未显示稳定方向
            "跨0": ("是（未显示稳定方向）"
                    if (c.ref_low is not None and c.ref_high is not None
                        and c.ref_low <= 0 <= c.ref_high) else ""),
        })
    return rows
