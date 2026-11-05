# -*- coding: utf-8 -*-
"""统一入口：功能二（选指）+ 功能三（估值分布）。

所有触发词都走同一入口：先跑全市场筛选，再跑全指数估值分布，
最后生成一个合并页面 reports_atlas/<日期>/report.html（两个页签）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import pathlib
import sys

BASE = pathlib.Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

TRIGGERS = {
    "选指数", "选指", "选基金", "选基", "选ETF",
    "筛选指数", "筛选基金", "筛选ETF",
    "可投ETF", "可投指数", "可投基金",
    "低估指数", "低估ETF", "低估基金", "低估指数基金",
    "全指数估值分布", "估值分布",
    "低估指数占比", "低估占比", "低估分布",
    "高估指数占比", "高估占比", "高估分布",
    "低估高估指数占比",
}


def _parse(argv: list[str] | None) -> tuple[str, pathlib.Path, int]:
    raw = list(sys.argv[1:] if argv is None else argv)
    trigger = raw[0] if raw and raw[0] in TRIGGERS else "选指"
    if raw and raw[0] in TRIGGERS:
        raw = raw[1:]
    ap = argparse.ArgumentParser(description="功能二+功能三统一入口")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default="")
    ns = ap.parse_args(raw)
    out = pathlib.Path(ns.out or (BASE / "reports_atlas" / f"{dt.date.today():%Y%m%d}"))
    return trigger, out, ns.workers


def _write_combined(out: pathlib.Path, trigger: str,
                    scr_dir: pathlib.Path, dist_dir: pathlib.Path) -> None:
    scr_report = scr_dir / "report.html"
    dist_report = dist_dir / "report.html"
    counts = {}
    try:
        counts = json.loads((scr_dir / "results.json").read_text(encoding="utf-8"))["counts"]
    except Exception:  # noqa: BLE001
        pass
    selected = counts.get("selected", "—")
    total = counts.get("total", "—")
    cutoff = counts.get("data_cutoff", "—")
    scr_rel = os.path.relpath(scr_report, out).replace(os.sep, "/")
    dist_rel = os.path.relpath(dist_report, out).replace(os.sep, "/")
    h = f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>指数投资 Atlas · 选指 + 估值分布 {cutoff}</title>
<style>
:root{{--bg:#f7f3e9;--fg:#1f2d24;--muted:#6d786e;--line:#dcd5c5;--acc:#275b3d}}
*{{box-sizing:border-box}} body{{margin:0;background:var(--bg);color:var(--fg);
font-family:-apple-system,"Microsoft YaHei",sans-serif}}
.wrap{{max-width:1500px;margin:0 auto;padding:18px 18px 34px}}
header{{display:flex;align-items:flex-end;justify-content:space-between;gap:18px;flex-wrap:wrap}}
h1{{font-size:30px;margin:0 0 4px}} .sub{{color:var(--muted);font-size:12px}}
.kpis{{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0}}
.kpi{{background:#fffdf8;border:1px solid var(--line);border-radius:9px;padding:6px 11px;
font-size:11px;color:var(--muted)}} .kpi b{{color:var(--fg);font-size:15px;margin-left:6px}}
.tabs{{display:flex;gap:6px;margin:12px 0 0}}
.tab{{border:1px solid var(--line);background:#fffdf8;color:var(--fg);border-radius:999px;
padding:5px 14px;font-size:12px;cursor:pointer}} .tab.on{{background:#275b3d;color:#fff;border-color:#275b3d}}
.links{{margin:8px 0}} .links a{{font-size:11px;color:#275b3d;margin-right:14px}}
iframe{{width:100%;height:calc(100vh - 235px);min-height:640px;border:1px solid var(--line);
border-radius:10px;background:#fff;display:none}} iframe.on{{display:block}}
</style></head><body><div class="wrap">
<header><div><h1>指数投资 Atlas</h1>
<div class="sub">选指 + 全指数估值分布 · 数据截止 {html.escape(str(cutoff))} · 触发词：{html.escape(trigger)}</div></div></header>
<div class="kpis"><div class="kpi">指数总数<b>{total}</b></div>
<div class="kpi">入选<b>{selected}</b></div>
<div class="kpi">数据截止<b>{html.escape(str(cutoff))}</b></div></div>
<div class="links"><a href="{html.escape(scr_rel)}" target="_blank">打开选指报告</a>
<a href="{html.escape(dist_rel)}" target="_blank">打开估值分布报告</a></div>
<div class="tabs"><button class="tab on" onclick="showTab('scr',this)">选指结果</button>
<button class="tab" onclick="showTab('dist',this)">全指数估值分布</button></div>
<iframe id="scr" class="on" src="{html.escape(scr_rel)}"></iframe>
<iframe id="dist" src="{html.escape(dist_rel)}"></iframe>
<script>
function showTab(id,btn){{
  document.querySelectorAll('iframe').forEach(x=>x.classList.remove('on'));
  document.querySelectorAll('.tab').forEach(x=>x.classList.remove('on'));
  document.getElementById(id).classList.add('on'); btn.classList.add('on');
}}
</script></div></body></html>'''
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.html").write_text(h, encoding="utf-8")
    (out / "README.txt").write_text(
        "选指报告: " + str(scr_report) + "\n估值分布报告: " + str(dist_report) + "\n",
        encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    trigger, out, workers = _parse(argv)
    date = f"{dt.date.today():%Y%m%d}"
    scr_dir = BASE / "reports_screen" / date
    dist_dir = BASE / "reports_distribution" / date
    out.mkdir(parents=True, exist_ok=True)
    print(f"=== 功能二：选指数（{date}）===", flush=True)
    import screen
    rc1 = screen.main(["--workers", str(workers), "--out", str(scr_dir)])
    if rc1 not in (0, 3):
        print(f"❌ 选指失败，退出码 {rc1}", file=sys.stderr)
        return rc1
    print(f"=== 功能三：全指数估值分布（{date}）===", flush=True)
    import distribution
    focus = "all"
    if "低估高估" in trigger or "高估低估" in trigger:
        focus = "both"
    elif "低估" in trigger:
        focus = "low"
    elif "高估" in trigger:
        focus = "high"
    rc2 = distribution.main(["--out", str(dist_dir), "--focus", focus])
    if rc2 != 0:
        print(f"❌ 估值分布失败，退出码 {rc2}", file=sys.stderr)
        return rc2
    _write_combined(out, trigger, scr_dir, dist_dir)
    print(f"合并报告：{out / 'report.html'}")
    print(f"选指报告：{scr_dir / 'report.html'}")
    print(f"估值分布：{dist_dir / 'report.html'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
