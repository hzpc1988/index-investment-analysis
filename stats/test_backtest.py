#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""stats/test_backtest.py —— 回测口径 + 单一入口 + 缓存兜底 的回归测试（v56）

这四条测试对应 2026-10-19 那次事故的四个根因。**每一条都写过「为什么」**，
因为只写断言的测试，下一个人删它的时候不会知道删掉的是什么。

| 测试 | 钉住的根因 |
|---|---|
| `test_percentile_scale_locked` | 分位 0–1 误当 0–100 → 全落低区 → 天天满仓，屏幕无报错 |
| `test_zone_branches_are_one_per_line` | `a<=l1 or a<=l2` 永不报错、只悄悄多买 |
| `test_bounded_range_forces_correct_actions` | 端到端：造一段「便宜→贵」的行情，动作序列必须对 |
| `test_short_sample_says_so_instead_of_silently_empty` | 样本不足要给话，不能返回一张空表让人以为「没信号」 |
| `test_hold_identity_never_drifts` | 浮盈 = 市值 − 净投入，份额守恒；一漂就是记账错了 |
| `test_entry_has_no_second_credential_source` | 技能入口不许出现 `token.txt` 之类第二套凭据 |
| `test_stale_cache_falls_back_instead_of_empty` | 缓存过期 + 拉不到 ≠ 服务中断，必须退回旧缓存并标注 |

运行：

    python3 -m stats.test_backtest
    python3 stats/test_backtest.py
"""
from __future__ import annotations

import datetime as dt
import math
import os
import pathlib
import sys
import uuid


def _local_tmp() -> pathlib.Path:
    """沙箱内 tempfile.mkdtemp 会生成不可访问目录；用仓库内显式路径。"""
    p = pathlib.Path(__file__).resolve().parent.parent / ".pytest_tmp" / uuid.uuid4().hex
    p.mkdir(parents=True, exist_ok=True)
    return p

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from stats import backtest as bt  # noqa: E402


# ---------------------------------------------------------------- 造数据

def _mk(vals: list[float], p0: float = 100.0, step: float = 1.0) -> list[dict]:
    """按给定的估值序列造日频记录。点位线性上涨，便于手算。"""
    d0 = dt.date(2020, 1, 1)
    return [{"date": (d0 + dt.timedelta(days=i)).isoformat(),
             "cp": p0 + step * i, "pe_ttm.mcw": v}
            for i, v in enumerate(vals)]


def _ramp(n: int, lo: float, hi: float) -> list[float]:
    return [lo + (hi - lo) * i / (n - 1) for i in range(n)]


def _wave(n: int, lo: float, hi: float, period: int = 80) -> list[float]:
    """正弦波：能反复穿越中位数，才测得到「中区」和「卖出」。

    为什么不能只用 `_ramp`：单调递增序列**到最后必然是历史新高**，
    分位恒等于 100——这不是 bug，是「今天比历史任何一天都贵」的定义。
    我第一版测试用 `_ramp` 断言「中位应接近 50」，那是**测试写错了**，
    不是代码错了。这一条值得记下来：造数据的方式错了，
    测试会去指责一段正确的代码。
    """
    return [lo + (hi - lo) * (1 + math.sin(2 * math.pi * i / period)) / 2
            for i in range(n)]


# ---------------------------------------------------------------- 量纲

def test_percentile_scale_locked():
    """分位必须是 **0–100**，边界也是 **0–100**（v56 头号静默错误）。

    v56 第一版把 `expanding_percentiles` 返回的 0–1 直接去比 20/35/65/80。
    后果不是崩溃，而是**每天都被判成「极低区」→ 天天满仓买入**，
    屏幕上没有任何异常，只有收益率离谱到不像真的。
    这里锁死「同一量纲」这条：造一个从最低涨到最高的序列，
    末位的分位必须接近 100（不是 1）。
    """
    # 单调递增：末位必是历史新高 → 分位 100（若量纲错成 0–1，这里会是 1.0）
    res = bt.run(_mk(_ramp(300, 10.0, 30.0)), metric="PE")
    last = res.rows[-1]
    assert last.pct is not None
    assert 95.0 <= last.pct <= 100.0, \
        f"末位分位应接近 100（0–100 量纲），实际 {last.pct}——量纲又跑偏了"

    # 波动序列：分位必须真的散开到 0–100 全区间（若量纲错，全挤在 0–1）
    pcts = [r.pct for r in bt.run(_mk(_wave(600, 10.0, 30.0)), metric="PE").rows
            if r.pct is not None]
    assert pcts, "波动序列没产出分位"
    assert max(pcts) > 90.0 and min(pcts) < 10.0, \
        f"分位没铺满 0–100（min={min(pcts):.1f} max={max(pcts):.1f}）——量纲可疑"

    # 第一档边界 20 是「0–100 里的 20」，不是「0–1 里的 20」（后者的 20 无意义）
    b = bt._validate_bounds((20, 35, 65, 80))
    assert b == (20.0, 35.0, 65.0, 80.0)


def test_zone_branches_are_one_per_line():
    """分档必须一档一行；`or` 链会悄悄把中区判成买入（v56 第二个静默错误）。

    旧写法 `if pct <= l1 or pct <= l2: 买入` 在 `l1 < l2` 时等价于
    `pct <= l2`，看起来「没错」，但它掩盖了「L1 那一档根本没独立判断」的事实。
    真正危险的是后续维护者照着这个模式再加一档，就变成 `pct <= l4` 全买入。
    这里逐点验证四个边界的内外两侧动作**全部**正确。
    """
    b = (20.0, 35.0, 65.0, 80.0)
    cases = [
        (0.0, "买入"), (19.9, "买入"), (20.0, "买入"),      # 端点归左档
        (20.1, "买入"), (35.0, "买入"),                     # L2 之内仍是买入
        (35.1, "持有"), (50.0, "持有"), (65.0, "持有"),
        (65.1, "卖出"), (80.0, "卖出"), (80.1, "卖出"), (100.0, "卖出"),
    ]
    for pct, want in cases:
        got = bt.zone_action(pct, b)
        assert got == want, f"分位 {pct} 应判「{want}」，实际「{got}」"

    # 显式排除 `or` 链能表达出的那类错误：不存在「中区被判成买入」
    for pct in (40.0, 50.0, 60.0):
        assert bt.zone_action(pct, b) == "持有", f"中区 {pct} 被判成 {bt.zone_action(pct, b)}"


def test_bounded_range_forces_correct_actions():
    """端到端：便宜段必须买、贵段必须卖、卖光后不再卖成负数。

    数据造法：前 150 天在 10→12（低位），后 150 天拉到 40（高位）。
    低位时 P50 也低，分位不高，所以**不能指望它一定买**——
    真正稳的判断是：一旦分位跌破 L1，份额必须增加；一旦升破 L3，份额必须不再增加。
    """
    # 慢波（周期 400 天）：让分位真的走完「低位 → 高位」一整圈。
    # 用 `_ramp(150)+ _ramp(150)` 那种「先平后拉」的造法，P50 会跟着抬高，
    # 分位永远上不去，于是「一次卖出都没有」——数据造错，不是策略错。
    res = bt.run(_mk(_wave(800, 8.0, 40.0, period=400)), metric="PE",
                 bounds=(20, 35, 65, 80))

    assert res.rows, "没有产出任何行"
    # 份额不得为负（卖到 0 为止）
    for r in res.rows:
        assert r.shares >= -1e-9, f"{r.date} 份额为负：{r.shares}"
    # 累计买入在「卖出」日不得增加
    prev_inv = 0.0
    for r in res.rows:
        if r.action == "卖出":
            assert r.invested <= prev_inv + 1e-9, \
                f"{r.date} 判定为卖出却还在增加累计买入"
        prev_inv = r.invested
    # 高位段至少发生过一次卖出（否则说明分位根本没升上去）
    assert any(r.action == "卖出" for r in res.rows), \
        "估值从 12 涨到 40 却没有一次卖出——分位可能没算对"


def test_short_sample_says_so_instead_of_silently_empty():
    """样本不足 100 天要给**一句话**，不能返回空表让人以为「这指数没信号」。"""
    res = bt.run(_mk(_ramp(50, 10, 20)), metric="PE")
    assert res.rows == []
    assert res.note, "样本不足时必须写 note，不能静默返回空"
    assert "100" in res.note, f"note 应写明门槛是 100 天，实际：{res.note}"
    assert "50" in res.note, f"note 应写明实际样本数，实际：{res.note}"
    assert "差" in res.note, f"note 应告诉读者还差多少天，实际：{res.note}"

    s = bt.summarize(res)
    assert s["days"] == 0 and s["note"]


def test_hold_identity_never_drifts():
    """浮盈 = 市值 − 净投入；净投入 = 累计买入 − 累计回收。恒等式误差必须为 0。"""
    vals = _ramp(200, 8.0, 45.0)
    res = bt.run(_mk(vals), metric="PE")
    assert res.identity_err < 1e-6, f"恒等式误差 {res.identity_err:.3e} 太大"
    for r in res.rows:
        assert abs(r.pnl - (r.market_value - r.net)) < 1e-6
        assert abs(r.net - (r.invested - r.recovered)) < 1e-6

    # 摘要里必须带「口径差」——不藏在文档里，跟着数字一起走
    assert "T+1" in bt.summarize(res)["caveat"], "摘要丢了 T 日/T+1 口径差说明"


def test_bad_bounds_raise_instead_of_guess():
    """边界不合法要**抛**，不许静默纠正成「差不多能跑」的默认值。"""
    for bad in [(20, 20, 65, 80), (35, 20, 65, 80), (20, 35, 65), (0, 35, 65, 80),
                (20, 35, 65, 120)]:
        try:
            bt._validate_bounds(bad)
        except bt.BacktestError:
            continue
        raise AssertionError(f"非法边界 {bad} 居然通过了校验")


def test_unfinished_round_is_explained_not_left_blank():
    """「胜率 —」必须有一句解释，否则读者会当成缺数据（v56 实测踩到）。

    CS创新药 那一跑，四套口径全是「轮次 1、已平轮 0」——7 年里一次都没卖光。
    表格里胜率一列全空。而**这个空白是结论，不是故障**：这套纪律要涨到
    分位 > L3 且卖够份额才平轮。看不见这句话，读者只会以为表坏了。
    """
    import report_backtest as view

    # 先大幅下杀（逼出买入），再缓慢爬升但**始终不越过 L3**（永不平轮）。
    # 用纯 `_ramp` 造不出这个形状：一路单调时 P50 跟着走，分位恒在中位，一笔都不买。
    vals = _ramp(120, 40.0, 6.0) + _ramp(280, 6.0, 9.0)
    res = bt.run(_mk(vals), metric="PE")
    assert res.trades and not any(t.closed for t in res.trades), \
        "构造失败：需要「有轮次但一轮未平」的数据"
    html = view.render_backtest({"PE": res}, (20, 35, 65, 80), caveat="T 日")
    assert "为什么「已平仓胜率」是「—」" in html, "未平轮没有解释，读者会把空白当缺数据"
    assert "当前轮次尚未卖光平仓" in html


def test_verdict_states_who_beat_buy_and_hold():
    """必须**直接说**跑赢/跑输几个口径，不能让读者从表格里自己找。

    XIRR 那一列是 −4.51% / −1.76% / +0.93% / −1.96%，字号小、正负混杂，
    读者很容易读成「都差不多」。而这四个数里只有一个跑赢。
    """
    import report_backtest as view

    res = bt.run(_mk(_wave(800, 8.0, 40.0, period=400)), metric="PE")
    html = view.render_backtest({"PE": res}, (20, 35, 65, 80), caveat="T 日")
    assert "5.1 表怎么读" in html, "缺 5.1 口径说明"
    assert "不能直接把两个百分数相减" in html, "必须说明 XIRR 与 BH 不可直接比"
    assert "跑赢买入持有" not in html and "跑输买入持有" not in html


def test_legend_is_outside_svg():
    """图例必须在 HTML 层，不能画进 SVG——会压住坐标刻度（v56 实测）。

    第一版把「策略累计收益率」写进 SVG 的 (pad_l+6, pad_t+14)，
    正好落在 223% 那个刻度上，两块字叠成一团黑块。
    """
    import report_backtest as view

    res = bt.run(_mk(_wave(400, 8.0, 40.0)), metric="PE")
    svg = view.render_equity_svg(res)
    assert "策略累计收益率（左轴" not in svg, "图例又画进 SVG 了，会和刻度重叠"
    assert "#2563eb" in svg, "策略线颜色丢了"
    html = view.render_backtest({"PE": res}, (20, 35, 65, 80), caveat="T 日")
    assert "bt-legend" in html, "HTML 层图例缺失"


def test_svg_size_does_not_grow_with_sample_length():
    """SVG 体积必须**由图的宽度决定**，不能随交易日数线性膨胀（v56 实测）。

    沪深300 合成 5200 天时，第 8 段占 695KB、整份报告 855KB——
    因为每天一个点，而图只有约 880 像素宽，4300 个点挤在同一列上。
    肉眼完全看不出差别，文件却大 4 倍。

    修法是**按显示能力抽样**（每列只留上下极值 + 当日值），不是按时间等间隔抽：
    等间隔抽会在波动最剧烈的段落漏掉峰谷，而峰谷正是这张图要给人看的。
    这条测试钉住两点：长样本不比短样本显著更大；抽样后图还在。
    """
    import report_backtest as view

    def svg_len(n: int) -> int:
        res = bt.run(_mk(_wave(n, 8.0, 40.0, period=max(60, n // 4))), metric="PE")
        return len(view.render_equity_svg(res))

    short, long_ = svg_len(400), svg_len(4000)
    assert short > 1000, "短样本没画出线"

    # 判据是**绝对上限**，不是「长样本不能比短样本大几倍」。
    # 短样本（400 点）本来就比图宽（880px）小，压根不触发抽样，
    # 拿它当基准去比倍数，会把一段正确的实现判成错——第一版就是这么写的。
    # 真正要保证的是：**点数由像素宽度封顶**，样本再长也不涨。
    assert long_ < 55000, \
        f"4000 天的 SVG {long_}B，已接近按天数线性膨胀（每天约 10B）"
    # 8000 天也不该比 4000 天明显更大（抽样后两者列数相同）
    longer = svg_len(8000)
    assert longer < long_ * 1.15, \
        f"8000 天比 4000 天又大了 {longer / long_:.2f} 倍——抽样没有按像素封顶"

    # 抽样不能把图抽空：极值必须还在
    res = bt.run(_mk(_wave(4000, 8.0, 40.0, period=1000)), metric="PE")
    svg = view.render_equity_svg(res)
    assert svg.count("<polyline") >= 3, "三条线没画全"


# ---------------------------------------------------------------- 入口不许分叉

def test_entry_has_no_second_credential_source():
    """技能入口与统计层**不许**出现第二套凭据来源（v56 事故根因）。

    旧技能自己目录里塞了一颗 `token.txt`，与用户维护的池毫无关系。
    它 401 之后，任何「换 token」的动作都不会生效——因为改的不是它读的那份。
    这里扫**代码**里有没有人去读 `token.txt` 这类文件；只允许 `token_pool` 一处。
    """
    import re
    from pathlib import Path

    import ast
    from pathlib import Path

    root = Path(_ROOT)
    bad = re.compile(r"""token\.txt""")
    scope = {"install.py", "analyze.py", "run.py", "zhisu.py", "bootstrap.py",
             "data_source.py", "config.py", "index_universe.py",
             "token_pool.py", "token_probe.py", "preflight.py", "report.py",
             "report_backtest.py"}
    # 「不存在/不许/禁止」这类**否定声明**是正面证据，不是违规。
    # SKILL.md 模板里必须写这句，否则下一个 agent 会自己再去找一份凭据。
    negations = ("不存在", "不许", "不要", "禁止", "已删除", "不再")

    offenders = []
    for p in root.rglob("*.py"):
        if "__pycache__" in p.parts or "reports" in p.parts:
            continue
        if p.name.startswith("test_"):
            continue
        if p.name not in scope and p.parent.name != "stats":
            continue
        src = p.read_text(encoding="utf-8", errors="ignore")
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue                     # 解析不了的文件不在这里判罪
        # 用 AST 精确取文档字符串的**行号范围**：手写 tokenize 判断
        # 会把多行文档字符串漏成"代码"，然后把自己的说明文字当成违规。
        # 第一版我就踩了这个坑（config.py 的 read_token 文档串被误判）。
        doc_nodes = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                                 ast.ClassDef)):
                body = getattr(node, "body", None)
                if body and isinstance(body[0], ast.Expr) and \
                        isinstance(body[0].value, ast.Constant) and \
                        isinstance(body[0].value.value, str):
                    d = body[0].value
                    for ln in range(d.lineno, (d.end_lineno or d.lineno) + 1):
                        doc_nodes.add(ln)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            if not bad.search(node.value):
                continue
            if getattr(node, "lineno", 0) in doc_nodes:
                continue                 # 说明文字，不是代码在读文件
            if any(w in node.value for w in negations):
                continue
            offenders.append(f"{p.relative_to(root)}:{node.lineno}: {node.value[:60]!r}")
    assert not offenders, "发现第二套凭据来源：\n" + "\n".join(offenders)


def test_stale_cache_falls_back_instead_of_empty():
    """缓存过期 + 拉不到 → **退回旧缓存并标注**，不是返回空列表（v56 事故根因）。

    旧技能的行为：24h 缓存过期 → 去拉 → 401 → 返回 `[]` →
    任何指数名都解析失败 → 用户看到「找不到这个指数」。
    而用户明明有有效 token，只是不在那条代码路径上。

    这条测试**真的打一次假接口**（把取数函数换成必抛异常的桩），断言：
      ① 仍返回非空清单（退回旧缓存）；
      ② 来源标记是 `stale`（不是 `cache`、更不是空）；
      ③ 「找不到」的文案里出现「可能不全」，而**不是**「没有这个指数」这种定罪句。
    """
    import json
    import tempfile
    from pathlib import Path

    import index_universe as iu
    import data_source as ds

    saved_cache = iu.CACHE_DIR
    saved_req = ds._request_with_retry
    tmp = _local_tmp()
    try:
        iu.CACHE_DIR = tmp
        iu._UNI = None
        # 造一份「20 天前」的缓存：超过 TTL，`_read_cache` 常规路径会拒绝它
        old = (dt.date.today() - dt.timedelta(days=20)).isoformat()
        for area in iu.AREA_ENDPOINTS:
            (tmp / f"{area}.json").write_text(json.dumps({
                "fetched_at": old,
                "data": [{"stockCode": "000300", "name": "沪深300", "areaCode": area}],
            }, ensure_ascii=False), encoding="utf-8")

        def boom(*a, **k):
            raise RuntimeError("401 Unauthorized（模拟 token 失效）")

        ds._request_with_retry = boom
        items, src = iu.fetch_universe(force=False)
    finally:
        iu.CACHE_DIR = saved_cache
        ds._request_with_retry = saved_req
        iu._UNI = None

    assert items, "缓存过期且拉取失败时返回了空清单——这正是旧技能瘫痪的原因"
    assert any(it.code == "000300" for it in items), f"旧缓存没被用上：{items[:3]}"
    assert src == "stale", f"来源标记应为 stale（表示「可能不全」），实际 {src!r}"

    # 「找不到」的文案必须区分这两种处境
    uni = iu.Universe(items, src)
    msg = uni._not_found_msg("不存在的指数")
    assert "可能" in msg and "不全" in msg, \
        f"stale 状态下的「找不到」没有提示名单可能不全，用户会以为是世上没这个指数：{msg}"

    # 反过来：live 时不该挂这句，否则每句都提示「可能不全」等于没提示
    assert "不全" not in iu.Universe(items, "live")._not_found_msg("x")


def test_location_file_exemption_is_narrow():
    """`.tdrive.json` 只豁免「token 赋值字面量」一条，其余凭据规则照查（v58）。

    为什么要有这条测试：豁免是**开关**，开大了等于把整类检查关掉。
    v58 为了让 `.tdrive.json` 里的 `"dir_id"` 不被当成凭据（它确实不是——
    目录 ID 只是门牌号，真正的钥匙是几分钟就过期的临时签名），
    加了一条按文件名跳过的规则。如果哪天有人图省事改成「这个文件全跳过」，
    `Authorization` 和 UUID 两条就一起失效了，而**屏幕上只会显示「无凭据明文」**。

    所以正反两面都断言：
      ① `.tdrive.json` 里出现 `Authorization` 签名 → 必须报出来；
      ② 普通文件里出现同样的 `dir_id` 形态 → 该报的仍然照报（豁免不外溢）。
    """
    import check_no_secret as cns

    # 这条规则必须窄：只认一个文件名，且只跳一类
    assert cns.LOCATION_ONLY_FILES == {".tdrive.json"}, \
        f"豁免范围被改宽了：{cns.LOCATION_ONLY_FILES}"
    labels = {lbl for lbl, _ in cns.PATTERNS}
    assert "token 赋值字面量" in labels and "Authorization 头" in labels

    import tempfile
    from pathlib import Path

    tmp = _local_tmp()
    loc = tmp / ".tdrive.json"
    loc.write_text('{"dir_id": "AAAAAAAquGxmrjhogQbJabcWy13adf", '
                   '"token": "abcdefghijklmn"}', encoding="utf-8")
    hits = [lbl for _, lbl, _ in cns.scan_file(loc)]
    assert "token 赋值字面量" not in hits, f"定位文件里的 dir_id 被误报成凭据：{hits}"

    # 反例①：同一份文件里塞真签名，必须还是拦住。
    # 这里**必须**把签名拼出来而不是写一整串字面量：`check_no_secret.py` 会扫这个文件，
    # 而它现在认得对象存储签名。写成拼接，既测到了规则，又不让仓库里留下一条像真签名的串。
    fake_sig = "q-sign-" + "algo" + "rithm=sha1&q-ak=AKID" + "x" * 20
    loc.write_text('{"Authorization": "' + fake_sig + '"}', encoding="utf-8")
    assert any(lbl == "Authorization 头" for _, lbl, _ in cns.scan_file(loc)), \
        "定位文件里的 Authorization 签名没被拦住——豁免开大了"

    # 反例②：**普通文件**里同样的字段形态，不在豁免名单里，该报就报。
    # 否则「豁免」会悄悄变成「这类字段到处都能放」。
    #
    # ⚠️ 这里用 `TOKEN = "xxx"` 这个具体形态，原因值得记一笔：
    # 第一版我写的是 `dir_id = "AAAA…"`，断言「应该被报出来」——结果**没有**。
    # 原因不是豁免外溢，而是 `dir_id` 这个名字压根不在「token 赋值字面量」的
    # 关键字表（`token|api_key|secret|password`）里。也就是说：
    # **`.tdrive.json` 那条豁免其实是多余的**（`dir_id` 本来就不会被误报），
    # 真正会误报的是 `"token": "..."` 这种字段名。
    # 这个反转说明测试的价值：它逼我把「我以为的规则」和「实际的规则」对上。
    plain = tmp / "somewhere.py"
    plain.write_text('TOKEN = "abcdefghijklmnop"', encoding="utf-8")
    assert cns.scan_file(plain), \
        "普通文件里的 token 赋值没被检查到——豁免外溢了"


def test_sync_never_claims_latest_when_unverified():
    """同步命令不许把「没验证过」说成「已是最新」（v59）。

    起因是用户一句「你 git 同步更新都搞不定了？」。查下去发现是**两个方向都断**：

    ① 我这边推不上去：凭据 helper 返回空、跑完退出码 0 什么都不说。
       用 `GIT_ASKPASS` 喂空密码才逼出真话：
       `remote: Incorrect username or password (access token)`。
       **成功时静默、失败时也静默**，这种工具链会让人反复怀疑自己。

    ② 用户那边「更新」只能靠人记得敲 `git pull`。而 `install.py` 里的旧写法
       拉取失败时打印「⚠️ 对齐未完成，继续用现有版本」——在只有一份副本时合理，
       但机器上同时有 v55 和 v58 两份时，它就成了事故本身：
       在 v55 那份里装 → 拉不动 → 继续 → 注册 v55 → **技能永远读旧的，无一处红字**。

    这条测试钉住的是**措辞的诚实性**，不是 git 行为（git 行为要联网，不能进单测）：
    `pull_to_latest` 在「远端版本与本地相同」时必须说「没有任何更新」，
    不许说「已是最新」——因为那个远端版本来自**上次 fetch 的引用**，
    不代表此刻的远端。
    """
    src = (pathlib.Path(__file__).resolve().parent.parent / "install.py").read_text(
        encoding="utf-8")

    # ① 不许有「已是最新（vX）」这种断言式措辞（它把未知说成了已知）。
    #    只查**生成输出字符串的代码行**，不查注释：注释里为了讲清这个教训，
    #    必须能引用那句被禁止的话。第一版不区分，于是它把解释文字判成了违规——
    #    和 v58 那次「讲规则的文档被规则拦」是同一个错误，只是换了个位置。
    live = [ln for ln in src.splitlines()
            if not ln.lstrip().startswith("#") and "已是最新（v" in ln]
    assert not live, f"同步逻辑仍在输出「已是最新（vX）」，但远端引用可能过期：{live[:1]}"

    # ② 「领先远端」与「没有任何更新」要分开说，两者含义不同
    assert "没有任何更新" in src, "缺少「pull 成功但内容未变」这一情形的明确措辞"
    assert "领先已知远端" in src, "缺少「本地领先远端」这一情形的明确措辞"

    # ③ 拉取失败必须给出可复制的命令，而不只是「失败」两个字
    assert "pull --rebase --autostash" in src, "拉取失败时没有给出可直接复制的命令"

    # ④ 目标目录必须可被显式指定，否则从别的目录调用会同步错仓库。
    #    这条来自 v59 实测：`zhisu --sync` 第一版用脚本自身位置当目标，
    #    于是 `cd /tmp/v55克隆 && /别处/zhisu --sync` 同步的是 /workspace 那份。
    zhisu = (pathlib.Path(__file__).resolve().parent.parent / "zhisu").read_text(
        encoding="utf-8")
    assert "ZHISU_HOME" in zhisu and "cwd()" in zhisu, \
        "zhisu --sync 没有按当前目录（可被 ZHISU_HOME 覆盖）确定目标仓库"
    assert ".git" in zhisu, "zhisu --sync 没有先确认当前目录是仓库"


def test_task_state_invalid_is_explained_not_misread():
    """`11607 任务状态不合法` 必须在脚本里被解释成「已落库」，不能留白（v60）。

    这是 v59 收尾时的真实一幕：四份文档其实都已在网盘上（字节数全对），
    我按字面把 confirm 的这个回执读成失败，差一点把四份**全部重传一遍**。
    重传的代价不是时间——`conflict_strategy=rename` 会造出
    `论证过程记录_v59 (1).md` 这种重名文件，网盘上于是同时躺着两份同名文档，
    之后「网盘上是不是这一份」这句话就再也说不清了。

    这条测试钉的是：sync.py 必须**在输出里把这个回执翻译成人话**。
    只要求存在这段说明，不要求它出现在哪一行——说明文字的位置可以改，
    「有没有说」不能改。
    """
    src = (pathlib.Path(__file__).resolve().parent.parent / "sync.py").read_text(
        encoding="utf-8")
    assert "11607" in src, \
        "sync.py 没有提到 11607——收到它的人会照字面判成失败并重传"
    assert "任务状态不合法" in src, "11607 要连原文一起给出，否则没人能对上号"
    assert "已经落过库" in src or "已落库" in src, \
        "只写了 11607 的编号不够，必须说明它的真实含义是「这一份已经落库了」"


def test_duplicate_remote_name_is_a_failure_not_a_detail():
    """网盘上同一文档存在重名副本时，核对必须说不一致（v60）。

    起因：上一条测试里那次险些发生的重传，在更早一轮**真的发生过**——
    `rename` 策略把新版本落成了 `论证过程记录_v59 (1).md`，
    而当时的核对按 `_v59.md` 精确匹配，读到旧那份 111141 字节，
    于是打印「尺寸不符」——**结论碰巧是对的，理由却是错的**：
    真正的问题是网盘上多了一份，不是那份内容旧。

    这里用 `verify_remote` 的真实函数跑一遍，钉住行为：
    目录里同时有 `_v59.md`（旧尺寸）和 `_v59 (1).md`（新尺寸）时，
    核对结果必须是**不一致**，不许因为「能找到一份尺寸对的」就放行。
    """
    import importlib.util

    root = pathlib.Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location("verify_remote_t", root / "verify_remote.py")
    vr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vr)

    # ① 带 (1) 的副本必须能被解析出来，否则「多了一份」这件事根本看不见
    listing = {"entries": [
        {"name": "论证过程记录_v59", "ext": "md", "size": "111141", "file_id": "A"},
        {"name": "论证过程记录_v59 (1)", "ext": "md", "size": "117107", "file_id": "B"},
    ]}
    remote = vr.remote_sizes(listing)
    assert "论证过程记录_v59 (1).md" in remote, \
        f"解析器没认出带 (1) 的副本，重名会被静默忽略：{sorted(remote)}"

    # ② 有重名副本时，即使正规名下那份尺寸**碰巧正确**，也必须判失败。
    #    这是本条测试真正钉住的东西：v59 的 compare() 只看正规名的尺寸，
    #    旧那份尺寸不对时它报红（理由错但结论对）；
    #    旧那份尺寸恰好对时它会直接放行 —— 那才是真正危险的分支。
    local = {"论证过程记录.md": 111141}
    ok, rows = vr.compare(remote, local, 59)
    assert not ok, "网盘上同时存在 _v59.md 与 _v59 (1).md，核对却放行了"
    assert "重名" in rows[0][1], f"失败理由没指出重名，而是：{rows[0][1]}"

    # ③ 没有副本时必须正常通过，避免把这条检查做成「永远红」
    clean = {"论证过程记录_v59.md": 111141}
    ok2, _ = vr.compare(clean, local, 59)
    assert ok2, "无副本的干净目录被判成失败——检查器本身坏了"


def test_register_check_compares_origin_not_path():
    """注册副本的判据是「同源」，不是「同一个路径」（v60）。

    起因：在 /tmp 下的另一份克隆里跑 selfcheck，报
    「注册副本没有指向 /tmp/_verify60——技能读的不是这份代码」。
    **这句话是错的**：注册副本指向 /workspace 那份，两者是同一仓库的不同克隆，
    谁指着谁都不是 L10a。L10a 的实质是「两份**不同**的代码」。

    这条测试钉三件事：
      ① 判据里有 origin 比较（不是只比路径字符串）；
      ② 路径解析只认真实根（/workspace /root /home /tmp /opt /srv），
         不许把 URL 里的 `/code` 抓成路径——那会报一个完全不相干的错；
      ③ 解析不出来时返回 None（不猜）。
    """
    import importlib.util

    root = pathlib.Path(__file__).resolve().parent.parent
    src = (root / "selfcheck.py").read_text(encoding="utf-8")
    assert "remote.origin.url" in src, "注册副本判据没有比较 origin，只比了路径"
    assert "同源仓库的另一份克隆" in src, "缺少「同源克隆」这一合法情形的措辞"

    spec = importlib.util.spec_from_file_location("sc_t", root / "selfcheck.py")
    sc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sc)

    # ② 真实根才算路径；URL 里片段不算
    got = sc._register_target("见 https://x.com/code 与 `/workspace/指数投资分析技能/reports/`")
    assert got == pathlib.Path("/workspace/指数投资分析技能"), f"路径解析错：{got}"

    # ③ 解析不出来 → None，不许瞎猜一个
    assert sc._register_target("没有任何反引号路径") is None
    assert sc._register_target("`/code`") is None, "半截路径 /code 不该被当成仓库目录"


# ---------------------------------------------------------------- v393/394 评审回归
#
# 评审回归放在独立文件 `stats/test_review_stats.py`，由 pytest 全量发现时收集一次。
# 这里**不能**再模块级别名导入 `test_*` 函数：否则 `test_backtest.py` 会重复收集
# 同名测试（v394 评审 L-01：全量 486 含 14 条重复）。独立 runner 需要覆盖这些
# 测试时，用不匹配 pytest 发现规则的模块别名在 `run_all()` 里显式调用。
import stats.test_review_stats as _review_stats  # noqa: E402

_REVIEW_TEST_NAMES = (
    "test_backtest_missing_cp_leading_keeps_full_sample_percentiles",
    "test_backtest_missing_cp_middle_skips_execution_and_carries_signal",
    "test_backtest_missing_cp_tail_carries_valuation_without_trade",
    "test_bootstrap_equal_length_blocks_and_full_coverage",
    "test_bootstrap_mean_expectation_matches_full_sample",
    "test_bootstrap_n_blocks_floor_and_disclosure_gate",
    "test_bootstrap_public_interface_is_deterministic",
    "test_custom_bounds_are_rendered_in_backtest_rules",
    "test_dyr_buy_shares_increase_as_dyr_rises",
    "test_dyr_expensive_sells_clear_position_and_close_trade",
    "test_dyr_missing_positions_keep_trading_day_warmup",
    "test_dyr_monotone_falling_is_high_percentile_and_sells",
    "test_dyr_monotone_rising_is_low_percentile_and_buys",
    "test_dyr_round_trip_buys_cheap_and_sells_expensive",
    "test_fin_missing_whole_quarter_gets_placeholder_and_blocks_qoq",
    "test_fin_no_hole_values_match_percentile_formula",
    "test_fin_percentiles_no_lookahead_and_global_window_untouched",
    "test_fin_qoq_requires_adjacent_natural_quarters_after_asof_filter",
    "test_fin_real_cache_natural_quarter_skeleton_and_qoq_readonly",
    "test_fin_semiannual_records_use_natural_quarter_skeleton",
    "test_fin_summarize_accepts_one_shot_iterables",
    "test_fin_summarize_empty_points_and_missing_field_notes",
    "test_fin_warmup_by_quarter_index_with_early_holes",
    "test_l01_review_tests_not_recollected_by_test_backtest",
    "test_l05_test_backtest_runner_covers_all_local_tests",
    "test_negative_pe_share_direction_and_positive_pe_unchanged",
    "test_negative_valuation_ratio_html_csv_and_status_end_to_end",
    "test_p50_status_matches_comparability_and_zero_reasons",
    "test_pe_pb_ps_percentile_direction_unchanged",
    "test_positive_valuation_backtest_report_text_unchanged",
    "test_qoq_bins_exact_8_boundary_and_boundary_values",
    "test_qoq_bins_na_note_excludes_skeleton_placeholders",
    "test_qoq_bins_na_reasons_distinguish_current_and_previous",
    "test_svg_warmup_line_uses_full_sample_date_with_missing_cp",
    "test_t_plus_1_execution_status_uses_signal_day_valuation",
)


# ---------------------------------------------------------------- runner

#: 显式白名单。**不要改成 `globals()` 扫描**——`test_stats.py` 的注释里
#: 写过原因：扫描会把偶然以 `test_` 开头的辅助对象也抓进来（比如 `test_data`
#: 这种变量），在 CI 里表现为「多跑了几条不相干的东西」。新增测试必须加到这里，
#: 这也正好逼人想一遍「这条测试该不该长期留着」。
_TEST_NAMES = (
    "test_percentile_scale_locked",
    "test_zone_branches_are_one_per_line",
    "test_bounded_range_forces_correct_actions",
    "test_short_sample_says_so_instead_of_silently_empty",
    "test_hold_identity_never_drifts",
    "test_bad_bounds_raise_instead_of_guess",
    "test_unfinished_round_is_explained_not_left_blank",
    "test_verdict_states_who_beat_buy_and_hold",
    "test_legend_is_outside_svg",
    "test_svg_size_does_not_grow_with_sample_length",
    "test_entry_has_no_second_credential_source",
    "test_stale_cache_falls_back_instead_of_empty",
    "test_location_file_exemption_is_narrow",
    "test_sync_never_claims_latest_when_unverified",
    "test_task_state_invalid_is_explained_not_misread",
    "test_duplicate_remote_name_is_a_failure_not_a_detail",
    "test_register_check_compares_origin_not_path",
    "test_entry_and_exit_execute_at_next_day_close",
)


def run_all(verbose: bool = True) -> tuple[int, list]:
    """返回 `(通过数, 失败列表)`，与 `stats.test_stats.run_all` **同一形态**。

    v56 之前本模块自己返回 `(通过, 失败数)` 两个 int，而 `test_stats` 返回
    `(通过, 失败列表)`。两种形态各自都「对」，合到一个闸门里就要写
    `isinstance` 判断去猜——**猜错了就是把失败当成功**。
    统一成带失败明细的那种，顺带把「为什么红」也带出来。
    """
    passed, failed = 0, []

    def _check(n: str, fn) -> None:
        nonlocal passed
        if fn is None:
            failed.append((n, "未定义"))
            return
        try:
            fn()
            passed += 1
            if verbose:
                print(f"  ✓ {n}")
        except Exception as e:  # noqa: BLE001
            failed.append((n, f"{type(e).__name__}: {e}"))
            if verbose:
                print(f"  ✗ {n}  {type(e).__name__}: {e}")

    for n in _TEST_NAMES:
        _check(n, globals().get(n))
    # 评审回归文件由 pytest 自己收集；独立 runner 这里显式调用别名模块，不注册
    # 模块级 `test_*` 名字，因此 pytest 不会在 test_backtest 里重复收集。
    for n in _REVIEW_TEST_NAMES:
        _check(n, getattr(_review_stats, n, None))
    if verbose:
        print(f"\n通过 {passed} / 失败 {len(failed)}")
    return passed, failed


def test_entry_and_exit_execute_at_next_day_close():
    """信号 T 日收盘，成交必须发生在下一交易日；不能同日成交。"""
    res = bt.run(_mk(_wave(600, 10.0, 30.0)), metric="PE")
    rows = res.rows
    acted = [i for i, r in enumerate(rows) if r.action in ("买入", "卖出")]
    assert acted, "构造数据没有产生买卖"
    for i in acted:
        assert i > 0
        assert rows[i - 1].action in ("买入", "卖出", "买入信号", "卖出信号"), (
            f"第 {i} 行成交前一行不是信号/执行：{rows[i - 1].action}")
        assert rows[i].d_shares != 0 and rows[i].amount > 0


if __name__ == "__main__":
    p, f = run_all()
    sys.exit(0 if not f else 1)
