# -*- coding: utf-8 -*-
"""报告静态冒烟：中位数历史分位只在 tooltip，数据契约存在。"""
from __future__ import annotations

import distribution


def test_report_js_has_median_pct_tooltip_and_no_axis_series():
    js = distribution._JS
    assert "median_pct" in js
    assert "历史分位" in js
    # 历史分位不得进入右轴/CSV 之外的独立画布
    assert "area-median_pct" not in js
    assert "den-median_pct" not in js


def test_v386_distribution_tooltip_flips_around_time_axis_midpoint():
    """估值分布悬浮框：竖线在左半轴→框在竖线右；竖线在右半轴→框在竖线左。"""
    js = distribution._JS
    assert "function tipPlacement(px, mid, boxW, tipW, gap)" in js
    # 方向判定只由竖线 x 与当前时间轴中点决定；中点本身归右（稳定边界）
    assert 'let side=px<=mid?"right":"left";' in js
    # 右置：竖线右侧 12px；左置：框的右边缘在竖线左侧 12px（用真实框宽，不再写死 184）
    assert "const right=px+gap, left=px-gap-tipW;" in js
    assert "const tipW=tip.offsetWidth||212;" in js
    assert "boxW-184" not in js
    # 中点按实际横轴绘图区（x0=58, padR=58）计算；数据点与竖线同一画布坐标
    assert "const x0=58,padR=58,pw=Math.max(0,boxW-x0-padR),mid=x0+pw/2;" in js
    assert "const place=tipPlacement(px,mid,boxW,tipW,12);" in js
    assert 'tip.style.left=place.left+"px";' in js
    assert "tip.dataset.side=place.side;" in js
    # 主图与下方分母只数联动图共用同一个 showTip。
    assert js.count("showTip(metric,years,i,") == 2


def test_v389_distribution_tooltip_really_more_translucent_and_readable():
    """估值分布悬浮框：覆盖率再降到 .44/.34/.30 + opacity .96，用 backdrop 压暗/柔化守住对比度。"""
    css = distribution._CSS
    start = css.index(".tip{position:absolute")
    tip = css[start:css.index("\n@media", start)]
    # 真正更半透明：v387 .58→.44、v388 只到 .52→.44；v389 覆盖 alpha 再降到 .44/.34/.30，整框 opacity .96
    assert "linear-gradient(145deg,rgba(2,12,8,.44) 0%,rgba(0,8,5,.34) 55%,rgba(0,4,2,.30) 100%)" in tip
    assert "rgba(4,16,10,.52)" not in tip and "rgba(2,11,7,.46)" not in tip and "rgba(0,6,3,.44)" not in tip
    assert "rgba(22,42,30,.58)" not in tip and "rgba(8,22,14,.44)" not in tip
    assert "rgba(24,42,30,.72)" not in tip and "rgba(12,25,17,.60)" not in tip
    assert "opacity:.96" in tip
    # 通透后仍清晰：更深模糊 + 用 brightness(.80) 压暗背后色带（不是加厚底色）+ 近白文字/更深柔影
    for prefix in ("-webkit-backdrop-filter:blur(26px) saturate(1.45) brightness(.80)",
                   "backdrop-filter:blur(26px) saturate(1.45) brightness(.80)"):
        assert prefix in tip
    assert "color:#fff" in tip and "text-shadow:0 1px 2px rgba(0,0,0,.78),0 0 10px rgba(0,0,0,.42)" in tip
    assert "color:#f3f8f4" in tip and "color:#eef6f1" in tip and "font-weight:600" in tip
    assert "border:1px solid rgba(255,255,255,.40)" in tip and "border-radius:12px" in tip
    assert "border-bottom:1px solid rgba(255,255,255,.30)" in tip
    assert "border-top:1px solid rgba(255,255,255,.28)" in tip
    assert "background:linear-gradient(135deg,rgba(12,32,21,.86),rgba(4,16,10,.80))" in tip
    # 用户最终决定：恢复统一两列三行网格（低/次低、中/次高、高/空，中位两行各跨2列），
    # 只数保留；不要 flex-wrap 随宽度乱换行。
    for decl in ("width:max-content", "max-width:calc(100vw - 24px)",
                 "padding:8px 10px", "font-size:11px", "line-height:1.40",
                 "display:grid;grid-template-columns:1fr 1fr", "gap:4px 14px",
                 "grid-column:1/-1", "display:flex;justify-content:space-between",
                 "font-variant-numeric:tabular-nums"):
        assert decl in tip
    assert "width:188px" not in tip
    assert "display:flex;flex-wrap:wrap" not in tip and "gap:3px 10px" not in tip
    # 定位仍按真实渲染宽度动态测量（极端兜底值不改定位公式）
    js = distribution._JS
    assert "function tipPlacement(px, mid, boxW, tipW, gap)" in js
    assert "const tipW=tip.offsetWidth||212;" in js


def test_v389_distribution_axis_line_is_clamped_to_x_axis_range_inclusive():
    """主图悬浮竖线只能落在 X 轴绘图区 [x0, x0+pw]（含端点）；提示锚点用同一 lineX。"""
    js = distribution._JS
    assert "function axisLineX(px, x0, pw){" in js
    assert "return Math.max(x0, Math.min(x0+pw, px));" in js
    # 主图与分母联动图各钳制一次；同一 hover 规则。
    assert js.count("const lineX=axisLineX(px,x0,pw);") == 2
    assert js.count("let i=n===1?0:Math.round((lineX-x0)/pw*(n-1));") == 2
    assert 'line.style.left=(rect.left-sr.left+lineX)+"px";' in js  # 主图
    assert 'line.style.left=(rect.left-sr.left+lineX)+"px";line.style.display="block";}' in js  # 分母图
    assert "function drawDenom(metric, years, hoverIndex){" in js
    # 悬浮框锚点与竖线完全一致：左半轴在竖线右，右半轴在竖线左（含钳到端点后的情形）
    assert "showTip(metric,years,i,lineX);" in js
    assert "showTip(metric,years,i,lineX+(rect.left-ar.left));" in js
    assert 'function render(metric){' in js and 'drawDenom(metric,years,null);' in js
    # 旧的“竖线用原始鼠标 px、可跑进轴外留白”写法必须消失
    assert "Math.min(rect.left-sr.left+px,rect.width)" not in js
    assert "showTip(metric,years,i,px);" not in js
    assert "showTip(metric,years,i,ev.clientX-ar.left);" not in js
    assert "line.style.left=(rect.left-sr.left+px)" not in js
