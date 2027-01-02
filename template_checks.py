#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""模板/展示回归检查：CSS、KPI 结构、tooltip 版式、禁用文案与隐藏区块。

这些检查不属于数据封签：数据封签只核对数值、日期、计数、claims、回执与
受审字节哈希（附录 D.4.12 / E.3.11）。本模块只在改模板/改代码和发布前
由测试调用，不进入每份报告的日常审计。
"""
from __future__ import annotations

import re
from typing import Any


def _check(checks: list[dict[str, Any]], cid: str, ok: bool, **extra: Any) -> None:
    item: dict[str, Any] = {"id": cid, "ok": bool(ok)}
    item.update(extra)
    checks.append(item)


def audit_distribution_presentation(dist_html: str, md: str = "") -> list[dict[str, Any]]:
    """核对估值分布模板的展示契约；不参与数据 seal 判定。"""
    checks: list[dict[str, Any]] = []

    def add(cid: str, ok: bool, **extra: Any) -> None:
        _check(checks, cid, ok, **extra)

    kpi_bad: list[str] = []
    for label in ("PE", "PB", "PS"):
        ms = re.search(
            rf'<section[^>]*id=["\']{label.lower()}["\'][^>]*>(.*?)</section>',
            dist_html, re.S)
        sec = ms.group(1) if ms else ""
        if not sec:
            continue
        if len(re.findall(r'<div class="kpi(?: kpi--denom)?">', sec)) != 6:
            kpi_bad.append(f"{label} KPI 不是六格（五区+计入指数）")
        if ".kpis .kpi{display:flex!important;flex-direction:row!important;align-items:baseline!important;" not in dist_html:
            kpi_bad.append(f"{label} KPI 不是标签+数值同一行（缺 inline row CSS）")
        if ".kpis{display:grid!important;grid-template-columns:repeat(6,minmax(0,1fr))!important;" not in dist_html:
            kpi_bad.append(f"{label} KPI 桌面不是六列一行 grid")
        if "font-size:16px!important" not in dist_html:
            kpi_bad.append(f"{label} KPI 百分比未使用缩小字号")
    add("distribution.presentation.kpi_layout", not kpi_bad,
        **({"bad": kpi_bad[:10]} if kpi_bad else {}))

    panel_bad: list[str] = []
    for label in ("PE", "PB", "PS"):
        ms = re.search(
            rf'<section[^>]*id=["\']{label.lower()}["\'][^>]*>(.*?)</section>',
            dist_html, re.S)
        sec = ms.group(1) if ms else ""
        if not sec:
            continue
        if (f'id="den-live-{label}"' not in sec
                or f'id="den-{label}"' not in sec
                or 'class="canvas-box chart-denom"' not in sec):
            panel_bad.append(f"{label} 缺少分母只数联动图（denom live/canvas）")
        if any(x in sec for x in ("data-raw-zone", "data-raw-denom", "raw-counts",
                                   "五区原始只数")):
            panel_bad.append(f"{label} 仍显示原始只数面板（只删原始只数面板；分母联动图保留）")
    add("distribution.presentation.denom_panel", not panel_bad,
        **({"bad": panel_bad[:10]} if panel_bad else {}))

    mm = re.search(
        r'<section[^>]*class="[^"]*method-note[^"]*"[^>]*>(.*?)</section>',
        dist_html, re.S)
    html_method = re.sub(r"\s+", " ", mm.group(1)).strip() if mm else ""
    md_method = md.split("## PE-TTM", 1)[0]
    method_bad: list[str] = []
    if mm:
        method_bad.append("HTML 仍含“口径”方法说明块")
    if "## 口径" in md:
        method_bad.append("Markdown 仍含“## 口径”方法说明")
    if "完整性：成功取数" in dist_html or "完整性：成功取数" in md:
        method_bad.append("HTML/MD 仍含“完整性：成功取数…”整段")
    if "生命周期口径" in dist_html or "生命周期口径" in md:
        method_bad.append("HTML/MD 仍含“生命周期口径…”整段")
    for term in ("口径", "完整性", "生命周期", "主统计段", "主统计日", "主KPI",
                 "尾部观察段", "非主统计", "主统计截止日", "指标最新计票日",
                 "专家提醒", "注：", "说明：", "提示："):
        if term in dist_html or term in md:
            method_bad.append(f"用户可见HTML/MD仍含禁用文字：{term}")
    add("distribution.method.removed_from_report", not method_bad,
        **({"bad": method_bad[:10]} if method_bad else {
            "html_absent": True, "markdown_absent": True,
            "scope": "method notes kept in code/internal docs; not required in user report",
        }))

    block_bad: list[str] = []
    for label in ("PE", "PB", "PS"):
        if f'class="tail-fold" data-metric="{label}"' in dist_html:
            block_bad.append(f"{label} 仍含统计日之后旧区块")
        if f'class="partial-history-fold" data-metric="{label}"' in dist_html:
            block_bad.append(f"{label} 仍含非共同日区块")
    for term in ("tail-fold", "partial-history-fold"):
        if term in md:
            block_bad.append(f"Markdown 仍含{term}")
    add("distribution.hidden_blocks_absent", not block_bad,
        **({"bad": block_bad[:10]} if block_bad else {"hidden_blocks": 0}))

    mt = re.search(r"function showTip\(.*?function axisLineX", dist_html, re.S)
    tiptext = mt.group(0) if mt else ""
    tip_bad: list[str] = []
    for need in ("d.dates[i]", "d.denom[i]", "d.bands.map", "d.median", "d.median_pct",
                 "const cnt=", "tip-n", "tip-grid"):
        if need not in tiptext:
            tip_bad.append("tooltip 缺少必要内容 " + need)
    for no in ("area_counts", "市场只数"):
        if no in tiptext:
            tip_bad.append("tooltip 仍含 " + no)
    for css_decl in ("width:max-content", "max-width:calc(100vw - 24px)",
                     "display:grid;grid-template-columns:1fr 1fr",
                     "gap:4px 14px", "grid-column:1/-1",
                     "font-variant-numeric:tabular-nums"):
        if css_decl not in dist_html:
            tip_bad.append("tooltip 版式缺少 " + css_decl)
    for old_css in ("display:flex;flex-wrap:wrap", "gap:3px 10px"):
        if old_css in dist_html:
            tip_bad.append("tooltip 仍含旧的随宽度换行布局 " + old_css)
    add("distribution.tooltip.clean", not tip_bad,
        **({"bad": tip_bad[:10]} if tip_bad else {"tooltip": "date+denom/bands+counts/median"}))
    return checks
