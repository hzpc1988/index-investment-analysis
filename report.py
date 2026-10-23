#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑤ 报告层：单文件 HTML（自包含，图表内联，离线可开）

口径来源：架构论证方案.md §六（交付形态）、§3.14（覆盖度）、§3.13（输出指标）

**版面（v93 改版）：页头 + 必读声明 + 五章；章内小节按 1.1 / 2.1 … 编号**：

| 段 | 内容 | 关键要求 |
|---|---|---|
| 0 页头 | 指数全称 + 代码 + 最新交易日 + 最新分位 + 分区 | 一眼看到"现在什么位置" |
| 必读声明 | 数据源 / 截止日 / 扩张窗口口径 / 三项固定声明 | 页头下方，**不可折叠、不可省略** |
| 2 编制方案 | 6 行表 + 成分股清单折叠 | 基准日/基点人工补录 + 来源 + 日期 |
| 3 跟踪基金 | 代码/名称/规模/费率/跟踪误差/是否 ETF | 按规模降序；空缺留 `—` 不猜 |
| 4 最新分位买入区间 | `20% → [19%, 21%]`，落窗交易日数 + 持有 1~12 季指标表 | 独立样本 < 30 打降级标 |
| 5 五档 × 12 期主表 | 3 指标 × 5 区 × 12 期 × 均值/中位 = 360 格 | **唯一一张大表，不拆不复制** |
| 6 归因 | PE/PB/PS 三套并列，除数项单独成行 | 残差 >2% 自动报警 |
| 7 相关性与财务分位 | 四频率相关性表 + 三指标分位图与环比 | 水平值不报显著性 |

**失败降级**（§六）：任一段数据缺失 → 该段显示「数据不足 + 原因」，其余段照常输出，
**不整份失败**。

**三项固定声明不可省略**（§六 段1 / config.DECLARATIONS）。另外 Q32 要求的
「残差数学闭合」标注、Q28 要求的「mc 不得作收益参考」警示，也都在本层强制输出。
"""

from __future__ import annotations

import datetime as dt
import html
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import config
from stats.attribution import AttributionSet, closure_note, self_check as attr_self_check
from stats.correlation import CorrCell
import stats.fundamentals as fund_mod
from stats.fundamentals import FinSummary, QuarterPoint
from stats.stats_hold import EPISODE_GAP_DAYS, IndicatorBlock, MIN_INDEPENDENT_N

# ---------------------------------------------------------------- 转义与格式

def esc(x: Any) -> str:
    return html.escape("" if x is None else str(x))


def pct(x: float | None, digits: int = 2, *, signed: bool = False,
        already: bool = False) -> str:
    """小数 → 百分比字符串。None → `—`（**不写 0，0 会被读成"刚好为零"**）。

    `already=True` 表示入参**已经是百分数**（如 `qoq_change()` 返回的 `g`，
    在 `stats/fundamentals.py` 里已经 `× 100.0`），此时不再乘 100。

    v55 及以前 `report.py` 对财务环比调 `pct()` 时不加此参数，导致
    净利润环比 −4.03% 被显示成 **−403.08%**（二次乘 100）。此参数即为该
    缺陷的修复：**乘 100 的责任只在一个地方**——由产出方（`qoq_change`）
    承担，展示方只负责格式化。
    """
    if x is None:
        return "—"
    v = x if already else x * 100
    sign = "+" if signed and v > 0 else ""
    return f"{sign}{v:.{digits}f}%"


def num(x: float | None, digits: int = 2, *, signed: bool = False) -> str:
    if x is None:
        return "—"
    sign = "+" if signed and x > 0 else ""
    return f"{sign}{x:.{digits}f}"


def ratio(x: float | None) -> str:
    return "—" if x is None else f"{x:.3f}"


def ratio_pct(x: float | None) -> str:
    """分位值（0~1）→ 显示为百分比。"""
    return "—" if x is None else f"{x * 100:.1f}%"


# ---------------------------------------------------------------- 样式

CSS = """
:root{
  --bg:#0f1419; --card:#171d24; --card2:#1e252e; --bd:#2a333e;
  --fg:#e6edf3; --fg2:#9aa8b8; --fg3:#6b7885;
  --acc:#4aa8ff; --up:#ff5c5c; --dn:#26c281; --warn:#ffb020; --err:#ff4d4f;
  --low:#1b6b3a; --low2:#2a8a4e; --mid:#4a5568; --high2:#a3522a; --high:#8b1e1e;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);
 font:14px/1.65 -apple-system,"PingFang SC","Microsoft YaHei",system-ui,sans-serif}
.wrap{max-width:1440px;margin:0 auto;padding:0 24px 80px}
h1,h2,h3{margin:0;font-weight:600}
h2{font-size:20px;margin:0 0 4px}
h3{font-size:15px;color:var(--fg2);margin:20px 0 8px}
section{margin:28px 0}
.card{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:20px 22px}
.sub{color:var(--fg2);font-size:13px}
.mono{font-variant-numeric:tabular-nums;font-feature-settings:"tnum"}
.sec-head{display:flex;align-items:baseline;gap:12px;margin-bottom:14px;
 border-bottom:1px solid var(--bd);padding-bottom:12px}
.sec-no{color:var(--acc);font-size:13px;font-weight:600;letter-spacing:.08em}
.tag{display:inline-block;padding:1px 8px;border-radius:20px;font-size:12px;
 background:var(--card2);border:1px solid var(--bd);color:var(--fg2)}
.tag.warn{color:var(--warn);border-color:#5a4415;background:#221b0c}
.tag.err{color:var(--err);border-color:#5a1e1e;background:#220f0f}
.tag.ok{color:var(--dn);border-color:#1a4d35;background:#0d2119}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:7px 10px;text-align:right;border-bottom:1px solid var(--bd);
 white-space:nowrap;font-variant-numeric:tabular-nums}
th{color:var(--fg2);font-weight:500;font-size:12px;background:var(--card2);
 position:sticky;top:0;z-index:2}
td:first-child,th:first-child{text-align:left}
tbody tr:hover{background:#1b222b}
.degraded{color:var(--warn)}
/* 有效N<10 的整行数字置灰：不是「不确定」，是「这行只描述那一段行情」 */
.lowN{color:var(--fg3);opacity:.75}
.na{color:var(--fg3)}
.headline{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:16px}
.kpi{background:var(--card2);border:1px solid var(--bd);border-radius:8px;padding:14px 16px}
.kpi .k{color:var(--fg2);font-size:12px;margin-bottom:6px}
.kpi .v{font-size:26px;font-weight:600;font-variant-numeric:tabular-nums}
.banner{border-radius:10px;padding:16px 20px;border:1px solid}
.banner.decl{background:#1a1508;border-color:#6b5410}
.banner.miss{background:#1a1010;border-color:#6b2020}
.banner.info{background:#0d1a26;border-color:#1e4d6b}
.banner ol,.banner ul{margin:6px 0 0;padding-left:22px}
.banner li{margin:4px 0}
.zone-低区{background:var(--low)}.zone-次低区{background:var(--low2)}
.zone-中区{background:var(--mid)}.zone-次高区{background:var(--high2)}
.zone-高区{background:var(--high)}
.zonechip{display:inline-block;padding:2px 12px;border-radius:20px;font-size:13px;color:#fff}
.scroll{overflow:auto;max-height:520px;border:1px solid var(--bd);border-radius:8px;
 /* 右侧渐隐：表格比容器宽时，边缘的列看起来是「淡出」而不是「被切断」。
    18 列的归因表在 1280px 下宽 1690px，溢出 460px，而 overflow:auto
    **默认没有任何视觉提示**——读者看到「2007(242, 48.9%)」后面断了，
    会以为数据本身不完整。v31 实测确认溢出表有 9 张，全部靠这条提示。
    用 background 两层：外层做 18px 渐隐条，内层盖住其余部分。 */
 background:
  linear-gradient(to left, var(--bg) 0, transparent 18px) right center/18px 100% no-repeat,
  linear-gradient(var(--card), var(--card))};
.scroll table{font-size:12px}
/* 表头吸顶：纵向滚动到底部时仍知道哪一列是什么 */
.scroll thead th{position:sticky;top:0;z-index:2;background:var(--card2)}
.scroll th,.scroll td{padding:5px 8px}
details{border:1px solid var(--bd);border-radius:8px;padding:10px 14px;
 background:var(--card2);margin:12px 0}
summary{cursor:pointer;color:var(--fg2);font-size:13px}
.foot{color:var(--fg3);font-size:12px;margin-top:40px;border-top:1px solid var(--bd);
 padding-top:16px}
.warnrow td{background:#20160a}
.errtext{color:var(--err)}
.oktext{color:var(--dn)}
.bar{height:8px;background:var(--card2);border-radius:4px;overflow:hidden;margin-top:8px}
.bar>i{display:block;height:100%;background:var(--acc)}
.kpi.metric .v{font-size:30px}
.kpi.metric .line{color:var(--fg2);font-size:13px;margin-top:6px;display:flex;gap:8px;align-items:center}
.chart{background:var(--card2);border:1px solid var(--bd);border-radius:10px;
 padding:12px 14px;margin:12px 0;overflow:auto}
.chart .cap{color:var(--fg2);font-size:12px;margin-bottom:6px}
.chart svg{display:block;width:100%;height:auto;min-width:720px}
.legend{display:flex;gap:18px;color:var(--fg2);font-size:12px;margin:4px 0 0}
.legend i{display:inline-block;width:14px;height:3px;vertical-align:middle;margin-right:5px}
"""


def _zone_chip(zone: str) -> str:
    return f'<span class="zonechip zone-{esc(zone)}">{esc(zone)}</span>'


def _section(no: str, title: str, body: str, extra: str = "") -> str:
    return (f'<section><div class="sec-head"><span class="sec-no">{esc(no)}</span>'
            f'<h2>{esc(title)}</h2>{extra}</div>{body}</section>')


def _missing(reason: str, title: str = "数据不足") -> str:
    """§六 失败降级：该段显示「数据不足 + 原因」，其余段照常输出。"""
    return (f'<div class="banner miss"><strong>{esc(title)}</strong><br>'
            f'<span class="sub">{esc(reason)}</span></div>')


# ---------------------------------------------------------------- 报告数据

@dataclass
class ReportData:
    """报告所需的全部输入。任一项为 None/空 → 对应段落降级，不影响其他段。"""

    # 段 0
    code: str = ""
    name: str = ""
    full_name: str = ""
    area: str = "cn"
    latest_date: dt.date | None = None
    latest_pct: dict[str, float | None] = field(default_factory=dict)   # {"PE":0.2,...}
    latest_zone: dict[str, str] = field(default_factory=dict)
    #: 最新估值**绝对值**（PE/PB/PS 倍数、DYR 百分数）。v79 新增：
    #: 行业复核指出报告只有分位、没有绝对值，读者无法换算成估值/价格触发线。
    latest_value: dict[str, float | None] = field(default_factory=dict)
    #: v80：缓存血缘/校验状态（precompute.cache_status）
    cache_status: list[str] = field(default_factory=list)
    #: v80：分位带对应的历史估值区间 {"PE": (min,max)}
    buy_value_range: dict[str, tuple[float | None, float | None]] = field(default_factory=dict)
    #: v81：最新指数点位；用于「分位带 → 点位区间」的短期近似
    latest_cp: float | None = None
    #: v81：分位带对应的点位区间 {"PE": (lo,hi)}（假设盈利不变）
    buy_price_range: dict[str, tuple[float, float]] = field(default_factory=dict)
    #: v84：指标适用性裁决（金融指数 PS 不可比等）；进必读声明披露
    metric_notes: list[str] = field(default_factory=list)
    #: v93：中证指数官网补录的编制方案字段（基准日/基点/全称/简介）
    scheme_extra: dict[str, Any] = field(default_factory=dict)
    #: v93：3.1 叠加图数据（日期 / 指数点位 / 各指标分位序列）
    chart_dates: list[dt.date] = field(default_factory=list)
    chart_cp: list[float] = field(default_factory=list)
    chart_pct: dict[str, list[float | None]] = field(default_factory=dict)

    # 段 1
    data_through: dt.date | None = None
    #: 财务实际用的报表类型（non_financial / hybrid …）。报告写明，便于读者复现取数。
    fs_table_type: str = ""
    token_status: dict[str, Any] = field(default_factory=dict)
    degraded_note: str = ""
    missing_sections: list[tuple[str, str]] = field(default_factory=list)
    synthetic: bool = False
    backend: str = ""

    # 段 2
    meta: dict[str, Any] = field(default_factory=dict)
    #: 指数清单命中项（`index_universe.IndexInfo`）。编制方案表里「发布日/加权方式/
    #: 调样频率/指数系列/编制机构」这 5 项 `/api/{area}/index/meta` 不给，
    #: 但清单接口给。v32 及之前这 4 行全是「—」，白白丢掉手上已有的数据。
    universe: Any = None
    manual_base: dict[str, str] = field(default_factory=dict)  # 人工补录：基准日/基点
    constituents: list[dict[str, Any]] = field(default_factory=list)

    # 段 3
    funds: list[dict[str, Any]] = field(default_factory=list)
    funds_note: str = ""
    #: 方案要求、而接口没返回的基金字段（E38）—— 报告要写「接口无此字段」
    funds_missing: list[str] = field(default_factory=list)
    #: 接口实际返回的字段名，供读者核对
    funds_fields: list[str] = field(default_factory=list)

    # 段 4 / 5
    buy_window: dict[str, tuple[float, float]] = field(default_factory=dict)
    buy_window_hits: dict[str, int] = field(default_factory=dict)
    window_blocks: dict[tuple[str, int], IndicatorBlock] = field(default_factory=dict)
    matrix: dict[tuple[str, int, str], IndicatorBlock] = field(default_factory=dict)
    #: 指标 → 档位 → 时间分布。用于披露「这一档的样本其实只来自某几年」。
    zone_spans: dict[str, dict[str, Any]] = field(default_factory=dict)

    # 段 6
    attribution: dict[tuple[str, int], AttributionSet] = field(default_factory=dict)
    attr_alerts: list[str] = field(default_factory=list)
    #: 归因只报恒等式分解（按点位）。v33 删除了方案之外的「隐含 vs 账本」交叉核对：
    #: `E ≡ cp/PE` 是方案本意，不需要第二个来源背书；财务只受「不得引入未来函数」
    #: 一条约束，靠 reportDate 可见性已满足。详见 stats/attribution.py 脚注。

    # 段 7
    corr_cells: list[CorrCell] = field(default_factory=list)
    fin_summary: list[FinSummary] = field(default_factory=list)
    fin_qoq: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: 季频财务点列（含已算好的分位与环比）。P18 形式的分段分布要**逐期**数据，
    #: 只靠 fin_summary 的「最新值」算不出来——那是单点，分布需要全序列。
    fin_points: list[QuarterPoint] = field(default_factory=list)
    fin_warn: str = ""

    #: 段 8：纪律回测（v56 并入）。**由 `report_backtest.render_backtest` 生成**
    #: ——统计层只产事实，排版在展示层，这里只负责把成品 HTML 放对位置。
    #: 空串 = 未跑回测（`--no-backtest`），此时该段整段不出现，而不是显示一张空表。
    bt_html: str = ""

    # 元信息
    generated_at: dt.datetime = field(default_factory=dt.datetime.now)
    version: str = ""
    notes: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- 段 0 页头

def render_header(d: ReportData) -> str:
    """v93 页头：PE/PB/PS 各一个框 = 绝对值 + 分位 + 五分区。"""
    cards: list[str] = []
    for m in ("PE", "PB", "PS"):
        val = d.latest_value.get(m)
        vtxt = f"{val:.2f} 倍" if (val is not None and val == val) else "—"
        pct = d.latest_pct.get(m)
        zone = d.latest_zone.get(m, "")
        zone_html = _zone_chip(zone) if zone else "—"
        cards.append(
            f'<div class="kpi metric"><div class="k">{m}-TTM</div>'
            f'<div class="v">{vtxt}</div>'
            f'<div class="line">分位 <b class="mono">{ratio_pct(pct)}</b>'
            f'　<span class="sub">所在分区</span>　{zone_html}</div></div>')
    dy = d.latest_value.get("DYR")
    meta = [f"{esc(d.name)} <span class='sub'>{esc(d.code)}</span>"]
    if d.latest_date:
        meta.append(f"最新交易日 {esc(d.latest_date.isoformat())}")
    if d.latest_cp is not None:
        meta.append(f"最新点位 <b class='mono'>{d.latest_cp:.2f}</b>")
    if dy is not None and dy == dy:
        meta.append(f"最新股息率 <b class='mono'>{dy:.2f}%</b>")
    return (f'<div class="card"><h1 style="font-size:24px;margin-bottom:6px">'
            f'{esc(d.full_name or d.name or d.code)} 指数投资分析</h1>'
            f'<div class="sub" style="margin-bottom:16px">'
            + "　·　".join(meta) + '</div>'
            f'<div class="headline">{"".join(cards)}</div></div>')


# ---------------------------------------------------------------- 段 1 声明

def render_declarations(d: ReportData) -> str:
    """v93 必读声明：数据源 + 扩张窗口口径 + 固定声明；不再单列「本次数据状态」。"""
    cutoff = d.data_through.isoformat() if d.data_through else "—"
    items = [
        f"数据来源：理杏仁开放平台（open.lixinger.com），area = {esc(d.area)}；"
        f"数据截止 <b>{esc(cutoff)}</b>；绝对值取自最新交易日。",
        "分位是<b>扩张窗口</b>分位：从数据起点累积、前 100 个交易日暖机后开始输出，"
        "等价 <code>PERCENTRANK.INC</code>；<b>不是</b>「近 100 日滚动分位」。",
    ]
    # 固定声明里已含「扩张窗口」的那条不重复列
    items += [x for x in config.DECLARATIONS if "扩张窗口" not in x]
    ol = "".join(f"<li>{x}</li>" for x in items)

    synth = ""
    if d.synthetic:
        synth = ('<div class="banner miss" style="margin-bottom:12px">'
                 '<strong>⚠️ 本报告使用合成数据（非真实行情）</strong><br>'
                 '<span class="sub">仅用于验证计算链路是否打通，全部数字均不可用于任何实际判断。</span></div>')

    notes = ""
    if d.metric_notes:
        notes = ('<div class="banner warn" style="margin-top:12px"><strong>指标适用性</strong><ul>'
                 + "".join(f"<li>{esc(x)}</li>" for x in d.metric_notes) + '</ul></div>')
    return (synth + '<div class="banner decl"><strong>必读声明（不可折叠）</strong>'
            f'<ol>{ol}</ol></div>' + notes)


# ---------------------------------------------------------------- 段 2 编制方案

META_ROWS = (
    ("指数全称", "name"),
    ("指数简称", "shortName"),
    ("指数代码", "stockCode"),
    ("样本数", "sampleNumber"),
    ("加权方式", "calculationMethod"),
    ("发布日期", "launchDate"),
)

#: 清单接口（`/api/{area}/index`）给的编制字段 → 报告行。
#: `meta` 接口没有这些，v32 及之前一律显示「—」，其实清单里都有。
UNIVERSE_ROWS = (
    ("发布日", "launch_date"),
    ("加权方式", "calculation"),
    ("调样频率", "rebalancing"),
    ("指数系列", "series"),
    ("编制机构", "source"),
)

#: 字段值 → 人话。接口返回的是英文枚举，直接甩给读者等于没翻译。
SERIES_TEXT = {"size": "规模", "sector": "行业", "style": "风格",
               "theme": "主题", "strategy": "策略", "asset": "资产",
               "composite": "综合", "other": "其他"}
SOURCE_TEXT = {"csi": "中证指数有限公司", "cni": "深圳证券信息有限公司（国证）",
               "lxri": "理杏仁（自编/整理）"}
#: 调样频率。实测返回的是 `semi-annually`（带连字符），不是 `semiannual`，
#: 词典按**实测值**写，不按猜的写。
REBAL_TEXT = {"quarterly": "每季度", "semi-annually": "每半年", "semiannually": "每半年",
              "semiannual": "每半年", "halfyear": "每半年", "annually": "每年",
              "annual": "每年", "monthly": "每月", "irregular": "不定期",
              "bimonthly": "每两月"}

#: 加权方式。实测返回 `grading_weighted`（分级靠档加权，即自由流通市值分级加权）。
CALC_TEXT = {"grading_weighted": "分级靠档加权（自由流通市值分级）",
             "market_cap_weighted": "市值加权",
             "free_float_cap_weighted": "自由流通市值加权",
             "equal_weighted": "等权",
             "float_cap_weighted": "流通市值加权",
             "dividend_yield_weighted": "股息率加权"}


def _uni_val(u: Any, attr: str) -> str:
    """取清单字段并翻成人话；没有就返回空串（调用方显示「—」）。"""
    v = getattr(u, attr, "") if u is not None else ""
    if v is None:
        return ""
    v = str(v).strip()
    if not v:
        return ""
    if attr == "series":
        return SERIES_TEXT.get(v, v)
    if attr == "source":
        return SOURCE_TEXT.get(v, v)
    if attr == "rebalancing":
        return REBAL_TEXT.get(v, v)
    if attr == "calculation":
        return CALC_TEXT.get(v, v)
    return v


def render_scheme(d: ReportData) -> str:
    """v93 1.1 编制方案：理杏仁 meta + 指数清单 + 中证指数官网补录；空白留 —，不写解释长文。"""
    sx = d.scheme_extra or {}
    rows: list[str] = []

    def add(label: str, val: Any) -> None:
        txt = "—" if val in (None, "") else str(val)
        rows.append(f"<tr><td>{esc(label)}</td><td>{esc(txt)}</td></tr>")

    type_map = {"stock": "股票", "bond": "债券", "commodity": "商品"}
    add("指数全称", sx.get("full_name") or d.meta.get("name") or d.full_name)
    add("指数简称", sx.get("short_name") or d.meta.get("shortName") or d.name)
    add("指数代码", d.code)
    add("指数类型", type_map.get(str(sx.get("index_type", "")), sx.get("index_type")))
    sc = sx.get("sample_count")
    add("样本数", f"{sc} 只" + (f"（{sx['sample_date']}）" if sx.get("sample_date") else "")
        if sc is not None else (d.meta.get("sampleNumber") or d.meta.get("consNumber")))
    add("加权方式", sx.get("weighting") or d.meta.get("calculationMethod")
        or d.meta.get("weightingType") or _uni_val(d.universe, "calculation"))
    launch = sx.get("publish_date") or str(d.meta.get("launchDate") or "")[:10] \
        or _uni_val(d.universe, "launch_date")
    add("发布日期", launch)
    add("调样频率", sx.get("rebalance_cn") or _uni_val(d.universe, "rebalancing"))
    add("指数系列", _uni_val(d.universe, "series"))
    add("编制机构", "中证指数有限公司" if sx.get("source") == "中证指数官网"
        else _uni_val(d.universe, "publisher"))
    add("基准日", sx.get("base_date") or d.manual_base.get("基准日", ""))
    bp = sx.get("base_point") or d.manual_base.get("基点", "")
    add("基点", f"{bp:g}" if isinstance(bp, float) else bp)

    table = (f'<h3>1.1 指数编制方案</h3>'
             f'<table><tbody>{"".join(rows)}</tbody></table>')
    desc = ""
    if sx.get("description"):
        desc = ('<div class="sub" style="margin-top:10px">'
                f'<b>指数简介</b>：{esc(sx["description"])}</div>')
    return table + desc


# ---------------------------------------------------------------- 段 3 跟踪基金

def render_funds(d: ReportData) -> str:
    """v93 1.2 跟踪基金：规模/综合费率/跟踪误差用权威公开源补齐；取不到留 —。"""
    if not d.funds:
        return _missing(d.funds_note or "未返回跟踪基金数据")
    head = ("<tr><th>代码</th><th>名称</th><th>类型</th>"
            "<th>规模<br><span class='sub'>亿元</span></th>"
            "<th>综合费率<br><span class='sub'>%/年</span></th>"
            "<th>年化跟踪误差<br><span class='sub'>%</span></th>"
            "<th>数据日期</th></tr>")
    body = ""
    for f in d.funds:
        size = f.get("size")
        fee = f.get("fee")
        te = f.get("tracking_error")
        body += (f"<tr><td>{esc(f.get('code', '—'))}</td>"
                 f"<td style='text-align:left'>{esc(f.get('name', '—'))}</td>"
                 f"<td>{esc(f.get('type') or '—')}</td>"
                 f"<td>{num(size, 2) if size is not None else '—'}</td>"
                 f"<td>{num(fee, 2) + '%' if fee is not None else '—'}</td>"
                 f"<td>{num(te, 2) + '%' if te is not None else '—'}</td>"
                 f"<td>{esc(f.get('date') or '—')}</td></tr>")
    note = ""
    if any(f.get("source") for f in d.funds):
        note = ('<div class="sub" style="margin-top:8px">'
                '规模/综合费率/跟踪误差来自天天基金公开页（规模为最新净资产，'
                '综合费率=管理+托管+销售服务）；未取到显示 —。</div>')
    return (f'<h3>1.2 跟踪基金</h3>'
            f'<div class="scroll"><table>{head}{body}</table></div>{note}')


# ---------------------------------------------------------------- 段 4 / 5 指标表

IND_HEADERS = (
    ("胜率", "胜率"), ("收益率(均值)", "收益率<br><span class='sub'>均值</span>"),
    ("收益率(中位)", "收益率<br><span class='sub'>中位</span>"),
    ("胜时收益率(均值)", "胜时收益率<br><span class='sub'>均值</span>"),
    ("胜时收益率(中位)", "胜时收益率<br><span class='sub'>中位</span>"),
    ("败时亏损率(均值)", "败时亏损率<br><span class='sub'>均值</span>"),
    ("败时亏损率(中位)", "败时亏损率<br><span class='sub'>中位</span>"),
    ("盈亏比(均值)", "盈亏比<br><span class='sub'>均值比</span>"),
    ("盈亏比(中位)", "盈亏比<br><span class='sub'>中位比</span>"),
    ("盈亏比(总和)", "盈亏比<br><span class='sub'>总和口径 Σ盈/|Σ亏|</span>"),
)

#: 指标列之后那些「不算指标」的列。**必须只在一处定义**。
#:
#: v32 及之前，`render_matrix` 与 `render_buy_window` 各自手写了一遍这个表头，
#: 而 `IND_HEADERS` 里已经含「盈亏比(总和)」，手写段又追加了一列
#: 「盈亏比 总和口径(期望用)」——**同一张表里「盈亏比」出现两次**，
#: 而 `_ind_row` 只产出 10 个指标格 + 5 个尾格，列数与表头对不上，
#: 多出来的那一列会顶掉「标注」。读者看到两列同名、最后一列错位。
#: 现在只由 `ind_table_head()` 生成，两处共用。
IND_TAIL_HEADERS = (
    ("名义N/有效N", "名义N/有效N<br><span class='sub'>天数 / 约独立次数</span>"),
    ("σ", "σ"),
    ("95%CI", "95%CI"),
    ("块长", "块长<br><span class='sub'>交易日</span>"),
    ("子样本", "子样本<br><span class='sub'>胜/败/零</span>"),
    ("标注", "标注"),
)


def ind_table_head(first: str) -> str:
    """指标大表的 `<tr>` 表头。`first` 是首列表头（区/季度 或 季度）。"""
    hs = [f"<th>{h}</th>" for _, h in IND_HEADERS]
    hs += [f"<th>{h}</th>" for _, h in IND_TAIL_HEADERS]
    return f"<tr><th>{first}</th>" + "".join(hs) + "</tr>"


#: bootstrap **可重抽块数**低于此值就不报 CI。HTML 与 CSV 共用这一个常量，
#: 避免两处各自写阈值导致「网页说不报、CSV 却给了数」（v55 的 P0-3）。
#:
#: ⚠️ v56 第一版这个门槛卡的是 `n_effective`（跨度/持有期的比值），**卡错量了**：
#:    bootstrap 的抽样单元是**块**，不是"有效样本数"。统计复核实测：
#:    以 `n_effective` 为门槛时，有 **99 个格子 `n_blocks < 10` 却仍在报 CI**。
#:    门槛必须卡真正决定区间质量的那个量——块数。
#: 取 10 的依据：块数 < 10 时 bootstrap 分布由不到 10 个独立单元撑起，
#: 2.5%/97.5% 分位实际落在少数几个块的凸组合上，区间形状完全由抽样噪声决定。
MIN_BLOCKS_FOR_CI = 10


def ci_disclosable(b: IndicatorBlock) -> bool:
    """本格的 95%CI 是否允许对外披露。**HTML 与 CSV 唯一的判据来源。**

    两个条件必须同时满足：
      · 可重抽块数 ≥ `MIN_BLOCKS_FOR_CI`（区间质量由块数决定）
      · bootstrap 真的产出了区间（不是 None）
    """
    return (b.n_blocks >= MIN_BLOCKS_FOR_CI
            and b.ci_low is not None and b.ci_high is not None)


#: 兼容旧名（报告里多处按「有效N」措辞提示读者，但判据已改看块数）
MIN_N_FOR_CI = MIN_BLOCKS_FOR_CI


def _ind_row(label: str, b: IndicatorBlock) -> str:
    if b.n_nominal == 0:
        # 空行也必须与表头同宽，否则整行错位。**按列数算，不写死**——
        # v32 这里硬编码 `len(IND_HEADERS) + 7`，表头一改就对不上。
        n_mid = len(IND_HEADERS) + len(IND_TAIL_HEADERS) - 1   # 末列「标注」单独写
        return (f"<tr><td>{label}</td>" + "<td class='na'>—</td>" * n_mid +
                "<td class='na'>无样本</td></tr>")
    cells = [
        ratio_pct(b.win_rate),
        pct(b.ret_mean, 2, signed=True), pct(b.ret_median, 2, signed=True),
        pct(b.win_ret_mean, 2, signed=True), pct(b.win_ret_median, 2, signed=True),
        pct(b.loss_rate_mean, 2, signed=True), pct(b.loss_rate_median, 2, signed=True),
        # P1-4：总和口径 Σ盈利/|Σ亏损| 才是与「胜率×盈亏比>1 才正期望」配套的。
        # 均值比 mean(w)/mean(l) 只在胜负样本数相等时与它一致，故两者并列。
        ratio(b.plr_mean), ratio(b.plr_median),
        ratio(b.plr_sum),
    ]
    # N / 有效N 同字号并排（§3.10 / Q14）
    #
    # ⚠️ v44：有效 N 的口径从「n/H 块数」改为「覆盖年数」（§3.10 原文「不重叠的年份数」）。
    #    两者在连续主表里数值贴近，但在**稀疏子集**（买入区间）上差一个量级：
    #    98 个落窗交易日只切得出 2 个满块，却横跨 21 年。
    #    只报一个数会让人以为「样本几乎耗尽」，所以并列披露。
    ncell = f"{b.n_nominal} / {b.n_effective}"
    if b.n_blocks and b.n_nominal and b.n_blocks * 3 < b.n_effective:
        # 块数口径显著低于年数口径 → 该格样本是稀疏的（如买入区间子集）。
        # ⚠️ 措辞用「个持有期」不是「年」：1 季格的 78 是 78 个季度、约 19 年，
        #    写成「跨 78 年」会被读成数据有 78 年历史（实际只有 21 年）。
        ncell = (f"{b.n_nominal} / {b.n_effective}"
                 f"<br><span class='sub'>（{b.n_nominal} 天分布在 {b.n_years} 个年份，"
                 f"覆盖 {b.n_effective} 个不重叠持有期；连续满块仅 {b.n_blocks} 段）</span>")
    # v79：有效 N 的跨度口径会被「空窗期」抬高（见 03-fin P0）。同时披露
    # **实际被样本占用的不重叠持有窗口数**——那才是「历史上出现过几次」的量级。
    if b.n_windows and b.n_windows != b.n_effective:
        ncell += (f"<br><span class='sub'>实际占用的不重叠持有窗口 "
                  f"{b.n_windows} 个（v79 新增；跨度口径 ≠ 独立事件数）</span>")
    if getattr(b, "n_effective_exceeds_n", False):
        # v56：跨度口径会给出大于名义 N 的值（稀疏样本），此时**不封顶、只标注**。
        # 封顶（min(N,n)）会把 20 压成 10 让数字"看起来合理"，但代价是：
        # ① 掩盖了样本稀疏这个事实；② 封顶后的数会去卡 MIN_N_FOR_CI 门槛，
        # 让伪精确 CI 蒙过去（编程复核实测：N=300 的格被封顶成 300 → CI 被披露）。
        ncell += (f"<br><span class='sub'>⚠️ 跨度口径 {b.n_effective} &gt; 名义 "
                  f"{b.n_nominal}，说明样本稀疏：这两个数都不等于「独立事件数」，"
                  f"看上面的行情段数</span>")
    sig = ("—" if b.sigma is None else f"{b.sigma * 100:.2f}%")
    ci = (f"[{b.ci_low * 100:+.2f}%, {b.ci_high * 100:+.2f}%]"
          if b.ci_low is not None and b.ci_high is not None else "—")
    # 降级分两档（论证过程记录 R3）：单一阈值 <30 对长持有期没区分力，
    # 1 季（有效N≈19）与 12 季（有效N≈2）打同一个标等于没分级。
    # 注意：MIN_INDEPENDENT_N=30 本身没动，那是方案给的数；这里只是**披露更细**。
    from stats.stats_hold import VERY_FEW_INDEPENDENT_N
    # v79：降级判据取「跨度口径」与「实际独立窗口数」的较小者：
    # 只看跨度会把稀疏格放行（03-fin 实测 32/60 格有效 N 高于实际窗口数）。
    _independent = min(b.n_effective, b.n_windows) if b.n_windows else b.n_effective
    if _independent < VERY_FEW_INDEPENDENT_N:
        flag = "<span class='degraded'>⚠️ 样本过少，仅作描述</span>"
    elif b.degraded:
        flag = "<span class='degraded'>⚠️ 参考方向，不足以定论</span>"
    else:
        flag = ""
    # CI 空 ≠ 区间窄（P2-1）。空的原因是可重抽的块不足 2 个，
    # 若与「降级」共用同一个 ⚠️，读者会读成「区间很窄所以不显示」。
    #
    # 更严重的一条（统计审计复核意见 B/E）：有效 N 很小时，CI 与点估计**并排**
    # 会让读者把区间当成可信区间。真实数据高区 1 季 有效N=2、CI 不可估，
    # 旁边却是主字号的「+20.80%」——警示语会被当成脚注，数字本身被记住。
    # so 有效 N 过少时，**点估计与 CI 一起降级为灰色小字**，不留一个像样的数字。
    #
    # ⚠️ v56 判据改看**块数**而非有效N：bootstrap 的抽样单元是块，
    #    卡有效N 会放过 99 个「块数<10 却报 CI」的格子（统计复核实测）。
    if b.n_blocks < MIN_BLOCKS_FOR_CI:
        cells = [f"<span class='lowN'>{c}</span>" for c in cells]
        ci_note = (f"<span class='degraded'>不报"
                   f"（可重抽块 {b.n_blocks}&lt;{MIN_BLOCKS_FOR_CI}）</span>")
    elif b.ci_low is None and b.n_nominal > 0:
        ci_note = "— <span class='sub'>(块不足，不可估)</span>"
    else:
        ci_note = ci if b.ci_low is not None and b.ci_high is not None else "—"
    tds = "".join(f"<td>{c}</td>" for c in cells)
    # 子样本量 + 块长：不披露会让「胜率 + 败率 ≠ 1」看起来像算错，
    # 也会让「有效 N 怎么来的」变成黑箱。（评审 ⑤/⑥ 项）
    sub_n = f"胜{b.n_win}/败{b.n_loss}/零{b.n_zero}"
    # 盈亏比的**原始比**（未取倒数的均值比）—— 是「盈亏比(均值)」的推导底数，
    # 供复核者反算。v32 及之前它是一格独立的 `<td>` 却没有对应表头，
    # 导致整行比表头多一列、右侧全部错位。现在并进「子样本」格内显示，不占列。
    plr_raw = ("—" if b.plr_raw_mean is None else f"{b.plr_raw_mean:.3f}")
    sub_n += f"<br><span class='sub'>原始比 {plr_raw}</span>"
    return (f"<tr><td>{label}</td>{tds}<td>{ncell}</td><td>{sig}</td>"
            f"<td>{ci_note}</td><td>{b.holding_steps or '—'}</td>"
            f"<td class='sub'>{sub_n}</td>"
            f"<td>{flag}</td></tr>")


def _render_episode_summary(d: ReportData) -> str:
    """回答一个具体问题：**这套口径历史上真正出现过几次？**（v56 新增）

    为什么单列这一张卡：报告里此前只有「名义 N」（几千天）和「有效 N」（约 19），
    两个数都容易被读成「历史上出现过很多次」。真实答案要数**连续行情段**——
    2007 年那段高估从 11 月走到次年 2 月，账上是几十个交易日，但历史上就**一次**。

    对低区额外给一句「最近一次已过去多久」：读者真正想知道的是「下次大概什么时候」，
    而这件事只有摆出「上几次分别发生在哪一年」才谈得上判断。
    """
    spans_all = d.zone_spans or {}
    if not spans_all:
        return ""
    # 以 PE 为主口径（三套倍数里 PE 最常被引用，且样本最完整），其余指标在表里
    main = spans_all.get("PE") or next(iter(spans_all.values()))
    order = ("低区", "次低区", "中区", "次高区", "高区")
    # ⚠️ v56 第一版把这里写成「全样本 {n_src} 个交易日」，但 n_src 是各档
    #    `n_days` 之和，而 `zone_time_spans()` 只统计 `pct is not None` 的日子——
    #    所以它是「**有分位的交易日数**」，不是全样本。实测沪深300：5232 个交易日
    #    里有 5133 个出分位，差 99 个是 100 日窗口的暖机期。
    #    把暖机期漏在外还叫「全样本」，是和 P0-2 一模一样的口径谎，只是换了个地方，
    #    故措辞必须精确到「有分位的交易日」。
    n_src = sum(getattr(main.get(z), "n_days", 0) or 0 for z in order)
    ep_src = {z: getattr(main.get(z), "n_episodes", 0) or 0 for z in order}

    # 一句话总答：全样本一共切成几个互不相同的行情段
    # （各档段数不能直接相加——同一段可能同时含「次低区」和「中区」，故只报区间）
    lo_ep = ep_src.get("低区", 0)
    hi_ep = ep_src.get("高区", 0)

    rows = ""
    for z in order:
        sp = main.get(z)
        nd = getattr(sp, "n_days", 0) or 0
        ne = getattr(sp, "n_episodes", 0) or 0
        if not nd:
            rows += (f"<tr><td>{z}</td><td class='na'>—</td><td class='na'>—</td>"
                     f"<td class='na'>—</td><td class='na'>—</td></tr>")
            continue
        eps = getattr(sp, "episodes", []) or []
        # 列出**每一段**（不折叠前 3 段）——「几次」这个问题，少列一段就是答错
        lst = "；".join(f"{a}~{b}" for a, b in eps)
        yrs = sorted({a.year for a, b in eps})
        rows += (f"<tr><td><b>{z}</b></td><td>{nd}</td>"
                 f"<td><b>{ne}</b></td>"
                 f"<td class='sub'>{esc('、'.join(str(y) for y in yrs))}</td>"
                 f"<td class='sub'>{esc(lst)}</td></tr>")

    last_low = ""
    low = main.get("低区")
    if low is not None and getattr(low, "episodes", None):
        a, b = low.episodes[-1]
        last_low = (f"低区最近一段 <b>{a} ~ {b}</b>；"
                    f"此前还出现过 {len(low.episodes) - 1} 段。")

    return ('<div class="banner info" style="margin-bottom:12px">'
            '<strong>这套口径历史上真正出现过几次？——数「行情段」，不是数「天」</strong>'
            '<div class="sub" style="margin:6px 0 8px">'
            f'下面这张表才是「出现次数」的答案。在 {n_src} 个<b>已出分位</b>的交易日里，'
            f'低区只切成 <b>{lo_ep}</b> 段、高区只切成 <b>{hi_ep}</b> 段——'
            '<b>「几千个样本」和「出现过几次」是两件事</b>：同一段行情每天都被计入样本，'
            '但它只算一次历史事件。'
            f'{last_low}'
            '</div>'
            '<table><tr><th>档位</th><th>交易日数</th><th>独立出现次数</th>'
            '<th>涉及年份</th><th>各段起止</th></tr>'
            f'{rows}</table>'
            '<div class="sub" style="margin-top:6px">'
            f'口径：相邻两个落入本档的交易日间隔 &gt; {EPISODE_GAP_DAYS} 个自然日即切成新段。'
            '价格序列按 PE-TTM 分档（PB/PS 见下表，形态一致但段数可能不同）。'
            '<b>段数 ≠ 有效 N</b>：有效 N 是「跨度 ÷ 持有期」的算术折算，'
            '跨 20 年出现 3 次与跨 10 年出现 3 次会得到不同的有效 N。'
            '</div></div>')


def _big_money(x: float | None) -> str:
    """财务绝对值 → 亿/万单位。净利润、净资产、营收都是 10^9~10^12 量级，
    直接印 `87366064763` 既难读也没意义（末几位是噪声）。
    """
    if x is None:
        return "—"
    a = abs(x)
    # ⚠️ 边界：9999.5 万四舍五入后会显示成「10,000 万」，而 10000 万 = 1 亿，
    #    读起来自相矛盾（财务复核实测 −99999999 → "−10,000 万"）。
    #    故单位门槛按**四舍五入后**再判：先试着按亿取整，若取整后非零就用亿。
    if round(a / 1e8) >= 1:
        return f"{x / 1e8:,.0f} 亿"
    if a >= 1e4:
        return f"{x / 1e4:,.0f} 万"
    return f"{x:,.0f}"


def _render_low_zone_alert(d: ReportData) -> str:
    """低区若历史持有体验并不好，必须显式喊出来（v56）。

    为什么单列一条：整套报告的结构暗示「低分位 = 便宜 = 该买」。
    如果这只指数的低区历史胜率其实一般、甚至亏钱，把这件事埋在 360 格大表里
    等于让读者自己发现——而多数人只会看摘要和低区那几行。

    只报事实，不解释原因（原因可能是行业周期、盈利下滑先于估值见底等，
    报告没有数据支撑就不该编）。
    """
    # ⚠️ v56 第一版判据是 `ret_mean <= 0 or win_rate < 0.5`，但模板统一写
    #    「历史表现是持平或亏损」——实测均值 +8.0%、胜率 45% 的格子也会被这么描述，
    #    属于**措辞与数据不符**（均值明明是正的）。现改为按事实分三档措辞。
    #    另外必须设样本门坎：块数不足的格子连 CI 都不许报，
    #    却拿它置顶告警，等于把最不可信的数摆到最显眼处。
    bad: list[str] = []
    weak: list[str] = []
    for m in ("PE", "PB", "PS"):
        b = d.matrix.get(("低区", 1, m))
        if b is None or b.n_nominal == 0 or b.ret_mean is None:
            continue
        if b.n_blocks < MIN_BLOCKS_FOR_CI:
            continue                      # 样本太少，不给结论
        line = (f"{m} 低区 1 季：均值 {pct(b.ret_mean, 1, signed=True)}、"
                f"胜率 {ratio_pct(b.win_rate)}、可重抽块 {b.n_blocks}"
                f"（名义N {b.n_nominal}）")
        if b.ret_mean <= 0:
            bad.append(line)
        elif b.win_rate is not None and b.win_rate < 0.5:
            weak.append(line)
    if not bad and not weak:
        return ""

    parts = []
    if bad:
        parts.append('<div class="sub">下面这些格子的历史 1 季持有<b>平均是亏的</b>，'
                     '而它们恰恰是「看起来最该买」的那一档：</div><ul>'
                     + "".join(f"<li>{esc(x)}</li>" for x in bad) + "</ul>")
    if weak:
        parts.append('<div class="sub">下面这些格子均值虽为正，但<b>胜率不到一半</b>——'
                     '意思是<b>多数时候买进去是亏的，靠少数几次大赚把均值拉正</b>：</div><ul>'
                     + "".join(f"<li>{esc(x)}</li>" for x in weak) + "</ul>")
    return ('<div class="banner miss" style="margin-top:12px">'
            '<strong>⚠️ 低估值区历史上并不保证赚钱</strong>'
            + "".join(parts) +
            '<div class="sub">'
            '这说明「低分位 → 便宜 → 会涨」在这只指数上<b>不成立</b>：'
            '分位低可能因为盈利正在下滑，而估值分位不反映盈利趋势。'
            '本报告只报统计结果，<b>不对原因作推断</b>。</div></div>')


def _render_robust_table(d: ReportData) -> str:
    """把几何均值 / 截尾均值从 CSV 拆到正文（v56）。

    为什么必须进正文：主表的「收益率(均值)」是算术均值，右尾极长时它会被
    一两个极端样本俘获。v55 只把稳健口径塞在 CSV 里、正文提一句，
    结果是**读者看到的只有被拉高的那个数**，而最能说明「典型体验」的两个数
    藏在附件里没人翻。

    只列 1 季与 12 季两档：中间档结论一致，列满 24 行反而把重点冲掉。
    """
    rows = ""
    for m in ("PE", "PB", "PS"):
        for zone in ("低区", "次低区", "中区", "次高区", "高区"):
            for n in (1, 12):
                b = d.matrix.get((zone, n, m))
                if b is None or b.n_nominal == 0:
                    continue
                gap = ""
                # ⚠️ v56 第一版判据是 `AM − GM > 2pct` 就标「均值被拉高」，**这是错的**：
                #    按 Jensen 不等式，`AM − GM ≈ σ²/2`，**波动大本身就会让两者分开**，
                #    与"被极端值俘获"是两件事。统计复核实测：416 次触发里 412 次
                #    只是正常的高波动，不是极端值导致。
                #    正确做法：把这个差与「同等波动下应有的差」相比——
                #    即看它是否显著超过 σ²/2。超过才算右偏（极端值把均值往右拽）。
                if (b.ret_mean is not None and b.ret_geometric is not None
                        and b.sigma is not None and b.sigma > 0):
                    observed = b.ret_mean - b.ret_geometric
                    expected = b.sigma ** 2 / 2.0      # Jensen 下界
                    if observed > expected * 1.5 + 0.01:
                        gap = ("<span class='degraded'>右偏明显 "
                               f"{observed * 100:.1f}pct"
                               f"（同波动下预期 {expected * 100:.1f}pct）</span>")
                rows += (f"<tr><td>{m}</td><td>{zone}</td><td>{n}季</td>"
                         f"<td class='sub'>{b.n_blocks}/{b.n_nominal}</td>"
                         f"<td>{pct(b.ret_mean, 2, signed=True)}</td>"
                         f"<td>{pct(b.ret_median, 2, signed=True)}</td>"
                         f"<td>{pct(b.ret_trimmed, 2, signed=True)}</td>"
                         f"<td>{pct(b.ret_geometric, 2, signed=True)}</td>"
                         f"<td>{gap}</td></tr>")
    if not rows:
        return ""
    return ('<h3>3.5 稳健口径对照（几何 / 截尾 vs 算术均值）</h3>'
            '<div class="sub" style="margin-bottom:6px">'
            '同一个格子的收益，四种算法给出四个数。<b>差距本身就是信息</b>：'
            '算术均值远高于几何均值时，说明那一格的均值主要来自个别极端样本，'
            '不能拿来描述「买了大概会怎样」。只列 1 季与 12 季两端。'
            '</div>'
            '<div class="scroll"><table>'
            '<tr><th>指标</th><th>档位</th><th>持有期</th><th>可重抽块/名义N</th>'
            '<th>算术均值</th><th>中位数</th><th>截尾均值<br><span class="sub">去上下2.5%</span></th>'
            '<th>几何均值</th><th>诊断</th></tr>'
            f'{rows}</table></div>')


def _downsample_idx(n: int, max_points: int = 560) -> list[int]:
    step = max(1, n // max_points)
    idx = list(range(0, n, step))
    if idx[-1] != n - 1:
        idx.append(n - 1)
    return idx


#: (分位下界, 分位上界, 背景色, 档名, 标签色)
_ZONE_COLORS = (
    (0.00, 0.20, "#1b6b3a", "低区", "#7ed9a0"),
    (0.20, 0.35, "#2a8a4e", "次低区", "#9ae6b4"),
    (0.35, 0.65, "#4a5568", "中区", "#b7c3d0"),
    (0.65, 0.80, "#a3522a", "次高区", "#ffb27a"),
    (0.80, 1.00, "#8b1e1e", "高区", "#ff9a9a"),
)


def _svg_overlay(d: ReportData, m: str, width: int = 1120, height: int = 330) -> str:
    """v97：单图双坐标轴——点位（左轴）+ 分位（右轴）叠加；五分区横带+时间色带。"""
    dates, cp = d.chart_dates, d.chart_cp
    pcts = d.chart_pct.get(m) or []
    n = min(len(dates), len(cp), len(pcts))
    if n < 2:
        return ""
    idx = _downsample_idx(n)
    x0, x1 = 66.0, width - 96.0          # 右侧留出「分区名 + 分位%」空间
    top, bottom = 30.0, height - 58.0
    vals = [cp[i] for i in idx if cp[i] is not None and cp[i] == cp[i]]
    if not vals:
        return ""
    vmin, vmax = min(vals), max(vals)
    vrange = (vmax - vmin) or 1.0

    def xi(j: int) -> float:
        return x0 + (j / (len(idx) - 1)) * (x1 - x0) if len(idx) > 1 else x0

    def y_cp(v: float) -> float:
        return top + (1.0 - (v - vmin) / vrange) * (bottom - top)

    def y_pct(p: float) -> float:
        p = max(0.0, min(1.0, float(p)))
        return top + (1.0 - p) * (bottom - top)

    def segments(valseries):
        segs, cur = [], []
        for j, i in enumerate(idx):
            v = valseries[i]
            if v is None or v != v:
                if len(cur) >= 2:
                    segs.append(cur)
                cur = []
                continue
            cur.append((j, float(v)))
        if len(cur) >= 2:
            segs.append(cur)
        return segs

    # ---- 五分区背景横带 + 阈值线 + 右侧档名
    bands, guides = "", ""
    for lo, hi, color, label, label_color in _ZONE_COLORS:
        y_hi, y_lo = y_pct(hi), y_pct(lo)
        bands += (f'<rect x="{x0:.1f}" y="{y_hi:.1f}" width="{x1 - x0:.1f}" '
                  f'height="{abs(y_lo - y_hi):.1f}" fill="{color}" opacity="0.13"/>')
        guides += (f'<line x1="{x0:.1f}" y1="{y_lo:.1f}" x2="{x1:.1f}" y2="{y_lo:.1f}" '
                   f'stroke="{color}" stroke-width="1" opacity="0.55" '
                   f'stroke-dasharray="4 4"/>'
                   f'<text x="{x1 + 44:.1f}" y="{(y_hi + y_lo) / 2 + 4:.1f}" '
                   f'fill="{label_color}" font-size="10" text-anchor="start">{label}</text>'
                   f'<text x="{x1 + 8:.1f}" y="{y_lo + 4:.1f}" fill="#9aa8b8" '
                   f'font-size="10">{int(lo * 100)}%</text>')

    # ---- 左轴（点位）网格刻度
    grid = ""
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        v = vmin + vrange * frac
        y = y_cp(v)
        if frac not in (0.0, 1.0):
            grid += (f'<line x1="{x0:.1f}" y1="{y:.1f}" x2="{x1:.1f}" y2="{y:.1f}" '
                     f'stroke="#2a333e" stroke-width="1" stroke-dasharray="3 6"/>')
        grid += (f'<text x="{x0 - 10:.1f}" y="{y + 4:.1f}" fill="#6b7885" '
                 f'font-size="10" text-anchor="end">{v:.0f}</text>')

    # ---- 点位：渐变面积 + 蓝线
    area_svg = ""
    for seg in segments(cp):
        pts = " ".join(f"{xi(j):.1f},{y_cp(v):.1f}" for j, v in seg)
        first, last = seg[0][0], seg[-1][0]
        area_svg += (f'<polygon points="{xi(first):.1f},{bottom:.1f} {pts} '
                     f'{xi(last):.1f},{bottom:.1f}" fill="url(#pgrad)"/>')
    price = "".join(
        f'<polyline points="{" ".join(f"{xi(j):.1f},{y_cp(v):.1f}" for j, v in seg)}" '
        f'fill="none" stroke="#4aa8ff" stroke-width="2.2" stroke-linejoin="round" '
        f'stroke-linecap="round"/>' for seg in segments(cp))

    # ---- 分位：右轴线
    pct = "".join(
        f'<polyline points="{" ".join(f"{xi(j):.1f},{y_pct(v):.1f}" for j, v in seg)}" '
        f'fill="none" stroke="#ffb020" stroke-width="1.9" stroke-linejoin="round" '
        f'stroke-linecap="round" opacity="0.95"/>' for seg in segments(pcts))

    # ---- 当前值标注（点位左轴、分位右轴）
    marker = ""
    last_j = None
    for j, i in enumerate(idx):
        if cp[i] is not None and cp[i] == cp[i]:
            last_j = j
    if last_j is not None:
        v, x = cp[idx[last_j]], xi(last_j)
        marker += (f'<circle cx="{x:.1f}" cy="{y_cp(v):.1f}" r="4" fill="#4aa8ff" '
                   f'stroke="#0f1419" stroke-width="1.5"/>'
                   f'<text x="{x - 8:.1f}" y="{y_cp(v) - 8:.1f}" fill="#9fc9ff" '
                   f'font-size="10" text-anchor="end">点位 {v:,.0f}</text>')
    last_pct = None
    for i in reversed(idx):
        if pcts[i] is not None and pcts[i] == pcts[i]:
            last_pct = float(pcts[i])
            break
    if last_pct is not None:
        y = y_pct(last_pct)
        marker += (f'<circle cx="{x1:.1f}" cy="{y:.1f}" r="3.6" fill="#ffb020" '
                   f'stroke="#0f1419" stroke-width="1.5"/>'
                   f'<text x="{x1 - 8:.1f}" y="{y - 8:.1f}" fill="#ffd27a" '
                   f'font-size="10" text-anchor="end">{last_pct * 100:.1f}%</text>')

    # ---- 底部时间轴分区色带（表 3.1.1 的交易日数 = 色带宽度之和）
    ribbon_y = bottom + 8.0
    ribbon = ""
    for j, i in enumerate(idx):
        p = pcts[i]
        color = "#2a333e"
        if p is not None and p == p:
            for lo, hi, c, _lab, _lc in _ZONE_COLORS:
                if lo <= float(p) < hi or (hi >= 1.0 and float(p) >= lo):
                    color = c
                    break
        nx = xi(j + 1) if j + 1 < len(idx) else x1
        ribbon += (f'<rect x="{xi(j):.1f}" y="{ribbon_y:.1f}" '
                   f'width="{max(1.0, nx - xi(j)):.1f}" height="8" fill="{color}"/>')

    # ---- 时间刻度（5 个）
    ticks = ""
    for k in range(5):
        j = round(k * (len(idx) - 1) / 4)
        x = xi(j)
        ticks += (f'<line x1="{x:.1f}" y1="{ribbon_y + 8:.1f}" x2="{x:.1f}" '
                  f'y2="{ribbon_y + 12:.1f}" stroke="#3a4552"/>'
                  f'<text x="{x:.1f}" y="{height - 11:.1f}" fill="#6b7885" font-size="10" '
                  f'text-anchor="middle">{dates[idx[j]]}</text>')

    axis_titles = (
        f'<text x="{x0:.1f}" y="{top - 12:.1f}" fill="#4aa8ff" font-size="11">'
        f'点位（左轴）</text>'
        f'<text x="{x1:.1f}" y="{top - 12:.1f}" fill="#ffb020" font-size="11" '
        f'text-anchor="end">估值分位（右轴）</text>')
    return (f'<svg viewBox="0 0 {width} {height}" role="img" '
            f'aria-label="{m} 指数点位（左轴）与估值分位（右轴）叠加图">'
            f'<defs><linearGradient id="pgrad" x1="0" y1="0" x2="0" y2="1">'
            f'<stop offset="0%" stop-color="#4aa8ff" stop-opacity="0.30"/>'
            f'<stop offset="100%" stop-color="#4aa8ff" stop-opacity="0.02"/>'
            f'</linearGradient></defs>'
            f'{bands}{grid}{area_svg}{price}{guides}{pct}{marker}{ribbon}{ticks}'
            f'{axis_titles}</svg>')


def _render_zone_chart(d: ReportData) -> str:
    """v97 3.1：主/次双坐标轴叠加图；五分区颜色与图例明确标注。"""
    if not d.chart_dates or not d.chart_cp:
        return ""
    charts = []
    for m in ("PE", "PB", "PS"):
        svg = _svg_overlay(d, m)
        if svg:
            charts.append(
                f'<div class="chart"><div class="cap"><b>{m}-TTM</b> · '
                f'<span style="color:#4aa8ff">指数点位（左轴）</span> + '
                f'<span style="color:#ffb020">估值分位（右轴）</span></div>{svg}</div>')
    if not charts:
        return ""
    zone_legend = "".join(
        f'<span><i style="background:{c}"></i>{label}</span>'
        for _lo, _hi, c, label, _lc in _ZONE_COLORS)
    legend = ('<div class="legend">'
              '<span><i style="background:#4aa8ff"></i>指数点位（左轴）</span>'
              '<span><i style="background:#ffb020"></i>估值分位（右轴）</span>'
              '<span style="margin-left:6px">分区：</span>' + zone_legend + '</div>')
    return ('<h3>3.1 各档样本的时间分布</h3>'
            '<div class="sub" style="margin-bottom:6px">'
            '同一张图里看两条线：蓝线是点位（左轴），黄线是估值分位（右轴），'
            '背景横带是五分区；下方色带是每个时点实际落在哪一档——'
            '表 3.1.1 的「交易日数」就是色带宽度之和。</div>'
            + legend + "".join(charts))
def _render_zone_spans(d: ReportData) -> str:
    """档位样本的时间分布 —— **读大表前必须先看这个**。

    为什么必须有：五档是按**扩张窗口分位**切的。分位答的是「现在相对**自数据起点
    以来**的历史贵不贵」，不是「相对最近这几年贵不贵」。所以某一档可能被某一小段
    历史垄断（旧样本不会被挤出，见下方说明）。

    沪深300 实测：高区 495 个交易日里，2006 年 232 天 + 2007 年 242 天 +
    2008 年 19 天 = **99.6%**。那段是 A 股历史最大泡沫，PE 冲到 50.46，
    此后近 20 年再没接近过（2024 年 PE 只有 10~14）。

    于是「高区买入 12 季 +50%」这条**只描述 2007 年 10 月见顶前那几百天**，
    不是「估值高时买入的普遍规律」。不把这个前提摆在大表前面，
    读者会把一个不可复现的样本当成可用的策略依据。
    """
    if not d.zone_spans:
        return ""
    # 以 PE 的分布为准做展示（三套指标的档位边界不同，但时间分布形态一致）
    spans = d.zone_spans.get("PE") or next(iter(d.zone_spans.values()))

    head = ("<tr><th>档位</th><th>交易日数</th><th>时间范围</th>"
            "<th>连续行情段<br><span class='sub'>段数 = 独立事件数</span></th>"
            "<th>最大一段</th><th>主要年份（占该档比例）</th><th>可推广性</th></tr>")
    body = ""
    any_concentrated = False
    for zone in ("低区", "次低区", "中区", "次高区", "高区"):
        sp = spans.get(zone)
        if sp is None or not getattr(sp, "n_days", 0):
            body += f"<tr><td>{zone}</td>" + "<td class='na'>—</td>" * 6 + "</tr>"
            continue
        yrs = "、".join(f"{y}({c}，{c / sp.n_days * 100:.1f}%)"
                       for y, c in sp.years[:3])
        eps = getattr(sp, "episodes", []) or []
        eps_txt = "、".join(f"{a}~{b}" for a, b in eps[:3])
        if len(eps) > 3:
            eps_txt += f"…（共 {sp.n_episodes} 段）"
        cls = " class='warnrow'" if sp.concentrated else ""
        if sp.concentrated:
            any_concentrated = True
            # v56：区分「单事件垄断」与「段数太少」两种高危，措辞不能混用。
            if getattr(sp, "single_event", False):
                verdict = ("<b>⚠️ 单段行情垄断，不可外推</b>"
                           f"<div class='sub'>最大一段占 {sp.top_episode_share * 100:.0f}%</div>")
            else:
                verdict = ("<b>⚠️ 仅 "
                           f"{sp.n_episodes} 段，证据不足</b>"
                           "<div class='sub'>但无单段垄断</div>")
        elif sp.n_episodes <= 4:
            verdict = "段数偏少，谨慎外推"
        elif sp.top_episode_share > 0.40:
            verdict = "单段占比偏高，谨慎外推"
        else:
            verdict = "较分散"
        body += (f"<tr{cls}><td>{zone}</td><td>{sp.n_days}</td>"
                 f"<td>{sp.first} ~ {sp.last}</td>"
                 f"<td><b>{sp.n_episodes}</b> 段"
                 f"<div class='sub'>{esc(eps_txt)}</div></td>"
                 f"<td>{sp.top_episode_share * 100:.1f}%</td>"
                 f"<td class='sub'>{esc(yrs)}</td><td>{verdict}</td></tr>")

    banner = ""
    if any_concentrated:
        banner = ('<div class="banner miss" style="margin-bottom:10px">'
                  '<strong>先看这张表，再看大表</strong>'
                  '<div class="sub">标红的档位样本集中在<b>极少数几段</b>历史里。'
                  '「单段行情垄断」的档，其收益数字<b>只描述那一段，'
                  '不能当作「这类估值买入会怎样」的规律</b>；'
                  '「仅 2 段」的档只是<b>证据太少</b>，说法上不能等同于「只有一次」。'
                  '根因是分位按<b>扩张窗口</b>算——它比较的是「相对自数据起点以来贵不贵」，'
                  '早期出现过的高位不会被新样本挤出参照系；'
                  '若估值中枢长期下移，高估档会越来越难再出现，于是它只落在最早那几年。'
                  '</div></div>')

    return ('<h3>3.1.1 各档样本时间分布表（必读）</h3>'
            + _render_episode_summary(d)
            + banner
            + '<div class="sub" style="margin-bottom:8px">'
              '<b>本表按 PE-TTM 的扩张窗口分位划五区</b>：'
              '低区 0–20%、次低区 20–35%、中区 35–65%、次高区 65–80%、高区 80–100%。'
              'PB/PS 用各自分位划区，边界不同但时间形态一致，故本表以 PE 为代表。'
              '<b>它与 3.1 图是同一套划分</b>：图中底部色带就是逐时点的分区，'
              '表里的「交易日数」＝该档色带在时间轴上的总宽度（落在该档的天数）。<br>'
              '每档的交易日落在哪些年份、切成多少个<b>连续行情段</b>。'
              '段数才是「这行统计建立在几次行情上」——495 天挤在 2 段里，'
              '和 495 天散在 10 段里，可推广性完全不同。<br>'
              f'切段规则：相邻两个落入本档的交易日间隔 &gt; {EPISODE_GAP_DAYS} 个自然日即切成新段；'
              '最大一段占比 &gt; 80% 或段数 ≤ 2 判「高度集中」。'
              '（阈值均为披露用经验值，非方案规定。）'
              '<b>为什么不用「前 3 年占比」</b>：一次跨年行情会被年份切碎显得分散，'
              '而三个不同年代各有一次高点又会显得集中——按年计数答不了「几次事件」这个问题。'
              '</div>'
            f'<div class="scroll"><table>{head}{body}</table></div>')


def render_matrix(d: ReportData) -> str:
    """§六 段5：3 指标 × 5 区 × 12 期 × 均值/中位 = 360 格。**唯一一张大表，不拆不复制。**"""
    if not d.matrix:
        return _missing("矩阵未生成（缺少估值序列或持有期数据）")

    blocks: list[str] = []
    head = ind_table_head("区 / 季度")

    for _mi, m in enumerate(("PE", "PB", "PS"), start=2):
        zoned: dict[str, list[str]] = {}
        any_row = False
        # 每档的首行带上「该档样本来自几段行情」。读者翻到这张大表时未必还记得
        # 上面那张时间分布表；而「高区只有 2 段」这件事，恰恰决定这一档
        # 12 行数字该怎么读（全部来自同一次行情，不是 12 组独立证据）。
        spans_m = d.zone_spans.get(m) or {}
        for zone in ("低区", "次低区", "中区", "次高区", "高区"):
            rows = []
            sp = spans_m.get(zone)
            ep = ""
            if sp is not None and sp.n_days:
                if sp.dominant is not None:
                    # 这一档的收益数字讲的就是这一段，直接把区间点出来。
                    # ⚠️ 不能说「只描述」——dominant 的判据是 share ≥ 0.95，
                    #    意味着还有最多 5% 落在别处（沪深300 高区就有 2 段，
                    #    另一段只有 2 天）。绝对化措辞会让读者以为其余日为 0。
                    ep = (f"<div class='sub'>{sp.n_episodes} 段，"
                          f"其中 <b>{sp.top_episode_share * 100:.0f}% 来自 "
                          f"{sp.dominant[0]}~{sp.dominant[1]}</b></div>")
                else:
                    ep = (f"<div class='sub'>{sp.n_episodes} 段行情"
                          f"　最大段 {sp.top_episode_share * 100:.0f}%</div>")
            for n in range(1, 13):
                b = d.matrix.get((zone, n, m))
                if b is None:
                    continue
                any_row = True
                rows.append(_ind_row(f"{zone} · {n}季{ep if n == 1 else ''}", b))
            zoned[zone] = rows
        if not any_row:
            blocks.append(f'<h3>3.{_mi} {m}-TTM 五分区 × 12 期</h3>' + _missing(
                f"{m} 估值序列缺失或分位样本不足", "该指标矩阵不可用"))
            continue
        body = "".join("".join(r) for r in zoned.values())
        blocks.append(
            f'<h3>3.{_mi} {m}-TTM 五分区 × 12 期</h3>'
            f'<div class="scroll"><table>{head}{body}</table></div>')

    blocks.append(_render_robust_table(d))

    note = ('<div class="banner info" style="margin-top:12px">'
            '<strong>读表前必须知道的四件事</strong><ol>'
            '<li><b>所有收益率都是「该持有期累计」，不是年化。</b>'
            '「2 季 +35%」不等于「每年 +35%」——年化约 +16.5%/年，'
            '按年化读会把 2 季的涨幅放大 4 倍。方案 §3.13 明确不输出年化项，'
            '故此处只标注、不折算。</li>'
            '<li><b>「收益率(均值)」会被少数极端样本拉高。</b>'
            '收益分布右尾很长，均值与中位数可能差几十个百分点。'
            '<b>看典型体验请看中位数</b>。下表把三种稳健口径并列拆开——'
            '<b>算术均值、截尾均值（去上下各 2.5%）、几何均值</b>：'
            '三者差距越大，说明「均值」越是被个别样本俘获，越不该拿它描述典型体验。</li>'
            '<li><b>盈亏比要用「总和口径」</b>（Σ盈利 / |Σ亏损|）——'
            '只有它与「胜率 × 盈亏比 &gt; 1 才正期望」配套。'
            '「均值比」是 mean(盈利)/|mean(亏损)|，只在胜负样本数相等时与之一致。</li>'
            '<li><b>同一档内 12 行不是 12 组独立证据。</b>'
            '12 行共用<b>同一批买入日</b>，只是持有期长短不同；'
            '1 季赚钱通常意味着 2 季、3 季也赚钱——那是同一段行情的不同切片。'
            '行数多 ≠ 证据多，跨行「一致」不能当交叉验证。'
            '每档首行标了「几段行情」，那才是独立事件数。</li>'
            '</ol></div>'
            '<div class="sub">'
            '收益为<b>简单收益</b> <code>cp₁/cp₀ − 1</code>，值域 (−1, +∞)；'
            '<b>不是对数收益</b>——对数收益 −2.12 表示跌 88%，显示成「−212%」就是错的，'
            '亏损率不可能低于 −100%（归因表那边才用 Δln）。'
            'T+1 收盘成交，持有 3N 个自然月顺延；'
            '<b>名义N/有效N 同字号并排</b>；'
            '有效 N 用<b>跨度口径</b>（样本信号日跨度 ÷ 持有期，自然日先折交易日）；'
            '稀疏样本上它会算出大于名义 N 的值——那时<b>不抹平</b>，只在格内标注'
            '「跨度口径 &gt; 名义N，样本稀疏」，因为把它截到名义N 会让这个数'
            '去卡「有效N≥10 才报 CI」的门槛，反而放行伪精确区间。'
            '（另：§3.11 字面公式 <code>n²/ΣM</code> 按重叠矩阵展开后恒等于'
            '<code>n/2H</code> 量级，与「跨度÷持有期」只差常数倍，'
            '方案正文自己也说两者是<b>定义差不是实现错</b>；'
            '本报告统一用跨度口径，故不再并列那个 2 倍数。）'
            '有效独立 N &lt; '
            f'{MIN_INDEPENDENT_N} 标「⚠️ 仅供参考」（长持有期必然触发，属预期行为）。'
            '<b>但有效 N 仍不是「历史上出现过几次」</b>——它是算术折算值，'
            '两只指数跨 20 年各出 3 次 vs 跨 10 年各出 3 次，有效 N 会差一倍。'
            '真正的事件数看「各档样本的时间分布」表的<b>连续行情段数</b>。'
            '「胜时收益率 / 败时亏损率」是<b>子样本统计量</b>——'
            '只对盈利的那批、亏损的那批分别取均值，<b>不是全样本的涨跌幅</b>；'
            '各格分母见「胜/败/零」列。'
            '「败时亏损率」带符号（负数）。'
            '收益恰为 0 的样本单列「零」列、不计胜不计败，'
            '故「胜率 + 败率 ≠ 1」属正常。</div>')
    return "".join(blocks) + _render_low_zone_alert(d) + note


def render_buy_window(d: ReportData) -> str:
    """§六 段4：`20% → [19%, 21%]`，落窗交易日数 + 持有 1~12 季指标表。"""
    if not d.buy_window:
        return _missing("最新分位不可用，无法确定买入区间")

    parts: list[str] = []
    _ps_note = next((x for x in d.metric_notes if "PS" in x), "")
    _sub_no = {"PE": "2.1", "PB": "2.2", "PS": "2.3"}
    for m in ("PE", "PB", "PS"):
        _t = (f"{_sub_no[m]} 统计历史按当下{m}-TTM估值买入后持有不同期限的胜率和盈亏")
        w = d.buy_window.get(m)
        if w is None:
            parts.append(f'<h3>{_t}</h3>' + _missing(f"{m} 最新分位不可用"))
            continue
        lo, hi = w
        hits = d.buy_window_hits.get(m, 0)
        head = ind_table_head("季度")
        rows = "".join(
            _ind_row(f"{n}季", d.window_blocks[(m, n)])
            for n in range(1, 13) if (m, n) in d.window_blocks)
        if not rows:
            parts.append(f'<h3>{_t}</h3>' + _missing(
                f"{m} 区间 [{lo * 100:.1f}%, {hi * 100:.1f}%] 内无可用交易日"))
            continue
        if m == "PS" and _ps_note:
            parts.append(f'<div class="banner warn">{esc(_ps_note)}</div>')
        _absv = d.latest_value.get(m)
        _abs_txt = (f"，当前 {m}={_absv:.2f}"
                    if (_absv is not None and _absv == _absv) else "")
        _vrange = d.buy_value_range.get(m)
        _range_div = ""
        if _vrange and _vrange[0] is not None and _vrange[1] is not None:
            _range_div = (
                f'<div class="sub" style="margin-bottom:8px">'
                f'历史上分位落入该区间时，{m} 估值为 '
                f'<b>{_vrange[0]:.2f}–{_vrange[1]:.2f} 倍</b>（按每个落窗交易日取 min–max）</div>')
        parts.append(
            f'<h3>{_t} —— 最新分位 {ratio_pct(d.latest_pct.get(m))}{_abs_txt} → '
            f'买入区间 [{lo * 100:.1f}%, {hi * 100:.1f}%]</h3>'
            f'{_range_div}'
            f'<div class="sub" style="margin-bottom:8px">'
            f'历史上分位落入该区间的交易日共 <b>{hits}</b> 个'
            f'（名义样本，去重叠后的有效独立样本见下表）</div>'
            f'<div class="scroll"><table>{head}{rows}</table></div>')

    note = ('<div class="sub" style="margin-top:12px">'
            '收益率为<b>该持有期累计值，非年化</b>；'
            '盈亏比取<b>总和口径</b>（Σ盈利/|Σ亏损|），详见第 3 章脚注。'
            '区间是<b>分位上的 ±1 个百分点</b>（20% → [19%, 21%]），'
            '<b>不是估值数值的 ±1%</b>（§3.12 / Q31）。'
            '样本不足时照实披露，<b>不改等频分箱、不做邻域扩展</b>——'
            '那样统计的已不是「20% 附近」。</div>')
    return "".join(parts) + note


# ---------------------------------------------------------------- 段 6 归因

def render_attribution(d: ReportData) -> str:
    """§六 段6：PE/PB/PS 三套并列，除数项单独成行；残差 >2% 自动报警。"""
    if not d.attribution:
        return _missing("归因未生成（缺少估值或财务数据）")

    alerts = ""
    if d.attr_alerts:
        alerts = ('<div class="banner miss" style="margin-bottom:12px">'
                  '<strong>归因自检提示</strong>'
                  '<div class="sub">恒等式闭合检查：只能抓浮点误差或缺失值顶替'
                  '（残差数学上必为 0，这是定义使然，不是模型精度）。</div><ul>'
                  + "".join(f"<li>{esc(a)}</li>" for a in d.attr_alerts) +
                  '</ul></div>')

    # P1-5：残差列删除。60 行全是 0.0000% —— 既无信息量，又与「残差是数学闭合」
    # 那条说明自相矛盾（既然说它没信息，为何占一整列）。改为表下汇总一行。
    #
    # ⚠️ v56 第一版这里改错过：表头加上了 `×100`，单元格却仍是 `pct()` 渲染的
    #    `+3.71%`——**表头说「乘以100 的数」、格子里写「百分数」、脚注又举「写 +28.87」**，
    #    三处互相矛盾。正确做法只有一条：既然表头已声明 `Δln(x)×100`，
    #    单元格就必须按**无量纲数字**渲染（`+3.71`），不带百分号。
    #    「%」这个符号专门属于简单收益那几张表，两边不能混用同一个函数。
    head = ("<tr><th>区 · 季度</th>"
            "<th>Δln(cp)<br><span class='sub'>×100</span></th>"
            "<th>PE 估值项<br><span class='sub'>Δln(PE)×100</span></th>"
            "<th>PE 基本面项<br><span class='sub'>Δln(E)×100</span></th>"
            "<th>PB 估值项<br><span class='sub'>Δln(PB)×100</span></th>"
            "<th>PB 基本面项<br><span class='sub'>Δln(B)×100</span></th>"
            "<th>PS 估值项<br><span class='sub'>Δln(PS)×100</span></th>"
            "<th>PS 基本面项<br><span class='sub'>Δln(S)×100</span></th>"
            "<th>除数项<br><span class='sub'>Δln(cp)−Δln(mc)，×100</span></th></tr>")

    def _ln100(x: float | None) -> str:
        """Δln 值 → `×100` 的数字串，**不带百分号**。与表头声明一致。"""
        if x is None:
            return "—"
        v = x * 100
        return f"{'+' if v > 0 else ''}{v:.2f}"
    body = ""
    max_resid = 0.0      # 全表残差绝对值上界（用于表下那一句汇总）
    n_cells = 0
    for zone in ("低区", "次低区", "中区", "次高区", "高区"):
        for n in range(1, 13):
            s = d.attribution.get((zone, n))
            if s is None:
                continue
            def cell(row):
                if row is None or row.dln_multiple is None:
                    return "<td class='na'>—</td><td class='na'>—</td>"
                return (f"<td>{_ln100(row.dln_multiple)}</td>"
                        f"<td>{_ln100(row.dln_fundamental)}</td>")

            resid = None
            for r in (s.pe, s.pb, s.ps):
                if r is not None and r.residual is not None:
                    resid = r.residual
                    break
            if resid is not None:
                max_resid = max(max_resid, abs(resid))
                n_cells += 1
            warn_cls = " class='warnrow'" if any(
                r is not None and r.residual_alert for r in (s.pe, s.pb, s.ps)) else ""
            body += (f"<tr{warn_cls}><td>{zone} · {n}季</td>"
                     f"<td>{_ln100(s.pe.dln_cp if s.pe else None)}</td>"
                     f"{cell(s.pe)}{cell(s.pb)}{cell(s.ps)}"
                     f"<td>{_ln100(s.divisor_term)}</td></tr>")

    if not body:
        return _missing("归因样本不足")

    resid_note = (
        f'<div class="sub" style="margin-top:6px">'
        f'全部 {n_cells} 格残差绝对值上界 '
        f'<b>{max_resid:.2e}</b>（&lt; 1e-12，属浮点量级）。'
        f'残差按定义恒为 0（第二项由点位除以倍数定义而得），'
        f'<b>不占表内一列</b>，也不另设交叉校验项。</div>' if n_cells else "")
    table = resid_note + f'<div class="scroll"><table>{head}{body}</table></div>'

    div = ('<h3>收益侧并列（§3.5.4）</h3>'
           '<div class="sub">分红贡献 = Δln(r_cp) − Δln(cp)，是<b>差额</b>不是归因项；'
           '<b>禁用「股息率 × 年数」线性近似</b>（Q33：12.33 年真实 +134.42%，'
           '线性估 +113.17%，低估 21.2pct）。港美股无 r_cp，只列价格并标注「未含股息」。</div>')


    notes = ('<div class="banner info" style="margin-top:12px">'
             '<strong>必读（口径与陷阱）</strong><ul>'
             '<li><b>本表单位是 <code>Δln(x) × 100</code></b>：'
             '表里写 <code>+28.87</code> 意思是「对数差 0.2887」，'
             '<b>不是收益率 +28.87%</b>。两者在小幅变动时接近，'
             '但在大幅下跌处会严重分叉（跌一半：Δln = −0.693 即 −69.3，'
             '而简单收益是 −50%）。<b>不要把本表数字当收益读</b>。</li>'
             f'<li>{esc(closure_note()).replace("**", "")}</li>'
             '<li><b>除数项单列（Q27）</b>：指数调样、增发、除权<b>以及除息</b>'
             '都会导致点位与总市值脱钩，差额即除数项，<b>不得并进「基本面」</b>。'
             '十年实测 ≈ −58%（<b>对数口径</b>，折百分数约 −44%）。'
             '读的时候注意这个差额里含分红，不只是「换股」。</li>'
             '<li><b><code>mc</code>（总市值）增长 ≠ 投资者收益</b>（Q28）：'
             '十年 mc +138%，ETF 全收益 +56.6%，差额来自调样。'
             '故不用 mc 做归因被解释变量，也不得作收益参考指标。</li>'
             '<li>样本高度重叠，<b>仅作描述，不做显著性检验</b>（§3.11）。</li>'
             '</ul></div>')
    return alerts + table + div + notes


#: 字段名 → 报告里的中文标签（别把 `tracking_error` 直接甩给读者）
FUND_LABELS = {"size": "规模", "fee": "综合费率",
               "tracking_error": "跟踪误差", "date": "数据日期"}


def dedupe_alerts(alerts: Sequence[str]) -> list[str]:
    """同类提示合并成一条并计数。**展示决策，归报告层**。

    真实数据下 12 个 N × 3 套 = 36 行，同类提示每行都同样超限，
    原样列出会刷出几十条一模一样的提示，读者只会跳过——**噪音等于没提示**。
    按「去掉数值后剩下的模板」分组，只保留首条并标出重复次数。

    分组的键把**整数也一起抹掉**：原实现只抹小数，`中区/1季`、`中区/2季`
    抹完仍是两个不同的键，一组都没合并成——测试 `test_dedupe_collapses_same_template`
    就是抓这个的。去重的目的是「同一句话重复 N 遍只说一遍」，序数不同不算不同的话。
    """
    import re as _re
    groups: dict[str, list[str]] = {}
    for a in alerts:
        key = _re.sub(r"[-+]?\d+(?:\.\d+)?", "#", a)
        groups.setdefault(key, []).append(a)
    out: list[str] = []
    for key, items in groups.items():
        if len(items) == 1:
            out.append(items[0])
        else:
            head = items[0].split(" —— ")[0]
            out.append(f"{head} —— 同类共 {len(items)} 行，判据相同，不重复列出")
    return out


# ---------------------------------------------------------------- 段 7 相关性与财务

def render_correlation(d: ReportData) -> str:
    """§3.9：四频率 × 三倍数 × 两口径。**水平值不报显著性。**"""
    if not d.corr_cells:
        return _missing("相关性未计算（缺少 cp 或估值序列）")

    def grid(measure: str) -> str:
        head = "<tr><th>频率</th><th>cp~PE</th><th>cp~PB</th><th>cp~PS</th><th>样本</th></tr>"
        rows = ""
        for freq in ("日", "周", "月", "季"):
            cells = [c for c in d.corr_cells if c.freq == freq and c.measure == measure]
            if not cells:
                continue
            by = {c.multiple: c for c in cells}
            n = max((c.n for c in cells), default=0)
            rows += (f"<tr><td>{freq}</td>"
                     + "".join(f"<td>{ratio(by[m].r) if m in by else '—'}</td>"
                               for m in ("PE", "PB", "PS"))
                     + f"<td>{n}</td></tr>")
        if not rows:
            return ""
        return f'<h3>{measure}</h3><table>{head}{rows}</table>'

    def sig_table() -> str:
        rows = ""
        for c in d.corr_cells:
            if c.measure != "变化率" or c.r is None:
                continue
            ci = (f"[{c.ci_low:+.3f}, {c.ci_high:+.3f}]"
                  if c.ci_low is not None else "—")
            cross = ("是" if (c.ci_low is not None and c.ci_low <= 0 <= c.ci_high) else "")
            rows += (f"<tr><td>{c.freq}</td><td>{c.multiple}</td><td>{ratio(c.r)}</td>"
                     f"<td>{c.n}</td><td>{c.nw_lags}</td><td>{ci}</td><td>{cross}</td></tr>")
        if not rows:
            return ""
        return ('<h3>变化率口径的显著性（Newey-West 95% 区间）</h3>'
                '<div class="scroll"><table><tr><th>频率</th><th>倍数</th><th>r</th>'
                '<th>样本</th><th>NW滞后</th><th>95%CI</th><th>跨0</th></tr>'
                f'{rows}</table></div>')

    def pb_vs_pe() -> str:
        """P17 形式：同频率下 PB 相关性 vs PE 相关性，逐格比大小。

        《投资历程回顾及经验分享》P17 的结论是：点位与 PB 的相关性显著高于与 PE
        （日频 Δln 中位 92.1% vs 78.3%，PB 领先 +13.8），并在 512 只里 415 只
        （81.1%）成立。P17 用的是 512 只指数的**横截面**；本节是**这一只**的时序。
        分母不同，**不可拿单指数的数去对 P17 的中位数**——但「PB 是否也高于 PE」
        这个方向性判断在单指数上依然可读，所以照 P17 的形式给出逐格差值。
        """
        rows = ""
        by_measure: dict[str, list[int]] = {"水平值": [0, 0], "变化率": [0, 0]}
        for measure in ("水平值", "变化率"):
            for freq in ("日", "周", "月", "季"):
                cells = {c.multiple: c for c in d.corr_cells
                         if c.freq == freq and c.measure == measure}
                pe, pb = cells.get("PE"), cells.get("PB")
                if not pe or not pb or pe.r is None or pb.r is None:
                    continue
                diff = pb.r - pe.r
                by_measure[measure][1] += 1
                if diff > 0:
                    by_measure[measure][0] += 1
                mark = "✓" if diff > 0 else ""
                rows += (f"<tr><td>{measure}</td><td>{freq}</td>"
                         f"<td>{ratio(pb.r)}</td><td>{ratio(pe.r)}</td>"
                         f"<td>{diff * 100:+.1f}</td><td>{mark}</td></tr>")
        if not rows:
            return ""
        # ⚠️ 不能把两个口径的格子合起来算一个百分比。实测沪深300：
        # 水平值 4 格全是 PB 低（−5.4~−6.0），变化率 4 格全是 PB 高（+0.5~+4.6）。
        # 合起来正好 4/8 = 50%，会被读成「没有方向」——而真实结构是
        # 「水平值 PB 低、变化率 PB 高」，两个口径方向相反，这个信息量比 50% 大得多。
        parts = []
        for m, (w, t) in by_measure.items():
            if not t:
                continue
            if w == t:
                v = "PB 全部更高"
            elif w == 0:
                v = "PB 全部更低"
            elif w * 2 > t:
                v = "PB 多数更高"
            elif w * 2 < t:
                v = "PB 多数更低"
            else:
                v = "高低各半"
            parts.append(f"<li><b>{m}</b>：{t} 格中 {w} 格 PB 更高（{v}）</li>")
        concl = ('<p class="sub"><b>分口径看</b>（两个口径方向可以相反，合起来算百分比会抹掉这个信息）：</p>'
                 f'<ul class="sub">{"".join(parts)}</ul>')
        return ('<h3>PB 与 PE 的相关性对照（P17 形式）</h3>'
                '<div class="scroll"><table><tr><th>口径</th><th>频率</th>'
                '<th>cp~PB</th><th>cp~PE</th><th>PB−PE（百分点）</th><th>PB 更高</th></tr>'
                f'{rows}</table></div>' + concl +
                '<div class="banner warn" style="margin-top:10px">'
                '<strong>与 P17 的分母不同（必读）</strong>：P17 的「日频 Δln 中位 92.1% vs 78.3%、'
                'PB 领先 +13.8、512 只里 415 只成立」是 <b>512 只指数的横截面中位数</b>；'
                '上表是<b>这一只指数自己的时序</b>（每个频率只有一对数）。'
                '所以上表的差值只能回答「<b>这一只</b>是否也是 PB 更高」，'
                '<b>不能拿去和 P17 的中位数比大小，也不能据此说全市场如何</b>。</div>')

    explain = ('<div class="banner info" style="margin-top:12px">'
               '<strong>两列都要看，缺一个就会读错</strong><ul>'
               '<li><b>水平值只有 0.1~0.4</b>：点位这二十年整体往上走（有趋势），'
               'PE 却大致在 10~20 之间来回。两条线各走各的长趋势，'
               '所以「点位高的年份」不一定是「估值高的年份」。'
               '<b>这个数小，不代表点位和估值没关系</b>，只代表两个绝对水平不同步。</li>'
               '<li><b>变化率有 0.87~0.96</b>：把两条线的走势各取掉，只看「今天比昨天变了多少」，'
               '涨跌几乎完全同步。<b>这才是「点位涨是不是因为估值涨」要看的数</b>。</li>'
               '<li><b>水平值不报显著性</b>：序列带长期趋势，不满足平稳假设，'
               '算出来的区间没有意义，<b>宁可不给</b>。</li>'
               '<li>变化率用 <b>Newey-West</b>：相邻两天的涨跌互相牵扯，'
               '普通 t 检验会把「自己跟自己相关」当成新信息，把区间算窄。</li>'
               '<li><b>与持有期样本自相关是两件事</b>（Q30）：本节是「点位与估值两个变量之间」'
               '的相关，§3.10 是「持有期收益样本彼此之间」的自相关，<b>结论不可互引</b>。</li>'
               '</ul></div>')

    return grid("水平值") + grid("变化率") + sig_table() + pb_vs_pe() + explain


def render_fundamentals(d: ReportData) -> str:
    """§3.6 / §3.8 / §3.14-（6）：三指标分位 + 环比。"""
    if not d.fin_summary:
        return _missing(d.fin_warn or "财务数据不可用（可能超出接口可回溯范围）")

    # ⚠️ 必须单列「分位分母」一列：财务分位的分母是**该字段出过分位的期数**，
    #    暖机 21 期之后所剩无几（中证酒净利润 45 期里只有 25 期能出分位）。
    #    不写分母，「分位 66%」会被读成「在很长的历史里排 66%」，
    #    实际可能只是「在 25 个季度里排 66%」——分母不同，含义完全不同。
    head = ("<tr><th>指标</th><th>季数</th><th>分位分母</th><th>起</th><th>止</th>"
            "<th>最新值</th><th>分位</th><th>环比</th><th>可用</th><th>说明</th></tr>")
    body = ""
    for s in d.fin_summary:
        ok = "<span class='tag ok'>是</span>" if s.enough_for_percentile else \
             "<span class='tag warn'>财务数据不足</span>"
        # ⚠️ v56：财务是**季频**数据，展示精度必须跟数据频率匹配。
        #    v55 环比给到 2 位小数（−4.03%）、分位给到 1 位（65.9%），
        #    这是「拿季频数据装日频精度」——同一份财报两个季度的数字
        #    在第四位小数上没有任何意义，写成那样只会让读者误以为
        #    这个数是精细测量来的。现降为：环比 1 位、分位整数。
        qoq_cell = (pct(s.latest_qoq, 1, signed=True, already=True)
                    if s.latest_qoq is not None else "<span class='na'>N/A</span>")
        pct_cell = ("—" if s.latest_pct is None
                    else f"{s.latest_pct * 100:.0f}%")
        body += (f"<tr><td>{esc(s.label)}</td><td>{s.quarters}</td>"
                 f"<td>{s.n_percentile or '—'}</td>"
                 f"<td>{esc(s.first_period.isoformat()) if s.first_period else '—'}</td>"
                 f"<td>{esc(s.last_period.isoformat()) if s.last_period else '—'}</td>"
                 f"<td>{_big_money(s.latest)}</td><td>{pct_cell}</td>"
                 f"<td>{qoq_cell}</td>"
                 f"<td>{ok}</td>"
                 f"<td style='text-align:left'>{esc(s.note)}</td></tr>")

    qoq_parts = ""
    for fld, label in (("np_ttm", "净利润TTM"), ("equity", "净资产"),
                       ("revenue_ttm", "营业总收入TTM")):
        g = d.fin_qoq.get(fld)
        if not g:
            continue
        rows = ""
        for k in ("正基数", "负基数"):
            v = g.get(k) or {}
            if not v.get("count"):
                continue
            rows += (f"<tr><td>{k}</td><td>{v['count']}</td>"
                     f"<td>{pct(v.get('mean'), 2, signed=True, already=True)}</td>"
                     f"<td>{pct(v.get('median'), 2, signed=True, already=True)}</td></tr>")
        if rows:
            qoq_parts += (f'<h3>{label} 环比分布（按上期基数符号分组）</h3>'
                          '<table><tr><th>基数</th><th>季数</th><th>均值</th>'
                          f'<th>中位数</th></tr>{rows}</table>')

    note = ('<div class="banner info" style="margin-top:12px">'
            '<strong>口径说明</strong><ul>'
            '<li>分位是<b>季频</b>，不铺成日频——财务 TTM 为季频阶跃信号，'
            '铺为日频会伪增样本（§3.8）。</li>'
            '<li><b>暖机：攒够 20 期才出第 1 个分位</b>，名义上是「第 21 季起」。'
            '但财务 TTM 早期有随机空洞（净利润/营收各缺 6~7 期），'
            '<b>所以净利润与营收实际要到第 27~28 季才出第一个分位</b>，'
            '净资产无空洞、严格第 21 季——<b>三个字段的起算季位不一样</b>，'
            '上表「说明」列已按字段逐个写出真实季位，<b>不要用统一数字套</b>。'
            '各指数财务起点差异极大，<b>不得假设统一起点</b>；'
            '暖机不足的字段标注「财务数据不足」，<b>不得用短样本硬算</b>。</li>'
            '<li>环比 <code>g = (本 − 上) / |上| × 100%</code>；'
            '上期 = 0 → N/A；其余照算不设阈值、不剔除（Q10 / Q29）。</li>'
            '<li><b>负基数时 g 是变化倍数不是收益率，不与正基数样本求均值</b>'
            '（上表已按基数符号分组）。</li>'
            '<li>可见性按 <code>reportDate</code>（实际披露日）判定，'
            '不用 <code>standardDate</code>（§3.7 / Q13），取原始值 <code>t</code> 不取 <code>t_r</code>。</li>'
            '<li>标注：季频分位样本少，端点含义弱于日频。</li>'
            '</ul></div>')

    return (f'<div class="scroll"><table>{head}{body}</table></div>'
            f'{qoq_parts}{render_fin_distribution(d)}{note}')


def render_fin_distribution(d: ReportData) -> str:
    """《投资历程回顾及经验分享》P18 的四张表的**单指数版本**。

    P18 原表是 326 只指数的横截面分布（776,054 个观测）。这里按甲方要求
    只搬**统计形式**（七段分位占比 / 六段环比占比 / 上涨占比 / p10-p90），
    样本是这一只指数自己的几十个季度。

    ⚠️ 分母不同 ⇒ 百分比含义不同，报告里必须写清，否则读者会把
    「这只指数 47% 的季度处于 ≥95% 分位」读成「全市场 47% 的观测处于极高分位」。
    """
    if not d.fin_points:
        return ""

    blocks = []
    for fld, label, tno in (("equity", "净资产", 1), ("np_ttm", "净利润TTM", 3)):
        pdist = fund_mod.pct_distribution(d.fin_points, fld)
        qdist = fund_mod.qoq_bins(d.fin_points, fld)

        # ---- 表1/表3：分位分布
        if pdist["n"]:
            bin_head = "".join(f"<th>{esc(b['label'])}</th>" for b in pdist["bins"])
            bin_cell = "".join(f"<td>{b['share'] * 100:.1f}%</td>" for b in pdist["bins"])
            pct_tbl = (
                f'<table><tr><th colspan="2">表{tno}　{esc(label)} · 分位分布</th></tr>'
                f'<tr><td>样本点</td><td>本指数 {pdist["n"]} 期有效分位</td></tr>'
                f'<tr><td>分位 均值 / 中位</td><td>{pdist["mean"] * 100:.1f}% / '
                f'{pdist["median"] * 100:.1f}%</td></tr>'
                f'<tr><td>&lt;50% 占比</td><td>{pdist["lt50"] * 100:.1f}%</td></tr>'
                f'<tr><td>≥95% 占比</td><td>{pdist["ge95"] * 100:.1f}%</td></tr>'
                f'<tr><td>≥99% 占比</td><td>{pdist["ge99"] * 100:.1f}%</td></tr>'
                f'</table>'
                f'<table><tr><th>区间</th>{bin_head}</tr>'
                f'<tr><td>占比</td>{bin_cell}</tr></table>'
            )
            # 小样本告警：期数太少时分段占比没有统计意义（v45 新增）。
            # 阈值 20 与「暖机 20 季」同源——一只指数至少要活过 20 个有效分位季，
            # 七段分布才有每段约 3 个样本的底子。低于此值必须显式说不能作结论，
            # 否则「[40,60%) 占 71.4%」这种数字会被当成结论读。
            note = ""
            if pdist["n"] < 20:
                note += (f'<p class="sub" style="color:#b45309">⚠️ 样本仅 {pdist["n"]} 期，'
                         f'七段里平均每段不足 3 期，<b>分段占比不可作结论</b>，'
                         f'只说明这一段历史落在哪些位置。</p>')
            if fld == "equity":
                diag = fund_mod.flat_asset_pct_distribution(d.fin_points)
                if diag["flag"]:
                    note += (f'<p class="sub">解读：分位分布<b>结构性偏高</b>'
                             f'（中位 {diag["median"] * 100:.1f}%，&lt;50% 仅占 '
                             f'{diag["lt50"] * 100:.1f}%），根因为净资产长期单边上滚——'
                             f'这是资产负债表科目的常态，不代表「贵」。</p>')
            pct_tbl += note
        else:
            pct_tbl = (f'<p class="sub">表{tno}　{esc(label)} · 分位分布：'
                       f'{esc(pdist["note"])}</p>')

        # ---- 表2/表4：环比增速分布
        if qdist["n"]:
            q_head = "".join(f"<th>{esc(b['label'])}</th>" for b in qdist["bins"])
            q_cell = "".join(f"<td>{b['share'] * 100:.1f}%</td>" for b in qdist["bins"])
            qoq_tbl = (
                f'<table><tr><th colspan="2">表{tno + 1}　{esc(label)} · 季度环比增速（QoQ）</th></tr>'
                f'<tr><td>环比期数</td><td>本指数 {qdist["n"]} 期</td></tr>'
                f'<tr><td>上涨占比</td><td>{qdist["up_share"] * 100:.1f}%</td></tr>'
                f'<tr><td>中位 / 均值</td><td>{qdist["median"]:+.2f}% / {qdist["mean"]:+.2f}%</td></tr>'
                f'<tr><td>p10 / p90</td><td>{qdist["p10"]:+.2f}% / {qdist["p90"]:+.2f}%</td></tr>'
                f'</table>'
                f'<table><tr><th>区间</th>{q_head}</tr>'
                f'<tr><td>占比</td>{q_cell}</tr></table>'
            )
            if qdist["n"] < 20:
                qoq_tbl += (f'<p class="sub" style="color:#b45309">⚠️ 样本仅 {qdist["n"]} 期，'
                            f'六段占比不可作结论。</p>')
            if qdist["note"]:
                qoq_tbl += f'<p class="sub">{esc(qdist["note"])}</p>'
        else:
            qoq_tbl = (f'<p class="sub">表{tno + 1}　{esc(label)} · 环比：'
                       f'{esc(qdist["note"])}</p>')

        blocks.append(f'<div class="cols2">{pct_tbl}{qoq_tbl}</div>')

    if not blocks:
        return ""

    head = ('<h3>财务分位与环比分布（分段占比）</h3>'
            '<div class="banner warn"><strong>分母说明（必读）</strong>：'
            '本节形式取自《投资历程回顾及经验分享》P18，但 P18 的分母是 '
            '<b>326 只指数 / 776,054 个观测</b>（横截面），本报告的分母是'
            '<b>这一只指数自己的季数</b>（时序）。所以同样写「≥95% 占比 47.1%」：'
            'P18 指的是<b>全市场 47.1% 的观测</b>处于极高分位，'
            '本节指的是<b>这只指数自己 47.1% 的季度</b>处于极高分位。'
            '两者不可互相比对，也不能拿来判断「市场贵不贵」。</div>')
    return head + "".join(blocks)


# ---------------------------------------------------------------- 组装

def build_html(d: ReportData) -> str:
    """v93：页头 + 必读声明 + 五章（章内小节 1.1 / 2.1 / …）。"""
    body: list[str] = [render_header(d), render_declarations(d)]
    body.append(_section("一", "指数编制方案与跟踪基金",
                         render_scheme(d) + render_funds(d)))
    body.append(_section("二", "统计历史按当下估值买入后持有不同期限的胜率和盈亏",
                         render_buy_window(d)))
    body.append(_section("三", "统计历史分别按估值五分区买入后持有不同期限的胜率和盈亏",
                         _render_zone_chart(d) + _render_zone_spans(d) + render_matrix(d)))
    body.append(_section("四", "指数点位涨跌归因",
                         "<h3>4.1 指数点位与 PE-TTM/PB-TTM/PS-TTM 相关性</h3>"
                         + render_correlation(d)
                         + "<h3>4.2 指数点位涨跌贡献拆解（按 PE-TTM/PB-TTM/PS-TTM 及对应财务指标）</h3>"
                         + render_attribution(d)
                         + "<h3>4.3 财务指标分位与季度环比</h3>"
                         + render_fundamentals(d)))
    if d.bt_html:
        body.append(_section("五", "估值分位纪律回测（PE / PB / PS / DYR 四套并列）",
                             "<h3>5.1 四套估值分位纪律并列</h3>" + d.bt_html))

    extra_notes = ""
    if d.notes:
        extra_notes = ('<div class="foot"><strong>补充说明</strong><ul>'
                       + "".join(f"<li>{esc(n)}</li>" for n in d.notes)
                       + "</ul></div>")

    foot = (f'<div class="foot">'
            f'生成时间 {esc(d.generated_at.strftime("%Y-%m-%d %H:%M:%S"))}　·　'
            f'版本 {esc(d.version)}　·　'
            f'数据源 理杏仁开放平台　·　'
            f'本报告为量化统计工具输出，<b>不构成任何投资建议</b>。'
            f'</div>')

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(d.full_name or d.name or d.code)} · 指数投资分析</title>
<style>{CSS}</style></head>
<body><div class="wrap">{''.join(body)}{extra_notes}{foot}</div></body></html>
"""



def write(path: Path, d: ReportData) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build_html(d), encoding="utf-8")
    return path


# ---------------------------------------------------------------- 附件 CSV

def write_csv_attachments(out_dir: Path, d: ReportData) -> list[Path]:
    """§六 附件 CSV：明细 / 汇总 / 逐笔。

    · `汇总.csv`：360 格（3 指标 × 5 区 × 12 期 × 两口径 已扁平到列）
    · `明细.csv`：逐交易日的分位（由调用方另行提供时写）
    · `逐笔.csv`：每笔持有期记录
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    if d.matrix:
        # CSV 列名取自 IND_HEADERS 的**纯文本键**（第 0 列），不是 HTML 表头。
        # v28 前从 HTML 表头正则剥标签，剥出「盈亏比(总和(期望用))」这种畸形名，
        # 而且与末尾手写的「盈亏比(总和)」重复。键名与 as_row() 一致才不会有歧义。
        cols = ["指标", "区", "季度"] + [k for k, _ in IND_HEADERS] + \
               ["名义N", "有效N(跨度口径)", "有效N(连续满块)", "独立窗口数", "落窗年份数",
                "样本起", "样本止", "σ", "CI下", "CI上",
                "CI是否披露", "CI未披露原因",
                "块长(交易日)", "胜数", "败数", "零收益",
                "收益率(截尾均值)", "收益率(几何)",
                "盈亏比(字面)", "降级"]
        lines = [",".join(_csv(x) for x in cols)]
        for (zone, n, m), b in sorted(d.matrix.items()):
            r = b.as_row()
            # ⚠️ v55 的 P0-3：HTML 在「有效N<10」时把 CI 显示成「不报」，
            #    CSV 却照抄 b.ci_low/b.ci_high，白纸黑字给出一个网页上明确拒绝
            #    披露的区间。同一份报告的两份附件互相矛盾，复核者会默认 CSV 是原始值
            #    更可信，反而更容易被骗。现改为**共用 ci_disclosable() 一个判据**，
            #    并额外写两列（是否披露 / 未披露原因），让 CSV 自解释。
            show_ci = ci_disclosable(b)
            ci_lo = _num(b.ci_low) if show_ci else ""
            ci_hi = _num(b.ci_high) if show_ci else ""
            if show_ci:
                ci_flag, ci_why = "1", ""
            elif b.n_blocks < MIN_BLOCKS_FOR_CI:
                ci_flag, ci_why = "0", (f"可重抽块 {b.n_blocks}<{MIN_BLOCKS_FOR_CI}")
            else:
                ci_flag, ci_why = "0", (f"bootstrap 未产出区间"
                                        f"（{b.n_blocks} 块可抽，原因见 σ 与块长）")
            vals = ([m, zone, n]
                    + [_num(r.get(k)) for k, _ in IND_HEADERS]
                    + [b.n_nominal, b.n_effective, b.n_blocks, b.n_windows, b.n_years,
                       b.span_first.isoformat() if b.span_first else "",
                       b.span_last.isoformat() if b.span_last else "",
                       _num(b.sigma), ci_lo, ci_hi,
                       ci_flag, ci_why,
                       b.holding_steps, b.n_win, b.n_loss, b.n_zero,
                       _num(b.ret_trimmed), _num(b.ret_geometric),
                       _num(b.plr_raw_mean),
                       "1" if b.degraded else "0"])
            # 列数必须与表头严格相等。v32 曾在表头手写一遍、行数据手写一遍，
            # 结果多出一列把「标注」顶掉，整表右移。这里用断言把它钉死。
            assert len(vals) == len(cols), (
                f"CSV 列数不匹配：cols={len(cols)} vals={len(vals)}")
            lines.append(",".join(_csv(x) for x in vals))
        # ⚠️ 文件名必须带指数代码。v28 前固定叫「汇总.csv」，
        # 同一报告目录里跑第二个指数就把第一个覆盖掉——
        # 实测跑完恒生再跑标普，恒生的附件已经没了。
        # 同名覆盖是静默的，用户只会发现"少了一个文件"，不会想到是被覆盖。
        code_s = _safe_label((d.code or "index").replace(".", "_")) or "index"
        label = _safe_label(d.name)
        # v47 命名：简称 + 代码 + 汇总 + 日期，与 HTML 主报告（简称_代码_分析报告_日期）同序，
        # 这样按名称排序时同一指数的 HTML 与 CSV 是相邻的两行。
        day = f"_{d.data_through:%Y%m%d}" if d.data_through else ""
        p = out_dir / (f"{label + '_' if label else ''}"
                       f"{code_s}"
                       f"{'_合成数据' if d.synthetic else ''}"
                       f"_汇总{day}.csv")
        p.write_text("\n".join(lines), encoding="utf-8-sig")
        written.append(p)

    return written


def _safe_label(name: str) -> str:
    """把指数名变成可安全做文件名的片段（v47）。与 run.py 同名函数同义。

    只保留汉字/字母/数字；其余（空格、`/\\:*?"<>|`、`&`、`.`）并成一个下划线。
    """
    if not name:
        return ""
    out: list[str] = []
    for ch in name:
        out.append(ch if ch.isalnum() else "_")
    s = "".join(out)
    while "__" in s:
        s = s.replace("__", "_")
    return s.strip("_")[:24]


def _num(x: Any) -> str:
    if x is None:
        return ""
    if isinstance(x, float):
        return f"{x:.6f}"
    return str(x)


def _csv(x: Any) -> str:
    s = _num(x) if not isinstance(x, str) else x
    if any(ch in s for ch in ',"\n'):
        return '"' + s.replace('"', '""') + '"'
    return s
