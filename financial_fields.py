# -*- coding: utf-8 -*-
"""财务原始字段按市场的唯一映射（生产与独立复核共用）。

用户最终口径（v480）：

* 估值倍数仍直接取理杏仁指数成品 ``pe_ttm.mcw`` / ``pb.mcw`` /
  ``ps_ttm.mcw``，不自算。
* 财报原值用于条件5、真实财报归因、财务分位、财务环比，按 ``area`` 取字段：

  ==========  =============================  =============================  ====================
  指标        cn（A股）                       hk（港股）                      us（美股，未验证）
  ==========  =============================  =============================  ====================
  PE          q.ps.npatoshopc.ttm             q.ps.npatoshopc.ttm             q.ps.npatshaoehopc.ttm
  PB          q.bs.tetoshopc.t                q.bs.tetshaoehopc.t             q.bs.tetshaoehopc.t → q.bs.toe.t
  PS          q.ps.toi.ttm                    q.ps.toi.ttm                    q.ps.toi.ttm
  ==========  =============================  =============================  ====================

* ``cn`` PE 字段 ``q.ps.npatoshopc.ttm`` 是归母普通股净利润 TTM；
  PB 字段 ``q.bs.tetoshopc.t`` 是归母普通股权益合计（时点）。
* ``hk`` PE 同上；PB 字段 ``q.bs.tetshaoehopc.t`` 是归母股东及其他权益持有者
  权益合计（时点），属**宽口径**（包含其他权益工具），是实测后的暂选字段，
  **原因与官方 PB 分母的精确对应关系待核**。代码与注释不得再把它简写成
  “归母净资产”。港股不使用 A 股的 ``q.bs.tetoshopc.t``，也不以总权益替代。
* ``us`` 尚未验证，维持既有规则与例外：PE 沿用旧
  ``q.ps.npatshaoehopc.ttm``；PB 优先既有 ``q.bs.tetshaoehopc.t``，缺失时
  允许受控回退到 ``q.bs.toe.t``（并保留“总权益替代待核”含义）；PS 同为
  ``q.ps.toi.ttm``。不得把 A/港的新结论套到美股。
* 旧 A/港 PE 口径 ``q.ps.npatshaoehopc.ttm`` 与旧 A 股 PB 口径
  ``q.bs.tetshaoehopc.t`` 不再用于 A/港；本模块不保留任何旧字段读取兜底。

本模块只含纯常量与纯函数（仅依赖标准库），不导入取数、契约、统计或渲染层。
独立复核 oracle 只共用这张字段映射表，不共用生产计算逻辑。
"""
from __future__ import annotations

from typing import Any

__all__ = [
    "AREAS",
    "METRICS",
    "METRIC_LABELS",
    "INTERNAL_FIELDS",
    "FIELD_PATHS",
    "normalize_area",
    "paths_for",
    "fin_metrics",
    "allowed_fin_paths",
    "all_fin_metrics",
]

AREAS: tuple[str, ...] = ("cn", "hk", "us")
METRICS: tuple[str, ...] = ("PE", "PB", "PS")

#: 报告/条件5展示用的中性标签（不把宽口径或旧口径写成“归母净利润/归母净资产”）。
METRIC_LABELS: dict[str, str] = {
    "PE": "净利润TTM",
    "PB": "净资产",
    "PS": "营业总收入TTM",
}

#: 规整后 FinPoint / 归因 lookup 使用的内部键（保持历史接口稳定）。
INTERNAL_FIELDS: dict[str, str] = {
    "PE": "np_ttm",
    "PB": "equity",
    "PS": "revenue_ttm",
}

#: area -> metric -> 候选字段路径（按优先级排列；仅 us 的 PB 有受控回退）。
FIELD_PATHS: dict[str, dict[str, tuple[str, ...]]] = {
    "cn": {
        "PE": ("q.ps.npatoshopc.ttm",),
        "PB": ("q.bs.tetoshopc.t",),
        "PS": ("q.ps.toi.ttm",),
    },
    "hk": {
        "PE": ("q.ps.npatoshopc.ttm",),
        # 宽口径：归母股东及其他权益持有者权益合计；实测暂选，原因待核。
        "PB": ("q.bs.tetshaoehopc.t",),
        "PS": ("q.ps.toi.ttm",),
    },
    "us": {
        # 美股未验证：PE 沿用旧字段。
        "PE": ("q.ps.npatshaoehopc.ttm",),
        # 既有规则：优先旧权益字段，缺失时受控回退到总权益 toe.t。
        "PB": ("q.bs.tetshaoehopc.t", "q.bs.toe.t"),
        "PS": ("q.ps.toi.ttm",),
    },
}


def normalize_area(area: Any) -> str:
    """校验并返回规范 area；未知/为空直接报错，不静默兜底。"""
    key = str(area or "").strip().lower()
    if key not in FIELD_PATHS:
        raise ValueError(f"未知 areaCode：{area!r}；可选 {AREAS}")
    return key


def paths_for(area: Any, metric: str) -> tuple[str, ...]:
    """返回某 area/指标按优先级排列的候选财报字段路径（含 ``q.`` 前缀）。"""
    key = normalize_area(area)
    m = str(metric or "").strip().upper()
    if m not in FIELD_PATHS[key]:
        raise ValueError(f"未知财务指标：{metric!r}；可选 {METRICS}")
    return FIELD_PATHS[key][m]


def fin_metrics(area: Any) -> tuple[str, ...]:
    """该 area 一次请求所需的完整 metricsList（PE→PB→PS，去重保序）。"""
    key = normalize_area(area)
    out: list[str] = []
    for m in METRICS:
        for path in FIELD_PATHS[key][m]:
            if path not in out:
                out.append(path)
    return tuple(out)


def allowed_fin_paths(area: Any) -> frozenset[str]:
    """该 area 允许读取的财报字段白名单（旧 A/港字段不在其中）。"""
    return frozenset(fin_metrics(area))


def all_fin_metrics() -> tuple[str, ...]:
    """全市场并集（仅用于审计/测试清点，生产请求必须按 area 取 ``fin_metrics``）。"""
    out: list[str] = []
    for area in AREAS:
        for path in fin_metrics(area):
            if path not in out:
                out.append(path)
    return tuple(out)
