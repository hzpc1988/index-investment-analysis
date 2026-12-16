#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""report_backtest.py —— 回测的展示层（§6 之外的第 7 段）

`stats/backtest.py` 只产事实，`本模块`才决定怎么摆给人看。
分成两个文件是 AGENTS.md「统计层只产出事实」那条的落地：
统计层改口径时不该动排版，排版改样式时不该碰口径。

## 为什么要一张净值图

回测摘要里的「XIRR 72.4%」单独看毫无意义——**它必须和「同期一直拿着」比**。
所以图上永远两条线：策略净值 与 买入持有净值，同一基准（=1.0）同一起点。
只有一条线的净值图是在给结论化妆。

## 为什么不用 plotly / matplotlib

报告契约是**单文件 HTML**（§六 段0 声明第 2 条），不能带外部 js、不能带图片文件。
SVG 内联是唯一同时满足「单文件」和「可缩放」的做法。

坐标全部手算，不做自动缩放——自动缩放会让不同指数的图看起来一样陡，
读者失去量级感。纵轴范围取两条线的并集，并留 8% 余量。
"""
from __future__ import annotations

import datetime as dt
import html
from typing import Any, Sequence

from stats import backtest as bt


def _esc(x: Any) -> str:
    return html.escape(str(x), quote=True)


def _f(x: float | None, d: int = 2) -> str:
    if x is None:
        return "—"
    if abs(x) >= 1e8:
        return f"{x / 1e8:.{d}f}亿"
    if abs(x) >= 1e4:
        return f"{x / 1e4:.{d}f}万"
    return f"{x:,.{d}f}"


def _pc(x: float | None, d: int = 2) -> str:
    return "—" if x is None else f"{x * 100:.{d}f}%"


# ---------------------------------------------------------------- 净值图

def _polyline(xs: Sequence[dt.date], ys: Sequence[float], *,
              w: int, h: int, pad_l: int, pad_r: int, pad_t: int, pad_b: int,
              ymin: float, ymax: float) -> str:
    n = len(xs)
    if n < 2 or ymax <= ymin:
        return ""
    iw, ih = w - pad_l - pad_r, h - pad_t - pad_b

    def px(i: int) -> float:
        return pad_l + iw * (i / (n - 1))

    def py(v: float) -> float:
        return pad_t + ih * (1 - (v - ymin) / (ymax - ymin))

    pts = " ".join(f"{px(i):.1f},{py(v):.1f}" for i, v in enumerate(ys))
    return pts


def render_equity_svg(res: bt.MetricResult, *, w: int = 1080, h: int = 390) -> str:
    """**资金占用 + 收益率**双轴图。

    第一版画的是「策略净值 vs 买入持有净值」，两条线都从 1.00 起——
    那条蓝线在空仓期恒为 1.00（等于持币不动），于是图看起来像
    「策略一直在原地踏步，跑输大盘一大截」。**这个观感是错的**：
    策略在那些日子根本没把钱投进去，谈不上跑输。

    真正能回答「这套纪律划不划算」的是两件事，各给一条线：
      · 灰色：同期买入持有净值（1.00 起，机会成本）
      · 蓝色：策略**累计收益率** = (回收 + 市值 − 累计买入) / 累计买入，
              只在已投入的日子有定义，没投入的日子留空（不画成 0）
      · 橙色（右轴）：净投入金额，说明「到这一天为止压了多少钱在里面」
    三条线各回答一个问题，谁也不能替谁说话。
    """
    rows = res.rows
    if len(rows) < 2:
        return ""

    p0 = rows[0].price
    bh = [r.price / p0 - 1 for r in rows]
    # 策略累计收益率：未投入时为 None（线段断开），而不是 0——
    # 画成 0 会和「投了但打平」混成一条线。
    ret: list[float | None] = []
    for r in rows:
        ret.append((r.recovered + r.market_value) / r.invested - 1
                   if r.invested > 0 else None)
    net = [r.net for r in rows]

    pad_l, pad_r, pad_t, pad_b = 64, 82, 22, 42
    iw, ih = w - pad_l - pad_r, h - pad_t - pad_b

    # ---- 按 x 像素抽样（v56 实测：沪深300 合成 5200 天，报告 855KB）
    #
    # 图只有 iw≈880 像素宽，5200 个点里有 4300 个挤在同一列上：
    # 肉眼完全分不出，文件却白白大 4 倍。
    #
    # **按显示能力抽，不按时间抽。** 等间隔隔几个取一个（比如每 6 个取 1）
    # 会在波动最剧烈的段落正好漏掉峰谷——而峰谷恰恰是这张图要给人看的东西。
    # 这里每列只留一个点，且留「该列里的极值」（上下都留：一个最高一个最低），
    # 这样锯齿的上下沿都不丢。
    keep: list[int] = []
    if len(rows) > iw:
        n = len(rows)
        buckets: dict[int, list[int]] = {}
        for i in range(n):
            col = int(iw * i / (n - 1))
            buckets.setdefault(col, []).append(i)
        for col in sorted(buckets):
            idxs = buckets[col]
            if len(idxs) <= 2:
                keep.extend(idxs)
                continue
            vals_all = [(bh[i], i) for i in idxs] + \
                       [((ret[i] if ret[i] is not None else bh[i]), i) for i in idxs]
            keep.extend({min(vals_all)[1], max(vals_all)[1], idxs[-1]})
        keep = sorted(set(keep))
    else:
        keep = list(range(len(rows)))

    def px(i: int) -> float:
        return pad_l + iw * (i / (len(rows) - 1))

    # 左轴（收益率 %）：两条线并集；右轴（净投入）：单独缩放
    vals = list(bh) + [x for x in ret if x is not None]
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 0.1
    ymin, ymax = lo - span * 0.10, hi + span * 0.10

    def py(v: float) -> float:
        return pad_t + ih * (1 - (v - ymin) / (ymax - ymin))

    # 右轴必须同时覆盖正/负净投入；只按正数缩放会把“已回本”后的橙线推到轴外。
    n_lo = min(0.0, min(net) if net else 0.0)
    n_hi = max(0.0, max(net) if net else 0.0)
    if n_hi - n_lo < 1e-9:
        n_hi = n_lo + 1.0
    _npad = (n_hi - n_lo) * 0.10
    m_lo, m_hi = n_lo - _npad, n_hi + _npad

    def py_money(v: float) -> float:
        return pad_t + ih * (1 - (v - m_lo) / (m_hi - m_lo))

    def _money_tick(v: float) -> str:
        av = abs(v)
        if av >= 1e8:
            return f"{v / 1e8:+.2f}亿"
        if av >= 1e4:
            return f"{v / 1e4:+.0f}万"
        return f"{v:+.0f}"

    grid = []
    for k in range(5):
        v = ymin + (ymax - ymin) * k / 4
        y = py(v)
        grid.append(
            f'<line x1="{pad_l}" y1="{y:.1f}" x2="{w - pad_r}" y2="{y:.1f}" '
            f'stroke="#e8e1d1" stroke-width="1"/>'
            f'<text x="{pad_l - 9}" y="{y + 4:.1f}" text-anchor="end" '
            f'fill="#849087" font-size="11">{v * 100:.0f}%</text>')
    for k in range(3):
        v = m_lo + (m_hi - m_lo) * k / 2
        y = py_money(v)
        grid.append(
            f'<text x="{w - pad_r + 9}" y="{y + 4:.1f}" fill="#c2741b" '
            f'font-size="10.5">{_money_tick(v)}</text>')

    # 收益率线要按「连续有定义」的分段画，否则 None 会被连成一条直线
    segs, cur_pts = [], []
    for i in keep:
        v = ret[i]
        if v is None:
            if cur_pts:
                segs.append(cur_pts)
                cur_pts = []
            continue
        # 坐标取整到像素：0.1px 肉眼看不见，而 5200 个点 × 3 条线 × 4 个口径
        # 的小数位能白白多出 300KB+。实测报告从 855KB 降到 ~500KB。
        cur_pts.append(f"{px(i):.0f},{py(v):.0f}")
    if cur_pts:
        segs.append(cur_pts)

    money_pts = " ".join(f"{px(i):.0f},{py_money(net[i]):.0f}" for i in keep)
    bh_pts = " ".join(f"{px(i):.0f},{py(bh[i]):.0f}" for i in keep)

    # 零线：收益率 0% 的位置必须显眼，否则「正负」要靠对齐刻度去猜
    zero = ""
    if ymin < 0 < ymax:
        y0 = py(0.0)
        zero = (f'<line x1="{pad_l}" y1="{y0:.1f}" x2="{w - pad_r}" y2="{y0:.1f}" '
                f'stroke="#8b958b" stroke-width="1" stroke-dasharray="3 3" opacity=".8"/>')

    ticks = []
    for k in range(5):
        i = round((len(rows) - 1) * k / 4)
        ticks.append(
            f'<line x1="{px(i):.1f}" y1="{pad_t}" x2="{px(i):.1f}" y2="{h - pad_b}" '
            f'stroke="#f0ebdf" stroke-width="1"/>'
            f'<text x="{px(i):.1f}" y="{h - 13}" text-anchor="middle" '
            f'fill="#849087" font-size="10.5">{rows[i].date.isoformat()[:7]}</text>')

    warm = ""
    if len(rows) > bt.MIN_DAYS:
        xw = px(bt.MIN_DAYS - 1)
        warm = (f'<line x1="{xw:.1f}" y1="{pad_t}" x2="{xw:.1f}" y2="{h - pad_b}" '
                f'stroke="#c58a2a" stroke-width="1" stroke-dasharray="4 4" opacity=".55"/>'
                f'<text x="{xw + 5:.1f}" y="{h - pad_b - 5}" fill="#a87424" font-size="10.5">'
                f'暖机 {bt.MIN_DAYS} 日 →</text>')

    # 最新端点圆点
    last_ret_i = next((i for i in reversed(keep) if ret[i] is not None), None)
    last_bh_i = keep[-1] if keep else None
    last_money_i = keep[-1] if keep else None
    dots = ""
    if last_ret_i is not None:
        dots += (f'<circle cx="{px(last_ret_i):.0f}" cy="{py(ret[last_ret_i]):.0f}" r="3.4" '
                 f'fill="#fffdf8" stroke="#2563eb" stroke-width="2"/>')
    if last_bh_i is not None:
        dots += (f'<circle cx="{px(last_bh_i):.0f}" cy="{py(bh[last_bh_i]):.0f}" r="2.8" '
                 f'fill="#fffdf8" stroke="#8792a2" stroke-width="1.6"/>')
    if last_money_i is not None:
        dots += (f'<circle cx="{px(last_money_i):.0f}" cy="{py_money(net[last_money_i]):.0f}" r="3.0" '
                 f'fill="#fffdf8" stroke="#d97706" stroke-width="1.8"/>')

    seg_svg = "".join(
        f'<polyline points="{" ".join(seg)}" fill="none" stroke="#2563eb" stroke-width="2.4" '
        f'stroke-linejoin="round" stroke-linecap="round"/>'
        for seg in segs)

    return (
        f'<svg viewBox="0 0 {w} {h}" width="100%" style="max-width:{w}px;display:block" '
        f'role="img" aria-label="策略累计收益率、买入持有净值与资金占用">'
        f'<rect x="{pad_l}" y="{pad_t}" width="{iw}" height="{ih}" rx="4" '
        f'fill="#fdfbf4" stroke="#ece5d5"/>'
        + "".join(ticks) + "".join(grid) + zero + warm +
        f'<polyline points="{money_pts}" fill="none" stroke="#d97706" '
        f'stroke-width="1.8" opacity=".92" stroke-linejoin="round"/>'
        f'<polyline points="{bh_pts}" fill="none" stroke="#8792a2" stroke-width="1.7" opacity=".9"/>'
        + seg_svg + dots +
        f'<text x="{pad_l}" y="{h - 28}" fill="#7b887d" font-size="10">左轴：累计收益率</text>'
        f'<text x="{w - pad_r + 9}" y="{h - 28}" fill="#c2741b" font-size="10">右轴：净投入</text>'
        '</svg>')


def _ledger_pnl(res: bt.MetricResult
                ) -> tuple[float | None, float | None, float | None]:
    """返回资金卡所需的 (已实现盈亏, 未实现盈亏, 当前持仓成本)。

    L-01：旧卡片把 ``market_value − 累计净投入`` 标成「当前浮盈」，那其实是
    **累计盈亏（已实现+未实现）**。当前浮盈必须只算当前未平仓持仓：
    未实现盈亏 = 期末市值 − 当前持仓成本。

    首选逐日成交回放（移动加权平均成本）：买入累加成本/份额；卖出按当时平均
    成本结转已实现盈亏并扣减剩余成本。这样未平轮里若已有部分卖出，也不会把
    已实现部分算进「当前浮盈」。只有缺逐笔成交明细的手工构造结果才回退到
    trades 口径：封闭轮可按 ``sold − bought`` 汇总已实现；未平轮**完全没有
    卖出**时可把 ``bought`` 当作当前持仓成本。若未平轮已有部分卖出（``sold > 0``），
    由于 ``sold`` 是卖出收入而不是成本减项，剩余份额的真实成本无法从旧字段还原，
    一律返回 ``(None, None, None)``（报告显示 —／不可分拆），绝不拿
    ``bought − sold`` 冒充成本。
    """
    rows = res.rows or []
    tol = 1e-6 * max(1.0, abs(res.invested or 0.0), abs(res.recovered or 0.0))
    buy_amt = sum(r.amount for r in rows if r.action == "买入" and r.amount > 0)
    sell_amt = sum(r.amount for r in rows if r.action == "卖出" and r.amount > 0)
    full_rows = (bool(rows)
                 and abs(buy_amt - res.invested) <= tol
                 and abs(sell_amt - res.recovered) <= tol)
    if full_rows:
        shares = 0.0
        cost = 0.0
        realized = 0.0
        for r in rows:
            if r.action == "买入" and r.amount > 0 and r.d_shares > 0:
                shares += r.d_shares
                cost += r.amount
            elif (r.action == "卖出" and r.amount > 0 and r.d_shares < 0
                  and shares > 0):
                sold = min(-r.d_shares, shares)
                if sold > 0:
                    cost_out = cost * (sold / shares)
                    realized += r.amount - cost_out
                    cost -= cost_out
                    shares -= sold
        share_tol = max(1e-7, 1e-6 * max(1.0, abs(res.shares)))
        if abs(shares - res.shares) <= share_tol:
            if shares <= share_tol:
                return realized, 0.0, 0.0
            return realized, res.market_value - cost, cost

    # Fallback：仅有 trades 汇总（手工构造 / 旧结果），没有逐日成交明细可回放。
    if res.trades:
        closed = [t for t in res.trades if t.closed]
        opened = [t for t in res.trades if not t.closed]
        # 未平轮已部分卖出：sold 是卖出收入，不是成本减项；没有逐日明细无法
        # 还原剩余份额成本 → 诚实表示不可分拆，不再输出错误的已实现/未实现拆分。
        if any((t.sold or 0.0) > 0 for t in opened):
            return None, None, None
        realized = sum(t.sold - t.bought for t in closed)
        open_cost = sum(max(0.0, t.bought) for t in opened)
        unrealized = (res.market_value - open_cost) if opened else 0.0
        return realized, unrealized, open_cost
    return None, None, None


def render_ledger(res: bt.MetricResult) -> str:
    """资金往来摘要。表格里那几列（买入/回收/市值/盈亏）单独看会互相矛盾，
    这一块把「钱从哪来、到哪去」摊开，读者不用自己做减法。

    L-01：「当前浮盈」只含当前未平仓持仓的未实现盈亏（市值 − 当前持仓成本）；
    累计盈亏（已实现+未实现）单独一张卡，两者不再混用同一个数。
    """
    if not res.rows:
        return ""
    peak = max(r.net for r in res.rows)
    peak_i = max(range(len(res.rows)), key=lambda i: res.rows[i].net)
    last = res.rows[-1]
    # 回收 / 买入：>100% 才叫「本金已取回」
    ratio = (res.recovered / res.invested) if res.invested > 0 else None
    realized, unrealized, open_cost = _ledger_pnl(res)
    total_pnl = res.market_value - last.net
    items = [
        ("累计买入", _f(res.invested)),
        ("累计回收", _f(res.recovered)),
        ("回收/买入", "—" if ratio is None else f"{ratio * 100:.1f}%"),
        ("当前净投入", _f(last.net)),
        ("当前市值", _f(res.market_value)),
        ("当前持仓成本", "—" if open_cost is None else _f(open_cost)),
        ("当前浮盈", "—" if unrealized is None else _f(unrealized)),
        ("已实现盈亏", "—" if realized is None else _f(realized)),
        ("累计盈亏（已实现+未实现）", _f(total_pnl)),
        ("峰值净投入", f"{_f(peak)}（{res.rows[peak_i].date.isoformat()}）"),
    ]
    cards = "".join(
        f'<div class="kpi"><div class="k">{_esc(k)}</div>'
        f'<div class="v" style="font-size:19px">{v}</div></div>'
        for k, v in items)
    if realized is None or unrealized is None or open_cost is None:
        note = ('<div class="sub" style="margin:2px 0 6px">'
                '<b style="color:#b45309">该回测结果缺少逐日成交明细'
                '（或未平轮已发生部分卖出）：已实现／未实现盈亏不可分拆，'
                '当前持仓成本、当前浮盈与已实现盈亏显示 —。</b> '
                '累计盈亏（已实现+未实现）仍按「期末市值 − 当前净投入」列示，'
                '不用累计值冒充当前浮盈。</div>')
    else:
        note = ('<div class="sub" style="margin:2px 0 6px">'
                '当前浮盈 = 当前未平仓持仓的期末市值 − 当前持仓成本（<b>未实现盈亏</b>，'
                '不含已实现）；累计盈亏（已实现+未实现）= 期末市值 − 当前净投入，'
                '含此前已平仓轮次的盈亏。二者口径不同，不可互相替代。</div>')
    return (f'<div class="headline" style="margin:10px 0 4px">{cards}</div>'
            f'{note}')


#: 图例样式。用 HTML 而不是 SVG `<text>`：SVG 里的文字会和坐标刻度抢位置，
#: 第一版就把「策略累计收益率」压在 223% 那个刻度上，两块字叠成一团。
_LEGEND_CSS = """<style>
.bt-legend{display:flex;gap:18px;flex-wrap:wrap;font-size:11.5px;
 color:#5e6b60;margin:10px 0 4px;background:#fbf8ef;border:1px solid #e6dfd0;
 border-radius:10px;padding:8px 11px}
.bt-chart{background:linear-gradient(180deg,#fffdf8,#fbf7ed);border:1px solid #e3dccc;
 border-radius:14px;padding:8px 6px 4px;margin:8px 0 2px;overflow:auto}
.bt-legend span{display:inline-flex;align-items:center;gap:6px}
.bt-legend i{width:14px;height:3px;border-radius:2px;display:inline-block}
</style>"""


# ---------------------------------------------------------------- 段渲染

def annualized_return(cumulative: float | None, calendar_days: int) -> float | None:
    """累计收益 → 年化收益（365.25 日/年，与 XIRR 同单位）。

    `calendar_days` 必须是**自然日**跨度（不是交易日数）：XIRR 用真实日期折现，
    两者只有在同一时间尺度上才能比较。
    v78：报告「先说结论」必须先折算再比较，否则年化 XIRR 与累计收益
    比大小会把结论说反（见 render_backtest 里的说明）。
    """
    if cumulative is None or calendar_days <= 0 or cumulative <= -1.0:
        return None
    return (1.0 + cumulative) ** (365.25 / calendar_days) - 1.0


def render_backtest(results: dict[str, bt.MetricResult],
                    bounds: Sequence[float],
                    *, caveat: str = "") -> str:
    """第五章：估值分位策略交易回测（PE/PB/PS 三套；5.1 规则 + 5.2~5.4 分口径）。"""
    results = {m: r for m, r in results.items() if m in ("PE", "PB", "PS")}
    if not results:
        return ('<div class="banner miss"><strong>数据不足</strong><br>'
                '<span class="sub">回测未产出任何口径的结果。</span></div>')

    buy_max, sell_min = bt.BUY_MAX, bt.SELL_MIN
    rows = {m: bt.summarize(r) for m, r in results.items()}

    def _cal_days(res: "bt.MetricResult") -> int:
        start = getattr(res, "bh_start_date", None) or (res.rows[0].date if res.rows else None)
        if start is None or not res.rows:
            return 0
        return (res.rows[-1].date - start).days

    def _ann_bh(m: str) -> float | None:
        return annualized_return(rows[m].get("bh_same_start"), _cal_days(results[m]))

    def _pct_or_dash(x: float | None, signed: bool = False) -> str:
        return "—" if x is None else _pc(x)

    parts: list[str] = []

    # ---------------- 5.1 规则
    parts.append("<h3>5.1 回测规则</h3>")
    parts.append(
        '<div class="banner info" style="margin-bottom:12px">'
        '<strong>规则（策略模拟，T 日收盘信号、T+1 日收盘成交；非完整账户模型）</strong>'
        '<ul style="margin:8px 0 6px 18px;padding:0">'
        f'<li><b>买入</b>：当日分位 ≤{buy_max:g}%（低区）→ 按 '
        '<code>P50 / 当日估值</code> 买入<b>名义份额</b>（模拟单位：1 名义份额 = 1 个指数点的名义金额；不是 ETF 份额，也不是手数）。</li>'
        f'<li><b>卖出</b>：当日分位 &gt;{sell_min:g}%（高区）→ 按 '
        '<code>min(当日估值 / P50, 当前持仓)</code> 卖出名义份额；卖光即收回本金，本轮结束。</li>'
        '<li><b>持有</b>：次低区、中区、次高区不动；不追涨、不补仓。</li>'
        '<li><b>暖机</b>：前 100 个交易日只积累历史；未进入估值分区的交易日不产生信号。</li>'
        '<li><b>分区门控</b>：只有该指标已进入估值分区时才可能产生买卖信号，'
        '所以首笔买入可能晚于第 100 个交易日。</li>'
        '</ul>'
        '<div class="sub">P50 = 该估值指标自数据起点至当日的<b>扩张中位数</b>'
        '（估值指标按 §1.1 B 序，反向指标按自然序）；'
        '分位为扩张窗口分位（≤20% 为低区，&gt;80% 为高区）；'
        'PC估值排序：负值按更高估值处理；估值/P50 不可比时不成交。</div>'
        '</div>')

    # ---------------- 汇总表
    ths = ("指标", "样本交易日", "交易轮次（含未平）", "已平仓轮次", "已平仓胜率（n）",
           "策略 XIRR（年化）", "买入持有（同起始累计）", "买入持有（同起始年化）",
           "累计买入流水", "峰值净投入", "累计回收", "期末市值",
           "累计盈亏（已实现+未实现）", "空仓交易日")
    trs = []
    for m, res in results.items():
        s = rows[m]
        win = ("—" if s["win_rate"] is None
               else f"{s['win_rate'] * 100:.0f}%（{s['closed_trades']}）")
        cls = ' class="warnrow"' if s["zero_hold_days"] == s["days"] else ""
        trs.append(
            f"<tr{cls}><td><b>{_esc(m)}</b></td><td>{s['days']}</td>"
            f"<td>{s['trades']}</td><td>{s['closed_trades']}</td>"
            f"<td>{win}</td><td class='mono'>{_pct_or_dash(s['xirr'])}</td>"
            f"<td class='mono'>{_pct_or_dash(s.get('bh_same_start'))}</td>"
            f"<td class='mono'>{_pct_or_dash(_ann_bh(m))}</td>"
            f"<td>{_f(s['invested'])}</td><td>{_f(s.get('peak_net'))}</td>"
            f"<td>{_f(s['recovered'])}</td><td>{_f(s['market_value'])}</td>"
            f"<td>{_f(s['pnl'])}</td><td>{s['zero_hold_days']}</td></tr>")
    parts.append(
        '<div class="scroll"><table><thead><tr>'
        + "".join(f"<th>{_esc(t)}</th>" for t in ths)
        + "</tr></thead><tbody>" + "".join(trs) + "</tbody></table></div>"
        '<div class="sub" style="margin:6px 0 12px">'
        '金额单位：元，按万/亿自动缩写；胜率仅统计<b>已平仓轮次</b>，'
        '<b>已平仓 &lt;5 轮时仅作记录、不具统计意义</b>；'
        'XIRR 为资金流年化内部收益率，与累计收益不可直接比大小；'
        '逐笔买卖金额与累计列已交叉核对；“累计买入流水”是毛流水，不是最大本金；若某口径为空仓，整行以警示色标出。</div>')

    # ---------------- 口径说明（不做跑赢/跑输裁决）
    parts.append(
        '<div class="banner info" style="margin-bottom:12px">'
        '<strong>5.1 表怎么读</strong><br><span class="sub">'
        '策略 XIRR 是按买入/卖出资金流计算的 IRR；买入持有是首笔买入日一次性买入、'
        '持有到期末的时间加权年化。两者起点已对齐，但现金流结构不同，'
        '不能直接把两个百分数相减得出“跑赢/跑输”。本表并列披露，只作描述；'
        '要判定策略优劣，应另建同本金、同现金规则的可投资账户模型。'
        '</span></div>')
    # ---------------- 胜率 — 的解释
    unfinished = [m for m, r in results.items()
                  if r.trades and not any(t.closed for t in r.trades)]
    if unfinished:
        parts.append(
            f'<div class="banner info" style="margin-bottom:12px">'
            f'<strong>为什么「已平仓胜率」是「—」</strong><br>'
            f'<span class="sub">{"、".join(unfinished)} 的当前轮次尚未卖光平仓。'
            f'卖出条件是分位 &gt;{sell_min:g}% 且持续卖出至持仓归零，'
            '长期不回落的指数可能多年不平一轮；这不是数据缺失。</span></div>')

    # ---------------- 5.2~5.4 分口径
    for k, (m, res) in enumerate(results.items(), start=2):
        s = rows[m]
        if not res.rows:
            parts.append(f'<h3>5.{k} {_esc(m)}-TTM 回测</h3>'
                         + (f'<div class="sub">{_esc(s["note"])}</div>' if s.get("note") else ""))
            continue
        ann = _ann_bh(m)
        win = "—" if s["win_rate"] is None else f"{s['win_rate'] * 100:.1f}%"
        line = (f"策略 XIRR <b>{_pct_or_dash(s['xirr'])}</b>（年化），"
                f"同起始买入持有 <b>{_pct_or_dash(s.get('bh_same_start'))}</b>"
                f"（折年化 {_pct_or_dash(ann)}）；"
                f"已平仓胜率 <b>{win}</b>"
                f"（已平仓 {s['closed_trades']} 轮）"
                f"；空仓 <b>{s['zero_hold_days']}</b> / {s['days']} 个交易日。")
        parts.append(f'<h3>5.{k} {_esc(m)}-TTM 回测</h3>')
        parts.append(f'<div class="sub" style="margin-bottom:8px">{line}</div>')
        parts.append(render_ledger(res))
        parts.append(
            '<div class="bt-legend">'
            '<span><i style="background:#2563eb"></i>策略累计收益率（左轴）</span>'
            '<span><i style="background:#8792a2"></i>买入持有净值 − 1（左轴）</span>'
            '<span><i style="background:#d97706"></i>净投入金额（右轴）</span>'
            '</div>')
        parts.append('<div class="bt-chart">' + render_equity_svg(res) + '</div>')
        parts.append(
            '<div class="sub" style="margin-top:4px">'
            '<b style="color:#2563eb">蓝线</b>＝策略累计收益率（（回收＋市值−累计买入）÷累计买入）；未投入时断开，不画成 0。'
            '<b>灰线</b>＝同期买入持有净值 − 1。'
            '<b style="color:#d97706">橙线</b>＝净投入金额。'
            '三条线各回答一个问题：策略赚没赚、机会成本多少、压了多少钱。</div>')
        closed = [x for x in res.trades if x.closed]
        last_date = res.rows[-1].date if res.rows else None
        last_price = res.rows[-1].price if res.rows else 0.0

        def _trade_row(x):
            end = x.close_date or last_date or x.open_date
            hold = (end - x.open_date).days
            if x.closed and x.ret is not None:
                ret_txt = _pc(x.ret)
            elif x.bought > 0:
                mv = x.shares * last_price
                r = (x.sold + mv) / x.bought - 1
                word = "浮盈" if r >= 0 else "浮亏"
                ret_txt = f"未平（{word} {r * 100:+.2f}%）"
            else:
                ret_txt = "—"
            return (f"<tr><td>{x.open_date.isoformat()}</td>"
                    f"<td>{x.close_date.isoformat() if x.close_date else '未平'}</td>"
                    f"<td>{hold}</td><td>{x.buy_days}</td><td>{x.sell_days}</td>"
                    f"<td>{_f(x.bought)}</td><td>{_f(x.sold)}</td>"
                    f"<td class='mono'>{ret_txt}</td></tr>")

        trows = "".join(_trade_row(x) for x in res.trades[:60])
        parts.append(
            f'<details style="margin:8px 0 18px"><summary>逐轮明细'
            f'（共 {len(res.trades)} 轮，已平 {len(closed)} 轮；最多显示 60 行，完整见 CSV）'
            f'</summary><div class="scroll"><table><thead><tr>'
            '<th>开轮日</th><th>平轮日</th><th>持有天数</th><th>买入天数</th>'
            '<th>卖出天数</th><th>买入金额</th><th>回收金额</th><th>本轮收益</th>'
            f'</tr></thead><tbody>{trows}</tbody></table></div></details>')

    return _LEGEND_CSS + "".join(parts)


def write_csv(out_dir, results: dict[str, bt.MetricResult]) -> list:
    """逐日明细落盘。列名沿用旧技能的表，用户已有的 Excel 公式继续能用。"""
    from pathlib import Path

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    cols = ["日期", "点位", "估值", "分位(%)", "P50", "P50口径注", "P50状态", "动作", "Δ份额",
            "发生金额", "持仓份额", "累计买入", "累计回收", "净投入",
            "市值", "浮盈"]
    for m, res in results.items():
        if not res.rows:
            continue
        p = out_dir / f"回测明细_{m}.csv"
        lines = [",".join(cols)]
        for r in res.rows:
            lines.append(",".join([
                r.date.isoformat(),
                f"{r.price:.4f}",
                "" if r.value is None else f"{r.value:.6f}",
                "" if r.pct is None else f"{r.pct:.4f}",
                "" if r.p50 is None else f"{r.p50:.6f}",
                # DYR 是「越大越便宜」，算分位前取负。P50 存的是取负后的值，
                # 与左列「估值」不同号，不注释读者会以为表坏了。
                ("取负后(越大越便宜)" if r.inverted else ""),
                r.p50_status,
                r.action,
                f"{r.d_shares:.6f}", f"{r.amount:.2f}", f"{r.shares:.6f}",
                f"{r.invested:.2f}", f"{r.recovered:.2f}", f"{r.net:.2f}",
                f"{r.market_value:.2f}", f"{r.pnl:.2f}",
            ]))
        p.write_text("\n".join(lines), encoding="utf-8-sig")
        written.append(p)
    return written
