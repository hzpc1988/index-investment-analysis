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
import os
import sys

# 允许直接运行本文件（python3 stats/test_stats.py）
if __name__ == "__main__" and __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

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
    from stats.calendar import TradingCalendar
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

    本测试锁两件事：
      ① 闭合检查确实抓不到口径错误（诚实承认它的无能）
      ② `consistency_check` 用账本口径独立复算，**能**抓到
    """
    from stats.attribution import (
        closure_check, consistency_check, FundamentalCrossCheck, attribute_one)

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

    # ② 一致性检查能抓到：账本只说 +10%，隐含却说 +28.87%
    fake = [
        FundamentalCrossCheck(suite="PE", implied=s.pe.dln_fundamental,
                              book=math.log(1.1001), gap=s.pe.dln_fundamental - math.log(1.1001)),
        FundamentalCrossCheck(suite="PB", implied=s.pb.dln_fundamental,
                              book=math.log(1.10), gap=s.pb.dln_fundamental - math.log(1.10)),
    ]
    alerts = consistency_check(fake)
    assert any("PB" in a for a in alerts), (
        "隐含 +61.4% 与账本 +9.5% 差 52pct，必须报警；实际：" + repr(alerts))

    # 顺带锁死：账本不可算时要提示，不能静默当成"通过"
    missing = [FundamentalCrossCheck(suite="PS", implied=0.3, book=None, gap=None)]
    assert consistency_check(missing), "账本不可算必须提示，不能静默放行"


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


def test_book_growth_reason_codes_distinguished():
    """E37：账本不可算必须能分清「上游空」/「数值≤0」/「起点没夹好」。

    真实数据里 PE/PS 的账本口径全报「不可算」，原来只有一句话
    "财务缺失或负基数"——把三件完全不同的事混成一件：
      · 上游接口该期就是空（理杏仁 2005Q2 的 np.ttm/toi.ttm 双缺）
      · 端点净利润为负，取不了对数（Q29，数学限制不是错）
      · 我们的窗口起点比财务最早可见日还早（流程问题，该修）
    分不清就无法判断「要不要改代码」。
    """
    import datetime as dt

    from contracts import FinPoint
    from stats.attribution import book_growth_detail

    recs = [
        FinPoint(period=dt.date(2005, 3, 31), visible_from=dt.date(2005, 5, 1),
                 np_ttm=None, equity=100.0),
        FinPoint(period=dt.date(2005, 6, 30), visible_from=dt.date(2005, 8, 31),
                 np_ttm=None, equity=110.0),
        FinPoint(period=dt.date(2005, 9, 30), visible_from=dt.date(2005, 10, 31),
                 np_ttm=-5.0, equity=120.0),
        FinPoint(period=dt.date(2005, 12, 31), visible_from=dt.date(2006, 4, 29),
                 np_ttm=20.0, equity=130.0),
    ]
    # 起点那一期 np 为空、且 730 天内找不到有值的更早期 → upstream
    ln, _p0, _p1, why = book_growth_detail(
        recs, "np_ttm", dt.date(2005, 9, 1), dt.date(2006, 5, 1))
    assert ln is None and why == "upstream", (ln, why)

    # 起点落在负利润那一期 → nonpos（不是 upstream，改代码也修不好）
    ln, _p0, _p1, why = book_growth_detail(
        recs, "np_ttm", dt.date(2005, 11, 1), dt.date(2006, 5, 1))
    assert ln is None and why == "nonpos", (ln, why)

    # equity 全程有值 → ok，且对数差分正确
    ln, _p0, _p1, why = book_growth_detail(
        recs, "equity", dt.date(2005, 9, 1), dt.date(2006, 5, 1))
    assert why == "ok" and abs(ln - math.log(130.0 / 110.0)) < 1e-12, (ln, why)

    # 起点早于全部可见日 → no_start
    ln, _p0, _p1, why = book_growth_detail(
        recs, "equity", dt.date(2004, 1, 1), dt.date(2006, 5, 1))
    assert ln is None and why == "no_start", (ln, why)


def test_book_growth_fallback_never_looks_ahead():
    """起点该字段为空时允许**往前**回退一期，但绝不能往后取。

    回退是必要的：`visible_as_of(d0)` 取的是整期，本期 np.ttm 空不代表上期也空。
    真实数据实测 d0=2005-09-16 → 2005Q2（np/rev 双缺），往前一期 2004-12-31 齐。
    但回退必须单向：往后的期 `visible_from > d0`，那就是前视偏差。
    """
    import datetime as dt

    from contracts import FinPoint
    from stats.attribution import book_growth_detail

    recs = [
        FinPoint(period=dt.date(2004, 12, 31), visible_from=dt.date(2005, 5, 1),
                 np_ttm=100.0),
        FinPoint(period=dt.date(2005, 6, 30), visible_from=dt.date(2005, 8, 31),
                 np_ttm=None),
        FinPoint(period=dt.date(2005, 9, 30), visible_from=dt.date(2005, 10, 31),
                 np_ttm=200.0),
    ]
    d0 = dt.date(2005, 9, 16)          # 可见到 2005Q2（空）
    ln, p0, _p1, why = book_growth_detail(
        recs, "np_ttm", d0, dt.date(2005, 11, 1))
    assert why == "ok", why
    assert p0 == dt.date(2004, 12, 31), p0     # 回退到有值的期
    assert recs[0].visible_from <= d0           # 必须早于 d0，绝不能是 2005-10-31 那期
    assert abs(ln - math.log(200.0 / 100.0)) < 1e-12


def test_dedupe_collapses_same_template():
    """36 行 × 3 套的同类提示必须归并成一条。

    真实数据下 PB 隐含−账本在 12 个 N 上都超 ±40pct，原样列出刷出几十条
    一模一样的提示，读者只会跳过——噪音等于没提示。
    """
    from report import dedupe_alerts as dedupe   # 展示决策归报告层（架构复核意见 C）

    alerts = [f"[PB] 隐含 {x:+.2f}pct 与账本 +360.00pct 相差 -180.00pct，超过 40pct —— 可疑"
              for x in (150.1, 155.2, 160.3)]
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


def test_cross_check_window_start_not_before_first_visible():
    """窗口起点被夹到财务最早可见日之后，账本两端才不会取到空期。

    E37：真实数据低位代表交易起点 2005-09-15，`visible_as_of` 取到 2005Q2
    那一期，而该期 np.ttm/toi.ttm 双缺。夹取后起点不早于 `earliest_visible`。
    """
    import datetime as dt

    from contracts import FinPoint
    from stats.attribution import earliest_visible

    recs = [FinPoint(period=dt.date(2004, 9, 30), visible_from=dt.date(2004, 11, 1)),
            FinPoint(period=dt.date(2005, 6, 30), visible_from=dt.date(2005, 8, 31))]
    assert earliest_visible(recs) == dt.date(2004, 11, 1)
    assert earliest_visible([]) is None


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
    "test_book_growth_reason_codes_distinguished",
    "test_book_growth_fallback_never_looks_ahead",
    "test_dedupe_collapses_same_template",
    "test_zone_time_spans_flags_concentration",
    "test_offline_reads_freshly_fetched_cache",
    "test_cross_check_window_start_not_before_first_visible",
    "test_version_anchor_preserves_bold_markers",
    "test_wide_table_has_scroll_affordance",
]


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


def run_all(verbose: bool = True):
    """运行本模块所有测试。

    显式白名单而不是 globals() 扫描——扫描会把偶然以 test_ 开头的对象也抓进来，
    在 CI 里不可预期。
    """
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
    if verbose:
        print(f"\n通过 {passed} / 失败 {len(failed)}")
    return passed, failed


if __name__ == "__main__":
    p, f = run_all()
    sys.exit(0 if not f else 1)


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
