#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑤ 统计层 · 点位 vs 估值 的相关性与显著性（模块 3-5）

口径来源：指数投资分析Skill方案.md §3.9、§3.11、Q14、Q30

**两个口径都要给，缺一个读者就会得出错误结论**（§3.9 原话）：

| 口径 | 定义 | 沪深300 实测 |
|---|---|---|
| 水平值 | corr(cp, 估值) | 0.13~0.40 |
| 变化率 | corr(Δcp, Δ估值) | 0.87~0.96 |

水平值只有 0.1~0.4，是因为点位二十年整体上行（有趋势）、PE 在 10~20 之间来回，
两条线各走各的长趋势。**这个数小不代表两者没关系**，只代表绝对水平不同步。
只报 0.19 会让读者以为「点位与估值基本无关」——而这是错的。

显著性（§3.9）：
  · **变化率报 95% 区间**，用 **Newey-West** 标准误
    （滞后阶 = 该频率下一次持有期长度：日 252 / 周 52 / 月 12 / 季 1）
  · **水平值不报** —— 序列带长期趋势，不满足平稳假设，算出来的区间没有意义，
    宁可不给。这不是"偷懒"，是避免给出一个看起来严谨其实无效的数字。

⚠️ Q30：§3.9 在方案里出现了两次（点位vs估值 / 收益样本自相关），
   分属两节不得混谈。本模块只做**前者**；后者在 stats_hold.py。
"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field
from typing import Mapping, Sequence

from stats.tradingcal import FREQUENCIES, FREQ_DAILY, NW_LAGS, resample_last

#: §3.9：三个倍数 × 两个口径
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
    # 显著性：**只有变化率有**（§3.9）
    ci_low: float | None = None
    ci_high: float | None = None
    se: float | None = None
    nw_lags: int = 0
    note: str = ""

    @property
    def has_ci(self) -> bool:
        return self.ci_low is not None and self.ci_high is not None


# ---------------------------------------------------------------- Newey-West

def newey_west_se(x: Sequence[float], y: Sequence[float], lags: int) -> tuple[float | None, float | None]:
    """相关系数的 Newey-West 标准误与自由度。

    做什么：相邻两天的涨跌互相牵扯（今天涨、明天多半还涨），普通 t 检验会把这种
    「自己跟自己相关」当成新信息，把区间算窄。Newey-West 就是在标准误里扣掉这部分。

    实现：对相关系数 r 用 Fisher z 变换 `z = atanh(r)`，其渐近方差 ≈ 1/(n−3)。
    在**自相关存在**时，有效信息量下降，故把方差乘以「方差膨胀因子」

        VIF = 1 + 2·Σ_{k=1..L} (1 − k/(L+1))·ρ_k²

    其中 ρ_k 为 z 序列（近似为去均值后的乘积序列）的滞后 k 自相关，
    权重 (1−k/(L+1)) 是 Bartlett 核——这正是 Newey-West 的核函数。
    然后 `se_z = sqrt(VIF/(n−3))`，区间在 z 尺度上取 ±1.96·se_z，再 tanh 回 r。

    为什么在 z 尺度上做而不是直接在 r 上做：r 的分布是有界的、偏斜的，
    直接加减标准误会越出 [−1,1]；z 近似正态，区间天然落在合法范围。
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
    se = math.sqrt(max(vif, 0.0) / dof)
    return se, float(dof)


def fisher_ci(r: float, se_z: float, level: float = 0.95) -> tuple[float, float]:
    """Fisher z 尺度上取区间再变换回 r。"""
    z = math.atanh(max(min(r, 0.999999), -0.999999))
    # 正态近似 95% → 1.959964；用固定值避免依赖 scipy
    zc = 1.959963985 if abs(level - 0.95) < 1e-9 else 1.959963985
    lo = math.tanh(z - zc * se_z)
    hi = math.tanh(z + zc * se_z)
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
        lags = NW_LAGS.get(freq, 1)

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
                note="带长期趋势，不满足平稳假设，按 §3.9 不报显著性"))

            # 变化率
            df = diff_log(lv)
            xb, yb = _paired(cp_df, df)
            r_df = pearson(xb, yb)
            cell = CorrCell(m, "变化率", freq, r=r_df, n=len(xb), nw_lags=lags)
            if r_df is not None:
                se, _dof = newey_west_se(xb, yb, lags)
                if se is not None:
                    cell.se = se
                    lo, hi = fisher_ci(r_df, se)
                    cell.ci_low, cell.ci_high = lo, hi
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


def significance_table(cells: Sequence[CorrCell]) -> list[dict[str, object]]:
    """变化率口径的显著性明细（水平值不进这张表，§3.9）。"""
    rows: list[dict[str, object]] = []
    for c in cells:
        if c.measure != "变化率":
            continue
        rows.append({
            "倍数": c.multiple, "频率": c.freq, "r": c.r, "n": c.n,
            "NW滞后": c.nw_lags,
            "95%CI下": c.ci_low, "95%CI上": c.ci_high,
            # 区间是否跨过 0，直接决定「能否说显著」
            "跨0": ("是" if (c.ci_low is not None and c.ci_high is not None
                             and c.ci_low <= 0 <= c.ci_high) else ""),
        })
    return rows
