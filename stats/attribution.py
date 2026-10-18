#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑤ 统计层 · 点位涨跌归因（三套恒等式）+ 除数项 + 残差自检

口径来源：架构论证方案.md §3.5 §3.5.1–3.5.5、§3.6、§3.11、Q7 Q8 Q9 Q26 Q27 Q28 Q32 Q34 Q35

一句话：把点位的涨跌拆成「估值变了多少」和「基本面变了多少」，
       再把投资者实际到手多少摆出来，看差在哪。

三套恒等式，**并行，不合成**（Q8 / Q35）：

    ① PE 套  Δln(cp) = Δln(PE_ttm) + Δln(E)      E ≡ cp / PE_ttm   → 归母净利润 TTM
    ② PB 套  Δln(cp) = Δln(PB)     + Δln(B)      B ≡ cp / PB       → 归母净资产（时点）
    ③ PS 套  Δln(cp) = Δln(PS_ttm) + Δln(S)      S ≡ cp / PS_ttm   → 营业总收入 TTM

三条红线：

  · **左端必须是 `cp`（指数点位），不是 `mc`（总市值）**（§3.5.1 / Q26）。
    用 `mc` 会把指数换股纳新算成「基本面增长」，答的是另一个问题。
  · **残差必然 ≈ 0，这是数学闭合不是经验发现**（Q32），报告须照此标注。
    但 `|ε| > 2%` 仍要报警——闭合是定义保证的，不闭合就说明数据或口径坏了。
  · **除数项必须单列**（Q27），不得并进「基本面」。十年实测 ≈ −58%。

关于「除数项」怎么算：
  §3.5.3 说「指数换股、增发、除权会改除数，让 `cp` 和 `mc` 脱钩，两者差额就是除数项」。
  形式化：`Δln(cp) = Δln(mc) + Δln(除数项)`
  而 `mc = PE × E`（E 是从 cp 定义出来的隐含基本面），故
  `Δln(除数项) = Δln(cp) − Δln(mc)`，且 `Δln(E_账面) − Δln(E_隐含)` 同样给出该项。
  本模块用第一种（cp 与 mc 直接比），因为它不依赖财务数据，可独立复核。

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
    即隐含基本面 E ≡ cp / 倍数。这样残差**数学上必然为 0**（Q32）；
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
        row.dln_fundamental = dcp - dm              # 隐含基本面，定义式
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


# ---------------------------------------------------------------- 用财务数据做「真值对照」

@dataclass
class FundamentalCrossCheck:
    """用真实财务记录复算基本面项，与隐含基本面项对照。

    为什么要做这一步：隐含 E ≡ cp/PE 是**定义出来的**，残差永远为 0（Q32），
    所以它无法自证。拿 `npatshaoehopc.ttm` 独立算一遍 Δln(E_账面)，
    与 Δln(E_隐含) 比，就能看出：
      · 账本增长与隐含增长差多少 → 差额即除数项（§3.5.3）
    这也是 §3.5.3「成分股净利润十年 +116%，估值 +10%，点位只 +33%」那条结论的来源。
    """

    suite: str
    implied: float | None = None
    book: float | None = None
    gap: float | None = None
    period0: dt.date | None = None
    period1: dt.date | None = None
    note: str = ""
    #: 账本不可算的**原因码**（E37）。只写一句「不可算」会把
    #: 「上游数据缺」和「我们取数取错了」混为一谈，读者无从判断。
    #:   ok       账本算出
    #:   no_start 窗口起点早于财务最早可见日 → 窗口没夹好，属流程问题
    #:   upstream 起点已可见、但该期该字段本身就是空 → 上游数据缺
    #:   nonpos   两端有一端 ≤ 0（负利润/负净资产），取不了对数
    reason: str = ""


#: 原因码 → 报告里给人看的一句话（报告层直接引用，避免两处措辞不一致）
REASON_TEXT = {
    "no_start": "窗口起点早于财务最早可见日（三档 20 季暖机限制）",
    "upstream": "上游该期该字段本身为空（理杏仁早期 TTM 有空洞，E37）",
    "nonpos": "端点本期数值 ≤ 0，取不了对数（Q29）",
}

#: 允许探到的历史深度（自然日）。真实数据里「账本不可算」的根因是
#: 窗口起点 2005-09 恰好落在 2005Q2 那一期上，而该期在缓存里
#: **np.ttm / toi.ttm 双缺**（`tetshaoehopc.t` 却正常），只能往前退到
#: 2004-12-31 那期（三字段齐）。但起点若退得太多，窗口就跑到指数发布前了，
#: 所以设一个上限：超过它宁可标「不可算」，也不拿 20 年前的窗口硬凑。
FALLBACK_MAX_DAYS = 730


def book_growth_detail(
    records: Sequence[FinPoint], field_name: str, d0: dt.date, d1: dt.date,
    *, max_back_days: int = FALLBACK_MAX_DAYS,
) -> tuple[float | None, dt.date | None, dt.date | None, str]:
    """同 `book_growth`，但额外返回原因码，并在起点取不到值时**有限回退**。

    为什么需要回退：`visible_as_of(d0)` 取的是「d0 当日可见的最新一期」，
    这一期是**整期**的（三字段同进同出），本期 `np.ttm` 空不代表上期也空。
    真实数据实测：d0=2005-09-16 → 该期 2005Q2（np/rev 双缺）；
    往前一期 2004-12-31 三字段齐。此时正确的做法是退到「最近一期三字段齐」，
    而不是把整个窗口判成不可算 —— 但**必须记下回退了多少天**，让读者知道
    这条账本对照的起点与隐含项起点不重合。

    返回四元组末位：ok / no_start / upstream / nonpos（定义见 REASON_TEXT）。
    """
    f0 = visible_as_of(records, d0)
    f1 = visible_as_of(records, d1)
    if f0 is None or f1 is None:
        return None, None, None, "no_start"

    def good(rec: FinPoint) -> bool:
        v = rec.value(field_name)
        return v is not None and v > 0

    if not good(f0):
        # 只往前找「更早可见、且该字段有值」的期，绝不往后（往后必是前视）
        cands = [r for r in records
                 if r.visible_from <= d0 and good(r)
                 and (d0 - r.visible_from).days <= max_back_days]
        if not cands:
            # 区分「上游本来就空」与「退得不够远/太远」
            why = "upstream" if f0.value(field_name) is None else "nonpos"
            return None, f0.period, None, why
        cands.sort(key=lambda r: (r.visible_from, r.period))
        f0 = cands[-1]

    v0, v1 = f0.value(field_name), f1.value(field_name)
    if v0 is None or v1 is None:
        return None, f0.period, f1.period, "upstream"
    if v0 <= 0 or v1 <= 0:
        # 负基数不进对数（Q29：负值净利润照算环比，但取不了对数）
        return None, f0.period, f1.period, "nonpos"
    return math.log(v1 / v0), f0.period, f1.period, "ok"


def book_growth(records: Sequence[FinPoint], field_name: str,
                d0: dt.date, d1: dt.date) -> tuple[float | None, dt.date | None, dt.date | None]:
    """按 `reportDate` 可见性取两端财务值，算 Δln。**唯一合规取法**（Q13）。

    绝不能用 `period` 判断可见性——年报次年 4 月底才披露，用报告期会提前 4 个月。
    """
    ln, p0, p1, _reason = book_growth_detail(records, field_name, d0, d1)
    return ln, p0, p1


def cross_check_with_fundamentals(
    attr: AttributionSet,
    records: Sequence[FinPoint],
    *,
    d0: dt.date, d1: dt.date,
) -> list[FundamentalCrossCheck]:
    """把三套归因的隐含基本面项与账本口径并排。

    字段映射（Q9 / Q34，全篇唯一）：
      PE → np_ttm（归母净利润 TTM）
      PB → equity（归母净资产，时点）
      PS → revenue_ttm（营业总收入 TTM）
    """
    out: list[FundamentalCrossCheck] = []
    pairs = (("PE", attr.pe, "np_ttm"),
             ("PB", attr.pb, "equity"),
             ("PS", attr.ps, "revenue_ttm"))
    for name, row, fld in pairs:
        if row is None or row.dln_fundamental is None:
            continue
        book, p0, p1, reason = book_growth_detail(records, fld, d0, d1)
        cc = FundamentalCrossCheck(suite=name, implied=row.dln_fundamental,
                                   book=book, period0=p0, period1=p1,
                                   reason=reason)
        if book is None:
            cc.note = f"{name} 账本口径不可算：{REASON_TEXT.get(reason, reason)}"
        else:
            cc.gap = cc.implied - book
            cc.note = (f"{name} 隐含 − 账本 = {cc.gap * 100:+.2f}pct；"
                       "差额为除数/调样效应的另一种算法（§3.5.3）")
        out.append(cc)
    return out


def earliest_visible(records: Sequence[FinPoint]) -> dt.date | None:
    """财务最早可见日 = 最早一条 `visible_from`。窗口起点必须夹到它之后（E37）。"""
    if not records:
        return None
    return min(r.visible_from for r in records)


# ---------------------------------------------------------------- 区间内汇总

def window_endpoints(start: dt.date, end: dt.date) -> tuple[dt.date, dt.date]:
    """把 (买入日, 退出日) 规整成归因窗口端点。"""
    return (start, end) if start <= end else (end, start)


def summarize_attribution(trades: Sequence,
                          daily_by_date: Mapping[dt.date, object],
                          *, max_quarters: int = 12) -> dict[tuple[str, int], AttributionSet]:
    """按 (区, N) 汇总归因：**先算每笔的归因，再对各项求均值**。

    为什么先算再平均，而不是「用端点均值算一次」：
      平均 Δln 与 Δln 平均点位的差异很大（对数非线性）。
      §3.11 要求「只给点估计」，逐笔算再平均才与持有期统计的样本集一致，
      两组数字才能对表。
    """
    buckets: dict[tuple[str, int], list[AttributionSet]] = {}
    for t in trades:
        bp = daily_by_date.get(t.buy_date)
        ep = daily_by_date.get(t.exit_date)
        if bp is None or ep is None or bp.cp is None or ep.cp is None:
            continue
        s = attribute_one(
            cp0=bp.cp, cp1=ep.cp,
            pe0=bp.pe, pe1=ep.pe,
            pb0=bp.pb, pb1=ep.pb,
            ps0=bp.ps, ps1=ep.ps,
            mc0=getattr(bp, "mc", None), mc1=getattr(ep, "mc", None),
            rcp0=bp.r_cp, rcp1=ep.r_cp,
            zone=t.zone if hasattr(t, "zone") else "",
            quarters=t.quarters,
            start=t.buy_date, end=t.exit_date,
        )
        buckets.setdefault((s.zone, t.quarters), []).append(s)

    out: dict[tuple[str, int], AttributionSet] = {}
    for key, items in buckets.items():
        out[key] = _average_sets(items, zone=key[0], quarters=key[1])
    return out


def _avg(vals: Sequence[float | None]) -> float | None:
    xs = [v for v in vals if v is not None]
    return sum(xs) / len(xs) if xs else None


def _average_sets(items: Sequence[AttributionSet], *, zone: str, quarters: int
                  ) -> AttributionSet:
    res = AttributionSet(zone=zone, quarters=quarters,
                         start=min(s.start for s in items if s.start),
                         end=max(s.end for s in items if s.end))
    res.notes.append(f"样本高度重叠，仅作描述（§3.11）：{len(items)} 笔，不做显著性检验")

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

    res.pe = avg_row("PE", [s.pe for s in items])
    res.pb = avg_row("PB", [s.pb for s in items])
    res.ps = avg_row("PS", [s.ps for s in items])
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
# ⚠️ 这里有一个**很容易自我欺骗**的地方，v27 犯了：
#
#   把 `residual = dcp − dm − (dcp − dm)` 拿去自检，结果永远恒等于 0。
#   统计审计实测：把 PB 故意换成 +400% 的错误值，残差仍精确为 0，
#   `|ε| > 2%` 的报警**永远不可能触发**。更糟的是 `_average_sets` 取均值后，
#   单笔 5% 的残差被稀释成 1%，连边界都碰不到。
#
#   之所以如此：第二项是**用第一项定义出来的**（隐含基本面 E ≡ cp/倍数），
#   闭合是恒等式，不是校验。它只能抓浮点误差，抓不到任何真错。
#
# 因此自检拆成两条，各管各的：
#
#   ① `closure_check()`  —— 恒等式闭合。**只抓浮点与 None 顶替**，并如实说明
#      它抓不到口径错误。不允许把"残差=0"说成"模型很准"。
#   ② `consistency_check()` —— **有诊断力的那条**。拿账本财务（np/equity/revenue）
#      独立复算 Δln(基本面)，与隐含 Δln(基本面) 比。两者之差 = 除数项 + 口径偏差，
#      量级本该与除数项同阶（十年 −58% 那个量级）。差得离谱就说明字段映射错了、
#      可见性取错了、或财务数据本身有问题。
#
# ②才有校验价值，因为它用的输入与恒等式无关。方案 §3.5.3 那条
# 「成分股净利润十年 +116%、估值 +10%、点位只 +33%」正是靠这条对照得出的。


def closure_check(rows: Sequence[AttributionRow]) -> list[str]:
    """恒等式闭合检查（§3.5.1 / Q32）。

    残差在数学上必然为 0。本函数只能抓：
      · 浮点累积误差（量级 1e-16，正常不会报）
      · 某项被 None 顶替导致的 NaN 传播
      · 有人真的改坏了 `dln_fundamental = dcp − dm` 这个定义式

    **抓不到**：字段映射错、可见性取错、财务数据本身错。
    那些由 `consistency_check()` 负责。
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


#: ②的报警阈值：隐含与账本的差距超过此值即认为口径可疑。
#: 为什么放到 40%：除数项本身就是几十个百分点量级（十年 −58%），
#: 差距在这一量级属正常；超过它就不是除数项能解释的了。
CONSISTENCY_ALERT = 0.40


def consistency_check(checks: Sequence["FundamentalCrossCheck"]
                      ) -> list[str]:
    """**有诊断力的自检**：账本口径 vs 隐含口径。

    两者之差 = 除数项 + 口径偏差。判据：
      · `gap` 为 None  → 账本不可算（财务缺失或负基数），提示而非报警
      · `|gap| > 40%` → 报警，说明字段映射/可见性/数据有问题
    """
    alerts: list[str] = []
    for c in checks:
        if c.gap is None:
            if c.book is None:
                why = REASON_TEXT.get(getattr(c, "reason", ""), "")
                alerts.append(
                    f"[{c.suite}] 账本口径不可算：{why} —— "
                    f"该格归因仅报隐含值，须标注")
            continue
        if abs(c.gap) > CONSISTENCY_ALERT:
            alerts.append(
                f"[{c.suite}] 隐含 {c.implied * 100:+.2f}pct 与账本 {c.book * 100:+.2f}pct "
                f"相差 {c.gap * 100:+.2f}pct，超过 {CONSISTENCY_ALERT * 100:.0f}pct —— "
                f"字段映射 / 可见性 / 财务数据可疑")
    return alerts


def self_check(rows: Sequence[AttributionRow],
               checks: Sequence["FundamentalCrossCheck"] | None = None) -> list[str]:
    """兼容旧调用：闭合检查 + （若给了账本对照）一致性检查。

    新代码请直接调用 `closure_check()` 与 `consistency_check()`，
    名字上就能看出两者在查什么。
    """
    alerts = closure_check(rows)
    if checks:
        alerts.extend(consistency_check(checks))
    return alerts


def closure_note() -> str:
    """Q32 强制标注：残差闭合是数学恒等，不是经验发现。

    同时把 v27 的教训写进报告——**这一行是给读者防欺骗用的**，
    删掉它会让「残差 0」重新变成一句听起来很厉害但毫无信息量的话。
    """
    return ("归因残差 ≈ 0 属**数学闭合**（第二项由点位除以倍数定义而得），"
            "非经验发现，不得作为「模型很准」的证据；"
            "它只能抓浮点误差，抓不到字段映射或数据错误——"
            "真正的校验是「隐含基本面 vs 账本基本面」对照列。")
