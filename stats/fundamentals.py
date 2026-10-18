#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑤ 统计层 · 财务分位（季频）+ 季度环比

口径来源：架构论证方案.md §3.6 §3.7 §3.8、Q10 Q11 Q12 Q13 Q29、§3.14 功能 3-（6）

三个指标（§3.6，全篇只用这三个，归因与财务分位共用）：

| 指标 | 字段 | 性质 |
|---|---|---|
| 归母净利润 TTM | `q.ps.npatshaoehopc.ttm` | 流量，TTM |
| 归母净资产 | `q.bs.tetshaoehopc.t` | **时点值，没有 TTM 这回事**（Q11） |
| 营业总收入 TTM | `q.ps.toi.ttm` | 流量，TTM |

四条红线：

1. **季频，不铺成日频**（§3.8）。财务 TTM 是季频阶跃信号，铺成日频会伪增样本。
2. **第 20 季度暖机，第 21 季起出分位**（§3.8）。各指数财务起点差异极大，
   **不得假设统一起点**；季数 < 21 的指数**无法出财务分位**，标注「财务数据不足」。
3. **可见性用 `reportDate`**（§3.7 / Q13）。这里不再重复实现——统一走
   `contracts.visible_as_of`，因为绕过它就会引入前视偏差。
4. **环比 `g = (本期 − 上期) / |上期| × 100%`**（§3.6 / Q10）。
   分母取绝对值：正基数时与标准分母等价；负基数时避免符号翻转
   （上期 −100、本期 +50：标准分母 −150%，|上期| +150%）。
   **上期 = 0 → N/A**；其余一律照算，不设阈值、不剔除（Q29）。

⚠️ Q29 补充：负基数时 `g` 是**变化倍数**，不是收益率，**不可与正基数样本求均值**。
   本模块用 `sign_of_base` 标记每条记录的基数符号，汇总时强制分组。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Sequence

from contracts import FinPoint, visible_as_of
from stats.percentile import mean, median

#: §3.8：暖机 20 季，第 21 季起出分位
WARMUP_QUARTERS = 20

#: 三个指标的定义（字段名 → 展示名）。Q34：全篇唯一财务取数
FIN_FIELDS: tuple[tuple[str, str], ...] = (
    ("np_ttm", "净利润TTM"),
    ("equity", "净资产"),
    ("revenue_ttm", "营业总收入TTM"),
)


@dataclass
class QuarterPoint:
    """一个季度的财务观测（已按 reportDate 判定可见）。"""

    period: dt.date            # 报告期
    visible_from: dt.date      # 披露日
    values: dict[str, float | None] = field(default_factory=dict)
    #: 环比值（%），对应 FIN_FIELDS
    qoq: dict[str, float | None] = field(default_factory=dict)
    #: 环比时上期基数的符号：+1 / -1 / 0（N/A）
    base_sign: dict[str, int] = field(default_factory=dict)
    #: 季频分位（0~1），第 21 季起才有
    percentile: dict[str, float | None] = field(default_factory=dict)


def quarterly_series(records: Sequence[FinPoint]) -> list[QuarterPoint]:
    """把财务记录整理成按报告期排序的季度序列。

    **去重规则**：同一报告期可能因披露更正出现多条（不同 `reportDate`）。
    取**最晚披露的那条**？不。取**最早披露的那条**——那才是当时市场上真正
    看得到的数字；用更正后的数字会引入"事后诸葛"。
    """
    by_period: dict[dt.date, FinPoint] = {}
    for r in records:
        cur = by_period.get(r.period)
        if cur is None or r.visible_from < cur.visible_from:
            by_period[r.period] = r

    out: list[QuarterPoint] = []
    for p in sorted(by_period):
        r = by_period[p]
        qp = QuarterPoint(period=r.period, visible_from=r.visible_from)
        for fld, _ in FIN_FIELDS:
            qp.values[fld] = r.value(fld)
        out.append(qp)

    # 环比（§3.6 / Q10 / Q11）：相邻两期，上期 = 上一行
    for prev, cur in zip(out, out[1:]):
        for fld, _ in FIN_FIELDS:
            a, b = prev.values.get(fld), cur.values.get(fld)
            g, sign = qoq_change(a, b)
            cur.qoq[fld] = g
            cur.base_sign[fld] = sign

    return out


def qoq_change(prev: float | None, cur: float | None) -> tuple[float | None, int]:
    """§3.6 / Q10：`g = (本期 − 上期) / |上期| × 100%`。

    返回 (增长率%, 上期符号)。符号用于分组汇总（Q29）。
      · 任一侧缺失 → (None, 0)
      · 上期 = 0 → (None, 0)，即 N/A（方案唯一允许的 N/A 情形）
    """
    if prev is None or cur is None:
        return None, 0
    if prev == 0:
        return None, 0
    sign = 1 if prev > 0 else -1
    return (cur - prev) / abs(prev) * 100.0, sign


def quarterly_percentiles(points: Sequence[QuarterPoint]) -> None:
    """就地写入季频分位（§3.8）。

    · 公式与估值一致：`(rank−1)/(n−1)`，最低 0%、最高 100%
    · **扩张窗口 + 20 季暖机**：第 21 季（下标 20）出第一个分位
    · 窗口是**从起点到当期的全部季度**，不是滚动 100 季
      （§3.8 只说「第 20 季度暖机，第 21 季起出分位」，没设滚动窗口）
    """
    for fld, _ in FIN_FIELDS:
        series: list[float] = []
        idx_map: list[int] = []
        for k, qp in enumerate(points):
            v = qp.values.get(fld)
            if v is None:
                continue
            series.append(v)
            idx_map.append(k)

        from stats.percentile import percentile_inc
        import stats.percentile as P
        saved = P.WINDOW
        try:
            P.WINDOW = WARMUP_QUARTERS + 1     # 第 21 个观测出第一个分位
            pcts = [P.percentile_inc(series, i) for i in range(len(series))]
        finally:
            P.WINDOW = saved

        for pos, k in enumerate(idx_map):
            points[k].percentile[fld] = pcts[pos]


def build(records: Sequence[FinPoint]) -> list[QuarterPoint]:
    """一步到位：季度序列 + 环比 + 分位。"""
    pts = quarterly_series(records)
    quarterly_percentiles(pts)
    return pts


# ---------------------------------------------------------------- 汇总

@dataclass
class FinSummary:
    """单个指标的可披露摘要（§3.14 功能 3-（6）「财务分位与环比」）。"""

    field: str
    label: str
    quarters: int = 0
    first_period: dt.date | None = None
    last_period: dt.date | None = None
    #: 最新值
    latest: float | None = None
    #: 最新分位（0~1）；None 表示暖机不足
    latest_pct: float | None = None
    #: 最新环比（%）
    latest_qoq: float | None = None
    latest_base_sign: int = 0
    #: 可用季数
    enough_for_percentile: bool = False
    note: str = ""

    def as_row(self) -> dict[str, object]:
        return {
            "指标": self.label,
            "季数": self.quarters,
            "起": self.first_period.isoformat() if self.first_period else "",
            "止": self.last_period.isoformat() if self.last_period else "",
            "最新值": self.latest,
            "分位": self.latest_pct,
            "环比%": self.latest_qoq,
            "可用": "是" if self.enough_for_percentile else "财务数据不足",
            "说明": self.note,
        }


def summarize(points: Sequence[QuarterPoint]) -> list[FinSummary]:
    """三个指标各出一份摘要。**分位不可用就明说，不用短样本硬算**（§3.14.3）。"""
    out: list[FinSummary] = []
    for fld, label in FIN_FIELDS:
        vals = [p for p in points if p.values.get(fld) is not None]
        s = FinSummary(field=fld, label=label)
        if not vals:
            s.note = "该指标全期无数据（可能超出接口可回溯范围）"
            out.append(s)
            continue

        s.quarters = len(vals)
        s.first_period = vals[0].period
        s.last_period = vals[-1].period
        last = vals[-1]
        s.latest = last.values.get(fld)
        s.latest_pct = last.percentile.get(fld)
        s.latest_qoq = last.qoq.get(fld)
        s.latest_base_sign = last.base_sign.get(fld, 0)
        s.enough_for_percentile = s.latest_pct is not None

        if not s.enough_for_percentile:
            s.note = (f"仅 {s.quarters} 季，不足 {WARMUP_QUARTERS + 1} 季暖机，"
                      f"**无法出财务分位**（§3.8）——不得用短样本硬算")
        elif s.latest_base_sign < 0:
            s.note = "上期为负：环比为**变化倍数**非收益率，不与正基数样本混合求均值（Q29）"
        elif s.latest_base_sign == 0:
            s.note = "上期为 0 或缺失：环比 N/A"
        out.append(s)
    return out


def qoq_distribution(points: Sequence[QuarterPoint], fld: str) -> dict[str, dict[str, float | int | None]]:
    """环比分布，**按上期符号分组**（Q29）。

    负基数样本不与正基数样本求均值——混在一起算出来的数没有经济含义。
    返回 {"正基数": {...}, "负基数": {...}}，两组各自 count/mean/median。
    """
    groups: dict[str, list[float]] = {"正基数": [], "负基数": []}
    for p in points:
        g = p.qoq.get(fld)
        sg = p.base_sign.get(fld, 0)
        if g is None or sg == 0:
            continue
        groups["正基数" if sg > 0 else "负基数"].append(g)

    out: dict[str, dict[str, float | int | None]] = {}
    for k, xs in groups.items():
        out[k] = {"count": len(xs), "mean": mean(xs), "median": median(xs)}
    return out
