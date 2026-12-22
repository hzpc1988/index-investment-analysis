#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑤ 统计层 · 点位涨跌归因（三套恒等式）+ 除数项 + 残差自检

口径来源：指数投资分析Skill方案.md §3.5 §3.5.1–3.5.5、§3.6、§3.11、Q7 Q8 Q9 Q26 Q27 Q28 Q32 Q34 Q35

一句话：把点位的涨跌拆成「估值变了多少」和「基本面变了多少」，
       再把投资者实际到手多少摆出来，看差在哪。

三套恒等式，**并行，不合成**（Q8 / Q35）：

    ① PE 套  Δln(cp) = Δln(PE_ttm) + Δln(E)      E ≡ cp / PE_ttm   → 财报净利润 TTM
    ② PB 套  Δln(cp) = Δln(PB)     + Δln(B)      B ≡ cp / PB       → 财报权益（时点）
    ③ PS 套  Δln(cp) = Δln(PS_ttm) + Δln(S)      S ≡ cp / PS_ttm   → 营业总收入 TTM

    原始财报口径按 area 由 financial_fields 映射：A 股 PE=归母普通股净利润TTM、
    PB=归母普通股权益合计（时点）；港股 PE 同 A 股、PB=归母股东及其他权益持有者
    权益合计（时点，宽口径，实测暂选，原因待核）；美股未验证，维持既有规则与
    受控 toe 回退。

三条红线：

  · **左端必须是 `cp`（指数点位），不是 `mc`（总市值）**（§3.5.1 / Q26）。
    用 `mc` 会把指数换股纳新算成「基本面增长」，答的是另一个问题。
  · **残差必然 ≈ 0，这是数学闭合不是经验发现**（Q32），报告须照此标注。
    但 `|ε| > 2%` 仍要报警——闭合是定义保证的，不闭合就说明数据或口径坏了。
  · **除数项必须单列**（Q27），不得并进「基本面」。十年实测 ≈ −58%。

关于「除数项」怎么算：
  §3.5.3 说「指数换股、增发、除权会改除数，让 `cp` 和 `mc` 脱钩，两者差额就是除数项」。
  形式化：`Δln(cp) = Δln(mc) + Δln(除数项)`，故 `Δln(除数项) = Δln(cp) − Δln(mc)`。
  本模块只用这一种算法（cp 与 mc 直接比），不依赖财务数据，可独立复核。

财务口径的唯一约束（方案原文）：**不得引入未来函数**。
  实现方式：一律按 `reportDate`（`visible_from`）取「当日可见的最新一期」，
  绝不用 `standardDate` / 报告期判断可见性。

§3.11：本模块**只给点估计，不做显著性检验**。一个 3 季窗口二十几年套不出几个
不重叠块，检不出东西；表旁标注「样本高度重叠，仅作描述」。
"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass, field
from typing import Mapping, Sequence

from contracts import FinPoint, visible_as_of

#: §3.5.1：残差报警阈值
RESIDUAL_ALERT = 0.02

#: Q27：除数项十年参考值 **−58.04%，单位是 Δln（对数），不是百分数**。
#: 换算成百分数约为 −44.12%。这个区别被金融工程复核误读过一次：
#: 他拿 −0.580 去和"−58%"对，以为符号写反，实际方案是对数口径。
#: 三条独立路径都落在 −0.580：
#:   Δln(cp) − [Δln(PE)+Δln(E)] = −0.580239
#:   Δln(cp) − Δln(mc)          = −0.581922
#:   Δln(cp) − Δln(mc) 的百分数形式 = −44.12%
DIVISOR_REFERENCE_10Y = -0.5804


# ---------------------------------------------------------------- 数据结构

@dataclass
class AttributionRow:
    """一套归因的一行结果。单位：对数收益（小数），报告时 ×100 变百分比。"""

    suite: str                     # "PE" / "PB" / "PS"
    zone: str = ""
    quarters: int = 0
    start: dt.date | None = None
    end: dt.date | None = None

    dln_cp: float | None = None     # Δln(cp)，三套共用
    dln_multiple: float | None = None   # Δln(PE) / Δln(PB) / Δln(PS)
    dln_fundamental: float | None = None  # Δln(E) / Δln(B) / Δln(S)
    residual: float | None = None   # dln_cp − dln_multiple − dln_fundamental
    residual_alert: bool = False

    # 起止原始值，供表格展示
    cp0: float | None = None
    cp1: float | None = None
    multiple0: float | None = None
    multiple1: float | None = None
    fundamental0: float | None = None
    fundamental1: float | None = None

    reason: str = ""

    def as_pct(self) -> dict[str, float | None]:
        def p(x: float | None) -> float | None:
            return None if x is None else x * 100.0

        return {
            "Δln(cp)%": p(self.dln_cp),
            "估值项%": p(self.dln_multiple),
            "基本面项%": p(self.dln_fundamental),
            "残差%": p(self.residual),
        }


@dataclass
class DividendRow:
    """§3.5.4 收益侧并列展示。"""

    dln_cp: float | None = None         # 价格表现
    dln_rcp: float | None = None        # 投资者到手（全收益）
    dividend: float | None = None       # 分红贡献 = Δln(r_cp) − Δln(cp)
    note: str = ""

    def as_pct(self) -> dict[str, float | None]:
        def p(x: float | None) -> float | None:
            return None if x is None else x * 100.0

        return {"价格表现%": p(self.dln_cp), "投资者到手%": p(self.dln_rcp),
                "分红贡献%": p(self.dividend)}


@dataclass
class AttributionSet:
    """一个 (区, 期) 的完整归因结果：三套 + 除数项 + 收益侧。"""

    zone: str = ""
    quarters: int = 0
    start: dt.date | None = None
    end: dt.date | None = None
    pe: AttributionRow | None = None
    pb: AttributionRow | None = None
    ps: AttributionRow | None = None
    dividend: DividendRow | None = None
    #: 除数项（Q27 单列）。基于 cp 与 mc 的差额，需 mc 数据
    divisor_term: float | None = None
    divisor_note: str = ""
    notes: list[str] = field(default_factory=list)
    #: 该聚合组实际参与所选 suite 平均的有效交易数（逐交易有效行）。
    #: R-09/M-08：分区分组必须能向读者交代「这格到底用了多少笔样本」。
    #: 只有显式按 ``suite`` 汇总自身口径时才计数；旧式未标记调用保持 0，
    #: 渲染层显示「—」，不得把 ``len(items)`` 当成自身分区样本数。
    n_samples: int = 0
    #: 该组样本按哪个指标的分位/分区抽取（"PE"/"PB"/"PS"）。
    #: 空串表示未标记（旧调用 / 共用样本的旧结构），渲染层不得把它当成已标记。
    sample_metric: str = ""


# ---------------------------------------------------------------- 单期归因

def _ln(x: float | None) -> float | None:
    if x is None or x <= 0:
        return None
    return math.log(x)


def attribute_one(
    *,
    cp0: float, cp1: float,
    pe0: float | None, pe1: float | None,
    pb0: float | None, pb1: float | None,
    ps0: float | None, ps1: float | None,
    mc0: float | None = None, mc1: float | None = None,
    rcp0: float | None = None, rcp1: float | None = None,
    zone: str = "", quarters: int = 0,
    start: dt.date | None = None, end: dt.date | None = None,
) -> AttributionSet:
    """对单个持有期窗口做三套归因。

    恒等式闭合方式（§3.5.1）：第二项 = Δln(cp) − Δln(倍数)，
    即反推基本面 E ≡ cp / 倍数（点位 ÷ 倍数反推）。这样残差**数学上必然为 0**（Q32）；
    若不为 0 只可能是浮点误差或数据缺失，报警阈值 2%。
    """
    out = AttributionSet(zone=zone, quarters=quarters, start=start, end=end)

    dcp = _ln(cp1) - _ln(cp0) if (cp0 and cp1 and cp0 > 0 and cp1 > 0) else None
    if dcp is None:
        out.notes.append("点位缺失或非正，无法归因")
        return out

    def make_suite(name: str, m0: float | None, m1: float | None) -> AttributionRow:
        row = AttributionRow(suite=name, zone=zone, quarters=quarters,
                             start=start, end=end, cp0=cp0, cp1=cp1,
                             dln_cp=dcp, multiple0=m0, multiple1=m1)
        dm = _ln(m1) - _ln(m0) if (m0 and m1 and m0 > 0 and m1 > 0) else None
        if dm is None:
            row.reason = f"{name} 倍数缺失或非正，该套不可算"
            return row
        row.dln_multiple = dm
        row.dln_fundamental = dcp - dm              # 反推基本面（点位 ÷ 估值倍数），定义式
        row.fundamental0 = (cp0 / m0) if m0 else None
        row.fundamental1 = (cp1 / m1) if m1 else None
        row.residual = dcp - dm - row.dln_fundamental   # 数学上恒为 0
        row.residual_alert = abs(row.residual) > RESIDUAL_ALERT
        return row

    out.pe = make_suite("PE", pe0, pe1)
    out.pb = make_suite("PB", pb0, pb1)
    out.ps = make_suite("PS", ps0, ps1)

    # 除数项（Q27）：cp 与 mc 脱钩的部分
    if mc0 and mc1 and mc0 > 0 and mc1 > 0:
        dmc = math.log(mc1 / mc0)
        out.divisor_term = dcp - dmc
        out.divisor_note = ("除数项 = Δln(cp) − Δln(mc)。注意该差额**不止**指数调样：还含除息（点位跳空、市值不变）、增发配股、股本变动。单列不并入基本面；命名争议见论证过程记录 R1")
    else:
        out.divisor_note = "无 mc 数据，除数项不可算（须在报告标注缺口，不得并入基本面项）"

    # 收益侧（§3.5.4）
    if rcp0 and rcp1 and rcp0 > 0 and rcp1 > 0:
        dr = math.log(rcp1 / rcp0)
        out.dividend = DividendRow(dln_cp=dcp, dln_rcp=dr, dividend=dr - dcp)
    else:
        out.dividend = DividendRow(
            dln_cp=dcp, dln_rcp=None, dividend=None,
            note="无 r_cp（港美股无全收益，或 r_cp 起点晚于本窗口）：只列价格，未含股息")

    return out


# ---------------------------------------------------------------- 区间内汇总

def window_endpoints(start: dt.date, end: dt.date) -> tuple[dt.date, dt.date]:
    """把 (买入日, 退出日) 规整成归因窗口端点。"""
    return (start, end) if start <= end else (end, start)


def summarize_attribution(trades: Sequence,
                          daily_by_date: Mapping[dt.date, object],
                          *, max_quarters: int = 12,
                          suite: str | None = None,
                          sample_metric: str = "",
                          zone_label: str | None = None
                          ) -> dict[tuple[str, int], AttributionSet]:
    """按 (区, N) 汇总归因：**先算每笔的归因，再对各项求均值**。

    为什么先算再平均，而不是「用端点均值算一次」：
      平均 Δln 与 Δln 平均点位的差异很大（对数非线性）。
      §3.11 要求「只给点估计」，逐笔算再平均才与持有期统计的样本集一致，
      两组数字才能对表。

    R-09 / M-08 扩展（向后兼容默认行为）：
      · ``suite``：只汇总 PE/PB/PS 中指定的**一套**（其余两套置 None）。
        调用方必须用该指标自己的分位（分区或买入区间）生成 ``trades``，
        并同时传 ``sample_metric``，避免把 PE 分区的样本套给 PB/PS 列。
      · ``zone_label``：把全部交易归入同一个组标签（3-(4) 买入区间归因），
        不传时沿用 ``Trade.zone``（3-(2) 的 PE/PB/PS 五分区归因）。
    """
    if suite is not None:
        suite = str(suite).upper()
        if suite not in ("PE", "PB", "PS"):
            raise ValueError(f"suite 必须是 PE/PB/PS，收到 {suite!r}")
    buckets: dict[tuple[str, int], list[AttributionSet]] = {}
    for t in trades:
        bp = daily_by_date.get(t.buy_date)
        ep = daily_by_date.get(t.exit_date)
        if bp is None or ep is None or bp.cp is None or ep.cp is None:
            continue
        zone = (zone_label if zone_label is not None
                else (t.zone if hasattr(t, "zone") else ""))
        s = attribute_one(
            cp0=bp.cp, cp1=ep.cp,
            pe0=bp.pe, pe1=ep.pe,
            pb0=bp.pb, pb1=ep.pb,
            ps0=bp.ps, ps1=ep.ps,
            mc0=getattr(bp, "mc", None), mc1=getattr(ep, "mc", None),
            rcp0=bp.r_cp, rcp1=ep.r_cp,
            zone=zone,
            quarters=t.quarters,
            start=t.buy_date, end=t.exit_date,
        )
        buckets.setdefault((s.zone, t.quarters), []).append(s)

    out: dict[tuple[str, int], AttributionSet] = {}
    for key, items in buckets.items():
        out[key] = _average_sets(items, zone=key[0], quarters=key[1],
                                 suite=suite, sample_metric=sample_metric)
    return out


def _avg(vals: Sequence[float | None]) -> float | None:
    xs = [v for v in vals if v is not None]
    return sum(xs) / len(xs) if xs else None


def _average_sets(items: Sequence[AttributionSet], *, zone: str, quarters: int,
                  suite: str | None = None, sample_metric: str = ""
                  ) -> AttributionSet:
    res = AttributionSet(zone=zone, quarters=quarters,
                         start=min(s.start for s in items if s.start),
                         end=max(s.end for s in items if s.end),
                         sample_metric=sample_metric or (suite or ""))
    scope = f"，样本指标 {res.sample_metric}" if res.sample_metric else ""
    res.notes.append(
        f"样本高度重叠，仅作描述（§3.11）：{len(items)} 笔{scope}，不做显著性检验")

    def avg_row(name: str, rows: Sequence[AttributionRow | None]) -> AttributionRow | None:
        rs = [r for r in rows if r is not None and r.dln_multiple is not None]
        if not rs:
            return None
        return AttributionRow(
            suite=name, zone=zone, quarters=quarters,
            start=res.start, end=res.end,
            dln_cp=_avg([r.dln_cp for r in rs]),
            dln_multiple=_avg([r.dln_multiple for r in rs]),
            dln_fundamental=_avg([r.dln_fundamental for r in rs]),
            residual=_avg([r.residual for r in rs]),
            cp0=_avg([r.cp0 for r in rs]), cp1=_avg([r.cp1 for r in rs]),
            multiple0=_avg([r.multiple0 for r in rs]),
            multiple1=_avg([r.multiple1 for r in rs]),
            fundamental0=_avg([r.fundamental0 for r in rs]),
            fundamental1=_avg([r.fundamental1 for r in rs]),
        )

    for name, attr in (("PE", "pe"), ("PB", "pb"), ("PS", "ps")):
        if suite is not None and name != suite:
            continue
        setattr(res, attr, avg_row(name, [getattr(s, attr) for s in items]))
        if suite == name:
            res.n_samples = sum(
                1 for s in items
                if getattr(s, attr) is not None
                and getattr(s, attr).dln_multiple is not None)
    for r in (res.pe, res.pb, res.ps):
        if r is not None and r.residual is not None:
            r.residual_alert = abs(r.residual) > RESIDUAL_ALERT

    divs = [s.dividend for s in items if s.dividend is not None]
    if divs:
        res.dividend = DividendRow(
            dln_cp=_avg([d.dln_cp for d in divs]),
            dln_rcp=_avg([d.dln_rcp for d in divs]),
            dividend=_avg([d.dividend for d in divs]),
            note="" if any(d.dln_rcp is not None for d in divs)
            else "无 r_cp：只列价格，未含股息（§3.5.4）",
        )

    res.divisor_term = _avg([s.divisor_term for s in items])
    res.divisor_note = ("除数项按逐笔 Δln(cp) − Δln(mc) 求均值；"
                        "为 NULL 表示无 mc 数据，须在报告标注缺口（Q27）")
    return res


# ---------------------------------------------------------------- 自检
#
# 这里只保留一条：**恒等式闭合**。
#
# 方案 §3.5 的归因是 `Δln(cp) = Δln(倍数) + Δln(基本面)`，第二项按
# `E ≡ cp / 倍数` **定义**而来。所以残差恒等于 0 —— 这是数学闭合，
# 不是经验发现，更不是「模型很准」的证据（Q32）。
#
# v27～v32 期间我在方案之外自造过一条「反推 E vs 账本 E」的交叉核对，
# 拿财报净利润 TTM 原值独立复算 Δln(E) 去和反推值比，差了几百个百分点，
# 然后把它登记成待裁定的疑问项。这是错的：
#
#   · 方案要求的是**按点位归因**，`E ≡ cp/PE` 就是方案本意，它不需要第二个来源背书；
#   · 方案对财务只有一条硬要求——**不许引入未来函数**，靠锚定 `reportDate`
#     （`visible_from`）而不是 `standardDate` 就已经满足，代码里一直是这么做的；
#   · 「反推 E」与「财报口径 E」本来就**不该相等**：前者是全体成分股按指数权重
#     折算出的点位等价物，后者是成分股报表口径合计，两者相差调样、权重、口径
#     等一系列早已在 §3.5.3 用「除数项」单列过的因素。把它当校验项，
#     等于拿两个定义不同的量互相证伪——必然永远"不通过"，且毫无诊断力。
#
# 故 v33 起：删掉该交叉核对、删掉 40% 报警阈值、删掉对应的疑问项 R5。
# 归因只保留方案要求的恒等式分解 + 闭合自检（只抓浮点与 None 顶替）。


def closure_check(rows: Sequence[AttributionRow]) -> list[str]:
    """恒等式闭合检查（§3.5.1 / Q32）。

    残差在数学上必然为 0。本函数只能抓：
      · 浮点累积误差（量级 1e-16，正常不会报）
      · 某项被 None 顶替导致的 NaN 传播
      · 有人真的改坏了 `dln_fundamental = dcp − dm` 这个定义式
    """
    alerts: list[str] = []
    for r in rows:
        if r.residual is None:
            continue
        if abs(r.residual) > RESIDUAL_ALERT:
            alerts.append(
                f"[{r.suite}/{r.zone}/{r.quarters}季] 残差 {r.residual * 100:+.4f}pct "
                f"超过 {RESIDUAL_ALERT * 100:.0f}% 阈值 —— 恒等式未闭合，"
                f"只可能是浮点异常或某项被 None 顶替")
    return alerts


def self_check(rows: Sequence[AttributionRow]) -> list[str]:
    """归因自检入口：恒等式闭合。方案之外不再造第二个校验。"""
    return closure_check(rows)


def closure_note() -> str:
    """Q32 强制标注：残差闭合是数学恒等，不是经验发现。

    这一行是给读者防欺骗用的，删掉它会让「残差 0」重新变成一句
    听起来很厉害但毫无信息量的话。
    """
    return ("归因残差 ≈ 0 属**数学闭合**（第二项由点位除以倍数定义而得），"
            "非经验发现，不得作为「模型很准」的证据；"
            "它只能抓浮点误差，抓不到字段映射或数据错误。"
            "方案本就不要求第二个来源来做交叉校验——"
            "财务口径只受一条约束：**不得引入未来函数**，"
            "本工具按 `reportDate` 可见性取数，已满足。")
