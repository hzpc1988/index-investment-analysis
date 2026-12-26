#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑤ 统计层 · 财务分位（季频）+ 季度环比

口径来源：指数投资分析Skill方案.md §3.6 §3.7 §3.8、Q10 Q11 Q12 Q13 Q29、§3.14 功能 3-（6）

三个指标（§3.6，财务分位/环比与归因共用）；字段按 area 由
``financial_fields`` 唯一映射（A/港/美口径不同，不得写死一个旧字段）：

| 指标 | cn（A股） | hk（港股） | us（美股，未验证，沿用既有规则） | 性质 |
|---|---|---|---|---|
| 净利润 TTM | `q.ps.npatoshopc.ttm`（归母普通股净利润TTM） | 同 cn | `q.ps.npatshaoehopc.ttm` | 流量，TTM |
| 权益（时点） | `q.bs.tetoshopc.t`（归母普通股权益合计） | `q.bs.tetshaoehopc.t`（归母股东及其他权益持有者权益合计，宽口径，实测暂选，原因待核） | `q.bs.tetshaoehopc.t`，缺则受控回退 `q.bs.toe.t` | **时点值，没有 TTM 这回事**（Q11） |
| 营业总收入 TTM | `q.ps.toi.ttm` | 同 cn | 同 cn | 流量，TTM |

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
from financial_fields import METRIC_LABELS
from stats.percentile import avg_rank, mean, median

#: §3.8：暖机 20 季，第 21 季起出分位
WARMUP_QUARTERS = 20

#: 三个指标的定义（字段名 → 展示名）。Q34：全篇唯一财务取数
FIN_FIELDS: tuple[tuple[str, str], ...] = (
    ("np_ttm", METRIC_LABELS["PE"]),
    ("equity", METRIC_LABELS["PB"]),
    ("revenue_ttm", METRIC_LABELS["PS"]),
)


def _quarter_index(d: dt.date) -> int:
    """自然季度序号（按真实日历，不按记录列表下标）。"""
    return d.year * 4 + (d.month - 1) // 3


def _quarter_end(quarter_index: int) -> dt.date:
    """自然季度序号 → 该季度季末日期。"""
    year, q0 = divmod(quarter_index, 4)
    month = q0 * 3 + 3
    return dt.date(year, month, 31 if month in (3, 12) else 30)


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
    #: 季频分位（0~1），第 21 个自然季度（下标 20）起才有
    percentile: dict[str, float | None] = field(default_factory=dict)
    #: 该字段**真实**出第一个分位时的自然季度偏移（相对首个季度，0 基）。
    #: 正常等于 WARMUP_QUARTERS（=20，即「第 21 季」）；只有到第 21 季仍不足
    #: 两个有效观测时才会更晚，报告按字段如实披露这个真实季位。
    first_pct_index: dict[str, int] = field(default_factory=dict)
    #: True = 仅为对齐自然季度骨架补的占位季，**不是**实际有披露的报告期。
    #: 占位季 values 全 None、不参与 N/A 文字统计（数值分位/QoQ 本就不受影响）。
    placeholder: bool = False
    #: v403：上一实际报告期、两期之间缺失的自然季度、间隔季度数、比较状态/统一标记。
    prev_period: dt.date | None = None
    gap_quarters: list[dt.date] = field(default_factory=list)
    span_quarters: int = 1
    qoq_status: str = ""
    qoq_marker: str = ""


def quarterly_series(records: Sequence[FinPoint], *,
                     verified_missing: set[dt.date] | None = None,
                     gap_results: dict | None = None,
                     anomaly_periods: set[dt.date] | None = None) -> list[QuarterPoint]:
    """把财务记录整理成按自然季度铺齐的季度序列。

    **去重规则**：同一报告期可能因披露更正出现多条（不同 `reportDate`）。
    取**最晚披露的那条**？不。取**最早披露的那条**——那才是当时市场上真正
    看得到的数字；用更正后的数字会引入"事后诸葛"。

    **自然季度骨架**：从首个实际报告期到末个实际报告期之间，每个自然季度
    都必须在返回序列中占一个 `QuarterPoint`。整季记录缺失（如半年一期、
    历史 as-of 过滤后某条记录被剔除）时补一个 `values` 全为 `None` 的占位；
    `period` 用该季度季末日期。这样 `quarterly_percentiles` 的暖机下标和
    QoQ 的相邻判断都基于真实日历季度，而不是“还剩几条记录”。
    """
    by_period: dict[dt.date, FinPoint] = {}
    for r in records:
        cur = by_period.get(r.period)
        if cur is None or r.visible_from < cur.visible_from:
            by_period[r.period] = r
    if not by_period:
        return []

    # 同一自然季度若因异常输入出现多个报告期日期，仍只站一个季度位置；
    # 取最早披露的那条（与同一报告期多条披露的处理原则一致）。
    by_quarter: dict[int, FinPoint] = {}
    for p in sorted(by_period):
        r = by_period[p]
        q = _quarter_index(p)
        cur = by_quarter.get(q)
        if cur is None or r.visible_from < cur.visible_from:
            by_quarter[q] = r

    out: list[QuarterPoint] = []
    first_q, last_q = min(by_quarter), max(by_quarter)
    for q in range(first_q, last_q + 1):
        r = by_quarter.get(q)
        if r is None:
            # 占位季度：没有任何可见披露记录，所有字段 None（绝不伪造数值）。
            period = _quarter_end(q)
            qp = QuarterPoint(period=period, visible_from=period,
                              placeholder=True)
            for fld, _ in FIN_FIELDS:
                qp.values[fld] = None
        else:
            qp = QuarterPoint(period=r.period, visible_from=r.visible_from)
            for fld, _ in FIN_FIELDS:
                qp.values[fld] = r.value(fld)
        out.append(qp)

    # 环比（v403）：相邻实际报告期正常算；缺季度只在已核实“理杏仁季度数据未披露”
    # 且间隔≤4个季度时，按上一实际报告期比较并显示统一标记；未核实一律 N/A，绝不冒充。
    from fs_gaps import GAP_MARKER
    verified_missing = set(verified_missing or ())
    gap_results = gap_results or {}
    anomaly_periods = set(anomaly_periods or ())
    # G 类异常值不得继续驱动最新值、分位分布/暖机：整期数值退出统计，保留日期作审计。
    for qp in out:
        if not qp.placeholder and qp.period in anomaly_periods:
            for fld, _ in FIN_FIELDS:
                qp.values[fld] = None
    previous_actual = None
    for cur in out:
        if cur.placeholder:
            continue
        if previous_actual is None:
            previous_actual = cur
            continue
        prev = previous_actual
        dq = _quarter_index(cur.period) - _quarter_index(prev.period)
        missing = [_quarter_end(q) for q in range(_quarter_index(prev.period) + 1,
                                                  _quarter_index(cur.period))]
        cur.prev_period = prev.period
        cur.gap_quarters = missing
        cur.span_quarters = dq
        states = [str((gap_results.get(m.isoformat()) or {}).get("state") or "")
                  for m in missing]
        if cur.period in anomaly_periods:
            cur.qoq_status = "data_quality_anomaly"
            allowed = False
        elif dq == 1:
            cur.qoq_status = "normal_qoq"
            allowed = True
        elif dq > 4:
            cur.qoq_status = "span_over_12m"
            allowed = False
        elif any(s == "H" for s in states):
            cur.qoq_status = "core_report_unavailable"
            allowed = False
        elif any(s == "C" for s in states):
            cur.qoq_status = "record_field_missing"
            allowed = False
        elif missing and all(p in verified_missing for p in missing):
            cur.qoq_status = "verified_missing_quarter"
            cur.qoq_marker = GAP_MARKER
            allowed = True
        else:
            cur.qoq_status = "missing_quarter_unverified"
            allowed = False
        for fld, _ in FIN_FIELDS:
            if not allowed:
                cur.qoq[fld] = None
                cur.base_sign[fld] = 0
                continue
            a, b = prev.values.get(fld), cur.values.get(fld)
            g, sign = qoq_change(a, b)
            cur.qoq[fld] = g
            cur.base_sign[fld] = sign
        previous_actual = cur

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
    财务分位仍按自然升序，不沿用 §1.1 PC估值排序（非负在前、负值在后、同号升序）。
    · **扩张窗口 + 20 季暖机（按季度下标，不按非空观测数）**：第 21 个自然季
      （下标 20）起出第一个分位；缺失季度仍占下标，绝不能被删掉后把后续季度
      前移。截至当期的全部有效观测都进入窗口，含并列的平均秩与 `percentile_inc`
      的 `(avg_rank−1)/(n−1)` 完全同式（n = 截至当期有效观测数）。
    · 窗口是**从起点到当期的全部季度**，不是滚动 100 季
      （§3.8 只说「第 20 季度暖机，第 21 季起出分位」，没设滚动窗口）
    · 只用 `points[k]` 及之前的观测，绝不分入未来季度；也不再用修改全局
      `percentile.WINDOW` 的方式实现暖机（那既脆弱又把暖机错当观测计数）。
    """
    pts = list(points)
    if not pts:
        return
    base_q = _quarter_index(pts[0].period)
    for fld, _ in FIN_FIELDS:
        seen: list[float] = []
        first_qpos: int | None = None
        for qp in pts:
            # 重算前先清掉旧值，保证重复调用也得到同一结果。
            qp.percentile[fld] = None
            qp.first_pct_index.pop(fld, None)
            v = qp.values.get(fld)
            if v is None:
                continue
            seen.append(float(v))
            # 暖机按真实日历季度偏移 qpos 判断，而不是记录下标：前 20 个自然季度
            # （qpos=0..19）一律 None；到第 21 个自然季（qpos=20）只要有至少两个
            # 有效观测即出分位。即使调用方未先铺骨架，半年一期/缺整季也不会推迟。
            qpos = _quarter_index(qp.period) - base_q
            if qpos < WARMUP_QUARTERS or len(seen) < 2:
                continue
            # 与 percentile_inc 相同的自然升序平均秩公式；avg_rank 只读取
            # seen[0..n-1]（截至当期），因此不会提前使用未来季度。
            pct = (avg_rank(seen, len(seen) - 1) - 1.0) / (len(seen) - 1.0)
            qp.percentile[fld] = pct
            if first_qpos is None:
                first_qpos = qpos
                qp.first_pct_index[fld] = qpos


def build(records: Sequence[FinPoint], *,
          verified_missing: set[dt.date] | None = None,
          gap_results: dict | None = None,
          anomaly_periods: set[dt.date] | None = None) -> list[QuarterPoint]:
    """一步到位：季度序列 + 环比 + 分位。"""
    pts = quarterly_series(records, verified_missing=verified_missing,
                           gap_results=gap_results, anomaly_periods=anomaly_periods)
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
    #: v403：最新一期的比较状态/跨报告期标记/上一实际报告期/缺失季度/间隔
    latest_qoq_status: str = ""
    latest_qoq_marker: str = ""
    latest_prev_period: dt.date | None = None
    latest_gap_quarters: list[dt.date] = field(default_factory=list)
    latest_span_quarters: int | None = None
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
            "环比标记": self.latest_qoq_marker,
            "上一实际报告期": self.latest_prev_period.isoformat() if self.latest_prev_period else "",
            "间隔季度": self.latest_span_quarters,
            "缺失季度": ",".join(d.isoformat() for d in self.latest_gap_quarters),
            "可用": "是" if self.enough_for_percentile else "财务数据不足",
            "说明": self.note,
        }


def summarize(points: Sequence[QuarterPoint]) -> list[FinSummary]:
    """三个指标各出一份摘要。**分位不可用就明说，不用短样本硬算**（§3.14.3）。"""
    # 一次性物化：本函数会对同一批点做多轮遍历（取值、首分位季位、分位计数、
    # last_idx），若调用方传入生成器/一次性迭代器，直接多次遍历会在第二轮变空，
    # 触发 `max()` 空序列 ValueError 并丢分位统计。物化后空输入也安全。
    pts = list(points)
    out: list[FinSummary] = []
    for fld, label in FIN_FIELDS:
        # 有效观测下标只算一次；字段全 None（或 points 为空）时走明确说明，
        # 后面任何 max/下标访问都不会面对空序列。
        valid_idx = [k for k, p in enumerate(pts)
                     if p.values.get(fld) is not None]
        s = FinSummary(field=fld, label=label)
        if not valid_idx:
            s.note = (f"该字段全程无有效观测（可能超出接口可回溯范围），"
                      f"不足 {WARMUP_QUARTERS + 1} 季暖机门槛，"
                      f"**无法给出最新财务分位**（§3.8）——不得用短样本硬算")
            anom = [p for p in pts if not p.placeholder and p.qoq_status == "data_quality_anomaly"]
            if anom:
                s.note += (f"；实际最新报告期 {max(p.period for p in anom)} 数据异常待核/口径断点，"
                           "异常期数值已退出统计")
            out.append(s)
            continue
        vals = [pts[k] for k in valid_idx]

        s.quarters = len(vals)
        s.first_period = vals[0].period
        s.last_period = vals[-1].period
        last = vals[-1]
        s.latest = last.values.get(fld)
        s.latest_pct = last.percentile.get(fld)
        s.latest_qoq = last.qoq.get(fld)
        s.latest_base_sign = last.base_sign.get(fld, 0)
        s.latest_qoq_status = last.qoq_status
        s.latest_qoq_marker = last.qoq_marker if s.latest_qoq is not None else ""
        s.latest_prev_period = last.prev_period
        s.latest_gap_quarters = list(last.gap_quarters)
        s.latest_span_quarters = last.span_quarters
        s.enough_for_percentile = s.latest_pct is not None

        # 记录该字段**真实**的首个分位季位（1 基，便于直接写进报告）。
        # 按季度下标暖机后通常就是第 21 季；只有到第 21 季仍不足两个有效观测时
        # 才会更晚，必须如实披露这个实际季位。
        fi = [p.first_pct_index.get(fld) for p in pts
              if p.first_pct_index.get(fld) is not None]
        s.first_pct_quarter = (fi[0] + 1) if fi else None
        #: 实际出过分位的**期数**（直接数，不用"首季位−1"推——两者不等，
        #: 中间可能还有别的空缺，财务复核实测这条推算会得出偏小的假数）
        s.n_percentile = sum(1 for p in pts
                             if p.percentile.get(fld) is not None)

        if not s.enough_for_percentile:
            # 暖机看季度下标、分位还要求至少 2 个有效观测；两种「不够」分开说。
            # valid_idx 非空，取最后一个有效观测的季度下标；没有空序列风险。
            last_idx = valid_idx[-1]
            base_q = _quarter_index(pts[0].period)
            last_qpos = _quarter_index(pts[last_idx].period) - base_q
            if last_qpos < WARMUP_QUARTERS:
                has_note = (f"共 {s.quarters} 期有值，最新只到第 {last_qpos + 1} 季，"
                            f"不足 {WARMUP_QUARTERS + 1} 季暖机门槛")
            else:
                has_note = (f"共 {s.quarters} 期有值，虽已进入第 {last_qpos + 1} 季，"
                            f"但截至当期有效观测不足 2 期，无法计算分位")
            s.note = f"{has_note}，**无法给出最新财务分位**（§3.8）——不得用短样本硬算"
        elif s.first_pct_quarter is not None and s.first_pct_quarter > WARMUP_QUARTERS + 1:
            # 真实季位晚于方案值 → 明确写出推迟量（原因：进入第 21 季时有效观测不足 2 期）
            delay = s.first_pct_quarter - (WARMUP_QUARTERS + 1)
            base = ("上期为负：环比为**变化倍数**非收益率，不与正基数样本混合求均值（Q29）"
                    if s.latest_base_sign < 0 else
                    ("上期为 0 或缺失：环比 N/A" if s.latest_base_sign == 0 else ""))
            s.note = (f"实际自第 {s.first_pct_quarter} 季起出分位"
                      f"（较方案第 {WARMUP_QUARTERS + 1} 季晚 {delay} 季，"
                      f"因进入第 {WARMUP_QUARTERS + 1} 季时有效观测不足 2 期）"
                      + (f"；{base}" if base else ""))
        elif s.latest_base_sign < 0:
            s.note = "上期为负：环比为**变化倍数**非收益率，不与正基数样本混合求均值（Q29）"
        elif s.latest_base_sign == 0:
            s.note = "上期为 0 或缺失：环比 N/A"
        if s.latest_qoq_marker:
            s.note = ((s.note + "；") if s.note else "") + (
                f"{s.latest_qoq_marker}（最新 {s.last_period} 对上一实际报告期 "
                f"{s.latest_prev_period}；间隔 {s.latest_span_quarters} 个季度；"
                f"缺失季度：{'、'.join(d.isoformat() for d in s.latest_gap_quarters)}）")
        elif s.latest_qoq_status == "missing_quarter_unverified":
            s.note = ((s.note + "；") if s.note else "") + (
                f"缺季度待理杏仁定向核查/核实，跨期值不计算（{s.last_period} 对 "
                f"{s.latest_prev_period}）")
        elif s.latest_qoq_status == "span_over_12m":
            s.note = ((s.note + "；") if s.note else "") + "跨报告期超过12个月，不可比，不计算"
        elif s.latest_qoq_status == "data_quality_anomaly":
            s.note = ((s.note + "；") if s.note else "") + (
                "数据异常待核/口径断点：相邻实际期营收TTM、净资产、净利润TTM同时大幅下滑，疑似样本/口径/单位断点，不计算环比、不据此定业绩下降")
        elif s.latest_qoq_status == "core_report_unavailable":
            s.note = ((s.note + "；") if s.note else "") + (
                "核心定期报告期不可得（半年报/年报期缺失，理杏仁数据源层），不跨期替代")
        elif s.latest_qoq_status == "record_field_missing":
            s.note = ((s.note + "；") if s.note else "") + (
                "理杏仁有记录但所需财务字段缺失/不可用（非未披露），不计算跨期")
        anom = [p for p in pts if not p.placeholder and p.qoq_status == "data_quality_anomaly"]
        if anom:
            s.note = ((s.note + "；") if s.note else "") + (
                f"实际最新报告期 {max(p.period for p in anom)} 数据异常待核/口径断点；"
                f"异常期数值已退出统计，本摘要仅截至最后有效报告期 {s.last_period}")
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

#: P18 表2/表4 的环比六段（单位 %；前五段左闭右开，8% 归入 [4%,8%]，
#: 最后一段严格 >8%，覆盖全部实数且不重不漏）
QOQ_BINS: tuple[tuple[str, float | None, float | None], ...] = (
    ("<0% 下降", None, 0.0),
    ("[0,1%)", 0.0, 1.0),
    ("[1%,2%)", 1.0, 2.0),
    ("[2%,4%)", 2.0, 4.0),
    ("[4%,8%]", 4.0, 8.0),
    (">8% 高速", 8.0, None),
)


def _in_bin(x: float, lo: float | None, hi: float | None) -> bool:
    """左闭右开；lo=None 表示无下界，hi=None 表示无上界。"""
    if lo is not None and x < lo:
        return False
    if hi is not None and x >= hi:
        return False
    return True


def _stable_qoq_for_bin(value: float) -> float:
    """QoQ 分档前的稳定舍入：消除 1→1.08 这类二进制浮点尾差。

    `(1.08-1)/1*100 = 8.000000000000007`，显示为 +8.0% 却会被 >8 判走；
    统一按 9 位小数舍入后再分档（等价于 1e-9 个百分点的容差），真实 >8
    如 8.0001 不受影响。只用于分档/上涨判定，不改写均值/中位原值。
    """
    return round(float(value), 9)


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

    说明里的 N/A 计数只统计**实际有报告的季度**；为铺齐自然季度骨架补的
    占位季（`QuarterPoint.placeholder=True`）不冒充报告期，避免把“45 个
    骨架位”写成“45 期上期为 0/缺失”。N/A 原因分别列为：本期缺失、上期缺失、
    上期为 0、首期无上期；无法归类的旧手工点单列“环比不可算”。
    最后一段严格为 >8%：恰好 8% 归入 `[4%,8%]`，与标签/方案边界一致。

    ⚠️ 负基数样本（上期 < 0）的环比是「变化倍数」不是收益率（Q29），
    放进增速分箱会误导——所以本函数**排除负基数样本**，并把排除数写进 note。
    """
    pts = list(points)
    xs: list[float] = []
    excluded_neg = 0
    na_current = 0
    na_prev_missing = 0
    na_prev_zero = 0
    na_first = 0
    na_other = 0
    for idx, p in enumerate(pts):
        g = p.qoq.get(fld)
        sg = p.base_sign.get(fld, 0)
        if g is None:
            if sg != 0 or p.placeholder:
                continue
            values = p.values or {}
            if fld not in values:
                na_other += 1                    # 旧手工构造点，没有 values 可追因
                continue
            if values.get(fld) is None:
                na_current += 1                  # 实际报告期存在，但本期该字段缺失
                continue
            if idx == 0:
                na_first += 1                    # 首期有值，但自然没有上期
                continue
            prev = pts[idx - 1]
            prev_values = prev.values or {}
            if prev.placeholder or fld not in prev_values \
                    or prev_values.get(fld) is None:
                na_prev_missing += 1
            elif prev_values.get(fld) == 0:
                na_prev_zero += 1
            else:
                na_other += 1
            continue
        if sg < 0:
            excluded_neg += 1
            continue
        xs.append(g)

    n = len(xs)
    note_parts = []
    if excluded_neg:
        note_parts.append(f"已排除 {excluded_neg} 期负基数（环比为变化倍数非收益率，Q29）")
    if na_current:
        note_parts.append(f"{na_current} 期本期缺失记 N/A")
    if na_prev_missing:
        note_parts.append(f"{na_prev_missing} 期上期缺失记 N/A")
    if na_prev_zero:
        note_parts.append(f"{na_prev_zero} 期上期为 0 记 N/A")
    if na_first:
        note_parts.append(f"{na_first} 期首期无上期记 N/A")
    if na_other:
        note_parts.append(f"{na_other} 期环比不可算记 N/A")

    if n == 0:
        return {"n": 0, "bins": [], "up_share": None, "median": None, "mean": None,
                "p10": None, "p90": None, "note": "；".join(note_parts) or "无有效环比"}

    bins = []
    xs_bin = [_stable_qoq_for_bin(v) for v in xs]
    for label, lo, hi in QOQ_BINS:
        if label.startswith(">"):
            # 最后一段严格大于下界（>8%），与标签和方案一致。
            k = sum(1 for v in xs_bin if lo is not None and v > lo)
        elif label.endswith("]"):
            # 上一档含右端点：恰好 8% 归 [4%,8%]，不落入 >8%。
            k = sum(1 for v in xs_bin
                    if _in_bin(v, lo, hi) or (hi is not None and v == hi))
        else:
            k = sum(1 for v in xs_bin if _in_bin(v, lo, hi))
        bins.append({"label": label, "count": k, "share": k / n})

    srt = sorted(xs)
    return {
        "n": n,
        "bins": bins,
        "up_share": sum(1 for v in xs_bin if v > 0) / n,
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
