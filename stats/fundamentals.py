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
    #: v56：该字段**真实**出第一个分位时所处的季度下标（0 基）。
    #: 与 WARMUP_QUARTERS（=20，即「第 21 季」）的差 = 早期空洞造成的推迟量。
    #: 报告必须按字段披露这个真实季位，否则「第 21 季起」这句话
    #: 对净利润/营收这两个有空洞的字段就是假的。
    first_pct_index: dict[str, int] = field(default_factory=dict)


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

    · 公式形式与估值一致：`(rank−1)/(n−1)`，最低 0%、最高 100%；
      财务分位仍按自然升序，不沿用 §1.1 估值序 B。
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

            # ⚠️ v56：暖机口径必须**按季度计数**，不能按「有值的观测数」计数。
            #
            #    原实现直接拿 `pos`（第几个非空观测）去对 WARMUP_QUARTERS，
            #    而方案 §3.8 说的是「**第 20 季度**暖机，**第 21 季**起出分位」——
            #    主语是季度，不是观测。两者只在「一个季度都不缺」时才相等。
            #    财务 TTM 早期有随机空洞（manifest 已知限制：2004-06~2006-03
            #    有 6~7 期为空），一旦缺一期，`pos` 就比真实季度下标落后一格，
            #    于是「第 21 季出分位」实际被推迟到「第 27 季」——
            #    报告却仍写着「第 21 季起」，读者按披露去核对会发现对不上。
            #
            #    实测（v56）：
            #      中证酒 净资产 无空洞 → 首个分位 = 第 21 季（下标 20）✓
            #      中证酒 净利润 缺 6 期 → 首个分位 = 第 27 季（下标 26）
            #      CS创新药 净利润 缺 6 期 → 首个分位 = 第 27 季（下标 26）
            #    两条都对不上「第 21 季」这一个说法，说明披露必须**分字段**给。
            #
            #    ⚠️ v56 第一版只在 `pos == WARMUP_QUARTERS` 时记录首个分位季位。
            #    编程复核指出：若某字段观测数 < 21（`pos` 最大 < 20），这个分支
            #    永不命中，`first_pct_quarter` 静默为 None——而 `summarize()` 里
            #    「不足暖机」那条分支又只在 `latest_pct is None` 时才走，
            #    于是出现了「共 20 期有值，不足 21 期暖机」这种**观测数不足**
            #    与**季度数不足**混为一谈的新假话。
            #    改成：**只要算出非空分位且尚未记录，就记为第一个**。
            #    这样无论观测数多少，记下的都是真实的首分位季位。
            if pcts[pos] is not None and fld not in points[k].first_pct_index:
                points[k].first_pct_index[fld] = k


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
    #: v56：该字段**真实**出第一个分位的季度序号（1 基）。
    #: None 表示无分位。与 `WARMUP_QUARTERS+1`（=21）的差即早期空洞造成的推迟。
    first_pct_quarter: int | None = None
    #: v56：实际出过分位的**期数**（数出来的，不是「首季位−1」推的）
    n_percentile: int = 0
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

        # v56：记录该字段**真实**的首个分位季位（1 基，便于直接写进报告）。
        # 与方案「第 21 季」的差 = 早期空洞造成的推迟，必须如实披露——
        # 否则报告写着「第 21 季起」，读者按 21 季去核却发现第一格还是空的。
        fi = [p.first_pct_index.get(fld) for p in points
              if p.first_pct_index.get(fld) is not None]
        s.first_pct_quarter = (fi[0] + 1) if fi else None
        #: 实际出过分位的**期数**（直接数，不用"首季位−1"推——两者不等，
        #: 中间可能还有别的空缺，财务复核实测这条推算会得出偏小的假数）
        s.n_percentile = sum(1 for p in points
                             if p.percentile.get(fld) is not None)

        if not s.enough_for_percentile:
            # v56：**必须分清是哪一种「不够」**，不能一律说「不足 21 季暖机」：
            #   · 观测本来就少（< 21 个有值）→ 是真的攒不出分位
            #   · 观测够但最新那期没好数据 → 是当期缺，不是历史不够
            # v55 在这里一律写「仅 N 季，不足 21 季暖机」，
            # 对「有 27 期、但最近 6 期为空」的指数就是错的。
            if s.quarters >= WARMUP_QUARTERS + 1:
                has_note = (f"共 {s.quarters} 期有值，但最新一期"
                            f"（{s.last_period}）该字段为空，故最新分位不可用；"
                            f"历史上已出过 {s.n_percentile} 期分位")
            else:
                has_note = (f"共 {s.quarters} 期有值，"
                            f"不足 {WARMUP_QUARTERS + 1} 期暖机门槛")
            s.note = f"{has_note}，**无法给出最新财务分位**（§3.8）——不得用短样本硬算"
        elif s.first_pct_quarter is not None and s.first_pct_quarter > WARMUP_QUARTERS + 1:
            # 真实季位晚于方案值 → 明确写出推迟量，不让「第 21 季」这句谎话继续存在
            delay = s.first_pct_quarter - (WARMUP_QUARTERS + 1)
            base = ("上期为负：环比为**变化倍数**非收益率，不与正基数样本混合求均值（Q29）"
                    if s.latest_base_sign < 0 else
                    ("上期为 0 或缺失：环比 N/A" if s.latest_base_sign == 0 else ""))
            s.note = (f"实际自第 {s.first_pct_quarter} 季起出分位"
                      f"（早期缺 {delay} 期，晚于方案第 {WARMUP_QUARTERS + 1} 季）"
                      + (f"；{base}" if base else ""))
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


# ---------------------------------------------------------------- P18 形式：分段分布
#
# 甲方要求把 PDF《投资历程回顾及经验分享》P18 的**统计形式**搬到单指数上（选 B 方案：
# 只搬形式，不做 326 只指数的横截面）。P18 的四张表长这样：
#
#   表1 净资产 · 分位分布：<50% 占 9.2%、≥95% 占 47.1%、≥99% 占 12.5%，
#        并按 [0,20) [20,40) [40,60) [60,80) [80,95) [95,99) [99,100] 七段给占比
#   表2 净资产 · 环比增速：<0% 17.7% / [0,1%) 8.1% / [1,2%) 11.0% / [2,4%) 25.8%
#                        / [4,8%) 24.8% / >8% 12.7%，另给上涨占比、只涨不跌指数
#   表3/表4 净利润同构
#
# ⚠️ **单指数上这些百分比的含义与 PDF 不同**，必须说清：
#    PDF 的分母是「326 只指数 × 各自的季度」= 776,054 个样本点，
#    所以「≥95% 占 47.1%」= 全市场有 47.1% 的观测落在极高分位。
#    本模块的分母是**这一只指数的几十个季度**，
#    所以「≥95% 占 47.1%」= 这只指数自己有 47.1% 的季度处于极高分位。
#    前者描述「市场普遍贵不贵」，后者描述「这只指数是不是长期贴顶」。
#    报告里必须把分母写出来，不能让读者把后者当前者。

#: P18 表1/表3 的分位七段（左闭右开，最后一段含 1.0）
PCT_BINS: tuple[tuple[str, float, float], ...] = (
    ("[0,20%)", 0.00, 0.20),
    ("[20,40%)", 0.20, 0.40),
    ("[40,60%)", 0.40, 0.60),
    ("[60,80%)", 0.60, 0.80),
    ("[80,95%)", 0.80, 0.95),
    ("[95%,99%)", 0.95, 0.99),
    ("[99%,100%]", 0.99, 1.0000001),
)

#: P18 表2/表4 的环比六段（单位 %，左闭右开，最后一段开口）
QOQ_BINS: tuple[tuple[str, float | None, float | None], ...] = (
    ("<0% 下降", None, 0.0),
    ("[0,1%)", 0.0, 1.0),
    ("[1%,2%)", 1.0, 2.0),
    ("[2%,4%)", 2.0, 4.0),
    ("[4%,8%)", 4.0, 8.0),
    (">8% 高速", 8.0, None),
)


def _in_bin(x: float, lo: float | None, hi: float | None) -> bool:
    """左闭右开；lo=None 表示无下界，hi=None 表示无上界。"""
    if lo is not None and x < lo:
        return False
    if hi is not None and x >= hi:
        return False
    return True


def pct_distribution(points: Sequence[QuarterPoint], fld: str) -> dict[str, object]:
    """P18 表1/表3 形式：分位分布的七段占比 + 三个阈值占比。

    分母 = **本指数该指标的有效分位期数**（暖机 20 季之后的那些季），
    不是全部季数——暖机期没有分位，混进分母会把占比稀释。
    """
    xs = [p.percentile.get(fld) for p in points]
    xs = [v for v in xs if v is not None]
    n = len(xs)
    if n == 0:
        return {"n": 0, "bins": [], "lt50": None, "ge95": None, "ge99": None,
                "mean": None, "median": None,
                "note": f"无有效分位（不足 {WARMUP_QUARTERS + 1} 季暖机）"}

    bins = []
    for label, lo, hi in PCT_BINS:
        k = sum(1 for v in xs if _in_bin(v, lo, hi))
        bins.append({"label": label, "count": k, "share": k / n})

    return {
        "n": n,
        "bins": bins,
        "lt50": sum(1 for v in xs if v < 0.50) / n,
        "ge95": sum(1 for v in xs if v >= 0.95) / n,
        "ge99": sum(1 for v in xs if v >= 0.99) / n,
        "mean": mean(xs),
        "median": median(xs),
        "note": "",
    }


def qoq_bins(points: Sequence[QuarterPoint], fld: str) -> dict[str, object]:
    """P18 表2/表4 形式：环比增速的六段占比 + 上涨占比 + 分位数。

    ⚠️ 与 `qoq_distribution()` 的区别：那个按**上期基数符号**分组（Q29 要求，
    负基数不能与正基数混算均值）；本函数按**增速区间**分箱（P18 形式）。
    两者并存，各管一件事，不要互相替代。

    ⚠️ 负基数样本（上期 < 0）的环比是「变化倍数」不是收益率（Q29），
    放进增速分箱会误导——所以本函数**排除负基数样本**，并把排除数写进 note。
    """
    xs: list[float] = []
    excluded_neg = 0
    excluded_zero = 0
    for p in points:
        g = p.qoq.get(fld)
        sg = p.base_sign.get(fld, 0)
        if g is None:
            if sg == 0:
                excluded_zero += 1
            continue
        if sg < 0:
            excluded_neg += 1
            continue
        xs.append(g)

    n = len(xs)
    note_parts = []
    if excluded_neg:
        note_parts.append(f"已排除 {excluded_neg} 期负基数（环比为变化倍数非收益率，Q29）")
    if excluded_zero:
        note_parts.append(f"{excluded_zero} 期上期为 0/缺失记 N/A")

    if n == 0:
        return {"n": 0, "bins": [], "up_share": None, "median": None, "mean": None,
                "p10": None, "p90": None, "note": "；".join(note_parts) or "无有效环比"}

    bins = []
    for label, lo, hi in QOQ_BINS:
        k = sum(1 for v in xs if _in_bin(v, lo, hi))
        bins.append({"label": label, "count": k, "share": k / n})

    srt = sorted(xs)
    return {
        "n": n,
        "bins": bins,
        "up_share": sum(1 for v in xs if v > 0) / n,
        "median": median(xs),
        "mean": mean(xs),
        "p10": _pct(srt, 0.10),
        "p90": _pct(srt, 0.90),
        "note": "；".join(note_parts),
    }


def _pct(sorted_vals: Sequence[float], q: float) -> float | None:
    """线性插值分位数（与 numpy 默认一致）。"""
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = q * (len(sorted_vals) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1 - frac) + sorted_vals[hi] * frac


def flat_asset_pct_distribution(points: Sequence[QuarterPoint]) -> dict[str, object]:
    """「单边上涨」诊断：分位分布是否结构性偏高（P18 的解读句）。

    P18 原文：「分位分布结构性偏高（中位 94.4%），根因为净资产长期单边上滚。」

    这里给的是判定依据而不是结论：中位分位 + `<50%` 占比。两者同时出现
    （中位 > 80% 且 <50% 占比 < 15%）才提示「结构性偏高」。
    阈值写死在代码里，报告里同时给出原始数值，读者可自行判断。
    """
    d = pct_distribution(points, "equity")
    med = d.get("median")
    lt50 = d.get("lt50")
    flag = False
    if med is not None and lt50 is not None:
        flag = med > 0.80 and lt50 < 0.15
    return {"median": med, "lt50": lt50, "flag": flag}
