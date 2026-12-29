#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑤ 统计层 · 持有期统计（含有效样本 N、block bootstrap）

口径来源：指数投资分析Skill方案.md §3.3 §3.4 §3.9 §3.10 §3.11 §3.12 §3.13、Q5 Q6 Q14 Q16 Q25

本模块是 3-（1）与 3-（3）的计算核心。它要同时回答三个问题：

  1. **收益多少**——5 项指标（胜率/收益率/胜时收益率/败时亏损率/盈亏比）
  2. **样本够不够**——名义 N 与有效独立 N **同字号并排**（§3.10 / Q14）
  3. **靠不靠得住**——block bootstrap 95% 区间（块长 = 持有期，重抽 1000 次）

三条必须守住的红线：

  · **不得用假定独立样本的普通 t 公式**（§3.10）。相邻交易日买入的持有期区间
    高度重叠，滞后 1 期自相关实测 0.9985；名义 4545 个样本的有效独立只有约 18 个。
    按独立算 t = 20.1（"极其显著"），按有效算 t = 1.2（"不显著"）。
  · **独立样本 < 30 → 标 "⚠️ 仅供参考"**（§3.10 / Q14）。长持有期必然触发，
    这是预期行为，不是 bug，报告须照实显示。
  · **3-（2）（4）逐期归因只给点估计不做检验**（§3.11），不归本模块管。

⚠️ 盈亏比符号（方案 §1.2(3) 原文「盈亏比 = 胜时收益率 / 败时亏损率」）
--------------------------------------------------------------------------
按字面直接除，若「败时亏损率」取带符号的负数，盈亏比恒为负，
「>1 为好」的判据失效。本模块的处理：

  · `loss_rate` 报**带符号**（负数），因为它是"败时亏损率"，负号是事实；
  · `profit_loss_ratio` 用 **|败时亏损率|** 作分母，得到正数，符合"盈亏比"的
    通常语义与「>1 才好」的读法；
  · **同时输出 `plr_raw`（按字面直接除的结果）**，把两种口径都摆在台面上；
  · 报告须注明此处口径。

这样做不是改方案，而是把方案未定义的符号约定显式化并双口径披露。
冲突已记入 `论证过程记录.md` 待甲方裁定，施工方不擅自改方案文字。
"""

from __future__ import annotations

import datetime as dt
import math
import random
from dataclasses import dataclass, field
from typing import Callable, Iterable, Sequence

from stats.tradingcal import (TradingCalendar,
                              effective_independent_n_from_span)
from stats.percentile import mean, median, stdev

#: §3.13：输出指标严格 5 项，不增不减（Q16「任何超出用户清单的指标必须删除或单列」）
INDICATOR_NAMES = ("胜率", "收益率", "胜时收益率", "败时亏损率", "盈亏比")

#: §3.10 / Q14：独立样本低于此数即降级标注
MIN_INDEPENDENT_N = 30

#: ⚠️ 单一阈值「<30」对长持有期没有区分力：1 季有效 N=19、12 季有效 N=2，
#: 都被打同一个标，读者分不出「方向可参考」与「基本没法看」。
#: 故分两档（**这是披露分层，不改判据本身**，§3.10 的 30 仍是「可作显著性判断」的门槛）：
#:   · n_eff < 10        → 「样本过少，仅作描述」
#:   · 10 <= n_eff < 30  → 「参考方向，不足以定论」
#:   · n_eff >= 30       → 不打标
VERY_FEW_INDEPENDENT_N = 10

#: §3.9 / Q14：bootstrap 重抽次数与置信水平
BOOTSTRAP_ROUNDS = 1000
CI_LEVEL = 0.95

#: P1-2 修正：收益分布右尾过长时，算术均值会被极端样本俘获。
#: 截尾比例取 5%（上下各 2.5%），与常见稳健统计惯例一致。
TRIM_FRACTION = 0.025


# ---------------------------------------------------------------- 单笔记录

@dataclass(frozen=True)
class Trade:
    """一笔持有期交易。

    ⚠️ **两种收益口径必须分清**（这是 v27 的一个真 bug 的修正）：

    | 字段 | 口径 | 用在哪 |
    |---|---|---|
    | `ret_price` / `ret_total` | **对数收益** `Δln(cp)` | 归因（§3.5.4「价格表现 = Δln(cp)」）、累积、可加性分解 |
    | `simple_price` / `simple_total` | **简单收益** `cp1/cp0 − 1` | §1.2 的 5 项指标（收益率/胜时收益率/败时亏损率） |

    为什么必须分开：对数收益的取值域是 (−∞, +∞)，`Δln = −2.12` 表示跌了 88%，
    但直接乘 100 显示成「−212%」——**亏损率不可能低于 −100%**，这是会计上的常识。
    v27 用对数收益冒充「收益率」，180 个格子里 87 个出现 −100% 以下的亏损率，
    是会被用户一眼看穿的错误。方案 §3.13 的实测（均值 +1.88% vs 中位 +0.09%）
    也是简单收益口径。故：**归因用对数、用户指标用简单**。
    """

    signal_date: dt.date       # T：信号日
    buy_date: dt.date          # T+1 收盘成交（§3.4 / Q6）
    exit_date: dt.date         # 买入日 + 3N 自然月，已顺延（§3.3 / Q5）
    quarters: int
    #: 价格对数收益 Δln(cp)（§3.5.4「价格表现」列），**用于归因**
    ret_price: float
    #: 全收益对数收益 Δln(r_cp)；港美股无 r_cp 时为 None（§3.5.4）
    ret_total: float | None = None
    buy_cp: float = 0.0
    exit_cp: float = 0.0
    #: 信号日所在分位档（归因按档分组用）
    zone: str = ""

    # ---------------------------------------------------------- 简单收益（用户 5 指标）

    @property
    def simple_price(self) -> float:
        """简单价格收益 `cp1/cp0 − 1`，值域 (−1, +∞)。用于 §1.2 的 5 项指标。"""
        if self.buy_cp <= 0:
            return 0.0
        return self.exit_cp / self.buy_cp - 1.0

    @property
    def simple_total(self) -> float | None:
        """简单全收益 `r_cp1/r_cp0 − 1`；无 r_cp 时为 None。"""
        if self.ret_total is None:
            return None
        return math.expm1(self.ret_total)

    # ---------------------------------------------------------- 派生

    @property
    def dividend(self) -> float | None:
        """分红贡献 = Δln(r_cp) − Δln(cp)（§3.5.4 / Q33：差额，不是线性近似）。"""
        if self.ret_total is None:
            return None
        return self.ret_total - self.ret_price

    @property
    def win(self) -> bool:
        return self.simple_price > 0


# ---------------------------------------------------------------- 指标汇总

@dataclass
class IndicatorBlock:
    """一个格子的 5 项指标 × 两口径 + 4 列辅助信息（§3.13）。"""

    # 5 指标 · 均值口径
    win_rate: float | None = None
    ret_mean: float | None = None
    win_ret_mean: float | None = None
    loss_rate_mean: float | None = None
    plr_mean: float | None = None
    # 5 指标 · 中位数口径
    ret_median: float | None = None
    win_ret_median: float | None = None
    loss_rate_median: float | None = None
    plr_median: float | None = None
    # 按字面直接除的盈亏比（带符号分母），双口径披露。
    # ⚠️ 金融工程复核 P1-1：字面口径数学上恒为 −|盈亏比|，不含额外信息，
    # 只进 CSV 备查，**不进报告主表**（摆在一起会让人以为要对比着看）。
    plr_raw_mean: float | None = None
    plr_raw_median: float | None = None

    #: **总和口径盈亏比** Σ盈利 / |Σ亏损|。
    #: 为什么单列：`plr_mean` 是 mean(wins)/mean(losses)，只在胜负样本数
    #: 相等时才等于总和口径；样本不均衡时系统性偏差（实测 3 胜 1 负：
    #: 均值比 0.200、总和比 0.600，差 3 倍）。
    #: 与「胜率 × 盈亏比 > 1 才正期望」这条公式配套的**只有总和口径**。
    plr_sum: float | None = None

    #: 稳健收益口径（P1-2）：收益右尾极长时算术均值被极端样本俘获，
    #: 故并列给出截尾均值与几何均值，供读者判断「均值是被谁拉高的」。
    #: 这三项**不属于用户 5 指标**，是辅助诊断列（Q16 允许「单列」）。
    ret_trimmed: float | None = None      # 上下各去 2.5% 后的均值
    ret_geometric: float | None = None    # exp(mean(ln(1+r))) − 1

    # 4 列辅助（§3.13「每格附 4 列贡献值」）
    n_nominal: int = 0
    n_effective: int = 0
    #: 跨度口径的原始值（= 最终采用的 `n_effective`，保留同义字段以兼容旧调用）
    n_effective_span: int = 0
    #: v56：跨度口径算出的值**超过了名义样本数**（稀疏样本会这样）。
    #: True ⇒ `n_effective` 不可当作「独立样本数」读，它只是「时间窗能装几个持有期」；
    #: 真实事件数看 `zone_time_spans().n_episodes`。报告须显式标注这个矛盾。
    #: ⚠️ 不要用 `min(n_effective, n)` 把它抹平——那会让伪精确 CI 蒙过 `MIN_N_FOR_CI`。
    n_effective_exceeds_n: bool = False
    #: bootstrap 实际可用的**完整等长块数 `floor(n / H)`**（不是 `round(n / H)`）。
    #: **不是**有效独立样本数，仅作块数与 CI 披露门槛的真实依据；与 `n_effective`
    #: 差距大 ⇒ 该格样本是稀疏的（买入区间子集即如此）。
    n_blocks: int = 0
    #: v79：**实际被样本占用的不重叠持有窗口数**。用 `exit_date` 贪心切窗：
    #: 下一笔信号日晚于上一窗口结束才算新窗口。它回答「历史上真实出现过几次」；
    #: 而 `n_effective`（跨度÷持有期）回答「时间窗能装几个持有期」——不受样本
    #: 落在何时影响，空窗期会被算进去（03-fin P0：实测 32/60 格高估）。
    n_windows: int = 0
    #: 样本实际落在几个不同年份上（稀疏程度，供报告一句话说明）
    n_years: int = 0
    #: 首个 / 末个信号日，对应 §3.10「样本窗口：披露各持有期的真实样本起止日期」
    span_first: "dt.date | None" = None
    span_last: "dt.date | None" = None
    sigma: float | None = None
    ci_low: float | None = None
    ci_high: float | None = None

    # 子样本量（供披露：5 指标各自的分母不同）
    n_win: int = 0
    n_loss: int = 0
    #: 收益**恰为 0** 的样本数。方案未定义归胜还是归败，故两不计入、单列披露。
    #: 不披露会让「胜率 + 败率 ≠ 1」看起来像算错。
    n_zero: int = 0
    #: 本格的 bootstrap 块长（= 持有期在样本序号单位下的长度）。
    #: 单元测试与报告都用它复核，不能只活在局部变量里。
    holding_steps: int = 0
    # 降级标记（独立样本 < 30）
    degraded: bool = False
    # 不可用原因
    reason: str = ""

    def as_row(self) -> dict[str, object]:
        return {
            "胜率": self.win_rate,
            "收益率(均值)": self.ret_mean,
            "收益率(中位)": self.ret_median,
            "胜时收益率(均值)": self.win_ret_mean,
            "胜时收益率(中位)": self.win_ret_median,
            "败时亏损率(均值)": self.loss_rate_mean,
            "败时亏损率(中位)": self.loss_rate_median,
            "盈亏比(均值)": self.plr_mean,
            "盈亏比(中位)": self.plr_median,
            "盈亏比(总和)": self.plr_sum,
            "收益率(截尾均值)": self.ret_trimmed,
            "收益率(几何)": self.ret_geometric,
            "名义N": self.n_nominal,
            "有效N": self.n_effective,
            "有效N(跨度口径)": self.n_effective_span,
            "有效N已超名义N": "是" if self.n_effective_exceeds_n else "",
            "可切满块数": self.n_blocks,
            "覆盖年份数": self.n_years,
            "σ": self.sigma,
            "95%CI下": self.ci_low,
            "95%CI上": self.ci_high,
            "降级": "⚠️ 仅供参考" if self.degraded else "",
        }


def _safe_div(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or b == 0:
        return None
    return a / b


def summarize(trades: Sequence[Trade],
              *, holding_days: int | None = None,
              bootstrap_rounds: int = BOOTSTRAP_ROUNDS,
              rng: random.Random | None = None) -> IndicatorBlock:
    """把一批交易汇总成 §3.13 要求的全部指标。

    **收益口径：简单收益** `cp1/cp0 − 1`（值域 (−1, +∞)）。
    不用对数收益——对数收益 −2.12 表示跌 88%，但显示成「−212%」就是错的，
    亏损率不可能低于 −100%。归因那边才用 Δln。

    `holding_days` 给出时用于折算有效独立样本（§3.10）；
    单位必须是**该序列的样本间隔单位**。日频序列就是交易日数，
    周频就是周数——不是自然日。传错单位会让块长跨 1.37 个持有期，
    有效 N 低估约 25%。
    """
    blk = IndicatorBlock()
    n = len(trades)
    blk.n_nominal = n
    if n == 0:
        blk.reason = "该格子无落入样本"
        return blk

    # ① 用户 5 项指标一律用简单收益
    rets = [t.simple_price for t in trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r < 0]
    zeros = [r for r in rets if r == 0]
    blk.n_win, blk.n_loss = len(wins), len(losses)
    blk.n_zero = len(zeros)

    # 胜率：全样本比例，单列（§3.13「胜率 单列（比例，无需两口径）」）
    blk.win_rate = len(wins) / n

    # ② 收益率：均值 + 中位数两口径
    blk.ret_mean = mean(rets)
    blk.ret_median = median(rets)

    # ③ 胜时收益率：盈利子样本（§1.2(1)「胜时收益率（盈利的样本点）」）
    blk.win_ret_mean = mean(wins) if wins else None
    blk.win_ret_median = median(wins) if wins else None

    # ④ 败时亏损率：亏损子样本，**带符号**（负数，且必然 > −100%）。
    #    无亏损样本时为 None，不能写 0——0 会被读成「亏损时刚好不亏」。
    blk.loss_rate_mean = mean(losses) if losses else None
    blk.loss_rate_median = median(losses) if losses else None

    # ⑤ 盈亏比：双口径
    if blk.win_ret_mean is not None and blk.loss_rate_mean:
        blk.plr_mean = abs(_safe_div(blk.win_ret_mean, blk.loss_rate_mean) or 0) or None
        blk.plr_raw_mean = _safe_div(blk.win_ret_mean, blk.loss_rate_mean)
    if blk.win_ret_median is not None and blk.loss_rate_median:
        blk.plr_median = abs(_safe_div(blk.win_ret_median, blk.loss_rate_median) or 0) or None
        blk.plr_raw_median = _safe_div(blk.win_ret_median, blk.loss_rate_median)

    # ⑤' 盈亏比 · 总和口径（与「胜率 × 盈亏比 > 1 才正期望」配套的那个）
    sum_win = sum(wins) if wins else None
    sum_loss = abs(sum(losses)) if losses else None
    if sum_win is not None and sum_loss:
        blk.plr_sum = sum_win / sum_loss

    # ⑥ 辅助：σ、稳健收益口径、有效 N、95%CI
    blk.sigma = stdev(rets)

    # 稳健收益（P1-2）：右尾极长时算术均值会被极端样本俘获。
    # 实测合成报告里有「均值 +307%、中位 −46%」的格子——两者并列时
    # 读者两份都不能用。给出截尾均值与几何均值，让读者看出差在哪。
    if len(rets) >= 20:
        k = max(1, int(len(rets) * TRIM_FRACTION))
        srt = sorted(rets)
        core = srt[k:len(srt) - k]
        blk.ret_trimmed = mean(core) if core else None
    # 几何均值要求 1+r > 0，即 r > −1；简单收益天然满足，但仍做防护
    if all(1.0 + r > 0 for r in rets):
        blk.ret_geometric = math.expm1(sum(math.log1p(r) for r in rets) / len(rets))

    if holding_days is None:
        holding_days = implicit_holding_steps(trades, None)
    blk.holding_steps = holding_days

    # 有效独立样本 = **样本覆盖的年数**（§3.10 原文：「不重叠的年份数」）。
    #
    # ⚠️ v44 之前这里是 `effective_independent_n(n, holding_days)` 即 `n / H`。
    #    那个式子在「每个交易日都买」的连续主表里恰好贴近年数，所以一直没露馅；
    #    但买入区间这类**稀疏子集**（只落在若干孤立交易日）会塌成 1~2，
    #    与「覆盖二十年」的事实完全矛盾。详见 tradingcal 里的说明。
    blk.n_effective = effective_independent_n_from_span(
        min(t.signal_date for t in trades),
        max(t.signal_date for t in trades),
        holding_days,
    )
    #: 跨度口径与原「n/H」口径并存披露：两者差距大，就说明样本是稀疏的，
    #: 此时**必须以年数口径为准**，块数口径只作「能切几个满块」的参考。
    #: `n_blocks` 必须写 bootstrap 实际可用的**完整块数 floor(n/H)**，而不是
    #: 四舍五入的 round(n/H)：N=1206、H=121 时实际只切得出 9 个满块，
    #: round 却会写成 10，让报告/CSV 误以为达到「≥10 块才披露 CI」的门槛。
    #: 该值由下方 `block_bootstrap_detail()` 计算并回填，保证与重抽过程同源。

    # v79：真实独立事件数 = 被样本占用的不重叠持有窗口数。
    # 不改方案原定的「跨度口径」字段，只并列披露，并作为降级判据的下界。
    _ordered = sorted(trades, key=lambda t: t.signal_date)
    _windows = 0
    _last_exit = None
    for _t in _ordered:
        if _last_exit is None or _t.signal_date >= _last_exit:
            _windows += 1
            _last_exit = _t.exit_date
    blk.n_windows = _windows

    # ⚠️ v56 第一版在里做了 `n_effective = min(n_effective, n)` 封顶，**这是错的**，
    #    编程复核实测推翻了它：
    #      · `n_effective`（跨度口径）的语义是「时间窗能装下几个不重叠持有期」，
    #        它本来**就不是** n 的下界，截到 n 是在改口径、不是在修 bug；
    #      · 更糟的是封顶后这个数会去卡 `MIN_N_FOR_CI=10` 的门槛：
    #        实测 N=300 的季度持有（真实独立块只有 5 个）被封顶成 300，
    #        于是「有效N≥10」成立、CI 被披露出来——**封顶反而放行了伪精确区间**；
    #      · 而真实数据上「已按样本数封顶」出现 0 次，说明这条逻辑从未被真实样本验证。
    #
    #    正确做法：**保留跨度口径原值**，只在这个值超过名义 N 时**标注矛盾**，
    #    让读者看到一个明确的「这两个数不自洽」而不是一个被悄悄抹平的数。
    #    真正的独立事件数去看 `zone_time_spans().n_episodes`（连续行情段数）。
    blk.n_effective_span = blk.n_effective
    blk.n_effective_exceeds_n = blk.n_effective_span > n

    #: 样本实际覆盖的年份（去重后计数），供报告写「98 天分布在 14 个年份」
    blk.n_years = len({t.signal_date.year for t in trades})
    blk.span_first = min(t.signal_date for t in trades)
    blk.span_last = max(t.signal_date for t in trades)

    boot = block_bootstrap_detail(
        rets, block=holding_days, rounds=bootstrap_rounds, rng=rng)
    blk.n_blocks = boot.n_full_blocks
    blk.ci_low, blk.ci_high = boot.ci_low, boot.ci_high

    # ⑦ 降级标注（§3.10 / Q14）—— 单一阈值没有区分力，分两档披露
    # v79：降级判据取「跨度口径」与「实际窗口数」的较小者。
    blk.degraded = min(blk.n_effective, blk.n_windows) < MIN_INDEPENDENT_N
    return blk


def implicit_holding_steps(trades: Sequence[Trade],
                           calendar: TradingCalendar | None = None) -> int:
    """持有期在**样本序号单位**下的长度 —— bootstrap 切块必须用这个。

    ⚠️ v27 的 bug：这里原本返回 (退出日 − 买入日) 的**自然日**中位数（1 季约 92），
    但样本是按**交易日**排列的（1 季约 60~67 个交易日）。块长取 92 意味着
    每块跨了 1.37 个持有期，块内重叠没切干净；同时 `n/H` 的分母被放大，
    有效 N 被系统性低估约 25%。

    现在：若给出 `calendar`，用它数交易日；否则按年均 242.95 交易日（E10）
    把自然日折成交易日。
    """
    if not trades:
        return 1
    spans = [(t.exit_date - t.buy_date).days for t in trades]
    mid_cal = sorted(spans)[len(spans) // 2]

    if calendar is not None:
        per = []
        for t in trades:
            k = calendar.trading_days_between(t.buy_date, t.exit_date)
            if k > 0:
                per.append(k)
        if per:
            per.sort()
            return max(1, per[len(per) // 2])

    # 无日历时按 E10 的年均 242.95 交易日折算
    return max(1, int(round(mid_cal * 242.95 / 365.0)))


# ---------------------------------------------------------------- 有效样本

def overlap_effective_n(n: int, holding_days: int, method: str = "block") -> float:
    """§3.10 / §3.11：有效独立样本数，**两种口径都给**。

    重叠矩阵 M_ij = 1{|i−j| < H}。按 `n²/ΣM` 计，本模型下与 `n/H` **差约 2 倍**：
    ΣM 把每对重叠算了两遍（i,j 与 j,i），而对角线只算一遍，
    所以 n²/ΣM 恒等于 n/(2(H−1)) 量级。

      · `method="block"`  → `n/H`（不重叠块数，与 §3.10 的「≈18」一致）
      · `method="matrix"` → `n²/ΣM`（方案 §3.11 字面公式）

    两者之差是**定义差，不是实现错**。§3.11 说「不一致说明实现有错」，
    实测这句话在 N²/ΣM 公式下会误伤正确实现（见论证过程记录待裁定项）。
    本函数两个都给，不静默取舍。
    """
    if n <= 0 or holding_days <= 0:
        return 0.0
    if n <= 1:
        return 1.0

    if method == "block":
        return n / holding_days

    if method != "matrix":
        raise ValueError(f"未知 method：{method!r}；可选 'block' / 'matrix'")

    # ΣM = 所有满足 |i−j| < H 的 (i,j) 对（含 i=j）
    # 对每个偏移 k = |i−j|，这样的对数 = n − k；k 从 0 到 min(H−1, n−1)
    span = min(holding_days - 1, n - 1)
    total_pairs = sum(n - k for k in range(0, span + 1))
    return (n * n / total_pairs) if total_pairs else 0.0


def cross_check_effective_n(n: int, holding_days: int) -> dict[str, float]:
    """两种口径并列，供报告做交叉核对展示（§3.11）。"""
    return {
        "block": overlap_effective_n(n, holding_days, "block"),
        "matrix": overlap_effective_n(n, holding_days, "matrix"),
        "ratio": (overlap_effective_n(n, holding_days, "matrix")
                  / max(overlap_effective_n(n, holding_days, "block"), 1e-9)),
    }


# ---------------------------------------------------------------- block bootstrap

def _quantile(sorted_vals: Sequence[float], q: float) -> float:
    """线性插值分位数（与 numpy 默认 'linear' 一致）。"""
    if not sorted_vals:
        raise ValueError("空序列无分位数")
    if q <= 0:
        return sorted_vals[0]
    if q >= 1:
        return sorted_vals[-1]
    pos = q * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1 - frac) + sorted_vals[hi] * frac


@dataclass(frozen=True)
class BlockBootstrapResult:
    """block bootstrap 的区间 + 实际抽样元数据。

    报告/CSV 只消费 `ci_low` / `ci_high` 与完整块数 `n_full_blocks`：
      · `n_full_blocks = floor(n / H)`：样本里真正切得出的**完整**时间块数，
        也是披露门槛唯一该看的量；
      · `n_draw_blocks = ceil(n / H)`：每条伪样本实际拼接的等长 circular 块数，
        拼接后截回长度 n，因此重抽样本大小恒为 n；
      · `sample_mean` / `replicate_mean`：原样本均值与所有重抽样本均值的平均，
        用于校准「重抽均值期望 = 全样本均值」。
    """

    ci_low: float | None
    ci_high: float | None
    n_values: int
    block_length: int
    n_full_blocks: int
    n_draw_blocks: int
    rounds: int
    sample_mean: float | None = None
    replicate_mean: float | None = None


def _circular_block_sample(xs: Sequence[float], block: int,
                           count: int, rng: random.Random) -> list[float]:
    """circular moving block 重抽：独立均匀选 count 个起点，各取 block 长，截回 n。

    每个块都**恰好 block 个值**（越界按 n 取模回绕）；每个位置被任一位置抽中的
    边际概率都是 1/n，故每个输出位置的期望都是原样本均值，重抽均值的期望严格
    等于全样本均值。不存在旧实现「末块 H+r 长却与 H 长块等概率」的尾部偏权。
    """
    n = len(xs)
    blocks = []
    for _ in range(count):
        start = rng.randrange(n)
        blocks.append([xs[(start + j) % n] for j in range(block)])
    return [v for b in blocks for v in b][:n]


def block_bootstrap_detail(values: Sequence[float],
                           block: int,
                           rounds: int = BOOTSTRAP_ROUNDS,
                           level: float = CI_LEVEL,
                           rng: random.Random | None = None
                           ) -> BlockBootstrapResult:
    """circular moving block bootstrap，并返回真实块数与校准信息。

    做法：块长固定为 `block`（= 持有期交易日步数），每个重抽样本独立均匀抽
    `ceil(n/H)` 个起点，从循环样本中取 H 个连续值，拼接后截到长度 n，算均值；
    重复 `rounds` 次取分位数。全部 n 个观测都可能是任一完整块的起点（完整覆盖），
    不丢弃尾部、不把尾部和满块混成长块。区分：
      · 完整块数 `floor(n/H)` 用于报告披露门槛（真实可切出的满块数）；
      · 重抽块数 `ceil(n/H)` 是拼接满 n 所需、含最后一段被截短的循环块；
        所有块等长 H，只是最后一块在拼接后只取前 r 个位置，绝不改变块长。
    固定种子（未给 rng 时默认 20250101）保证确定性。

    退化情形：
      · n == 0 或完整块数 < 2 → 区间返回 None（没有两个可重抽的独立单元）
      · block <= 1 → 退化为逐点 iid bootstrap
    """
    xs = [float(v) for v in values if v is not None]
    n = len(xs)
    b = max(1, int(block)) if block is not None else 1
    if n == 0:
        return BlockBootstrapResult(None, None, 0, b, 0, 0, 0)

    n_full = n // b
    n_draw = (n + b - 1) // b
    sample_mean = sum(xs) / n
    if n_full < 2 or rounds <= 0:
        return BlockBootstrapResult(
            None, None, n, b, n_full, n_draw, 0, sample_mean, None)

    r = rng or random.Random(20250101)
    means: list[float] = []
    for _ in range(rounds):
        sample = _circular_block_sample(xs, b, n_draw, r)
        means.append(sum(sample) / n)
    replicate_mean = sum(means) / len(means)
    means.sort()

    alpha = (1.0 - level) / 2.0
    return BlockBootstrapResult(
        ci_low=_quantile(means, alpha),
        ci_high=_quantile(means, 1.0 - alpha),
        n_values=n,
        block_length=b,
        n_full_blocks=n_full,
        n_draw_blocks=n_draw,
        rounds=rounds,
        sample_mean=sample_mean,
        replicate_mean=replicate_mean,
    )


def block_bootstrap_ci(values: Sequence[float],
                       block: int,
                       rounds: int = BOOTSTRAP_ROUNDS,
                       level: float = CI_LEVEL,
                       rng: random.Random | None = None
                       ) -> tuple[float | None, float | None]:
    """§3.10 / Q25：**block bootstrap** 置信区间（保持原接口）。

    底层使用 `block_bootstrap_detail()` 的 circular moving block 重抽：
    块长固定 H、完整覆盖原样本、重抽样本大小恒为 n，且均值抽取期望等于
    全样本均值。不能用普通 t 区间或逐点重抽：相邻交易日买入的持有期高度
    重叠（自相关 0.9985），独立同分布假设会把区间严重算窄。

    退化情形：
      · 有效完整块数 < 2 → 说明没有两块可独立重抽，返回 None（宁可不给区间）
      · block <= 1 → 退化为逐点 iid bootstrap
    """
    res = block_bootstrap_detail(
        values, block=block, rounds=rounds, level=level, rng=rng)
    return res.ci_low, res.ci_high


# ---------------------------------------------------------------- 分档的时间分布
#
# ⚠️ 真实数据跑出来才发现的一件事，必须显式披露：
#
# 「五档」是按**扩张分位**切的，分位是相对自身全部历史的比较：PE/PB/PS 自数据起点
# 累计有效观测（非缺失、非零）满 100 个起，DYR 自然序自第 100 个交易日起。
# 沪深300 的 PE 在 2007 年 10 月见过 50.46，此后近 20 年再没接近过——
# 2024 年 PE 只有 10~14。于是「高区」这 495 个交易日里，
# **2006 年 232 天 + 2007 年 242 天 + 2008 年 19 天 = 96% 全在那三年**。
#
# 这是扩张分位的**必然结果**，不是 bug：
# 分位答的是"现在相对自身全部历史贵不贵"，不是"相对外部市场绝对水平贵不贵"。
# 但如果不披露，读者看到「高区买入 12 季 +50%」会以为"追高也能赚"，
# 实际那条只描述了 2007 年 10 月见顶前那几百天——**一个不能推广的样本**。
#
# 故：每个档位都要给出「样本集中在哪些年份」，让读者自己判断可推广性。

@dataclass
class ZoneTimeSpan:
    """一个档位内样本的时间分布（供报告披露可推广性）。"""

    zone: str = ""
    n_days: int = 0
    first: dt.date | None = None
    last: dt.date | None = None
    #: 年份 → 该年落入本档的交易日数，降序
    years: list[tuple[int, int]] = field(default_factory=list)
    #: 占比最高的前 3 年合计占比。**仅作展示**——按「年」切会漏掉
    #: 「单一行情跨年」的情形（2007-11~2009-02 会被拆成两个年份看似分散），
    #: 也会把「三个不同年代的几次高点」误判成高度集中。判据见 episodes。
    top3_share: float = 0.0
    #: 连续行情段（相邻档位日期间隔 ≤ 一个持有期算同一段）
    episodes: list[tuple[dt.date, dt.date]] = field(default_factory=list)
    #: 段数 = **独立事件数**。这才是可推广性的真正分母
    n_episodes: int = 0
    #: 最大一段的交易日数 / 该档总天数
    top_episode_share: float = 0.0
    #: 是否高度集中（判据：最大一段占比 > 阈值 **或** 段数 ≤ 2）
    concentrated: bool = False
    #: v56：**单事件垄断**——最大一段占比 > 阈值。此时「这一档只描述一段行情」成立。
    single_event: bool = False
    #: v56：**样本段太少**——段数 ≤ 2。此时只能说「证据太少」，不能说「只有一次」。
    #: 两个标记分离，是因为 v55 把「一段占 90%」和「两段各占 45%」写成了同一句话，
    #: 后者被误述为「本档数字只描述某一段」，而那段其实只解释了一半样本。
    too_few_events: bool = False
    #: 与该档总天数**几乎相等**的那一段（占比 ≥ 0.95），用于报告直接点名
    #: 「这一档的收益数字讲的就是 2006-01-05~2008-02-19 这一段」。
    #: 只有它存在时，说「单一事件」才准确——段数 ≤ 2 但最大段只占 40%，
    #: 那是「两次都不大」而不是「一次独占」，不能混为一谈。
    dominant: tuple[dt.date, dt.date] | None = None


#: 切段阈值：相邻两个落入本档的交易日间隔超过这么多**自然日**就切成新段。
#: ⚠️ 单一来源。v56 前报告正文硬编码「90 个自然日」两处，与这里的默认值
#: 各写一份——一旦有人改了函数默认值，正文会继续宣称 90，读者核对不上。
#: 报告改为引用本常量。
EPISODE_GAP_DAYS = 90


def zone_time_spans(daily: Sequence,
                    percentiles: Sequence[float | None],
                    *, zone_index_fn: Callable[[float], int],
                    gap_days: int = EPISODE_GAP_DAYS,
                    concentrate_threshold: float = 0.80) -> dict[str, ZoneTimeSpan]:
    """统计每个档位的交易日落在哪些年份、**以及落在多少个连续行情段里**。

    为什么要做：扩张分位下，某些档位天然被某一段历史垄断
    （沪深300 实测：高区 495 天里 2006+2007+2008 合计 99.6%）。
    不披露会让读者把「那个特殊年代的收益」当成「这类估值的普遍规律」。

    为什么判据用「连续段」而不是「前 3 年占比」（统计审计复核意见 A）：
      · 按年份切会**漏报**「单一行情跨年」——2007-11 到 2009-02 是一次行情，
        却被拆成 2007/2008/2009 三个年份，看起来"分散"，实际只有 1 个事件；
      · 也会**误报**「三个不同年代各有一次高点」——每年各占一点，
        前 3 年占比照样能超 80%，但那实际是 3 个独立事件，并非单段垄断。
    连续段才是「独立事件数」的正确口径，也是读者真正关心的
    「这行统计到底建立在几次行情上」。

    `gap_days=90`：相邻两个落入本档的交易日间隔超过 90 个自然日就切成新段。
    90 天取的是「最短持有期（1 季）量级」，即两个样本若隔了一个季度以上、
    中间完全没被本档覆盖，就认为它们来自不同行情；同一段内的密集样本
    **不因重叠而重复计数**——段数是事件数，与样本量无关。
    `concentrate_threshold=0.80`：最大一段占该档天数 > 80%，或段数 ≤ 2，
    即判「高度集中」。**披露用经验值，不是方案规定**，故写成参数并在报告标明。
    """
    import collections

    buckets: dict[str, collections.Counter[int]] = {
        z: collections.Counter() for z in ZONE_LABELS}
    days_by_zone: dict[str, list[dt.date]] = {z: [] for z in ZONE_LABELS}
    for p, pct in zip(daily, percentiles):
        if pct is None:
            continue
        z = ZONE_LABELS[zone_index_fn(pct) - 1]
        buckets[z][p.date.year] += 1
        days_by_zone[z].append(p.date)

    out: dict[str, ZoneTimeSpan] = {}
    for zone, cnt in buckets.items():
        span = ZoneTimeSpan(zone=zone, n_days=sum(cnt.values()))
        out[zone] = span
        if not span.n_days:
            continue
        years_sorted = sorted(cnt.items(), key=lambda kv: kv[1], reverse=True)
        span.years = years_sorted
        span.top3_share = sum(c for _, c in years_sorted[:3]) / span.n_days

        ds = sorted(days_by_zone[zone])
        span.first, span.last = ds[0], ds[-1]
        eps: list[list[dt.date]] = [[ds[0]]]
        for prev, cur in zip(ds, ds[1:]):
            if (cur - prev).days > gap_days:
                eps.append([cur])
            else:
                eps[-1].append(cur)
        span.episodes = [(e[0], e[-1]) for e in eps]
        span.n_episodes = len(eps)
        span.top_episode_share = max(len(e) for e in eps) / span.n_days
        # ⚠️ v55 及以前判据是 `最大段占比 > 0.80 或 段数 ≤ 2`，两个子句混在一起，
        #    把两种完全不同的情形归成同一类「高度集中」：
        #      (a) **单事件垄断**：一段就占 90%+，这一档的收益数字讲的就是那一段；
        #      (b) **样本太少**：只有 2 段、每段各占 45%，那是「见过两次」而不是
        #          「一次独占」，说它「不可外推」可以，但说它「只描述一段行情」是错的。
        #    v56 拆成两个独立标记，报告分别措辞。判「高危」仍取并集（宁严勿松）。
        span.single_event = span.top_episode_share > concentrate_threshold
        span.too_few_events = span.n_episodes <= 2
        span.concentrated = span.single_event or span.too_few_events
        span.dominant = (max(span.episodes, key=lambda e: (e[1] - e[0]).days)
                         if span.top_episode_share >= 0.95 else None)
    return out


# ---------------------------------------------------------------- 分档装配

ZONE_LABELS = ("低区", "次低区", "中区", "次高区", "高区")


def collect_trades(daily: Sequence,
                   percentiles: Sequence[float | None],
                   calendar: TradingCalendar,
                   *,
                   zone_index_fn: Callable[[float], int],
                   max_quarters: int = 12,
                   mask: Callable[[dt.date, float], bool] | None = None,
                   ) -> dict[str, list[Trade]]:
    """把「每个交易日买入」展开成 N=1..12 的交易记录，按档分组。

    `daily` 需按日期升序，元素至少有 `.date` / `.cp` / `.r_cp`。
    `percentiles` 与 `daily` 一一对应，前 99 个为 None（窗口不足，§1.1-2）。
    `mask` 可选，用于 3-（3）的「只取落在最新分位 ±2.5 个百分点窗内的交易日」。

    返回 {"低区": [Trade...], ...}，同一档内含所有 N 的交易（按 quarters 字段区分）。

    §3.7 防未来函数：分位 `percentiles[i]` 只用 `daily[0..i]` 计算，
    买入在 `daily[i].date` 之后的第一个交易日（T+1），因此不引入前视。
    """
    idx = {p.date: k for k, p in enumerate(daily.values() if hasattr(daily, "values") else daily)}
    by_date = {p.date: p for p in daily}

    out: dict[str, list[Trade]] = {z: [] for z in ZONE_LABELS if z}

    for i, p in enumerate(daily):
        pct = percentiles[i] if i < len(percentiles) else None
        if pct is None:
            continue
        if mask is not None and not mask(p.date, pct):
            continue
        zone = ZONE_LABELS[zone_index_fn(pct) - 1]

        for tgt in calendar.holding_targets(p.date, max_quarters=max_quarters):
            if not tgt.ok or tgt.buy_trade_date is None or tgt.exit_date is None:
                continue
            bp = by_date.get(tgt.buy_trade_date)
            ep = by_date.get(tgt.exit_date)
            if bp is None or ep is None:
                continue
            if bp.cp is None or ep.cp is None or bp.cp <= 0 or ep.cp <= 0:
                continue

            ret_price = math.log(ep.cp / bp.cp)
            ret_total = None
            if bp.r_cp and ep.r_cp and bp.r_cp > 0 and ep.r_cp > 0:
                ret_total = math.log(ep.r_cp / bp.r_cp)

            out[zone].append(Trade(
                signal_date=p.date,
                buy_date=tgt.buy_trade_date,
                exit_date=tgt.exit_date,
                quarters=tgt.quarters,
                ret_price=ret_price,
                ret_total=ret_total,
                buy_cp=bp.cp,
                exit_cp=ep.cp,
                zone=zone,
            ))
    return out


def summarize_matrix(trades_by_zone: dict[str, list[Trade]],
                     calendar: TradingCalendar,
                     *, max_quarters: int = 12,
                     bootstrap_rounds: int = BOOTSTRAP_ROUNDS,
                     seed: int = 20250101
                     ) -> dict[tuple[str, int], IndicatorBlock]:
    """生成 5 区 × 12 期 的格子表。

    每个格子用自己的 `holding_days`（该 N 的实际中位持有天数）折算有效样本，
    不能用统一值——3N 个自然月的实际交易日数随假期分布漂移。
    """
    rng = random.Random(seed)
    out: dict[tuple[str, int], IndicatorBlock] = {}
    for zone in ZONE_LABELS:
        all_trades = trades_by_zone.get(zone, [])
        for n in range(1, max_quarters + 1):
            sub = [t for t in all_trades if t.quarters == n]
            hd = implicit_holding_steps(sub, calendar) if sub else None
            out[(zone, n)] = summarize(
                sub, holding_days=hd, bootstrap_rounds=bootstrap_rounds, rng=rng)
    return out
