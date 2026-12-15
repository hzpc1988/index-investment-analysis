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
