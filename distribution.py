# -*- coding: utf-8 -*-
"""功能一：全指数估值分布。

输入：
  触发词 → 自动转 atlas，一次输出功能一+功能二；
  单功能调试：python distribution.py --distribution-only

输出：
  reports_distribution/<YYYYMMDD>/
    估值分布_<日期>.html / report.md
    distribution_PE.csv / distribution_PB.csv / distribution_PS.csv

口径：
  - 全市场合并：A股、港股、美股所有纳入本次取数的指数合为一套、同一池；
    每只指数一票，不按规模加权；PE/PB/PS 各自独立分母；
  - 日期轴：取本次成功加载指数中实际有有效计票（当日有效分位且已取得进入分区
    资格，分母>0）的交易日并集，按日升序去重；各指标当日分母>0才有行，为0不
    出行、不画0、不补自然日、不前填、不跨市场补票；不是分市场三套分布；
  - 全市场估值分布最新统计日：A股和港股在当日对PE/PB/PS都有至少一个有效计入
    样本的最近一个共同交易日；美股仅1只，不作为决定门槛，当日有真实有效计入
    样本才参与，无则标未参与，不前填/不复制/不补票；主KPI、主标题结论、默认
    主图只到该日；该日之后的日期作为尾部观察段保留，标未纳入全市场主统计；
  - 单指数只在“有该指标分位 + 满 100 个交易日 + 已进入估值分区”时计入；
  - PE/PB/PS 三套独立分母；
  - 五分区与功能三一致：[0,20] 低估，(20,35] 次低，(35,65] 中，
    (65,80] 次高，(80,100] 高估；端点归左档。
  - PE/PB/PS 倍数 0 视为无效（无定义、无法计算），按缺失处理、不排最低；
    负值保留并按更高估值处理；净利润为 0 是有效财务事实，财务原值 0/负不删改；
    每个实际交易日原样保留，不做 95% 尾部裁剪，也不做三指标最小末日截断；
  - 显示占比按最大余数法配平到 100.00%，只改显示值；原始只数/原始占比不改。
"""

from __future__ import annotations

import argparse
import os
import bisect
import csv
import datetime as dt
import hashlib
import html
import json
import pathlib
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict
from fractions import Fraction
from typing import Any

import config
import contracts
import data_source
import etf_data
import index_universe
import valuation_window as _vw
from stats import percentile

BASE = pathlib.Path(__file__).resolve().parent

from triggers import ALL as ALL_TRIGGERS, FEATURE1 as TRIGGERS
METRICS = (("PE", "pe"), ("PB", "pb"), ("PS", "ps"))
ZONES = ("低估", "次低", "中", "次高", "高估")
GAP_REASON_NO_PERCENTILE = "有有效值但无可用分位"
GAP_REASON_NOT_IN_ZONE = "未进入估值分区"
DEFAULT_OUT = BASE / "reports_distribution"
AREA_NAMES = {"cn": "A股", "hk": "港股", "us": "美股"}
MARKET_SCOPE = "global_merged_all_areas"
AXIS_SOURCE_VALID_VOTES = "valid_vote_union"
DATE_AXIS_POLICY_VALID_VOTES = "valid_vote_union_all_areas"
DATE_AXIS_POLICY = DATE_AXIS_POLICY_VALID_VOTES
TAIL_POLICY = "keep_all_actual_dates"
ZONE_COUNT_KEYS = tuple(f"{z}只数" for z in ZONES)

#: 主 fundamental 日频缓存的技术起点（历史遗留）。只作为「哪些指数需要走
#: raw 补数通道」的缓存分层判据；**不是业务起点**，不得用来截断历史。
MAIN_CACHE_FLOOR = dt.date(2000, 1, 1)
#: 上市日缺失时的技术查询下限：只用于向数据源询问「最早可得的数据」，
#: 实际返回的最早数据日才是业务起点；不得把该下限写进报告日期。
TECHNICAL_FETCH_FLOOR = dt.date(1900, 1, 1)

#: 报告方法说明的唯一文本源（HTML 与 Markdown 共用，审计按这些定义逐项核对）。
METHOD_NOTES = (
    "全市场合并：A股、港股、美股所有纳入本次取数的指数合为一套、同一池；"
    "每指数一票，不按规模加权；PE、PB、PS 分母各自独立。",
    "最新交易日：按各市场官方/权威交易日历，不晚于当前当地日期的最近一个交易日；"
    "盘中可为当天，不要求已收盘；周末节假日取此前交易日。最新交易日是日历事实，"
    "不代表T日数据齐全；具体指数/指标/字段实际采用值所属日为最新数据日期，不晚于"
    "该市场最新交易日，可为T/T-1/T-2，只在明细标注。历史指定日期时叫指定历史交易日。",
    "全市场估值分布最新统计日：A股和港股在当日对PE/PB/PS都有至少一个有效计入"
    "样本（当日有效分位且已取得进入分区资格，分母>0）的最近一个共同交易日；"
    "美股仅1只，不作为决定门槛，当日有真实有效计入样本才参与，无则标未参与，"
    "不前填/不复制/不补票。若三指标无同一可用日，按指标分别列示各自最新可用日，"
    "不硬凑统一日期。主统计历史每一天也要求该指标当日A股和港股均至少有一个有效"
    "计入样本；A/H缺一的历史日保留在完整轴/原始全量CSV并标部分市场，不进主统计/"
    "默认主图（不补值/不前填）。它是主KPI、主结论、默认主图所用统计日（具体日期见页头）。",
    "后台完整日期轴：取本次成功加载指数中实际有有效计票（当日有效分位且已取得"
    "进入分区资格，分母>0）的交易日并集，按日升序去重；各指标当日分母>0才有行，"
    "为0不出行、不画0、不补自然日、不前填、不跨市场补票。每个日期在完整CSV与"
    "history清单保存A股/港股/美股各贡献只数、总分母、参与市场集合、三市场是否"
    "都有样本/部分市场；真实低分母日保留，不按95%裁尾。PE/PB/PS各自保留真实末端，"
    "不强制最小末日对齐。",
    "主统计段与尾部观察段：主KPI、主结论、默认主图只到全市场估值分布最新统计日；"
    "该日之后的日期仍保留在完整日期轴、原始全量CSV（distribution_PE/PB/PS.csv）、"
    "history清单和审计中，标“仅A股部分更新/未纳入全市场主统计”等，作为尾部观察段"
    "另列，不删除。主统计CSV（distribution_*_main.csv）、number_manifest.main_metrics"
    "与页面KPI只用主统计段；原始全量CSV与history清单保留全部实际交易日；不得暗删尾日。",
    "暖机与分区：100个交易日是自定义暖机，按每只指数自身日频序列的交易日位置计数"
    "（缺失日也占位置）；满100个交易日后，历史分位曾≤20%且曾>80%才进入五区。",
    "PC估值排序：非负值在前、负值在后，同号内升序；负值保留并按更高估值处理；"
    "PE/PB/PS 倍数 0 视为无效（无定义、无法计算），按缺失处理、不排最低；"
    "并列取平均秩。",
    "零值与财务原值：PE/PB/PS 倍数 0 无定义（无法计算）；净利润为 0 是有效"
    "财务事实，财务原值 0/负值原样保留，不因 PE 分母为 0 而删除或改写。",
    "中位数：每日横截面中位按同一PC估值排序、偶数取中间偏低；中位历史分位是对"
    "“每日横截面中位序列”再做扩张分位，不是各指数分位的中位数。",
    "有效样本：暖机按每只指数日频序列第100行计（缺失行也占位），满100行后"
    "至少2个有效观测才出分位；有效观测可能很少，极端仅2个有效点也会给出分位，"
    "应结合有效样本数解读。",
    "历史起点：分位从各指数实际最早可用有效日频起算，自实际上市日起取数，"
    "不以2000-01-01作业务截断；上市日早于最早可用日时，最早可用日与缺口见"
    "“数据起点与历史缺口”，不以上市日冒充数据起点。",
    "计入：仅当该指数在该指标当日有有效分位且已进入五区时计入；PE、PB、PS"
    "各自统计，缺失不补值、不沿用停牌值、不跨市场补日。",
    "显示与截窗：显示占比用最大余数法配平到合计100.00%，只改显示值，不回写"
    "原始只数或原始占比；原始只数见CSV、工具提示和五区明细。时间按钮（全部/近"
    "20/15/10/5年）只在主统计段切时间窗，历史图默认主统计段。非默认显示开关"
    "“仅三市场共同日”“含尾部观察段（未纳入主统计）”只过滤显示，不改原始数据、"
    "不重算分位/分母/占比；尾部观察段另存/可展开，不静默隐去。",
)

_FRONT_PROBE_LABELS = {
    "upstream_empty": "上游无更早数据（实测）",
    "backfilled": "已从上游补回更早数据",
    "unconfirmed": "早期数据未核实",
    "requested_from_launch": "自上市日请求，最早返回此日",
    "not_needed": "无需前置补数",
    "technical_floor": "上市日缺失，按最早可得",
    "unknown": "未记录",
}


def _history_gap_text(g: dict[str, Any]) -> str:
    """一条“上市日 → 最早可用日”缺口说明（HTML/Markdown 共用）。"""
    return (
        f"{AREA_NAMES.get(str(g.get('area') or ''), str(g.get('area') or ''))} "
        f"{g.get('code', '')} {g.get('name', '')}：上市日 {g.get('launch_date', '')}，"
        f"最早可用 {g.get('first_date', '')}"
        f"（缺口 {g.get('gap_days', 0)} 天；前置探测："
        f"{_FRONT_PROBE_LABELS.get(str(g.get('front_probe') or 'unknown'), str(g.get('front_probe') or 'unknown'))}）"
    )


def _window_error(last: Any, target: dt.date, window: list[dt.date]) -> str:
    """窗口外日频的失败原因（最新交易日口径）。"""
    if last is None:
        return (f"数据未达最新交易日：末个交易日缺失，最新交易日 {target}，"
                f"仅允许取至 {window[-1] if window else target}")
    try:
        ld = dt.date.fromisoformat(str(last)[:10])
    except ValueError:
        ld = None
    if ld is not None and ld > target:
        return f"数据晚于最新交易日：末个交易日 {ld}，最新交易日 {target}"
    return (f"数据未达最新交易日：末个交易日 {last}，最新交易日 {target}，"
            f"仅允许取至 {window[-1] if window else target}（T/T-1/T-2窗口）")


def _index_label(x: dict[str, Any]) -> str:
    raw_area = str(x.get("area") or "").strip()
    area = AREA_NAMES.get(raw_area, raw_area)
    code = str(x.get("code") or "").strip()
    name = str(x.get("name") or "").strip()
    ref = f"{area}{code}" if code.startswith(".") else f"{area}.{code}"
    return f"{ref} {name}".strip()


def _index_parts(x: dict[str, Any]) -> tuple[str, str, str]:
    """结构化展示用的 (地区, 带点代码, 名称)，与 _index_label 保持同一文本。"""
    raw_area = str(x.get("area") or "").strip()
    area = AREA_NAMES.get(raw_area, raw_area)
    code = str(x.get("code") or "").strip()
    name = str(x.get("name") or "").strip()
    dot_code = code if code.startswith(".") else f".{code}"
    return area, dot_code, name


def _fallback_desc(x: dict[str, Any]) -> str:
    """一行回退摘要；缺失指标不再混入，而是放到对应指标的未计入卡。"""
    ref = _index_label(x)
    offset = x.get("offset")
    offset = offset if isinstance(offset, int) and not isinstance(offset, bool) else 0
    earlier = [str(m) for m in (x.get("metrics_earlier") or []) if str(m)]
    mdates = x.get("metric_dates") or {}
    if offset > 0:
        s = f"{ref}：{x.get('label') or f'T-{offset}'}（最新数据日期 {x.get('last_date', '')}）"
        if earlier:
            s += "；" + "、".join(f"{m} {mdates.get(m) or '—'}" for m in earlier)
        return s
    if earlier:
        return f"{ref}：" + "、".join(
            f"{m} {mdates.get(m) or '—'}" for m in earlier) + "（最新数据日期）"
    return ""


def _fallback_summary_lines(items: list[dict[str, Any]] | None) -> list[str]:
    return [line for line in (_fallback_desc(x) for x in (items or [])) if line]


def _gap_reason_text(x: dict[str, Any]) -> str:
    """未计入原因严格互斥：有有效值无分位 / 未进入估值分区。

    ``no_valid_value`` 是窗口内完全无有效值的其它状态，归入最贴近的
    “无可用分位”并保留简短原因文本。旧版复合长串不再原样展示。
    """
    category = str(x.get("reason_category") or "").strip()
    if category == "no_percentile":
        return GAP_REASON_NO_PERCENTILE
    if category == "not_in_zone":
        return GAP_REASON_NOT_IN_ZONE
    if category == "no_valid_value":
        return f"无可用分位（{_vw.EMPTY_REASON}）"
    reason = str(x.get("reason") or "").strip()
    if "无可用分位/未进入估值分区" in reason or (
            "无可用分位" in reason and "未进入估值分区" in reason):
        return (GAP_REASON_NO_PERCENTILE if x.get("latest_valid_date")
                else f"无可用分位（{_vw.EMPTY_REASON}）")
    if _vw.EMPTY_REASON in reason:
        return f"无可用分位（{_vw.EMPTY_REASON}）"
    if reason:
        return reason
    return (GAP_REASON_NOT_IN_ZONE if x.get("latest_valid_date")
            else f"无可用分位（{_vw.EMPTY_REASON}）")


def _gap_item_text(x: dict[str, Any]) -> str:
    """单行未计入明细：指数 + 指标 + 唯一原因 + 最近有效值日。"""
    metric = str(x.get("metric") or "").strip()
    reason = _gap_reason_text(x)
    latest = str(x.get("latest_valid_date") or "").strip()
    suffix = f"（最近有效值日 {latest}）" if latest else ""
    return f"{_index_label(x)} {metric}未计入：{reason}{suffix}"


def _metric_gaps_for(label: str, metric_gaps: list[dict[str, Any]] | None
                     ) -> list[dict[str, Any]]:
    return [x for x in (metric_gaps or [])
            if str(x.get("metric") or "").strip() == label]


def _gap_reason_html(reason: str) -> str:
    """原因作为语义色块；括号里的补充说明降一级字重，文本保持完整。"""
    tone = "zone" if reason.startswith(GAP_REASON_NOT_IN_ZONE) else "pct"
    main, sep, tail = reason.partition("（")
    if sep and tail.endswith("）"):
        inner = (f'<span class="gap-reason-main">{html.escape(main)}</span>'
                 f'<span class="gap-reason-detail">（{html.escape(tail)}</span>')
    else:
        inner = f'<span class="gap-reason-main">{html.escape(reason)}</span>'
    return f'<span class="gap-reason gap-reason--{tone}">{inner}</span>'


def _gap_item_html(x: dict[str, Any]) -> str:
    """单条未计入指数卡：指数代码/名称强调、原因色块、日期弱化。"""
    area, dot_code, name = _index_parts(x)
    metric = str(x.get("metric") or "").strip()
    reason = _gap_reason_text(x)
    latest = str(x.get("latest_valid_date") or "").strip()
    name_html = (f' <span class="gap-name">{html.escape(name)}</span>' if name else "")
    date_html = (
        f' <span class="gap-date">最近有效值日 '
        f'<time datetime="{html.escape(latest)}">{html.escape(latest)}</time></span>'
        if latest else "")
    return (
        '<li class="gap-item">'
        '<div class="gap-item-head">'
        '<span class="gap-index">'
        f'<span class="gap-area">{html.escape(area)}</span>'
        f'<span class="gap-code">{html.escape(dot_code)}</span>{name_html}'
        '</span> '
        f'<span class="gap-state"><span class="gap-metric">{html.escape(metric)}</span> 未计入</span>'
        '</div> '
        '<div class="gap-item-meta">'
        f'{_gap_reason_html(reason)}{date_html}'
        '</div>'
        '</li>'
    )


def _gap_fold_html(label: str, gaps: list[dict[str, Any]], *, inline: bool = False) -> str:
    items = "".join(_gap_item_html(x) for x in gaps)
    body = (f'<ul class="gap-list">{items}</ul>' if items
            else '<p class="gap-empty">该指标没有未计入指数。</p>')
    count = len(gaps)
    esc_label = html.escape(label)
    cls = "gap-fold kpi-fold" if inline else "gap-fold"
    return (
        f'<details class="{cls}" data-metric="{esc_label}" '
        f'id="gaps-{label.lower()}">'
        f'<summary aria-label="{esc_label} 未计入明细">'
        '<svg class="gap-chevron" viewBox="0 0 16 16" aria-hidden="true" focusable="false">'
        '<path d="M6 3.5 10.5 8 6 12.5"/></svg></summary>'
        f'<div class="gap-body"><div class="gap-popover" role="region" '
        f'aria-label="{esc_label}-TTM 未计入指数明细">'
        f'<div class="gap-popover-head"><b>{esc_label}-TTM 未计入指数</b>'
        f'<span class="gap-count">{count} 条</span></div>{body}</div></div></details>'
    )


def _focus_of(argv: list[str]) -> str:
    if not argv:
        return "all"
    first = argv[0]
    if "低估高估" in first or "高估低估" in first:
        return "both"
    if "低估" in first:
        return "low"
    if "高估" in first:
        return "high"
    return "all"


def _fetch_start(info: index_universe.IndexInfo) -> dt.date:
    """取数起点：指数实际上市日；上市日缺失时只用技术下限向数据源问最早可得。

    2000-01-01 只是主缓存技术分段（``MAIN_CACHE_FLOOR``），不再作为业务截断。
    """
    launch = _launch_date(info)
    return launch if launch is not None else TECHNICAL_FETCH_FLOOR


AREA_TARGETS: dict[str, dt.date] = {}
DIRECT_TARGET_UNCONFIRMED: set[str] = set()


def _unconfirmed_areas() -> list[str]:
    raw = os.environ.get("IIA_TARGETS_UNCONFIRMED") or ""
    vals = {x.strip() for x in raw.split(",")
            if x.strip() in ("cn", "hk", "us")}
    vals |= set(DIRECT_TARGET_UNCONFIRMED)
    return sorted(vals)


def _cached_end(info: index_universe.IndexInfo) -> dt.date | None:
    """数据请求终点：按对应市场交易日历解析最新交易日（指定历史日期时为指定历史交易日）。"""
    requested = None
    raw = os.environ.get(f"IIA_DATA_END_{info.area.upper()}") or os.environ.get("IIA_DATA_END") or ""
    if raw:
        try:
            requested = dt.date.fromisoformat(raw[:10])
        except ValueError:
            pass
    if requested is not None:
        return etf_data.resolve_target_date(info.area, requested)
    if info.area in AREA_TARGETS:
        return AREA_TARGETS[info.area]
    return etf_data.resolve_target_date(info.area, requested)

def _expanding_pcts(values: list[float]) -> list[float | None]:
    """单指数分位；排序键集中在 stats.percentile.valuation_key。"""
    s = [float(v) for v in values]
    for k, v in enumerate(s):
        if v != v:
            raise ValueError(f"序列第 {k} 个值是 NaN")
    return percentile.expanding_percentiles(s)


def _pcts(daily: list, key: str | None = None
          ) -> tuple[dict[str, list[float | None]], dict[str, list[bool]]]:
    from stats import market_data
    return market_data.cached(daily, key)


def _metric_values(daily: list) -> dict[str, list[float | None]]:
    return {label: [getattr(p, key, None) for p in daily] for label, key in METRICS}


def _launch_date(info: index_universe.IndexInfo) -> dt.date | None:
    raw = str(getattr(info, "launch_date", "") or "")[:10]
    try:
        return dt.date.fromisoformat(raw)
    except ValueError:
        return None


def _history_info(launch: dt.date | None, dates: list[dt.date],
                  front_probe: str) -> dict[str, Any]:
    """逐指数最早可用数据日与前置补数探测状态（供报告“数据起点与历史缺口”）。"""
    return {
        "launch_date": launch.isoformat() if launch else None,
        "first_date": dates[0].isoformat() if dates else None,
        "front_probe": front_probe,
    }


def _front_probe(raw_ds: data_source.DataSource, info: index_universe.IndexInfo,
                 launch: dt.date, first: dt.date) -> tuple[list[dict[str, Any]], str]:
    """向数据源实测 [上市日, 最早缓存日的前一日] 是否有更早的日频数据。

    只读探测（``use_cache=False``）；有数据则返回给调用方合并进 raw 缓存；
    上游明确无数据记 ``upstream_empty``（报告如实标最早可用日与缺口）；
    网络/降级异常记 ``unconfirmed``，不冒充已补到更早历史。
    """
    if first <= launch:
        return [], "not_needed"
    try:
        r = raw_ds.fetch_fundamental(info.code, launch,
                                     first - dt.timedelta(days=1),
                                     area=info.area, need_data=True)
    except Exception:  # noqa: BLE001
        return [], "unconfirmed"
    if getattr(r, "degraded", False):
        return [], "unconfirmed"
    if r.ok and getattr(r, "data", None):
        return list(r.data), "backfilled"
    return [], "upstream_empty"


def _history_start_facts(datasets: list[tuple]) -> dict[str, Any]:
    """汇总「上市日早于最早可用日频」的缺口；不把上市日冒充数据起点。"""
    gaps: list[dict[str, Any]] = []
    for item in datasets:
        info, dates = item[0], item[1]
        hist = item[5] if len(item) > 5 and isinstance(item[5], dict) else {}
        if not dates:
            continue
        first = dates[0].isoformat()
        launch_d = _launch_date(info)
        launch = launch_d.isoformat() if launch_d else (
            str(hist.get("launch_date") or "")[:10] or None)
        if not launch or first <= launch:
            continue
        gaps.append({
            "area": info.area, "code": info.code, "name": info.name,
            "launch_date": launch, "first_date": first,
            "gap_days": (dt.date.fromisoformat(first) - dt.date.fromisoformat(launch)).days,
            "front_probe": hist.get("front_probe") or "unknown",
        })
    gaps.sort(key=lambda x: (-int(x["gap_days"]), x["area"], x["code"]))
    return {
        "policy": ("逐指数分位从各自实际最早可用有效日频起算；自实际上市日起取数，"
                   "2000-01-01 仅为主缓存技术分段、不是业务截断；以下为上市日早于"
                   "最早可用日频的指数，最早可用日不等于上市日；表内首日不是任何"
                   "指数的数据起点。"),
        "gap_count": len(gaps),
        "gaps": gaps,
    }


def load_one(info: index_universe.IndexInfo,
             ds: data_source.DataSource,
             raw_ds: data_source.DataSource | None = None) -> tuple[list[dt.date],
                                                                   dict[str, list[float | None]],
                                                                   dict[str, list[bool]],
                                                                   dict[str, list[float | None]],
                                                                   dict[str, Any]]:
    launch = _launch_date(info)
    from stats import distribution_cache
    _sig = distribution_cache.signature(
        info.area, info.code, launch.isoformat() if launch else None,
        [label for label, _ in METRICS], str(_cached_end(info) or ""))
    _hit = distribution_cache.load(info.area, info.code, _sig)
    if _hit is not None and len(_hit) == 5:
        _end_hit = _cached_end(info) or dt.date.today()
        _dates_hit = _hit[0] if _hit else []
        _window_hit = _vw.trading_window(info.area, _end_hit, code=info.code)
        if _dates_hit and _vw.window_offset(_dates_hit[-1], _window_hit) is not None:
            return _hit
        # 旧主基准/旧缓存超出 T/T-1/T-2 窗口：不得当本次成功结果，忽略缓存重新取数。

    def _ret(value):
        distribution_cache.save(info.area, info.code, _sig, value)
        return value

    # 功能一要求从实际最早可用数据日算起；主缓存技术起点（MAIN_CACHE_FLOOR）之前
    # 上市的指数必须绕过主缓存补真实早期数据：raw 缓存补前置缺口与尾部，不改功能三/二缓存。
    if raw_ds is not None and launch is not None and launch < MAIN_CACHE_FLOOR:
        try:
            cached = data_source._read_cache("raw_fundamental", info.area,
                                             info.code, ttl=float("inf"))
            rows = (cached or {}).get("data") or []
            raw_end = _cached_end(info) or dt.date.today()
            raw_window = _vw.trading_window(info.area, raw_end, code=info.code)
            # v471: an explicit historical target (e.g. fallback to the last
            # fully-updated trading day) must use an as-of slice even when the
            # raw cache has already advanced to a later latest trading day.
            rows = [r for r in rows if isinstance(r, dict)
                    and (not r.get("date") or str(r.get("date"))[:10] <= raw_end.isoformat())]
            front_probe = "not_needed"
            cache_dirty = False
            if rows:
                # 前置缺口补数：raw 缓存若从技术分段（如 2000）开始，仍向数据源
                # 实测上市日至缓存首日前一日；有更早数据就合并，没有就如实记缺口。
                _firsts = [str(r.get("date", ""))[:10] for r in rows if r.get("date")]
                first = min(_firsts) if _firsts else ""
                if first and dt.date.fromisoformat(first) > launch:
                    _p_rows, front_probe = _front_probe(
                        raw_ds, info, launch, dt.date.fromisoformat(first))
                    if _p_rows:
                        rows = data_source._merge_daily_rows(rows, _p_rows)
                        cache_dirty = True
                last = max((str(r.get("date", ""))[:10] for r in rows
                            if r.get("date")), default="")
                if last and last < raw_end.isoformat():
                    r2 = raw_ds.fetch_fundamental(
                        info.code, dt.date.fromisoformat(last) + dt.timedelta(days=1),
                        raw_end, area=info.area, need_data=True)
                    if getattr(r2, "degraded", False):
                        raise RuntimeError(
                            f"降级缓存（早期补数）：{getattr(r2, 'reason', '') or '数据未更新'}")
                    if r2.ok and r2.data:
                        rows = data_source._merge_daily_rows(rows, r2.data)
                        rows = [r for r in rows if isinstance(r, dict)
                                and (not r.get("date") or str(r.get("date"))[:10] <= raw_end.isoformat())]
                        cache_dirty = True
                if cache_dirty:
                    data_source._write_cache(
                        "raw_fundamental", info.area, info.code,
                        {"saved": dt.datetime.now().isoformat(), "data": rows})
                daily = contracts.normalize_daily(rows, code=info.code)
                dates = [p.date for p in daily]
                if not dates or _vw.window_offset(dates[-1], raw_window) is None:
                    raise RuntimeError(_window_error(dates[-1] if dates else None,
                                                     raw_end, raw_window))
                pcts, masks = _pcts(daily, f"{info.area}_{info.code}")
                return _ret((dates, pcts, masks, _metric_values(daily),
                             _history_info(launch, dates, front_probe)))
            r = raw_ds.fetch_fundamental(info.code, launch, raw_end,
                                         area=info.area, need_data=True)
            if getattr(r, "degraded", False):
                raise RuntimeError(
                    f"降级缓存（早期补数）：{getattr(r, 'reason', '') or '数据未更新'}")
            if r.ok and r.daily:
                dates = [p.date for p in r.daily]
                if not dates or _vw.window_offset(dates[-1], raw_window) is None:
                    raise RuntimeError(_window_error(dates[-1] if dates else None,
                                                     raw_end, raw_window))
                data_source._write_cache("raw_fundamental", info.area, info.code,
                                         {"saved": dt.datetime.now().isoformat(),
                                          "data": r.data})
                pcts, masks = _pcts(r.daily, f"{info.area}_{info.code}")
                return _ret((dates, pcts, masks, _metric_values(r.daily),
                             _history_info(launch, dates, "requested_from_launch")))
        except RuntimeError:
            raise
        except Exception:  # noqa: BLE001
            pass
    end = _cached_end(info) or dt.date.today()
    r = ds.fetch_fundamental(info.code, _fetch_start(info), end, area=info.area)
    if not r.ok or not r.daily:
        raise RuntimeError(r.reason or "无日频数据")
    # H-04：degraded/落后于目标日的旧日频不得计入 loaded 成功。
    if getattr(r, "degraded", False):
        raise RuntimeError(
            f"降级缓存：{getattr(r, 'reason', '') or '数据源返回降级缓存'}")
    dates = [p.date for p in r.daily]
    window = _vw.trading_window(info.area, end, code=info.code)
    if not dates or _vw.window_offset(dates[-1], window) is None:
        raise RuntimeError(_window_error(dates[-1] if dates else None, end, window))
    pcts, masks = _pcts(r.daily, f"{info.area}_{info.code}")
    return _ret((dates, pcts, masks, _metric_values(r.daily),
                 _history_info(launch, dates,
                               "requested_from_launch" if launch else "technical_floor")))


def add_counts(counts: dict[str, dict[dt.date, list[int]]],
               dates: list[dt.date],
               pcts: dict[str, list[float | None]],
               masks: dict[str, list[bool]],
               *, by_area: dict[str, dict[dt.date, dict[str, list[int]]]] | None = None,
               area: str | None = None) -> None:
    """按真实当日分位计入五区；不沿用停牌值、不补值。

    ``by_area``/``area`` 同时累计该市场的贡献只数（与总计数同一次计入，
    杜绝事后分摊）；每个 zone 的 A/港/美贡献之和等于该 zone 总只数。
    """
    for label, _ in METRICS:
        seq, gate = pcts[label], masks[label]
        bucket = counts.setdefault(label, defaultdict(lambda: [0, 0, 0, 0, 0]))
        area_bucket = None
        if by_area is not None and area:
            area_bucket = by_area.setdefault(
                label, defaultdict(lambda: defaultdict(lambda: [0, 0, 0, 0, 0])))
        for d, p, ok in zip(dates, seq, gate):
            if p is None or not ok:
                continue
            x = float(p) * 100.0
            zone = 1 if x <= 20 else 2 if x <= 35 else 3 if x <= 65 else 4 if x <= 80 else 5
            bucket[d][zone - 1] += 1
            if area_bucket is not None:
                area_bucket[d][area][zone - 1] += 1


def compute_stats_days(counts_by_area: dict[str, dict[dt.date, dict[str, list[int]]]]
                       ) -> dict[str, Any]:
    """由逐日逐市场贡献复算全市场主统计日。

    A股和港股必须在该日对 PE/PB/PS 都有至少一个有效计入样本（分母>0）；
    美股仅 1 只，不作为决定门槛。三指标若没有同一可用日，按指标各自取
    A/H股共同最新可用日，不硬凑统一日期；某指标连 A/H 共同日都没有则记 None。
    """
    area_names = ("cn", "hk", "us")
    common_dates: dict[str, list[dt.date]] = {}
    for label, _ in METRICS:
        dates = []
        for d, areas in sorted((counts_by_area.get(label) or {}).items()):
            cn_ok = sum((areas.get("cn") or [0])) > 0
            hk_ok = sum((areas.get("hk") or [0])) > 0
            if cn_ok and hk_ok:
                dates.append(d)
        common_dates[label] = dates
    common_sets = [set(common_dates[label]) for label, _ in METRICS]
    inter = set.intersection(*common_sets) if common_sets else set()
    unified = max(inter).isoformat() if inter else None
    if unified:
        by_metric = {label: unified for label, _ in METRICS}
        status = "unified"
    else:
        by_metric = {label: (max(common_dates[label]).isoformat()
                             if common_dates[label] else None)
                     for label, _ in METRICS}
        nonempty = [v for v in by_metric.values() if v]
        status = "per_metric" if len(nonempty) == len(METRICS) else (
            "partial" if nonempty else "none")
    return {"latest_stats_day": unified, "stats_day_by_metric": by_metric,
            "stats_day_status": status,
            "common_dates_by_metric": {k: [d.isoformat() for d in v]
                                       for k, v in common_dates.items()},
            "area_names": list(area_names)}


def full_date_axis(counts: dict[str, dict[dt.date, list[int]]]) -> list[dt.date]:
    """后台完整日期轴：有任一指标有效计票（分母>0）的交易日并集，升序去重。

    不使用 000001 或 A 股优先回退，不补自然日；各指标自己的行仅在其
    分母>0 时输出（见 ``build_rows``）。
    """
    dates: set[dt.date] = set()
    for label, _ in METRICS:
        for d, arr in (counts.get(label) or {}).items():
            if sum(arr) > 0:
                dates.add(d)
    return sorted(dates)


def attach_market_metadata(rows_by_metric: dict[str, list[dict[str, Any]]],
                           counts_by_area: dict[str, dict[dt.date, dict[str, list[int]]]],
                           stats: dict[str, Any]) -> None:
    """给每行附 A/港/美贡献、参与市场、三市场齐全/部分市场、主统计/尾部归类。

    主统计序列每一天都要求该指标当日 A股>0 且 港股>0（美股仅参与标记）；
    A/H 缺一的部分市场历史日保留在完整轴/原始全量CSV，但不进主统计/默认主图；
    最新统计日之后的观测归尾部观察段；无主统计日的指标全部不伪造主统计。
    """
    areas_order = ("cn", "hk", "us")
    by_metric = stats.get("stats_day_by_metric") or {}
    for label, _ in METRICS:
        main_day = by_metric.get(label)
        for row in rows_by_metric.get(label) or []:
            d = dt.date.fromisoformat(row["日期"])
            per = ((counts_by_area.get(label) or {}).get(d) or {})
            area_counts = {a: int(sum(per.get(a) or [])) for a in areas_order}
            row["_area_counts"] = area_counts
            row["_areas"] = [a for a in areas_order if area_counts[a] > 0]
            row["_all_three_markets"] = all(area_counts[a] > 0 for a in areas_order)
            row["_partial_markets"] = not row["_all_three_markets"]
            a_h_two = area_counts["cn"] > 0 and area_counts["hk"] > 0
            in_main = bool(main_day and row["日期"] <= main_day and a_h_two)
            row["_in_main_stats"] = in_main
            row["_main_stats_day"] = main_day or ""
            row["_a_h_two_markets"] = a_h_two
            if in_main:
                relation = "main"
            elif not main_day:
                relation = "no_main_stats_day"
            elif row["日期"] > main_day:
                relation = "after_stats_day"
            else:
                relation = "before_stats_day_missing_a_or_hk"
            row["_main_relation"] = relation
            row["_tail_stats"] = relation in ("after_stats_day", "no_main_stats_day")


def is_main_stats_row(row: dict[str, Any], main_day: str | None) -> bool:
    """兼容旧最小夹具：生产行用已算好的 _in_main_stats；无元数据时按日期回退。"""
    if "_in_main_stats" in row:
        return bool(row.get("_in_main_stats"))
    return bool(main_day and row.get("日期", "") <= main_day)


def market_label(area: str) -> str:
    return AREA_NAMES.get(str(area), str(area))


def tail_note_for(row: dict[str, Any]) -> str:
    """尾部观察段标签：明确市场范围与“未纳入全市场主统计”。"""
    areas = [market_label(a) for a in (row.get("_areas") or [])]
    if areas == ["A股"]:
        return "仅A股部分更新；未纳入全市场主统计"
    if areas and len(areas) < 3:
        return "、".join(areas) + "参与；未纳入全市场主统计"
    return "未纳入全市场主统计"


def main_relation_label(row: dict[str, Any]) -> str:
    """主统计归类（CSV/报告共用）：区分主统计、尾部、历史A/H缺一与无统计日。"""
    rel = str(row.get("_main_relation") or "")
    return {
        "main": "主统计",
        "after_stats_day": "尾部观察段",
        "before_stats_day_missing_a_or_hk": "非主统计（A/H缺一，部分市场）",
        "no_main_stats_day": "非主统计（无统计日）",
    }.get(rel, "主统计" if row.get("_in_main_stats") else "非主统计")


def add_medians(medians: dict[str, dict[dt.date, list[float]]],
                 dates: list[dt.date],
                 values: dict[str, list[float | None]],
                 pcts: dict[str, list[float | None]],
                 masks: dict[str, list[bool]]) -> None:
    """收集中位数样本：与五分区完全相同的计入集合。"""
    for label, _ in METRICS:
        seq, gate, vals = pcts[label], masks[label], values[label]
        bucket = medians.setdefault(label, defaultdict(list))
        for d, p, ok, v in zip(dates, seq, gate, vals):
            if p is None or not ok or v is None:
                continue
            bucket[d].append(float(v))


def median_value(vals: list[float]) -> float | None:
    """非负段在前、负值段在后，同号内升序；偶数取中间偏低；零值按缺失。"""
    return percentile.valuation_median(vals)


def build_rows(counts: dict[dt.date, list[int]],
               medians: dict[dt.date, list[float]] | None = None,
               allowed_dates: set[dt.date] | None = None) -> list[dict[str, Any]]:
    rows = []
    for d in sorted(counts):
        if allowed_dates is not None and d not in allowed_dates:
            continue
        arr = counts[d]
        denom = sum(arr)
        if denom <= 0:
            continue
        rows.append({
            "日期": d.isoformat(),
            "低估只数": int(arr[0]),
            "次低只数": int(arr[1]),
            "中只数": int(arr[2]),
            "次高只数": int(arr[3]),
            "高估只数": int(arr[4]),
            "低估": arr[0] / denom,
            "次低": arr[1] / denom,
            "中": arr[2] / denom,
            "次高": arr[3] / denom,
            "高估": arr[4] / denom,
            "计入指数数": denom,
            "中位数": median_value((medians or {}).get(d, [])),
        })
    if medians is not None:
        seq = [r.get("中位数") for r in rows]
        pcts = percentile.expanding_percentiles_missing(seq)
        for r, p in zip(rows, pcts):
            r["中位分位"] = p
    return rows


def trim_incomplete_tail(rows: list[dict[str, Any]]
                         ) -> tuple[list[dict[str, Any]], list[str]]:
    """已停用：不按分母阈值删除任何实际交易日。

    仅为旧调用保留兼容名称；已删除 ``lookback``/``threshold`` 参数，不再存在
    95% 尾部启发式。原样返回行与空删除清单。
    """
    return list(rows), []


def raw_zone_counts(row: dict[str, Any]) -> list[int]:
    """取该行五区原始只数；优先读取落盘只数，仅旧测试夹具才从占比还原。

    真实 ``build_rows`` 行总带五区只数。还原路径要求分母为正整数、各区由
    ``k_i/N`` 四舍五入回整数后恰好加回分母；任何不一致都报错，不静默凑数。
    """
    keys_ok = all(k in row for k in ZONE_COUNT_KEYS)
    if keys_ok:
        vals = [row.get(k) for k in ZONE_COUNT_KEYS]
        if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in vals):
            raise ValueError(f"{row.get('日期')} 五区原始只数必须是非负整数：{vals!r}")
        denom = row.get("计入指数数")
        if isinstance(denom, bool) or not isinstance(denom, int) or denom <= 0:
            raise ValueError(f"{row.get('日期')} 计入指数数必须为正整数：{denom!r}")
        if sum(vals) != denom:
            raise ValueError(
                f"{row.get('日期')} 五区只数之和 {sum(vals)} != 计入指数数 {denom}")
        return list(vals)
    denom = row.get("计入指数数")
    if isinstance(denom, bool) or not isinstance(denom, int) or denom <= 0:
        raise ValueError(f"{row.get('日期')} 缺少可复算的计入指数数：{denom!r}")
    vals = [row.get(z) for z in ZONES]
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in vals):
        raise ValueError(f"{row.get('日期')} 缺少五区占比，无法还原原始只数")
    counts = [int(round(float(v) * denom)) for v in vals]
    if any(c < 0 for c in counts) or sum(counts) != denom:
        raise ValueError(f"{row.get('日期')} 五区占比无法还原为整数只数")
    return counts


def display_zone_pcts(row: dict[str, Any]) -> list[str]:
    """该行五区显示占比的唯一入口：同一最大余数配平，供 CSV/HTML/MD 共用。"""
    return _pct_row(raw_zone_counts(row))


def _report_path(out_dir: pathlib.Path, date: str | None = None) -> pathlib.Path:
    d = date or dt.date.today().isoformat()
    return out_dir / f"估值分布_{d}.html"


def _pct_row(values: list[float]) -> list[str]:
    """五分区显示占比：最大余数法，严格加总 100.00%，不产生负值。

    ``values`` 可以是各区只数 ``k_i``，也可以是原始占比 ``k_i / N``；统一按
    总量还原为 ``k_i / N``，以精确有理数计算 ``k_i / N × 10000`` 的整数基点。
    每区先向下取整，剩余基点按小数余数从大到小逐区补 1；余数并列时固定按
    ``低估→次低→中→次高→高估``（即 ``ZONES`` 顺序）分配。这里只决定显示值，
    不改写 ``build_rows`` 的原始只数/原始占比。
    """
    weights = [Fraction(str(v)) for v in values]
    if len(weights) != len(ZONES):
        raise ValueError(f"五分区占比需要 {len(ZONES)} 个值，收到 {len(values)} 个")
    if any(v < 0 for v in weights):
        raise ValueError("五分区只数/占比不得为负")
    total = sum(weights)
    if total <= 0:
        raise ValueError("五分区只数/占比合计必须大于零")

    exact_bps = [w * 10000 / total for w in weights]
    # 非负有理数可取 int() 作为向下取整；小数余数仅在并列比较时做容差归一，
    # 避免调用方传入浮点占比时把严格相等的余数误判成有先后。
    bps = [int(x) for x in exact_bps]
    remainders = [x - f for x, f in zip(exact_bps, bps)]
    left = 10000 - sum(bps)
    order = sorted(
        range(len(bps)),
        key=lambda i: (-round(float(remainders[i]), 9), i),
    )
    for i in order[:left]:
        bps[i] += 1
    return [f"{x / 100:.2f}%" for x in bps]


def _fmt_row(r: dict[str, Any]) -> dict[str, Any]:
    counts = raw_zone_counts(r)
    out: dict[str, Any] = {
        "日期": r["日期"],
        **{key: count for key, count in zip(ZONE_COUNT_KEYS, counts)},
        "计入指数数": int(r["计入指数数"]),
    }
    area_counts = r.get("_area_counts")
    if isinstance(area_counts, dict):
        for area in ("cn", "hk", "us"):
            out[f"{market_label(area)}只数"] = int(area_counts.get(area, 0))
        out["参与市场"] = "、".join(
            market_label(a) for a in (r.get("_areas") or [])) or "—"
        out["三市场齐全"] = "是" if r.get("_all_three_markets") else "否"
        out["部分市场"] = "是" if r.get("_partial_markets") else "否"
        out["纳入主统计"] = "是" if r.get("_in_main_stats") else "否"
        out["A_H共同日"] = "是" if r.get("_a_h_two_markets") else "否"
        out["主统计归类"] = main_relation_label(r)
    else:
        for area in ("cn", "hk", "us"):
            out[f"{market_label(area)}只数"] = ""
        out["参与市场"] = ""
        out["三市场齐全"] = ""
        out["部分市场"] = ""
        out["纳入主统计"] = ""
        out["A_H共同日"] = ""
        out["主统计归类"] = ""
    for z, pct in zip(ZONES, display_zone_pcts(r)):
        out[f"{z}占比"] = pct
    out["中位数"] = "" if r.get("中位数") is None else f"{r['中位数']:.4f}"
    return out


def write_csv(path: pathlib.Path, rows: list[dict[str, Any]]) -> None:
    cols = (["日期"] + list(ZONE_COUNT_KEYS) + ["计入指数数"]
            + ["A股只数", "港股只数", "美股只数", "参与市场",
               "三市场齐全", "部分市场", "纳入主统计", "A_H共同日", "主统计归类"]
            + [f"{z}占比" for z in ZONES] + ["中位数"])
    # 上次失败/回滚可能留下只读的新产物；重生成时先解除只读，避免 PermissionError。
    try:
        if path.exists():
            path.chmod(0o666)
    except OSError:
        pass
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols, restval="")
        w.writeheader()
        w.writerows(_fmt_row(r) for r in rows)


def _series_data(rows: list[dict[str, Any]]) -> dict[str, Any]:
    counts = [raw_zone_counts(r) for r in rows]
    displays = [display_zone_pcts(r) for r in rows]
    return {
        "dates": [r["日期"] for r in rows],
        "denom": [r["计入指数数"] for r in rows],
        "bands": [
            [float(displays[i][j].rstrip("%")) for i in range(len(rows))]
            for j in range(len(ZONES))
        ],
        "counts": counts,
        "median": [None if r.get("中位数") is None else round(r["中位数"], 6) for r in rows],
        "median_pct": [None if r.get("中位分位") is None else round(r["中位分位"], 8) for r in rows],
        "all_three": [bool(r.get("_all_three_markets")) for r in rows],
        "area_counts": [dict(r.get("_area_counts") or {}) for r in rows],
    }


def _chart_data(rows: list[dict[str, Any]],
                main_day: str | None = None) -> dict[str, Any]:
    """默认主图只含该指标 A/H 双市场均有有效计入样本的主统计日；尾部单独存于 ``tail``。

    未传 ``main_day``（旧调用/最小夹具）时全部行视为主统计段。
    """
    if main_day is None:
        main_rows = list(rows)
        tail_rows: list[dict[str, Any]] = []
    else:
        main_rows = [r for r in rows if is_main_stats_row(r, main_day)]
        # 尾部只含最新统计日之后的观测；统计日之前的A/H单边历史日仍留在完整轴/原始CSV，
        # 但不进主图也不冒充尾部/主统计。
        tail_rows = [r for r in rows if (not main_day) or r["日期"] > main_day]
    out = _series_data(main_rows)
    out["main_end"] = main_rows[-1]["日期"] if main_rows else ""
    out["tail"] = _series_data(tail_rows)
    return out


def _metric_snapshot(row: dict[str, Any] | None) -> dict[str, Any]:
    """单个指标主统计快照（无行时全空，不伪造 0%）。"""
    if not row:
        return {"date": None, "counts": [], "denom": 0, "zones": [],
                "median": None, "median_pct": None,
                "area_counts": {}, "areas": [], "all_three_markets": False,
                "partial_markets": False}
    return {
        "date": row["日期"],
        "counts": list(raw_zone_counts(row)),
        "denom": row["计入指数数"],
        "zones": [round(row[z], 6) for z in ZONES],
        "median": row.get("中位数"),
        "median_pct": row.get("中位分位"),
        "area_counts": dict(row.get("_area_counts") or {}),
        "areas": list(row.get("_areas") or []),
        "all_three_markets": bool(row.get("_all_three_markets")),
        "partial_markets": bool(row.get("_partial_markets")),
    }


_CSS = r'''
:root{
  --bg:#f5f2e9; --paper:#fffdf7; --ink:#1c2a21; --muted:#718076;
  --line:#e4dece; --soft:#f1ede1; --accent:#2f5d8a; --deep:#16271c;
  --z1:#2E7D4F; --z2:#A7CDB0; --z3:#E6C46C; --z4:#E8A79E; --z5:#C6534C;
}
*{box-sizing:border-box}
body{margin:0;background:
  radial-gradient(1200px 650px at 12% -12%,#eaf2df 0%,transparent 58%),
  radial-gradient(900px 550px at 100% 0%,#f6e8d8 0%,transparent 52%),var(--bg);
  color:var(--ink);font:15px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans CJK SC","PingFang SC","Microsoft YaHei",sans-serif;
  -webkit-font-smoothing:antialiased}
.wrap{max-width:1440px;margin:0 auto;padding:42px 30px 86px}
.hero{display:flex;justify-content:space-between;gap:36px;align-items:flex-end;margin:0 0 30px}
.hero-main{position:relative;max-width:1000px}
.hero h1{font-family:Georgia,"Songti SC","Noto Serif CJK SC",serif;font-size:54px;line-height:1.08;
  letter-spacing:-1.8px;margin:6px 0 14px;font-weight:600;color:#17291e}
.hero-date{display:inline-block;vertical-align:middle;margin-left:14px;font-family:-apple-system,
  "Segoe UI","Microsoft YaHei",sans-serif;font-size:13px;font-weight:700;letter-spacing:.04em;
  color:#fffdf7;background:#20352a;border-radius:999px;padding:5px 13px;letter-spacing:.02em}
.hero p{color:var(--muted);font-size:14px;margin:0;max-width:850px}
.eyebrow{font-size:10.5px;letter-spacing:.22em;text-transform:uppercase;color:var(--accent);font-weight:800}
.meta{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:26px 0 38px}
.meta .card{background:rgba(255,253,247,.80);border:1px solid var(--line);border-radius:14px;
  padding:15px 17px;box-shadow:0 1px 0 rgba(0,0,0,.025)}
.meta b{display:block;font-size:10.5px;letter-spacing:.1em;color:var(--muted);margin-bottom:5px;font-weight:700}
.meta span{font-size:22px;font-variant-numeric:tabular-nums;letter-spacing:-.3px}
section.panel{margin:0 0 54px}
.panel-head{display:flex;justify-content:flex-start;align-items:flex-end;gap:24px;
  border-top:1px solid var(--line);padding-top:30px;margin-top:8px}
.panel-title{display:flex;align-items:center;gap:10px}
.panel-head h2{font-family:Georgia,"Songti SC",serif;font-size:30px;margin:0;font-weight:600;letter-spacing:-.5px}
.panel-head .desc{color:var(--muted);font-size:12.5px;margin-top:5px;max-width:900px}
.pill{font-size:11.5px;color:#47513f;background:#eef1e5;border:1px solid #dce3d1;
  border-radius:999px;padding:5px 12px;white-space:nowrap}
.kpis{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:0;background:var(--paper);
  border:1px solid var(--line);border-radius:14px;margin:18px 0 14px;overflow:hidden}
.kpi{padding:12px 15px;border-right:1px solid var(--line);min-width:0}
.kpi:last-child{border-right:0}
.kpi b{display:block;font-size:10.5px;color:var(--muted);font-weight:650;letter-spacing:.03em;
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.kpi span{font-size:19px;font-variant-numeric:tabular-nums;letter-spacing:-.2px}
.kpi .sw{display:inline-block;width:8px;height:8px;border-radius:3px;margin-right:5px;vertical-align:1px}
.chart-card{background:linear-gradient(180deg,#fffdf8 0%,#fcf9f0 100%);border:1px solid var(--line);
  border-radius:20px;padding:20px 22px 16px;box-shadow:0 4px 14px rgba(59,48,22,.045);margin:14px 0 0}
.chart-top{display:flex;justify-content:space-between;align-items:flex-start;gap:18px;margin:0 0 12px}
.chart-title{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}
.metric-tag{font-size:10.5px;font-weight:800;letter-spacing:.12em;color:#fff;background:#20352a;
  border-radius:6px;padding:2px 7px;align-self:center}
.chart-top h3{font-size:15px;margin:0;font-weight:700;letter-spacing:.01em}
.chart-top .sub{font-size:12px;color:var(--muted);margin-top:3px}
.range{display:flex;gap:5px;background:#f4f0e6;border:1px solid var(--line);border-radius:999px;padding:3px}
.range button{border:0;background:transparent;color:#6b756a;border-radius:999px;padding:4px 11px;
  font-size:11px;cursor:pointer}
.range button:hover{color:#273b2d}
.range button.on{background:#233328;color:#fff;box-shadow:0 2px 8px rgba(20,35,24,.18)}
.chart-stack{position:relative}
.canvas-box{position:relative;margin-top:2px;contain:layout paint}
.canvas-box canvas{display:block;width:100%}
.hover-line{position:absolute;top:14px;bottom:24px;width:1px;background:rgba(28,45,32,.45);
  pointer-events:none;display:none;z-index:5}
.denom-live{color:#2A5472;font-variant-numeric:tabular-nums}
.chart-main{min-height:420px}
.chart-foot{display:flex;justify-content:space-between;gap:12px;color:#8a9184;font-size:10.5px;
  margin-top:-2px;padding:0 2px}
.denom-head{display:flex;justify-content:space-between;gap:12px;color:#6e786d;font-size:10.5px;
  border-top:1px solid var(--line);margin-top:10px;padding-top:9px}
.denom-head b{color:#29382d;font-weight:700}
.chart-denom{min-height:112px}
.tip{position:absolute;pointer-events:none;display:none;
  /* v389：真正更通透的墨色毛玻璃——覆盖 alpha 再降到 .44/.34/.30（整框 opacity .96），
     通透后靠 backdrop-filter 的 brightness(.80) 压暗并柔化背后色带（不靠加厚底色），
     再用近白文字+更深的双层柔影+更大字号留白守住可读性。 */
  background:linear-gradient(145deg,rgba(2,12,8,.44) 0%,rgba(0,8,5,.34) 55%,rgba(0,4,2,.30) 100%);
  color:#fff;
  -webkit-backdrop-filter:blur(26px) saturate(1.45) brightness(.80);
  backdrop-filter:blur(26px) saturate(1.45) brightness(.80);
  border:1px solid rgba(255,255,255,.40);border-radius:12px;padding:9px 11px;font-size:11px;
  line-height:1.50;width:188px;z-index:8;letter-spacing:.01em;
  box-shadow:0 18px 42px rgba(4,16,10,.16),inset 0 1px 0 rgba(255,255,255,.34),inset 0 0 0 1px rgba(255,255,255,.04);
  opacity:.96;transition:opacity .1s ease;
  text-shadow:0 1px 2px rgba(0,0,0,.78),0 0 10px rgba(0,0,0,.42);
  -webkit-font-smoothing:antialiased}
.tip .tip-date{display:flex;align-items:baseline;justify-content:space-between;gap:8px;
  font-size:10px;color:#f3f8f4;letter-spacing:.02em;margin-bottom:5px;
  padding-bottom:5px;border-bottom:1px solid rgba(255,255,255,.30)}
.tip .tip-date b{font-size:11px;color:#fff;font-weight:700}
.tip .tip-grid{display:grid;grid-template-columns:1fr 1fr;gap:2px 8px}
.tip .tip-item{display:flex;align-items:center;justify-content:space-between;gap:3px;min-width:0}
.tip .tip-item span{display:inline-flex;align-items:center;gap:4px;color:#eef6f1;white-space:nowrap;font-weight:600}
.tip .tip-item b{color:#fff;font-weight:700;font-variant-numeric:tabular-nums;white-space:nowrap}
.tip .tip-item .tip-n{font-style:normal;color:#d5e7da;font-size:9.5px;font-weight:500;white-space:nowrap;margin-left:2px}
.tip i{display:inline-block;width:7px;height:7px;border-radius:2px;flex:0 0 auto;box-shadow:0 0 0 1px rgba(255,255,255,.30),0 1px 2px rgba(0,0,0,.20)}
.tip .tip-med{grid-column:1/-1;border-top:1px solid rgba(255,255,255,.28);padding-top:4px;margin-top:3px}
/* 不支持 backdrop-filter 的老浏览器自动退回较实的底色，保证白字仍可读（现代浏览器不会命中） */
@supports not ((backdrop-filter:blur(1px)) or (-webkit-backdrop-filter:blur(1px))){
  .tip{background:linear-gradient(135deg,rgba(12,32,21,.86),rgba(4,16,10,.80))}
}

details{border-top:1px solid var(--line);margin-top:16px;padding-top:10px;color:var(--muted);font-size:11.5px}
summary{cursor:pointer;color:#6c7568}
.note{font-size:11.5px;color:var(--muted);line-height:1.8;margin:8px 0 0}
@media(max-width:1050px){.wrap{padding:26px 16px 60px}.hero{display:block}.stamp{text-align:left;margin-top:12px}
  .meta{grid-template-columns:repeat(2,1fr)}.kpis{grid-template-columns:repeat(3,1fr)}
  .panel-head{display:block}.pill{display:inline-block;margin-top:8px}.chart-top{display:block}
  .range{margin-top:10px;width:max-content}.chart-main{min-height:340px}}
/* compact layout */
.wrap{max-width:1440px;padding:22px 22px 48px}
.hero{gap:22px;align-items:flex-end;margin:0 0 16px}
.hero h1{font-size:40px;line-height:1.05}
.hero p{font-size:12.5px;line-height:1.5}
.hero-date{margin-left:10px}
.meta{gap:8px;margin:14px 0 20px}
.meta .card{padding:8px 10px;border-radius:10px}
.meta b{font-size:9.5px;margin-bottom:2px}
.meta span{font-size:17px}
.kpis{margin-top:10px}
.kpi{padding:9px 10px}
.kpi b{font-size:9px;margin-bottom:1px}
.kpi span{font-size:17px}
.chart-card{padding:12px 14px 8px;border-radius:12px;margin:8px 0 0}
.chart-top{gap:10px;margin:0 0 5px}
.chart-title{gap:7px}
.chart-top h3{font-size:14px}
.chart-top .sub{font-size:10px;margin-top:1px;line-height:1.35}
.range{gap:2px;padding:2px}
.range button{padding:2px 7px;font-size:9.5px}
.chart-main{min-height:370px}
.chart-foot{font-size:9.5px;margin-top:0;padding:0 1px}
.denom-head{font-size:9.5px;margin-top:5px;padding-top:5px}
.chart-denom{min-height:90px}
details{margin-top:9px;padding-top:6px;font-size:10px;line-height:1.5}
.note{font-size:10px;line-height:1.55;margin:5px 0 0}

/* single-line meta and kpis */
.meta{align-items:stretch}
.meta .card{display:flex;align-items:baseline;justify-content:flex-start;gap:8px;
  padding:7px 10px}
.meta b{display:inline!important;font-size:9px!important;margin:0!important;
  white-space:nowrap}
.meta span{font-size:16px!important;line-height:1.1}
.kpis{grid-template-columns:repeat(6,minmax(0,1fr))}
.kpi{display:flex;align-items:baseline;justify-content:space-between;gap:5px;
  padding:6px 9px}
.kpi b{display:inline!important;font-size:8.5px!important;margin:0!important;
  flex:0 1 auto}
.kpi span{font-size:14px!important;line-height:1.1;white-space:nowrap}
.kpi .sw{width:6px;height:6px;margin-right:3px}

/* v229: force one line for 4 meta and 6 KPI, smaller fonts */
.meta{display:grid!important;grid-template-columns:repeat(4,minmax(0,1fr))!important;
  gap:6px!important;margin:10px 0 14px!important}
.meta .card{display:flex!important;flex-wrap:nowrap!important;align-items:baseline!important;
  justify-content:flex-start!important;gap:5px!important;min-width:0!important;
  padding:5px 8px!important;white-space:nowrap!important}
.meta b{display:inline!important;font-size:8px!important;margin:0!important;
  white-space:nowrap!important;flex:0 0 auto!important;letter-spacing:.02em!important}
.meta span{font-size:13px!important;line-height:1.1!important;white-space:nowrap!important}
.kpis{display:grid!important;grid-template-columns:repeat(6,minmax(0,1fr))!important;
  margin:9px 0 8px!important}
.kpi{display:flex!important;align-items:baseline!important;justify-content:space-between!important;
  gap:4px!important;padding:4px 6px!important;min-width:0!important;overflow:visible!important}
.kpi b{display:inline!important;font-size:7.5px!important;margin:0!important;
  overflow:visible!important;text-overflow:clip!important;white-space:nowrap!important;
  flex:0 1 auto!important;letter-spacing:0!important}
.kpi span{font-size:12px!important;line-height:1.1!important;white-space:nowrap!important;
  flex:0 0 auto!important}
.kpi .sw{width:5px;height:5px;margin-right:2px}
@media(max-width:1050px){
  .meta{grid-template-columns:repeat(4,minmax(0,1fr))!important}
  .kpis{grid-template-columns:repeat(6,minmax(0,1fr))!important}
}

'''

_POLISH = r"""
/* v380: 对比度/聚焦/悬停，仅颜色，不改布局 */
:root{--muted:#5f6e64}
::selection{background:#dfe9d8;color:#17291e}
a:focus-visible,button:focus-visible,summary:focus-visible{outline:2px solid #2f5d8a;outline-offset:2px}
table tbody tr:hover{background:#f6f9f2}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation-duration:.01ms!important;transition-duration:.01ms!important;scroll-behavior:auto!important}}

/* 每指标独立折叠卡：绿色小箭头紧跟标题，与 30px 标题视觉居中；展开为可读浮层卡。 */
.panel-head{position:relative}
.panel-title{display:flex;align-items:center;gap:2px}
.panel-head h2{line-height:1.2}
details.gap-fold{position:relative;flex:0 0 auto;align-self:center;border:0;
  margin:0;padding:0;font-size:12px;line-height:1.5}
details.gap-fold>summary{list-style:none;cursor:pointer;display:inline-flex;align-items:center;
  justify-content:center;width:30px;height:30px;padding:0;border:0;border-radius:50%;
  background:transparent;color:#4f8f69;user-select:none;-webkit-tap-highlight-color:transparent;
  transition:background-color .15s ease,color .15s ease}
details.gap-fold>summary::-webkit-details-marker{display:none}
details.gap-fold>summary::marker{content:""}
.gap-chevron{display:block;width:15px;height:15px;fill:none;stroke:currentColor;stroke-width:2.2;
  stroke-linecap:round;stroke-linejoin:round;transform-origin:50% 50%;transition:transform .16s ease}
details.gap-fold[open]>summary .gap-chevron{transform:rotate(90deg)}
details.gap-fold>summary:hover,details.gap-fold[open]>summary{background:#e6f1e9;color:#2a6442}
details.gap-fold>summary:focus-visible{outline:2px solid #2f5d8a;outline-offset:2px;background:#e6f1e9}
.gap-body{position:absolute;left:-2px;top:calc(100% + 9px);z-index:40;
  width:min(640px,calc(100vw - 44px))}
.gap-popover{display:flex;flex-direction:column;max-height:min(420px,calc(100vh - 96px));
  overflow:hidden;background:linear-gradient(180deg,#fffefb 0%,#f8faf5 100%);
  border:1px solid #c8dacd;border-top:3px solid #4a8661;border-radius:18px;
  box-shadow:0 24px 56px rgba(20,45,29,.20),0 4px 14px rgba(20,45,29,.10),
    inset 0 1px 0 rgba(255,255,255,.7)}
.gap-popover-head{flex:0 0 auto;display:flex;justify-content:space-between;align-items:center;gap:14px;
  padding:13px 18px 12px;background:linear-gradient(135deg,#edf6ef 0%,#f8fbf5 70%,#fbf8ee 100%);
  border-bottom:1px solid #d7e6db}
.gap-popover-head b{font-family:Georgia,"Songti SC","Noto Serif CJK SC",serif;font-size:18px;
  font-weight:600;line-height:1.35;color:#1b3a27;letter-spacing:.01em}
.gap-count{flex:0 0 auto;display:inline-flex;align-items:center;justify-content:center;min-width:42px;
  padding:3px 11px;border:1px solid #c3dccb;border-radius:999px;background:#e2f0e6;
  color:#285b3f;font-size:12px;font-weight:700;line-height:1.35;font-variant-numeric:tabular-nums;
  letter-spacing:.01em;white-space:nowrap}
.gap-list{list-style:none;margin:0;padding:10px;display:flex;flex-direction:column;gap:7px;
  flex:1 1 auto;min-height:0;overflow-y:auto;overscroll-behavior:contain;
  scrollbar-width:thin;scrollbar-color:#abc9b7 transparent}
.gap-list::-webkit-scrollbar{width:8px}
.gap-list::-webkit-scrollbar-track{background:transparent}
.gap-list::-webkit-scrollbar-thumb{background:#b9d1c1;border-radius:999px;border:2px solid transparent;
  background-clip:padding-box}
.gap-list::-webkit-scrollbar-thumb:hover{background:#93b7a0;background-clip:padding-box}
.gap-list li{margin:0;padding:0;font-size:inherit;line-height:1.45;color:inherit}
.gap-item{border:1px solid #e1eae2;border-radius:12px;background:#fff;padding:11px 13px;
  transition:border-color .15s ease,background-color .15s ease,box-shadow .15s ease}
.gap-item:hover{border-color:#b9d4c3;background:#fbfdf9;box-shadow:0 2px 9px rgba(34,75,50,.07)}
.gap-item-head{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;
  gap:2px 10px;line-height:1.5}
.gap-index{display:inline-flex;align-items:baseline;flex-wrap:wrap;min-width:0;max-width:100%}
.gap-area{color:#54725f;font-size:11px;font-weight:700;letter-spacing:.04em;white-space:nowrap}
.gap-code{color:#1d4e37;font-size:13px;font-weight:750;font-variant-numeric:tabular-nums;
  letter-spacing:.01em;white-space:nowrap}
.gap-name{margin-left:5px;color:#172c1f;font-size:14.5px;font-weight:700;overflow-wrap:anywhere}
.gap-state{flex:0 0 auto;display:inline-flex;align-items:center;gap:4px;padding:1px 8px;
  border:1px solid #e0e9dc;border-radius:999px;background:#f3f7f1;color:#66796c;
  font-size:10.5px;font-weight:600;line-height:1.6;white-space:nowrap}
.gap-metric{color:#3e7253;font-weight:800;letter-spacing:.04em}
.gap-item-meta{display:flex;align-items:center;flex-wrap:wrap;gap:4px 10px;margin-top:6px;line-height:1.45}
.gap-reason{display:inline-flex;align-items:center;gap:2px;max-width:100%;padding:3px 10px;
  border-radius:7px;font-size:12px;font-weight:650;line-height:1.5;overflow-wrap:anywhere}
.gap-reason--pct{background:#fbf2df;border:1px solid #ecd8ad;color:#73551a}
.gap-reason--zone{background:#e7f2eb;border:1px solid #c8dfd0;color:#2b5a41}
.gap-reason-detail{font-size:11px;font-weight:500;opacity:.82}
.gap-date{display:inline-flex;align-items:center;gap:3px;color:#829086;font-size:11px;
  line-height:1.5;font-variant-numeric:tabular-nums;white-space:nowrap}
.gap-date time{color:#5f7365;font-weight:650}
.gap-empty{margin:0;padding:24px 18px;color:#617468;font-size:12.5px;line-height:1.6;text-align:center}
/* 估值分布方法说明与五区原始只数：短段落，不遮挡主图。 */
.method-note{margin:0 0 16px;padding:11px 15px;border:1px solid var(--line);border-radius:12px;
  background:rgba(255,253,247,.82);color:#4e5e52;font-size:11.5px;line-height:1.65}
.method-note h2{font-size:12px;letter-spacing:.08em;color:#344b3d;margin:0 0 5px}
.method-note ul{margin:0;padding-left:1.25em;display:grid;gap:2px}
.method-note li{margin:0}
details.raw-counts{margin:4px 0 4px;padding:0;border:1px solid var(--line);border-radius:10px;
  background:rgba(255,253,247,.72);font-size:11px;color:#4f6154}
details.raw-counts>summary{list-style:none;cursor:pointer;padding:7px 11px;color:#31513e;font-weight:650}
details.raw-counts>summary::-webkit-details-marker{display:none}
details.raw-counts>summary::before{content:"▸";display:inline-block;margin-right:6px;color:#4f8f69}
details.raw-counts[open]>summary::before{content:"▾"}
.raw-counts-body{display:flex;flex-wrap:wrap;gap:5px 8px;padding:0 11px 9px}
.raw-counts-body>span{display:inline-flex;align-items:baseline;gap:3px;padding:2px 7px;
  background:#f4f1e7;border-radius:999px;white-space:nowrap}
.raw-counts-body b{color:#1b3325;font-variant-numeric:tabular-nums}
/* v484: 六列 KPI 卡片——小标签/大数字；等宽居中、轻底细边圆角；手机 3×2，打印六列。 */
.kpis{display:grid!important;grid-template-columns:repeat(6,minmax(0,1fr))!important;gap:10px!important;
  background:transparent!important;border:0!important;border-radius:0!important;
  margin:14px 0 14px!important;overflow:visible!important;align-items:stretch!important}
.kpis .kpi{display:flex!important;flex-direction:column!important;align-items:center!important;
  justify-content:center!important;gap:6px!important;padding:15px 10px 14px!important;
  min-width:0!important;text-align:center!important;font-family:inherit!important;
  background:linear-gradient(180deg,#fffefb 0%,#faf8f1 100%)!important;
  border:1px solid #e6e0d2!important;border-radius:14px!important;
  box-shadow:0 1px 2px rgba(45,55,35,.035)!important;
  transition:border-color .15s ease,box-shadow .15s ease,background-color .15s ease}
.kpis .kpi:hover{border-color:#d2ddcf!important;background:#fffefb!important;
  box-shadow:0 3px 10px rgba(40,65,45,.06)!important}
.kpis .kpi--denom{position:relative}
.kpis .kpi b,.kpis .kpi .kpi-label{font-family:inherit!important;font-size:13px!important;
  font-weight:600!important;line-height:1.3!important;letter-spacing:.01em!important;
  color:#6b796e!important;margin:0!important;padding:0!important}
.kpis .kpi b{display:inline-flex!important;align-items:center!important;justify-content:center!important;
  gap:6px!important;white-space:nowrap!important;overflow:visible!important;text-overflow:clip!important;
  flex:0 0 auto!important}
.kpis .kpi .kpi-label{display:inline-flex!important;align-items:center!important;
  justify-content:center!important;gap:1px!important;min-height:24px!important;
  min-width:0!important;flex-wrap:nowrap!important}
.kpis .kpi .kpi-label b{display:inline-block!important}
.kpis .kpi>span{display:inline-block!important;font-family:inherit!important;
  font-size:23px!important;font-weight:650!important;line-height:1.18!important;
  letter-spacing:-.2px!important;color:#1b2e23!important;font-variant-numeric:tabular-nums!important;
  white-space:nowrap!important;flex:0 0 auto!important}
.kpis .kpi .sw{width:7px!important;height:7px!important;margin:0!important;border-radius:50%!important;
  flex:0 0 auto;opacity:.82;vertical-align:0!important}
details.gap-fold.kpi-fold{position:static!important;align-self:center!important;flex:0 0 auto!important;
  display:inline-flex!important;margin:0!important;padding:0!important;border:0!important;
  font-size:13px!important;line-height:1!important}
details.gap-fold.kpi-fold>summary{display:inline-flex!important;align-items:center!important;
  justify-content:center!important;width:24px!important;height:24px!important;
  min-width:24px!important;padding:0!important;margin:0!important;border:0!important;
  border-radius:50%!important;vertical-align:middle!important}
.kpi-fold .gap-chevron{width:20px!important;height:20px!important;stroke-width:2.2}
.kpi-fold .gap-body{left:auto!important;right:0!important;top:calc(100% + 10px)!important;
  width:min(640px,calc(100vw - 44px))!important;max-width:calc(100vw - 44px)!important}
.kpi-fold .gap-body .gap-popover{border-top-width:3px}
@media(max-width:1100px){
  details.gap-fold{position:static}
  .gap-body{left:0;width:100%;max-width:min(640px,100%)}
  .kpi-fold .gap-body{left:auto!important;right:0!important;
    width:min(640px,calc(100vw - 44px))!important;max-width:calc(100vw - 44px)!important}
}
@media(max-width:700px){
  .kpis{grid-template-columns:repeat(3,minmax(0,1fr))!important;gap:8px!important}
  .kpis .kpi{padding:12px 8px 11px!important;gap:4px!important;border-radius:12px!important}
  .kpis .kpi b,.kpis .kpi .kpi-label{font-size:11.5px!important}
  .kpis .kpi>span{font-size:20px!important}
  .kpis .kpi .sw{width:6px!important;height:6px!important}
  details.gap-fold.kpi-fold{font-size:11.5px!important}
  details.gap-fold.kpi-fold>summary{width:22px!important;height:22px!important;min-width:22px!important}
  .kpi-fold .gap-chevron{width:20px!important;height:20px!important}
}
@media(max-width:520px){
  .panel-head h2{font-size:24px;letter-spacing:-.3px}
  .gap-popover{border-radius:14px}
  .gap-popover-head{padding:11px 14px 10px}
  .gap-popover-head b{font-size:15.5px}
  .gap-list{padding:8px;gap:5px}
  .gap-item{padding:9px 10px}
}
@media print{
  .panel-title,.panel-head{display:block}
  details.gap-fold{display:block;position:static;width:100%}
  details.gap-fold>summary{display:none}
  .gap-body{position:static;left:auto;top:auto;width:auto;max-width:100%;margin-top:8px}
  .gap-popover{max-height:none;overflow:visible;border:1px solid #9fb8a8;border-top:3px solid #4a8661;
    border-radius:8px;box-shadow:none;background:#fff}
  .gap-list{overflow:visible;max-height:none}
  .gap-item{break-inside:avoid;box-shadow:none}
  .kpis{display:grid!important;grid-template-columns:repeat(6,minmax(0,1fr))!important;gap:8px!important;
    background:transparent!important;border:0!important}
  .kpis .kpi{padding:11px 8px!important;background:#fff!important;border:1px solid #cfd7cc!important;
    border-radius:10px!important;box-shadow:none!important;break-inside:avoid!important}
  .kpis .kpi b,.kpis .kpi .kpi-label{font-size:12px!important}
  .kpis .kpi>span{font-size:22px!important}
  .kpis .kpi .kpi-label{display:block!important}
  .kpis .kpi--denom{display:flex!important;flex-direction:column!important;align-items:center!important}
  details.gap-fold.kpi-fold{display:block!important;position:static!important;width:100%!important;
    font-size:12px!important}
  details.gap-fold.kpi-fold>summary{display:none!important}
  .kpi-fold .gap-body{position:static!important;left:auto!important;right:auto!important;
    top:auto!important;width:auto!important;max-width:100%!important;margin-top:8px!important}
}
"""

_JS = r'''
const DATA = JSON.parse(document.getElementById("chart-data").textContent);
const COLORS = ["#2E7D4F","#A7CDB0","#E6C46C","#E8A79E","#C6534C"];
const LABELS = ["低区","次低区","中区","次高区","高区"];
const state = {};
const hover = {};
const opts = {};
function parseDate(s){return new Date(s+"T00:00:00").getTime();}
const _filteredCache = new Map();
function filtered(metric, years, opt){
  const o=opt||opts[metric]||{};
  const key=metric+"|"+years+"|"+(o.allThree?1:0)+"|"+(o.includeTail?1:0);
  if(_filteredCache.has(key)) return _filteredCache.get(key);
  const d=DATA[metric];
  let dd=d;
  if(o.includeTail && d.tail && d.tail.dates && d.tail.dates.length){
    dd={dates:d.dates.concat(d.tail.dates),denom:d.denom.concat(d.tail.denom),
        bands:d.bands.map((b,k)=>b.concat((d.tail.bands||[])[k]||[])),
        counts:(d.counts||[]).concat(d.tail.counts||[]),
        median:(d.median||[]).concat(d.tail.median||[]),
        median_pct:(d.median_pct||[]).concat(d.tail.median_pct||[]),
        all_three:(d.all_three||[]).concat(d.tail.all_three||[])};
  }
  let idx=dd.dates.map((_,i)=>i);
  // 非默认显示开关：只过滤显示，不改原始数据、不重算分位/分母/占比。
  if(o.allThree && Array.isArray(dd.all_three) && dd.all_three.length){
    idx=idx.filter(i=>dd.all_three[i]===true);
  }
  if(years && idx.length){
    const end=parseDate(dd.dates[idx[idx.length-1]]);
    const cut=end - years*365.25*86400000;
    idx=idx.filter(i=>parseDate(dd.dates[i])>=cut);
  }
  const pick=(arr)=>idx.map(i=>arr[i]);
  const out={dates:pick(dd.dates),denom:pick(dd.denom),
             bands:dd.bands.map(b=>pick(b)),counts:pick(dd.counts||[]),
             median:pick(dd.median||[]),median_pct:pick(dd.median_pct||[]),
             all_three:pick(dd.all_three||[])};
  _filteredCache.set(key,out);
  return out;
}
function rgba(hex,a){
  const h=hex.replace("#","");
  return `rgba(${parseInt(h.slice(0,2),16)},${parseInt(h.slice(2,4),16)},${parseInt(h.slice(4,6),16)},${a})`;
}
function fit(cv,h){
  const r=cv.getBoundingClientRect();
  const dpr=Math.min(window.devicePixelRatio||1,2);
  const w=Math.max(1,Math.round(r.width*dpr));
  const hh=Math.max(1,Math.round(h*dpr));
  if(cv.width!==w||cv.height!==hh){cv.width=w;cv.height=hh;}
  cv.style.height=h+"px";
  const ctx=cv.getContext("2d");
  // 只在尺寸变化时重设位图，再用实际缩放，避免每次 hover 触发整图重采样。
  ctx.setTransform(w/Math.max(1,r.width),0,0,hh/Math.max(1,h),0,0);
  return {ctx,w:r.width,h};
}
function axes(ctx,x0,y0,pw,ph,dates,opts){
  ctx.save();
  // 五分区边界刻度：0/20/35/50/65/80/100，而不是等距 0/25/50/75/100。
  const yTicks=[0,20,35,50,65,80,100];
  const boundary=new Set([20,35,65,80]);
  for(let i=0;i<yTicks.length;i++){
    const v=yTicks[i], y=y0+ph-ph*v/100;
    // 只保留刻度文字，不画横网格。
    ctx.fillStyle=(v===0||v===100)?"#4E6156":"#5B6A5E";
    ctx.font="10px -apple-system,Microsoft YaHei,sans-serif";
    ctx.textAlign="right";ctx.textBaseline="middle";
    ctx.fillText(v+"%",x0-10,y);
  }
  ctx.fillStyle="#9aa397";ctx.font="9.5px -apple-system,Microsoft YaHei,sans-serif";
  ctx.textAlign="left";ctx.textBaseline="bottom";
  ctx.fillText("占比（%）",x0,y0-3);
  const ticks=7;
  ctx.fillStyle="#8d9689";ctx.font="10px -apple-system,Microsoft YaHei,sans-serif";
  ctx.textAlign="center";ctx.textBaseline="top";
  let last="";
  for(let i=0;i<=ticks;i++){
    const idx=Math.min(dates.length-1,Math.round((dates.length-1)*i/ticks));
    const year=dates[idx]?dates[idx].slice(0,4):"";
    if(year===last) continue;
    last=year;
    ctx.fillText(year,x0+pw*i/ticks,y0+ph+9);
  }
  ctx.restore();
}
// v386：悬浮框相对竖线的镜像定位。
// px = 竖线在画布里的横坐标；mid = 当前横轴时间范围的中点（左半轴/右半轴分界）。
// 竖线在左半轴（px<=mid）→ 悬浮框放竖线右边；竖线在右半轴（px>mid）→ 悬浮框放竖线左边。
// 两侧留白用真实渲染宽度测量，不再写死 184；只有窄屏物理上放不下首选侧时才回退到能完整容纳的一侧。
function tipPlacement(px, mid, boxW, tipW, gap){
  const margin=8;
  const right=px+gap, left=px-gap-tipW;
  const fits=s=>s>=margin&&s+tipW<=boxW-margin;
  let side=px<=mid?"right":"left";
  let x=side==="right"?right:left;
  if(!fits(x)){
    const otherX=side==="right"?left:right;
    if(fits(otherX)){
      side=side==="right"?"left":"right";
      x=otherX;
    }else{
      const maxLeft=Math.max(margin,boxW-margin-tipW);
      x=Math.min(Math.max(x,margin),maxLeft);
    }
  }
  return {left:x,side:side};
}
function showTip(metric, years, i, px, opt){
  const d=filtered(metric,years,opt);
  if(!d.dates.length) return;
  const box=document.getElementById("area-"+metric).parentElement;
  const tip=box.querySelector(".tip");
  if(!tip) return;
  const vals=d.bands.map(b=>b[i].toFixed(2)+"%");
  const cnt=(d.counts||[])[i]||[];
  const mv=(d.median||[])[i];
  const mtext=(mv===null||mv===undefined||!Number.isFinite(mv))?"—":mv.toFixed(2)+" 倍";
  const mp=(d.median_pct||[])[i];
  const mptext=(mp===null||mp===undefined||!Number.isFinite(mp))?"—":(mp*100).toFixed(1)+"%";
  tip.innerHTML="<div class='tip-date'><b>"+d.dates[i]+"</b><span>"+d.denom[i]+" 只</span></div>"+
    "<div class='tip-grid'>"+LABELS.map((l,j)=>`<div class='tip-item'><span><i style='background:${COLORS[j]}'></i>${l}</span><b>${vals[j]}</b><em class='tip-n'>${cnt[j]===undefined?"—":cnt[j]}只</em></div>`).join("")+
    `<div class='tip-item tip-med'><span><i style='background:#2A5472'></i>中位${metric}</span><b>${mtext}</b></div>`+
    `<div class='tip-item tip-med'><span>中位${metric}历史分位</span><b>${mptext}</b></div>`+
    "</div>";
  tip.style.display="block";
  const boxW=box.getBoundingClientRect().width;
  const tipW=tip.offsetWidth||212;
  const x0=58,padR=58,pw=Math.max(0,boxW-x0-padR),mid=x0+pw/2;
  const place=tipPlacement(px,mid,boxW,tipW,12);
  tip.style.left=place.left+"px";
  tip.style.top="20px";
  tip.dataset.side=place.side;
}
// v388：竖线只能落在当前 X 轴绘图区内（含左右端点）。鼠标进入左右留白时，竖线钳到 x0 或 x0+pw。
function axisLineX(px, x0, pw){
  return Math.max(x0, Math.min(x0+pw, px));
}
function drawArea(metric, years, hoverIndex, opt){
  const cv=document.getElementById("area-"+metric);
  const box=cv.parentElement;
  const {ctx,w,h}=fit(cv,370);
  const d=filtered(metric,years,opt);
  const x0=58,y0=14,padR=58,pw=w-x0-padR,ph=h-52;
  ctx.clearRect(0,0,w,h);
  if(!d.dates.length) return;
  const n=d.dates.length;
  const xs=i=>x0+(n===1?pw/2:pw*i/(n-1));
  const ys=v=>y0+ph-ph*v/100;
  const med=(d.median||[]);
  const mvals=med.filter(v=>v!==null&&Number.isFinite(v));
  let rmin=0,rmax=1;
  if(mvals.length){
    const lo=Math.min(...mvals),hi=Math.max(...mvals);
    // 右轴只贴合当前时间窗的中位线，不强行从 0 起，避免曲线被压扁。
    rmin=lo;rmax=hi;
    let span=rmax-rmin;
    if(span<=1e-9)span=Math.max(1,Math.abs(rmax)||1);
    rmin-=span*.08;rmax+=span*.08;
  }
  const ry=v=>y0+ph-ph*(v-rmin)/(rmax-rmin||1);
  const cumulative=new Array(n).fill(0);
  for(let k=0;k<5;k++){
    const band=d.bands[k];
    ctx.beginPath();
    for(let i=0;i<n;i++){const top=cumulative[i]+band[i]; if(i===0)ctx.moveTo(xs(i),ys(top));else ctx.lineTo(xs(i),ys(top));}
    for(let i=n-1;i>=0;i--) ctx.lineTo(xs(i),ys(cumulative[i]));
    ctx.closePath();
    ctx.fillStyle=rgba(COLORS[k],.90);ctx.fill();
    ctx.beginPath();
    for(let i=0;i<n;i++){const top=cumulative[i]+band[i]; if(i===0)ctx.moveTo(xs(i),ys(top));else ctx.lineTo(xs(i),ys(top));}
    ctx.strokeStyle="rgba(255,252,244,.32)";ctx.lineWidth=.8;ctx.stroke();
    for(let i=0;i<n;i++) cumulative[i]+=band[i];
  }
  // 网格/轴字最后叠到面积上，保证可见
  axes(ctx,x0,y0,pw,ph,d.dates);
  // 右轴：中位估值倍数
  if(mvals.length){
    ctx.save();
    ctx.strokeStyle="#d9d2c2";ctx.lineWidth=.8;ctx.setLineDash([2,3]);
    for(let i=0;i<=4;i++){
      const v=rmin+(rmax-rmin)*i/4, y=ry(v);
      ctx.beginPath();ctx.moveTo(x0+pw,y);ctx.lineTo(x0+pw+4,y);ctx.stroke();
      ctx.fillStyle="#3f5d73";ctx.font="9.5px -apple-system,Microsoft YaHei,sans-serif";
      ctx.textAlign="left";ctx.textBaseline="middle";
      ctx.fillText(v.toFixed(1),x0+pw+7,y);
    }
    ctx.setLineDash([]);
    ctx.fillStyle="#264f74";ctx.font="9.5px -apple-system,Microsoft YaHei,sans-serif";
    ctx.textAlign="right";ctx.textBaseline="bottom";
    ctx.fillText("中位"+metric+"（右轴）",x0+pw,y0-3);
    ctx.restore();
    ctx.save();
    ctx.beginPath();let started=false;
    for(let i=0;i<n;i++){
      const v=med[i];
      if(v===null||v===undefined||!Number.isFinite(v)){started=false;continue;}
      const x=xs(i),y=ry(v);
      if(!started){ctx.moveTo(x,y);started=true;}else ctx.lineTo(x,y);
    }
    ctx.strokeStyle="#2A5472";ctx.lineWidth=2;ctx.lineJoin="round";ctx.stroke();
    // 最新中位点
    const last=n-1, lv=med[last];
    if(lv!==null&&lv!==undefined&&Number.isFinite(lv)){
      ctx.beginPath();ctx.arc(xs(last),ry(lv),3.8,0,Math.PI*2);
      ctx.fillStyle="#fffdf8";ctx.fill();ctx.strokeStyle="#2A5472";ctx.lineWidth=1.6;ctx.stroke();
    }
    ctx.restore();
  }
  // 最新日标记
  const lx=xs(n-1);
  ctx.save();
  ctx.setLineDash([4,4]);ctx.strokeStyle="rgba(33,54,38,.15)";ctx.lineWidth=1;
  ctx.beginPath();ctx.moveTo(lx,y0);ctx.lineTo(lx,y0+ph);ctx.stroke();
  ctx.restore();
  ctx.fillStyle="rgba(47,85,61,.72)";
  ctx.font="9.5px -apple-system,Microsoft YaHei,sans-serif";
  ctx.textAlign="right";ctx.textBaseline="top";
  ctx.fillText("主统计日",lx-4,y0+2);
  // 悬停十字线
  if(hoverIndex!==undefined && hoverIndex!==null && n>1){
    const hx=xs(hoverIndex);
    ctx.save();ctx.strokeStyle="rgba(28,45,32,.55)";ctx.lineWidth=1;
    ctx.beginPath();ctx.moveTo(hx,y0);ctx.lineTo(hx,y0+ph);ctx.stroke();
    let cum=0;
    for(let k=0;k<5;k++){
      cum+=d.bands[k][hoverIndex];
      ctx.beginPath();ctx.arc(hx,ys(cum),3.2,0,Math.PI*2);
      ctx.fillStyle="#fffdf7";ctx.fill();ctx.strokeStyle=COLORS[k];ctx.lineWidth=1.8;ctx.stroke();
    }
    const mv=med[hoverIndex];
    if(mv!==null&&mv!==undefined&&Number.isFinite(mv)){
      ctx.beginPath();ctx.arc(hx,ry(mv),3.4,0,Math.PI*2);
      ctx.fillStyle="#fffdf7";ctx.fill();ctx.strokeStyle="#2A5472";ctx.lineWidth=1.6;ctx.stroke();
    }
    ctx.restore();
  }
  // 提示
  cv.onmousemove=(ev)=>{
    if(cv._raf) cancelAnimationFrame(cv._raf);
    cv._raf=requestAnimationFrame(()=>{
      const rect=cv.getBoundingClientRect();
      const px=ev.clientX-rect.left;
      const lineX=axisLineX(px,x0,pw);
      let i=n===1?0:Math.round((lineX-x0)/pw*(n-1));
      i=Math.max(0,Math.min(n-1,i));
      hover[metric]=i;
      showTip(metric,years,i,lineX,opt);
      const stack=box.closest(".chart-stack");
      const line=stack?stack.querySelector(".hover-line"):null;
      if(line){
        const sr=stack.getBoundingClientRect();
        line.style.left=(rect.left-sr.left+lineX)+"px";
        line.style.display="block";
      }
      const live=document.getElementById("den-live-"+metric);
      if(live) live.innerHTML=d.dates[i]+"：<b>"+d.denom[i]+" 只</b>";
    });
  };
  cv.onmouseleave=()=>{
    if(cv._raf){cancelAnimationFrame(cv._raf);cv._raf=null;}
    const tip=box.querySelector(".tip"); if(tip) tip.style.display="none";
    const stack=box.closest(".chart-stack");
    const line=stack?stack.querySelector(".hover-line"):null; if(line) line.style.display="none";
    const live=document.getElementById("den-live-"+metric);
    if(live) live.innerHTML="最新显示 <b>"+(d.denom[n-1])+"</b> / 最高 "+Math.max(...d.denom);
    hover[metric]=null;
  };
}
function drawDenom(metric, years, hoverIndex, opt){
  const cv=document.getElementById("den-"+metric);
  const {ctx,w,h}=fit(cv,90);
  const d=filtered(metric,years,opt);
  const x0=58,y0=4,padR=58,pw=w-x0-padR,ph=h-24;
  ctx.clearRect(0,0,w,h);
  if(!d.dates.length) return;
  const max=Math.max(1,...d.denom);
  const step=Math.max(10,Math.ceil(max/3/10)*10);
  const top=step*3;
  for(let i=0;i<=3;i++){
    const y=y0+ph-ph*i/3;
    ctx.beginPath();ctx.moveTo(x0,y);ctx.lineTo(x0+pw,y);
    ctx.strokeStyle=i===0?"#d8d2c2":"#f0ebdf";ctx.lineWidth=1;ctx.stroke();
    ctx.fillStyle="#8f978b";ctx.font="9.5px -apple-system,Microsoft YaHei,sans-serif";
    ctx.textAlign="right";ctx.textBaseline="middle";ctx.fillText(Math.round(top*i/3),x0-9,y);
  }
  const n=d.dates.length;
  const bw=Math.max(.7,pw/n*.78);
  const g=ctx.createLinearGradient(0,y0,0,y0+ph);
  g.addColorStop(0,"#c8d8ca");g.addColorStop(1,"#dbe5d9");
  ctx.fillStyle=g;
  for(let i=0;i<n;i++){
    const x=x0+(n===1?pw/2:pw*i/(n-1));
    const bh=ph*d.denom[i]/top;
    ctx.fillRect(x-bw/2,y0+ph-bh,bw,bh);
  }
  if(hoverIndex!==undefined && hoverIndex!==null && n>1){
    const hx=x0+pw*hoverIndex/(n-1);
    ctx.save();ctx.strokeStyle="rgba(33,54,38,.42)";ctx.lineWidth=1;
    ctx.beginPath();ctx.moveTo(hx,y0);ctx.lineTo(hx,y0+ph);ctx.stroke();
    ctx.restore();
  }
  const lx=x0+pw;
  ctx.save();ctx.setLineDash([4,4]);ctx.strokeStyle="rgba(33,54,38,.28)";ctx.lineWidth=1;
  ctx.beginPath();ctx.moveTo(lx,y0);ctx.lineTo(lx,y0+ph);ctx.stroke();ctx.restore();
  // 分母图也联动同一竖线与动态数字
  cv.onmousemove=(ev)=>{
    if(cv._raf) cancelAnimationFrame(cv._raf);
    cv._raf=requestAnimationFrame(()=>{
      const rect=cv.getBoundingClientRect();
      const px=ev.clientX-rect.left;
      const lineX=axisLineX(px,x0,pw);
      let i=n===1?0:Math.round((lineX-x0)/pw*(n-1));
      i=Math.max(0,Math.min(n-1,i));
      const area=document.getElementById("area-"+metric);
      const ar=area?area.getBoundingClientRect():rect;
      showTip(metric,years,i,lineX+(rect.left-ar.left),opt);
      const stack=cv.closest(".chart-stack");
      const line=stack?stack.querySelector(".hover-line"):null;
      if(line){const sr=stack.getBoundingClientRect();line.style.left=(rect.left-sr.left+lineX)+"px";line.style.display="block";}
      const live=document.getElementById("den-live-"+metric);
      if(live) live.innerHTML=d.dates[i]+"：<b>"+d.denom[i]+" 只</b>";
    });
  };
  cv.onmouseleave=()=>{
    if(cv._raf){cancelAnimationFrame(cv._raf);cv._raf=null;}
    const area=document.getElementById("area-"+metric);
    if(area) area.parentElement.querySelector(".tip").style.display="none";
    const stack=cv.closest(".chart-stack");
    const line=stack?stack.querySelector(".hover-line"):null; if(line) line.style.display="none";
    const live=document.getElementById("den-live-"+metric);
    if(live) live.innerHTML="最新显示 <b>"+d.denom[n-1]+"</b> / 最高 "+Math.max(...d.denom);
  };
}
function render(metric){
  const years=state[metric]||0;
  const _line=document.querySelector("#area-"+metric)?.closest(".chart-stack")?.querySelector(".hover-line");
  if(_line)_line.style.display="none";
  const o=opts[metric]||{};
  drawArea(metric,years,hover[metric],o); drawDenom(metric,years,null,o);
  document.querySelectorAll(`[data-range="${metric}"] button`).forEach(b=>{
    b.classList.toggle("on", Number(b.dataset.years)===years);
  });
}
function initMetric(metric){
  state[metric]=20;hover[metric]=null;
  opts[metric]={allThree:false,includeTail:false};
  document.querySelectorAll(`[data-range="${metric}"] button`).forEach(b=>{
    b.addEventListener("click",()=>{state[metric]=Number(b.dataset.years);hover[metric]=null;render(metric);});
  });
  document.querySelectorAll(`[data-toggle-metric="${metric}"]`).forEach(b=>{
    b.addEventListener("change",()=>{
      opts[metric][b.dataset.opt]=b.checked;
      if(b.dataset.opt==="includeTail"){
        state[metric]=Number(state[metric])||0;
      }
      hover[metric]=null;_filteredCache.clear();render(metric);
    });
  });
}
let _resizeTimer=null;
window.addEventListener("resize",()=>{
  clearTimeout(_resizeTimer);
  _resizeTimer=setTimeout(()=>{Object.keys(DATA).forEach(render);},150);
});
Object.keys(DATA).forEach(initMetric);
render("PE");
requestAnimationFrame(()=>{
  const idle=window.requestIdleCallback||((fn)=>setTimeout(fn,40));
  ["PB","PS"].forEach((m,i)=>idle(()=>render(m),{timeout:800}));
});
'''

_GAP_JS = r'''
(() => {
  const folds = Array.from(document.querySelectorAll("details.gap-fold"));
  if (!folds.length) return;
  document.addEventListener("click", (ev) => {
    const target = ev.target;
    if (target && target.closest && target.closest("details.gap-fold")) return;
    folds.forEach((d) => { if (d.open) d.open = false; });
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key !== "Escape" && ev.key !== "Esc") return;
    const active = document.activeElement;
    let focusBack = null;
    folds.forEach((d) => {
      if (!d.open) return;
      if (d.contains(active)) focusBack = d.querySelector("summary");
      d.open = false;
    });
    if (focusBack) focusBack.focus();
  });
  let openedForPrint = [];
  window.addEventListener("beforeprint", () => {
    openedForPrint = folds.filter((d) => d.open);
    folds.forEach((d) => { d.open = true; });
  });
  window.addEventListener("afterprint", () => {
    folds.forEach((d) => { if (!openedForPrint.includes(d)) d.open = false; });
    openedForPrint = [];
  });
})();
'''

def _method_note_html() -> str:
    items = "".join(f"<li>{html.escape(note)}</li>" for note in METHOD_NOTES)
    return f'<section class="method-note" aria-label="估值分布口径"><h2>口径</h2><ul>{items}</ul></section>'


def _raw_counts_html(label: str, row: dict[str, Any]) -> str:
    counts = raw_zone_counts(row)
    parts = [
        f'<span>{html.escape(z)} <b data-raw-zone="{html.escape(z)}">{count}</b> 只</span>'
        for z, count in zip(ZONES, counts)
    ]
    parts.append(
        f'<span>计入指数（分母） <b data-raw-denom="{row["计入指数数"]}">'
        f'{row["计入指数数"]}</b> 只</span>')
    return (
        f'<details class="raw-counts" data-metric="{label}" id="raw-{label.lower()}">'
        f'<summary>{label}-TTM 五区原始只数（{html.escape(str(row["日期"]))}）</summary>'
        f'<div class="raw-counts-body" data-date="{html.escape(str(row["日期"]))}">'
        + "".join(parts) + "</div></details>"
    )


def _tail_fold_html(label: str, tail_rows: list[dict[str, Any]]) -> str:
    """尾部观察段：另存可展开，公开标出市场范围与未纳入主统计。"""
    if not tail_rows:
        return ""
    body = []
    for r in tail_rows:
        areas = "、".join(market_label(a) for a in (r.get("_areas") or [])) or "—"
        body.append(
            "<tr>"
            f"<td>{html.escape(str(r['日期']))}</td>"
            f"<td>{r['计入指数数']}</td>"
            f"<td>{html.escape(areas)}</td>"
            f"<td>{html.escape(tail_note_for(r))}</td>"
            "</tr>")
    first, last = tail_rows[0]["日期"], tail_rows[-1]["日期"]
    return (
        f'<details class="tail-fold" data-metric="{label}" id="tail-{label.lower()}">'
        f'<summary>尾部观察段（{html.escape(first)} 至 {html.escape(last)}，'
        f'{len(tail_rows)} 个交易日；未纳入全市场主统计）</summary>'
        '<p class="note">以下日期在“全市场估值分布最新统计日”之后，保留于后台完整日期轴、'
        '原始全量CSV与审计，但<strong>不进入主KPI、主标题结论、默认主图</strong>。'
        '美股、港股未参与时只按实际贡献只数记录，不前填、不复制、不补票。</p>'
        '<div class="table-wrap"><table class="tail-table"><thead><tr>'
        '<th>日期</th><th>计入指数数</th><th>参与市场</th><th>纳入状态</th>'
        '</tr></thead><tbody>' + "".join(body) + '</tbody></table></div></details>')


def _partial_history_fold_html(label: str, rows: list[dict[str, Any]]) -> str:
    """统计日之前 A/H 缺一的部分市场历史日：不进主统计/主图，保留全量CSV并明示。"""
    if not rows:
        return ""
    recent = rows[-20:]
    body = []
    for r in recent:
        areas = "、".join(market_label(a) for a in (r.get("_areas") or [])) or "—"
        body.append(
            "<tr>"
            f"<td>{html.escape(str(r['日期']))}</td>"
            f"<td>{r['计入指数数']}</td>"
            f"<td>{html.escape(areas)}</td>"
            "<td>A/H缺一，未纳入主统计/主图</td>"
            "</tr>")
    first, last = rows[0]["日期"], rows[-1]["日期"]
    return (
        f'<details class="partial-history-fold" data-metric="{label}" '
        f'id="partial-history-{label.lower()}">'
        f'<summary>主统计段内A/HK非共同日（{len(rows)} 个交易日，'
        f'{html.escape(first)} 至 {html.escape(last)}；不纳入主统计/默认主图）</summary>'
        '<p class="note">这些历史日该指标只有A股或港股单边有效样本；'
        '保留在后台完整日期轴与原始全量CSV（“纳入主统计=否”“A_H共同日=否”'
        '“主统计归类=非主统计（A/H缺一，部分市场）”），'
        '不进入主统计CSV、主KPI、主标题结论、默认主图，也不前填/补值。此处仅列最近20条，完整见原始全量CSV。</p>'
        '<div class="table-wrap"><table class="tail-table"><thead><tr>'
        '<th>日期</th><th>计入指数数</th><th>参与市场</th><th>主统计状态</th>'
        '</tr></thead><tbody>' + "".join(body) + '</tbody></table></div></details>')


def write_report(out_dir: pathlib.Path, rows_by_metric: dict[str, list[dict[str, Any]]],
                 meta: dict[str, Any], focus: str) -> None:
    labels = {"all": "全部", "low": "低估", "high": "高估", "both": "低估与高估"}
    report_date = dt.date.today().isoformat()
    _mode = meta.get("date_mode") or _vw.date_mode()
    _metric_labels = {label: label for label, _ in METRICS}

    # 主统计日：生产 meta 直接给出；最小测试夹具/旧调用回退到各指标末端（不改变数值）。
    stats_by: dict[str, str | None] = dict(meta.get("stats_day_by_metric") or {})
    if not stats_by:
        _eb = meta.get("end_by_metric") or {}
        for label, _ in METRICS:
            _r = rows_by_metric.get(label) or []
            stats_by[label] = _eb.get(label) or (_r[-1]["日期"] if _r else "")
    stats_day = meta.get("latest_stats_day")
    if stats_day is None:
        vals = [stats_by.get(label) for label, _ in METRICS]
        if all(vals) and len(set(vals)) == 1:
            stats_day = vals[0]
    stats_status = meta.get("stats_day_status") or ("unified" if stats_day else "per_metric")
    if stats_day:
        _stats_text = f"全市场估值分布最新统计日：{stats_day}"
    else:
        _by = "、".join(f"{label} {stats_by.get(label) or '无A/H股共同可用日'}"
                        for label, _ in METRICS)
        _stats_text = ("全市场估值分布最新统计日：无三指标同一可用日，按指标列示各自最新可用日（"
                       + _by + "）")

    data = {label: _chart_data(rows, main_day=str(stats_by.get(label) or ""))
            for label, rows in rows_by_metric.items()}
    metric_gaps = meta.get("metric_gaps") or []

    sections = []
    for label, _ in METRICS:
        rows = rows_by_metric.get(label) or []
        gaps_for = _metric_gaps_for(label, metric_gaps)
        gap_fold_title = _gap_fold_html(label, gaps_for)
        main_day = str(stats_by.get(label) or "")
        main_rows = [r for r in rows if main_day and is_main_stats_row(r, main_day)]
        tail_rows = [r for r in rows if not main_day or r["日期"] > main_day]
        partial_rows = [r for r in rows
                        if r not in main_rows and r not in tail_rows]
        tail_fold = _tail_fold_html(label, tail_rows)
        partial_fold = _partial_history_fold_html(label, partial_rows)
        if not rows:
            sections.append(
                f'<section class="panel" id="{label.lower()}">'
                f'<div class="panel-head"><div class="panel-title"><h2>{label}-TTM</h2>{gap_fold_title}</div></div>'
                f'<p class="note">（无数据）</p></section>')
            continue
        if not main_rows:
            sections.append(
                f'<section class="panel" id="{label.lower()}">'
                f'<div class="panel-head"><div class="panel-title"><h2>{label}-TTM 五分区占比</h2>{gap_fold_title}</div></div>'
                f'<p class="note">（全市场主统计段无数据：A股与港股在该指标无共同可用日，'
                '不硬凑统一统计日；以下仅列尾部观察段明细，不进入主KPI或主结论。）</p>'
                + tail_fold + partial_fold + '</section>')
            continue
        l = main_rows[-1]
        gap_fold = _gap_fold_html(label, gaps_for, inline=True)
        latest_pcts = display_zone_pcts(l)
        kpis = []
        for z, color, pct in zip(
                ZONES, ("#5E9476","#9DC3AC","#D6BF7E","#D9A9A2","#C17C77"), latest_pcts):
            kpis.append(f'<div class="kpi"><b><i class="sw" style="background:{color}"></i>{z}</b>'
                        f'<span data-kpi-zone="{z}">{pct}</span></div>')
        kpis.append(
            f'<div class="kpi kpi--denom"><div class="kpi-label"><b>计入指数</b>{gap_fold}</div>'
            f'<span data-kpi-denom="{l["计入指数数"]}">{l["计入指数数"]}</span></div>')
        raw_counts = _raw_counts_html(label, l)
        _areas = l.get("_areas") or []
        _us_line = ""
        if _areas:
            if "us" in _areas:
                _us_line = (f'<p class="note tail-us">主统计日参与市场：'
                            + html.escape("、".join(market_label(a) for a in _areas))
                            + '；美股当日有真实有效计入样本，已参与。</p>')
            else:
                _us_line = (f'<p class="note tail-us">主统计日参与市场：'
                            + html.escape("、".join(market_label(a) for a in _areas))
                            + '；美股当日无真实有效计入样本，未参与（不前填/不复制/不补票）。</p>')
        _main_note = (f'<p class="note main-scope">主统计段：仅含该指标当日A股与港股均有有效计入样本的交易日；'
                      f'最新统计日 {html.escape(str(l["日期"]))}（全市场估值分布最新统计日）。'
                      '主KPI、主结论与默认主图不使用其后日期，也不使用历史A/H缺一的单边日。</p>')
        _opts = (
            f'<div class="chart-opts" data-opts="{label}">'
            f'<label><input type="checkbox" data-toggle-metric="{label}" data-opt="allThree"> 仅三市场共同日</label>'
            f'<label><input type="checkbox" data-toggle-metric="{label}" data-opt="includeTail"> '
            '含尾部观察段（未纳入主统计）</label>'
            '<span class="opts-hint">仅切换显示，不重算分位/分母/占比</span></div>')
        sections.append(f'''
<section class="panel" id="{label.lower()}">
  <div class="panel-head">
    <div class="panel-title"><h2>{label}-TTM 五分区占比</h2></div>
  </div>
  <div class="kpis">{"".join(kpis)}</div>
  {_main_note}
  {_us_line}
  {raw_counts}
  <div class="chart-card">
    <div class="chart-top">
      <div class="range" data-range="{label}">
        <button data-years="0">全部</button>
        <button data-years="20" class="on">近 20 年</button>
        <button data-years="15">近 15 年</button>
        <button data-years="10">近 10 年</button>
        <button data-years="5">近 5 年</button>
      </div>
    </div>
    {_opts}
    <div class="chart-stack">
    <div class="canvas-box chart-main"><canvas id="area-{label}"></canvas><div class="tip"></div></div>
    <div class="denom-head"><span>当日计入指数（分母）</span><span class="denom-live" id="den-live-{label}">主统计日 {html.escape(str(l["日期"]))} · <b>{l["计入指数数"]}</b> / 最高 {max(r["计入指数数"] for r in main_rows)}</span></div>
    <div class="canvas-box chart-denom"><canvas id="den-{label}"></canvas></div>
    <div class="hover-line"></div>
    </div>
  </div>
  {tail_fold}
  {partial_fold}
</section>''')

    css = _CSS + _POLISH
    data_json = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    js = _JS + "\n" + _GAP_JS
    _labels = {"cn": "A股", "hk": "港股", "us": "美股"}
    _eb = dict(meta.get("latest_trading_day_by_area") or {})
    if not _eb:
        _wb0 = meta.get("window_by_area") or {}
        _eb = {a: (v[0] if v else (meta.get("data_end_by_area") or {}).get(a, ""))
               for a, v in _wb0.items()}
        _eb.update({a: d for a, d in (meta.get("data_end_by_area") or {}).items()
                    if a not in _eb})
    _ac = meta.get("counts_by_area") or {}
    _wb = meta.get("window_by_area") or {}
    _unconf = set(meta.get("target_unconfirmed") or [])
    _hero_date = " · ".join(
        _vw.area_date_fact(_labels.get(a, a), _ac[a], _eb.get(a, "—"), _wb.get(a),
                           unconfirmed=(a in _unconf), mode=_mode)
        for a in ("cn", "hk", "us") if a in _ac)
    _hero_line = (_hero_date + "；" if _hero_date else "") + _stats_text + "。"
    _report_date = dt.date.today().isoformat()
    _fb = meta.get("fallback_indices") or []
    _mg = meta.get("metric_gaps") or []
    _hs = meta.get("history_start") or {}
    _hs_gaps = _hs.get("gaps") or []
    _fb_lines = _fallback_summary_lines(_fb)
    _failures = meta.get("failures") or []
    _failure_box = ""
    if _failures:
        _failure_items = "".join(
            "<li>" + html.escape(
                f"{_labels.get(str(x.get('area') or ''), str(x.get('area') or ''))} "
                f"{x.get('code', '')} {x.get('name', '')}：{x.get('reason', '')}")
            + "</li>" for x in _failures[:80])
        _failure_box = (
            f'<details class="failure-note"><summary>取数失败与完整性（{len(_failures)} 只）</summary>'
            f'<ul>{_failure_items}</ul></details>')
    _history_box = ""
    if _hs_gaps:
        _history_items = "".join(
            "<li>" + html.escape(_history_gap_text(g)) + "</li>" for g in _hs_gaps)
        _history_box = (
            f'<details class="failure-note history-start" id="history-start">'
            f'<summary>数据起点与历史缺口（{len(_hs_gaps)} 只；最早可用日不等于上市日）</summary>'
            f'<p class="note">{html.escape(str(_hs.get("policy") or ""))}</p>'
            '<p class="note">表内首日不是任何指数的数据起点；逐指数最早可用日与上市日缺口如下。</p>'
            f'<ul>{_history_items}</ul></details>')
    # 用户可见报告不再放“口径/完整性”大段说明；方法说明保留在代码/内部文档。
    _method_html = _failure_box + _history_box
    h = f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>估值分布 {_report_date}</title><style>{css}</style></head><body>
<div class="wrap">
  <div class="hero">
    <div class="hero-main">
      <h1>估值分布</h1>
      <p>{_hero_line}</p>
    </div>
  </div>
  <div class="meta">
    <div class="card"><b>指数总数</b><span>{meta["total"]}</span></div>
    <div class="card"><b>成功取数</b><span>{meta["loaded"]}</span></div>
    <div class="card"><b>表内首日（已出分区）</b><span>{meta.get("start","—")}</span></div>
    <div class="card"><b>取数失败</b><span>{len(meta["failures"])}</span></div>
  </div>
  {_method_html}
  {"".join(sections)}
</div>
<script type="application/json" id="chart-data">{data_json}</script>
<script>{js}</script>
</body></html>'''
    _report_file = _report_path(out_dir)
    _tmp = _report_file.with_name(_report_file.name + ".tmp")
    _tmp.write_text(h, encoding="utf-8")
    _tmp.replace(_report_file)
    try:
        import number_display
        number_display.write_manifest(_report_file, "功能一")
        import birth_certificate
        birth_certificate.write(out_dir, "功能一")
    except Exception:  # noqa: BLE001
        pass

    lines = [f"# 估值分布 {dt.date.today().isoformat()}", ""]
    _area_bits = "；".join(
        _vw.area_date_fact(_labels.get(a, a), _ac.get(a, "—"), _eb[a], _wb.get(a),
                           unconfirmed=(a in _unconf), mode=_mode)
        for a in ("cn", "hk", "us") if a in _eb and a in _ac)
    lines += [
             f"- 重点：{labels.get(focus, '全部')}",
             f"- 指数总数 {meta['total']}；成功取数 {meta['loaded']}；取数失败 {len(meta['failures'])}",
             f"- 日期范围 {meta.get('start', '—')} 至 {meta.get('end', '—')}（完整日期轴，含尾部观察段）",
             (f"- {_area_bits}" if _area_bits else ""),
             (f"- {_stats_text}"),
             f"- 参数：{meta['params']}", ""]
    if stats_day:
        lines.insert(-1, f"- 主统计段：≤ {stats_day} 且该指标当日A股与港股均有有效计入样本的交易日；"
                      "主KPI/主结论/默认主图不含历史A/H缺一的单边日与统计日后日期；"
                      f"统计日后日期另列尾部观察段，未纳入全市场主统计")
    else:
        lines.insert(-1, "- 主统计段：无三指标同一可用日；按指标最新可用日分别为 " +
                      "、".join(f"{m} {stats_by.get(m) or '无A/H股共同可用日'}" for m, _ in METRICS) +
                      "；其后日期仅列尾部观察段")
    if _fb_lines:
        lines += ["- 最新数据日期取数指数（按实际日期计入）：" +
                  "；".join(_fb_lines[:80]) +
                  (f"；等 {len(_fb_lines)} 只" if len(_fb_lines) > 80 else ""), ""]
    if meta.get("failures"):
        lines += ["- 未计入指数（取数失败/超出窗口）：" + "；".join(
            f"{_labels.get(str(x.get('area') or ''), str(x.get('area') or ''))} "
            f"{x.get('code', '')} {x.get('name', '')}：{x.get('reason', '')}"
            for x in meta["failures"][:40]) +
            (f"；等 {len(meta['failures'])} 只" if len(meta["failures"]) > 40 else ""), ""]
    lines += [
        f"- 数据起点口径：表内首日 {meta.get('start', '—')} 是首个有指数进入五区的"
        "交易日，不是任何指数的数据起点；逐指数最早可用日与上市日缺口见下方清单。", ""]
    if _hs_gaps:
        lines += [f"### 数据起点与历史缺口（{len(_hs_gaps)} 只）", "",
                  f"> {_hs.get('policy', '')}", ""]
        lines += [f"- {_history_gap_text(g)}" for g in _hs_gaps] + [""]
    for label, _ in METRICS:
        rows = rows_by_metric.get(label) or []
        gaps = _metric_gaps_for(label, _mg)
        main_day = str(stats_by.get(label) or "")
        main_rows = [r for r in rows if main_day and is_main_stats_row(r, main_day)]
        tail_rows = [r for r in rows if not main_day or r["日期"] > main_day]
        partial_rows = [r for r in rows if r not in main_rows and r not in tail_rows]
        lines += [f"## {label}-TTM", ""]
        if not rows:
            lines += ["（无数据）", ""]
            if gaps:
                lines += [f"### {label} 未计入", ""]
                lines += [f"- {_gap_item_text(x)}" for x in gaps]
                lines += [""]
            continue
        if not main_rows:
            lines += [f"主统计日：无A/H股共同可用日（不硬凑统一日期）；不进入主KPI或主结论。", ""]
        else:
            latest = main_rows[-1]
            _med = latest.get("中位数")
            _med_txt = "—" if _med is None else f"{_med:.2f}"
            _which = ("全市场估值分布最新统计日" if stats_day and str(latest["日期"]) == stats_day
                      else "该指标最新可用主统计日")
            lines += [f"主统计日（{_which}）：{latest['日期']}；计入指数 {latest['计入指数数']}；"
                      f"中位 {label} {_med_txt}；"
                      f"低估 {raw_zone_counts(latest)[0]} 只（{display_zone_pcts(latest)[0]}）；"
                      f"高估 {raw_zone_counts(latest)[4]} 只（{display_zone_pcts(latest)[4]}）。", "",
                      "| 日期 | 低估 | 次低 | 中 | 次高 | 高估 | 低估只数 | 次低只数 | 中只数 | "
                      "次高只数 | 高估只数 | 计入指数数 | 中位数 |",
                      "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
            for r in main_rows[-120:]:
                _mv = r.get("中位数")
                _mvt = "—" if _mv is None else f"{_mv:.2f}"
                _disp = display_zone_pcts(r)
                _cnt = raw_zone_counts(r)
                lines.append(
                    f"| {r['日期']} | " + " | ".join(_disp) + " | "
                    + " | ".join(str(x) for x in _cnt) + f" | {r['计入指数数']} | {_mvt} |")
            lines += ["", "> 主统计段表内只列出最近120个A/H共同主统计日；完整逐日只数与占比见原始全量CSV"
                      "（distribution_*）与主统计CSV（distribution_*_main），交互图与悬浮提示见HTML报告。", ""]
        if tail_rows:
            lines += [f"### {label}-TTM 尾部观察段（未纳入全市场主统计）", "",
                      "| 日期 | 计入指数数 | A股只数 | 港股只数 | 美股只数 | 参与市场 | 纳入状态 |",
                      "|---|---:|---:|---:|---:|---|---|"]
            for r in tail_rows:
                ac = r.get("_area_counts") or {}
                lines.append(
                    f"| {r['日期']} | {r['计入指数数']} | {int(ac.get('cn', 0))} | "
                    f"{int(ac.get('hk', 0))} | {int(ac.get('us', 0))} | "
                    f"{'、'.join(market_label(a) for a in (r.get('_areas') or [])) or '—'} | "
                    f"{tail_note_for(r)} |")
            lines += ["", "> 尾部观察段保留于完整日期轴/原始全量CSV/历史清单/审计；"
                      "不进入主KPI、主标题结论、默认主图，也不重算分位/分母/占比。", ""]
        if partial_rows:
            lines += [f"### {label}-TTM 主统计段内A/HK非共同日（未纳入主统计/主图）", "",
                      f"共 {len(partial_rows)} 个交易日；以下列最近20条，完整见原始全量CSV"
                      "（纳入主统计=否、A_H共同日=否、主统计归类=非主统计（A/H缺一，部分市场））。", "",
                      "| 日期 | 计入指数数 | A股只数 | 港股只数 | 美股只数 | 参与市场 | 主统计状态 |",
                      "|---|---:|---:|---:|---:|---|---|"]
            for r in partial_rows[-20:]:
                ac = r.get("_area_counts") or {}
                lines.append(
                    f"| {r['日期']} | {r['计入指数数']} | {int(ac.get('cn', 0))} | "
                    f"{int(ac.get('hk', 0))} | {int(ac.get('us', 0))} | "
                    f"{'、'.join(market_label(a) for a in (r.get('_areas') or [])) or '—'} | "
                    "A/H缺一，未纳入主统计/主图 |")
            lines += ["", "> 这些历史日该指标只有A股或港股单边有效样本；不进主统计CSV/主KPI/默认主图，"
                      "保留完整轴与原始全量CSV，不前填/补值。", ""]
        if gaps:
            lines += [f"### {label} 未计入", ""]
            lines += [f"- {_gap_item_text(x)}" for x in gaps]
            lines += [""]
    _md = out_dir / "report.md"
    _mtmp = _md.with_name("report.md.tmp")
    _mtmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _mtmp.replace(_md)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    if argv and argv[0] in TRIGGERS:
        argv = argv[1:]
    p = argparse.ArgumentParser(description="功能一：全指数估值分布")
    p.add_argument("--codes", default="", help="调试用：逗号分隔代码；默认全量")
    p.add_argument("--limit", type=int, default=0, help="调试用：只跑前 N 只")
    p.add_argument("--out", default="", help="输出目录；默认 reports_distribution/<YYYYMMDD>")
    p.add_argument("--focus", choices=("all", "low", "high", "both"), default="",
                   help="合并入口传入的分布重点")
    p.add_argument("--workers", type=int, default=1,
                   help="并行取数线程数（默认 1；全量建议 8~16）")
    p.add_argument("--distribution-only", action="store_true", help=argparse.SUPPRESS)
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] in ALL_TRIGGERS:
        return __import__("atlas").main(raw)
    # v245：旧技能直接调用 distribution.py 时同样转到 atlas，保证功能一+功能二都输出。
    if (os.environ.get("IIA_ATLAS_CHILD") != "1"
            and not any(a in ("-h", "--help", "--distribution-only") for a in raw)):
        return __import__("atlas").main(["估值分布"])
    args = _parse_args(raw)
    AREA_TARGETS.clear()
    DIRECT_TARGET_UNCONFIRMED.clear()
    focus = args.focus or _focus_of(raw)
    try:
        u = index_universe.get_universe()
    except Exception as e:  # noqa: BLE001
        print(f"❌ 指数清单加载失败：{e}", file=sys.stderr)
        return 1
    # R-08：全市场估值分布必须校验指数池来源/三市场/合理覆盖，
    # 不完整时不生成“全市场成功”报告（仅 --codes / --limit 允许退回清单）。
    _targeted = bool(args.codes or args.limit)
    if not _targeted:
        _u_problems = index_universe.validate_full_universe(u)
        if _u_problems:
            print("❌ 指数池不完整，拒绝生成“全市场”估值分布报告：" +
                  "；".join(_u_problems), file=sys.stderr)
            return 1
    elif u.source in ("partial", "stale", "fallback"):
        print(f"⚠️ 指数池不完整（{u.source}），本次为指定代码/调试查询；"
              "结论不代表全市场。", file=sys.stderr)
    items = list(u.items)
    if args.codes:
        codes = {x.strip() for x in args.codes.split(",") if x.strip()}
        items = [it for it in items if it.code in codes or f"{it.area}:{it.code}" in codes]
        if not items:
            print("❌ --codes 没有匹配到任何指数", file=sys.stderr)
            return 2
    if args.limit:
        items = items[:args.limit]

    out_dir = pathlib.Path(args.out or (DEFAULT_OUT / f"{dt.date.today():%Y%m%d}"))
    out_dir.mkdir(parents=True, exist_ok=True)
    ds = data_source.DataSource(use_cache=True, allow_degraded=True)
    raw_ds = data_source.DataSource(use_cache=False, allow_degraded=True)
    # S1：无显式目标时逐市场做一次有限 live probe 确认实际最后交易日；
    # 假期源端返回节前日则用节前日，新交易日返回新日期则主动推进。
    for _area in sorted({it.area for it in items}):
        if (os.environ.get(f"IIA_DATA_END_{_area.upper()}")
                or os.environ.get("IIA_DATA_END")):
            continue
        _st: dict = {}
        try:
            AREA_TARGETS[_area] = etf_data.resolve_target_date(
                _area, None,
                probe=lambda a, c: etf_data.probe_market_last_trading_day(
                    a, c, ds=ds), status=_st)
            if not _st.get("confirmed", True):
                DIRECT_TARGET_UNCONFIRMED.add(_area)
        except Exception:  # noqa: BLE001
            DIRECT_TARGET_UNCONFIRMED.add(_area)
    datasets: list[tuple[Any, list[dt.date], dict[str, list[float | None]],
                         dict[str, list[bool]], dict[str, list[float | None]],
                         dict[str, Any]]] = []
    failures: list[dict[str, str]] = []
    fallback_indices: list[dict[str, Any]] = []
    metric_gaps: list[dict[str, Any]] = []
    window_by_area: dict[str, list[str]] = {}
    t0 = time.time()

    def _load(info: index_universe.IndexInfo):
        try:
            return info, load_one(info, ds, raw_ds), None
        except Exception as e:  # noqa: BLE001
            return info, None, f"{type(e).__name__}: {e}"

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        results = ex.map(_load, items)
        for i, (info, loaded, err) in enumerate(results, 1):
            if err is not None:
                failures.append({"area": info.area, "code": info.code,
                                 "name": info.name, "reason": err})
                print(f"[{i}/{len(items)}] {info.area}/{info.code} {info.name}  跳过：{err}",
                      file=sys.stderr)
                continue
            if len(loaded) == 5:
                dates, pcts, masks, values, history = loaded
            else:
                dates, pcts, masks, values = loaded
                history = {}
            # H-04：即使 load_one 被替换/缓存命中，也要再次核对数据集末日落在
            # [T,T-1,T-2]（该市场交易日历）；超窗/旧主基准/前视不得进入成功数据集。
            _end_info = _cached_end(info) or dt.date.today()
            _win_info = _vw.trading_window(info.area, _end_info, code=info.code)
            window_by_area[info.area] = [d.isoformat() for d in _win_info]
            _off = _vw.window_offset(dates[-1] if dates else None, _win_info)
            if not dates or _off is None:
                err = _window_error(dates[-1] if dates else None, _end_info, _win_info)
                failures.append({"area": info.area, "code": info.code,
                                 "name": info.name, "reason": err})
                print(f"[{i}/{len(items)}] {info.area}/{info.code} {info.name}  跳过：{err}",
                      file=sys.stderr)
                continue
            # 逐指标检查窗口内是否有有效数值；只在实际日期计入，不回填到 T。
            _pos = {d: j for j, d in enumerate(dates)}
            _last_iso = dates[-1].isoformat()
            _metric_latest: dict[str, str | None] = {}
            _metric_missing: list[str] = []
            for _label, _ in METRICS:
                _vals = values.get(_label) or []
                _seq = pcts.get(_label) or []
                _gates = masks.get(_label) or []
                _picked = None
                for _o, _day in enumerate(_win_info):
                    _j = _pos.get(_day)
                    if _j is None:
                        continue
                    _v = _vals[_j] if _j < len(_vals) else None
                    _p = _seq[_j] if _j < len(_seq) else None
                    _ok = _gates[_j] if _j < len(_gates) else False
                    if _vw.valid_number(_v) and _p is not None and _ok:
                        _picked = _day
                        break
                _latest_d, _latest_i, _latest_off = _vw.latest_valid_in_window(
                    dates, _vals, _win_info)
                _metric_latest[_label] = _latest_d.isoformat() if _latest_d else None
                if _picked is None:
                    # 互斥分类优先级：
                    # 1) 窗口内存在“有效值 + 可用分位”，却未通过分区门 → 未进入估值分区；
                    # 2) 有有效值但没有任何可用分位（如未满 100 日）→ 有有效值但无可用分位；
                    # 3) 窗口内完全无有效值 → 归入“无可用分位”，保留简短空数据原因。
                    _has_percentile = False
                    if _latest_d is None:
                        _reason_category = "no_valid_value"
                        _gap_reason = f"无可用分位（{_vw.EMPTY_REASON}）"
                        _metric_missing.append(_label)
                    else:
                        for _day in _win_info:
                            _j = _pos.get(_day)
                            if _j is None:
                                continue
                            _v = _vals[_j] if _j < len(_vals) else None
                            _p = _seq[_j] if _j < len(_seq) else None
                            if _vw.valid_number(_v) and _p is not None:
                                _has_percentile = True
                                break
                        if _has_percentile:
                            _reason_category = "not_in_zone"
                            _gap_reason = GAP_REASON_NOT_IN_ZONE
                        else:
                            _reason_category = "no_percentile"
                            _gap_reason = GAP_REASON_NO_PERCENTILE
                    metric_gaps.append({
                        "area": info.area, "code": info.code, "name": info.name,
                        "metric": _label, "target": _win_info[0].isoformat(),
                        "last_date": _last_iso, "reason": _gap_reason,
                        "reason_category": _reason_category,
                        "latest_valid_date": (_latest_d.isoformat() if _latest_d else None),
                    })
            _metric_earlier = [
                _label for _label in _metric_latest
                if _metric_latest.get(_label) not in (None, _last_iso)]
            if _off > 0 or _metric_missing or _metric_earlier:
                fallback_indices.append({
                    "area": info.area, "code": info.code, "name": info.name,
                    "target": _win_info[0].isoformat(),
                    "last_date": _last_iso, "offset": _off,
                    "label": (_vw.FALLBACK_LABELS[_off] if _off < len(_vw.FALLBACK_LABELS)
                              else f"T-{_off}"),
                    "metric_dates": dict(_metric_latest),
                    "metrics_earlier": _metric_earlier,
                    "metrics_missing": _metric_missing,
                })
            datasets.append((info, dates, pcts, masks, values, history))
            print(f"[{i}/{len(items)}] {info.area}/{info.code} {info.name}")

    # 港股相关必须全量进入估值分布；此处只校验，不做筛选。
    hk_related = [it for it in items if index_universe.is_hk_related(it)]
    hk_missing = [it for it in hk_related
                  if not any(x.code == it.code and x.area == it.area for x, *_ in datasets)]
    if hk_missing:
        print(f"⚠️ 港股相关指数缺失 {len(hk_missing)} 只：" +
              "、".join(f"{x.area}:{x.code}" for x in hk_missing[:8]), file=sys.stderr)
    else:
        print(f"港股相关覆盖：{len(hk_related)}/{len(hk_related)}")
    # 后台完整日期轴：取本次成功加载指数中实际有有效计票（有效分位且已取得
    # 进入分区资格，分母>0）的交易日并集，升序去重；不再使用 000001/A股优先
    # 回退链，也不跨市场补自然人日或补票。每个日期同时保存 A/港/美贡献只数。
    counts: dict[str, dict[dt.date, list[int]]] = {}
    counts_by_area: dict[str, dict[dt.date, dict[str, list[int]]]] = {}
    medians: dict[str, dict[dt.date, list[float]]] = {}
    for info, dates, pcts, masks, values, *_rest in datasets:
        add_counts(counts, dates, pcts, masks, by_area=counts_by_area, area=info.area)
        add_medians(medians, dates, values, pcts, masks)
    date_axis = full_date_axis(counts)
    axis_source = AXIS_SOURCE_VALID_VOTES
    rows_by_metric = {
        label: build_rows(counts.get(label, {}), medians.get(label))
        for label, _ in METRICS
    }
    if not any(rows_by_metric.values()):
        print("❌ 没有任何有效数据，未输出报告。", file=sys.stderr)
        AREA_TARGETS.clear()
        DIRECT_TARGET_UNCONFIRMED.clear()
        return 1
    # v122 的 95% 尾部裁剪与三指标最小末日对齐均已停用：每个实际交易日保留原始
    # 计数，PE/PB/PS 各自保留自己的末端，不因另一指标分母低或更新慢而删行。
    end_by_metric = {
        label: (rows_by_metric[label][-1]["日期"] if rows_by_metric[label] else "")
        for label, _ in METRICS
    }
    final_end = max((d for d in end_by_metric.values() if d), default="")
    stats = compute_stats_days(counts_by_area)
    attach_market_metadata(rows_by_metric, counts_by_area, stats)
    latest_stats_day = stats.get("latest_stats_day")
    stats_day_by_metric = stats.get("stats_day_by_metric") or {}
    stats_day_status = stats.get("stats_day_status")
    latest_trading_day_by_area = {
        a: (w[0] if w else "") for a, w in window_by_area.items() if w}
    date_mode = _vw.date_mode()

    all_dates = [r["日期"] for rows in rows_by_metric.values() for r in rows]
    raw_area_end: dict[str, str] = {}
    area_count: dict[str, int] = {}
    for info in items:
        area_count[info.area] = area_count.get(info.area, 0) + 1
    for info, dates, _pcts_, _masks_, _values_, *_rest in datasets:
        if dates:
            raw_area_end[info.area] = max(raw_area_end.get(info.area, ""), str(dates[-1]))
    # data_end_by_area 只作“最新数据日期”的逐市场较早者摘要，供完整性诊断；
    # 页头与主统计不使用它。真正统计日由 compute_stats_days 按 A/H 有效计入样本复算。
    area_end: dict[str, str] = {}
    for info, dates, _pcts_, _masks_, _values_, *_rest in datasets:
        if not dates:
            continue
        _last = dates[-1].isoformat()
        area_end[info.area] = min(area_end.get(info.area, _last), _last)
    _unconf = _unconfirmed_areas()
    history_start = _history_start_facts(datasets)
    meta = {
        "total": len(items), "loaded": len(items) - len(failures),
        "failures": failures, "start": min(all_dates) if all_dates else "",
        "end": max(all_dates) if all_dates else "",
        "end_by_metric": end_by_metric,
        "latest_stats_day": latest_stats_day,
        "stats_day_by_metric": dict(stats_day_by_metric),
        "stats_day_status": stats_day_status,
        "latest_trading_day_by_area": latest_trading_day_by_area,
        "date_mode": date_mode,
        "date_axis_source": axis_source,
        "date_axis_policy": DATE_AXIS_POLICY,
        "market_scope": MARKET_SCOPE,
        "tail_policy": TAIL_POLICY,
        "primary_baseline_ok": False,
        "primary_index_used_for_axis": False,
        "params": {"window": percentile.WINDOW,
                   "bins": [0, 20, 35, 65, 80, 100],
                   "equal_weight": True, "market_scope": MARKET_SCOPE,
                   "tail_policy": TAIL_POLICY},
        "version": (BASE / "VERSION").read_text(encoding="utf-8").strip()
                   if (BASE / "VERSION").is_file() else "—",
        "data_end_by_area": area_end,
        "raw_data_end_by_area": raw_area_end,
        "window_by_area": window_by_area,
        "fallback_indices": fallback_indices,
        "metric_gaps": metric_gaps,
        "counts_by_area": area_count,
        "target_unconfirmed": _unconf,
        "target_confirmed": not _unconf,
        "history_start": history_start,
    }
    # 数字血缘清单：记录最新日每只指数的分位与落区，供独立审计核对分母/五区。
    # 报告 CSV 的每个占比都可以回到这里的 index 级原始数字。
    end_date = final_end
    manifest_indices = []
    for info, dates, pcts, masks, values, *_rest in datasets:
        item = {"area": info.area, "code": info.code, "name": info.name,
                "metrics": {}}
        for label, _ in METRICS:
            metric_end = end_by_metric.get(label) or ""
            if not metric_end:
                continue
            seq, gate = pcts.get(label) or [], masks.get(label) or []
            for d, p, ok in zip(dates, seq, gate):
                if d.isoformat() == metric_end and p is not None and ok:
                    x = float(p) * 100.0
                    zone = 1 if x <= 20 else 2 if x <= 35 else 3 if x <= 65 else 4 if x <= 80 else 5
                    item["metrics"][label] = {"date": d.isoformat(),
                                              "pct": round(x, 6), "zone": zone}
        manifest_indices.append(item)
    manifest = {
        "feature": "功能一",
        "build_id": os.environ.get("IIA_BUILD_ID", ""),
        "generated_at": f"{end_date}T00:00:00",
        "generated_at_note": "deterministic data-date timestamp; actual build time in build_info.json",
        "date": end_date,
        "end_by_metric": end_by_metric,
        "latest_stats_day": latest_stats_day,
        "stats_day_by_metric": dict(stats_day_by_metric),
        "stats_day_status": stats_day_status,
        "latest_trading_day_by_area": latest_trading_day_by_area,
        "date_mode": date_mode,
        "market_scope": MARKET_SCOPE,
        "date_axis_source": axis_source,
        "date_axis_policy": DATE_AXIS_POLICY,
        "tail_policy": TAIL_POLICY,
        "data_end_by_area": area_end,
        "raw_data_end_by_area": raw_area_end,
        "counts_by_area": area_count,
        "target_unconfirmed": _unconf,
        "target_confirmed": not _unconf,
        "history_start": history_start,
        "total": meta["total"], "loaded": meta["loaded"],
        "failures": meta["failures"],
        "window_by_area": window_by_area,
        "fallback_indices": fallback_indices,
        "metric_gaps": metric_gaps,
        "metrics": {
            label: {
                "date": (rows_by_metric[label][-1]["日期"]
                         if rows_by_metric[label] else None),
                "counts": (list(raw_zone_counts(rows_by_metric[label][-1]))
                           if rows_by_metric[label] else []),
                "denom": (rows_by_metric[label][-1]["计入指数数"]
                          if rows_by_metric[label] else 0),
                "zones": [round(rows_by_metric[label][-1][z], 6)
                          for z in ZONES] if rows_by_metric[label] else [],
                "median": rows_by_metric[label][-1].get("中位数") if rows_by_metric[label] else None,
                "median_pct": rows_by_metric[label][-1].get("中位分位") if rows_by_metric[label] else None,
            }
            for label, _ in METRICS
        },
        "main_metrics": {
            label: _metric_snapshot(
                (next((r for r in rows_by_metric[label]
                       if r["日期"] == stats_day_by_metric.get(label)), None)
                 if stats_day_by_metric.get(label) else None))
            for label, _ in METRICS
        },
        "tail_dates_by_metric": {
            label: [r["日期"] for r in rows_by_metric[label]
                    if r.get("_tail_stats")]
            for label, _ in METRICS
        },
        "indices": manifest_indices,
    }
    manifest_path = out_dir / "number_manifest.json"
    manifest_text = json.dumps(manifest, ensure_ascii=False, indent=1)
    manifest_path.write_text(manifest_text, encoding="utf-8", newline="\n")
    build_info = {
        "build_id": os.environ.get("IIA_BUILD_ID", ""),
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "number_manifest_sha256": hashlib.sha256(manifest_text.encode("utf-8")).hexdigest(),
        "target_unconfirmed": _unconf,
        "target_confirmed": not _unconf,
    }
    (out_dir / "build_info.json").write_text(
        json.dumps(build_info, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")

    # 全历史逐日计数清单：CSV 每一行都能回链到生成时的 5 区原始计数，
    # 而不只是校验“占比合计 100%”。
    history = {}
    for label, _ in METRICS:
        hist = []
        for row in rows_by_metric[label]:
            d = dt.date.fromisoformat(row["日期"])
            arr = (counts.get(label) or {}).get(d) or [0, 0, 0, 0, 0]
            hist.append({"date": row["日期"], "denom": sum(arr), "zones": list(arr),
                         "median": row.get("中位数"), "median_pct": row.get("中位分位"),
                         "area_counts": dict(row.get("_area_counts") or {}),
                         "areas": list(row.get("_areas") or []),
                         "all_three_markets": bool(row.get("_all_three_markets")),
                         "partial_markets": bool(row.get("_partial_markets")),
                         "a_h_two_markets": bool(row.get("_a_h_two_markets")),
                         "in_main_stats": bool(row.get("_in_main_stats")),
                         "main_relation": str(row.get("_main_relation") or ""),
                         "tail_stats": bool(row.get("_tail_stats"))})
        history[label] = hist
    (out_dir / "history_manifest.json").write_text(
        json.dumps({"feature": "功能一", "date": end_date,
                    "end_by_metric": end_by_metric,
                    "latest_stats_day": latest_stats_day,
                    "stats_day_by_metric": dict(stats_day_by_metric),
                    "stats_day_status": stats_day_status,
                    "latest_trading_day_by_area": latest_trading_day_by_area,
                    "date_mode": date_mode,
                    "axis_source": axis_source, "market_scope": MARKET_SCOPE,
                    "date_axis_policy": DATE_AXIS_POLICY,
                    "tail_policy": TAIL_POLICY,
                    "history_start": history_start, "history": history},
                   ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8", newline="\n")

    # 主统计 manifest / 主统计CSV：与原始全量CSV、history 清单分工。
    # 原始全量：全部实际交易日（含尾部观察段，不暗删）；主统计：仅到统计日，供KPI/主图。
    main_manifest = {
        "schema": "iia-distribution-main-stats/1",
        "feature": "功能一",
        "date_mode": date_mode,
        "latest_trading_day_by_area": latest_trading_day_by_area,
        "latest_stats_day": latest_stats_day,
        "stats_day_by_metric": dict(stats_day_by_metric),
        "stats_day_status": stats_day_status,
        "definition": ("A股和港股在当日对PE/PB/PS都有至少一个有效计入样本（当日有效分位"
                       "且已取得进入分区资格，分母>0）的最近一个共同交易日；美股仅1只，"
                       "不作为决定门槛，当日有真实有效计入样本才参与，无则标未参与，"
                       "不前填/不复制/不补票。三指标无同一可用日时按指标分别取最新可用日。"),
        "main_metrics": manifest["main_metrics"],
        "excluded_tail_dates_by_metric": manifest["tail_dates_by_metric"],
        "excluded_partial_history_dates_by_metric": {
            label: [r["日期"] for r in rows_by_metric[label]
                    if str(r.get("_main_relation") or "") == "before_stats_day_missing_a_or_hk"]
            for label, _ in METRICS
        },
        "source": {"full_csv": "distribution_<metric>.csv（原始全量，含尾部）",
                   "full_history": "history_manifest.json（原始全量，含尾部）",
                   "main_csv": "distribution_<metric>_main.csv（仅主统计段）"},
        "note": ("主KPI、主标题结论、默认主图只到 latest_stats_day；其后日期保留在"
                 "原始全量CSV/history/审计与报告尾部观察段，未纳入全市场主统计。"),
    }
    _main_manifest_path = out_dir / "distribution_main_manifest.json"
    try:
        if _main_manifest_path.exists():
            _main_manifest_path.chmod(0o666)
    except OSError:
        pass
    _main_manifest_path.write_text(
        json.dumps(main_manifest, ensure_ascii=False, indent=1),
        encoding="utf-8", newline="\n")

    # v464：冻结分布 oracle 所需的全指数原始估值序列（分位计算前，含1992起/缺失 null）。
    try:
        import distribution_oracle as _DO
        if out_dir.resolve() == (BASE / "reports_distribution" / out_dir.name).resolve():
            _oi = _DO.build_inputs(
                datasets, axis_source=AXIS_SOURCE_VALID_VOTES, date_axis=date_axis,
                universe=items, failures=failures, final_end=final_end,
                end_by_metric=end_by_metric,
                meta={"params": meta.get("params") or {},
                      "latest_stats_day": latest_stats_day,
                      "stats_day_by_metric": stats_day_by_metric,
                      "stats_day_status": stats_day_status})
            _DO.write_inputs(out_dir / _DO.INPUTS_FILENAME, _oi)
    except Exception as _do_exc:  # noqa: BLE001
        print(f"⚠️ 分布 oracle 输入冻结失败：{type(_do_exc).__name__}: {_do_exc}", file=sys.stderr)

    for label, _ in METRICS:
        write_csv(out_dir / f"distribution_{label}.csv", rows_by_metric[label])
        main_rows = [r for r in rows_by_metric[label] if r.get("_in_main_stats")]
        write_csv(out_dir / f"distribution_{label}_main.csv", main_rows)
    write_report(out_dir, rows_by_metric, meta, focus)
    (out_dir / "failures.json").write_text(
        __import__("json").dumps(failures, ensure_ascii=False, indent=1), encoding="utf-8")
    elapsed = time.time() - t0
    print(f"\n完成：{len(items)} 只，成功 {meta['loaded']}，失败 {len(failures)}；"
          f"用时 {elapsed:.0f}s")
    print(f"报告：{_report_path(out_dir)}（另见 report.md / distribution_PE/PB/PS.csv、"
          "主统计CSV distribution_*_main.csv、manifest 与审计）")
    AREA_TARGETS.clear()
    DIRECT_TARGET_UNCONFIRMED.clear()
    return 0


def _cli() -> int:
    """命令行入口壳（v385）：开始前与结束（成功或异常）后各清理一次；atlas 内部子进程由 atlas 统一清理。"""
    import iia_cleanup
    return iia_cleanup.run_guarded_cli("distribution", main)


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(_cli())
