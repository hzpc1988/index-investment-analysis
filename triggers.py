# -*- coding: utf-8 -*-
"""Single source for feature trigger words."""
FEATURE1 = {
    "全指数估值分布", "估值分布",
    "低估指数占比", "低估占比", "低估分布",
    "高估指数占比", "高估占比", "高估分布",
    "低估高估指数占比",
}

FEATURE2 = {
    "选指数", "选指", "选基金", "选基", "选ETF",
    "筛选指数", "筛选基金", "筛选ETF",
    "可投ETF", "可投指数", "可投基金",
    "低估指数", "低估ETF", "低估基金", "低估指数基金",
}

ALL = FEATURE1 | FEATURE2
