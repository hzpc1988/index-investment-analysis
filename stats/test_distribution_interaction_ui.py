# -*- coding: utf-8 -*-
"""真实交互（无浏览器环境用 JS 引擎 + DOM 模拟）：三指标 × 五时间按钮真正 click。

py_mini_racer 是可选本地依赖；若 CI 未安装则 skip（本地完整跑会执行）。
测试执行报告自身 JS（不是重写 filtered），click 由绑定到按钮的 addEventListener
监听器触发，再核对 state、选中类、canvas 重绘、横轴起始年份与 tooltip 几何。
"""
from __future__ import annotations

import datetime as dt
import json
import re

import pytest

import distribution

pytest.importorskip("py_mini_racer")
from py_mini_racer import MiniRacer  # noqa: E402

YEARS = (0, 20, 15, 10, 5)


def _fixture(tmp_path):
    dates = [dt.date(y, m, 1) for y in range(2001, 2027) for m in range(1, 13)]
    counts = {d: [1, 1, 2, 1, 1] for d in dates}
    rows_by_metric = {}
    for label, _ in distribution.METRICS:
        rows = distribution.build_rows(counts)
        n = len(rows)
        for i, r in enumerate(rows):
            r["中位分位"] = round((i + 1) / n, 8)
            r["_in_main_stats"] = True
        rows_by_metric[label] = rows
    last = dates[-1].isoformat()
    meta = {
        "total": 1, "loaded": 1, "failures": [],
        "start": dates[0].isoformat(), "end": last,
        "end_by_metric": {m: last for m, _ in distribution.METRICS},
        "latest_stats_day": last,
        "stats_day_by_metric": {m: last for m, _ in distribution.METRICS},
        "latest_trading_day_by_area": {"cn": last, "hk": last, "us": last},
        "counts_by_area": {"cn": 1, "hk": 1, "us": 1},
        "window_by_area": {}, "target_unconfirmed": [],
        "fallback_indices": [], "metric_gaps": [],
        "conservative_data_end_by_area": {"cn": last, "hk": last, "us": last},
    }
    distribution.write_report(tmp_path, rows_by_metric, meta, "all")
    html = next(tmp_path.glob("估值分布_*.html")).read_text(encoding="utf-8")
    return html


_PRELUDE = r"""
var __drawCount={PE:0,PB:0,PS:0};
var __logs={PE:[],PB:[],PS:[]};
var __denomDrawCount={PE:0,PB:0,PS:0};
var __denomLogs={PE:[],PB:[],PS:[]};
var __buttons={PE:[],PB:[],PS:[]};
var __tips={},__boxes={},__canvases={},__stacks={},__denomCanvases={},__lives={};
function __cl(el){
  var s={};
  return {add:function(c){s[c]=1;},remove:function(c){delete s[c];},
          contains:function(c){return !!s[c];},
          toggle:function(c,on){if(on)s[c]=1;else delete s[c];},
          _set:s};
}
function __el(id,tag){
  var e={id:id,tag:tag||"div",style:{},dataset:{},classList:__cl(),_listeners:{},
    addEventListener:function(t,fn){(this._listeners[t]=this._listeners[t]||[]).push(fn);},
    click:function(){(this._listeners.click||[]).forEach(function(fn){fn();});},
    getBoundingClientRect:function(){return this._rect||{left:0,top:0,width:1080,height:370};},
    querySelector:function(sel){if(sel===".tip")return this._tip;if(sel===".hover-line")return this._line;return null;},
    closest:function(sel){if(sel===".chart-stack")return this._stack||null;return null;},
    _rect:{left:20,top:10,width:1080,height:370}
  };
  return e;
}
function __ctx(metric,kind){
  var log=kind==="den"?__denomLogs[metric]:__logs[metric];
  function noop(){}
  return {setTransform:noop,clearRect:function(){if(kind==="den")__denomDrawCount[metric]++;else __drawCount[metric]++;log.length=0;},
    beginPath:noop,moveTo:function(){},lineTo:function(){},closePath:noop,fill:noop,stroke:noop,arc:noop,
    fillText:function(t){log.push(String(t));},save:noop,restore:noop,setLineDash:noop,
    fillRect:noop,createLinearGradient:function(){return {addColorStop:function(){}};},
    _fill:[],_stroke:[],fillStyle:"",strokeStyle:"",lineWidth:1,font:"",textAlign:"",textBaseline:"",lineJoin:""};
}
["PE","PB","PS"].forEach(function(label){
  var c=__el("area-"+label,"canvas");
  c.getContext=function(){return __ctx(label);};
  c.getBoundingClientRect=function(){return {left:20,top:10,width:1080,height:370};};
  var box=__el("box-"+label,"div");
  box._rect={left:20,top:10,width:1080,height:370};
  var tip=__el("tip-"+label,"div"); tip.style={display:"none",left:"0px",top:"0px"}; tip.offsetWidth=420;
  var line=__el("line-"+label,"div"); line.style={display:"none"};
  var stack=__el("stack-"+label,"div"); stack._line=line; stack._rect={left:20,top:10,width:1080,height:370};
  box._tip=tip; box._stack=stack; c.parentElement=box;
  var dc=__el("den-"+label,"canvas");
  dc.getContext=function(){return __ctx(label,"den");};
  dc.getBoundingClientRect=function(){return {left:20,top:390,width:1080,height:90};};
  dc._stack=stack; dc.parentElement=stack;
  var live=__el("live-"+label,"span"); live.innerHTML="";
  __denomCanvases[label]=dc; __lives[label]=live;
  __tips[label]=tip; __boxes[label]=box; __canvases[label]=c; __stacks[label]=stack; c._box=box;
  var wrap=__el("wrap-"+label,"div"); wrap._stack=stack;
});
var __buttonsByMetric={PE:[],PB:[],PS:[]};
["0","20","15","10","5"].forEach(function(y,idx){
  ["PE","PB","PS"].forEach(function(label){
    var b=__el("btn-"+label+"-"+y,"button"); b.dataset.years=y; b.dataset.range=label;
    if(y==="20")b.classList.add("on");
    __buttonsByMetric[label].push(b);
  });
});
var document={
  getElementById:function(id){if(id==="chart-data")return {textContent:__CHART_JSON};
    if(id.indexOf("area-")===0)return __canvases[id.slice(5)]||null;
    if(id.indexOf("den-live-")===0)return __lives[id.slice(9)]||null;
    if(id.indexOf("den-")===0)return __denomCanvases[id.slice(4)]||null;return null;},
  querySelector:function(sel){var m=/^#area-(PE|PB|PS)$/.exec(sel);if(m)return __canvases[m[1]];return null;},
  querySelectorAll:function(sel){
    var m=/^\[data-range="(PE|PB|PS)"\] button$/.exec(sel);
    if(m)return __buttonsByMetric[m[1]];
    var m2=/^\[data-toggle-metric="(PE|PB|PS)"\]$/.exec(sel);
    if(m2)return [];
    return [];
  },
  addEventListener:function(){}
};
var __rafQ=[];
function requestAnimationFrame(fn){try{fn();}catch(e){}return 0;}
function cancelAnimationFrame(){}
function setTimeout(fn,ms){return 0;}
function clearTimeout(){}
var window={devicePixelRatio:1,addEventListener:function(){},
  requestIdleCallback:function(fn){return 0;},cancelIdleCallback:function(){}};
"""


def _engine(html):
    m = re.search(r'<script type="application/json" id="chart-data">(.*?)</script>\s*<script>(.*?)</script>', html, re.S)
    assert m, "chart-data / report JS not found"
    chart_json, js = m.group(1), m.group(2)
    ctx = MiniRacer()
    ctx.eval("var __CHART_JSON=" + json.dumps(chart_json, ensure_ascii=False) + ";")
    ctx.eval(_PRELUDE)
    ctx.eval(js)
    return ctx


def _inspect(ctx, metric, years):
    return json.loads(ctx.eval(
        "JSON.stringify((function(){"
        f"var bs=__buttonsByMetric[{metric!r}];var b=bs.filter(function(x){{return String(x.dataset.years)==={str(years)!r};}})[0];"
        "var before=__drawCount." + metric + ";"
        "var dbefore=__denomDrawCount." + metric + ";"
        "b.click();"
        "var dates=filtered(" + repr(metric) + ",state[" + repr(metric) + "]).dates;"
        "var yearsLabels=__logs[" + repr(metric) + "].filter(function(x){return /^\\d{4}$/.test(x);});"
        "return {state:state[" + repr(metric) + "],selected:bs.filter(function(x){return x.classList.contains('on');}).map(function(x){return Number(x.dataset.years);}),"
        "draws:__drawCount." + metric + "-before,denomDraws:__denomDrawCount." + metric + "-dbefore,firstYear:yearsLabels[0]||null,firstDate:dates[0],lastDate:dates[dates.length-1]};"
        "})())"
    ))


def test_click_all_five_time_buttons_for_all_three_metrics(tmp_path):
    html = _fixture(tmp_path)
    ctx = _engine(html)
    for metric in ("PE", "PB", "PS"):
        starts = []
        for years in YEARS:
            got = _inspect(ctx, metric, years)
            assert got["state"] == years, (metric, years, got)
            assert got["selected"] == [years], (metric, years, got)
            assert got["draws"] >= 1, (metric, years, got)
            assert got["denomDraws"] >= 1, (metric, years, got)
            # 画布实际重绘出的横轴起始年份 = 当前默认图过滤序列首日年份。
            assert got["firstYear"] == got["firstDate"][:4], (metric, years, got)
            starts.append(got["firstDate"])
        assert len(set(starts)) == 5, (metric, starts)


def test_tooltip_actual_mousemove_and_no_overflow(tmp_path):
    html = _fixture(tmp_path)
    ctx = _engine(html)
    # 先用真实 click 选 全部，再触发 cv.onmousemove（实际绑定）→ rAF 内 showTip。
    _inspect(ctx, "PE", 0)
    ctx.eval("""
      __boxes.PE._rect={left:20,top:10,width:1080,height:370};
      __tips.PE.offsetWidth=420;
      __canvases.PE.onmousemove({clientX:520});
    """)
    tip = json.loads(ctx.eval("JSON.stringify({display:__tips.PE.style.display,left:__tips.PE.style.left,side:__tips.PE.dataset.side,html:__tips.PE.innerHTML})"))
    assert tip["display"] == "block"
    assert "tip-date" in tip["html"] and "tip-n" in tip["html"]
    assert "历史分位" in tip["html"] and "只</em>" in tip["html"]
    left = float(tip["left"].replace("px", ""))
    assert left >= 8 and left + 420 <= 1080 - 8 + 0.01
    linked = json.loads(ctx.eval("JSON.stringify({live:__lives.PE.innerHTML,line:__stacks.PE._line.style.display})"))
    assert "只" in linked["live"] and linked["line"] == "block"
    # 真正触发下方分母 canvas 的 mousemove：同一 tooltip、同一 hover-line、live 标签同步。
    ctx.eval("__denomCanvases.PE.onmousemove({clientX:620});")
    linked2 = json.loads(ctx.eval("JSON.stringify({live:__lives.PE.innerHTML,line:__stacks.PE._line.style.display,tip:__tips.PE.style.display,html:__tips.PE.innerHTML,denomCallbacks:typeof __denomCanvases.PE.onmousemove})"))
    assert linked2["tip"] == "block" and linked2["line"] == "block"
    assert "只</em>" in linked2["html"] and "只" in linked2["live"]
    assert linked2["denomCallbacks"] == "function"
    assert 'id="den-live-PE"' in html and '<canvas id="den-PE">' in html and 'class="canvas-box chart-denom"' in html
    # 窄屏：tip 宽度不超过视口，tipPlacement 仍把整框限制在边界内。
    ctx.eval("""
      __boxes.PE._rect={left:20,top:10,width:360,height:370};
      __tips.PE.offsetWidth=336;
      __canvases.PE.onmousemove({clientX:300});
    """)
    tip2 = json.loads(ctx.eval("JSON.stringify({left:__tips.PE.style.left,display:__tips.PE.style.display})"))
    left2 = float(tip2["left"].replace("px", ""))
    assert tip2["display"] == "block"
    assert left2 >= 8 and left2 + 336 <= 360 - 8 + 0.01
    # 版式：由最长内容行定宽、仅受视口限制，不再有340px窄上限。
    assert "width:max-content" in html and "max-width:calc(100vw - 24px)" in html
    assert "min(340px" not in html
    assert ".tip .tip-grid{display:grid;grid-template-columns:1fr 1fr;gap:4px 14px;align-items:center}" in html
    assert ".tip .tip-item{display:grid;grid-template-columns:auto 1fr auto;align-items:baseline;column-gap:4px;min-width:0;white-space:nowrap}" in html
    assert ".tip .tip-med{grid-column:1/-1;display:flex;justify-content:space-between" in html
    assert "display:flex;flex-wrap:wrap" not in html and "gap:3px 10px" not in html
    assert "tip-n" in html and "d.median_pct" in html


def test_no_common_day_metric_block_hidden(tmp_path):
    # 直接校验已有 UI 规则：没有默认图有效行的指标不出 section/KPI/canvas。
    dates = [dt.date(2026, 12, 24)]
    counts = {d: [1, 1, 2, 1, 1] for d in dates}
    rows_by_metric = {m: distribution.build_rows(counts) for m, _ in distribution.METRICS}
    for m, rows in rows_by_metric.items():
        for r in rows:
            r["_in_main_stats"] = (m == "PE")
    last = dates[0].isoformat()
    meta = {"total": 1, "loaded": 1, "failures": [], "start": last, "end": last,
            "end_by_metric": {m: last for m, _ in distribution.METRICS},
            "latest_stats_day": last,
            "stats_day_by_metric": {m: last for m, _ in distribution.METRICS},
            "latest_trading_day_by_area": {"cn": last, "hk": last, "us": last},
            "counts_by_area": {"cn": 1, "hk": 1, "us": 1}, "window_by_area": {},
            "target_unconfirmed": [], "fallback_indices": [], "metric_gaps": [],
            "conservative_data_end_by_area": {"cn": last, "hk": last, "us": last}}
    distribution.write_report(tmp_path, rows_by_metric, meta, "all")
    html = next(tmp_path.glob("估值分布_*.html")).read_text(encoding="utf-8")
    assert '<section class="panel" id="pe">' in html
    assert '<section class="panel" id="pb">' not in html
    assert '<section class="panel" id="ps">' not in html
    assert "暂无" not in html and "无数据" not in html


def test_six_kpis_are_one_balanced_row_with_inline_values(tmp_path):
    """六格 KPI：桌面六列一行、每格标签+百分比/分母在同一行、数值与图数据一致。"""
    html = _fixture(tmp_path)
    # 桌面：6列等宽 grid；每格 row 布局；数值字号缩小为16px；窄屏有3列/2列自适应。
    assert ".kpis{display:grid!important;grid-template-columns:repeat(6,minmax(0,1fr))!important;" in html
    assert ".kpis .kpi{display:flex!important;flex-direction:row!important;align-items:baseline!important;" in html
    assert ".kpis .kpi>span{display:inline-block!important;font-family:inherit!important;" in html
    assert "font-size:16px!important" in html
    assert ".kpis .kpi{display:flex!important;flex-direction:column!important" not in html
    assert "@media(max-width:700px)" in html and "grid-template-columns:repeat(3,minmax(0,1fr))!important" in html
    assert "@media(max-width:440px)" in html and "grid-template-columns:repeat(2,minmax(0,1fr))!important" in html
    chart = json.loads(re.search(
        r'<script[^>]*id=["\']chart-data["\'][^>]*>(.*?)</script>', html, re.S).group(1))
    for label, _ in distribution.METRICS:
        lsec = re.search(rf'<section[^>]*id="{label.lower()}"[^>]*>(.*?)</section>', html, re.S).group(1)
        assert len(re.findall(r'<div class="kpi(?: kpi--denom)?">', lsec)) == 6, label
        # 五区：标签与百分比都在同一 .kpi 容器中，顺序为 低/次低/中/次高/高。
        zone_items = re.findall(
            r'<div class="kpi"><b><i class="sw"[^>]*></i>([^<]+)</b>'
            r'<span data-kpi-zone="([^"]+)">([^<]+)</span></div>', lsec)
        assert [z[0] for z in zone_items] == ["低估", "次低", "中", "次高", "高估"]
        assert [z[1] for z in zone_items] == ["低估", "次低", "中", "次高", "高估"]
        want = [f"{chart[label]['bands'][j][-1]:.2f}%" for j in range(5)]
        assert [z[2] for z in zone_items] == want, (label, zone_items, want)
        # 计入指数：标签、箭头、分母数字同属一个 .kpi 行；分母与 chart-data 一致。
        dm = re.search(
            r'<div class="kpi kpi--denom"><div class="kpi-label"><b>计入指数</b>'
            r'<details class="gap-fold kpi-fold".*?</details></div>'
            r'<span data-kpi-denom="(\d+)">([^<]+)</span></div>', lsec, re.S)
        assert dm, label
        assert int(dm.group(1)) == chart[label]["denom"][-1] == int(dm.group(2))
