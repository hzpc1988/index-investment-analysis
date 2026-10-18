#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑤ 统计层 · 持有期统计（含有效样本 N、block bootstrap）

口径来源：架构论证方案.md §3.3 §3.4 §3.9 §3.10 §3.11 §3.12 §3.13、Q5 Q6 Q14 Q16 Q25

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

from stats.calendar import TradingCalendar, effective_independent_n
from stats.percentile import mean, median, stdev

#: §3.13：输出指标严格 5 项，不增不减（Q16「任何超出用户清单的指标必须删除或单列」）
INDICATOR_NAMES = ("胜率", "收益率", "胜时收益率", "败时亏损率", "盈亏比")

#: §3.10 / Q14：独立样本低于此数即降级标注
MIN_INDEPENDENT_N = 30

#: §3.9 / Q14：bootstrap 重抽次数与置信水平
BOOTSTRAP_ROUNDS = 1000
CI_LEVEL = 0.95


# ---------------------------------------------------------------- 单笔记录

@dataclass(frozen=True)
class Trade:
    """一笔持有期交易。所有收益均为**已实现**的对数收益或简单收益。"""

    signal_date: dt.date       # T：信号日
    buy_date: dt.date          # T+1 收盘成交（§3.4 / Q6）
    exit_date: dt.date         # 买入日 + 3N 自然月，已顺延（§3.3 / Q5）
    quarters: int
    #: 价格收益 Δln(cp)（§3.5.4「价格表现」列）
    ret_price: float
    #: 全收益 Δln(r_cp)；港美股无 r_cp 时为 None（§3.5.4）
    ret_total: float | None = None
    buy_cp: float = 0.0
    exit_cp: float = 0.0
    #: 信号日所在分位档（归因按档分组用）
    zone: str = ""

    @property
    def dividend(self) -> float | None:
        """分红贡献 = Δln(r_cp) − Δln(cp)（§3.5.4 / Q33：差额，不是线性近似）。"""
        if self.ret_total is None:
            return None
        return self.ret_total - self.ret_price

    @property
    def win(self) -> bool:
        return self.ret_price > 0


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
    # 按字面直接除的盈亏比（带符号分母），双口径披露
    plr_raw_mean: float | None = None
    plr_raw_median: float | None = None

    # 4 列辅助（§3.13「每格附 4 列贡献值」）
    n_nominal: int = 0
    n_effective: int = 0
    sigma: float | None = None
    ci_low: float | None = None
    ci_high: float | None = None

    # 子样本量（供披露：5 指标各自的分母不同）
    n_win: int = 0
    n_loss: int = 0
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
            "名义N": self.n_nominal,
            "有效N": self.n_effective,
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

    `holding_days` 给出时用于折算有效独立样本（§3.10）；
    不给则用「不同持有期区间的不重叠块数」按退出日间隔粗算。
    """
    blk = IndicatorBlock()
    n = len(trades)
    blk.n_nominal = n
    if n == 0:
        blk.reason = "该格子无落入样本"
        return blk

    rets = [t.ret_price for t in trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r < 0]
    blk.n_win, blk.n_loss = len(wins), len(losses)

    # ① 胜率：全样本，比例，单列（§3.13「胜率 单列（比例，无需两口径）」）
    blk.win_rate = len(wins) / n

    # ② 收益率：均值 + 中位数两口径
    blk.ret_mean = mean(rets)
    blk.ret_median = median(rets)

    # ③ 胜时收益率：盈利子样本（§1.2(1)「胜时收益率（盈利的样本点）」）
    blk.win_ret_mean = mean(wins) if wins else None
    blk.win_ret_median = median(wins) if wins else None

    # ④ 败时亏损率：亏损子样本，**带符号**（负数）。无亏损样本时为 None，
    #    不能写 0——0 会被读成「亏损时刚好不亏」。
    blk.loss_rate_mean = mean(losses) if losses else None
    blk.loss_rate_median = median(losses) if losses else None

    # ⑤ 盈亏比：双口径
    if blk.win_ret_mean is not None and blk.loss_rate_mean:
        blk.plr_mean = abs(_safe_div(blk.win_ret_mean, blk.loss_rate_mean) or 0) or None
        blk.plr_raw_mean = _safe_div(blk.win_ret_mean, blk.loss_rate_mean)
    if blk.win_ret_median is not None and blk.loss_rate_median:
        blk.plr_median = abs(_safe_div(blk.win_ret_median, blk.loss_rate_median) or 0) or None
        blk.plr_raw_median = _safe_div(blk.win_ret_median, blk.loss_rate_median)

    # ⑥ 辅助 3 项：σ、有效 N、95%CI
    blk.sigma = stdev(rets)

    if holding_days is None:
        holding_days = _implicit_holding_days(trades)
    blk.n_effective = effective_independent_n(n, holding_days)

    lo, hi = block_bootstrap_ci(
        rets, block=holding_days, rounds=bootstrap_rounds, rng=rng)
    blk.ci_low, blk.ci_high = lo, hi

    # ⑦ 降级标注（§3.10 / Q14）
    blk.degraded = blk.n_effective < MIN_INDEPENDENT_N
    return blk


def _implicit_holding_days(trades: Sequence[Trade]) -> int:
    """从交易自身推断持有期长度（自然日数，中位数）。

    不传 holding_days 时的兜底：用 (退出日 − 买入日) 的中位数。
    取中位数而非均值——个别异常长的区间不该拉长整个块的尺度。
    """
    if not trades:
        return 1
    lens = sorted((t.exit_date - t.buy_date).days for t in trades)
    mid = lens[len(lens) // 2]
    return max(1, mid)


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


def block_bootstrap_ci(values: Sequence[float],
                       block: int,
                       rounds: int = BOOTSTRAP_ROUNDS,
                       level: float = CI_LEVEL,
                       rng: random.Random | None = None
                       ) -> tuple[float | None, float | None]:
    """§3.10 / Q25：**block bootstrap** 置信区间。

    做法：把样本按 `block` 长度切成连续、不重叠的时间块；每次有放回地抽
    若干个块拼成一条伪样本，算其均值；重复 `rounds` 次；取分位数。

    为什么不能逐点抽：相邻交易日买入、同持有期的区间高度重叠（自相关 0.9985），
    逐点抽会把「同一段行情」当成多条独立证据，区间被严重算窄。
    按块抽，块内重叠被完整保留，块间才当独立。

    为什么不能直接算普通 t 区间：同上，标准误被低估约 √252 倍。

    退化情形：
      · 样本少于 1 个块 → 只有 1 个块，区间退化为单点（返回 None, None 并
        由调用方标注「样本不足，无法估区间」）
      · block <= 1 → 退化为 iid bootstrap
    """
    xs = [float(v) for v in values if v is not None]
    n = len(xs)
    if n == 0:
        return None, None
    if block <= 0:
        block = 1

    n_blocks = n // block
    if n_blocks < 2:
        # 只有一块：没有任何可重抽的独立单元，不给区间（宁可不给，不给假区间）
        return None, None

    # 只用前 n_blocks*block 个点，保证块等长（尾部不足一块的丢弃，避免块长漂移）
    blocks = [xs[i * block:(i + 1) * block] for i in range(n_blocks)]

    r = rng or random.Random(20250101)
    means: list[float] = []
    for _ in range(rounds):
        acc: list[float] = []
        for _ in range(n_blocks):
            acc.extend(blocks[r.randrange(n_blocks)])
        means.append(sum(acc) / len(acc))
    means.sort()

    alpha = (1.0 - level) / 2.0
    return _quantile(means, alpha), _quantile(means, 1.0 - alpha)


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
    `mask` 可选，用于 3-（3）的「只取落在最新分位 ±1 个百分点窗内的交易日」。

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
            hd = _implicit_holding_days(sub) if sub else None
            out[(zone, n)] = summarize(
                sub, holding_days=hd, bootstrap_rounds=bootstrap_rounds, rng=rng)
    return out
