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
