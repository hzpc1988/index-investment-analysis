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
]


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
