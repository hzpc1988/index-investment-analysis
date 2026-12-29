#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑤ 报告层：单文件 HTML（自包含，图表内联，离线可开）

口径来源：指数投资分析Skill方案.md §六（交付形态）、§3.14（覆盖度）、§3.13（输出指标）

**版面（v93 改版）：页头 + 必读声明 + 五章；章内小节按 1.1 / 2.1 … 编号**：

| 段 | 内容 | 关键要求 |
|---|---|---|
| 0 页头 | 指数全称 + 代码 + 最新交易日 + 最新分位 + 分区 | 一眼看到"现在什么位置" |
| 必读声明 | 数据源 / 截止日 / 扩张窗口口径 / 三项固定声明 | 页头下方，**不可折叠、不可省略** |
| 2 编制方案 | 6 行表 + 成分股清单折叠 | 基准日/基点人工补录 + 来源 + 日期 |
| 3 跟踪基金 | 代码/名称/规模/费率/跟踪误差/是否 ETF | 按规模降序；空缺留 `—` 不猜 |
| 4 最新分位买入区间 | `20% → [17.5%, 22.5%]`，落窗交易日数 + 持有 1~12 季指标表 + 3-(4) 窗口归因 | 独立样本 < 30 打降级标 |
| 5 五档 × 12 期主表 | 3 指标 × 5 区 × 12 期 × 均值/中位 = 360 格 | **唯一一张大表，不拆不复制** |
| 6 归因 | PE/PB/PS 各按自身分位分区独立取样、分指标成表；除数项单独成行 | 残差 >2% 自动报警 |
| 7 相关性与财务分位 | 四频率相关性表 + 三指标分位图与环比 | 水平值只报 r 与样本数；变化率给启发式参考区间 |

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
.sec-no{color:var(--acc);font-size:20px;font-weight:700;letter-spacing:.06em}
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

# ---------------------------------------------------------------- v255 视觉改版
CSS += r"""
/* ================================================================
   v255 Editorial Light：让报告像一份可读的研究简报
   只覆盖视觉，不改任何数据/版面结构
   ================================================================ */
:root{
  --bg:#f4f0e6; --card:#fffdf8; --card2:#f8f3e8; --bd:#ddd4c3;
  --fg:#1d2b24; --fg2:#627067; --fg3:#8a958a;
  --acc:#1f6b4a; --acc2:#b98a3c;
  --up:#b23a3a; --dn:#1f7a52; --warn:#a66a1f; --err:#b23a3a;
  --low:#1f6b43; --low2:#5f9d74; --mid:#78857b;
  --high2:#c28943; --high:#a94b44;
  --shadow:0 10px 28px rgba(60,48,25,.06);
}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{
  margin:0;color:var(--fg);
  background:
    radial-gradient(900px 420px at 8% -8%, #fffdf6 0%, transparent 60%),
    radial-gradient(800px 380px at 100% 0%, #eef4ec 0%, transparent 55%),
    var(--bg);
  font:15px/1.72 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  -webkit-font-smoothing:antialiased;
}
.wrap{max-width:1480px;margin:0 auto;padding:30px 28px 78px}
h1,h2,h3{font-weight:650;color:var(--fg)}
h2{font-size:22px;line-height:1.35;margin:0}
h3{font-size:15.5px;color:#45574c;margin:26px 0 10px;letter-spacing:.01em}
.sub{color:var(--fg2);font-size:13px}
a{color:var(--acc);text-decoration:none}
a:hover{text-decoration:underline}
.mono{font-variant-numeric:tabular-nums;font-feature-settings:"tnum"}

/* 页头 */
.hero-card{
  background:linear-gradient(135deg,#fffef9 0%,#fbf5e7 55%,#edf4ec 100%);
  border:1px solid var(--bd);border-radius:26px;
  padding:30px 34px 26px;margin-bottom:18px;
  box-shadow:0 20px 55px rgba(60,48,25,.09);
  position:relative;overflow:hidden;
}
.hero-card:before{content:"";position:absolute;left:0;top:0;width:100%;height:4px;
  background:linear-gradient(90deg,var(--acc),#82b69a,var(--acc2))}
.eyebrow{font-size:10.5px;letter-spacing:.22em;text-transform:uppercase;
  color:var(--acc);font-weight:800;margin-bottom:4px}
.hero-card h1{font-family:Georgia,"Songti SC","Noto Serif CJK SC",serif;
  font-size:40px;line-height:1.14;letter-spacing:-1.1px;margin:6px 0 6px;color:#17271e}
.hero-sub{color:var(--fg2);font-size:13px;margin-bottom:18px}
.hero-meta{display:flex;flex-wrap:wrap;gap:7px;margin-bottom:18px}
.pillx{display:inline-flex;align-items:center;gap:5px;background:#f2ecdd;
  border:1px solid #e0d6c2;border-radius:999px;padding:4px 11px;color:#56665a;font-size:11.5px}
.pillx b{color:#233b2c}

/* 四张核心卡 */
.headline{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}
.kpi{background:var(--card);border:1px solid var(--bd);border-radius:13px;
  padding:14px 16px;box-shadow:0 4px 14px rgba(60,48,25,.035)}
.kpi .k{color:var(--fg2);font-size:11px;letter-spacing:.04em;margin-bottom:5px;font-weight:650}
.kpi .v{font-size:28px;font-weight:750;line-height:1.12;color:#1a2c21;font-variant-numeric:tabular-nums}
.kpi.metric .v{font-size:30px}
.kpi.metric .line{color:var(--fg2);font-size:12.5px;margin-top:7px;display:flex;gap:7px;align-items:center;flex-wrap:wrap}
.kpi.metric .line b{color:#1d3a29}
.headline .kpi:nth-child(1){border-top:3px solid #7d8b83}
.headline .kpi:nth-child(2){border-top:3px solid var(--low)}
.headline .kpi:nth-child(3){border-top:3px solid var(--low2)}
.headline .kpi:nth-child(4){border-top:3px solid var(--acc2)}

/* 提示条 */
.banner{border-radius:12px;padding:14px 18px;border:1px solid;margin:12px 0;
  box-shadow:0 3px 12px rgba(60,48,25,.03)}
.banner.decl{background:#fffaf0;border-color:#e2cd9f;color:#6d4a18}
.banner.miss{background:#fff5f2;border-color:#e5bdb5;color:#8a2f27}
.banner.info{background:#f1f7f4;border-color:#bdd8c9;color:#275440}
.banner strong{letter-spacing:.01em}
.banner ol,.banner ul{margin:6px 0 0;padding-left:22px}
.banner li{margin:4px 0}
.tag{display:inline-block;padding:2px 9px;border-radius:999px;font-size:11px;
  background:#f1eddf;border:1px solid #ded4c1;color:#5b6a5d}
.tag.warn{color:#8a5a1f;border-color:#e4c997;background:#fff8e9}
.tag.err{color:#8f2f27;border-color:#e4b7af;background:#fff3f0}
.tag.ok{color:#1f6b4a;border-color:#bdd8c9;background:#edf7f0}

/* 目录 */
.toc{display:flex;flex-wrap:wrap;gap:5px;align-items:center;
  background:rgba(255,253,247,.90);border:1px solid var(--bd);border-radius:14px;
  padding:8px 10px;margin:16px 0 4px;position:sticky;top:8px;z-index:20;
  backdrop-filter:blur(14px);box-shadow:0 8px 24px rgba(60,48,25,.06)}
.toc b{color:#8a7550;font-size:10px;letter-spacing:.12em;margin:0 6px 0 4px;font-weight:800}
.toc a{color:#425548;font-size:11.5px;padding:5px 10px;border-radius:999px;transition:.15s}
.toc a:hover{background:#edf3e9;color:#1e3527;text-decoration:none}

/* 章节卡片 */
section{margin:24px 0;background:rgba(255,253,248,.76);border:1px solid var(--bd);
  border-radius:18px;padding:22px 24px 24px;box-shadow:var(--shadow);scroll-margin-top:76px}
.sec-head{display:flex;align-items:center;gap:12px;margin-bottom:16px;
  border-bottom:1px solid #e7decb;padding-bottom:13px}
.sec-no{display:inline-flex;align-items:center;justify-content:center;
  width:34px;height:34px;border-radius:50%;background:var(--acc);color:#fff;
  font-size:14px;font-weight:800;letter-spacing:0;flex:0 0 auto;
  box-shadow:0 5px 12px rgba(31,107,74,.18)}
.card{background:var(--card);border:1px solid var(--bd);border-radius:14px;padding:18px 20px}

/* 表格 */
table{border-collapse:separate;border-spacing:0;width:100%;font-size:13px;
  color:#28382e;font-variant-numeric:tabular-nums}
th,td{padding:9px 11px;text-align:right;border-bottom:1px solid #eae2d2;
  white-space:nowrap;vertical-align:middle}
th{color:#506255;font-weight:700;font-size:11.5px;background:#f0eadc;
  position:sticky;top:0;z-index:3;letter-spacing:.01em}
td:first-child,th:first-child{text-align:left}
tbody tr:nth-child(even) td{background:#fbf7ee}
tbody tr:hover td{background:#f2f7ef}
tbody tr:last-child td{border-bottom:0}
.scroll{overflow:auto;max-height:640px;border:1px solid var(--bd);border-radius:12px;
  background:#fffdf8;box-shadow:inset 0 0 0 1px rgba(255,255,255,.4)}
.scroll table{font-size:12.5px}
.scroll thead th{background:#efe8d9;z-index:5}
.scroll::-webkit-scrollbar{height:9px;width:9px}
.scroll::-webkit-scrollbar-thumb{background:#c9bfab;border-radius:9px;border:2px solid #fffdf8}
.scroll::-webkit-scrollbar-track{background:#f3eee2}
.scroll table td:first-child,.scroll table th:first-child{
  position:sticky;left:0;z-index:2;background:#fffdf8;
  box-shadow:1px 0 0 #e9e1d1}
.scroll thead th:first-child{z-index:6;background:#efe8d9}

/* 图表 */
.chart{background:#fffdf7;border:1px solid var(--bd);border-radius:14px;
  padding:14px 16px;margin:14px 0;overflow:auto;box-shadow:0 4px 14px rgba(60,48,25,.035)}
.chart .cap{color:#657267;font-size:12px;margin-bottom:8px;font-weight:650}
.chart svg{display:block;width:100%;height:auto;min-width:720px}
.chart svg text{fill:#617066!important;font-family:-apple-system,"Microsoft YaHei",sans-serif}
.chart svg line{stroke:#d9d1c1!important}
.legend{display:flex;gap:18px;color:var(--fg2);font-size:11.5px;margin:5px 0 0;flex-wrap:wrap}
.legend i{display:inline-block;width:14px;height:3px;vertical-align:middle;margin-right:5px;border-radius:2px}

/* 折叠块 */
details{border:1px solid var(--bd);border-radius:12px;padding:11px 15px;
  background:#fbf7ed;margin:13px 0}
details[open]{background:#fffdf8;box-shadow:0 4px 14px rgba(60,48,25,.035)}
summary{cursor:pointer;color:#425548;font-size:13px;font-weight:600}
summary:hover{color:var(--acc)}
summary::-webkit-details-marker{color:var(--acc2)}

/* 状态/脚注 */
.zonechip{display:inline-block;padding:2px 11px;border-radius:999px;font-size:12px;color:#fff;font-weight:650}
.degraded{color:#a66a1f}
.errtext{color:#a33a32}
.oktext{color:#1f6b4a}
.warnrow td{background:#fff8ea!important;color:#7a4e18}
.bar{height:8px;background:#eee7d8;border-radius:5px;overflow:hidden;margin-top:8px}
.bar>i{display:block;height:100%;background:linear-gradient(90deg,var(--acc),#7db79b);border-radius:5px}
.foot{color:#8a958a;font-size:11.5px;margin-top:38px;border-top:1px solid #e3daca;padding-top:16px;line-height:1.8}

@media(max-width:1100px){
  .headline{grid-template-columns:repeat(2,minmax(0,1fr))}
  .hero-card h1{font-size:34px}
  .wrap{padding:20px 16px 56px}
  section{padding:18px 16px}
}
@media(max-width:640px){
  .headline{grid-template-columns:1fr}
  .hero-card{padding:22px 20px}
  .hero-card h1{font-size:28px}
  .toc{position:static;gap:3px}
  .toc a{font-size:10.5px;padding:4px 7px}
  th,td{padding:7px 8px}
}
@media print{
  body{background:#fff}
  .toc{display:none}
  section{box-shadow:none;break-inside:avoid}
  .hero-card{box-shadow:none}
}
"""




# ---------------------------------------------------------------- v139 视觉覆盖
CSS += r"""
:root{
  --bg:#f6f3ea; --card:#fffdf8; --card2:#f7f3e9; --bd:#e4ddcd;
  --fg:#1e2b22; --fg2:#68766b; --fg3:#96a197;
  --acc:#2f6b47; --up:#b23a34; --dn:#1d7d52; --warn:#a66a18; --err:#b23a34;
  --low:#2f7d4f; --low2:#73b783; --mid:#aeb5aa; --high2:#d99a55; --high:#b9423d;
}
*{box-sizing:border-box}
body{margin:0;background:
  radial-gradient(1100px 620px at 8% -10%,#e8f0df 0%,transparent 58%),
  radial-gradient(900px 520px at 100% 0%,#f7e9d9 0%,transparent 55%),var(--bg);
  color:var(--fg);font:14.5px/1.68 -apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans CJK SC","PingFang SC","Microsoft YaHei",sans-serif;
  -webkit-font-smoothing:antialiased}
.wrap{max-width:1480px;margin:0 auto;padding:34px 28px 76px}
.hero-card{background:linear-gradient(150deg,#fffef9 0%,#fbf6eb 100%);
  border:1px solid var(--bd);border-radius:24px;padding:28px 32px 24px;
  box-shadow:0 18px 50px rgba(62,52,26,.08);margin-bottom:22px}
.eyebrow{font-size:10.5px;letter-spacing:.2em;text-transform:uppercase;color:var(--acc);font-weight:800}
.hero-card h1{font-family:Georgia,"Songti SC","Noto Serif CJK SC",serif;font-size:40px;line-height:1.16;
  letter-spacing:-1.1px;margin:8px 0 8px;color:#1b2b21;font-weight:600}
.hero-sub{color:var(--fg2);font-size:13px;margin-bottom:16px}
.hero-meta{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:18px}
.pillx{display:inline-flex;align-items:center;gap:5px;background:#f3f0e6;border:1px solid #e4ddcd;
  border-radius:999px;padding:4px 10px;color:#59675c;font-size:11px}
.pillx b{color:#26382c;font-weight:700}
.headline{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}
.kpi{background:#fbf8ef;border:1px solid #e7e1d2;border-radius:14px;padding:14px 16px}
.kpi .k{color:#7b877c;font-size:10.5px;font-weight:700;letter-spacing:.05em;margin-bottom:5px}
.kpi .v{font-size:24px;font-weight:700;font-variant-numeric:tabular-nums;letter-spacing:-.3px}
.kpi.metric .v{font-size:28px}
.kpi .line{color:#7a867b;font-size:11.5px;margin-top:6px;display:flex;gap:7px;align-items:center;flex-wrap:wrap}
.sub{color:var(--fg2);font-size:12.5px}
.mono{font-variant-numeric:tabular-nums;font-feature-settings:"tnum"}
.tag{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;
  background:#f1eee3;border:1px solid #e3ddcf;color:#68756a}
.tag.warn{color:#8a5b13;border-color:#e3c58c;background:#fbefd9}
.tag.err{color:#9b2e29;border-color:#e3b4ae;background:#fbe9e6}
.tag.ok{color:#1d6c49;border-color:#b5d8c2;background:#e7f3ea}
.zonechip{display:inline-block;padding:2px 10px;border-radius:999px;font-size:11.5px;color:#fff;font-weight:600}
.zone-低区{background:#2f7d4f}.zone-次低区{background:#73b783;color:#183d24}
.zone-中区{background:#aeb5aa;color:#26302a}.zone-次高区{background:#d99a55;color:#43260c}
.zone-高区{background:#b9423d}
section{margin:34px 0;scroll-margin-top:18px}
.sec-head{display:flex;align-items:center;gap:14px;margin-bottom:16px;padding-bottom:13px;
  border-bottom:1px solid #e6dfd0}
.sec-no{display:inline-flex;align-items:center;justify-content:center;width:40px;height:40px;
  flex:0 0 40px;border-radius:50%;background:#20352a;color:#fff;font-family:Georgia,serif;
  font-size:20px;font-weight:600;letter-spacing:0}
.sec-head h2{font-family:Georgia,"Songti SC","Noto Serif CJK SC",serif;font-size:25px;
  font-weight:600;letter-spacing:-.4px;color:#1c2b22;line-height:1.25;margin:0}
h3{font-size:15px;color:#334a3b;margin:24px 0 9px;font-weight:700;letter-spacing:.01em}
.toc{display:flex;flex-wrap:wrap;gap:6px;align-items:center;background:rgba(255,253,248,.75);
  border:1px solid var(--bd);border-radius:14px;padding:8px 10px;margin:18px 0 8px;
  position:sticky;top:0;z-index:15;backdrop-filter:blur(10px);box-shadow:0 5px 18px rgba(60,50,25,.05)}
.toc b{color:#7b877c;font-size:10.5px;letter-spacing:.08em;margin:0 6px 0 4px;font-weight:700}
.toc a{color:#425548;text-decoration:none;font-size:11.5px;padding:4px 9px;border-radius:999px}
.toc a:hover{background:#eef3e8;color:#1e3527}
.card{background:var(--card);border:1px solid var(--bd);border-radius:16px;padding:20px 22px}
.banner{border-radius:14px;padding:15px 18px;border:1px solid;font-size:12.5px}
.banner.decl{background:#fdf7e8;border-color:#ead4a0}
.banner.miss{background:#fdf0ed;border-color:#ecc4bc}
.banner.info{background:#eef5f1;border-color:#c8ddd0}
.banner.warn{background:#fdf7e8;border-color:#ead4a0}
.banner ol,.banner ul{margin:6px 0 0;padding-left:22px}
.banner li{margin:4px 0}
table{width:100%;border-collapse:separate;border-spacing:0;font-size:12.5px;
  font-variant-numeric:tabular-nums;background:var(--card)}
th,td{padding:8px 10px;text-align:right;border-bottom:1px solid #ece6d8;white-space:nowrap}
th{color:#56675a;font-weight:700;font-size:11px;background:#f3efe4;position:sticky;top:0;z-index:3;
  letter-spacing:.01em}
td:first-child,th:first-child{text-align:left}
tbody tr:nth-child(even){background:#fbf8f0}
tbody tr:hover{background:#f2f7ee}
tbody tr:last-child td{border-bottom:0}
.scroll{overflow:auto;max-height:620px;border:1px solid #e3dccc;border-radius:14px;
  background:var(--card);box-shadow:0 8px 24px rgba(60,50,25,.035)}
.scroll table{font-size:11.5px}
.scroll th,.scroll td{padding:6px 8px}
.scroll thead th{background:#f0ece1;z-index:4}
details{border:1px solid #e3dccc;border-radius:12px;padding:10px 14px;background:#fbf8ef;margin:12px 0}
summary{cursor:pointer;color:#516556;font-size:12px}
summary:before{content:"▸ ";color:#7fa886}
details[open] summary:before{content:"▾ "}
.lowN{color:#9aa398;opacity:.8}.na{color:#a0a79d}
.warnrow td{background:#fdf5e4}.errtext{color:#b23a34}.oktext{color:#1d7d52}
.bar{height:8px;background:#eee8db;border-radius:4px;overflow:hidden;margin-top:8px}
.bar>i{display:block;height:100%;background:#75a886}
.chart{background:#fbf8ef;border:1px solid #e3dccc;border-radius:14px;padding:12px 14px;margin:12px 0;overflow:auto}
.chart .cap{color:#738076;font-size:11px;margin-bottom:6px}
.chart svg{display:block;width:100%;height:auto;min-width:720px}
.legend{display:flex;gap:18px;color:#738076;font-size:11px;margin:4px 0 0}
.legend i{display:inline-block;width:14px;height:3px;vertical-align:middle;margin-right:5px}
.foot{color:#8a958b;font-size:10.5px;margin-top:46px;border-top:1px solid #e4ddcd;padding-top:16px;line-height:1.9}
.degraded{color:#a66a18}
.cols2{display:grid;grid-template-columns:1fr 1fr;gap:16px}
@media(max-width:1050px){.wrap{padding:22px 14px 60px}.hero-card{padding:22px 18px}
  .hero-card h1{font-size:31px}.headline{grid-template-columns:repeat(2,1fr)}
  .sec-head h2{font-size:21px}.sec-no{width:34px;height:34px;flex-basis:34px;font-size:17px}
  .cols2{grid-template-columns:1fr}.toc{position:static}}
"""



# v140：表格表头与列间距再优化
CSS += r"""
table{font-size:12px}
table th{padding:10px 12px;font-size:11px;line-height:1.35;white-space:normal;
  vertical-align:bottom;background:#efe9dc;color:#4d6253;letter-spacing:.015em;
  border-bottom:2px solid #ddd3c0}
table td{padding:8px 12px;line-height:1.55;border-bottom:1px solid #eee7d9;vertical-align:top}
table th+th,table td+td{border-left:1px solid rgba(205,193,169,.28)}
table td:first-child,table th:first-child{text-align:left;font-weight:600;color:#3a5041}
table tbody tr:nth-child(even) td{background:#fcfaf5}
table tbody tr:hover td{background:#f2f7ee}
.scroll table th:first-child,.scroll table td:first-child{position:sticky;left:0;z-index:2;
  background:#fcfaf5;box-shadow:1px 0 0 #e8e0d0}
.scroll table thead th:first-child{z-index:5;background:#efe9dc}
.scroll{max-height:680px;border-color:#ddd4c2}
.scroll::-webkit-scrollbar{width:10px;height:10px}
.scroll::-webkit-scrollbar-thumb{background:#c9bfa9;border-radius:6px;border:2px solid #f8f4e9}
.scroll::-webkit-scrollbar-track{background:#f8f4e9}
table .num,table .mono{text-align:right}
table td.lowN{color:#9aa398}
"""



# v142：页头紧凑 + 目录可点击
CSS += r"""
html{scroll-behavior:smooth}
.hero-card{padding:20px 26px 17px;border-radius:20px;margin-bottom:16px}
.hero-card h1{font-size:37px;margin:5px 0 5px;letter-spacing:-1px}
.hero-sub{font-size:12px;margin-bottom:12px;color:#7b887d}
.headline{gap:8px}
.kpi{padding:10px 12px;border-radius:12px}
.kpi .k{font-size:9.5px;letter-spacing:.04em;margin-bottom:3px}
.kpi .v{font-size:21px;letter-spacing:-.2px;line-height:1.25}
.kpi.metric .v{font-size:22px}
.kpi .line{font-size:10.5px;line-height:1.35;margin-top:4px;gap:5px}
.kpi .line .sub{font-size:10px}
.hero-card .eyebrow{font-size:9.5px}
.toc{padding:7px 9px;margin:12px 0 4px;gap:4px}
.toc b{font-size:9.5px;margin:0 4px 0 2px}
.toc a{font-size:11px;padding:4px 8px;cursor:pointer;transition:background .15s,color .15s}
.toc a:hover{background:#e9f0e3;color:#173324;text-decoration:none}
@media(max-width:1050px){.hero-card h1{font-size:30px}.headline{gap:7px}}
"""



# v143：两级表头
CSS += r"""
table thead tr:first-child th{background:#e9e2d2;border-bottom:1px solid #d8ccb4;
  text-align:center;vertical-align:middle;font-size:10.5px;letter-spacing:.03em}
table thead tr:first-child th.first-col{text-align:left;background:#e4dccb}
table thead tr:nth-child(2) th{background:#f4efe4;color:#66766a;text-align:center;
  font-size:10px;font-weight:600;padding:5px 8px;border-bottom:1px solid #d8ccb4}
table thead tr:nth-child(2) th .sub{display:block;font-size:9px;color:#8a958b;margin-top:1px}
table th.grp{letter-spacing:.04em;font-weight:700;color:#405746}
table thead tr:first-child th[rowspan]{vertical-align:middle}
.scroll thead{position:sticky;top:0;z-index:6}
.scroll thead th{position:static;top:auto}
.scroll table thead tr:first-child th:first-child{z-index:8}
.scroll table thead tr:nth-child(2) th:first-child{z-index:8}
table tbody td{vertical-align:middle}
"""



# v144：分组表头再强化
CSS += r"""
table thead tr:first-child th{border:1px solid #d6c9b2;padding:8px 10px}
table thead tr:nth-child(2) th{border:1px solid #e2d8c6;padding:5px 7px}
table thead tr:first-child th.grp{background:#e5dbc6;color:#314a3b;font-size:11px}
table thead tr:first-child th[rowspan]{background:#e9e1d1}
table thead tr:first-child th.first-col{background:#e2d8c5}
table thead tr:nth-child(2) th{background:#f7f2e8}
table thead tr:nth-child(2) th .sub{font-size:8.5px;line-height:1.2}
table thead th:first-child{text-align:left}
table thead tr:first-child th:not(:first-child){text-align:center}
section:target{background:linear-gradient(180deg,rgba(240,247,236,.65),rgba(255,253,248,0) 70%);
  border-radius:18px;padding:8px 10px;margin-left:-10px;margin-right:-10px}
section:target .sec-head h2{color:#1d5b3b}
"""


# v165：功能三指标表视觉增强
CSS += r"""
.table-card{background:linear-gradient(180deg,#fffdf8,#fbf8ef);
  border:1px solid #e3dccc;border-radius:16px;padding:10px 10px 8px;margin:12px 0 18px;
  box-shadow:0 10px 28px rgba(60,50,25,.05)}
.table-top{display:flex;align-items:center;justify-content:space-between;gap:12px;
  padding:2px 6px 9px;border-bottom:1px solid #ece5d6;margin-bottom:2px}
.table-title{font-size:11px;font-weight:700;color:#405746;letter-spacing:.08em}
.table-legend{display:flex;align-items:center;gap:12px;color:#7d8a7e;font-size:10px;white-space:nowrap}
.table-legend span{display:inline-flex;align-items:center;gap:4px}
.table-legend i{display:inline-block;width:14px;height:3px;border-radius:2px}
.table-legend .lg-p{background:#2f6b4b}.table-legend .lg-n{background:#a14b3f}
.table-legend .lg-w{background:linear-gradient(90deg,#2f6b4b 55%,#d9cfbc 55%)}
.table-card .scroll{border:0;box-shadow:none;border-radius:10px;max-height:680px}
.table-card .scroll table{background:transparent}
.table-card table tbody td{padding:9px 12px}
.table-card table tbody tr:nth-child(even) td{background:rgba(252,250,245,.9)}
.table-card table tbody tr:hover td{background:#f1f7ec}
.winbar{height:4px;width:76px;background:#e7e0d2;border-radius:3px;overflow:hidden;
  margin:5px 0 3px auto;box-shadow:inset 0 1px 1px rgba(0,0,0,.04)}
.winbar>i{display:block;height:100%;border-radius:3px;
  background:linear-gradient(90deg,#4f8a64,#2f6b4b)}
.win-sub{color:#7a877b;font-size:9.5px;letter-spacing:.01em}
.ret-pos{color:#2f6b4b;font-weight:600}
.ret-neg{color:#a14b3f;font-weight:600}
"""


# v170：五区折叠 + 再收紧的行距
CSS += r"""
body{line-height:1.5}
.wrap{padding:28px 28px 58px}
section{margin:20px 0}
.sec-head{margin-bottom:10px;padding-bottom:9px}
h3{font-size:14px;margin:14px 0 6px;line-height:1.3}
.sub{line-height:1.5}
.banner{padding:9px 12px;font-size:11.5px;line-height:1.5}
.table-card{padding:6px 6px 4px;margin:7px 0 12px}
.table-top{padding:0 4px 6px}
.scroll th,.scroll td{padding:4px 8px;line-height:1.32}
.table-card table tbody td{padding:5px 9px;line-height:1.35}
table thead tr:first-child th{padding:5px 8px}
table thead tr:nth-child(2) th{padding:3px 6px}
.winbar{height:3px;width:68px;margin:2px 0 1px}
.win-sub{font-size:9px;line-height:1.1}
.foot{margin-top:28px;padding-top:10px}
.zone-fold{background:rgba(255,253,248,.72);border:1px solid #e4dccb;border-radius:11px;
  margin:5px 0;overflow:hidden;transition:border-color .16s ease,box-shadow .16s ease}
.zone-fold[open]{border-color:#cdd9c7;box-shadow:0 6px 18px rgba(55,70,45,.06)}
.zone-fold>summary{list-style:none;cursor:pointer;display:flex;align-items:center;gap:10px;
  padding:8px 11px;font-size:11.5px;color:#425548;outline:none}
.zone-fold>summary::-webkit-details-marker{display:none}
.zone-fold>summary::before{content:"▸";color:#7c907d;font-size:11px;transition:transform .15s}
.zone-fold[open]>summary::before{content:"▾";color:#2f6b4b}
.zone-fold>summary:hover{background:#f4f7ed}
.zone-summary-main{display:inline-flex;align-items:center;gap:7px;min-width:118px}
.zone-count{color:#7e8b7f;font-size:10px}
.zone-meta{display:flex;align-items:center;gap:12px;color:#7a877b;font-size:10px}
.zone-meta span{white-space:nowrap}
.fold-tip{margin-left:auto;color:#6e8a73;font-size:10px;white-space:nowrap}
.fold-tip::after{content:"展开明细"}
.zone-fold[open] .fold-tip::after{content:"收起明细"}
.zone-fold .scroll{max-height:460px;border:0;border-radius:0;box-shadow:none;
  border-top:1px solid #eee7d9;padding:0 4px 4px;margin:0}
.zone-fold table{font-size:11px}
.zone-fold table thead tr:first-child th{background:#f1ede2}
.zone-fold.z-low{border-left:3px solid #2f7d4f}
.zone-fold.z-low2{border-left:3px solid #73b783}
.zone-fold.z-mid{border-left:3px solid #aeb5aa}
.zone-fold.z-high2{border-left:3px solid #d99a55}
.zone-fold.z-high{border-left:3px solid #b9423d}
.zone-fold.z-low>summary{background:linear-gradient(90deg,rgba(231,243,234,.55),transparent 50%)}
.zone-fold.z-low2>summary{background:linear-gradient(90deg,rgba(243,248,240,.55),transparent 50%)}
.zone-fold.z-mid>summary{background:linear-gradient(90deg,rgba(244,245,241,.55),transparent 50%)}
.zone-fold.z-high2>summary{background:linear-gradient(90deg,rgba(251,245,232,.55),transparent 50%)}
.zone-fold.z-high>summary{background:linear-gradient(90deg,rgba(251,238,236,.55),transparent 50%)}
"""
CSS += r"""
body{line-height:1.55}
.wrap{padding:30px 28px 64px}
section{margin:24px 0}
.sec-head{margin-bottom:12px;padding-bottom:10px}
.sec-head h2{font-size:23px;line-height:1.28}
h3{font-size:14.5px;margin:17px 0 7px;line-height:1.35}
.sub{line-height:1.55}
.banner{padding:11px 14px;font-size:12px;line-height:1.55;border-radius:12px}
.banner ol,.banner ul{margin:4px 0 0}
.banner li{margin:2px 0}
.hero-card{padding:18px 24px 15px}
.hero-sub{margin-bottom:11px}
.headline{gap:7px}
.kpi{padding:9px 11px}
.toc{margin:10px 0 4px}
.table-card{padding:7px 7px 5px;margin:8px 0 14px;border-radius:12px}
.table-top{padding:0 4px 7px;margin-bottom:1px}
.scroll table{font-size:11.5px}
.scroll th,.scroll td{padding:5px 8px;line-height:1.38}
.table-card table tbody td{padding:6px 9px;line-height:1.4}
table thead tr:first-child th{padding:6px 8px}
table thead tr:nth-child(2) th{padding:4px 6px}
table td{line-height:1.4;vertical-align:middle}
table th{line-height:1.25}
.winbar{margin:3px 0 2px}
.win-sub{line-height:1.15}
details{padding:8px 12px;margin:9px 0}
.foot{margin-top:34px;padding-top:12px;line-height:1.7}
"""


# v176：字体与页头视觉升级
CSS += r"""
:root{
  --font-ui:"Segoe UI Variable Text","Segoe UI","Microsoft YaHei UI","Microsoft YaHei",
    "PingFang SC","Noto Sans CJK SC","Hiragino Sans GB",sans-serif;
  --font-display:"Segoe UI Variable Display","Segoe UI","Microsoft YaHei UI","Microsoft YaHei",
    "PingFang SC","Noto Sans CJK SC",sans-serif;
  --font-num:"Bahnschrift","DIN Alternate","Segoe UI","Microsoft YaHei UI",sans-serif;
}
html{-webkit-text-size-adjust:100%;text-rendering:optimizeLegibility}
body{font-family:var(--font-ui);font-size:14px;line-height:1.5;letter-spacing:.004em;
  font-feature-settings:"kern","liga";color:#1d2b22}
.hero-card{position:relative;overflow:hidden;padding:30px 34px 24px;border-radius:22px;
  background:linear-gradient(152deg,#fffef9 0%,#fbf6ea 58%,#f6f1e4 100%);
  box-shadow:0 20px 54px rgba(56,48,24,.09),inset 0 1px 0 rgba(255,255,255,.8)}
.hero-card::before{content:"";position:absolute;left:0;right:0;top:0;height:3px;
  background:linear-gradient(90deg,#24543a 0%,#6f9d79 42%,#d8c7a8 75%,transparent 100%)}
.hero-card::after{content:"";position:absolute;right:-100px;top:-120px;width:360px;height:360px;
  border-radius:50%;background:radial-gradient(circle,rgba(183,201,169,.22),transparent 68%);
  pointer-events:none}
.eyebrow{display:flex;align-items:center;gap:10px;font-family:var(--font-display);
  font-size:10px;line-height:1.2;letter-spacing:.28em;font-weight:700;color:#4b6d57}
.eyebrow::after{content:"";display:inline-block;width:58px;height:1px;
  background:linear-gradient(90deg,#7ea487,rgba(126,164,135,0))}
.hero-card h1{font-family:var(--font-display);font-size:42px;font-weight:700;line-height:1.12;
  letter-spacing:-.9px;color:#17261c;margin:9px 0 7px;text-wrap:balance}
.hero-sub{font-family:var(--font-ui);font-size:12.5px;letter-spacing:.015em;color:#6b7a6e;
  margin-bottom:12px}
.hero-meta{gap:7px;margin-bottom:14px}
.pillx{background:rgba(255,253,248,.78);border-color:#e5dfd1;font-size:10.5px;
  letter-spacing:.02em;box-shadow:inset 0 1px 0 rgba(255,255,255,.7)}
.headline{gap:7px}
.kpi{background:linear-gradient(180deg,rgba(255,254,250,.96),rgba(249,246,236,.92));
  border-color:#e8e2d3;box-shadow:inset 0 1px 0 rgba(255,255,255,.75)}
.kpi .k{font-family:var(--font-ui);font-size:9.5px;letter-spacing:.075em;color:#7a887b}
.kpi .v{font-family:var(--font-num);font-weight:600;letter-spacing:-.2px;
  font-variant-numeric:tabular-nums}
.kpi .line{letter-spacing:.005em}
.sec-head h2{font-family:var(--font-display);font-size:22px;font-weight:700;letter-spacing:-.25px}
.sec-no{font-family:var(--font-num);font-weight:600}
h3{font-family:var(--font-ui);font-weight:650;letter-spacing:.01em}
.sub{letter-spacing:.005em}
table{font-family:var(--font-ui);font-feature-settings:"kern","tnum","lnum"}
table td,table th{font-variant-numeric:tabular-nums}
table th{font-weight:650;letter-spacing:.02em}
table td:first-child,table th:first-child{letter-spacing:.01em}
.toc b,.toc a{font-family:var(--font-ui);letter-spacing:.02em}
.foot{letter-spacing:.01em}
"""


def _zone_chip(zone: str) -> str:
    return f'<span class="zonechip zone-{esc(zone)}">{esc(zone)}</span>'


SECTION_IDS = {"一": "sec-scheme", "二": "sec-hold", "三": "sec-zone",
               "四": "sec-attr", "五": "sec-backtest"}


def _section(no: str, title: str, body: str, extra: str = "") -> str:
    sid = SECTION_IDS.get(no, "")
    id_attr = f' id="{sid}"' if sid else ""
    return (f'<section{id_attr}><div class="sec-head"><span class="sec-no">{esc(no)}</span>'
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
    #: v100：估值五分区进入条件（逐日 ready 掩码 / 状态摘要）
    zone_masks: dict[str, list[bool]] = field(default_factory=dict)
    zone_gate: dict[str, dict[str, Any]] = field(default_factory=dict)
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
    #: 3-(4) 最新分位 ±2.5pp 买入区间归因：键 (metric, quarters)，样本只含落窗交易日。
    #: 缺条目由 render_buy_window 明确显示「数据不足」，不用全样本 4.2 代替（M-08）。
    window_attribution: dict[tuple[str, int], AttributionSet] = field(default_factory=dict)
    matrix: dict[tuple[str, int, str], IndicatorBlock] = field(default_factory=dict)
    #: 指标 → 档位 → 时间分布。用于披露「这一档的样本其实只来自某几年」。
    zone_spans: dict[str, dict[str, Any]] = field(default_factory=dict)

    # 段 6
    #: 3-(2) 五分区归因。R-09 起键为 (metric, zone, quarters)：每个指标用自身分位分区
    #: 独立取样、只汇总自身 suite。渲染层仍兼容历史的 (zone, quarters) 两元键。
    attribution: dict[Any, AttributionSet] = field(default_factory=dict)
    attr_alerts: list[str] = field(default_factory=list)
    #: 归因只报恒等式分解（按点位）。v33 删除了方案之外的「反推 vs 账本」交叉核对：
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
    """页头：标题 + 数据日期/版本徽章 + 四张 KPI 卡。"""
    dy = d.latest_value.get("DYR")
    point_txt = f"{d.latest_cp:.2f}" if d.latest_cp is not None else "—"
    dyr_txt = f"{dy:.2f}%" if (dy is not None and dy == dy) else "—"
    cards = [
        f'<div class="kpi metric"><div class="k">最新数据日期</div>'
        f'<div class="v">{esc(d.latest_date.isoformat()) if d.latest_date else "—"}</div>'
        f'<div class="line"><span class="sub">点位</span> <b class="mono">{point_txt}</b>'
        f'　<span class="sub">股息率</span> <b class="mono">{dyr_txt}</b></div></div>'
    ]
    for m in ("PE", "PB", "PS"):
        val = d.latest_value.get(m)
        vtxt = f"{val:.2f} 倍" if (val is not None and val == val) else "—"
        zone = d.latest_zone.get(m, "")
        zone_html = _zone_chip(zone) if zone else "<span class='tag warn'>未进入分区</span>"
        cards.append(
            f'<div class="kpi metric"><div class="k">{m}-TTM</div>'
            f'<div class="v">{vtxt}</div>'
            f'<div class="line">分位 <b class="mono">{ratio_pct(d.latest_pct.get(m))}</b>'
            f'　<span class="sub">所在分区</span> {zone_html}</div></div>')
    title = f"{esc(d.name or d.full_name or d.code)} {esc(d.code)} 指数投资分析"
    sub = "估值分位 · 持有期统计 · 五分区 · 归因 · 回测"
    return (f'<div class="hero-card"><div class="eyebrow">INDEX INVESTMENT ANALYSIS</div>'
            f'<h1>{title}</h1><div class="hero-sub">{sub}</div>'
            f'<div class="headline">{"".join(cards)}</div></div>')

def render_declarations(d: ReportData) -> str:
    """v93 必读声明：数据源 + 扩张窗口口径 + 固定声明；不再单列「本次数据状态」。"""
    synth = ""
    if d.synthetic:
        synth = ('<div class="banner miss" style="margin-bottom:12px">'
                 '<strong>⚠️ 本报告使用合成数据（非真实行情）</strong><br>'
                 '<span class="sub">仅用于验证计算链路是否打通，全部数字均不可用于任何实际判断。</span></div>')

    notes = ""
    if d.metric_notes:
        notes = ('<div class="banner warn" style="margin-top:12px"><strong>指标适用性</strong><ul>'
                 + "".join(f"<li>{esc(x)}</li>" for x in d.metric_notes) + '</ul></div>')
    return synth + notes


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
               "theme": "主题", "thematic": "主题", "strategy": "策略", "asset": "资产",
               "composite": "综合", "other": "其他"}
SOURCE_TEXT = {"csi": "中证指数有限公司", "cni": "深圳证券信息有限公司（国证）",
               "lxri": "理杏仁（自编/整理）", "hsi": "恒生指数有限公司",
               "usi": "标普道琼斯指数"}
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
    raw_weight = (sx.get("weighting") or d.meta.get("calculationMethod")
                  or d.meta.get("weightingType") or _uni_val(d.universe, "calculation"))
    add("加权方式", CALC_TEXT.get(str(raw_weight), raw_weight))
    launch = sx.get("publish_date") or str(d.meta.get("launchDate") or "")[:10] \
        or _uni_val(d.universe, "launch_date")
    add("发布日期", launch)
    add("调样频率", sx.get("rebalance_cn") or _uni_val(d.universe, "rebalancing"))
    add("指数系列", _uni_val(d.universe, "series"))
    add("编制机构", sx.get("publisher") or (
        "中证指数有限公司" if sx.get("source") == "中证指数官网"
        else (_uni_val(d.universe, "source") or _uni_val(d.universe, "publisher"))))
    add("基准日", sx.get("base_date") or d.manual_base.get("基准日", ""))
    bp = sx.get("base_point") or d.manual_base.get("基点", "")
    add("基点", f"{bp:g}" if isinstance(bp, float) else bp)

    table = (f'<h3>1.1 指数编制方案</h3>'
             f'<table><tbody>{"".join(rows)}</tbody></table>')
    desc = ""
    if sx.get("description"):
        desc = ('<div class="sub" style="margin-top:10px">'
                f'<b>指数简介</b>：{esc(sx["description"])}</div>')
    if d.universe is None and not sx:
        desc += ('<div class="sub" style="margin-top:10px">'
                 '清单缺失：编制字段全部为空，未用推测值填充。</div>')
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
    ("盈亏比(总和)", "盈亏比<br><span class='sub'>Σ盈/|Σ亏|</span>"),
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
    ("标注", "标注"),
)


def ind_table_head(first: str) -> str:
    """指标大表的两级表头：组名在上，均值/中位在下。

    列数与 `_ind_row` 严格一致（1 + 10 + 1 = 12）：
    季度/胜率/标注跨两行；
    子样本“胜/败/零”放在胜率格下方；
    独立机会写在标注里，不再单列 N/有效N、σ、95%CI。
    """
    top = (
        f"<thead><tr><th rowspan='2' class='first-col'>{first}</th>"
        "<th rowspan='2'>胜率</th>"
        "<th colspan='2' class='grp'>收益率</th>"
        "<th colspan='2' class='grp'>胜时收益率</th>"
        "<th colspan='2' class='grp'>败时亏损率</th>"
        "<th colspan='3' class='grp'>盈亏比</th>"
        "<th rowspan='2'>标注</th></tr>"
    )
    sub = (
        "<tr><th>均值</th><th>中位</th>"
        "<th>均值</th><th>中位</th>"
        "<th>均值</th><th>中位</th>"
        "<th>均值比</th><th>中位比</th>"
        "<th>Σ盈/|Σ亏|</th></tr></thead>"
    )
    return top + sub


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


def _ind_row(label: str, b: IndicatorBlock, *, compact_n: bool = False) -> str:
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
    # 里程碑：主表只保留决策需要的指标。
    # 独立窗口数不再展示：用户明确说“费解，不要”。
    # 它仍用于审计与降级判断，只是不进主表。
    from stats.stats_hold import VERY_FEW_INDEPENDENT_N
    _independent = min(b.n_effective, b.n_windows) if b.n_windows else b.n_effective
    if _independent < VERY_FEW_INDEPENDENT_N:
        flag = "<span class='degraded'>⚠️ 样本过少，仅作描述</span>"
    elif b.degraded:
        flag = "<span class='degraded'>⚠️ 参考方向，不足以定论</span>"
    else:
        flag = ""
    # 收益列加正负色，扫读时先看到方向。
    for _i in range(1, 7):
        _c = str(cells[_i])
        if _c.startswith("+"):
            cells[_i] = f"<span class='ret-pos'>{_c}</span>"
        elif _c.startswith("-"):
            cells[_i] = f"<span class='ret-neg'>{_c}</span>"
    # 子样本 + 胜率横条：读者看到 54.5% 时，同一格就能看到分母和视觉比例。
    sub_n = f"胜{b.n_win}/败{b.n_loss}/零{b.n_zero}"
    _bar = ""
    if b.win_rate is not None:
        _bar = (f"<div class='winbar' title='胜率 {b.win_rate * 100:.1f}%'>"
                f"<i style='width:{max(0, min(100, b.win_rate * 100)):.1f}%'></i></div>")
    cells[0] = f"{cells[0]}{_bar}<div class='win-sub'>{sub_n}</div>"
    tds = "".join(f"<td>{c}</td>" for c in cells)
    return f"<tr><td>{label}</td>{tds}<td>{flag}</td></tr>"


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
    #    里有 5133 个出分位，差的部分是暖机期（PE/PB/PS 为累计有效观测不足 100 个；
    #    DYR 等自然序口径为行位置前 100 行）。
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
            '同一格收益用四种算法：<b>算术均值</b>易被少数极端样本拉高；'
            '<b>中位数 / 截尾 / 几何均值</b>更接近典型体验。四者差距越大，越不能只看算术均值。'
            '只列 1 季与 12 季。'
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
    (0.00, 0.20, "#0e7a3c", "低区", "#7dffb0"),      # 深绿：便宜
    (0.20, 0.35, "#65a30d", "次低区", "#bef264"),    # 黄绿：偏便宜
    (0.35, 0.65, "#64748b", "中区", "#cbd5e1"),      # 中性灰蓝
    (0.65, 0.80, "#ea580c", "次高区", "#fdba74"),    # 橙：偏贵
    (0.80, 1.00, "#b91c1c", "高区", "#fca5a5"),      # 红：贵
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
                  f'height="{abs(y_lo - y_hi):.1f}" fill="{color}" opacity="0.22"/>')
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

    # ---- v100：未进入分区的交易日 → 灰色覆盖
    ready = d.zone_masks.get(m) or []
    gray = ""
    if ready:
        for j, i in enumerate(idx):
            if i < len(ready) and ready[i]:
                continue
            nx = xi(j + 1) if j + 1 < len(idx) else x1
            gray += (f'<rect x="{xi(j):.1f}" y="{top:.1f}" '
                     f'width="{max(1.0, nx - xi(j)):.1f}" '
                     f'height="{bottom - top:.1f}" fill="#0f1419" opacity="0.55"/>')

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
        if ready and i < len(ready) and not ready[i]:
            color = "#2a333e"
        elif p is not None and p == p:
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
            f'{bands}{grid}{area_svg}{price}{guides}{gray}{pct}{marker}{ribbon}{ticks}'
            f'{axis_titles}</svg>')


def _zone_gate_banner(d: ReportData) -> str:
    """第 3 章顶部：只说明进入规则，不展示“已进入第几个交易日”这类误读信息。"""
    if not d.zone_gate:
        return ""
    return ('<div class="banner info" style="margin-bottom:10px">'
            '<strong>估值分区进入条件</strong>：累计有效观测达到 100 个并产生分位后，'
            '历史分位须<b>曾≤20% 且 曾>80%</b>（先后不限）才进入五分区；'
            '未进入的交易日不归任何档，也不计入下方分区统计。</div>')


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
              '<span style="margin-left:6px">分区：</span>' + zone_legend +
              '<span style="margin-left:6px;color:#9aa8b8">灰色＝尚未进入分区</span></div>')
    return '<h3>3.1 各档样本的时间分布</h3>' + legend + "".join(charts)
def _render_zone_spans(d: ReportData) -> str:
    """3.1.1：每档出现天数、独立行情段数、主要年份——只留读数必需列。"""
    if not d.zone_spans:
        return ""
    spans = d.zone_spans.get("PE") or next(iter(d.zone_spans.values()))
    head = ("<tr><th>档位</th><th>交易日数</th><th>独立行情段</th>"
            "<th>主要年份（占比）</th><th>可推广性</th></tr>")
    body = ""
    for zone in ("低区", "次低区", "中区", "次高区", "高区"):
        sp = spans.get(zone)
        if sp is None or not getattr(sp, "n_days", 0):
            body += f"<tr><td>{zone}</td>" + "<td class='na'>—</td>" * 4 + "</tr>"
            continue
        yrs = "、".join(f"{y}({c / sp.n_days * 100:.0f}%)" for y, c in sp.years[:3])
        cls = " class='warnrow'" if sp.concentrated else ""
        if sp.concentrated:
            verdict = "⚠️ 样本集中，不可外推" if getattr(sp, "single_event", False) \
                else "⚠️ 段数太少，证据不足"
        elif sp.n_episodes <= 4:
            verdict = "段数偏少，谨慎"
        else:
            verdict = "较分散"
        body += (f"<tr{cls}><td>{zone}</td><td>{sp.n_days}</td>"
                 f"<td><b>{sp.n_episodes}</b> 段</td><td class='sub'>{esc(yrs)}</td>"
                 f"<td>{verdict}</td></tr>")
    gate = (d.zone_gate or {}).get("PE") or {}
    gate_note = ""
    if gate and not gate.get("ready"):
        gate_note = "；当前 PE 尚未进入分区，表中不含未进入的交易日"
    elif gate.get("valid") is not None and gate.get("active_days") is not None:
        skipped = int(gate["valid"]) - int(gate["active_days"])
        if skipped > 0:
            gate_note = f"；另有 {skipped} 个有效分位交易日尚未进入分区，未计入"
    note = ('<div class="sub" style="margin:6px 0 8px">'
            '本表按 <b>PE-TTM 分位</b>划五区（PB/PS 同结构）；「交易日数」= 上图色带宽度之和；'
            '「段数」= 历史上独立出现过几次，比天数更能说明证据强弱'
            f'{gate_note}。</div>')
    return ('<h3>3.1.1 各档出现次数与时间分布</h3>' + note
            + f'<div class="scroll"><table>{head}{body}</table></div>')


def render_matrix(d: ReportData) -> str:
    """3.2/3.3/3.4：按五区折叠，每个区点开才显示 12 档持有期明细。"""
    if not d.matrix:
        return _missing("矩阵未生成（缺少估值序列或持有期数据）")

    blocks: list[str] = []
    head = ind_table_head("季度")
    zones = ("低区", "次低区", "中区", "次高区", "高区")

    for _mi, m in enumerate(("PE", "PB", "PS"), start=2):
        folds: list[str] = []
        any_row = False
        spans_m = d.zone_spans.get(m) or {}
        for zone in zones:
            rows = []
            blocks_ = []
            for n in range(1, 13):
                b = d.matrix.get((zone, n, m))
                if b is None:
                    continue
                any_row = True
                blocks_.append(b)
                rows.append(_ind_row(f"{n}季", b, compact_n=True))
            if not rows:
                continue
            sp = spans_m.get(zone)
            meta = []
            if sp is not None and getattr(sp, "n_days", 0):
                meta.append(f"{sp.n_episodes} 段行情")
            ns = [b.n_nominal for b in blocks_ if b.n_nominal]
            if ns:
                meta.append(f"样本 {min(ns)}–{max(ns)} 天")
            wr = [b.win_rate for b in blocks_ if b.win_rate is not None]
            if wr:
                meta.append(f"胜率 {min(wr) * 100:.0f}%–{max(wr) * 100:.0f}%")
            meta_html = "".join(f"<span>{esc(x)}</span>" for x in meta)
            zcls = {"低区": "z-low", "次低区": "z-low2", "中区": "z-mid",
                    "次高区": "z-high2", "高区": "z-high"}[zone]
            folds.append(
                f'<details class="zone-fold {zcls}">'
                f'<summary><span class="zone-summary-main">{_zone_chip(zone)}'
                f'<span class="zone-count">{len(rows)} 档持有期</span></span>'
                f'<span class="zone-meta">{meta_html}</span>'
                f'<span class="fold-tip"></span></summary>'
                f'<div class="scroll"><table>{head}{"".join(rows)}</table></div>'
                f'</details>')
        if not any_row:
            blocks.append(f'<h3>3.{_mi} {m}-TTM 五分区 × 12 期</h3>' + _missing(
                f"{m} PC估值序列缺失或分位样本不足", "该指标矩阵不可用"))
            continue
        blocks.append(
            f'<h3>3.{_mi} {m}-TTM 五分区 × 12 期</h3>'
            f'<div class="table-card">'
            f'<div class="table-top"><div class="table-title">{m} 分区矩阵</div>'
            f'<div class="table-legend"><span><i class="lg-p"></i>正收益</span>'
            f'<span><i class="lg-n"></i>负收益</span>'
            f'<span><i class="lg-w"></i>胜率条</span></div></div>'
            f'{"".join(folds)}</div>')

    blocks.append(_render_robust_table(d))
    return "".join(blocks) + _render_low_zone_alert(d)


_ATTR_METRICS = ("PE", "PB", "PS")
_ATTR_ZONES = ("低区", "次低区", "中区", "次高区", "高区")
_ATTR_ZONE_ORDER = {z: i for i, z in enumerate(_ATTR_ZONES)}
_ATTR_FUND_SYMBOL = {"PE": "E", "PB": "B", "PS": "S"}


def _attr_row(sset: AttributionSet, metric: str):
    """取该指标自己那一套归因行；不把别的 suite 拿来顶替。"""
    if metric not in _ATTR_METRICS:
        return None
    return getattr(sset, metric.lower(), None)


def _is_own_sample(sset: AttributionSet, metric: str) -> bool:
    """只有显式标记 ``sample_metric == metric`` 才算该指标自身分位样本。

    ``n_samples`` 不是判据：旧式两元键调用不带来源标记，即使计数非零也不能
    被当成「自身分位独立取样」。渲染层据此显示旧版警告并把样本 N 显示为 —。
    """
    return (getattr(sset, "sample_metric", "") or "") == metric


def _iter_attr_sets(attribution: Mapping[Any, AttributionSet]):
    """展开归因结果 → (metric, zone, quarters, AttributionSet)。

    R-09 起归因键为 ``(metric, zone, quarters)``：每个指标只用自己的分位分区样本
    汇总自己那一套。为兼容旧调用，仍接受 ``(zone, quarters)`` 两元键；旧键无法
    证明样本来自各指标自己的分区（``sample_metric`` 为空），仅在渲染时按套拆分，
    不冒充新口径。若 ``sample_metric`` 已标记且与指标不符，直接跳过，避免错标。
    """
    for key, sset in (attribution or {}).items():
        if not isinstance(key, tuple):
            continue
        if len(key) == 3:
            m, zone, n = key
            if m not in _ATTR_METRICS:
                continue
            marked = getattr(sset, "sample_metric", "") or ""
            if marked and marked != m:
                continue
            yield m, str(zone), int(n), sset
        elif len(key) == 2:
            zone, n = key
            for m in _ATTR_METRICS:
                yield m, str(zone), int(n), sset


def _attr_table_head(metric: str, first_col: str) -> str:
    sym = _ATTR_FUND_SYMBOL[metric]
    return ("<tr>"
            f"<th>{esc(first_col)}</th><th>样本 N</th>"
            "<th>Δln(cp)<br><span class='sub'>×100</span></th>"
            f"<th>{metric} 估值项<br><span class='sub'>Δln({metric})×100</span></th>"
            f"<th>{metric} 反推基本面项<br><span class='sub'>Δln({sym})×100</span></th>"
            "<th>除数项<br><span class='sub'>Δln(cp)−Δln(mc)，×100</span></th>"
            "</tr>")


def _ln100(x: float | None) -> str:
    """Δln 值 → `×100` 的数字串，**不带百分号**。与表头声明一致。"""
    if x is None:
        return "—"
    v = x * 100
    return f"{'+' if v > 0 else ''}{v:.2f}"


def _render_window_attribution(d: ReportData, metric: str, *, no: str = "",
                               hits: int = 0) -> str:
    """3-(4)：最新分位 ±2.5pp 买入区间样本的归因（只含落窗交易日）。

    M-08：数据不足必须明确显示；绝不把第四章的全分区归因搬来充当窗口归因。
    """
    entries: list[tuple[int, AttributionSet, Any]] = []
    for key, sset in (d.window_attribution or {}).items():
        if not isinstance(key, tuple) or len(key) != 2 or key[0] != metric:
            continue
        marked = getattr(sset, "sample_metric", "") or ""
        if marked and marked != metric:
            continue
        entries.append((int(key[1]), sset, _attr_row(sset, metric)))
    entries.sort(key=lambda x: x[0])
    own_all = bool(entries) and all(
        _is_own_sample(sset, metric) for _n, sset, _row in entries)
    suffix = ("（样本 = 自身最新分位 ±2.5 个百分点窗口）" if own_all or not entries
              else "（旧版／来源未标记：不代表该指标自身分位窗口独立取样）")
    title = (f'<h4>{esc(no)} {metric}-TTM 买入区间归因'
             f'<span class="sub">{suffix}</span></h4>')
    valid = [(n, s, r) for n, s, r in entries
             if r is not None and r.dln_multiple is not None]
    if not valid:
        return title + _missing(
            f"{metric} 买入区间归因数据不足：最新分位 ±2.5 个百分点窗口内"
            f"没有可完成对应持有期退出的交易（落窗信号日 {max(0, int(hits))} 天）；"
            "未以第四章全分区归因替代。", "买入区间归因未生成")

    rows = ""
    for n, sset, row in entries:
        n_s = ((getattr(sset, "n_samples", 0) or 0)
               if _is_own_sample(sset, metric) else "—")
        if row is None or row.dln_multiple is None:
            rows += (f"<tr><td>{n}季</td><td>{n_s}</td>"
                     "<td class='na'>—</td><td class='na'>—</td><td class='na'>—</td>"
                     f"<td>{_ln100(getattr(sset, 'divisor_term', None))}</td></tr>")
            continue
        warn_cls = " class='warnrow'" if row.residual_alert else ""
        rows += (f"<tr{warn_cls}><td>{n}季</td><td>{n_s}</td>"
                 f"<td>{_ln100(row.dln_cp)}</td>"
                 f"<td>{_ln100(row.dln_multiple)}</td>"
                 f"<td>{_ln100(row.dln_fundamental)}</td>"
                 f"<td>{_ln100(sset.divisor_term)}</td></tr>")
    table = (f'<div class="scroll"><table>{_attr_table_head(metric, "持有期")}'
             f'{rows}</table></div>')
    if own_all:
        note = (
            f'<div class="sub" style="margin:6px 0 12px">样本 = 历史上 {metric} 分位落入'
            f'最新分位 ±2.5 个百分点买入区间的交易日（与上方持有期统计同一批交易；'
            f'仅 {metric} 套归因；落窗信号日 {max(0, int(hits))} 天）。'
            '<b>不是</b>第四章的全分区样本；每格先逐笔归因再对期限平均，'
            '样本高度重叠，仅作描述，不做显著性检验。</div>')
    else:
        note = (
            '<div class="sub" style="margin:6px 0 12px"><b style="color:#b45309">'
            '旧版／来源未标记：不代表该指标自身分位窗口独立取样，样本 N 不可用（—）。'
            '</b> 此处只按旧结构展示已有归因，不能当作本指标窗口归因口径的独立样本证据。</div>')
    return title + table + note


def render_buy_window(d: ReportData) -> str:
    """§六 段4：`20% → [17.5%, 22.5%]`，落窗交易日数 + 持有 1~12 季指标表。"""
    if not d.buy_window:
        return (_missing("最新分位不可用，无法确定买入区间")
                + "<h4>3-(4) 买入区间归因</h4>"
                + _missing("最新分位不可用，买入区间归因数据不足、未生成；"
                           "未以第四章全分区归因替代。", "买入区间归因未生成"))

    parts: list[str] = []
    _ps_note = next((x for x in d.metric_notes if "PS" in x), "")
    _sub_no = {"PE": "2.1", "PB": "2.2", "PS": "2.3"}
    for m in ("PE", "PB", "PS"):
        _t = (f"{_sub_no[m]} 统计历史按当下{m}-TTM估值买入后持有不同期限的胜率和盈亏")
        w = d.buy_window.get(m)
        if w is None:
            parts.append(f'<h3>{_t}</h3>' + _missing(f"{m} 最新分位不可用")
                         + _render_window_attribution(
                             d, m, no=f"{_sub_no[m]}.1", hits=0))
            continue
        lo, hi = w
        hits = d.buy_window_hits.get(m, 0)
        head = ind_table_head("季度")
        rows = "".join(
            _ind_row(f"{n}季", d.window_blocks[(m, n)], compact_n=True)
            for n in range(1, 13) if (m, n) in d.window_blocks)
        if not rows:
            parts.append(f'<h3>{_t}</h3>' + _missing(
                f"{m} 区间 [{lo * 100:.1f}%, {hi * 100:.1f}%] 内无可用交易日")
                + _render_window_attribution(
                    d, m, no=f"{_sub_no[m]}.1", hits=hits))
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
            f'<h3>{_t}</h3>'
            f'<div class="sub" style="margin-bottom:8px">最新分位 {ratio_pct(d.latest_pct.get(m))}{_abs_txt} → '
            f'买入区间 [{lo * 100:.1f}%, {hi * 100:.1f}%]</div>'
            f'{_range_div}'
            f'<div class="table-card">'
            f'<div class="table-top"><div class="table-title">持有期统计</div>'
            f'<div class="table-legend"><span><i class="lg-p"></i>正收益</span>'
            f'<span><i class="lg-n"></i>负收益</span>'
            f'<span><i class="lg-w"></i>胜率条</span></div></div>'
            f'<div class="scroll"><table>{head}{rows}</table></div></div>'
            '<div class="sub" style="margin-top:6px">相邻交易日买入的持有期窗口高度重叠，不视为独立证据；'
            '请结合有效独立样本与独立窗口数阅读。</div>')
        parts.append(_render_window_attribution(
            d, m, no=f"{_sub_no[m]}.1", hits=hits))

    return "".join(parts)


# ---------------------------------------------------------------- 段 6 归因

def _attr_summary(d: ReportData) -> str:
    """4.2 一句话结论：按**平均绝对贡献幅度**选贡献最大的估值项。

    M-06：旧实现按 |corr| 排序却写「贡献最大」，还把无量纲的相关系数
    标成 Δln×100 口径。现在只按 mean(|Δln(估值倍数)|)×100 排序；相关只作
    补充（无量纲、不参与排序）；只有一项可算或幅度全为 0 时不硬判「最大」。
    """
    import statistics as _st
    groups: dict[str, dict[str, list[float | None]]] = {
        m: {"mult": [], "cp": []} for m in _ATTR_METRICS}
    for m, _zone, _n, sset in _iter_attr_sets(d.attribution):
        row = _attr_row(sset, m)
        if row is None or row.dln_multiple is None:
            continue
        groups[m]["mult"].append(row.dln_multiple)
        groups[m]["cp"].append(row.dln_cp)
    out: list[tuple[str, float, float | None]] = []
    for m in _ATTR_METRICS:
        mult = [v for v in groups[m]["mult"] if v is not None]
        if not mult:
            continue
        a = sum(abs(x) for x in mult) / len(mult) * 100.0
        pairs = [(x, c) for x, c in zip(groups[m]["mult"], groups[m]["cp"])
                 if x is not None and c is not None]
        corr = None
        if len(pairs) >= 3:
            try:
                corr = _st.correlation([p[0] for p in pairs],
                                       [p[1] for p in pairs])
            except Exception:  # noqa: BLE001 - 常数序列等无定义情形
                corr = None
        out.append((m, a, corr))
    if not out:
        return ""
    # 只按平均绝对贡献幅度降序；幅度并列时保持 PE→PB→PS 的固定顺序。
    out.sort(key=lambda x: -x[1])
    best, best_a, _ = out[0]
    detail = "；".join(
        f"{m} 平均绝对贡献幅度 {a:.1f}"
        + (f"（与 Δln(cp) 的相关系数 {c:.2f}，无量纲、不参与排序）"
           if c is not None else
           "（与 Δln(cp) 的相关系数不可算：样本不足或为常数）")
        for m, a, c in out)
    if len(out) == 1:
        lead = f"仅 {best}-TTM 有可算归因，不判定最大贡献项"
    elif best_a <= 0:
        lead = "各估值项平均绝对贡献幅度均为 0，不判定最大贡献项"
    else:
        lead = f"<b>{best}-TTM 贡献最大</b>（按平均绝对贡献幅度排序）"
    return ('<div class="banner info" style="margin-bottom:10px">'
            f'{lead}：{esc(detail)}。幅度口径为 mean(|Δln(估值倍数)|)×100；'
            '相关系数无量纲，与幅度不是同一口径，不按 ×100 解释。</div>')


def render_attribution(d: ReportData) -> str:
    """§六 段6：PE/PB/PS 各按自身分位分区独立取样，分指标成表；残差 >2% 报警。

    R-09：样本不再共用 PE 分区。每张表只展示该指标自己分位分区抽出的交易，
    且只展示该指标自己的归因套（估值项 + 对应反推基本面项）；缺数据时明确提示，
    不用其他指标的样本顶替。
    """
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

    # 表头已声明 `Δln(x)×100`，单元格按无量纲数字渲染（`+3.71`），不带百分号；
    # 「%」只属于简单收益那几张表。
    blocks: list[str] = []
    for idx, m in enumerate(_ATTR_METRICS, start=1):
        entries: dict[tuple[str, int], AttributionSet] = {}
        for m2, zone, n, sset in _iter_attr_sets(d.attribution):
            if m2 == m:
                entries.setdefault((zone, n), sset)
        if not entries:
            title = f'<h4>4.2.{idx} {m}-TTM 分区归因</h4>'
            blocks.append(title + _missing(
                f"{m} 分区归因数据不足：{m} 分位未进入分区，或该指标缺少可用归因样本；"
                "未用其他指标的分区样本替代。", "该指标分区归因未生成"))
            continue
        # R-09：只有显式 sample_metric 标记才代表「自身分位独立取样」；
        # 旧式两元键/未标记结果不能因为 n_samples 非零就冒充自身口径。
        own_flags = [_is_own_sample(s, m) for s in entries.values()]
        all_own = all(own_flags)
        any_own = any(own_flags)
        if all_own:
            title = (f'<h4>4.2.{idx} {m}-TTM 分区归因'
                     f'<span class="sub">（样本按 {m} 自身分位分区）</span></h4>')
        elif any_own:
            title = (f'<h4>4.2.{idx} {m}-TTM 分区归因'
                     f'<span class="sub">（含来源未标记样本，见下方说明）</span></h4>')
        else:
            title = (f'<h4>4.2.{idx} {m}-TTM 分区归因'
                     f'<span class="sub">（旧版／来源未标记：不代表 {m} 自身分位独立取样）</span></h4>')
        ordered = sorted(entries.items(),
                         key=lambda kv: (_ATTR_ZONE_ORDER.get(kv[0][0], 99),
                                         kv[0][1]))
        body = ""
        for (zone, n), sset in ordered:
            row = _attr_row(sset, m)
            own = _is_own_sample(sset, m)
            n_s = str(getattr(sset, "n_samples", 0) or 0) if own else "—"
            if row is None or row.dln_multiple is None:
                body += (f"<tr><td>{esc(zone)} · {n}季</td><td>{n_s}</td>"
                         "<td class='na'>—</td><td class='na'>—</td>"
                         "<td class='na'>—</td>"
                         f"<td>{_ln100(getattr(sset, 'divisor_term', None))}</td></tr>")
                continue
            warn_cls = " class='warnrow'" if row.residual_alert else ""
            body += (f"<tr{warn_cls}><td>{esc(zone)} · {n}季</td><td>{n_s}</td>"
                     f"<td>{_ln100(row.dln_cp)}</td>"
                     f"<td>{_ln100(row.dln_multiple)}</td>"
                     f"<td>{_ln100(row.dln_fundamental)}</td>"
                     f"<td>{_ln100(sset.divisor_term)}</td></tr>")
        if all_own:
            source_note = f"样本：仅统计 {m} 自身分位落入该档且已进入分区的交易日（N 为有效归因笔数）"
        elif any_own:
            source_note = (f"样本：含来源未标记的旧结构行，不能视为 {m} 自身分位独立取样；"
                           "未标记行样本 N 显示 —")
        else:
            source_note = (f"样本：旧版／来源未标记（不代表 {m} 自身分位独立取样；"
                           "各表沿用同一批旧样本，样本 N 不可用 —）")
        blocks.append(
            title
            + f'<div class="scroll"><table>{_attr_table_head(m, "区 · 季度")}{body}</table></div>'
            + f'<div class="sub" style="margin:6px 0 12px">{esc(source_note)}；'
            '每格先逐笔归因再对交易求均值；表内只展示该指标自身的一套归因，'
            '不与其他指标的分区样本混用；样本高度重叠，仅作描述，不做显著性检验。</div>')

    return _attr_summary(d) + alerts + "".join(blocks)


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

def _corr_summary(d: ReportData) -> str:
    """4.1 一句话结论：变化率口径下哪个估值指标与点位最同步。"""
    avgs: dict[str, float] = {}
    for m in ("PE", "PB", "PS"):
        rs = [c.r for c in d.corr_cells
              if c.measure == "变化率" and c.multiple == m and c.r is not None]
        if rs:
            avgs[m] = sum(rs) / len(rs)
    if not avgs:
        return ""
    order = sorted(avgs.items(), key=lambda kv: -kv[1])
    best = order[0][0]
    vals = " / ".join(f"{m} {v:.2f}" for m, v in order)
    return ('<div class="banner info" style="margin-bottom:10px">'
            f'变化率口径：<b>{esc(vals)}</b>；<b>{best}-TTM 最同步</b>。</div>')


def render_correlation(d: ReportData) -> str:
    """§13：四频率 × 三倍数 × 两口径。

    水平值只报 r 与样本数；变化率另给启发式自相关调整参考区间。
    区间跨 0 仅表示未显示稳定方向。
    """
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
        tail = ('<p class="sub">水平值仅报相关系数 r 与样本数。</p>'
                if measure == "水平值" else "")
        return f'<h3>{measure}</h3><table>{head}{rows}</table>{tail}'

    def reference_table() -> str:
        rows = ""
        for c in d.corr_cells:
            if c.measure != "变化率" or c.r is None:
                continue
            ref = (f"[{c.ref_low:+.3f}, {c.ref_high:+.3f}]"
                   if c.ref_low is not None else "—")
            cross = ("是（未显示稳定方向）"
                     if (c.ref_low is not None and c.ref_high is not None
                         and c.ref_low <= 0 <= c.ref_high) else "")
            rows += (f"<tr><td>{c.freq}</td><td>{c.multiple}</td><td>{ratio(c.r)}</td>"
                     f"<td>{c.n}</td><td>{c.max_lag}</td><td>{ref}</td><td>{cross}</td></tr>")
        if not rows:
            return ""
        return ('<h3>变化率口径的启发式自相关调整参考区间（95%）</h3>'
                '<p class="sub">按该频率设定的最大滞后阶，对两序列标准化乘积序列的'
                '自相关平方作加权放大，再对 r 作 Fisher 变换取区间并映回 [-1, 1]。'
                '这是启发式参考区间，不作统计推断。这里的自相关指标准化乘积序列'
                '自身的滞后相关，不是持有期收益样本之间的自相关；'
                '区间跨 0 仅表示未显示稳定方向。</p>'
                '<div class="scroll"><table><tr><th>频率</th><th>倍数</th><th>r</th>'
                '<th>样本</th><th>最大滞后阶</th><th>95%参考区间</th><th>是否跨0</th></tr>'
                f'{rows}</table></div>')

    def pb_vs_pe() -> str:
        """P17 形式：同频率下 PB 相关性 vs PE 相关性，逐格比大小。

        《投资历程回顾及经验分享》P17 的结论是：点位与 PB 的相关性高于与 PE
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
        return ('<h3>PB 与 PE 的相关性对照（P17 形式）</h3>'
                '<div class="scroll"><table><tr><th>口径</th><th>频率</th>'
                '<th>cp~PB</th><th>cp~PE</th><th>PB−PE（百分点）</th><th>PB 更高</th></tr>'
                f'{rows}</table></div>')

    return _corr_summary(d) + grid("水平值") + grid("变化率") + reference_table() + pb_vs_pe()


def render_fundamentals(d: ReportData) -> str:
    """4.3 财务分位与环比：环比分布并入主表，按 净利润TTM→净资产→营业总收入TTM 排序。"""
    if not d.fin_summary:
        return _missing(d.fin_warn or "财务数据不可用（可能超出接口可回溯范围）")

    head = ("<tr><th>指标</th><th>季数<br><span class='sub'>分位分母</span></th>"
            "<th>起</th><th>止</th><th>最新值</th><th>分位</th><th>最新环比</th>"
            "<th>环比均值<br><span class='sub'>正基数</span></th>"
            "<th>环比中位<br><span class='sub'>正基数</span></th><th>说明</th></tr>")

    order = {"np_ttm": 0, "equity": 1, "revenue_ttm": 2}
    summaries = sorted(d.fin_summary, key=lambda s: order.get(s.field, 9))
    body = ""
    for s in summaries:
        ok = s.enough_for_percentile
        pct_cell = "—" if s.latest_pct is None else f"{s.latest_pct * 100:.0f}%"
        qoq_cell = (pct(s.latest_qoq, 1, signed=True, already=True)
                    if s.latest_qoq is not None else "<span class='na'>N/A</span>")
        if s.latest_qoq is not None and s.latest_qoq_marker:
            qoq_cell += " <span class='sub'>※跨报告期</span>"
        g = d.fin_qoq.get(s.field) or {}
        pos = g.get("正基数") or {}
        neg = g.get("负基数") or {}

        def _dist(v: dict) -> str:
            if not v.get("count"):
                return "<span class='na'>—</span>"
            return (f"{pct(v.get('mean'), 2, signed=True, already=True)}"
                    f"<div class='sub'>{v['count']} 季</div>")

        mean_cell = _dist(pos)
        med_cell = ("<span class='na'>—</span>" if not pos.get("count")
                    else pct(pos.get("median"), 2, signed=True, already=True))
        desc = s.note or ""
        if s.latest_qoq_marker and s.latest_qoq_marker not in desc:
            desc = (desc + "；" if desc else "") + s.latest_qoq_marker
        if neg.get("count"):
            desc = (desc + "；" if desc else "") + (
                f"负基数 {neg['count']} 季：均值 "
                f"{pct(neg.get('mean'), 2, signed=True, already=True)} / 中位 "
                f"{pct(neg.get('median'), 2, signed=True, already=True)}（不计入正基数列）")
        body += (f"<tr><td>{esc(s.label)}</td>"
                 f"<td>{s.quarters}（{s.n_percentile or '—'}）</td>"
                 f"<td>{esc(s.first_period.isoformat()) if s.first_period else '—'}</td>"
                 f"<td>{esc(s.last_period.isoformat()) if s.last_period else '—'}</td>"
                 f"<td>{_big_money(s.latest)}</td><td>{pct_cell}</td>"
                 f"<td>{qoq_cell}</td><td>{mean_cell}</td><td>{med_cell}</td>"
                 f"<td style='text-align:left'>" + (esc(desc) if ok else '<span class="tag warn">财务数据不足</span> ' + esc(desc)) + "</td></tr>")

    return (f'<div class="scroll"><table>{head}{body}</table></div>'
            f'{_render_fin_periods(d)}{render_fin_distribution(d)}')


def _render_fin_periods(d: ReportData) -> str:
    """逐期财务核验表：把两期报告期、间隔、缺失季度和跨期/异常原因真正展示出来。"""
    status_text = {
        "normal_qoq": "正常相邻季度", "verified_missing_quarter": "跨报告期（非QoQ）",
        "data_quality_anomaly": "数据异常待核/口径断点",
        "core_report_unavailable": "核心定期报告期不可得",
        "record_field_missing": "理杏仁有记录但所需财务字段缺失/不可用",
        "missing_quarter_unverified": "缺季度未核实", "span_over_12m": "跨报告期超过12个月不可比",
    }
    labels = dict(fund_mod.FIN_FIELDS)
    rows_html = ""
    for fld, label in labels.items():
        for p in d.fin_points:
            if getattr(p, "placeholder", False):
                continue
            q = p.qoq.get(fld)
            q_cell = pct(q, 1, signed=True, already=True) if q is not None else "<span class='na'>N/A</span>"
            if p.qoq_marker and q is not None:
                q_cell += " <span class='sub'>※跨报告期</span>"
            st = status_text.get(getattr(p, "qoq_status", ""), "")
            if getattr(p, "qoq_status", "") == "verified_missing_quarter":
                st += "：" + getattr(p, "qoq_marker", "")
            if getattr(p, "qoq_marker", "") and getattr(p, "qoq_status", "") == "data_quality_anomaly":
                st += "：" + getattr(p, "qoq_marker", "")
            prev = getattr(p, "prev_period", None)
            gap = "、".join(x.isoformat() for x in getattr(p, "gap_quarters", []))
            rows_html += (f"<tr><td>{esc(label)}</td><td>{p.period.isoformat()}</td>"
                          f"<td>{_big_money(p.values.get(fld))}</td><td>{q_cell}</td>"
                          f"<td>{prev.isoformat() if prev else '—'}</td>"
                          f"<td>{getattr(p, 'span_quarters', 1) if prev else '—'}</td>"
                          f"<td>{esc(gap) if gap else '—'}</td>"
                          f"<td style='text-align:left'>{esc(st) if st else '首期无上期'}</td></tr>")
    if not rows_html:
        return ""
    return ('<h4>逐期财务与环比核验（报告期 / 上一实际期 / 间隔 / 缺失季度）</h4>'
            '<div class="scroll"><table><tr><th>指标</th><th>报告期</th><th>值</th><th>环比</th>'
            '<th>上一实际报告期</th><th>间隔季度</th><th>缺失季度</th><th>核验状态/原因</th></tr>'
            f'{rows_html}</table></div>')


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
    for (fld, label), tno in zip(fund_mod.FIN_FIELDS, (1, 3, 5)):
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
            pct_tbl += note
        else:
            pct_tbl = (f'<p class="sub">表{tno}　{esc(label)} · 分位分布：'
                       f'{esc(pdist["note"])}</p>')

        # ---- 表2/表4：环比增速分布
        if qdist["n"]:
            q_head = "".join(f"<th>{esc(b['label'])}</th>" for b in qdist["bins"])
            q_cell = "".join(f"<td>{b['share'] * 100:.1f}%</td>" for b in qdist["bins"])
            cross_n = sum(1 for p in d.fin_points
                          if p.qoq.get(fld) is not None and p.qoq_marker)
            q_title = f"{label} · 环比增速" + ("（含跨报告期比较，非QoQ）" if cross_n else "（QoQ）")
            qoq_tbl = (
                f'<table><tr><th colspan="2">表{tno + 1}　{esc(q_title)}</th></tr>'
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
            if cross_n:
                from fs_gaps import GAP_MARKER
                qoq_tbl += (f'<p class="sub">其中 {cross_n} 期为跨报告期比较（非QoQ）：'
                            f'{esc(GAP_MARKER)}；已在逐期数据注明两期报告期/间隔/缺失季度。</p>')
            if qdist["note"]:
                qoq_tbl += f'<p class="sub">{esc(qdist["note"])}</p>'
        else:
            qoq_tbl = (f'<p class="sub">表{tno + 1}　{esc(label)} · 环比：'
                       f'{esc(qdist["note"])}</p>')

        blocks.append(f'<div class="cols2">{pct_tbl}{qoq_tbl}</div>')

    if not blocks:
        return ""

    return '<h3>财务分位与环比分布（本指数自身历史）</h3>' + "".join(blocks)


# ---------------------------------------------------------------- 组装

def build_html(d: ReportData) -> str:
    """v93：页头 + 必读声明 + 五章（章内小节 1.1 / 2.1 / …）。"""
    body: list[str] = [render_header(d), render_declarations(d)]
    body.append('<div class="banner"><strong>PC估值排序</strong><span class="sub">'
                'PC估值排序：PE/PB/PS 非负值在前、负值在后，同号内数值升序；'
                '负值按更高估值处理，不删除。财务分位仍按自然升序。</span></div>')
    body.append('<nav class="toc"><b>章节</b>'
                '<a href="#sec-scheme" onclick="goSec(&#39;sec-scheme&#39;)">一 编制方案及跟踪基金</a>'
                '<a href="#sec-hold" onclick="goSec(&#39;sec-hold&#39;)">二 历史当下买入不同持有期统计</a>'
                '<a href="#sec-zone" onclick="goSec(&#39;sec-zone&#39;)">三 历史估值五分区不同持有期统计</a>'
                '<a href="#sec-attr" onclick="goSec(&#39;sec-attr&#39;)">四 指数涨跌归因</a>'
                '<a href="#sec-backtest" onclick="goSec(&#39;sec-backtest&#39;)">五 策略回测</a></nav>')
    body.append(_section("一", "编制方案及跟踪基金",
                         render_scheme(d) + render_funds(d)))
    body.append(_section("二", "历史当下买入不同持有期统计",
                         render_buy_window(d)))
    body.append(_section("三", "历史估值五分区不同持有期统计",
                         _render_zone_chart(d)
                         + _render_zone_spans(d) + render_matrix(d)))
    body.append(_section("四", "指数涨跌归因",
                         "<h3>4.1 指数点位与 PE-TTM/PB-TTM/PS-TTM 相关性</h3>"
                         + render_correlation(d)
                         + "<h3>4.2 指数点位涨跌贡献拆解（按 PE-TTM/PB-TTM/PS-TTM 及对应财务指标）</h3>"
                         + render_attribution(d)
                         + "<h3>4.3 财务指标分位与季度环比</h3>"
                         + render_fundamentals(d)))
    if d.bt_html:
        body.append(_section("五", "策略回测", d.bt_html))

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
<body><div class="wrap">{''.join(body)}{extra_notes}{foot}</div><script>function goSec(id){{var el=document.getElementById(id);if(!el)return;try{{el.scrollIntoView({{behavior:"smooth",block:"start"}});}}catch(e){{try{{el.scrollIntoView();}}catch(_e){{}}}}</script></body></html>
"""



def write(path: Path, d: ReportData) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build_html(d), encoding="utf-8")
    try:
        import number_display
        number_display.write_manifest(path, "功能三")
        import birth_certificate
        birth_certificate.write(path.parent, "功能三")
    except Exception:  # noqa: BLE001
        pass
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
