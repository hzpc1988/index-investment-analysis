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


def render_equity_svg(res: bt.MetricResult, *, w: int = 1000, h: int = 340) -> str:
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
    bh = [r.price / p0 for r in rows]
    # 策略累计收益率：未投入时为 None（线段断开），而不是 0——
    # 画成 0 会和「投了但打平」混成一条线。
    ret: list[float | None] = []
    for r in rows:
        ret.append((r.recovered + r.market_value) / r.invested - 1
                   if r.invested > 0 else None)
    net = [r.net for r in rows]

    pad_l, pad_r, pad_t, pad_b = 58, 62, 16, 34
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

    nz = [x for x in net if x > 0]
    nmax = max(nz) if nz else 1.0

    def py_money(v: float) -> float:
        return pad_t + ih * (1 - v / (nmax * 1.15))

    grid = []
    for k in range(5):
        v = ymin + (ymax - ymin) * k / 4
        y = py(v)
        grid.append(
            f'<line x1="{pad_l}" y1="{y:.1f}" x2="{w - pad_r}" y2="{y:.1f}" '
            f'stroke="#2a333e" stroke-width="1"/>'
            f'<text x="{pad_l - 8}" y="{y + 4:.1f}" text-anchor="end" '
            f'fill="#6b7885" font-size="11">{v * 100:.0f}%</text>')
    for k in range(3):
        v = nmax * k / 2
        y = py_money(v * 1.0)
        grid.append(
            f'<text x="{w - pad_r + 8}" y="{y + 4:.1f}" fill="#ffb020" '
            f'font-size="11">{v / 1e4:.0f}万</text>')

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
                f'stroke="#6b7885" stroke-width="1" stroke-dasharray="3 3"/>')

    ticks = []
    for k in range(5):
        i = round((len(rows) - 1) * k / 4)
        ticks.append(
            f'<text x="{px(i):.1f}" y="{h - 12}" text-anchor="middle" '
            f'fill="#6b7885" font-size="11">{rows[i].date.isoformat()[:7]}</text>')

    warm = ""
    if len(rows) > bt.MIN_DAYS:
        xw = px(bt.MIN_DAYS - 1)
        warm = (f'<line x1="{xw:.1f}" y1="{pad_t}" x2="{xw:.1f}" y2="{h - pad_b}" '
                f'stroke="#ffb020" stroke-width="1" stroke-dasharray="4 4" opacity=".55"/>'
                f'<text x="{xw + 5:.1f}" y="{h - pad_b - 4}" fill="#ffb020" font-size="11">'
                f'暖机 {bt.MIN_DAYS} 日 →</text>')

    seg_svg = "".join(
        f'<polyline points="{" ".join(seg)}" fill="none" stroke="#4aa8ff" stroke-width="2"/>'
        for seg in segs)

    return (
        f'<svg viewBox="0 0 {w} {h}" width="100%" style="max-width:{w}px;display:block" '
        f'role="img" aria-label="策略累计收益率、买入持有净值与资金占用">'
        + "".join(grid) + zero + "".join(ticks) + warm +
        f'<polyline points="{money_pts}" fill="none" stroke="#ffb020" '
        f'stroke-width="1.2" opacity=".65"/>'
        f'<polyline points="{bh_pts}" fill="none" stroke="#6b7885" stroke-width="1.6"/>'
        + seg_svg + '</svg>')


def render_ledger(res: bt.MetricResult) -> str:
    """资金往来摘要。表格里那四列（买入/回收/市值/浮盈）单独看会互相矛盾，
    这一块把「钱从哪来、到哪去」摊开，读者不用自己做减法。"""
    if not res.rows:
        return ""
    peak = max(r.net for r in res.rows)
    peak_i = max(range(len(res.rows)), key=lambda i: res.rows[i].net)
    last = res.rows[-1]
    # 回收 / 买入：>100% 才叫「本金已取回」
    ratio = (res.recovered / res.invested) if res.invested > 0 else None
    items = [
        ("累计买入", _f(res.invested)),
        ("累计回收", _f(res.recovered)),
        ("回收/买入", "—" if ratio is None else f"{ratio * 100:.1f}%"),
        ("当前净投入", _f(last.net)),
        ("当前市值", _f(res.market_value)),
        ("当前浮盈", _f(res.market_value - last.net)),
        ("峰值净投入", f"{_f(peak)}（{res.rows[peak_i].date.isoformat()}）"),
    ]
    cards = "".join(
        f'<div class="kpi"><div class="k">{_esc(k)}</div>'
        f'<div class="v" style="font-size:19px">{v}</div></div>'
        for k, v in items)
    return f'<div class="headline" style="margin:10px 0 4px">{cards}</div>'


#: 图例样式。用 HTML 而不是 SVG `<text>`：SVG 里的文字会和坐标刻度抢位置，
#: 第一版就把「策略累计收益率」压在 223% 那个刻度上，两块字叠成一团。
_LEGEND_CSS = """<style>
.bt-legend{display:flex;gap:20px;flex-wrap:wrap;font-size:12px;
 color:#9aa8b8;margin:10px 0 4px}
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
    """四个口径并列。任一为空 → 该口径显示「数据不足」，不影响别的口径。"""
    if not results:
        return ('<div class="banner miss"><strong>数据不足</strong><br>'
                '<span class="sub">回测未产出任何口径的结果。</span></div>')

    l1, l2, l3, l4 = bounds
    head = (
        f'<div class="banner info" style="margin-bottom:16px">'
        f'<strong>这段是什么</strong><br>'
        f'<span class="sub">按估值分位执行的纪律模拟：分位 ≤ {l1:g} 或 ≤ {l2:g} 时按 '
        f'<code>P50 / 当日估值</code> 买入份额；分位 &gt; {l3:g} 时按 '
        f'<code>min(当日估值 / P50, 持仓)</code> 卖出，卖光取回本金；'
        f'区间内不动。前 {bt.MIN_DAYS} 个交易日只积累历史、不出信号。</span><br>'
        f'<span class="sub errtext"><b>口径差（必读）</b>：{_esc(caveat or "—")}。'
        f'本段是账户模拟，收益不等于实盘可实现收益。</span></div>')

    # 先说结论再看表：四个口径里跑赢买入持有的有几个。
    # 不做「跑赢就是好」的暗示——单指数单区间，胜率是随机的；
    # 但**不写这句，读者会以为四个口径都跑赢了**（表格里 XIRR 那一列正负混杂，
    # 数字小、不显眼，很容易被读成「都差不多」）。
    # v78 修一个会**把结论说反**的单位错误：
    #   原实现 `r.xirr > r.bh_return` 拿「年化 XIRR」和「累计买入持有收益」比大小。
    #   合成样本实测：XIRR 12.64%/年 vs 累计 422.03%（折年化 8.65%），
    #   实际 3/4 口径跑赢，报告却印「四套口径全部跑输」。
    #   现在两边都折成年化再比。
    rows = {m: bt.summarize(r) for m, r in results.items()}

    def _cal_days(res: "bt.MetricResult") -> int:
        """自然日跨度。XIRR 按真实日期折现，累计收益也必须按自然日折年化。"""
        return (res.rows[-1].date - res.rows[0].date).days if len(res.rows) >= 2 else 0

    beat = []
    for m, r in results.items():
        ann = annualized_return(r.bh_return, _cal_days(r))
        if ann is not None and r.xirr is not None and r.xirr > ann:
            beat.append(m)
    if results and all(r.bh_return is not None for r in results.values()):
        first_m = next(iter(results))
        bh = results[first_m].bh_return
        bh_ann = annualized_return(bh, _cal_days(results[first_m]))
        if beat:
            verdict = (f'<b>四套口径里，{len(beat)} 套跑赢买入持有</b>'
                       f'（{"、".join(beat)}；同期买入持有 {_pc(bh)}，'
                       f'折年化 {_pc(bh_ann)}）。'
                       f'其余口径<b>跑输</b>——这在这套纪律里很正常：'
                       f'它在高位会卖出，而单边上涨的区间里提前离场必然跑输。')
        else:
            verdict = (f'<b>四套口径全部跑输买入持有</b>（同期 {_pc(bh)}，'
                       f'折年化 {_pc(bh_ann)}）。'
                       f'不代表纪律无效：它在下跌段少亏、在上涨段少赚，'
                       f'差别要拉到完整周期才看得出来。')
    verdict_box = (f'<div class="banner info" style="margin-bottom:14px">'
                   f'<strong>先说结论</strong><br><span class="sub">{verdict}'
                   f'这是<b>单指数、单区间</b>的回测，不构成对策略优劣的裁决。</span></div>'
                   if verdict else "")

    # 汇总表
    ths = ("口径", "交易日", "轮次", "已平轮", "胜率", "XIRR(年化)",
           "买入持有(累计/年化)", "累计买入", "累计回收", "期末市值", "浮盈",
           "空仓天数", "恒等式误差")
    trs = []
    for m, res in results.items():
        s = bt.summarize(res)
        win = "—" if s["win_rate"] is None else f"{s['win_rate'] * 100:.0f}%"
        cls = ' class="warnrow"' if s["zero_hold_days"] == s["days"] else ""
        trs.append(
            f"<tr{cls}><td>{_esc(m)}</td><td>{s['days']}</td><td>{s['trades']}</td>"
            f"<td>{s['closed_trades']}</td><td>{win}</td>"
            f"<td class=\"mono\">{_pc(s['xirr'])}</td>"
            f"<td class=\"mono\">{_pc(s['bh_return'])} / "
            f"{_pc(annualized_return(s['bh_return'], _cal_days(res)))}</td>"
            f"<td>{_f(s['invested'])}</td><td>{_f(s['recovered'])}</td>"
            f"<td>{_f(s['market_value'])}</td><td>{_f(s['pnl'])}</td>"
            f"<td>{s['zero_hold_days']}</td>"
            f"<td class=\"mono\">{s['identity_err']:.1e}</td></tr>")

    table = (f'<div class="scroll"><table><thead><tr>'
             + "".join(f"<th>{_esc(t)}</th>" for t in ths)
             + "</tr></thead><tbody>" + "".join(trs) + "</tbody></table></div>")

    # 「胜率 —」不是数据缺失，是**这一轮还没平**。
    # 不解释的话，读者会把它当缺数据；而真相是这套纪律卖光的条件很苛刻
    # （要一路涨到分位 > 65 且卖够份数），长期不回落的指数可能几年都不平一轮。
    unfinished = [m for m, r in results.items()
                  if r.trades and not any(t.closed for t in r.trades)]
    why = ""
    if unfinished:
        why = (f'<div class="banner info" style="margin-top:12px">'
               f'<strong>为什么「胜率」是「—」</strong><br>'
               f'<span class="sub">{"、".join(unfinished)} 这几套口径的当前轮次'
               f'<b>还没有卖光平仓</b>，所以没有「一轮完整买卖」可以算胜率。'
               f'这不是缺数据：这套纪律要「分位升过 {l3:g} 并且卖够份额」才平轮，'
               f'长期不回落的指数可能好几年都平不了一轮。'
               f'看「XIRR」和下方逐轮表，比看胜率更贴近实际。</span></div>')


    # 每个口径一张图 + 逐笔表
    blocks = []
    for m, res in results.items():
        s = bt.summarize(res)
        note = f'<div class="sub">{_esc(s["note"])}</div>' if s.get("note") else ""
        if not res.rows:
            blocks.append(f'<h3>{_esc(m)}</h3>{note}')
            continue
        closed = [t for t in res.trades if t.closed]
        trows = "".join(
            f"<tr><td>{t.open_date.isoformat()}</td>"
            f"<td>{t.close_date.isoformat() if t.close_date else '未平'}</td>"
            f"<td>{t.hold_days}</td><td>{t.buy_days}</td><td>{t.sell_days}</td>"
            f"<td>{_f(t.bought)}</td><td>{_f(t.sold)}</td>"
            f"<td class=\"mono\">{_pc(t.ret)}</td></tr>"
            for t in res.trades[:60])
        blocks.append(
            f'<h3>{_esc(m)} —— 收益与资金占用</h3>{note}'
            + render_ledger(res)
            + '<div class="bt-legend">'
              '<span><i style="background:#4aa8ff"></i>策略累计收益率（左轴 %）</span>'
              '<span><i style="background:#6b7885"></i>买入持有净值 − 1（左轴 %）</span>'
              '<span><i style="background:#ffb020"></i>资金占用（右轴）</span>'
              '</div>'
            + render_equity_svg(res) +
            f'<div class="sub" style="margin-top:6px">'
            f'<b style="color:#4aa8ff">蓝线</b>＝策略累计收益率'
            f'（已回收 ＋ 当前市值 ÷ 累计买入 − 1），<b>未投入的日子断开不画</b>；'
            f'<b>灰线</b>＝同期买入持有净值 − 1；'
            f'<b style="color:#ffb020">橙线（右轴）</b>＝净投入金额，'
            f'看「压了多少钱在里面」。三条线各答一个问题，别拿一条替另一条。</div>'
            f'<details><summary>逐轮明细（{len(res.trades)} 轮，'
            f'已平 {len(closed)} 轮；最多显示 60 行，完整见 CSV）</summary>'
            f'<div class="scroll"><table><thead><tr><th>开轮</th><th>平轮</th>'
            f'<th>持有天数</th><th>买入天数</th><th>卖出天数</th>'
            f'<th>买入金额</th><th>回收金额</th><th>本轮收益</th>'
            f'</tr></thead><tbody>{trows}</tbody></table></div></details>')

    return head + verdict_box + table + why + _LEGEND_CSS + "".join(blocks)


def write_csv(out_dir, results: dict[str, bt.MetricResult]) -> list:
    """逐日明细落盘。列名沿用旧技能的表，用户已有的 Excel 公式继续能用。"""
    from pathlib import Path

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    cols = ["日期", "点位", "估值", "分位(%)", "P50", "P50口径注", "动作", "Δ份额",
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
                r.action,
                f"{r.d_shares:.6f}", f"{r.amount:.2f}", f"{r.shares:.6f}",
                f"{r.invested:.2f}", f"{r.recovered:.2f}", f"{r.net:.2f}",
                f"{r.market_value:.2f}", f"{r.pnl:.2f}",
            ]))
        p.write_text("\n".join(lines), encoding="utf-8-sig")
        written.append(p)
    return written
