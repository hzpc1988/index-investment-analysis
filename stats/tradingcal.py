#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑤ 统计层 · 分市场交易日历 + 自然月对齐

口径来源：架构论证方案.md §3.3 / Q5、§3.4 / Q6、§五（calendar.py 分表 cn/hk/us）

三条定论，本模块逐条落实：

1. **持有期 = 买入日 + 3N 个自然月**（N = 1~12 季度），不是 N×90 天、不是 N×63 交易日。
2. **落点非交易日 → 顺延至下一交易日**。注意是**顺延**不是前推。
3. **成交价 = T+1 日收盘 `cp`**（§3.4 / Q6）。信号在 T 日收盘后产生，
   T 日收盘买入属信息集污染，**不设该对照**。

另外两条：
  · 落点超出数据末尾 → 该 N 记「样本不足」，不参与统计（§3.3）。
  · 交易日历按 market 分表（§五 L521：「cn/hk/us 交易日历与假期各不相同」）。
    本模块不内置假期表，而是**从实际数据反推交易日集合**——指数有行情的那天
    就是交易日。这样既避免维护三套假期表，也天然与数据源一致。
    代价：数据缺口（如停牌日整体缺失）会被当成非交易日。这一点在
    `TradingCalendar.gaps()` 里显式暴露，由报告披露。
"""

from __future__ import annotations

# 说明：本模块原名 `stats/calendar.py`，与 stdlib 的 `calendar` 同名。
#   那是真出过事的：`python3 stats/test_stats.py` 会把 stats/ 放进 sys.path[0]，
#   于是 `import calendar` 导到的是本模块（自己导自己），stdlib 被顶掉。
#   pandas / _strptime 一初始化就崩：
#       AttributeError: module 'calendar' has no attribute 'day_abbr'
#   更阴的是错误出现在**别人的栈**里（pandas 内部），看着像 pandas 坏了。
#   v37 起改名 `tradingcal`，根治；下面的兜底写法保留，防有人再改回同名文件。
#: v78 修：直接 import stdlib calendar。
#:
#: v37 已把本模块改名 `tradingcal.py`，与 stdlib 同名的问题不存在了，
#: 但旧兜底被保留下来：它用 spec_from_file_location 以 `_stdlib_calendar`
#: 为名执行 calendar.py，**没有把模块注册进 sys.modules**。
#: Python 3.12+ 的 calendar.py 使用 `@enum.global_enum`，该装饰器会执行
#: `sys.modules[cls.__module__]`；此时 cls.__module__ == "_stdlib_calendar"，
#: 于是 `KeyError: '_stdlib_calendar'`。
#:
#: 后果：**全新进程直接 import run / python analyze.py 一律崩在 import 阶段**
#: （实测 Python 3.13.1 exit 1）。pytest 里侥幸是绿的，因为 pytest 自己先导入了
#: calendar，测试与真实入口走了两条路径——典型「测试掩盖生产」。
import calendar as _cal
import datetime as dt
from dataclasses import dataclass
from typing import Iterable, Sequence


# ---------------------------------------------------------------- 自然月加减

def add_months(d: dt.date, months: int) -> dt.date:
    """日期 + N 个自然月，**月末夹紧**。

    2024-01-31 + 1 月 → 2024-02-29（不是 3 月 2 日）。
    方案 §3.3 只说「+3N 个自然月」，未定义月末溢出行为；
    夹紧是业界标准做法（Excel EDATE 同此），且不会跳过目标月份。
    """
    y = d.year + (d.month - 1 + months) // 12
    m = (d.month - 1 + months) % 12 + 1
    day = min(d.day, _cal.monthrange(y, m)[1])
    return dt.date(y, m, day)


def quarter_end(d: dt.date) -> dt.date:
    """`d` 所在季度的季末日（3/31、6/30、9/30、12/31）。"""
    m = ((d.month - 1) // 3 + 1) * 3
    return dt.date(d.year, m, _cal.monthrange(d.year, m)[1])


# ---------------------------------------------------------------- 交易日历

@dataclass(frozen=True)
class HoldingTarget:
    """一个 (买入日, N 季度) 的持有期目标。"""

    buy_signal_date: dt.date      # T：信号日（收盘后产生信号）
    buy_trade_date: dt.date | None  # T+1：实际成交日（收盘价成交）
    exit_date: dt.date | None     # 买入日 + 3N 月，已顺延到交易日
    raw_exit_date: dt.date | None # 未顺延的自然月落点（供审计）
    quarters: int
    #: 是否样本充足（成交日与退出日都在数据范围内）
    ok: bool
    #: 不可用原因
    reason: str = ""


class TradingCalendar:
    """由实际行情日期反推的交易日历。

    为什么不用内置假期表：
      · cn/hk/us 三套假期表要维护且会过期；
      · 数据源本身只在交易日返回行情，用它反推最不容易出错；
      · 一旦数据源口径变了，日历自动跟着变，不会脱节。
    """

    def __init__(self, days: Iterable[dt.date]) -> None:
        self.days: list[dt.date] = sorted(set(days))
        self._set = set(self.days)

    # ---------------------------------------------------------- 基本查询

    def __len__(self) -> int:
        return len(self.days)

    @property
    def first(self) -> dt.date | None:
        return self.days[0] if self.days else None

    @property
    def last(self) -> dt.date | None:
        return self.days[-1] if self.days else None

    def is_trading(self, d: dt.date) -> bool:
        return d in self._set

    def next_trading(self, d: dt.date, *, inclusive: bool = True) -> dt.date | None:
        """`d` 当日或之后的第一个交易日；超出范围返回 None（不回绕）。"""
        import bisect

        i = bisect.bisect_left(self.days, d)
        if i >= len(self.days):
            return None
        if not inclusive and self.days[i] == d:
            i += 1
            if i >= len(self.days):
                return None
        return self.days[i]

    def prev_trading(self, d: dt.date, *, inclusive: bool = True) -> dt.date | None:
        import bisect

        i = bisect.bisect_right(self.days, d) - 1
        if not inclusive and i >= 0 and self.days[i] == d:
            i -= 1
        return self.days[i] if i >= 0 else None

    def trading_days_between(self, a: dt.date, b: dt.date) -> int:
        """闭区间 [a, b] 内的交易日数。"""
        import bisect

        return bisect.bisect_right(self.days, b) - bisect.bisect_left(self.days, a)

    # ---------------------------------------------------------- 持有期

    def buy_trade_date(self, signal_date: dt.date) -> dt.date | None:
        """§3.4 / Q6：信号日 T → **T+1 交易日**（严格晚于 T，哪怕 T 不是交易日）。

        `inclusive=False` 保证「T+1」不是「T 或之后」，避免信号日当天的
        收盘价被误用为成交价（那是信息集污染）。
        """
        return self.next_trading(signal_date + dt.timedelta(days=1), inclusive=True)

    def holding_exit(self, buy_date: dt.date, quarters: int) -> tuple[dt.date, dt.date] | None:
        """§3.3 / Q5：买入日 + 3N 个自然月 → 顺延到交易日。

        返回 (自然月落点, 顺延后交易日)；超出数据范围返回 None。
        """
        raw = add_months(buy_date, 3 * quarters)
        landed = self.next_trading(raw, inclusive=True)
        if landed is None:
            return None
        return raw, landed

    def holding_targets(self, signal_date: dt.date, max_quarters: int = 12
                        ) -> list[HoldingTarget]:
        """给定信号日，算出 N=1..12 的全部持有期目标（含不可用原因）。"""
        t1 = self.buy_trade_date(signal_date)
        if t1 is None:
            return [HoldingTarget(signal_date, None, None, None, n, False,
                                  "信号日之后无交易日（超出数据末尾）")
                    for n in range(1, max_quarters + 1)]

        out: list[HoldingTarget] = []
        for n in range(1, max_quarters + 1):
            raw = add_months(t1, 3 * n)
            landed = self.next_trading(raw, inclusive=True)
            if landed is None:
                out.append(HoldingTarget(signal_date, t1, None, raw, n, False,
                                         f"持有 {n} 季的落点 {raw} 超出数据末尾 {self.last}"))
            else:
                out.append(HoldingTarget(signal_date, t1, landed, raw, n, True))
        return out

    def quarter_labels(self, max_quarters: int = 12) -> list[str]:
        return [f"{n}季度" for n in range(1, max_quarters + 1)]

    # ---------------------------------------------------------- 质量披露

    def gaps(self, min_days: int = 10) -> list[tuple[dt.date, dt.date, int]]:
        """找出相邻交易日间隔 ≥ `min_days` 自然日的位置。

        春节/国庆长假是正常的；但缺口过长可能是数据丢失。报告须披露，
        否则「日历不全」会被当成「那天不是交易日」而静默影响持有期对齐。
        """
        out: list[tuple[dt.date, dt.date, int]] = []
        for a, b in zip(self.days, self.days[1:]):
            gap = (b - a).days
            if gap >= min_days:
                out.append((a, b, gap))
        return out


# ---------------------------------------------------------------- 频率对齐（供 3-5 相关性）

FREQ_DAILY = "日"
FREQ_WEEKLY = "周"
FREQ_MONTHLY = "月"
FREQ_QUARTERLY = "季"
FREQUENCIES = (FREQ_DAILY, FREQ_WEEKLY, FREQ_MONTHLY, FREQ_QUARTERLY)

#: §3.9：变化率相关性的 Newey-West 滞后阶 = 该频率下「一次持有期」的长度
#: 日频 ≈ 252（1 年交易日）、周 ≈ 52、月 ≈ 12、季 ≈ 1
NW_LAGS = {FREQ_DAILY: 252, FREQ_WEEKLY: 52, FREQ_MONTHLY: 12, FREQ_QUARTERLY: 1}


def resample_last(days: Sequence[dt.date], freq: str) -> list[dt.date]:
    """把交易日序列降采样到 日/周/月/季，**取每期最后一个交易日**。

    取期末而非期初：期末价是当期信息的完整汇总，期末买入最贴近
    「按当期收盘可得信息决策」。这也与 §3.4「T 日收盘后产生信号」一致。
    """
    if freq == FREQ_DAILY:
        return list(days)

    def key(d: dt.date):
        if freq == FREQ_WEEKLY:
            iso = d.isocalendar()
            return (iso[0], iso[1])
        if freq == FREQ_MONTHLY:
            return (d.year, d.month)
        if freq == FREQ_QUARTERLY:
            return (d.year, (d.month - 1) // 3 + 1)
        raise ValueError(f"未知频率：{freq!r}；可选 {FREQUENCIES}")

    out: list[dt.date] = []
    last_key = None
    for d in sorted(days):
        k = key(d)
        if k != last_key:
            out.append(d)
            last_key = k
        else:
            out[-1] = d
    return out


def effective_independent_n(nominal: int, holding_days: int) -> int:
    """**已废弃 · 不要在新代码里调用**。保留仅为兼容旧测试与历史对照。

    ⚠️ v44 之前这里返回 `nominal / holding_days`，即「不重叠块数」。
    它被当成「有效独立样本数」写进了报告，是**错的**：

      · §3.10 原文的定义是「真正互相独立的只有**不重叠的年份数**那么多个」，
        正文三次出现「有效独立 ≈ 年数」，输出要求给的例子就是 `4545 / 18`
        表示「4545 个样本 / 18 年」——**分母是年数，不是块数**。
      · `n / H` 在**样本连续铺开**的前提下数值上贴近年数（4545/252 ≈ 18），
        所以连续主表（五档 × 12 期）里看不出问题。
      · 一旦样本**稀疏**（买入区间那种只落在若干孤立交易日上的子集），
        `n / H` 会塌成 1~2，而真实覆盖仍横跨二十年。此时它不再近似年数，
        而是变成「这堆样本能切出几个满块」——一个与「有多少独立证据」无关的量。

    正确实现见 `effective_independent_n_from_span()`：**按样本首尾日期算覆盖年数**。
    """
    if holding_days <= 0:
        return nominal
    return max(1, int(round(nominal / holding_days)))


def effective_independent_n_from_span(first: dt.date | None,
                                      last: dt.date | None,
                                      holding_days: int) -> int:
    """有效独立样本数 = **样本覆盖的年数**（§3.10 原文定义）。

    方案 §3.10：「真正互相独立的只有『不重叠的年份数』那么多个」，
    表格里「有效样本」一栏写的是「有效独立 ≈ 年数（如 18）」。

    所以口径是：**被样本覆盖的时间跨度里，能放下几个不重叠的持有期**。
    稀疏样本同样适用——08 年有 3 天、17 年有 15 天，覆盖跨度仍是 20 年，
    有效独立就该是 20 量级，而不是「98 / 61 ≈ 2」。

    与旧 `nominal / holding_days` 的关系：样本连续铺开时两者几乎相等
    （这正是旧口径多年没被发现的原因）；样本稀疏时旧口径严重低估。

    `holding_days` 是该格的持有期长度（**交易日**，与样本序列同单位），
    `first`/`last` 是首个/末个**信号日**。

    ⚠️ 单位必须统一。v44 第一版写错过一次：那边用**自然日**跨度直接除
    `holding_days`（交易日），实测沪深300 1 季格算出「跨 78 年」——
    数据本身只有 21 年。自然日跨度必须先折成交易日再除。

    ⚠️ 为什么用信号日跨度而不是「买入日→卖出日」跨度：
    信号日跨度 = 可下单的机会窗口；买入日跨度会因 T+1 与顺延而整体右移，
    在样本极小时会凭空多算一个持有期。
    """
    if first is None or last is None or holding_days <= 0:
        return 1
    span_cal = (last - first).days
    if span_cal <= 0:
        return 1
    # 自然日 → 交易日（E10：年均 242.95 交易日），再与持有期交易日数相比
    span_steps = span_cal * 242.95 / 365.0
    return max(1, int(round(span_steps / holding_days)))
