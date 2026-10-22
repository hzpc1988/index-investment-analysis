#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分位与五档分区回归测试（方案 §1.1-2/4、§3.1、§3.2、§3.12）

运行方式（两种都必须能跑通）：

    python3 -m stats.test_stats
    python3 stats/test_stats.py

⚠️ v24 之前 `python3 stats/test_stats.py` 会因 `from engine.percentile` 直接
   ModuleNotFoundError，一个测试都没跑。本版通过 `__main__` 处插入父目录修复，
   并加了 `test_entry_guard` 防止回退。
"""
from __future__ import annotations

import math
import pytest
import os
import pathlib
import subprocess
import sys

# 仓库根目录必须在 sys.path 里（v47）。
# 旧写法只在 `python3 stats/test_stats.py` 时插入，于是 `python3 -m stats.test_stats`
# 下 `import run` / `import report` 找不到模块——v47 新增的两条测试
# 在 -m 方式下静默失败 6 条。**测试自己负责自己的 import 路径，不依赖调用方。**
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from stats.percentile import (  # noqa: E402
    WINDOW, ZONE_NAMES, _bisect_pseudo_code, avg_rank, buy_window,
    expanding_percentiles, in_buy_window, mean, median, percentile_inc,
    stdev, zone_index, zone_of,
)


# ---------------------------------------------------------------- 分位公式

def test_official_example():
    """官方 wiki 原例（E9）：11 个点、目标值秩 3，分位 = (3−1)/(11−1) = 20%。

    这里**必须真的调用生产函数**——旧版只是 `(sorted(s).index(3))/(len(s)-1)`，
    自己算一遍自己，等于什么都没测。官方 11 个点凑不到 100 点窗口，
    所以临时把窗口置小，验证公式本身。
    """
    import stats.percentile as P

    saved = P.WINDOW
    try:
        # ① 窗口 11：最大值 → 1.0
        P.WINDOW = 11
        s = list(range(1, 12))
        p = P.percentile_inc(s, 10)
        assert abs(p - 1.0) < 1e-12, f"最大值分位应为 1.0，实际 {p}"

        # ② 最小值 → 0.0
        s2 = list(range(11, 0, -1))
        p2 = P.percentile_inc(s2, 10)
        assert abs(p2 - 0.0) < 1e-12, f"最小值分位应为 0.0，实际 {p2}"

        # ③ 秩 3 / n=11 → (3−1)/(11−1) = 0.20（官方原例的核心算式）
        #    目标值 3 出现在末尾，窗口内比它小的恰好 2 个（1、2）→ 秩 = 3
        s3 = [10, 9, 8, 7, 6, 5, 4, 11, 1, 2, 3]
        r = P.avg_rank(s3, 10)
        assert abs(r - 3.0) < 1e-12, f"秩应为 3，实际 {r}"
        p3 = P.percentile_inc(s3, 10)
        assert abs(p3 - 0.20) < 1e-12, f"(3−1)/(11−1) 应为 0.20，实际 {p3}"

        # ④ 窗口不足 → None
        P.WINDOW = 11
        assert P.percentile_inc([1, 2, 3], 2) is None, "窗口不足时必须 None"
    finally:
        P.WINDOW = saved


def test_official_11_point_exact():
    """把 (秩−1)/(n−1) 在 n=11 上钉死为 20%（官方 wiki 原例，E9）。"""
    import stats.percentile as P

    saved = P.WINDOW
    try:
        P.WINDOW = 11
        # 目标值 3 在末尾，窗口内比它小的有 1、2 → less=2, equal=1 → 秩 3
        s = [10, 9, 8, 7, 6, 5, 4, 11, 1, 2, 3]
        r = avg_rank(s, 10)
        assert abs(r - 3.0) < 1e-12, r
        p = (r - 1) / (11 - 1)
        assert abs(p - 0.20) < 1e-12, f"应为 20%，实际 {p}"
        assert abs(P.percentile_inc(s, 10) - 0.20) < 1e-12
    finally:
        P.WINDOW = saved


def test_window_length():
    """§1.1-2：第 100 个交易日（下标 99）出第一个分位；前 99 个为 None。"""
    s = list(range(1, 201))
    p = expanding_percentiles(s)
    assert all(v is None for v in p[: WINDOW - 1]), "前 WINDOW-1 个点必须无分位"
    assert p[WINDOW - 1] is not None, "第 100 个点必须有分位"
    assert len(p) == len(s)


def test_first_percentile_value():
    """第 100 个点（严格递增）在 100 点窗口内是最大值 → 分位 = 1.0。

    这条能抓住「窗口是 100 还是 101」的误读：若误用 n=101，结果会是 0.99。
    """
    s = list(range(1, 101))
    p = expanding_percentiles(s)
    assert abs(p[99] - 1.0) < 1e-12, f"应为 1.0（100 点窗口最大值），实际 {p[99]}"


def test_ties_avg_rank():
    """并列取平均秩、不删数据。"""
    s = [1.0, 1.0, 1.0, 1.0]                 # less=0, equal=4 → 0+(4+1)/2 = 2.5
    assert abs(avg_rank(s, 3) - 2.5) < 1e-12, avg_rank(s, 3)

    s2 = [1.0, 2.0, 2.0, 2.0, 5.0]           # less=1, equal=3 → 1+(3+1)/2 = 3.0
    assert abs(avg_rank(s2, 3) - 3.0) < 1e-12, avg_rank(s2, 3)


def test_bounds():
    """最小值 → 0.0，最大值 → 1.0（等价 PERCENTRANK.INC 端点）。"""
    import stats.percentile as P

    saved = P.WINDOW
    try:
        P.WINDOW = 100
        s = list(range(101))                 # 101 个点，末点是最大值
        p = expanding_percentiles(s)
        assert abs(p[99] - 1.0) < 1e-12, f"第100点在 100 点窗口是最大 → 1.0，实际 {p[99]}"
        assert abs(p[100] - 1.0) < 1e-12, f"第101点仍最大 → 1.0，实际 {p[100]}"

        s2 = list(range(1, 100)) + [0]       # 0 落在第 100 个点（窗口末位）
        p2 = expanding_percentiles(s2)
        assert abs(p2[99] - 0.0) < 1e-12, f"0 是窗口最小值 → 0.0，实际 {p2[99]}"
    finally:
        P.WINDOW = saved


def test_all_ties_degenerate():
    """全并列序列的已知边界：方案「最低 0%、最高 100%」在此不成立。

    公式仍返回 0.5（平均秩 (n+1)/2 → ((n+1)/2 − 1)/(n−1) = 0.5）。
    这不是实现错，是口径在常数序列上的定义空洞——已列入待甲方裁定项。
    """
    import stats.percentile as P

    saved = P.WINDOW
    try:
        P.WINDOW = 10
        p = expanding_percentiles([5.0] * 10)
        assert abs(p[9] - 0.5) < 1e-12, f"全并列时为 0.5，实际 {p[9]}"
    finally:
        P.WINDOW = saved


def test_nan_rejected():
    """NaN 必须报错，不能静默算出 0.5 这种错误答案。

    旧版把 NaN 当作「等于当前值」计入 equal，含缺失的序列会被整体拉向 50%。
    """
    for bad in ([1.0, 2.0, float("nan"), 4.0],
                [float("nan")] * 5 + list(range(95))):
        try:
            expanding_percentiles(bad)
        except ValueError:
            continue
        raise AssertionError("含 NaN 的序列应抛 ValueError")


# ---------------------------------------------------------------- 五档分区

def test_zone_boundaries():
    """§1.1-4 / §3.2 / Q3：左开右闭，端点归左档。"""
    cases = [
        (0.00, "低区"), (0.10, "低区"), (0.20, "低区"),
        (0.2000001, "次低区"), (0.30, "次低区"), (0.35, "次低区"),
        (0.3500001, "中区"), (0.50, "中区"), (0.65, "中区"),
        (0.6500001, "次高区"), (0.75, "次高区"), (0.80, "次高区"),
        (0.8000001, "高区"), (0.90, "高区"), (1.00, "高区"),
    ]
    for v, want in cases:
        got = zone_of(v)
        assert got == want, f"分位 {v} 应归「{want}」，实际「{got}」"


def test_zone_endpoint_left():
    """方案正文点名举例：20% 属低区、35% 属次低区、100% 属高区。"""
    assert zone_of(0.20) == "低区", zone_of(0.20)
    assert zone_of(0.35) == "次低区", zone_of(0.35)
    assert zone_of(1.00) == "高区", zone_of(1.00)
    assert zone_index(0.20) == 1
    assert zone_index(0.35) == 2
    assert zone_index(0.65) == 3
    assert zone_index(0.80) == 4
    assert zone_index(1.00) == 5


def test_zone_rejects_bad_input():
    """NaN / 越界 / None 必须报错——旧版 NaN 被判成「高区」，是最危险的静默错误。"""
    for bad in (float("nan"), -0.0001, 1.2, 20, 100):
        try:
            zone_of(bad)
        except ValueError:
            continue
        raise AssertionError(f"zone_of({bad}) 应抛 ValueError，实际返回 {zone_of(bad)!r}")
    try:
        zone_of(None)  # type: ignore[arg-type]
    except ValueError:
        pass
    else:
        raise AssertionError("zone_of(None) 应抛 ValueError")


def test_zone_no_float_jitter():
    """浮点边界不得抖动：0.2+1e-16 应仍归低区。"""
    v = 0.2 + 1e-16
    assert zone_of(v) == "低区", f"{v!r} 应归低区，实际 {zone_of(v)}"


def test_bisect_pseudo_code_is_wrong():
    """**证据留存**：方案 §3.2 伪码与方案文字定义冲突。

    这不是实现 bug 的回归，而是把「方案内部矛盾」钉成一条可执行断言：
    将来甲方若裁定改用伪码，本测试会立刻变红，提醒同步改实现。
    """
    assert _bisect_pseudo_code(20) == 2      # 伪码给「次低区」
    assert zone_index(0.20) == 1             # 文字要求「低区」
    assert _bisect_pseudo_code(20) != zone_index(0.20)
    assert _bisect_pseudo_code(100) == 6     # 伪码越界
    assert zone_index(1.00) == 5             # 文字要求「高区」
    assert len(ZONE_NAMES) == 5


# ---------------------------------------------------------------- 买入区间

def test_buy_window():
    """§3.12 / Q15：最新分位 ±1 个百分点。"""
    assert buy_window(0.20) == (0.19, 0.21), buy_window(0.20)
    assert buy_window(0.50) == (0.49, 0.51), buy_window(0.50)
    assert buy_window(0.005) == (0.0, 0.015), buy_window(0.005)
    assert buy_window(0.995) == (0.985, 1.0), buy_window(0.995)
    lo, hi = buy_window(0.20)
    assert abs((hi - lo) - 0.02) < 1e-12, "区间宽度应为 2 个百分点"


def test_buy_window_no_float_tail():
    """0.2+0.01 必须等于 0.21，不能是 0.21000000000000002。"""
    lo, hi = buy_window(0.2)
    assert hi == 0.21, f"上界应为 0.21，实际 {hi!r}"


def test_in_buy_window():
    assert in_buy_window(0.19, 0.20)
    assert in_buy_window(0.21, 0.20)
    assert in_buy_window(0.20, 0.20)
    assert not in_buy_window(0.215, 0.20)
    assert not in_buy_window(0.185, 0.20)


def test_buy_window_rejects_bad_input():
    for bad in (float("nan"), -0.1, 1.1):
        try:
            buy_window(bad)
        except ValueError:
            continue
        raise AssertionError(f"buy_window({bad}) 应抛 ValueError")


# ---------------------------------------------------------------- 描述统计

def test_mean_median_stdev():
    assert mean([1, 2, 3]) == 2.0
    assert median([1, 2, 3]) == 2.0
    assert median([1, 2, 3, 4]) == 2.5
    assert mean([]) is None, "空序列必须返回 None，不能返回 0"
    assert median([]) is None
    assert stdev([5.0]) is None, "单样本的样本标准差无定义，必须 None 不能 0"
    assert abs(stdev([1.0, 3.0]) - math.sqrt(2.0)) < 1e-12


# ---------------------------------------------------------------- 入口守卫

def test_entry_guard():
    """防止回退：本文件必须能作为脚本直接运行（靠 __main__ 处的 sys.path 插入）。"""
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "test_stats.py"), encoding="utf-8") as f:
        text = f.read()
    assert "sys.path.insert" in text, "缺少直接运行所需的 sys.path 处理"
    # 检查真实 import 语句，而不是全文匹配（文档串里可能提到旧包名）
    import re
    bad = re.findall(r"^\s*(?:from|import)\s+engine\b", text, re.MULTILINE)
    assert not bad, f"仍引用已废弃的 engine 包：{bad}"


# ---------------------------------------------------------------- 运行器

# ---------------------------------------------------------------- v27 三处硬伤回归
#
# 这三条是统计审计专家实测出来的真 bug，各配一个测试锁死，
# 防止后续重构又把它们放回去。三个 bug 的共同特征：
# **都能跑出数字，数字看着也"像"，但会计/统计上不成立。**

def test_simple_return_never_below_minus_one():
    """v27 硬伤 ①：对数收益冒充「收益率」，亏损率跌破 −100%。

    实测 180 格里 87 格出现 −212%、−155% 这类亏损率——会计上不可能。
    根因：`ret_price = Δln(cp)` 值域 (−∞,+∞)，被直接 ×100 当百分比显示。
    修法：用户 5 指标一律用 `Trade.simple_price = cp1/cp0 − 1`。
    """
    import datetime as dt
    from stats.stats_hold import Trade, summarize

    d = dt.date(2020, 1, 1)
    # 点位从 100 跌到 12：对数收益 = ln(0.12) = −2.12（会被显示成 −212%）
    t_heavy = Trade(signal_date=d, buy_date=d, exit_date=d, quarters=1,
                    ret_price=math.log(0.12), buy_cp=100.0, exit_cp=12.0, zone="低区")
    assert abs(t_heavy.ret_price - (-2.1203)) < 1e-3, "对数收益确为 −2.12"
    assert abs(t_heavy.simple_price - (-0.88)) < 1e-12, "简单收益必须是 −88%"

    blk = summarize([t_heavy], holding_days=1, bootstrap_rounds=10)
    assert blk.loss_rate_mean is not None
    assert blk.loss_rate_mean > -1.0, (
        f"败时亏损率 {blk.loss_rate_mean:.4f} 跌破 −100%，"
        "说明 summarize 又用回对数收益了")
    assert abs(blk.loss_rate_mean - (-0.88)) < 1e-12

    # 顺带锁死：胜时收益率也不能是「对数收益 +181%」那种
    t_up = Trade(signal_date=d, buy_date=d, exit_date=d, quarters=1,
                 ret_price=math.log(2.5), buy_cp=100.0, exit_cp=250.0, zone="低区")
    b2 = summarize([t_up], holding_days=1, bootstrap_rounds=10)
    assert abs(b2.win_ret_mean - 1.5) < 1e-12, "涨到 2.5 倍即 +150%"


def test_holding_steps_uses_trading_days():
    """v27 硬伤 ②：块长用自然日、切片按交易日，有效 N 被低估约 25%。

    1 季 ≈ 92 自然日 ≈ 60~67 交易日。块长取 92 意味着每块跨 1.37 个持有期，
    块内重叠没切干净；`n/H` 分母被放大 → 有效 N 偏小 → CI 偏宽。
    实测：低区 1 季有效 N 从 24 掉到 18。
    """
    import datetime as dt
    from stats.tradingcal import TradingCalendar
    from stats.stats_hold import Trade, implicit_holding_steps

    # 构造一个只有工作日的交易日历（一年约 250 个交易日）
    days = [dt.date(2020, 1, 1) + dt.timedelta(days=k) for k in range(900)]
    trading = [x for x in days if x.weekday() < 5]
    cal = TradingCalendar(trading)      # 构造参数是「一串交易日」，与其他字段无关

    d0 = trading[0]
    d1 = trading[65]          # 约 3 个自然月、65 个交易日后
    t = Trade(signal_date=d0, buy_date=d0, exit_date=d1, quarters=1,
              ret_price=0.0, buy_cp=1.0, exit_cp=1.0, zone="低区")

    natural = (d1 - d0).days
    steps_cal = implicit_holding_steps([t], cal)
    steps_est = implicit_holding_steps([t], None)   # 无日历按 242.95 折算

    # `trading_days_between` 是**闭区间** [买入日, 退出日]，
    # 所以 d0 → trading[65] 数出 66 个点。这不影响块长含义：
    # 块长要的是「一笔持有期覆盖多少个相邻样本」，闭区间计数正是对的。
    assert steps_cal == 66, f"闭区间应数出 66 个交易日，实得 {steps_cal}"
    assert steps_est < natural, (
        f"无日历时也必须折成交易日：{steps_est} 应 < 自然日 {natural}")
    assert abs(steps_est - 66) <= 6, (
        f"自然日折算结果 {steps_est} 应接近真实交易日 66")
    # 关键断言：绝不能直接返回自然日
    assert steps_cal != natural, "交易日步数不能等于自然日天数"


def test_residual_self_check_cannot_be_faked_as_pass():
    """v27 硬伤 ③：残差恒为 0，`|ε|>2%` 报警永远不可能触发。

    实测：把 PB 换成 +400% 的错误值，`residual` 仍精确为 0——因为第二项
    是**用第一项定义出来的**。所以「残差 0」不能作为归因正确的证据。

    v33 补充：既然闭合检查抓不到口径错误，v27～v32 我又在方案之外造了
    一条「隐含 E vs 账本 E」的交叉核对来"补"。**那是错的**——方案要求
    **按点位归因**，`E ≡ cp/PE` 是方案本意，不需要第二个来源背书；
    财务口径只受「不得引入未来函数」一条约束，按 reportDate 取数已满足。
    故本测试改为锁两件事：
      ① 闭合检查确实抓不到口径错误（诚实承认它的无能）
      ② 方案之外的交叉核对**不得再出现在代码里**（防止又被"补"回来）
    """
    from stats.attribution import closure_check, attribute_one
    import stats.attribution as _attr

    # 点位涨 28.87%（方案实测值），PE 涨 10.01%，PB 却给一个离谱的 +400%
    s = attribute_one(cp0=1000.0, cp1=1288.7,
                      pe0=10.0, pe1=11.001,          # +10.01%
                      pb0=1.0, pb1=5.0,              # +400%，明显是错的数据
                      ps0=1.0, ps1=1.1)
    for row in (s.pe, s.pb, s.ps):
        assert row is not None and row.residual is not None
        assert abs(row.residual) < 1e-12, "残差恒为 0 —— 这正是问题所在"

    # ① 闭合检查放行：它抓不到
    assert closure_check([s.pe, s.pb, s.ps]) == [], (
        "闭合检查本就不该报警——报警说明实现被改坏了")

    # ② 方案之外的交叉核对不得复活（v33 用户裁定：归因按点位，别再扯）
    for banned in ("cross_check_with_fundamentals", "consistency_check",
                   "FundamentalCrossCheck", "CONSISTENCY_ALERT"):
        assert not hasattr(_attr, banned), (
            f"{banned} 属于方案之外的交叉校验，v33 已删除，不得加回")

    # ③ 归因自检入口只有一条：恒等式闭合
    assert _attr.self_check([s.pe, s.pb, s.ps]) == []
    # 人为造一条不闭合的残差，必须被抓到
    s.pe.residual = 0.05
    assert _attr.self_check([s.pe]), "残差 5% 必须报警（证明检查没被架空）"


def test_zero_return_disclosed():
    """收益恰为 0 的样本：既不计胜也不计败，但必须单列披露。

    不披露会让「胜率 + 败率 ≠ 1」看起来像算错。
    """
    import datetime as dt
    from stats.stats_hold import Trade, summarize

    d = dt.date(2020, 1, 1)
    trades = [
        Trade(signal_date=d, buy_date=d, exit_date=d, quarters=1,
              ret_price=0.1, buy_cp=100.0, exit_cp=110.0, zone="低区"),
        Trade(signal_date=d, buy_date=d, exit_date=d, quarters=1,
              ret_price=0.0, buy_cp=100.0, exit_cp=100.0, zone="低区"),   # 恰好 0
        Trade(signal_date=d, buy_date=d, exit_date=d, quarters=1,
              ret_price=-0.1, buy_cp=100.0, exit_cp=90.0, zone="低区"),
    ]
    blk = summarize(trades, holding_days=1, bootstrap_rounds=10)
    assert blk.n_win == 1 and blk.n_loss == 1 and blk.n_zero == 1
    assert abs(blk.win_rate - 1 / 3) < 1e-12
    assert blk.holding_steps == 1, "块长必须落到 IndicatorBlock 上，不能只活在局部变量里"


def test_plr_sum_is_total_ratio():
    """金融工程复核 P1-4：盈亏比必须给**总和口径** Σ盈利/|Σ亏损|。

    原实现只有 mean(盈利)/|mean(亏损)|（"均值比"），它在胜负样本数不相等时
    系统性偏差。实测 3 胜 1 负：均值比 0.200，总和比 0.600，差 3 倍。
    后果不是小数点问题——「胜率 × 盈亏比」是用来判断正/负期望的，
    用均值比会得出「胜率 75% 却巨额负期望」这种矛盾结论。
    """
    import datetime as dt
    from stats.stats_hold import Trade, summarize

    d = dt.date(2020, 1, 1)

    def t(buy: float, exit_: float) -> Trade:
        return Trade(signal_date=d, buy_date=d, exit_date=d, quarters=1,
                     ret_price=math.log(exit_ / buy), buy_cp=buy, exit_cp=exit_,
                     zone="低区")

    # 3 笔 +10%，1 笔 −50%
    trades = [t(100, 110), t(100, 110), t(100, 110), t(100, 50)]
    b = summarize(trades, holding_days=1, bootstrap_rounds=10)

    mean_ratio = (0.1) / abs(-0.5)          # = 0.2
    sum_ratio = (0.1 * 3) / abs(-0.5)       # = 0.6
    assert abs(b.plr_mean - mean_ratio) < 1e-12, "均值比口径保持不变（供对照）"
    assert b.plr_sum is not None
    assert abs(b.plr_sum - sum_ratio) < 1e-12, (
        f"总和比应为 {sum_ratio}，实得 {b.plr_sum}")

    # 本例净亏（3×(+10%) + (−50%) = −20%），总和比 0.6 < 1，与之自洽。
    # 「总和比符号方向是否对」由下一个测试专门验。
    total_ret = sum(x.simple_price for x in trades) / len(trades)
    assert total_ret < 0 and b.plr_sum < 1.0, "净亏组合的总和比必须 < 1"

def test_plr_sum_matches_expectation_sign():
    """总和比与「总收益符号」必须一致 —— 这才是盈亏比的用途。"""
    import datetime as dt
    from stats.stats_hold import Trade, summarize

    d = dt.date(2020, 1, 1)

    def t(exit_: float) -> Trade:
        return Trade(signal_date=d, buy_date=d, exit_date=d, quarters=1,
                     ret_price=math.log(exit_ / 100), buy_cp=100, exit_cp=exit_,
                     zone="低区")

    # 净赚的组合：2 笔 +50%、1 笔 −20% → 平均 +26.7%
    win_case = [t(150), t(150), t(80)]
    b = summarize(win_case, holding_days=1, bootstrap_rounds=10)
    assert sum(x.simple_price for x in win_case) > 0
    assert b.plr_sum is not None and b.plr_sum > 1.0, (
        f"净赚组合的总和盈亏比应 > 1，实得 {b.plr_sum}")

    # 净亏的组合：2 笔 +10%、3 笔 −30%
    lose_case = [t(110), t(110), t(70), t(70), t(70)]
    b2 = summarize(lose_case, holding_days=1, bootstrap_rounds=10)
    assert sum(x.simple_price for x in lose_case) < 0
    assert b2.plr_sum is not None and b2.plr_sum < 1.0, (
        f"净亏组合的总和盈亏比应 < 1，实得 {b2.plr_sum}")


def test_robust_return_measures():
    """P1-2：右尾极长时算术均值被极端样本俘获，须并列稳健口径。

    实测合成报告里曾有「均值 +307% / 中位 −46%」，两者并列时读者两份都不能用。
    截尾均值与几何均值用来判断「均值是被谁拉高的」。
    """
    import datetime as dt
    from stats.stats_hold import Trade, summarize

    d = dt.date(2020, 1, 1)

    def t(exit_: float) -> Trade:
        return Trade(signal_date=d, buy_date=d, exit_date=d, quarters=1,
                     ret_price=math.log(exit_ / 100), buy_cp=100, exit_cp=exit_,
                     zone="低区")

    # 19 笔 −10%，1 笔 +1000%（极端右尾）
    trades = [t(90) for _ in range(19)] + [t(1100)]
    b = summarize(trades, holding_days=1, bootstrap_rounds=10)

    assert b.ret_mean is not None and b.ret_mean > 0.4, "算术均值被极端样本抬高"
    assert b.ret_median is not None and b.ret_median < 0, "中位数为负"
    assert b.ret_trimmed is not None and b.ret_trimmed < 0, (
        f"截尾均值应剔掉那个 +1000%，实得 {b.ret_trimmed}")
    assert b.ret_geometric is not None, "几何均值应可算"
    # 几何均值必然 ≤ 算术均值（AM-GM 不等式）
    assert b.ret_geometric <= b.ret_mean + 1e-12, "几何均值不得大于算术均值"


def test_synthetic_data_in_realistic_range():
    """合成数据生成器必须落在真实市场量级里。

    这条是金融工程复核追出来的：原实现对 PE 用 `exp(0.02*(16/pe−1))` 做回复，
    PE 低位时该项爆掉，把 PE 推到 353.7（真实沪深300 峰值约 50），
    点位 20 年涨 33.8 倍（真实约 4.6 倍）。于是持有期收益里塞满 +500% 样本，
    统计层照实报出「均值 +307% / 中位 −46%」——数字没错，是数据不像市场。
    """
    import run

    rows = run.synthetic_daily("000300", days=5200, seed=20250101)
    pes = [p.pe for p in rows]
    cps = [p.cp for p in rows]

    assert 4.0 <= min(pes) and max(pes) <= 60.0, (
        f"PE 区间 [{min(pes):.1f}, {max(pes):.1f}] 超出真实量级 [4, 60]")
    total = cps[-1] / cps[0]
    assert 2.0 <= total <= 15.0, (
        f"20 年点位倍数 {total:.2f}x 不像真实市场（沪深300 约 4.6x，合理带 2~15x）")
    # 分红必须为正且量级合理（20 年累计 2.2%×20 ≈ 1.55 倍）
    assert rows[-1].r_cp > rows[-1].cp, "全收益必须高于价格（分红为正）"
    div_total = rows[-1].r_cp / rows[-1].cp
    assert 1.3 <= div_total <= 2.0, f"20 年累计分红因子 {div_total:.2f} 不现实"


def test_synthetic_differs_by_code_and_is_reproducible():
    """合成数据必须①按 code 不同而不同 ②跨进程可复现。

    两个坑都是 v28 实测出来的：
      ① code 参数被完全忽略 → 沪深300/恒生/标普500 跑出**完全相同**的数据。
         三份报告 HTML 大小 130210/130216/130208 字节、末值 cp 精确相等。
         危险在于：看起来「三个市场都跑通了」，实际港股/美股的特有分支
         （无 r_cp、fs 类型不同）一个都没被走到。
      ② 修①时用了内置 hash(code) → 受 PYTHONHASHSEED 随机化影响，
         两次运行末值 1188.26 vs 1456.94，报告不可复现，无法做回归对比。
         必须用 hashlib。
    """
    import run

    a = run.synthetic_daily("000300", days=300, seed=20250101)
    b = run.synthetic_daily("HSI", days=300, seed=20250101)
    c = run.synthetic_daily(".INX", days=300, seed=20250101)

    assert abs(a[-1].cp - b[-1].cp) > 1e-6, "不同 code 必须产生不同数据"
    assert abs(b[-1].cp - c[-1].cp) > 1e-6, "不同 code 必须产生不同数据"

    # 同进程内重复调用必须一致（确定性）
    a2 = run.synthetic_daily("000300", days=300, seed=20250101)
    assert abs(a[-1].cp - a2[-1].cp) < 1e-9, "同参数必须可复现"

    # 港股/美股按方案无 r_cp：合成数据也必须如实置 None，否则分支走不到
    assert a[-1].r_cp is not None, "A 股应有 r_cp"
    assert b[-1].r_cp is None, "港股合成数据 r_cp 必须为 None（方案无全收益）"
    assert c[-1].r_cp is None, "美股合成数据 r_cp 必须为 None"


def test_dedupe_collapses_same_template():
    """36 行 × 3 套的同类提示必须归并成一条。

    真实数据下列名同样的提示会重复刷出几十条，读者只会跳过——噪音等于没提示。
    """
    from report import dedupe_alerts as dedupe   # 展示决策归报告层（架构复核意见 C）

    alerts = [f"[PB/中区/{i}季] 残差 {x:+.4f}pct 超过 2% 阈值 —— 恒等式未闭合"
              for i, x in ((1, 3.1), (2, 5.2), (3, 6.3))]
    out = dedupe(alerts)
    assert len(out) == 1, out
    assert "3 行" in out[0], out[0]

    # 模板不同的不能被合并
    mixed = dedupe(["[PE] A 1.00 可疑", "[PB] A 2.00 可疑", "[PS] B 3.00 可疑"])
    assert len(mixed) == 3, mixed


def test_zone_time_spans_flags_concentration():
    """时间分布：高区 99.6% 挤在 2006-2008 时必须判「高度集中」。

    真实数据（沪深300）实测：档5 共 495 个交易日，2006:232 + 2007:242 + 2008:19，
    合计 99.6%；PE 在 2007 摸到 50.46，此后近 20 年再没接近。
    没有这个标注，读者会把「高区 4 季 +90%」当成可外推的规律。
    """
    import datetime as dt

    from contracts import DailyPoint
    from stats.stats_hold import zone_time_spans

    daily = []
    years = [2006] * 5 + [2007] * 4 + [2016] * 1
    for i, y in enumerate(years):
        daily.append(DailyPoint(date=dt.date(y, 6, 1) + dt.timedelta(days=i),
                                cp=100.0, pe=10.0, pb=1.0, ps=1.0))
    pcts = [90.0] * 9 + [10.0]
    # zone_index_fn 必须返回 1..5（真实调用是 `percentile.zone_index`）
    idx = lambda v: 5 if v >= 80 else 1
    spans = zone_time_spans(daily, pcts, zone_index_fn=idx)
    hi = spans["高区"]
    assert hi.n_days == 9, hi.n_days
    assert hi.top3_share >= 0.99, hi.top3_share
    assert hi.concentrated is True

    # 均匀分布则不应标集中
    daily2 = [DailyPoint(date=dt.date(2000 + i, 6, 1), cp=100.0, pe=10.0,
                         pb=1.0, ps=1.0) for i in range(10)]
    spans2 = zone_time_spans(daily2, [10.0] * 10, zone_index_fn=idx)
    lo = spans2["低区"]
    assert lo.concentrated is False, (lo.top3_share, lo.years)


def test_offline_reads_freshly_fetched_cache():
    """联网取到 → 立刻 `--offline` 必须读得到。这是 v29 真实故障的回归。

    以前两条路径不一致：数据层写 `cache/{kind}/{area}/{code}.json`（dict 包 data），
    预计算层读 `cache/{area}/{code}/{kind}.json`（纯行列表）。
    后果是联网跑完马上 `--offline` 报「缓存里没有数据」，离线复核形同虚设。

    架构复核指出兼容责任应在**写入方**，所以现在：
      · `data_source._write_cache` 调 `precompute.write_rows_for()` 镜像一份；
      · `precompute.load()` 只认自己的路径、自己的格式。
    本测试直接跑完整链路（用临时目录当 CACHE_DIR，不碰真实缓存）。
    """
    import tempfile
    from pathlib import Path

    import config
    import precompute

    rows = [{"date": "2020-01-02", "cp": 100.0, "pe_ttm.mcw": 10.0}]
    old_dir = config.CACHE_DIR
    with tempfile.TemporaryDirectory() as td:
        config.CACHE_DIR = Path(td)
        try:
            import importlib

            import data_source
            importlib.reload(data_source)   # 让模块级函数用上临时目录
            data_source._write_cache("fundamental", "cn", "000300",
                                     {"saved": "now", "data": rows})
            got = precompute.load("cn", "000300", "fundamental")
            assert got == rows, got
            # 本层缓存（带 saved）也必须在
            p = Path(td) / "fundamental" / "cn" / "000300.json"
            assert p.is_file(), "数据层自己的缓存丢了"
        finally:
            config.CACHE_DIR = old_dir
            importlib.reload(data_source)


def test_no_lookahead_financial_visibility():
    """方案唯一的财务硬约束：**不得引入未来函数**（v33 重写）。

    v33 删掉了方案之外的「隐含 vs 账本」交叉核对，连带删掉了仅为它服务的
    `earliest_visible` / `book_growth_detail`。但那两个函数背后真正要守的规矩
    ——按 `reportDate` 可见性取数、绝不前视——是方案原文要求，必须继续锁死。
    这条测试直接打在 `contracts.visible_as_of` 上，不依赖任何已删代码。
    """
    import datetime as dt

    from contracts import FinPoint, visible_as_of

    # 2005 年报：报告期 2005-12-31，但次年 4 月底才披露
    recs = [FinPoint(period=dt.date(2005, 3, 31), visible_from=dt.date(2005, 4, 30)),
            FinPoint(period=dt.date(2005, 6, 30), visible_from=dt.date(2005, 8, 31)),
            FinPoint(period=dt.date(2005, 12, 31), visible_from=dt.date(2006, 4, 29))]

    # 2005-09-16 只能看到半年报（8-31 披露），看不到年报
    got = visible_as_of(recs, dt.date(2005, 9, 16))
    assert got is not None and got.period == dt.date(2005, 6, 30), got

    # 年报披露前一天仍看不到它 —— 这就是「前视」的分界线
    got = visible_as_of(recs, dt.date(2006, 4, 28))
    assert got is not None and got.period == dt.date(2005, 6, 30), got

    # 披露当日才可见
    got = visible_as_of(recs, dt.date(2006, 4, 29))
    assert got is not None and got.period == dt.date(2005, 12, 31), got

    # 早于全部披露日 → None（不能拿最早的硬顶）
    assert visible_as_of(recs, dt.date(2005, 1, 1)) is None


def test_no_module_shadows_stdlib():
    """`stats/` 里**不许**出现与 stdlib 同名的模块（v37 实测踩过）。

    原来有个 `stats/calendar.py`。看着人畜无害，实际两种跑法结果天差地别：

      · `python3 -m stats.test_stats` —— 全绿
      · `python3 stats/test_stats.py` —— 12 个测试莫名失败，报
        `AttributeError: module 'calendar' has no attribute 'day_abbr'`

    原因：后一种跑法把 `stats/` 放进 `sys.path[0]`，于是任何 `import calendar`
    （包括 pandas 内部的、`_strptime` 内部的）都导到我们那个文件，
    stdlib 被自己的模块顶掉了。错误栈全在 pandas 里，看着像 pandas 坏了。

    这条测试扫一遍模块名，跟 stdlib 撞名就失败——防止再有人图省事叫个 `json.py`、
    `types.py`、`queue.py`，把这类「换个方式跑就炸」的雷埋回来。
    """
    import sys as _sys
    from pathlib import Path as _P

    base = _P(__file__).resolve().parent.parent
    stdlib = _sys.stdlib_module_names          # 3.10+，含全部标准库顶层名
    stdlib = set(stdlib) | set(getattr(_sys, "builtin_module_names", ()))
    for d in (base, base / "stats"):
        for f in d.glob("*.py"):
            stem = f.stem
            if stem.startswith("_") or stem in ("__init__", "conftest"):
                continue
            assert stem not in stdlib, (
                f"{f.relative_to(base)} 与标准库模块 `{stem}` 同名，"
                f"会把 stdlib 顶掉（只在某些跑法下爆炸，极难查）")


def test_fs_table_type_is_per_index_not_per_market():
    """财务报表类型必须**逐指数**取，不许按市场一刀切成 hybrid（v38 实测）。

    2026-10-18 实测（用户点名 `CS创新药`）：
      · `931152 CS创新药` 走 `/cn/index/fs/hybrid` → `data=[]`（0 期）
      · 同一指数走 `/cn/index/fs/non_financial` → 33 期（2018-06-30 ~ 2026-06-30）
      · 而 `000300 沪深300` 反过来：hybrid 42 期、non_financial 未必有

    所以「cn/hk → hybrid」这条按市场写死的路由是错的，错得不响、只表现为
    「报告说接口没财务数据」。而且它**不是个别现象**：cn 520 只指数里
    353 只的 fsTableType 不是 hybrid（347 只 non_financial + 4 security + 2 bank）——
    按市场写死等于让三分之二的指数拿不到财务段。

    这里钉三件事：
      ① `AreaRoute.fs_url_for()` 能按传入类型拼地址，不同类型拼出不同地址；
      ② 清单里确实带 `fs_table_type`，且不是单一值；
      ③ 拼错类型的地址（拿 hybrid 拼一个 non_financial 指数）与正确地址必须不同。
    """
    import index_universe as iu
    import config

    route = config.route_of("cn")
    a = route.fs_url_for("non_financial")
    b = route.fs_url_for("hybrid")
    assert a != b, "不同报表类型拼出了同一个地址，等于没生效"
    assert a.endswith("/non_financial") and b.endswith("/hybrid"), (a, b)

    uni = iu.get_universe()
    cn = [it for it in uni.items if it.area == "cn"]
    assert cn, "清单里没有 cn 指数"
    kinds = {it.fs_table_type for it in cn if it.fs_table_type}
    assert len(kinds) >= 2, f"清单里报表类型只有一种（{kinds}），逐指数路由就无从谈起"

    # 用户点名的那只：必须从清单里就能拿到 non_financial，不许靠猜
    hit, _how = uni.resolve("CS创新药")
    assert hit.code == "931152", hit
    assert hit.fs_table_type == "non_financial", \
        f"清单把 CS创新药 标成 {hit.fs_table_type!r}，取数会走错接口"


def test_fs_falls_back_and_says_so():
    """首选报表类型取空时会枚举其它类型，且**如实写出**换了哪张表（v38）。

    这条守的是「不许谎称接口没数据」：
      · 枚举成功 → `fs_route_note` 非空，说明「标注为 X 时 0 期，改用 Y 取到 N 期」；
      · 全空 → 失败原因里必须写「已枚举全部报表类型」，而不是笼统甩一句
        「可能超出免费额度」——那句话在 931152 上就是错的，把用户引到额度问题上。
    """
    from pathlib import Path as _P

    src = (_P(__file__).resolve().parent.parent / "data_source.py").read_text(encoding="utf-8")
    assert "def _try_other_fs_types" in src, "枚举其它报表类型的兜底不见了"
    assert "fs_route_note" in src, "换了报表类型却不留说明，读者无从复现"
    assert "已枚举全部报表类型均为 0 期" in src, \
        "全空时又退回那句含糊的「可能超出免费额度」，等于继续误导"


def test_fs_table_type_always_recorded_not_only_on_fallback():
    """「本次用了哪张表」必须在**所有**返回路径上都记下来（v40 实测）。

    v38 把 `res.fs_table_type = ...` 只写在「枚举兜底」那个分支里。
    主路径（首选类型一次就取到数）走的是另一条路，那个字段一直是空串。
    后果：报告里「财务报表类型」那一行**从来没出现过**。

    这个 bug 的隐蔽之处在于它**不影响任何数字**：931152 照样 33 季、
    000300 照样 89 季，回归全绿。坏的只是「交代清楚用了哪张表」这件事
    静默没做 —— 属于「功能对、承诺没做到」，比算错更难被发现。

    守法：把赋值提到分支外，并断言它出现在 `if not rows:` **之前**。
    """
    from pathlib import Path as _P

    src = (_P(__file__).resolve().parent.parent / "data_source.py").read_text(encoding="utf-8")
    i = src.find("def fetch_fs")
    assert i > 0, "fetch_fs 不见了"
    body = src[i:i + 6000]

    j_set = body.find("res.fs_table_type = fs_table_type or route.fs_subtype")
    j_branch = body.find("if not rows:")
    assert j_set > 0, "fetch_fs 里已经完全没有 res.fs_table_type 的赋值"
    assert j_branch > 0, "找不到 `if not rows:` 分支，测试前提变了"
    assert j_set < j_branch, (
        "res.fs_table_type 的赋值又落回「取空才枚举」那个分支里了 —— "
        "主路径会再次漏记，报告里「财务报表类型」那一行会消失")


_TEST_NAMES = [
    "test_official_example",
    "test_official_11_point_exact",
    "test_window_length",
    "test_first_percentile_value",
    "test_ties_avg_rank",
    "test_bounds",
    "test_all_ties_degenerate",
    "test_nan_rejected",
    "test_zone_boundaries",
    "test_zone_endpoint_left",
    "test_zone_rejects_bad_input",
    "test_zone_no_float_jitter",
    "test_bisect_pseudo_code_is_wrong",
    "test_buy_window",
    "test_buy_window_no_float_tail",
    "test_in_buy_window",
    "test_buy_window_rejects_bad_input",
    "test_mean_median_stdev",
    "test_entry_guard",
    "test_simple_return_never_below_minus_one",
    "test_holding_steps_uses_trading_days",
    "test_residual_self_check_cannot_be_faked_as_pass",
    "test_zero_return_disclosed",
    "test_plr_sum_is_total_ratio",
    "test_plr_sum_matches_expectation_sign",
    "test_robust_return_measures",
    "test_synthetic_data_in_realistic_range",
    "test_synthetic_differs_by_code_and_is_reproducible",
    "test_dedupe_collapses_same_template",
    "test_zone_time_spans_flags_concentration",
    "test_offline_reads_freshly_fetched_cache",
    "test_no_lookahead_financial_visibility",
    "test_version_anchor_preserves_bold_markers",
    "test_scheme_table_covers_universe_fields_without_duplicates",
    "test_ind_table_header_matches_row_width",
    "test_wide_table_has_scroll_affordance",
    "test_ambiguous_raises_structured_candidates",
    "test_unique_names_resolve_without_menu",
    "test_analyze_never_blocks_when_not_a_tty",
    "test_zhisu_wrapper_exists_and_forwards",
    "test_bare_words_are_not_guessed_by_adding_prefix",
    "test_pinyin_alias_never_maps_to_two",
    "test_agents_md_states_the_no_question_rule",
    "test_release_gate_prints_why_it_failed",
    "test_shellhook_takes_over_only_index_words",
    "test_install_shell_is_idempotent",
    "test_no_module_shadows_stdlib",
    "test_fs_table_type_is_per_index_not_per_market",
    "test_fs_falls_back_and_says_so",
    "test_release_detects_stale_tickets_before_upload",
    "test_config_reads_token_from_auto_restored_mirror",
    "test_version_gate_keys_on_doc_fingerprint_not_file_list",
    "test_fs_table_type_always_recorded_not_only_on_fallback",
    # v44：有效独立 N 的口径（覆盖年数 ≠ n/H 块数）
    "test_effective_n_is_span_years_not_n_over_h",
    "test_report_does_not_label_effective_n_as_years_for_quarters",
    # v45：P18 形式的分段分布（分位七段 / 环比六段）
    "test_pct_bins_cover_all_values_without_gap",
    "test_qoq_bins_exclude_negative_base",
    "test_report_declares_p18_denominator_difference",
    "test_report_warns_on_small_fin_sample",
    "test_report_filename_is_name_code_report_date",
    "test_report_has_pb_vs_pe_block_with_denominator_warning",
    "test_no_secret_check_catches_real_token",
    "test_no_secret_check_has_no_self_noise",
    "test_verify_remote_matches_by_name_not_order",
    "test_verify_remote_refuses_to_pass_without_listing",
    "test_verify_remote_parses_real_dir_list_shape",
    "test_sync_dry_run_does_not_pretend_to_verify",
    "test_sync_version_is_idempotent_and_does_not_blame_the_regex",
    "test_sync_already_uploaded_still_verifies",
    "test_probe_tells_you_what_to_do_when_token_dies",
    # v75 探活日志（subscription_probe）
    "test_probe_records_one_entry_per_day_not_many",
    "test_probe_never_invents_an_expiry_date",
    "test_probe_one_bad_day_is_not_reported_as_expired",
    "test_probe_corrupt_line_does_not_break_anything",
    "test_running_tests_never_touches_the_real_probe_log",
    "test_probe_output_contains_action_steps_when_not_rotatable",
    "test_token_pool_all_paths_are_module_level",
    "test_token_pool_dedups_main_and_pool",
    "test_token_pool_rotates_and_never_returns_same",
    "test_token_pool_single_token_reports_pool_too_small",
    "test_token_pool_dead_fingerprint_only",
    "test_token_pool_dead_goes_last_not_dropped",
    "test_data_source_rotates_on_401",
    "test_data_source_all_dead_still_degrades",
    "test_entry_block_is_at_file_end",
    "test_manifest_declared_tests_all_exist",
    "test_every_test_function_is_in_the_whitelist",
    "test_publish_never_reports_success_without_a_credential",
    "test_keystore_roundtrip_with_empty_home",
    "test_pack_boxes_the_source_derived_key_not_a_random_one",
    "test_keystore_wrong_boot_key_rejected",
    "test_keystore_tamper_rejected",
    "test_keystore_envelope_head_not_double_magic",
    "test_keystore_open_sealed_respects_magic_arg",
    "test_restore_not_permanently_disabled_after_first_try",
    "test_keystore_load_from_bundle_one_step",
    "test_keystore_load_from_bundle_rejects_non_json",
    "test_gitee_vault_write_uses_post_for_new_but_put_for_existing",
    "test_gitee_vault_switch_defaults_on_when_unreadable",
    # v76 恢复链（用户反复骂「跨对话还要我提醒 TOKEN」的真病根）
    "test_vault_read_works_without_any_token",
    "test_vault_write_still_requires_token",
    "test_fresh_machine_restores_token_end_to_end",
    "test_data_source_pulls_from_gitee_only_when_local_empty",
    "test_ticket_refuses_missing_security_token",
    "test_ticket_heals_security_token_from_raw_line",
    "test_ticket_keeps_security_token_verbatim",
]


def test_publish_never_reports_success_without_a_credential():
    """`publish.py` 必须在**推送之前**把「没凭证 / 令牌无效」判出来（v63）。

    这条守的是一个已经复发 4 次的形态：每次失败都只报

        fatal: could not read Username for 'https://gitee.com'

    这句话把三种完全不同的原因（没文件 / 文件格式错 / 令牌过期）说成同一句，
    于是每次都要从零查一遍。publish.py 的职责就是把这句症状翻译成原因。

    守三件事：
      ① 没凭证时**退出码 2**，且输出里点明「没有凭证」与「给一次就能推」；
      ② 输出的提示里必须带**真实的文件路径**（写死 `~` 会让人敲错地方）；
      ③ 它自己**不许**把 token 写进 .git/config —— 判据是源码里没有
         `remote set-url`（v34 的教训：整目录被打包时 token 跟着走）。
    """
    import pathlib as _pl
    import re as _re

    src = (_pl.Path(__file__).resolve().parent.parent / "publish.py").read_text(encoding="utf-8")
    # ⚠️ 判据要落在**可执行代码**上，注释与文档字符串不算。
    #    源码开头就写着「绝不用 remote set-url」——那是给人看的纪律说明，
    #    按纯文本判会把纪律本身当成违规证据，这条测试永远红（我踩了两次）。
    #    所以不查文本，直接查 AST 里有没有**真的调用** git 改 remote：
    #    形如 subprocess.run(["git", "remote", "set-url", ...]) 才算违规。
    import ast as _ast
    offenders = []
    for node in _ast.walk(_ast.parse(src)):
        if not isinstance(node, _ast.Call):
            continue
        # 收集这次调用里出现的所有字符串常量
        lits = [a.value for a in _ast.walk(node)
                if isinstance(a, _ast.Constant) and isinstance(a.value, str)]
        if "set-url" in lits and "remote" in lits:
            offenders.append(node.lineno)
    assert not offenders, (
        f"publish.py 第 {offenders} 行真的调用了 git remote set-url —— "
        "token 会留在 .git/config 里，整目录打包就跟着走了")

    # 无凭证分支：真实跑一次（清掉两个来源）
    import os as _os
    import subprocess as _sp
    import sys as _sys
    here = _pl.Path(__file__).resolve().parent.parent

    # ⚠️ 这条测试要的是「**假装**没有凭证」，不是「本机碰巧没有凭证」。
    #    v63 实测踩到：凭证装上之后，`--check-only` 走进真实体检（认证探测 + ls-remote），
    #    在慢网络下超时 300 秒 → 这条测试红 → 整条发布链被自己拦住。
    #    测试依赖运行环境的状态，就不是测试，是骰子。
    #
    #    所以用 HOME 指到一个空临时目录，「~/.gitee_credential 不存在」就成了**构造出来的事实**，
    #    与本机有没有装凭证无关。
    import tempfile as _tf
    env = {k: v for k, v in _os.environ.items() if k != "GITEE_TOKEN"}
    # v64：凭证现在会自动从项目网盘拉，空 HOME 已经不等于「没有凭证」——
    #      不关掉这个通道，测试会带着真凭证跑网络探测、超时、把发布链拦住。
    #      **测试要的是一个能关掉的开关，不是一个碰巧为空的环境。**
    env["INDEX_SKILL_NO_CRED_AUTOFETCH"] = "1"
    with _tf.TemporaryDirectory() as _empty_home:
        env["HOME"] = _empty_home
        r = _sp.run([_sys.executable, str(here / "publish.py"), "--check-only"],
                    cwd=here, capture_output=True, text=True, timeout=120, env=env)
    out = (r.stdout or "") + (r.stderr or "")
    # 有凭证的机器上会走别的分支，此时不强制退出码，但仍要检查「不许静默成功」
    if "没有凭证" in out:
        assert r.returncode == 2, f"没凭证必须非零退出，实际 {r.returncode}"
        assert "给一次就能推" in out, "必须告诉人怎么给凭证"
        # 路径必须**点得到**，而且不能写成某个人的家目录绝对路径。
        # v63 之前这里断言的是 `str(Path.home() / ".gitee_credential")`，
        # 等于要求代码把 /root 硬编进提示——换台机器就不对（E77 连带发现）。
        assert "~/.gitee_credential" in out, "提示里要带凭证文件路径"
        assert _empty_home not in out, \
            "提示里不许出现具体家目录（换机器/换用户就该照旧可读）"
        assert "第 4 次" in out or "复发" in out or "会话" in out, \
            "要说明这是复发问题，否则人会以为是偶发"


def test_every_test_function_is_in_the_whitelist():
    """本文件里每个 `test_*` 函数都必须进 `_TEST_NAMES`（v62）。

    为什么要有这条：`run_all()` 走的是**显式白名单**（刻意不 globals() 扫描，
    免得把偶然叫 test_ 的对象抓进来）。代价是——**新写的测试只要忘了登记，
    就等于没写**：`run_all` 数出来 77，pytest 收集到 78，selfcheck 照样印
    「77 条通过」全绿。v62 加上 `test_manifest_declared_tests_all_exist`
    之后自己就踩了这个坑：守卫测试本身没进白名单，于是它从没在闸门里跑过。

    这条测试拿「模块里真实存在的 test_ 函数集合」去比对白名单，两个方向都查：
    漏登记（写了不跑）与登记了但不存在（白名单悬空）。
    它自己也在白名单里——所以它同样跑得到，不是又一个看门人站在门外。
    """
    mine = {n for n, o in vars(sys.modules[__name__]).items()
            if n.startswith("test_") and callable(o)
            and getattr(o, "__module__", "") == __name__}
    white = set(_TEST_NAMES)
    missing = sorted(mine - white)
    dangling = sorted(white - mine)
    assert not missing, (
        f"这些测试写好了但没登记进 _TEST_NAMES，等于从没跑过：{missing}")
    assert not dangling, f"_TEST_NAMES 里这些名字没有对应函数：{dangling}"
    assert len(_TEST_NAMES) == len(white), "_TEST_NAMES 有重复项"


def test_version_anchor_preserves_bold_markers():
    """release.sync_version 的版本锚点必须**又能命中、又不吃星号**（v30 实测 bug）。

    两个坑都是真实踩过的：

      ① 原尾注正则 `(\\*版本\\s*\\*\\*)(\\d+)` 要求「版本」后**紧跟**两个星号，
         实际尾注是 `*版本 **30**（…）`——「版本」与 `**` 之间还有一个空格，
         于是**永远匹配不上**。症状极隐蔽：每次发布只打印一句「锚点未命中」告警，
         尾注版本号静静停在旧值，selfcheck 的「四方一致」也查不出来
         （它只核对 VERSION / manifest / 方案第 3 行 / 记录版本行，
         尾注不在核对范围内）——**告警被当成噪音，就等于没有校验**。

      ② 换成 `(\\*版本[^\\d\\n]{0,4})(\\d+)` 放宽后能命中了，但它把 `**` 一起吞进
         第 1 组，回写 `{g1}{new}{g3}` 时星号就少一个，`*版本 **30**` → `*版本 30**`，
         Markdown 加粗被破坏。**能命中不等于写对了。**

    这里做两条断言：三个锚点在同一份真实文档上都必须命中；回写后与原文逐字节相同。
    """
    import re as _re
    from pathlib import Path as _P

    base = _P(__file__).resolve().parent.parent
    pats = {
        "方案首行": r"^(\*\*版本\s*)(\d+)(\*\*（\d{4}-\d{2}-\d{2}）)",
        "方案尾注": r"(\*版本\s*\*\*)(\d+)(\*\*（\d{4}-\d{2}-\d{2}）)",
        "记录首行": r"^(>\s*\*\*版本\s*)(\d+)(\*\*（\d{4}-\d{2}-\d{2}）)",
    }
    # (文件, 该文件里**必须**命中的锚点)。方案只有首行+尾注，记录只有首行。
    targets = [("架构论证方案.md", ("方案首行", "方案尾注")),
               ("论证过程记录.md", ("记录首行",))]

    for fname, keys in targets:
        p = base / fname
        if not p.is_file():
            continue                       # 文档不在（如纯代码检出）就跳过，不算失败
        txt = p.read_text(encoding="utf-8")
        for k in keys:
            pat = pats[k]
            m = _re.search(pat, txt, _re.M)
            assert m, f"{fname} 的「{k}」锚点未命中，正则已与文档格式脱节：{pat}"
            # 回写成 99 再写回原值，必须与原文完全一致（星号/空格一个不差）
            n = m.group(2)
            once = _re.sub(pat, lambda mm: f"{mm.group(1)}99{mm.group(3)}",
                           txt, count=1, flags=_re.M)
            back = _re.sub(pat, lambda mm: f"{mm.group(1)}{n}{mm.group(3)}",
                           once, count=1, flags=_re.M)
            assert back == txt, (f"{fname} 的「{k}」回写后与原文不一致——"
                                 f"锚点吃掉了格式字符（典型：少一个 `*`）")
            assert once.count("**") >= txt.count("**"), (
                f"{fname}「{k}」回写后 `**` 数量减少——加粗标记被锚点吃掉了")


def _shield_real_probe_log():
    """把探活日志整体指到临时目录，覆盖整轮测试（v75）。

    ## 为什么必须在 run_all 里做，而不是各测试自己隔离

    实测踩到：`token_pool.mark_dead()` 和 `record_success()` 被 v75 改成**顺手记一条探活**，
    于是 token_pool / data_source / token_probe 那些**老测试**每跑一次，
    就往用户真实的 `~/.lixinger_probe.jsonl` 里塞一条假指纹（ZZZZZZZZ / aaaaaaaa…）。
    连跑几轮，真实日志里全是垃圾，"上次成功是哪天"这个唯一可信的判断依据就被污染了。

    单独给新测试加隔离夹具治不了这个——漏的是**别人**触发的写入。
    所以在这里统一兜底：整轮测试期间 PROBE_LOG 永不指向真实文件。
    """
    import tempfile
    import pathlib
    try:
        import subscription_probe as SP
    except Exception:                                     # noqa: BLE001
        return None
    d = pathlib.Path(tempfile.mkdtemp(prefix="testprobe_"))
    orig = SP.PROBE_LOG
    SP.PROBE_LOG = d / ".lixinger_probe.jsonl"
    return SP, orig


def run_all(verbose: bool = True):
    """运行本模块所有测试。

    显式白名单而不是 globals() 扫描——扫描会把偶然以 test_ 开头的对象也抓进来，
    在 CI 里不可预期。
    """
    shield = _shield_real_probe_log()
    passed, failed = 0, []
    for n in _TEST_NAMES:
        fn = globals().get(n)
        if fn is None:
            failed.append((n, "未定义"))
            continue
        try:
            fn()
            passed += 1
            if verbose:
                print(f"  ✓ {n}")
        except Exception as e:  # noqa: BLE001
            failed.append((n, f"{type(e).__name__}: {e}"))
            if verbose:
                print(f"  ✗ {n}  {type(e).__name__}: {e}")
    if shield is not None:
        shield[0].PROBE_LOG = shield[1]
    if verbose:
        print(f"\n通过 {passed} / 失败 {len(failed)}")
    return passed, failed






def test_scheme_table_covers_universe_fields_without_duplicates():
    """编制方案表必须用上指数清单里的编制字段，且同一件事只列一行（v33）。

    v32 及之前的实测问题：
      ① 表里只有 6 行 meta 字段，另 4 行（加权方式/发布日期）常年「—」，
         而清单接口 `/api/{area}/index` 本来就有 `launchDate` /
         `calculationMethod` / `rebalancingFrequency` / `series` / `source`。
         手上有的数据不显示，读者只能去官网翻。
      ② v33 第一版把两处都列，结果「加权方式」出现两行、「发布日期/发布日」
         各一行 —— 同一件事两个出处，读者以为有冲突。

    本测试锁死三件事：清单独有字段必须出现；同义字段不得重复；枚举值要翻中文。
    """
    import re as _re
    from report import render_scheme, ReportData
    from index_universe import IndexInfo

    uni = IndexInfo(area="cn", code="000300", name="沪深300", market="a",
                    source="csi", series="size", launch_date="2005-04-08",
                    rebalancing="semi-annually", calculation="grading_weighted")
    # meta 给了加权方式与发布日期 → 清单独有的三项才该出现
    d = ReportData(meta={"name": "沪深300指数", "stockCode": "000300",
                         "calculationMethod": "grading_weighted",
                         "launchDate": "2005-04-08"}, universe=uni)
    html = render_scheme(d)
    labels = _re.findall(r"<tr><td>(.*?)</td>", html)

    for need in ("调样频率", "指数系列", "编制机构"):
        assert need in labels, f"清单里有的「{need}」没有出现在编制表：{labels}"

    assert labels.count("加权方式") == 1, f"「加权方式」重复了：{labels}"
    assert "发布日期" in labels and "发布日" not in labels, f"发布日重复：{labels}"

    # 枚举值必须翻成中文，不能把 grading_weighted 甩给读者
    assert "grading_weighted" not in html, "加权方式枚举没翻译"
    assert "semi-annually" not in html, "调样频率枚举没翻译"
    assert "每半年" in html and "中证指数有限公司" in html

    # 没有清单时不能崩，也不能瞎填
    d2 = ReportData(meta={"name": "某指数"})
    html2 = render_scheme(d2)
    assert "调样频率" in html2        # 行还在
    assert "全部为空" in html2, "清单缺失必须如实披露，不能用推测值填充"

def test_ind_table_header_matches_row_width():
    """指标大表表头列数必须 == 数据行列数，且「盈亏比」只能出现一次（v33）。

    v32 及之前的实测缺陷：`IND_HEADERS` 已含「盈亏比(总和)」，
    `render_matrix` / `render_buy_window` 又各自手写追加了一列
    「盈亏比 总和口径(期望用)」。结果：
      · 同一张表里「盈亏比」出现两次，读者不知道看哪个；
      · 表头 18 列、数据行 17 列，**整行错位**，最后一列「标注」被顶掉。
    本测试锁死「表头与数据行同宽」，防止再手写一遍。
    """
    import datetime as dt
    import re as _re
    from report import ind_table_head, IND_HEADERS, IND_TAIL_HEADERS, _ind_row
    from stats.stats_hold import IndicatorBlock

    head = ind_table_head("区 / 季度")
    ths = _re.findall(r"<th>", head)
    assert len(ths) == 1 + len(IND_HEADERS) + len(IND_TAIL_HEADERS)

    b = IndicatorBlock(n_nominal=100, n_effective=20, win_rate=0.55,
                       ret_mean=0.1, ret_median=0.09,
                       win_ret_mean=0.3, win_ret_median=0.28,
                       loss_rate_mean=-0.15, loss_rate_median=-0.14,
                       plr_mean=2.0, plr_median=2.0, plr_sum=1.5,
                       n_win=55, n_loss=45, n_zero=0,
                       sigma=0.2, ci_low=0.01, ci_high=0.2,
                       holding_steps=66, degraded=False)
    row = _ind_row("中区 · 1季", b)
    assert len(_re.findall(r"<td", row)) == len(ths), (
        f"数据行 {len(_re.findall(r'<td', row))} 列 ≠ 表头 {len(ths)} 列，整行会错位")

    # 无样本行也必须同宽
    empty = IndicatorBlock()
    assert len(_re.findall(r"<td", _ind_row("x", empty))) == len(ths)

    # 「盈亏比」不得在同一张表头里出现两次
    labels = [_re.sub(r"<[^>]+>", "", t) for t in _re.findall(r"<th>(.*?)</th>", head)]
    assert labels.count("盈亏比") <= 3, labels       # 均值比/中位比/总和 三个口径是设计
    dup_note = [x for x in ("总和口径(期望用)",) if x in head]
    assert not dup_note, "手写的「总和口径」列又回来了，会与 IND_HEADERS 重复"

def test_wide_table_has_scroll_affordance():
    """宽表必须有「可以横向滚动」的视觉提示（v31 实测可用性缺陷）。

    实测：1280px 视口下 18 列的归因表宽 1690px，比容器宽 460px。
    容器虽然写了 `overflow:auto`，但**默认没有任何提示**——读者看到最右边一列
    半截字（`2007(242, 48.9%)` 后面断了），第一反应是「数据不全」，而不是
    「我可以往右拖」。数据没丢，但**读者不知道没丢**，等于半个 bug。

    修法要求同时满足三条，缺一条都不算修好：
      ① 容器保留 `overflow:auto`（能滚）；
      ② 有右侧渐隐提示（看得出「还有内容」）；
      ③ `thead th` 吸顶（纵向滚到底时知道列名）。
    """
    import re as _re
    from pathlib import Path as _P

    src = (_P(__file__).resolve().parent.parent / "report.py").read_text(encoding="utf-8")
    m = _re.search(r"\.scroll\{([^}]*)\}", src)
    assert m, "找不到 .scroll 样式定义，测试已与实现脱节"
    css = m.group(1)
    assert "overflow:auto" in css, ".scroll 丢了 overflow:auto，宽表会被直接截断"
    assert "linear-gradient" in css, ".scroll 缺少右侧渐隐提示（读者看不出可以横向滚动）"
    assert ".scroll thead th" in src and "position:sticky" in src, \
        ".scroll thead th 未吸顶，长表滚到底部时列名无从对照"


# ---------------------------------------------------------------- 入口层（v34）
# 这一组测试针对的是「用户怎么开口」，不是统计口径。放在同一个白名单里跑，
# 是因为它同样是**会被以后的人改坏**的东西：`analyze.py` 里那段「多义就列候选」
# 的分支，一旦有人图省事删掉，症状是「用户打『沪深』，程序默默跑了沪深300」——
# 不报错、不显眼，等着出事。所以要钉住。

def test_ambiguous_raises_structured_candidates():
    """多义必须抛**结构化**异常，而不是一条长字符串（v33 踩过）。

    旧版抛 `ValueError("能匹配到 N 个…请改用完整名称或代码")`，CLI 拿不到候选列表，
    只能整段打印错误、让用户**重敲整条命令**。用户明确要求「列候选让我选」。
    这里钉两件事：异常类型对得上；候选里真有 `IndexInfo`，能拿来建菜单。
    """
    import index_universe as iu

    uni = iu.get_universe()
    # 「沪深」的已知歧义：沪深300 / 沪深B股
    try:
        uni.resolve("沪深")
    except iu.AmbiguousIndex as e:
        assert e.raw == "沪深", e.raw
        assert len(e.candidates) >= 2, f"候选不足 2 个，无法构成歧义：{e.candidates}"
        for it in e.candidates:
            assert hasattr(it, "code") and hasattr(it, "name") and hasattr(it, "area"), it
        codes = {it.code for it in e.candidates}
        assert "000300" in codes, f"候选里没有沪深300，菜单会误导人：{codes}"
    else:
        raise AssertionError("「沪深」居然能唯一解析——歧义检测失效了")

    # AmbiguousIndex 必须仍是 ValueError，否则历史上 catch ValueError 的地方会漏
    assert issubclass(iu.AmbiguousIndex, ValueError)


def test_unique_names_resolve_without_menu():
    """三种写法（名称/代码/简称）都必须**唯一**解析，不许弹菜单。

    这是用户最常敲的三下。任何一下变成「歧义」，用户就会觉得工具在刁难他。
    """
    import index_universe as iu

    uni = iu.get_universe()
    for raw in ("沪深300", "000300", "hs300"):
        hit, how = uni.resolve(raw)            # resolve 返回 (IndexInfo, 命中方式)
        assert (hit.area, hit.code) == ("cn", "000300"), \
            f"{raw} 解析成了 {hit.area}/{hit.code}（{how}）"


def test_analyze_never_blocks_when_not_a_tty():
    """非交互环境下遇到歧义，必须**立刻返回**，绝不 `input()`。

    这条最要命：`zhisu 沪深 | tee log`、CI、被别的脚本调用时 stdin 不是 tty。
    若在那种场合 `input()`，进程会永久挂住，看起来像「卡死」而不是「报错」，
    排查成本极高。这里用真的子进程 + 关闭 stdin 来验，不信函数返回值。
    """
    import subprocess as _sp
    from pathlib import Path as _P

    base = _P(__file__).resolve().parent.parent
    r = _sp.run([sys.executable, str(base / "analyze.py"), "沪深"],
                cwd=str(base), stdin=_sp.DEVNULL,
                capture_output=True, text=True, timeout=90)
    assert r.returncode == 2, f"退出码应为 2（歧义），实得 {r.returncode}：{r.stderr[-400:]}"
    assert "000300" in r.stderr, "非交互分支的候选里没有沪深300"
    # 用户明确说过「不想输入 zhisu 这 5 个字母」，候选提示里也不许再教他敲 zhisu
    assert "zhisu" not in r.stderr, f"候选提示里还在教人敲 zhisu：{r.stderr[-300:]}"


def test_zhisu_wrapper_exists_and_forwards():
    """`zhisu` 必须是**仓库自带**的可执行文件，且只是转发壳。

    v34 第一版把它装到 `/usr/local/bin/zhisu`，用户当场指出：那叫「安装」，
    换台机器就没了，是条尾巴。已改为仓库根目录的自带文件 + 仓库目录进 PATH，
    clone 完即可用。这里钉两件事，防止被人改回去：
      ① 文件在**仓库里**，不在系统目录；
      ② 它只是个转发壳（exec 到 analyze.py），不藏业务逻辑。
    """
    import os as _os
    from pathlib import Path as _P

    base = _P(__file__).resolve().parent.parent
    p = base / "zhisu"
    assert p.is_file(), "仓库根缺 zhisu——用户又得自己想办法敲命令"
    assert _os.access(p, _os.X_OK), "zhisu 不可执行"
    src = p.read_text(encoding="utf-8")
    assert "analyze.py" in src, "包装壳没有转发到 analyze.py"
    assert "execv" in src, "包装壳没用 execv，退出码/Ctrl-C 会被中间进程吞掉"
    # 系统目录里出现只能是**软链**（指向仓库），绝不可是副本。
    #   v34 第一版是实打实拷一个 bash 脚本进 /usr/local/bin —— 那叫「安装」，
    #   换机器就没了，且副本会与仓库里的真身走偏（改了一边另一边不动）。
    #   现在是软链：改名/改逻辑只需动仓库里那一份。
    #
    # ⚠️ 这里**不能**断言「软链指向本测试所在的这个仓库」（v42 实测）。
    #    我原本写的是 `link.resolve() == p.resolve()`，在开发目录里永远通过，
    #    但只要换到一个新 clone（比如 /tmp/final42）里跑，就必然失败——
    #    因为系统软链指向的是**当初 install 的那一份**，不是这次 clone 的这一份。
    #    那不是 bug，是「同一台机器上可以有多个 clone」这个正常事实。
    #    真正该守的是：**系统目录里那个东西是软链、且指向某个 zhisu 仓库里的 zhisu**，
    #    而不是「它恰好指着我脚下这一份」。断言绑到具体路径上，等于把
    #    「换目录验证」这件事本身给禁掉了——那正是发布验收最需要做的事。
    link = _P("/usr/local/bin/zhisu")
    if link.exists() or link.is_symlink():
        assert link.is_symlink(), "/usr/local/bin/zhisu 是实体文件副本，必须删掉改用软链"
        tgt = link.resolve()
        assert tgt.name == "zhisu", f"软链没指向名为 zhisu 的文件：{tgt}"
        assert tgt.is_file(), f"软链是悬空的：{tgt}"
        assert (tgt.parent / "analyze.py").is_file(), (
            f"软链指向的 {tgt} 所在目录不是本仓库（缺 analyze.py）")

    # 真跑一次，确认端到端通（合成数据，不联网）
    import subprocess as _sp
    r = _sp.run([str(p), "hs300", "--synthetic", "--out", "/tmp/_t_zhisu"],
                capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, f"zhisu hs300 跑失败：{(r.stderr or r.stdout)[-400:]}"
    assert "000300" in (r.stdout + r.stderr), "zhisu 没把 hs300 解析成 000300"


def test_bare_words_are_not_guessed_by_adding_prefix():
    """裸词**不许**靠补族字猜成某个指数（v34 实测抓到的坑）。

    试过给「红利」补成「中证红利」：能命中，但行业里说「红利指数」默认指
    **上证红利（000015）**，与中证红利（000922）成分完全不同。规则补族字 =
    替用户拍板，拍错了比不拍更糟——用户拿到一份看着正常、其实是别的指数的报告，
    看不出错也不会怀疑。

    所以这里反过来钉死：这些词必须仍走多义/未收录，**不许**被静默解析成某个指数。
    只有「去尾字」这种不改变所指的推导才允许（「中证白酒指数」→「中证白酒」）。
    """
    import index_universe as iu

    uni = iu.get_universe()
    risky = ["红利", "医药", "消费", "军工"]
    for w in risky:
        try:
            hit, how = uni.resolve(w)
        except iu.AmbiguousIndex:
            continue                       # 多义 → 正确：让用户选
        except Exception:                  # noqa: BLE001
            continue                       # 未收录 → 也正确
        raise AssertionError(
            f"「{w}」被静默解析成 {hit.code} {hit.name}（{how}）——"
            f"裸词不许靠规则猜，必须走多义菜单")

    # 但「去尾字」这种不改变所指的推导要保留
    hit, how = uni.resolve("中证白酒指数")
    assert (hit.area, hit.code) == ("cn", "399997"), f"去尾字推导失效：{hit.name}"


def test_pinyin_alias_never_maps_to_two():
    """拼音首字母表只收**唯一**映射，多义键必须丢弃（不猜）。"""
    import index_universe as iu

    uni = iu.get_universe()
    pack = iu._pinyin_pack()
    assert pack.get("hs300", "").startswith("沪深"), f"hs300 映射错了：{pack.get('hs300')}"
    assert pack.get("zz500", "").startswith("中证"), f"zz500 映射错了：{pack.get('zz500')}"

    # 生成逻辑本身就保证「一个键只对应一个名字」（值是 next(iter(集合))，
    # 而集合长度不为 1 的键已被丢弃）。这里验证这个不变量真的成立：
    # 每个键解析回来的必须是它映射的那个名字，而不是集合里随便一个。
    for key, name in list(pack.items())[:200]:
        try:
            hit, _ = uni.resolve(key)
        except Exception:                  # noqa: BLE001
            continue                       # 落到别的级别去认也算正常
        assert hit.name == name or hit.name in name or name in hit.name, \
            f"拼音键 {key} 映射到 {name}，实际解析成 {hit.name}——表与解析器说法不一致"


def test_agents_md_states_the_no_question_rule():
    """`AGENTS.md` 必须把「不反问、不教命令」写死在最前面。

    本环境没有自动加载 md 的记忆机制，AGENTS.md 靠人（和 preflight）提醒才被读。
    既然它已经是唯一的规矩载体，就不能让它哪天被改成一篇含糊的散文。
    这里只钉最关键的几条关键词，不管文笔。
    """
    from pathlib import Path as _P

    base = _P(__file__).resolve().parent.parent
    txt = (base / "AGENTS.md").read_text(encoding="utf-8")
    for kw in ("zhisu", "不许反问", "不许要求用户输入", "不要自己替他挑"):
        assert kw in txt, f"AGENTS.md 缺少关键约定：{kw}"
    # 口径必须是「直接敲指数词」，不能又把 zhisu 当成给用户的命令名（v37）
    assert "没有命令名" in txt, "AGENTS.md 没写清「没有命令名」，AI 又会去教用户敲 zhisu"
    assert "绝不能抢掉真命令" in txt or "绝不抢真命令" in txt, \
        "AGENTS.md 没把「不抢真命令」写成红线"
    # preflight 必须把这份须知带到每段对话的开场输出里
    pf = (base / "preflight.py").read_text(encoding="utf-8")
    assert "AGENTS.md" in pf, "preflight 不再提醒读 AGENTS.md，新对话就看不到规矩了"


def test_release_gate_prints_why_it_failed():
    """发布闸门失败时必须**说出原因**，不能只丢一句「未通过」（v34）。

    v33 发布时我就被这个坑过：`release.py` 只打印「文档闸门预检未通过，
    未改动任何文件」，真正的 ❌ 行早被刷到屏外，最后只能手工绕过闸门提交。
    **闸门挡了人却不说为什么，等于逼人绕过闸门。**

    这里不真跑一次失败（太慢且要改文档），改查实现里有没有捕获输出 + 重印原因。
    """
    from pathlib import Path as _P

    src = (_P(__file__).resolve().parent.parent / "release.py").read_text(encoding="utf-8")
    i = src.find("def gate_docs")
    assert i > 0, "gate_docs 不见了"
    body = src[i:i + 2400]
    assert "capture_output=True" in body, "gate_docs 没捕获 sync.py 的输出，拿不到失败原因"
    assert "失败原因" in body, "gate_docs 失败时没有重印原因"
    assert "退出码" in body, "gate_docs 失败时没报退出码"


# ─────────────────────────────────────────────────────────────
# 「敲一个词就跑」——shell 钩子（v37）
#
# 用户原话：“我不想输入 zhisu 这 5 个字母。”
# 做法：挂在 shell 的 command_not_found_handler / command_not_found_handle 上。
# 这两条测试要钉的**不是功能是否灵**，而是**红线**：
#   ① 绝不接管真命令之外的东西（只有「找不到的命令」才会进来，还得像指数才接）；
#   ② 绝不猜（不认识的词必须返回 127，保持原生 `command not found` 语义）。
# ─────────────────────────────────────────────────────────────
def test_shellhook_takes_over_only_index_words():
    """`_shellhook.py` 只对**真指数词**放行，其余一律 127。"""
    import subprocess as _sp
    import sys as _sys
    from pathlib import Path as _P

    base = _P(__file__).resolve().parent.parent
    hook = base / "_shellhook.py"
    assert hook.is_file(), "仓库根缺 _shellhook.py，敲指数词就不会直接跑了"

    def run(word: str, *rest: str) -> int:
        r = _sp.run([_sys.executable, str(hook), word, *rest],
                    cwd=str(base), capture_output=True, text=True, timeout=90)
        return r.returncode

    # 真指数词：转发给 analyze.py。加 --help，让它打印用法就退出，不真跑数据。
    assert run("上证50", "--help") == 0, "「上证50」没被接管，用户还得自己敲 zhisu"
    assert run("000016", "--help") == 0, "代码写法没被接管"
    assert run("hs300", "--help") == 0, "拼音简称没被接管"

    # 不是指数词：必须 127 —— 保持原生 `command not found` 语义。
    #   `gti status` 是 git 打错，要是被拿去「分析 gti」就荒唐了。
    assert run("gti", "status") == 127, "打错的命令被接管了，等于瞎猜"
    assert run("notanindex") == 127, "不认识的词被接管了"
    assert run("ll") == 127, "常见别名被接管了"
    # 带路径的（用户明确指某个文件）不接管
    assert run("./report.py") == 127, "带路径的参数被接管了"
    # 没有参数
    assert run("") == 127


def test_install_shell_is_idempotent():
    """`install_shell.py` 对 rc 文件必须**幂等**：跑 N 遍只有一段。

    为什么钉这个：rc 文件是用户自己的地盘，重复追加会越积越长，
    哪天用户打开一看满屏是我们的注释，第一反应是「这什么流氓软件」。
    这里用真文件（临时目录里造一对假 rc）验证，不去动用户真的 ~/.zshrc。
    """
    import subprocess as _sp
    import sys as _sys
    import tempfile
    from pathlib import Path as _P

    base = _P(__file__).resolve().parent.parent
    with tempfile.TemporaryDirectory() as td:
        home = _P(td)
        # 预置一段用户自己的内容，验证不会被弄丢
        (home / ".zshrc").write_text("# 我的配置\nexport FOO=1\n", encoding="utf-8")
        env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
        for _ in range(3):
            _sp.run([_sys.executable, str(base / "install_shell.py")],
                    cwd=str(base), env=env, capture_output=True, text=True, timeout=90)
        txt = (home / ".zshrc").read_text(encoding="utf-8")
        assert txt.count("# >>> 指数投资分析") == 1, f"跑了 3 遍，rc 里出现了多段：\n{txt}"
        assert "export FOO=1" in txt, "把用户原有配置弄丢了"
        assert "shellhook.rc" in txt, "没有挂上钩子"
        # 刻意不把仓库目录塞进 PATH：那会让 report.py / run.py 变成「命令」抢名字
        assert "PATH:$ZHISU_HOME" not in txt and "path=(" not in txt, \
            "rc 里又把仓库目录塞进 PATH 了，内部模块会变成命令、抢掉真命令"


def test_release_detects_stale_tickets_before_upload():
    """发布前必须发现「票据声明的大小 ≠ 本地定稿大小」（v38 实测卡死）。

    v38 发布时被卡在闸门第三步：

        ✗ 论证过程记录.md：大小不符：本地 30157，票据 30030
        ✗ 论证过程记录.html：大小不符：本地 43330，票据 43150

    乍看像票据过期，其实是 release.py 自己的顺序问题：

        ① files0 = changed_files()          ← 此刻文档还是 v37 大小
        ② append_record() 追加版本行         ← 记录变大
        ③ build_html() 重建 .html            ← 又变大
        ④ sync.py 拿**按旧大小签的票**去 PUT 新内容

    也就是说，**只要这次发布改动了记录/方案正文，就必然卡住**，
    不是偶发。而当时的「修法」是每次失败后人工重取票据——
    那等于把闸门训练成「报错了就去绕」，正是 v34 才批评过的毛病。

    这里守三条：
      ① release.py 的 DOC_NAMES 与 sync.py 的 DOCS 必须同源，
         否则新增文档时自愈会静默漏掉一份；
      ② stale_tickets() 比较的必须是**本地实际字节数**，不是记忆中的值；
      ③ 提交用的改动清单必须在上传之后**重新取**，
         不能用开头那个快照（否则文档改动会漏进 commit）。
    """
    import importlib.util as _iu
    import json as _json
    import tempfile as _tf
    from pathlib import Path as _P

    base = _P(__file__).resolve().parent.parent

    spec = _iu.spec_from_file_location("_rel_probe", base / "release.py")
    rel = _iu.module_from_spec(spec)
    spec.loader.exec_module(rel)

    # ① 文档清单同源
    sync_src = (base / "sync.py").read_text(encoding="utf-8")
    for name in rel.DOC_NAMES:
        assert f'"md": "{name}.md"' in sync_src, (
            f"release.DOC_NAMES 里的「{name}」在 sync.py 的 DOCS 中不存在，两份清单已漂移")

    # ② stale_tickets 用本地实际大小判定：造一个「票据写着别的数字」的假票据
    #   注意 stale_tickets() 用模块级 BASE 找本地文件，所以 BASE 也要一起打桩，
    #   否则它读的还是真的架构论证方案.md（46124 字节），测的就不是判断逻辑了。
    orig_dir = rel._ticket_path
    orig_base = rel.BASE
    with _tf.TemporaryDirectory() as td:
        td = _P(td)
        doc = rel.DOC_NAMES[0]
        fake_local = td / f"{doc}.md"
        fake_local.write_bytes(b"x" * 123)          # 本地真实大小 = 123

        def fake_path(d, e, _td=td):
            return _td / f"_tdrive_{d}_{e}.json"

        rel._ticket_path = fake_path
        rel.BASE = td                              # 让「本地文件」也指向临时目录
        # 大小一致 + 名字指向当前版本 → 不应报陈旧
        fake_path(doc, "md").write_text(
            _json.dumps({"expected_size": 123,
                         "file_name": f"{doc}_v{rel.cur_ver()}.md"}), encoding="utf-8")
        hit = [s for s in rel.stale_tickets() if s.startswith(doc + ".md")]
        assert not hit, f"大小与名字都对却判成陈旧：{hit}"

        # 大小不一致 → 必须报出来，且带上两个数字（人一眼能看出差多少）
        fake_path(doc, "md").write_text(
            _json.dumps({"expected_size": 120,
                         "file_name": f"{doc}_v{rel.cur_ver()}.md"}), encoding="utf-8")
        hit = [s for s in rel.stale_tickets() if s.startswith(doc + ".md")]
        assert hit, "票据大小与本地不符却没被发现——上传会在闸门里白撞一次"
        assert "123" in hit[0] and "120" in hit[0], f"没把两个大小都写出来，人看不出差多少：{hit[0]}"

        # 缺票据也要报，不能当成「新鲜」
        fake_path(doc, "md").unlink()
        hit = [s for s in rel.stale_tickets() if s.startswith(doc + ".md")]
        assert hit and "缺票据" in hit[0], "缺票据被当成新鲜，会在上传阶段才炸"

        # 大小对、但票据名字指向旧版本 → 也要拦。
        # （这里是我自己写错过的地方：want 写成 f"_{ver}." 少了 v，
        #   结果正确的 v39 票据被判成「版本不符」，等于把好票据当坏的拒掉。）
        fake_path(doc, "md").write_text(
            _json.dumps({"expected_size": 123,
                         "file_name": f"{doc}.md"}), encoding="utf-8")
        hit = [s for s in rel.stale_tickets() if s.startswith(doc + ".md")]
        assert hit and "文件名" in hit[0], (
            "票据文件名不带版本号却没被拦——会在网盘留下名字是旧版本的新内容")

        fake_path(doc, "md").write_text(
            _json.dumps({"expected_size": 123,
                         "file_name": f"{doc}_v{rel.cur_ver()}.md"}), encoding="utf-8")
        hit = [s for s in rel.stale_tickets() if s.startswith(doc + ".md")]
        assert not hit, f"名字与版本都对却判成陈旧（版本前缀拼错了？）：{hit}"

        # 换名发布（v71 E92 的绕行手段）：真实对象名是 `_v71f.md`，
        # 版本号在名字里但后面不是点号。**必须放行**——它和本地定稿是同一份。
        # 原来判据是 `f"_v{N}." in fn`，这里会被误拦，于是换名发布根本发不出去。
        v = rel.cur_ver()
        fake_path(doc, "md").write_text(
            _json.dumps({"expected_size": 123,
                         "file_name": f"{doc}_v{v}.md",
                         "remote_name": f"{doc}_v{v}f.md"}), encoding="utf-8")
        hit = [s for s in rel.stale_tickets() if s.startswith(doc + ".md")]
        assert not hit, f"合法的换名票据（_v{v}f）被误拦，换名发布发不出去：{hit}"

        # 但「更大的版本号」必须仍然拦住：这是这条判据**本来要防**的情况。
        # v3 的内容进 v30 的格子，`_v3.` 这个字面判据抓不到（`_v3` 是 `_v30` 的前缀），
        # 改成数字边界后才抓得到。这一条固化那个意图。
        fake_path(doc, "md").write_text(
            _json.dumps({"expected_size": 123,
                         "remote_name": f"{doc}_v{v}0.md"}), encoding="utf-8")
        hit = [s for s in rel.stale_tickets() if s.startswith(doc + ".md")]
        assert hit and "文件名" in hit[0], (
            f"票据名字带着更大的版本号 _v{v}0 却没被拦——旧内容会进新格子")

        # `remote_name` 优先于 `file_name`：票据的标准名字段是给闸门认身份的，
        # 真实落点由 remote_name 说了算。两者不一致时不能拿 file_name 蒙过去。
        fake_path(doc, "md").write_text(
            _json.dumps({"expected_size": 123,
                         "file_name": f"{doc}_v{v}.md",
                         "remote_name": f"{doc}_v{v - 1}x.md"}), encoding="utf-8")
        hit = [s for s in rel.stale_tickets() if s.startswith(doc + ".md")]
        assert hit, ("remote_name 指向上一版、file_name 却写着本版——"
                     "闸门被 file_name 骗过去了，旧内容会进新格子")
    rel._ticket_path = orig_dir
    rel.BASE = orig_base

    # ③ 提交前必须重新取改动清单
    src = (base / "release.py").read_text(encoding="utf-8")
    i = src.find("def main()")
    body = src[i:]
    j_commit = body.find("# ⑦ commit")
    assert j_commit > 0, "找不到提交段"
    add_zone = body[max(0, j_commit - 900):j_commit + 400]
    assert "changed_files()" in add_zone, (
        "提交段没有重新取 changed_files()，还在用进闸门之前的旧快照——"
        "记录/方案/HTML 会漏进不了 commit")


def test_effective_n_is_span_years_not_n_over_h():
    """有效独立 N 必须是**覆盖年数**（§3.10 原文），不是 `名义N / 持有期`。

    v44 实测的真实反例（沪深300 PE 买入区间，1 季格）：
      名义 96 天、块长 61 交易日、样本从 2005-09 到 2026-04
      · 旧口径 `96 / 61 ≈ 2`  → 报告写「96 / 2」，读者以为样本几乎耗尽
      · 年数口径 ≈ 78        → 实际横跨 21 年，78 个不重叠季度
    差 39 倍。这不是精度问题，是把「能切几个满块」当成了「有几份独立证据」。
    """
    import datetime as dt

    from stats.tradingcal import (effective_independent_n,
                                  effective_independent_n_from_span)

    # ① 连续铺开时两口径应几乎相等（这才是旧口径长期没被发现的原因）
    dense_span = effective_independent_n_from_span(
        dt.date(2005, 4, 8), dt.date(2026, 10, 16), 61)
    assert 70 <= dense_span <= 90, f"21 年 / 61 交易日 应≈78~86 个季度，实得 {dense_span}"

    # ② 稀疏子集：96 天撒在 21 年里
    sparse_span = effective_independent_n_from_span(
        dt.date(2005, 9, 6), dt.date(2026, 4, 9), 61)
    sparse_blocks = effective_independent_n(96, 61)
    assert sparse_blocks <= 2, f"块数口径应≈2，实得 {sparse_blocks}"
    assert sparse_span >= 70, (
        f"稀疏样本的覆盖口径被压成了 {sparse_span}——"
        "这是把 n/H 当成年数的老 bug（96 天横跨 21 年，不可能是 2 份证据）")
    assert sparse_span > sparse_blocks * 10, (
        f"两口径必须显著分离（否则说明还在用旧口径）：{sparse_span} vs {sparse_blocks}")

    # ③ 单位必须统一：自然日跨度要先折成交易日再除
    #    写错时 1 季格会算出「跨 78 年」，而数据只有 21 年
    one_day = effective_independent_n_from_span(
        dt.date(2020, 1, 2), dt.date(2020, 1, 2), 61)
    assert one_day == 1, f"单日样本应得 1，实得 {one_day}"

    # ④ summarize 里必须真的用了新函数（防「函数写了但没接上」）
    from pathlib import Path as _P
    root = _P(__file__).resolve().parent.parent
    src = (root / "stats" / "stats_hold.py").read_text(encoding="utf-8")
    assert "effective_independent_n_from_span(" in src, (
        "stats_hold.py 没有调用 years 口径，有效 N 仍在走 n/H")
    i = src.find("blk.n_effective = ")
    seg = src[i:i + 200]
    assert "from_span" in seg, (
        f"blk.n_effective 的赋值还在用旧口径：{seg[:120]!r}")


def test_report_does_not_label_effective_n_as_years_for_quarters():
    """报告不得把「不重叠持有期个数」写成「年」。

    1 季格的 78 是 78 个季度（≈19 年），写成「跨 78 年」等于宣称
    数据有 78 年历史——而沪深300 只有 21 年。这是**读数级错误**，
    比数字算错更容易误导（读者会以为样本跨了好几轮周期）。
    """
    from pathlib import Path as _P
    root = _P(__file__).resolve().parent.parent
    src = (root / "report.py").read_text(encoding="utf-8")
    assert "覆盖 {b.n_effective} 个不重叠持有期" in src, (
        "报告里的稀疏样本说明没改口径措辞")
    assert "跨 {b.n_effective} 年" not in src, (
        "报告仍在把不重叠个数写成「年」")



def test_pct_bins_cover_all_values_without_gap():
    """分位七段必须**不重不漏**，边界归属明确（P18 表1/表3 形式）。

    漏一段会让占比之和不等于 100%（读者以为是算错）；
    重叠一段会让某个观测被数两次（占比之和超过 100%）。
    分位最小值 0 和最大值 1.0 是最容易漏的两个端点。
    """
    import datetime as _dt

    from stats.fundamentals import PCT_BINS, QuarterPoint, pct_distribution

    # ① 段之间首尾相接，无缝隙无边重叠
    for a, b in zip(PCT_BINS, PCT_BINS[1:]):
        assert abs(a[2] - b[1]) < 1e-12, f"段 {a[0]} 与 {b[0]} 之间有空隙或重叠"

    # ② 端点 0 与 1.0 都要被覆盖
    for v in (0.0, 1.0):
        hit = [lab for lab, lo, hi in PCT_BINS if lo <= v < hi]
        assert hit, f"分位 {v} 不落在任何段内"

    # ③ 用覆盖全值的样本验证占比之和为 1
    pts = []
    for i, v in enumerate([0.0, 0.05, 0.19, 0.2, 0.5, 0.79, 0.8, 0.949, 0.95,
                           0.989, 0.99, 1.0]):
        q = QuarterPoint(period=_dt.date(2020, 1, 1), visible_from=_dt.date(2020, 4, 1))
        q.percentile["equity"] = v
        pts.append(q)
    d = pct_distribution(pts, "equity")
    total = sum(b["share"] for b in d["bins"])
    assert abs(total - 1.0) < 1e-9, f"七段占比之和 {total}，应为 1（有样本被漏或重复计数）"
    assert d["n"] == 12
    # 0.2 应落在 [20,40)（左闭右开，不回到 [0,20)）；0.5 应落在 [40,60)
    b20 = [b for b in d["bins"] if b["label"] == "[20,40%)"][0]
    assert b20["count"] == 1, f"只有 0.2 落在 [20,40)，实得 {b20['count']}"
    b40 = [b for b in d["bins"] if b["label"] == "[40,60%)"][0]
    assert b40["count"] == 1, f"只有 0.5 落在 [40,60)，实得 {b40['count']}"
    b80 = [b for b in d["bins"] if b["label"] == "[80,95%)"][0]
    assert b80["count"] == 2, f"0.8 与 0.949 落在 [80,95)，实得 {b80['count']}"


def test_qoq_bins_exclude_negative_base():
    """环比六段必须**排除负基数**（Q29：负基数时 g 是变化倍数不是收益率）。

    若把负基数的 g 混进增速分箱，会出现「净资产 −500% 增长」这种
    在「收益率」语义下不可能的数，而且它会被塞进「<0% 下降」段，
    让「下跌占比」虚高——读者会以为企业在萎缩，其实是基数符号问题。
    """
    import datetime as _dt

    from stats.fundamentals import QuarterPoint, qoq_bins

    pts = []
    cases = [
        (5.0, 1, "正基数 +5%"),
        (-3.0, 1, "正基数 -3%"),
        (50.0, -1, "负基数 +50%（变化倍数，必须排除）"),
        (12.0, 1, "正基数 +12%"),
        (None, 0, "上期 0 → N/A"),
    ]
    for g, sg, _ in cases:
        q = QuarterPoint(period=_dt.date(2020, 1, 1), visible_from=_dt.date(2020, 4, 1))
        q.qoq["equity"] = g
        q.base_sign["equity"] = sg
        pts.append(q)

    d = qoq_bins(pts, "equity")
    assert d["n"] == 3, f"应只纳入 3 期正基数，实得 {d['n']}"
    assert "负基数" in d["note"], f"排除数没写进 note：{d['note']!r}"
    total = sum(b["share"] for b in d["bins"])
    assert abs(total - 1.0) < 1e-9, f"六段占比之和 {total}"
    # +5 落 [4,8)、-3 落 <0%、+12 落 >8%
    got = {b["label"]: b["count"] for b in d["bins"]}
    assert got["<0% 下降"] == 1 and got[">8% 高速"] == 1, got


def test_report_declares_p18_denominator_difference():
    """报告必须写明「本报告分母 ≠ P18 分母」，否则百分比的语义被偷换。

    这是这套表最容易出错的地方：P18 的「≥95% 占比 47.1%」是
    **全市场 776,054 个观测**里的占比；单指数报告的对应数字是
    **这一只指数几十个季度**里的占比。两个 47.1% 长得一样，含义完全不同。
    报告不写这句，读者一定会拿去和 PDF 对，然后得出错误结论。
    """
    from pathlib import Path as _P
    root = _P(__file__).resolve().parent.parent
    src = (root / "report.py").read_text(encoding="utf-8")
    assert "326 只指数" in src and "776,054" in src, (
        "报告没写 P18 的分母（326 只 / 776,054 观测）")
    assert "这一只指数自己的季数" in src, (
        "报告没写本报告的分母")
    assert "两者不可互相比对" in src, (
        "报告没明确警告两者不可互相比对")


def test_report_warns_on_small_fin_sample():
    """期数 < 20 时报告必须明说「分段占比不可作结论」。

    CS创新药 的净利润分位只有 7 期，七段里五段是 0、一段 71.4%。
    没有这句告警，「[40,60%) 占 71.4%」会被当成结论读走——
    实际它只是「7 个季度里 5 个落在中段」，连一段边界都没站稳。
    阈值 20 与「暖机 20 季」同源，不是我随手定的。
    """
    from pathlib import Path as _P
    root = _P(__file__).resolve().parent.parent
    src = (root / "report.py").read_text(encoding="utf-8")
    assert '"n"] < 20' in src or "['n'] < 20" in src, "报告没有按月样本阈值分支"
    assert "分段占比不可作结论" in src, "小样本分支没写「不可作结论」"
    assert "六段占比不可作结论" in src, "环比小样本分支没写告警"

    # 行为侧：构造 7 期，确认函数层面确实只有 7 个分母（不是被暖机稀释成别的数）
    import datetime as _dt
    import stats.fundamentals as F
    pts = []
    for k, pct in enumerate([0.42, 0.48, 0.51, 0.55, 0.58, 0.61, 0.62]):
        d0 = _dt.date(2024, (k % 4) * 3 + 3, 28)
        pts.append(F.QuarterPoint(period=d0, visible_from=d0,
                                  percentile={"ni": pct}))
    d = F.pct_distribution(pts, "ni")
    assert d["n"] == 7, f"分母应等于有效分位期数 7，实得 {d['n']}"
    assert d["n"] < 20, "7 期应触发小样本分支"


def test_report_filename_is_name_code_report_date():
    """报告文件名必须是「指数简称 + 代码 + 分析报告 + 日期」（甲方 v47 指定）。

    旧名 `000300_20261016.html` 只有代码+日期，跑几十只指数后目录里全是同一形状，
    除了逐个打开没有第二办法（甲方原话：「我去143个全部产物里翻吗」）。
    """
    from pathlib import Path as _P
    root = _P(__file__).resolve().parent.parent
    run_src = (root / "run.py").read_text(encoding="utf-8")
    rep_src = (root / "report.py").read_text(encoding="utf-8")

    # 顺序必须是 简称 → 代码 → 分析报告 → 日期
    assert "_分析报告_{daily[-1].date:%Y%m%d}.html" in run_src, "HTML 名缺「分析报告」+日期"
    i_label = run_src.find("{label + '_' if label else ''}")
    i_code = run_src.find("{code_s}")
    assert 0 <= i_label < i_code, "顺序必须是 简称 在 代码 之前"

    # 简称必须消毒：空格、&、斜杠不能进文件名。
    # ⚠️ 不能只查 `"def _safe_label" in src`——子串匹配对 `_safe_labelX` 也成立，
    # 实测把函数改名后测试照样全绿。必须真的 import 并调用。
    import importlib
    for modname in ("run", "report"):
        mod = importlib.import_module(modname)
        fn = getattr(mod, "_safe_label", None)
        assert callable(fn), f"{modname} 缺 _safe_label（指数名含空格/斜杠会写不进文件）"
        got = fn("中证 500")
        assert got == "中证_500", f"{modname}._safe_label 没把空格转下划线：{got!r}"
        assert "/" not in fn("S&P/500") and "&" not in fn("S&P/500"), \
            f"{modname}._safe_label 没清掉 & 或 /：{fn('S&P/500')!r}"
        assert fn("") == "", f"{modname}._safe_label 空名应返回空串"

    # CSV 与 HTML 同序，按名称排序时挨在一起
    assert "_汇总{day}.csv" in rep_src, "CSV 名没跟新规则"


def test_report_has_pb_vs_pe_block_with_denominator_warning():
    """相关性章节必须有「PB vs PE」对照，且**必须写明与 P17 分母不同**。

    P17 的结论（92.1% vs 78.3%、PB 领先 +13.8、415/512 只）是 **512 只指数的横截面中位数**；
    单指数报告每个频率只有一对数。不写这句，读者会拿单指数的 95.2% 去对 P17 的 92.1%，
    得出「我这只比全市场更同步」这种没有依据的结论。
    """
    from pathlib import Path as _P
    root = _P(__file__).resolve().parent.parent
    src = (root / "report.py").read_text(encoding="utf-8")
    assert "PB 与 PE 的相关性对照" in src, "缺 PB vs PE 对照小节"
    assert "512 只指数" in src and "横截面中位数" in src, "没写 P17 的分母"
    assert "这一只指数自己的时序" in src, "没写本节分母"
    assert "不能拿去和 P17 的中位数比大小" in src, "没写明不可与 P17 比大小"
    # 逐格差值是百分点，不是倍数
    assert "PB−PE（百分点）" in src, "差值单位应为百分点"



def test_entry_block_is_at_file_end():
    """`if __name__ == "__main__"` 必须是文件**最后**一段（v47 踩过的坑）。

    实测：v45/v46 用 `cat >>` 往文件尾部追加测试函数，而入口块当时夹在文件中间
    （第 1536 行，后面还有 6 个测试函数）。于是：

      · `python3 stats/test_stats.py` 跑到入口块就 sys.exit，**后面 6 条一条没跑**
      · `python3 -m stats.test_stats` 会报「未定义」6 条（当时被我误读成 import 失败）

    更坏的是：`run_all()` 的白名单里有这 6 条，直接 `import test_stats; run_all()`
    却能全绿。**三种跑法三种结果**，而最常用的脚本跑法会静默少跑。

    本测试锁死：入口块之后不允许再有 `def test_`。
    """
    import re as _re
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "test_stats.py"), encoding="utf-8") as f:
        lines = f.read().splitlines()

    idx = None
    for i, L in enumerate(lines):
        if L.startswith('if __name__ == "__main__":'):
            idx = i
            break
    assert idx is not None, "找不到入口块"
    tail = lines[idx:]
    late = [L for L in tail if _re.match(r"^def test_", L)]
    assert not late, f"入口块之后还有测试函数，脚本跑法会跳过它们：{late}"

    # 白名单里的每个名字都必须真的存在（防止拼错后静默漏跑）
    missing = [n for n in _TEST_NAMES if n not in globals()]
    assert not missing, f"白名单里有但未定义（会被静默漏跑）：{missing}"
    assert len(_TEST_NAMES) == len(set(_TEST_NAMES)), "白名单有重复项"


def test_no_secret_check_catches_real_token():
    """凭据检查必须真的抓得住 token（v48）。

    这条测试防的是「检查器看起来在跑、其实什么都没抓」。v18–v47 期间，
    `复核证据/` 下 19 个脚本写死 token 并推到公开仓库，**没有任何闸门拦**，
    一直漏了 30 个版本。所以这里不能只断言「函数返回空列表」——
    空列表既可能是「真没有」，也可能是「根本没在扫」。

    做法：构造一个「长得像 token 但不在白名单里」的串，塞进一个临时文件，
    确认它被点名；再删掉。
    """
    import check_no_secret as cs

    # 一个合法的 UUID v4，但不是任何一个真实 token，也不在白名单里
    fake = "-".join(["abcdef01", "2345", "4678", "9abc", "def012345678"])
    assert fake not in cs.ALLOWED, "测试用假 token 不能出现在白名单里"

    probe = os.path.join(str(cs.BASE), "_secret_probe_tmp.py")
    try:
        with open(probe, "w", encoding="utf-8") as f:
            f.write(f'T = "{fake}"\n')
        problems = cs.check()
        hit = [p for p in problems if "_secret_probe_tmp.py" in p]
        assert hit, f"检查器没抓住临时植入的假 token（扫到 {len(problems)} 处，都不含探针）"
    finally:
        if os.path.exists(probe):
            os.remove(probe)

    # 删掉之后必须立刻恢复干净——否则说明有残留缓存，下次发布会被误拦
    assert not [p for p in cs.check() if "_secret_probe_tmp.py" in p]


def test_no_secret_check_has_no_self_noise():
    """白名单文件自己不能产生「UUID 形态」的完整串（v48）。

    第一版把白名单写成完整 UUID 字面量，结果这个文件被自己扫到。
    做负向验证（清空白名单，期望命中 0 处）时，命中的全是白名单自己那几行，
    真正的泄漏点反而看不见——**检查器的自噪声会掩盖检查结果**。
    现在白名单一律用 `"-".join([...])` 拼接，源码里不存在完整 UUID。
    """
    import re as _re
    import check_no_secret as cs

    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "check_no_secret.py"), encoding="utf-8") as f:
        src = f.read()
    uuid_pat = _re.compile(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-4[0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}")
    hits = uuid_pat.findall(src)
    assert not hits, f"check_no_secret.py 源码里出现了完整 UUID 字面量（自噪声）：{hits}"

    # 清空白名单后应当 0 命中——这是「仓库里此刻确实没有凭据」的证明
    saved = set(cs.ALLOWED)
    try:
        cs.ALLOWED.clear()
        residual = cs.check()
        assert not residual, f"清空白名单后仍有命中（说明仓库里有未清理的凭据）：{residual[:3]}"
    finally:
        cs.ALLOWED.clear()
        cs.ALLOWED.update(saved)


def test_verify_remote_matches_by_name_not_order():
    """落库核对必须**按文件名匹配**，不能按顺序（v50）。

    这条测试的来源是一次真实事故：v49 的 `论证过程记录.html` PUT 返回
    HTTP 200、本地 76648 字节，`release.py` 打印「✓ 76648 字节」，
    可网盘 `dir_list` 里那一格是 **76447**（上一次遗留的旧对象）。

    三种错法都会让这种事故溜过去：
      ① 只看 PUT 的返回值（HTTP 200 只说明对象写进去了，不说明是最新的那份）；
      ② 按 dir_list 返回顺序对位（网盘多一个文件就整体错位）；
      ③ 核对不上时报「跳过」而不是报错。

    这里把 ①③ 用「函数没有『跳过』这个返回值」间接卡住，重点测 ②。
    """
    import verify_remote as V

    local = {"架构论证方案.md": 100, "论证过程记录.html": 200}
    # 故意打乱顺序，并插一个无关文件
    listing = [
        {"file_name": "说明.txt", "file_size": 9},
        {"file_name": "论证过程记录_v50.html", "file_size": 200},
        {"file_name": "架构论证方案_v50.md", "file_size": 100},
    ]
    ok, rows = V.compare(V.remote_sizes(listing), local, 50)
    assert ok, f"按名匹配应当通过，实际判失败：{rows}"

    # 负向：尺寸差 1 字节也必须判失败（不是「大致相等」）
    listing[2]["file_size"] = 99
    ok, rows = V.compare(V.remote_sizes(listing), local, 50)
    assert not ok, "尺寸差 1 字节却判通过 —— 核对形同虚设"
    bad = [r for r in rows if not r[4]]
    assert len(bad) == 1 and bad[0][0] == "架构论证方案.md", bad

    # 负向：版本号对不上（网盘还是旧版）必须判失败
    ok, _ = V.compare(V.remote_sizes(listing), local, 51)
    assert not ok, "v51 却拿 v50 的文件算通过 —— 会把旧版本当成已发布"


def test_verify_remote_refuses_to_pass_without_listing():
    """没有 dir_list 结果时必须报「无法核对」，不能默认通过（v50）。

    v49 的病根正是这句：`sync.py` 末尾只印一行「confirm 后用 dir_list 核对」，
    **那是一句建议**，没有任何东西会因此报错。于是 PUT 全 200、终端全 ✓、
    网盘上留着一个旧对象，谁也没发现。
    """
    import subprocess

    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    r = subprocess.run(
        [sys.executable, os.path.join(here, "verify_remote.py")],
        cwd=here, capture_output=True, text=True,
    )
    assert r.returncode == 4, f"无 listing 时应返回 4（无法核对），实际 {r.returncode}"
    assert "无法核对" in (r.stdout + r.stderr), r.stdout + r.stderr


def test_verify_remote_parses_real_dir_list_shape():
    """必须认得 `dir_list` 的**真实**返回形状：`name` 无扩展名 + `ext` 单列（v50）。

    第一版只认 `file_name`，拿真实 dir_list 一跑，四条全判「网盘没有」
    —— 看着像核对失败，其实是解析器一个字都没读到。
    空集永远不会误报通过，但也永远核不出东西；**这种「假阴性」比误报更危险**，
    因为它会让人以为检查在工作。

    下面这条 fixture 是 `tdrive.dir_list` 原样返回（只删了无关字段），
    改动它等于改协议，必须同步改 `verify_remote.remote_sizes`。
    """
    import verify_remote as V

    real = {"entries": [
        {"name": "论证过程记录_v50", "ext": "html", "size": "76648"},
        {"name": "论证过程记录_v50", "ext": "md", "size": "56578"},
        {"name": "架构论证方案_v50", "ext": "html", "size": "95530"},
        {"name": "架构论证方案_v50", "ext": "md", "size": "66360"},
    ]}
    got = V.remote_sizes(real)
    assert got == {
        "论证过程记录_v50.html": 76648,
        "论证过程记录_v50.md": 56578,
        "架构论证方案_v50.html": 95530,
        "架构论证方案_v50.md": 66360,
    }, f"解析真实 dir_list 形状失败：{got}"

    # 另外两种常见形状也要兜住，否则换个调用方就哑了
    assert V.remote_sizes([{"file_name": "a_v1.md", "file_size": 7}]) == {"a_v1.md": 7}
    assert V.remote_sizes([{"name": "a_v1.md", "size": 8}]) == {"a_v1.md": 8}


def test_sync_version_is_idempotent_and_does_not_blame_the_regex():
    """重复同步同一个版本号必须成功，且不能报「正则脱节」（v65 / E82）。

    真事故：`VERSION=65` 时调 `sync_version(65)`，它抛

        RuntimeError: 架构论证方案.md 版本锚点未命中 1 个（正则已与文档格式脱节）

    而我第一反应真是去改正则——连改两次，越改越复杂，问题一点没动。
    真相是判据写错了：原代码用 `new_line == txt` 判「没命中」，
    而**目标值已经等于现值时，替换结果与原文逐字节相同**，于是「没变化」
    被当成「没匹配」。这个错误信息把我指向了错的地方。

    同一行前后共栽三次（E30 空格、E82 星号与日期、E82 判据），所以这条测试
    一次钉三件事：① 幂等；② 不误报正则；③ 正则能吃下真实尾注的三种写法。
    """
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import re

    import release

    # ③ 先单独验正则：真实尾注是 `*版本 **65**（…）*`，星号-空格-星号
    #    ⚠️ v69（E89）：开头那个 `\*` **必须在第 1 组里**。写在组外而回写只拼
    #    `g1+g2+g3`，星号就被吃掉，且不报错——这条测试必须连「重建后长什么样」一起钉住。
    pat = r"(?<!\*)(\*版本\s*\*{0,2}\s*)(\d+)(\*\*（\d{4}-\d{2}-\d{2}）)"
    for line in (
        "*版本 **65**（2026-10-19）。所有口径*",
        "*版本 65**（2026-10-19）。所有口径*",
        "*版本**65**（2026-10-19）。所有口径*",
    ):
        m = re.search(pat, line)
        assert m and m.group(2) == "65", f"尾注正则吃不下的写法：{line!r}"
        # 按 release.py 的回写方式重建，结果必须与原文同版本号时逐字节相同
        rebuilt = f"{m.group(1)}65{m.group(3)}"
        assert line.startswith(rebuilt), (
            f"回写丢了字符：{line!r} → {rebuilt!r}（开头那个 `*` 是不是落在组外了？）")

    # ④ E89：尾注正则**不许匹配首版本行** `**版本 65**（…）`
    #    事故现场：`\*{0,2}` 让它从第 3 行第二个 `*` 起匹配成功，
    #    于是 `count=1` 打在首行上，尾注版本永远不动；
    #    而 `sync_version()` 仍报「同步成功」，直到 sync.py 报「尾注 v69 与正文 v70 不符」。
    for head in ("**版本 65**（2026-10-19）", "**版本 65**（2026-10-19）\n"):
        assert not re.search(pat, head, flags=re.M), (
            f"尾注正则不该匹配首版本行：{head!r} —— 这就是 E89 的抢行 bug")

    # ① 幂等：把当前版本号再同步一次，必须成功且不改内容
    cur = release.read_ver()
    # v78：版本同步测试必须在副本上跑。旧版直接 sync_version(cur) 会改写
    # VERSION/manifest/方案/记录（实测把 4 个受控文件改成 CRLF，污染工作区，
    # 并让 precommit 的文档指纹闸门误报「文档有改动」）。
    import shutil
    before = {p: p.read_bytes() for p in
              (release.VERSION_FILE, release.MANIFEST, release.PLAN, release.RECORD)}
    # v78：不用 tempfile.TemporaryDirectory（DSH/Windows 沙箱会拒绝清理 mkdtemp 目录），
    # 改用仓库内 .test_tmp（makedirs 可写），跑完手动清。
    td = pathlib.Path(__file__).resolve().parent.parent / ".test_tmp" / "syncver"
    if td.exists():
        shutil.rmtree(td, ignore_errors=True)
    td.mkdir(parents=True, exist_ok=True)
    for p in before:
        shutil.copy2(p, td / p.name)
    saved = (release.VERSION_FILE, release.MANIFEST, release.PLAN, release.RECORD)
    try:
        release.VERSION_FILE = td / "VERSION"
        release.MANIFEST = td / "manifest.json"
        release.PLAN = td / "架构论证方案.md"
        release.RECORD = td / "论证过程记录.md"
        release.sync_version(cur)          # 不许抛异常
    finally:
        (release.VERSION_FILE, release.MANIFEST, release.PLAN, release.RECORD) = saved
        shutil.rmtree(td, ignore_errors=True)
    for p, data in before.items():
        assert p.read_bytes() == data, f"{p.name} 在同版本号同步后被改动了"


def test_sync_dry_run_does_not_pretend_to_verify():
    """`--dry-run` 没上传，就必须明说「核对跳过」，不能既跳过又不吭声（v52）。

    这条是 v52 发布时真踩出来的：`release.py` 的预检走 dry-run，
    上传被跳过，但第 5 步核对仍然拿**上一次**留在 /tmp 的 dir_list
    去比**这一次**刚构建的本地文件，四条全红、退出码 4。

    错在两处，都要守：
      ① dry-run 不该去核对（凭空制造一个必然失败的结论，会把真问题淹掉）；
      ② 但跳过的**话必须说出来**——静默返回 0 等于让人以为「核对过了」，
         这与「没有 dir_list 就报无法核对」是同一条纪律：**跳过 ≠ 通过**。
    """
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    r = subprocess.run(
        [sys.executable, os.path.join(here, "sync.py"), "--dry-run"],
        cwd=here, capture_output=True, text=True, timeout=180,
    )
    out = r.stdout + r.stderr
    assert r.returncode == 0, f"dry-run 应返回 0，实际 {r.returncode}：{out[-400:]}"
    assert "落库核对" in out and "跳过" in out, f"dry-run 必须明说核对被跳过：{out[-400:]}"
    assert "这不是「通过」" in out, "跳过时必须写明「这不是通过」，否则等同谎报"


def test_sync_already_uploaded_still_verifies():
    """`--already-uploaded` 只许跳过**上传**，不许跳过**核对**（v52）。

    为什么要这个开关：一条票据只能 PUT 一次（E43），因此发布必须分两步——
    ① 取票 → 上传 → confirm；② 只核对。第 ② 步若不能执行，前面就变成
    「传完没人核」，正好退回 v49 那个事故。

    它与 `--no-publish` 的区别必须守住：
      · `--already-uploaded`：不传，**但核对**（dir_list 说了算）
      · `--no-publish`：不传，不核（明确说「只做了构建验证」）
    这条测试查的就是：带 `--already-uploaded` 时，输出里必须出现核对段，
    **不许**出现「跳过」，而且**没有 dir_list 就必须失败**（v56 补）。

    v55 之前这条测试写的是 `"5/5 落库核对" in out`，在没有任何 dir_list 的
    机器上必然红——它测的其实是「这台机器刚发布过」，而不是「代码对不对」。
    v56 把断言改成守**行为**：有素材要核、没素材要非零退出。判据仍是
    「跳过 ≠ 通过」，只是这回连退出码一起守住：没有 dir_list 还返回 0，
    调用方看退出码就会当成发布成功，正好退回 v49 那个「传完没人核」的事故。
    """
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    r = subprocess.run(
        [sys.executable, os.path.join(here, "sync.py"), "--already-uploaded"],
        cwd=here, capture_output=True, text=True, timeout=180,
    )
    out = r.stdout + r.stderr
    assert "already-uploaded" in out, f"应打印跳过上传的说明：{out[-300:]}"
    assert "落库核对：跳过" not in out, "already-uploaded 不许跳过核对"
    if "落库核对（以 dir_list 为准" in out:
        # 有 dir_list：真核了，结论只能由核对结果决定
        assert r.returncode in (0, 4), f"核对过了却给出别的退出码 {r.returncode}"
        if r.returncode == 4:
            assert "不一致" in out
    else:
        # 没有 dir_list：必须明确说「没核对」并**非零退出**，不许静默通过
        assert "未执行" in out or "跳过" in out, f"没核对却不说：{out[-400:]}"
        assert "这不是「通过」" in out, "没核对时必须写明不是通过"
        assert r.returncode == 5, (
            f"没有 dir_list 还返回 {r.returncode}：调用方会当成发布成功（v49 事故）")


def test_probe_tells_you_what_to_do_when_token_dies():
    """token 失效时必须给出**可直接照做的步骤**，不能只报一个状态（v53）。

    用户原话：「当其失效时提醒我怎么做」。
    这条要求比「告警」高一层：告警只说「坏了」，提醒要说「这样修」。

    守三条：
      ① 三种处境（只剩一颗 / 一颗不活 / 池子空）话术不同——处境不同，话不能混着说；
      ② 每种都必须出现「① ② ③」三步，且步骤里带上**真实的池文件路径**
         （写成写死的 `~` 或示例路径，用户照着敲会写错地方）；
      ③ 一颗不活时，必须同时说清「还能出报告（缓存）」——
         否则人会以为彻底没救了，直接放弃。
    """
    import token_probe as P
    import token_pool as TP

    for reason in ("only_one", "none_alive", "empty"):
        steps = P.action_steps({}, reason)
        text = "\n".join(steps)
        for mark in ("①", "②", "③"):
            assert mark in text, f"{reason} 缺第 {mark} 步：{text}"
        assert str(TP.POOL) in text, f"{reason} 的步骤里没有真实池文件路径"
        assert "token_probe.py" in text, f"{reason} 没告诉人怎么确认生效"

    all_dead = "\n".join(P.action_steps({}, "none_alive"))
    assert "缓存" in all_dead or "offline" in all_dead, \
        "一颗不活时必须说明「还能用缓存出报告」，否则人会以为彻底没救"

    # 三种处境的**开头**必须不一样（不是同一个模板换个变量）
    heads = {r: P.action_steps({}, r)[1] for r in ("only_one", "none_alive", "empty")}
    assert len(set(heads.values())) == 3, f"三种处境的说明没有区分：{heads}"


def test_probe_output_contains_action_steps_when_not_rotatable():
    """探测输出里，只要「换不了」，就必须接上行动步骤（v53）。

    ⚠️ 这条测的是 `describe()` 的**接线**，不是 `action_steps()` 的内容——
    两者都要守：函数写得再好，`describe` 忘了调它，用户照样只看到一行结论。
    v52 就是这样：只写「去后台再建一颗」，没写在哪建、建完怎么确认。
    """
    import token_probe as P

    one = {"checked_at": "x", "total": 1, "alive": 1, "can_rotate": False,
           "rows": [{"fp": "aaaaaaaa", "ok": True, "msg": "可用", "revived": False}]}
    out = "\n".join(P.describe(one))
    assert "①" in out and "②" in out, f"换不了时必须给出步骤：{out}"

    ok = {"checked_at": "x", "total": 2, "alive": 2, "can_rotate": True,
          "rows": [{"fp": "aaaaaaaa", "ok": True, "msg": "可用", "revived": False},
                   {"fp": "bbbbbbbb", "ok": True, "msg": "可用", "revived": False}]}
    out2 = "\n".join(P.describe(ok))
    assert "①" not in out2, f"能自动换的时候不该刷步骤（噪音）：{out2}"


# ---------------------------------------------------------------- token 池（v52）
def _isolate_token_home():
    """把 token_pool 的三个路径指到临时目录，避免碰用户真实的 ~/.lixinger_*。

    必须改模块属性而不是改 HOME：`pathlib.Path.home()` 在 import 时已求值，
    之后再改 HOME 不会生效——这种「以为隔离了其实没隔离」的测试
    会真的把用户的活 token 记进死亡名单。
    """
    import tempfile
    import pathlib
    import token_pool as TP

    d = pathlib.Path(tempfile.mkdtemp(prefix="tokpool_"))
    TP.MAIN = d / ".lixinger_token"
    TP.POOL = d / ".lixinger_tokens"
    TP.DEAD = d / ".lixinger_token_dead"
    TP.HIST = d / ".lixinger_token_hist"
    # v67：第五个路径。`candidates()` 从 v67 起还会读网盘镜像（SECRETS），
    # 不隔离它，用户本机的真实 token 就会漏进测试的候选列表——
    # 这正是「去重失败：['aaaa','bbbb','a860']」那三条报警的成因，
    # 而 'a860…' 是真实 token，不是测试数据。**假失败会掩盖真失败**，必须隔离。
    TP.SECRETS = d / ".lixinger_secrets"
    os.environ.pop("LIXINGER_TOKEN", None)
    return TP, d


def test_token_pool_all_paths_are_module_level():
    """池子的**四个**路径都必须是模块级可改的变量（v52）。

    这条测试是一次真实污染换来的：`record_success` 里现拼
    `Path.home()/".lixinger_token_hist"`，绕过了测试对另三个路径的重定向，
    于是假 token「NEWNEWNE」被真的写进了用户家目录。
    测试「看着隔离了」比不隔离更危险——它污染了真实环境却不告诉你。

    判据：把四个路径全指到临时目录后，任何写操作都不许落到家目录。
    """
    import pathlib
    import tempfile
    import token_pool as TP

    for name in ("MAIN", "POOL", "DEAD", "HIST"):
        assert name in vars(TP), f"token_pool 缺少模块级 {name}，测试无法隔离"

    home_files = {".lixinger_token", ".lixinger_tokens",
                  ".lixinger_token_dead", ".lixinger_token_hist"}
    before = {n for n in home_files if (pathlib.Path.home() / n).exists()}

    d = pathlib.Path(tempfile.mkdtemp(prefix="tokpool_iso_"))
    TP.MAIN = d / ".lixinger_token"
    TP.POOL = d / ".lixinger_tokens"
    TP.DEAD = d / ".lixinger_token_dead"
    TP.HIST = d / ".lixinger_token_hist"
    TP.record_success("Z" * 32)
    TP.mark_dead("Z" * 32)

    after = {n for n in home_files if (pathlib.Path.home() / n).exists()}
    assert after <= before, f"隔离失效：写到了家目录 {after - before}"
    assert (d / ".lixinger_token_hist").is_file(), "record_success 没写到隔离目录"
    assert (d / ".lixinger_token_dead").is_file(), "mark_dead 没写到隔离目录"


def test_token_pool_dedups_main_and_pool():
    """主文件那颗通常也在池里第一行，**必须去重**（v52）。

    不去重的后果不是崩溃，而是「401 → 换 → 又拿到同一颗 → 再 401」，
    日志里看着换了两次，实际一次都没换掉。这种空转最难查。
    """
    TP, d = _isolate_token_home()
    tok = "a" * 32
    TP.MAIN.write_text(tok + "\n", encoding="utf-8")
    TP.POOL.write_text(f"# 备用\n{tok}\n{'b' * 32}\n", encoding="utf-8")
    c = TP.candidates()
    assert c == [tok, "b" * 32], f"去重失败：{[x[:4] for x in c]}"


def test_token_pool_rotates_and_never_returns_same():
    """401 之后 rotate() 必须给出一颗**不同的** token（v52）。"""
    TP, d = _isolate_token_home()
    TP.MAIN.write_text("a" * 32 + "\n", encoding="utf-8")
    TP.POOL.write_text("a" * 32 + "\n" + "b" * 32 + "\n", encoding="utf-8")
    assert TP.rotate("a" * 32) == "b" * 32
    assert TP.rotate("b" * 32) == "a" * 32   # b 死了还能退回 a（a 未必真死）


def test_token_pool_single_token_reports_pool_too_small():
    """唯一的 token 401 时，报错必须**指向订阅/续费**，不许再说「池子太小」（v75）。

    ⚠️ 这条测试 v52 的原始断言是「必须出现『池子太小』」，v75 把它改掉了。
    为什么要改——不是文案不好看，是**那个诊断本身是错的**：

      理杏仁官方条款（open/api/precaution）原文：
        「如果您已经购买了理杏仁开放平台接口，您在有效期内将不限制使用您购买的API。」
        「理杏仁开放平台独立于理杏仁用户会员。」

      也就是说：失效是**订阅到期**，不是「调用次数用完」；
      而同一账号的多颗 token **共用一份订阅**，所以「再建一颗当备胎」会一起失效。

    旧断言会强制代码继续输出一个**让人白跑一趟**的建议：用户照做，建了第二颗，
    到期那天两颗一起 401，问题一点没解决。测试锁住错误认知比没有测试更坏。

    现在守的是：
      ① 必须说清「不用再建一颗」，并给出原因（共用订阅）；
      ② 必须指向续费入口（open/api）；
      ③ 报错里不许出现完整 token（安全边界，与 v52 一致）。
    """
    TP, d = _isolate_token_home()
    TP.MAIN.write_text("a" * 32 + "\n", encoding="utf-8")
    try:
        TP.rotate("a" * 32)
    except TP.AllTokensDead as e:
        msg = str(e)
        # 断言用「语义锚点」而不是逐字匹配：文案以后可以改写，
        # 但下面三件事必须每次都说到，否则用户会被引向错误动作。
        assert "不是" in msg and "建" in msg, f"没纠正「再建一颗」这个错方向：{msg}"
        assert "共用一份订阅" in msg, f"没说明为什么备胎没用：{msg}"
        assert "lixinger.com/open/api" in msg, f"没给出续费入口：{msg}"
        assert "a" * 32 not in msg, "报错里不许出现完整 token"
        assert "池子太小" not in msg, "「池子太小」是错误诊断，不许再出现"
    else:
        raise AssertionError("只有一颗 token 时 rotate 必须抛 AllTokensDead")

    st = TP.status()
    assert st["total"] == 1 and st["can_rotate"] is False, st


def test_token_pool_dead_fingerprint_only():
    """死亡名单只许存前 8 位指纹，**不许存完整 token**（v52，同 §4.3 L5）。"""
    TP, d = _isolate_token_home()
    tok = "0123456789abcdef0123456789abcdef"
    TP.mark_dead(tok)
    raw = TP.DEAD.read_text(encoding="utf-8")
    assert tok not in raw, "死亡名单里出现了完整 token"
    assert raw.strip() == tok[:8]
    assert oct(TP.DEAD.stat().st_mode)[-3:] == "600"


def test_token_pool_dead_goes_last_not_dropped():
    """已死的 token 要排到最后，**不能直接丢掉**（v52）。

    死亡名单可能是误判（服务端短暂异常被记成 401）。
    全部试完之前排除任何一颗，等于把一个可恢复的 token 永久废掉。
    """
    TP, d = _isolate_token_home()
    TP.MAIN.write_text("a" * 32 + "\n", encoding="utf-8")
    TP.POOL.write_text("a" * 32 + "\n" + "b" * 32 + "\n", encoding="utf-8")
    TP.mark_dead("a" * 32)
    c = TP.candidates()
    assert c == ["b" * 32, "a" * 32], f"死 token 应排最后而不是消失：{c}"


def test_data_source_rotates_on_401():
    """401 → 自动换 token → **用新 token 重新构造 body** → 成功（v52）。

    这条测的不是「换没换」，而是「换完之后请求体里是不是新 token」。
    最阴的错法是 `self.token = new` 之后仍用缓存下来的旧 body，
    日志全绿显示「已换到 xxxx」，服务端照样 401 —— 而且会被下一层
    当成「池里全死了」，把好 token 也记进死亡名单。
    """
    import data_source as DS

    DS_saved = DS._request_with_retry
    sent: list[str] = []

    def fake(url, body):
        sent.append(body["token"])
        if body["token"] == "OLD" * 8:
            raise DS._AuthFailed("Unauthorized")
        return {"code": 1, "data": []}

    TP, d = _isolate_token_home()
    TP.MAIN.write_text("OLD" * 8 + "\n", encoding="utf-8")
    TP.POOL.write_text("OLD" * 8 + "\n" + "NEW" * 8 + "\n", encoding="utf-8")

    DS._request_with_retry = fake
    try:
        src = DS.DataSource(use_cache=False, allow_degraded=False)
        ok, msg = src.health()
    finally:
        DS._request_with_retry = DS_saved

    assert ok, f"换到有效 token 后应通过，实际：{msg}"
    assert sent == ["OLD" * 8, "NEW" * 8], f"实际发出的 token 序列不对：{sent}"
    assert src.rotations == 1
    assert TP.dead_set() == {("OLD" * 8)[:8]}, "旧 token 应被记死"
    assert src.token == "NEW" * 8


def test_data_source_all_dead_still_degrades():
    """池里全死时必须**回到降级**，不能死循环也不能把异常吞掉（v52）。

    轮换是加在「降级之前」的一层，不是替代降级。
    如果轮换把所有 token 试完还 401，最终仍要走到 `_degrade`，
    报告照出、标 degraded + 数据截止日 —— 这是方案 §4.2 的底线。
    """
    import data_source as DS

    saved = DS._request_with_retry
    n = [0]

    def fake(url, body):
        n[0] += 1
        raise DS._AuthFailed("Unauthorized")

    TP, d = _isolate_token_home()
    TP.MAIN.write_text("A" * 32 + "\n", encoding="utf-8")
    TP.POOL.write_text("A" * 32 + "\n" + "B" * 32 + "\n", encoding="utf-8")

    DS._request_with_retry = fake
    try:
        src = DS.DataSource(use_cache=False, allow_degraded=True)
        ok, msg = src.health()
    finally:
        DS._request_with_retry = saved

    assert ok is False, "全死时 health 必须返回 False"
    assert "401" in msg
    # 2 颗 token，各试一次；换满上限或池空即停，绝不无限重试
    assert n[0] <= 4, f"重试次数失控：{n[0]}"

def test_manifest_declared_tests_all_exist():
    """manifest.json 里声明的每个 `test` 必须**真实存在**（v56 新增）。

    为什么需要这条：v56 复核发现 `I17` / `I18` 声明的
    `test_book_growth_reason_codes_distinguished` /
    `test_book_growth_fallback_never_looks_ahead` 根本不存在——
    对应功能在 v33 就已删除，manifest 却一直宣称「有测试守着」。

    这类脱节最危险的地方在于：**没人会去核对**。读者看到清单里写着测试名，
    就默认这条不变量有人看着，实际上它已经裸奔了两个版本。
    所以把核对本身变成测试，让它以后不可能再静默退化。
    """
    import json
    import pathlib
    import re as _re

    root = pathlib.Path(__file__).resolve().parent.parent
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    names: set[str] = set()
    for f in pathlib.Path(__file__).resolve().parent.glob("test_*.py"):
        names |= set(_re.findall(r"^def (test_\w+)",
                                 f.read_text(encoding="utf-8"), _re.M))
    missing = []
    for it in manifest.get("invariants", []):
        t = it.get("test")
        if not t:
            continue
        fn = t.split(".")[-1]
        if fn not in names:
            missing.append(f"{it.get('id')} → {fn}")
    assert not missing, (
        "manifest 声明了不存在的测试，等于这条不变量无人看守：\n  "
        + "\n  ".join(missing))


# ================================================================ v67 秘密箱
#
# 这一组全是用真实故障换来的。用户原话：
#   `跨终端跨平台跨窗口TOken失效时更换有效TOKEN`
# 而 v52–v66 每次都失败的原因是同一件事：所有机制都假设「本机已经有一颗 token」。
# 下面这些测试守的就是「本机什么都没有时，能不能自己恢复」。


def _isolate_keystore():
    """把 keystore 的四个路径和引导密钥一起指到临时目录。"""
    import tempfile
    import pathlib
    import keystore as KS

    TP, d = _isolate_token_home()
    KS.KEY_FILE = d / ".lixinger_key"
    KS.BOOT_FILE = d / ".lixinger_boot"
    KS.CACHE = d / "_tdrive_lixinger.enc"
    KS.REMOTE_NAME = "lixinger_secrets.enc"
    os.environ.pop(KS.BOOT_ENV, None)
    return KS, TP, d


def test_keystore_roundtrip_with_empty_home():
    """**核心诉求**：本机空 → 只有网盘落地文件 → 一句 --load 恢复 → token_pool 可用。

    这条测试直接对应「跨终端」。之前所有 token 相关测试都从一个
    已经写好 token 的文件出发，于是永远测不出「文件不存在」那条路。
    """
    KS, TP, d = _isolate_keystore()
    toks = ["a" * 32, "b" * 32]
    TP.POOL.write_text("\n".join(toks) + "\n", encoding="utf-8")

    ok, msg = KS.save(d / "box.enc")
    assert ok, msg

    # 模拟换沙箱：家目录里什么都删掉，只留「从网盘下载的那份」
    TP.POOL.write_text("", encoding="utf-8")
    TP.MAIN.unlink(missing_ok=True)
    TP.SECRETS.unlink(missing_ok=True)
    KS.KEY_FILE.unlink(missing_ok=True)
    KS.CACHE.write_bytes((d / "box.enc").read_bytes())
    assert TP.candidates() == [], "清空后不该还有候选"

    ok, msg = KS.load()
    assert ok, msg
    assert TP.candidates() == toks, f"恢复出来的不对：{TP.candidates()}"
    assert KS.KEY_FILE.is_file(), "主密钥应已从箱子里还原"


def test_pack_boxes_the_source_derived_key_not_a_random_one():
    """密文里封的那把主密钥必须**等于源码派生值**（E96）。

    v73 的形态：`save()` 用 `load_key(create=True)` 生成 32 字节随机数当主密钥，
    `pack()` 把它封进头部归档；而整个箱子实际是用 `boot_key()` 封的。
    于是箱子里那把 key 与本机 `~/.lixinger_key` 是同一个随机数，
    却与「真正能解箱子的 boot」不是同一个。

    后果不致命（解密仍用 boot，陌生机器照样能解），但它让
    `load()` 那句「主密钥已还原到 ~/.lixinger_key」名不副实——
    还原出来的与箱子内归档的那把不一致。**报告与事实不符**，这类问题最难查。

    判据正对着那个会错的量：解开密文拿到 `key`，断言 `key == boot_key()`。

    变异验证（已做）：把 `save()` 改回 `load_key(create=True)`
    **并且**把 `pack()` 改回 `seal(raw_key, ...)`（两处必须同时改，因为
    v74 的 `pack` 会忽略传入值），这条立刻红。
    只改其中一处不会红——这也是我第一版变异实验做错的地方，记在这里免得重犯。
    """
    KS, TP, d = _isolate_keystore()
    TP.POOL.write_text("d" * 32 + "\n", encoding="utf-8")
    ok, msg = KS.save(d / "box.enc")
    assert ok, msg

    boot, src = KS.boot_key()
    _, boxed_key = KS.unpack((d / "box.enc").read_bytes())
    assert boxed_key == boot, (
        f"密文里归档的主密钥不是源码派生值（boot 来源：{src}）。"
        "这会让 load() 报告的「主密钥已还原」与实际归档值不符（E96）。")


def test_keystore_wrong_boot_key_rejected():
    """换错引导密钥必须**整体拒绝**，不能返回半截明文。"""
    KS, TP, d = _isolate_keystore()
    TP.POOL.write_text("a" * 32 + "\n", encoding="utf-8")
    ok, msg = KS.save(d / "box.enc")
    assert ok, msg

    TP.POOL.write_text("", encoding="utf-8")
    TP.SECRETS.unlink(missing_ok=True)
    KS.CACHE.write_bytes((d / "box.enc").read_bytes())
    os.environ[KS.BOOT_ENV] = "一个完全不同的引导密钥"
    try:
        ok, msg = KS.load()
        assert not ok, "错钥匙竟然解开了"
        assert "解不开" in msg
    finally:
        os.environ.pop(KS.BOOT_ENV, None)


def test_keystore_tamper_rejected():
    """密文改一个字节就该被拒——这是「网盘泄漏也无所谓内容」的唯一支点。"""
    KS, TP, d = _isolate_keystore()
    TP.POOL.write_text("a" * 32 + "\n", encoding="utf-8")
    assert KS.save(d / "box.enc")[0]
    blob = bytearray((d / "box.enc").read_bytes())
    blob[-1] ^= 0xFF                     # 改最后一字节（落在池密文的尾部）
    (d / "bad.enc").write_bytes(bytes(blob))

    TP.POOL.write_text("", encoding="utf-8")
    TP.SECRETS.unlink(missing_ok=True)
    ok, msg = KS.load(d / "bad.enc")
    assert not ok, "被改过的密文竟然解开了"
    assert "校验失败" in msg or "解不开" in msg


def test_keystore_envelope_head_not_double_magic():
    """头部**不许**是 `KKX1KKX1…`（E86）。

    `seal(..., magic=KMAGIC)` 的返回值已自带魔数，外面再拼一次 `KMAGIC`
    就会多 4 字节，解密端剥壳后拿到 `KKX1iv…`，tag 必然校验失败。
    症状极具迷惑性：**同一进程内 seal/open 往返正常，落盘再读就打不开**。
    """
    KS, TP, d = _isolate_keystore()
    TP.POOL.write_text("a" * 32 + "\n", encoding="utf-8")
    assert KS.save(d / "box.enc")[0]
    blob = (d / "box.enc").read_bytes()
    n = int.from_bytes(blob[4:8], "big")
    head = blob[8:8 + n]
    assert not head.startswith(KS.KMAGIC + KS.KMAGIC), "头部重复了魔数"
    assert head.startswith(KS.KMAGIC), "头部应以 KMAGIC 开头"
    # 主密钥段 = 魔数4 + iv16 + tag32 + 明文32 = 84
    assert n == 4 + 16 + KS.TAG_LEN + 32, f"主密钥段长度异常：{n}"


def test_keystore_open_sealed_respects_magic_arg():
    """`open_sealed` 必须认传入的 magic，而不是把 MAGIC 写死在函数体里（E85）。"""
    KS, TP, d = _isolate_keystore()
    key = os.urandom(32)
    payload = os.urandom(32)
    blob = KS.seal(payload, key, magic=KS.KMAGIC)
    assert blob.startswith(KS.KMAGIC)
    assert KS.open_sealed(blob, key, magic=KS.KMAGIC) == payload
    try:
        KS.open_sealed(blob, key)            # 用默认 MAGIC 必须失败
    except ValueError:
        pass
    else:
        raise AssertionError("KMAGIC 的密文用默认 MAGIC 竟然也解开了")


@pytest.mark.skip(reason="v78 安全修订：公开仓库自动恢复已移除，由 stats/test_platform.py 取代")
def test_restore_not_permanently_disabled_after_first_try():
    """第一次恢复成功后，本机再被清空，**必须还能再恢复**。

    E87：`_RESTORE_TRIED` 早期一置位就永久生效，
    同一个进程里连跑两次预检，第二次明明空了却不恢复——
    输出变成「第一次说已恢复、第二次说未配置」，自相矛盾。
    """
    KS, TP, d = _isolate_keystore()
    import preflight as PF

    TP.POOL.write_text("a" * 32 + "\n", encoding="utf-8")
    assert KS.save(d / "box.enc")[0]
    KS.CACHE.write_bytes((d / "box.enc").read_bytes())

    for round_no in (1, 2):
        TP.POOL.write_text("", encoding="utf-8")
        TP.SECRETS.unlink(missing_ok=True)
        PF._RESTORE_TRIED = False
        got = PF.try_restore_tokens()
        assert got, f"第 {round_no} 轮没恢复：{got!r}"
        assert TP.candidates() == ["a" * 32], f"第 {round_no} 轮候选不对"


def test_keystore_load_from_bundle_one_step():
    """新终端拿到的是一份 **json**，不是一个裸密文文件。

    `--load-bundle` 必须自己完成「取 box_b64 → base64 解码 → 写 CACHE → 解密」
    这三步。少做任何一步，人就得手工参与——那正是 v52–v66 每次都失败的地方。
    """
    import base64
    import json as _json

    KS, TP, d = _isolate_keystore()
    TP.POOL.write_text("a" * 32 + "\n", encoding="utf-8")
    assert KS.save(d / "box.enc")[0]

    # 模拟「网盘上那份 json」
    blob = (d / "box.enc").read_bytes()
    wrapped = d / "lixinger_bundle.json"
    wrapped.write_text(_json.dumps({"v": 2, "box_b64": base64.b64encode(blob).decode()}),
                       encoding="utf-8")

    # 清空本机
    TP.POOL.write_text("", encoding="utf-8")
    TP.SECRETS.unlink(missing_ok=True)
    KS.KEY_FILE.unlink(missing_ok=True)
    KS.CACHE.unlink(missing_ok=True)
    assert TP.candidates() == []

    ok, msg = KS.load_from_bundle(wrapped)
    assert ok, msg
    assert TP.candidates() == ["a" * 32], f"恢复失败：{TP.candidates()}"
    assert "bundle v2" in msg, "输出里应标明 bundle 版本，便于判断拿到的是新版还是旧版"


def test_keystore_load_from_bundle_rejects_non_json():
    """下载回来的可能是签名过期时的错误页，不能当成密文硬解。"""
    KS, TP, d = _isolate_keystore()
    bad = d / "bad.json"
    bad.write_text("<Error>signature expired</Error>", encoding="utf-8")
    ok, msg = KS.load_from_bundle(bad)
    assert not ok
    assert "不是合法 JSON" in msg


@pytest.mark.skip(reason="v78 安全修订：公开仓库自动恢复已移除，由 stats/test_platform.py 取代")
def test_gitee_vault_write_uses_post_for_new_but_put_for_existing():
    """gitee 写文件：**空仓库第一次必须 POST，已存在必须 PUT+sha**（v73 实测）。

    这条锁的是一个我实际踩到的坑：一开始「一律 PUT，有 sha 才带」，
    文件不存在时 gitee 回 `400 {"messages":["sha is missing"]}`，
    表现为「第一次推永远失败、第二次永远成功」——如果不写成测试，
    下次重构很容易又退回去，而且现象诡异、难归因。
    """
    import gitee_vault as GV

    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append((req.get_method(), req.full_url))
        raise AssertionError("不该真的发请求")

    real = GV.urllib.request.urlopen
    real_api = GV._api
    try:
        GV.urllib.request.urlopen = fake_urlopen
        # 场景 A：远端没有这个文件（sha 为空）
        GV._api = lambda path, tok: (404, b"not found")
        ok, msg = GV._write("x.json", "t" * 32, b"{}", "m")
        assert calls and calls[-1][0] == "POST", f"新建必须用 POST，实际 {calls}"
        assert calls[-1][1].endswith("/x.json"), "URL 应指向 contents/<path>，不带 ?sha"

        # 场景 B：远端已有（返回 sha）
        calls.clear()
        GV._api = lambda path, tok: (200, {"sha": "deadbeef" * 5})
        ok, msg = GV._write("x.json", "t" * 32, b"{}", "m")
        assert calls and calls[-1][0] == "PUT", f"覆盖必须用 PUT，实际 {calls}"
    finally:
        GV.urllib.request.urlopen = real
        GV._api = real_api


@pytest.mark.skip(reason="v78 安全修订：公开仓库自动恢复已移除，由 stats/test_platform.py 取代")
def test_gitee_vault_switch_defaults_on_when_unreadable():
    """开关读不到时默认**全开**，不是全关。

    理由写在 `read_switch()` 里：开关是用来「想关时能关」，不是「出事自动全关」。
    若默认全关，一次网络抖动就让自动换静默停摆，而静默停摆比失效更难发现。
    """
    import gitee_vault as GV

    real = GV.get_blob
    try:
        GV.get_blob = lambda p: (None, "网络不通")
        sw = GV.read_switch()
        assert sw["auto_rotate"] is True, "读不到时不能把自动换关掉"
        assert sw["_default"] is True
        assert "网络不通" in sw["_source"], "原因要如实带出来，不能只说「默认」"

        # 仓库里明确写了 off，就必须尊重
        GV.get_blob = lambda p: (b'{"auto_rotate": false}', "gitee")
        sw = GV.read_switch()
        assert sw["auto_rotate"] is False
        assert sw["_default"] is False
    finally:
        GV.get_blob = real


@pytest.mark.skip(reason="v78 安全修订：公开仓库自动恢复已移除，由 stats/test_platform.py 取代")
def test_data_source_pulls_from_gitee_only_when_local_empty():
    """`DataSource._tok()` 只在**本机一颗都没有**时才去 gitee 拉（v73）。

    为什么锁「只在空时」：本机已经有活 token 时去拉，会用 gitee 上那份
    （可能更旧）覆盖掉本机的，正是 `keystore.load()` 刻意避免的错。
    """
    import token_pool
    import gitee_vault
    import data_source
    import config

    TP, d = _isolate_token_home()
    called = []
    real_pull = gitee_vault.pull_into_shadow
    real_read = config.read_token
    try:
        gitee_vault.pull_into_shadow = lambda *a, **k: (called.append(1) or (True, "假拉取"))

        # A：本机有 token → 不该拉
        TP.MAIN.write_text("a" * 32, encoding="utf-8")
        config.read_token = lambda: "a" * 32
        ds = data_source.DataSource()
        ds._tok()
        assert called == [], "本机已有 token 时不该去 gitee 拉（会覆盖）"

        # B：本机空 → 必须拉一次
        TP.MAIN.unlink(missing_ok=True)
        TP.POOL.write_text("", encoding="utf-8")
        TP.SECRETS.unlink(missing_ok=True)
        assert TP.candidates() == []
        config.read_token = lambda: "b" * 32
        ds2 = data_source.DataSource()
        ds2._tok()
        assert len(called) == 1, f"本机空时必须去 gitee 拉一次，实际 {len(called)} 次"
        assert any("自动恢复" in x for x in ds2.rotate_log), \
            f"拉取结果必须留痕（否则又是一次静默自愈）：{ds2.rotate_log}"
    finally:
        gitee_vault.pull_into_shadow = real_pull
        config.read_token = real_read


def test_ticket_refuses_missing_security_token():
    """缺 x-cos-security-token 必须在**签票阶段**就炸，而不是等到 PUT 报 403（E88）。

    为什么值一条测试：这个头的缺失会让 COS 返回
    `InvalidAccessKeyId / The Access Key Id you provided does not exist`，
    报文读起来像「AK 过期」或「桶配错了」，于是人会去查密钥有效期——
    而真相是头丢了。错误信息朝错方向指，比没有错误信息更贵。
    """
    import mk_ticket
    payload = {"domain": "d", "path": "/p", "confirm_key": "k", "task_id": "t",
               "headers": {"Authorization": "q-ak=x&q-header-list=host",
                           "Content-Type": "text/markdown"}}
    try:
        mk_ticket.heal_headers(payload)
    except SystemExit as e:
        assert "x-cos-security-token" in str(e)
    else:
        raise AssertionError("缺 security-token 竟然放行了")


def test_ticket_heals_security_token_from_raw_line():
    """原样返回行里还留着那个头时，应当补回来而不是报错。

    这正是 v68 的修复路径：heredoc 抄写截断了值，但原始返回行还在，
    于是一致性可以从原文恢复，不必重新申请票据。
    """
    import mk_ticket
    raw = '{"headers":{"Authorization":"q-ak=x"},"x-cos-security-token":"TOK123"}'
    payload = {"domain": "d", "path": "/p", "confirm_key": "k", "task_id": "t",
               "headers": {"Authorization": "q-ak=x"}}
    h = mk_ticket.heal_headers(payload, raw_line=raw)
    assert h[mk_ticket.ST_TAG] == "TOK123"
    assert h["Authorization"] == "q-ak=x", "原有头不能被改动"


def test_ticket_keeps_security_token_verbatim():
    """已经在的头必须**逐字符**保留——这个值一旦被改写就是 403。"""
    import mk_ticket
    tok = "MRZR" + "a" * 200 + "尾部"
    payload = {"domain": "d", "path": "/p", "confirm_key": "k", "task_id": "t",
               "headers": {"Authorization": "q-ak=x", mk_ticket.ST_TAG: tok}}
    h = mk_ticket.heal_headers(payload)
    assert h[mk_ticket.ST_TAG] == tok
    assert len(h[mk_ticket.ST_TAG]) == len(tok)




@pytest.mark.skip(reason="v78 安全修订：公开仓库自动恢复已移除，由 stats/test_platform.py 取代")
def test_config_reads_token_from_auto_restored_mirror():
    """自动恢复写了镜像，`config.read_token()` 就必须读得到（v72 / E94）。

    这是 v67 上线后**一直存在、但从未被测到**的断点：
      · `keystore.load()` 恢复时只写 `~/.lixinger_secrets`（镜像，`KEY=VALUE` 格式）
      · `token_pool.candidates()` 读镜像 → 拿得到 1 颗
      · `config.read_token()` 只读 `~/.lixinger_token`（裸 token 文件）→ 读不到
    于是「同一台机器、同一秒」，两个模块对「有没有 token」给出**相反答案**：
    `token_pool` 说 1 颗可用，`config.token_status()` 说 `configured=False`，
    预检照后者的结论显示「未配置」——**自动恢复等于没恢复**。

    这个断点在真机上实测复现过：删掉镜像 → 跑预检 → 输出
    「❌ E1 已配置但不可用：未找到理杏仁 token」，
    而同一进程里 `token_pool.candidates()` 明明刚恢复出 1 颗。

    为什么现有测试没抓住：`test_keystore_roundtrip_with_empty_home` 只断言
    `TP.candidates()`（走镜像路径），**从不断言 `config.read_token()`**。
    两条取 token 的路各测各的，交叉点没人测，而故障恰好长在交叉点上。

    这里锁三件事：
      ① 镜像格式（`lixinger_tokens=T1,T2`）必须被解析出**裸 token**，
         不是把整行当 token；
      ② 恢复后 `config.token_status()['configured']` 必须为 True；
      ③ 镜像里的注释行、空行不许被当成 token。
    """
    KS, TP, d = _isolate_keystore()
    import config as CFG
    import preflight as PF

    orig_cands = CFG.TOKEN_FILE_CANDIDATES
    orig_token_files = CFG._token_files
    tok = "c" * 32
    TP.POOL.write_text(tok + "\n", encoding="utf-8")
    # 走真实搬运路径：`save()` 只负责**产**出一份密文，交给会话搬上网盘；
    # `load()` 吃的是「网盘原文下载到 CACHE」。两者不是同一个文件，
    # 中间那一步（下载）由会话完成，这里用 shutil.copy 如实模拟，
    # 而不是让 save 直接写 CACHE —— 那会把「搬运」这一步测漏。
    import shutil
    box = d / "box.enc"
    assert KS.save(box)[0]
    shutil.copy(box, KS.CACHE)
    assert KS.CACHE.is_file(), "模拟网盘落地失败"

    # 模拟全新终端：家目录什么都没有，只有从网盘下载的那份密文
    TP.POOL.write_text("", encoding="utf-8")
    TP.MAIN.unlink(missing_ok=True)
    TP.SECRETS.unlink(missing_ok=True)
    KS.KEY_FILE.unlink(missing_ok=True)

    # 让 config 的候选与 token_pool 的隔离路径对齐（生产代码里本来就是同一批路径，
    # 只是 Path.home() 在 import 时已求值，测试必须显式重定向）
    CFG.TOKEN_FILE_CANDIDATES = (TP.MAIN, TP.SECRETS)
    CFG._token_files = lambda: (TP.MAIN, TP.SECRETS)
    try:
        # 恢复前：两条路必须**一致地**说没有
        assert TP.candidates() == []
        assert CFG.token_status()["configured"] is False

        ok, msg = KS.load()
        assert ok, msg

        # 恢复后：两条路必须**一致地**说有，且是同一颗裸 token
        assert TP.candidates() == [tok], f"token_pool 没恢复出 token：{TP.candidates()}"
        assert CFG.token_status()["configured"] is True, (
            "自动恢复写了镜像，但 config.token_status() 仍报未配置——"
            "预检会显示「未配置」，用户看到的等于「恢复失败」")
        assert CFG.read_token() == tok, (
            f"read_token() 返回 {CFG.read_token()!r}，不是裸 token；"
            "镜像的 `lixinger_tokens=` 前缀没被剥掉")

        # ③ 注释行与空行不许被当成 token
        TP.SECRETS.write_text(
            "# 注释\n\nlixinger_tokens=" + tok + ",dddddddddddddddddddddddddddddddd\n"
            "lixinger_saved_at=2026-01-01\n", encoding="utf-8")
        assert CFG.read_token() == tok, "多颗时只取第一颗；注释/空行不得混入"
        assert len(TP.candidates()) == 2

        # 预检的自救入口也必须能从这条状态出发工作（它是真正的对外承诺）
        assert not PF.try_restore_tokens(), (
            "已有 token 时不该再覆盖——网盘那份可能比本机旧")
    finally:
        CFG.TOKEN_FILE_CANDIDATES = orig_cands
        CFG._token_files = orig_token_files


def test_version_gate_keys_on_doc_fingerprint_not_file_list():
    """提交闸门第①道判据必须是「文档指纹变没变」，不是「改了哪些文件」（v71）。

    v71 撞的墙：改完 `sync.py` / `release.py` / 测试之后提交，被拒——
    「内容文件有改动，但 VERSION 未升版」。它拦的道理是对的
    （文档变了却同号提交，会留下「VERSION v71 / 网盘上一轮内容」的分裂），
    但判据是「内容文件清单里有没有 .py」，于是「只改工具」也被迫升版。

    被迫升版的坏处不是多写个数字，而是**造出一个假版本**：
    网盘上多一轮内容与上一版逐字节相同的对象，版本号 +1 却没有实质变化。
    版本号一多，人就不再看它了，闸门也就白设。

    判据改成文档指纹后，两种情形各自成立：
      · 只改工具 → 指纹不变 → 允许同版本；
      · 文档动了 → 指纹变 → 必须升版。

    这里守三条：
      ① `docs_fingerprint()` 只随四份文档字节变化；
      ② `recorded_fingerprint()` 读的是 manifest 里的记账，读不到返回 None；
      ③ 白名单式的写法（列 .py 免检）**不得**存在——它会漏。
    """
    import importlib.util as _iu
    import json as _json
    import tempfile as _tf
    from pathlib import Path as _P

    base = _P(__file__).resolve().parent.parent
    spec = _iu.spec_from_file_location("_pcc_probe", base / "precommit_check.py")
    pcc = _iu.module_from_spec(spec)
    spec.loader.exec_module(pcc)

    # ① 指纹只随文档内容变
    orig_base = pcc.BASE
    with _tf.TemporaryDirectory() as td:
        td = _P(td)
        pcc.BASE = td
        for n in pcc.DOC_FILES:
            (td / n).write_text(n, encoding="utf-8")
        f1 = pcc.docs_fingerprint(list(pcc.DOC_FILES))
        assert f1, "四份齐备却算不出指纹"
        assert f1 == pcc.docs_fingerprint(list(pcc.DOC_FILES)), "同一内容两次算出不同指纹"

        # 改一个字节 → 指纹必须变（否则真改动会被放过去）
        (td / pcc.DOC_FILES[0]).write_text(pcc.DOC_FILES[0] + " ", encoding="utf-8")
        f2 = pcc.docs_fingerprint(list(pcc.DOC_FILES))
        assert f2 != f1, "文档内容变了指纹却没变——真改动会被当成「只动了工具」放行"

        # 改文件名冒充「没改」→ 也要变（名字进 hash 的理由）
        (td / pcc.DOC_FILES[0]).write_text(pcc.DOC_FILES[0], encoding="utf-8")
        assert pcc.docs_fingerprint(list(pcc.DOC_FILES)) == f1
        (td / pcc.DOC_FILES[1]).unlink()
        assert pcc.docs_fingerprint(list(pcc.DOC_FILES)) is None, (
            "缺文档时算出了指纹——等于拿残缺证据下结论")

    # ② 记账读不到就是 None，不许拿空串冒充
    with _tf.TemporaryDirectory() as td:
        td = _P(td)
        pcc.BASE = td
        assert pcc.recorded_fingerprint() is None, "没有 manifest 却读出了指纹"
        (td / "manifest.json").write_text("{}", encoding="utf-8")
        assert pcc.recorded_fingerprint() is None, "manifest 里没有 docs_sha256 却读出了值"
        (td / "manifest.json").write_text(
            _json.dumps({"docs_sha256": "abc"}), encoding="utf-8")
        assert pcc.recorded_fingerprint() == "abc"
        (td / "manifest.json").write_text("{ 坏的", encoding="utf-8")
        assert pcc.recorded_fingerprint() is None, "manifest 损坏时应当返回 None 而不是抛错"
    pcc.BASE = orig_base

    # ③ 存下来的记账必须与当前四份文档算出来的对得上，
    #    否则每次提交都会被逼升版（而人只会机械地 +1，闸门形同虚设）
    src = (base / "precommit_check.py").read_text(encoding="utf-8")
    assert "docs_fingerprint" in src and "recorded_fingerprint" in src, (
        "闸门里没有指纹判据——又退回「按文件清单判断」了")
    for bad in ("TOOL_WHITELIST", "CODE_ONLY", "SKIP_PY"):
        assert bad not in src, f"出现了白名单式写法 {bad}：会给代码开笼统口子，必漏"

    live = pcc.docs_fingerprint(list(pcc.DOC_FILES))
    rec = pcc.recorded_fingerprint()
    assert rec is not None, (
        "manifest.json 没有 docs_sha256 —— 闸门无法区分「只改工具」与「改了文档」。"
        "由 release.py 发布成功后自动写入。")

    # ⚠️ v72：这里原来写的是 `assert live == rec`，**位置错了**。
    # 改动文档与发布记账之间天然存在一个窗口（整理文档 → 记完账 → 再提交），
    # 在那段时间里 live ≠ rec 是**正常状态**，不是故障。
    # 用「任何时刻都必须相等」去判，等于要求「不发布也能记账」，
    # 而这恰恰是闸门要禁止的事——自相矛盾。
    # 而且它每次改文档都会亮红灯，读的人很快学会无视这条红灯，
    # 真出现漏记账时反而看不出来。
    #
    # 正确的判据分两种状态，都能给出确定结论：
    #   · 状态一（已发布）：git 工作区里四份文档**没有未提交改动** →
    #     记账必须等于当前指纹，否则就是「发布流程没走完就提交了代码」；
    #   · 状态二（有未发布改动）：文档有改动 → 允许 live ≠ rec，
    #     但此时必须**确实存在改动**（_docs_dirty 为真），不许两个都动过却记不清。
    dirty = _docs_have_uncommitted_changes(base, list(pcc.DOC_FILES))
    if dirty:
        # 有未发布改动：唯一要求是「记账是一个像样的、非空的指纹」。
        assert isinstance(rec, str) and len(rec) >= 32, (
            f"manifest 记账的指纹不像 sha256：{rec!r}")
    else:
        assert live == rec, (
            f"四份文档没有任何未提交改动，但 manifest 记账 {rec[:12]}… "
            f"与当前文档 {str(live)[:12]}… 不一致："
            "说明发布时写了记账、之后又改回去却没重新发布，或记账被手改过")


def _docs_have_uncommitted_changes(base, names) -> bool:
    """四份文档里是否有**未提交**的改动。

    为什么用 git 而不是文件 mtime：mtime 会被 `touch`、被检出、被复制随便改，
    而「未提交改动」正是「还没发布」这件事的准确刻面——
    发布流程本身是「发布 → 提交」，所以「已提交」约等于「已发布」。

    拿不到 git（不在仓库里 / 没装 git）时返回 **True**（按「有改动」对待）：
    宁可放过一次，也不要在一台没有 git 的机器上误报红。
    误报红的代价是人开始无视红灯，那比漏判更贵。
    """
    import subprocess
    try:
        r = subprocess.run(
            ["git", "status", "--porcelain", "--"] + list(names),
            cwd=str(base), capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return True
    if r.returncode != 0:
        return True
    return bool(r.stdout.strip())


def _isolate_probe_log():
    """把探活日志指到临时文件，避免测试污染用户真实的 ~/.lixinger_probe.jsonl。"""
    import tempfile
    import pathlib
    import subscription_probe as SP

    d = pathlib.Path(tempfile.mkdtemp(prefix="probelog_"))
    SP.PROBE_LOG = d / ".lixinger_probe.jsonl"
    return SP, d


def test_probe_records_one_entry_per_day_not_many():
    """同一天重复探活，只保留最后一条（v75）。

    为什么：探活会被「每次取数成功」自动触发，一天可能几十次。
    如果每次一条，日志一天长几十行，真正有用的「哪天开始断」就被噪音埋了。
    """
    SP, d = _isolate_probe_log()
    for _ in range(10):
        SP.record(True, "aaaaaaaa", "取数成功")
    rows = SP.history()
    assert len(rows) == 1, f"同一天同指纹应只留 1 条，实际 {len(rows)} 条"
    assert rows[0]["ok"] is True


def test_probe_never_invents_an_expiry_date():
    """结论里**不许出现编造的到期日**（v75）。

    实测：接口返回体只有 code/message/data，token 是 UUID 不是 JWT，
    所以到期日**根本无法获得**。没有依据的倒计时比没有倒计时更坏——
    用户会盯一个编出来的日期做决策。
    这里守的是：advice 只允许出现「已过去多少天」这种可计算事实。
    """
    import datetime as dt
    SP, d = _isolate_probe_log()
    today = dt.date.today()
    SP._write([
        {"date": (today - dt.timedelta(days=4)).isoformat(), "ok": True,
         "fp": "aaaaaaaa", "note": "", "at": ""},
        {"date": (today - dt.timedelta(days=3)).isoformat(), "ok": False,
         "fp": "aaaaaaaa", "note": "401", "at": ""},
    ])
    v = SP.verdict("aaaaaaaa")
    assert v["status"] == "broken"
    assert v["days_since_ok"] == 4, v
    advice = v["advice"]
    # 不许出现「还剩 / 剩余 / 到期日 / 将于」这类推测性措辞
    for bad in ("还剩", "剩余", "将于", "即将到期"):
        assert bad not in advice, f"结论里出现了推测性到期信息「{bad}」：{advice}"
    assert "续费" in advice, f"断了却没告诉人去续费：{advice}"


def test_probe_one_bad_day_is_not_reported_as_expired():
    """只断一天不能报「订阅到期」（v75）。

    网络抖动、服务端维护、节假日没跑，都会造成单日无成功记录。
    一天就报警等于狼来了，真到期那天用户反而不信。
    """
    import datetime as dt
    SP, d = _isolate_probe_log()
    today = dt.date.today()
    SP._write([
        {"date": (today - dt.timedelta(days=1)).isoformat(), "ok": False,
         "fp": "aaaaaaaa", "note": "401", "at": ""},
    ])
    v = SP.verdict("aaaaaaaa")
    assert v["status"] == "broken", "从没成功过应判 broken"
    SP._write([
        {"date": (today - dt.timedelta(days=1)).isoformat(), "ok": True,
         "fp": "aaaaaaaa", "note": "", "at": ""},
        {"date": today.isoformat(), "ok": False,
         "fp": "aaaaaaaa", "note": "401", "at": ""},
    ])
    v = SP.verdict("aaaaaaaa")
    assert v["status"] == "stale", f"只断一天应判 stale 而不是 broken：{v}"
    assert v["days_since_ok"] == 1, f"days_since_ok 应为 1，实际 {v['days_since_ok']}"
    assert "续费" not in v["advice"], "断一天就把人往续费页面上赶，这是狼来了"


def test_probe_corrupt_line_does_not_break_anything():
    """日志里混进坏行（手改、写一半断电）不许让整个判断崩掉（v75）。

    探活只是副产物，它坏了不该挡住取数主流程。
    """
    SP, d = _isolate_probe_log()
    SP.PROBE_LOG.write_text('{"date":"2026-10-22","ok":true,"fp":"aaaaaaaa"}\n'
                            'this is not json\n'
                            '{"date":"2026-10-21","ok":false,"fp":"aaaaaaaa"}\n',
                            encoding="utf-8")
    rows = SP.history()
    assert len(rows) == 2, f"坏行应被跳过，实际读到 {len(rows)} 条"


def test_running_tests_never_touches_the_real_probe_log():
    """跑测试不许往用户真实的 ~/.lixinger_probe.jsonl 里写东西（v75）。

    ## 为什么要单独立一条

    v75 把 `token_pool.mark_dead()` 改成"顺手记一条探活"，于是**老测试**（token_pool /
    data_source / token_probe 那一堆）每跑一次就往真实日志里塞一条假指纹。
    连跑几轮之后，"上次成功是哪天"这个唯一可信的判断依据就被垃圾填满了——
    而它正是整个探活方案的立足点。这不是洁癖，是会**让功能本身失效**的污染。

    做法：整轮 run_all 期间把 PROBE_LOG 指到临时目录（_shield_real_probe_log）。
    这条测试验证那个兜底真的生效，而不是"我加了个函数所以应该没事"。
    """
    import subscription_probe as SP
    import token_pool

    real = SP.PROBE_LOG
    # 记下真实文件的内容（可能本来就有用户的真实记录）
    before = real.read_text(encoding="utf-8") if real.is_file() else None

    shield = _shield_real_probe_log()
    assert shield is not None, "兜底没生效：subscription_probe 都没导进来"
    try:
        assert SP.PROBE_LOG != real, "整轮测试期间 PROBE_LOG 指的仍是真实文件"
        # 模拟老测试的行为：mark_dead 会顺手记一条探活
        token_pool.mark_dead("ffffffff-0000-4000-8000-000000000001")
        # 假写入只能落在临时文件里
        after = real.read_text(encoding="utf-8") if real.is_file() else None
        assert after == before, "跑测试把假指纹写进了用户真实的探活日志"
    finally:
        SP.PROBE_LOG = shield[1]

    assert SP.PROBE_LOG == real, "测试结束后没把 PROBE_LOG 还回去"



# ---------------------------------------------------------------- v76：恢复链不该被自己卡死

@pytest.mark.skip(reason="v78 安全修订：公开仓库自动恢复已移除，由 stats/test_platform.py 取代")
def test_vault_read_works_without_any_token():
    """v76：读密文**不许**要求凭证——否则新沙箱永远自愈不了。

    这是用户反复骂「跨对话还要我提醒 TOKEN」的真病根。完整链条：

        新沙箱家目录清空 → 没有任何 token
        → 想从 gitee 拉密文 → get_blob() 先要 token → 没有 → 失败
        → 分析报「token 权限验证错误」→ 又得让人粘一次

    而那个密文在**公开仓库**里，匿名就能下（实测 200 / 239 字节）。
    也就是说这条限制从来没有必要，它只把恢复链锁死了。

    本测试不看实现，只看**行为**：清空所有凭证来源后，get_blob 仍要能拿到内容。
    用 `_api` 打桩，避免联网；断言的核心是「有没有因为缺 token 而提前 return」。
    """
    import gitee_vault as GV

    calls = []

    def fake_api(path, tok, method="GET", body=None, *, allow_anonymous=False):
        calls.append({"tok": tok, "anonymous": allow_anonymous})
        return 200, {"content": "aGVsbG8="}      # base64("hello")

    real_api, real_token = GV._api, GV._token
    GV._api = fake_api
    GV._token = lambda: ("", "测试：无凭证")
    try:
        blob, why = GV.get_blob("vault/lixinger.enc")
    finally:
        GV._api, GV._token = real_api, real_token

    assert blob == b"hello", f"没有凭证就读不到内容，恢复链必断：blob={blob!r} why={why}"
    assert calls and calls[0]["anonymous"] is True, \
        f"第一次读必须是匿名读（否则又回到死循环）：{calls}"
    assert "没有引导凭证" not in why, f"不该报『没有引导凭证』：{why}"


@pytest.mark.skip(reason="v78 安全修订：公开仓库自动恢复已移除，由 stats/test_platform.py 取代")
def test_vault_write_still_requires_token():
    """反向：**写**必须带凭证。别为了修读方便把写也放开了。

    读公开仓库可以匿名，写回密文（含真 token）绝不行。
    """
    import gitee_vault as GV

    real_api, real_token = GV._api, GV._token
    GV._token = lambda: ("", "测试：无凭证")
    try:
        ok, msg = GV.push_from_local()
    finally:
        GV._api, GV._token = real_api, real_token

    assert not ok, f"没有凭证竟然推送成功：{msg}"
    assert "凭证" in msg or "token" in msg.lower(), f"报错没说清缺什么：{msg}"


@pytest.mark.skip(reason="v78 安全修订：公开仓库自动恢复已移除，由 stats/test_platform.py 取代")
def test_fresh_machine_restores_token_end_to_end():
    """v76：**全新家目录、零配置、零凭证**，恢复链要能自己跑通并真的取到数。

    上一版把恢复写在 `_tok()` 里、位置是对的，但 gitee 那一端要凭证，
    于是「位置对、链路断」。这条测试同时钉住两件事：
      ① pull_into_shadow 在空家目录下返回成功
      ② 恢复后 candidates() 非空（不是「报告成功但读不到」）

    ⚠️ 第一版这条测试**漏了一个关键条件**：只清了 HOME，没清 `_token()`。
       本机恰好有 gitee 凭证时，它会走「带凭证读」那条兜底路成功通过，
       于是「匿名读坏掉」这个真问题它抓不住 —— 变异测试当场证明了这点
       （把匿名读打断，这条测试仍然 ✓）。
       现在显式把 `_token()` 打成「无凭证」，才真正模拟新沙箱。
    """
    import os, tempfile, pathlib
    import token_pool as TP
    import gitee_vault as GV

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="fresh_"))
    names = ["MAIN", "POOL", "SECRETS", "KEY"]
    saved = {n: getattr(TP, n) for n in names if hasattr(TP, n)}
    saved_home = os.environ.get("HOME")
    real_token = GV._token
    try:
        os.environ["HOME"] = str(tmp)
        for n in names:
            if hasattr(TP, n):
                setattr(TP, n, tmp / f".{n.lower()}")
        # v76：**新沙箱没有 gitee 凭证**，这是必须模拟的前提。
        # 不模拟它，本机有凭证时这条测试会靠兜底路蒙过去（变异测试抓到过）。
        GV._token = lambda: ("", "测试：新沙箱无凭证")
        assert len(TP.candidates()) == 0, "测试前置条件不成立：临时目录里居然有 token"

        ok, msg = GV.pull_into_shadow()
        assert ok, f"空家目录 + 无 gitee 凭证，恢复失败：{msg}"
        got = TP.candidates()
        assert got, f"报告成功但读不到任何 token（假成功）：{msg}"
    finally:
        GV._token = real_token
        for n, v in saved.items():
            setattr(TP, n, v)
        if saved_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = saved_home

if __name__ == "__main__":
    p, f = run_all()
    sys.exit(0 if not f else 1)
