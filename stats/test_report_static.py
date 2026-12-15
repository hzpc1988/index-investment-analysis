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
    assert "const tipW=tip.offsetWidth||196;" in js
    assert "boxW-184" not in js
    # 中点按实际横轴绘图区（x0=58, padR=58）计算；数据点与竖线同一画布坐标
    assert "const x0=58,padR=58,pw=Math.max(0,boxW-x0-padR),mid=x0+pw/2;" in js
    assert "const place=tipPlacement(px,mid,boxW,tipW,12);" in js
    assert 'tip.style.left=place.left+"px";' in js
    assert "tip.dataset.side=place.side;" in js
    # 主图与分母图都走同一个 showTip（同一规则）
    assert js.count("showTip(metric,years,i,") == 2


def test_v387_distribution_tooltip_is_more_translucent_yet_readable():
    """估值分布悬浮框：底色更透明、磨砂更强，同时提高文字/分隔线对比度；尺寸与定位契约不变。"""
    css = distribution._CSS
    start = css.index(".tip{position:absolute")
    tip = css[start:css.index("\ndetails{", start)]
    # 更半透明：旧底色 alpha .72/.60 → 新 .58/.44；整框 opacity 也略降
    assert "rgba(22,42,30,.58)" in tip and "rgba(8,22,14,.44)" in tip
    assert "rgba(24,42,30,.72)" not in tip and "rgba(12,25,17,.60)" not in tip
    assert "opacity:.97" in tip
    # 通透后仍清晰：加强背景模糊/饱和度，提亮正文、标签、日期，并加轻微文字阴影
    for prefix in ("-webkit-backdrop-filter:blur(20px) saturate(1.60)", "backdrop-filter:blur(20px) saturate(1.60)"):
        assert prefix in tip
    assert "color:#fbfdf8" in tip and "text-shadow:0 1px 2px rgba(0,0,0,.40)" in tip
    assert "color:#e8f2eb" in tip and "color:#e0ece4" in tip
    assert "border:1px solid rgba(255,255,255,.32)" in tip
    assert "border-top:1px solid rgba(255,255,255,.20)" in tip
    # 不动尺寸/定位契约：宽度仍 176px，镜像定位函数与真实宽度测量仍在
    assert "width:176px" in tip and "padding:7px 9px" in tip
    js = distribution._JS
    assert "function tipPlacement(px, mid, boxW, tipW, gap)" in js
    assert "const tipW=tip.offsetWidth||196;" in js
