# -*- coding: utf-8 -*-
"""功能三：全指数估值分布。

输入（第一个参数可带触发词）：
  全指数估值分布 / 估值分布 / 低估指数占比 / 高估指数占比 /
  低估高估指数占比 / 低估指数曲线 / 高估指数曲线 / 高估低估指数曲线

输出：
  reports_distribution/<YYYYMMDD>/
    report.html / report.md
    distribution_PE.csv / distribution_PB.csv / distribution_PS.csv

口径：
  - 全市场所有指数；每只指数等权；
  - 日期轴 = 所有指数实际交易日的并集；不补自然日、不前向填充日期；
  - 单指数只在“有该指标分位 + 满 100 个交易日 + 已进入估值分区”时计入；
  - PE/PB/PS 三套独立分母；
  - 五分区与功能一一致：[0,20] 低估，(20,35] 次低，(35,65] 中，
    (65,80] 次高，(80,100] 高估；端点归左档。
"""

from __future__ import annotations

import argparse
import bisect
import csv
import datetime as dt
import html
import pathlib
import sys
import time
from collections import defaultdict
from typing import Any

import config
import data_source
import index_universe
from stats import percentile

BASE = pathlib.Path(__file__).resolve().parent

TRIGGERS = (
    "全指数估值分布", "估值分布", "低估指数占比", "高估指数占比",
    "低估高估指数占比", "低估指数曲线", "高估指数曲线", "高估低估指数曲线",
)
METRICS = (("PE", "pe"), ("PB", "pb"), ("PS", "ps"))
ZONES = ("低估", "次低", "中", "次高", "高估")
DEFAULT_OUT = BASE / "reports_distribution"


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
    raw = str(getattr(info, "launch_date", "") or "")[:10]
    try:
        d = dt.date.fromisoformat(raw)
    except ValueError:
        return dt.date(2000, 1, 1)
    return max(d, dt.date(2000, 1, 1))


def _cached_end(info: index_universe.IndexInfo) -> dt.date | None:
    try:
        cached = data_source._read_cache("fundamental", info.area, info.code,
                                         ttl=float("inf"))
        rows = (cached or {}).get("data") or []
        dates = [r.get("date", "")[:10] for r in rows
                 if isinstance(r, dict) and r.get("date")]
        if dates:
            d = dt.date.fromisoformat(max(dates))
            if (dt.date.today() - d).days <= 7:
                return d
    except Exception:  # noqa: BLE001
        pass
    return None


def _expanding_pcts(values: list[float]) -> list[float | None]:
    """快速扩张分位；语义与功能一逐点 avg_rank 一致，不改功能一文件。"""
    s = [float(v) for v in values]
    for k, v in enumerate(s):
        if v != v:
            raise ValueError(f"序列第 {k} 个值是 NaN")
    out: list[float | None] = []
    ordered: list[float] = []
    for i, x in enumerate(s):
        bisect.insort_left(ordered, x)
        n = i + 1
        if n < percentile.WINDOW:
            out.append(None)
            continue
        lo = bisect.bisect_left(ordered, x)
        hi = bisect.bisect_right(ordered, x)
        rank = (lo + 1 + hi) / 2.0
        out.append((rank - 1.0) / (n - 1.0))
    return out


def _pcts(daily: list) -> tuple[dict[str, list[float | None]], dict[str, list[bool]]]:
    pcts: dict[str, list[float | None]] = {}
    masks: dict[str, list[bool]] = {}
    for label, fld in METRICS:
        vals = [getattr(p, fld) for p in daily]
        if all(v is None for v in vals):
            pcts[label] = [None] * len(daily)
            masks[label] = [False] * len(daily)
            continue
        filled: list[float | None] = []
        last = None
        for v in vals:
            if v is not None:
                last = v
            filled.append(last)
        if any(v is None for v in filled):
            pcts[label] = [None] * len(daily)
            masks[label] = [False] * len(daily)
            continue
        seq = _expanding_pcts([float(v) for v in filled])
        pcts[label] = seq
        masks[label] = percentile.zone_gate_mask(seq)
    return pcts, masks


def load_one(info: index_universe.IndexInfo,
             ds: data_source.DataSource) -> tuple[list[dt.date],
                                                   dict[str, list[float | None]],
                                                   dict[str, list[bool]]]:
    end = _cached_end(info) or dt.date.today()
    r = ds.fetch_fundamental(info.code, _fetch_start(info), end, area=info.area)
    if not r.ok or not r.daily:
        raise RuntimeError(r.reason or "无日频数据")
    dates = [p.date for p in r.daily]
    pcts, masks = _pcts(r.daily)
    return dates, pcts, masks


def add_counts(counts: dict[str, dict[dt.date, list[int]]],
               dates: list[dt.date],
               pcts: dict[str, list[float | None]],
               masks: dict[str, list[bool]]) -> None:
    for label, _ in METRICS:
        seq, gate = pcts[label], masks[label]
        bucket = counts.setdefault(label, defaultdict(lambda: [0, 0, 0, 0, 0]))
        for d, p, ok in zip(dates, seq, gate):
            if p is None or not ok:
                continue
            # zone_index 端点归左档：20→1，35→2，65→3，80→4，100→5
            zone = percentile.zone_index(float(p))
            bucket[d][zone - 1] += 1


def build_rows(counts: dict[dt.date, list[int]]) -> list[dict[str, Any]]:
    rows = []
    for d in sorted(counts):
        arr = counts[d]
        denom = sum(arr)
        if denom <= 0:
            continue
        rows.append({
            "日期": d.isoformat(),
            "低估": arr[0] / denom,
            "次低": arr[1] / denom,
            "中": arr[2] / denom,
            "次高": arr[3] / denom,
            "高估": arr[4] / denom,
            "计入指数数": denom,
        })
    return rows


def _pct(v: float) -> str:
    return f"{v * 100:.2f}%"


def _fmt_row(r: dict[str, Any]) -> dict[str, Any]:
    out = {"日期": r["日期"], "计入指数数": r["计入指数数"]}
    for z in ZONES:
        out[f"{z}占比"] = _pct(r[z])
    return out


def write_csv(path: pathlib.Path, rows: list[dict[str, Any]]) -> None:
    cols = ["日期"] + [f"{z}占比" for z in ZONES] + ["计入指数数"]
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(_fmt_row(r) for r in rows)


def _line_svg(rows: list[dict[str, Any]]) -> str:
    """低估、高估两条曲线；纯 SVG，不依赖绘图库。"""
    if not rows:
        return "<p>（无数据）</p>"
    w, h = 1100, 320
    pad_l, pad_r, pad_t, pad_b = 56, 18, 18, 38
    iw, ih = w - pad_l - pad_r, h - pad_t - pad_b
    n = len(rows)
    def x(i: int) -> float:
        return pad_l + (iw * i / (n - 1) if n > 1 else iw / 2)
    def y(v: float) -> float:
        return pad_t + ih * (1 - max(0.0, min(1.0, v)))
    lows = " ".join(f"{x(i):.1f},{y(r['低估']):.1f}" for i, r in enumerate(rows))
    highs = " ".join(f"{x(i):.1f},{y(r['高估']):.1f}" for i, r in enumerate(rows))
    grid = []
    for cur in (0, 25, 50, 75, 100):
        yy = y(cur / 100)
        grid.append(f'<line x1="{pad_l}" y1="{yy:.1f}" x2="{w-pad_r}" y2="{yy:.1f}" '
                    f'stroke="#263241"/><text x="8" y="{yy+4:.1f}" fill="#8fa3b8" '
                    f'font-size="12">{cur}%</text>')
    labels = ""
    for idx in sorted({0, n - 1, n // 2}):
        labels += (f'<text x="{x(idx):.1f}" y="{h-14}" fill="#8fa3b8" font-size="12" '
                   f'text-anchor="middle">{html.escape(str(rows[idx]["日期"]))}</text>')
    return (f'<svg viewBox="0 0 {w} {h}" width="100%" height="320" role="img">'
            + "".join(grid)
            + f'<polyline points="{lows}" fill="none" stroke="#ffb454" stroke-width="2"/>'
            + f'<polyline points="{highs}" fill="none" stroke="#6fc3ff" stroke-width="2"/>'
            + labels
            + '<text x="70" y="14" fill="#ffb454" font-size="13">低估占比</text>'
            + f'<text x="170" y="14" fill="#6fc3ff" font-size="13">高估占比</text>'
            + "</svg>")


def _bar_html(latest: dict[str, Any]) -> str:
    bars = []
    for z in ZONES:
        v = float(latest[z])
        bars.append(
            f'<div class="barwrap"><div class="bar" style="height:{max(2, v*100):.2f}%">'
            f'<span>{_pct(v)}</span></div><div class="barlabel">{z}</div></div>')
    return f'<div class="bars">{"".join(bars)}</div>'


def _table_html(rows: list[dict[str, Any]], max_rows: int = 0) -> str:
    shown = rows if max_rows <= 0 else rows[-max_rows:]
    head = "".join(f"<th>{c}</th>" for c in
                   ["日期"] + [f"{z}占比" for z in ZONES] + ["计入指数数"])
    body = []
    for r in shown:
        body.append("<tr>" + "".join(
            f"<td>{html.escape(str(v))}</td>" for v in
            ([r["日期"]] + [_pct(r[z]) for z in ZONES] + [r["计入指数数"]])) + "</tr>")
    return (f'<div class="scroll"><table><thead><tr>{head}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></div>')


def write_report(out_dir: pathlib.Path, rows_by_metric: dict[str, list[dict[str, Any]]],
                 meta: dict[str, Any], focus: str) -> None:
    labels = {"all": "全部", "low": "低估", "high": "高估", "both": "低估与高估"}
    css = """
body{background:#0f1419;color:#dbe4ee;font:14px/1.6 -apple-system,"Microsoft YaHei",sans-serif;margin:0;padding:28px}
h1{font-size:24px}h2{font-size:18px;margin-top:28px;color:#8fd3ff}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{border:1px solid #2a333e;padding:6px 8px;text-align:left}
th{background:#1e252e;color:#9fb3c8}.scroll{max-height:460px;overflow:auto}
.sub{color:#9aa8b8}.bars{height:240px;display:flex;align-items:flex-end;gap:18px;margin:24px 0;max-width:700px}
.barwrap{flex:1;height:100%;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;gap:6px}
.bar{width:100%;background:#3c8dbc;border-radius:3px 3px 0 0;display:flex;align-items:flex-start;justify-content:center;min-height:2px}
.bar span{font-size:12px;color:#e8f2fb;padding-top:3px;white-space:nowrap}.barlabel{color:#9fb3c8;font-size:12px}
"""
    sections = []
    for label, _ in METRICS:
        rows = rows_by_metric.get(label) or []
        if not rows:
            sections.append(f"<h2>{label}-TTM</h2><p>（无数据）</p>")
            continue
        latest = rows[-1]
        sections.append(
            f"<h2>{label}-TTM</h2>"
            f"<p class='sub'>最新有效交易日：{latest['日期']}，计入指数 {latest['计入指数数']}；"
            f"低估占比 {_pct(latest['低估'])}，高估占比 {_pct(latest['高估'])}。</p>"
            + _bar_html(latest)
            + "<h3>低估 / 高估曲线</h3>" + _line_svg(rows)
            + "<h3>每日分布</h3>" + _table_html(rows))
    h = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>功能三：全指数估值分布</title><style>{css}</style></head><body>
<h1>功能三：全指数估值分布</h1>
<p class="sub">重点：{labels.get(focus, "全部")}。口径：每只指数等权；PE/PB/PS 三套独立统计；五个分区占比加总 100%。</p>
<p>指数总数 {meta['total']}；成功取数 {meta['loaded']}；取数失败 {len(meta['failures'])}；
日期范围 {meta.get('start', '—')} 至 {meta.get('end', '—')}；参数：{html.escape(str(meta['params']))}。</p>
{"".join(sections)}
</body></html>"""
    (out_dir / "report.html").write_text(h, encoding="utf-8")

    lines = ["# 功能三：全指数估值分布", "",
             f"- 重点：{labels.get(focus, '全部')}",
             f"- 指数总数 {meta['total']}；成功取数 {meta['loaded']}；取数失败 {len(meta['failures'])}",
             f"- 日期范围 {meta.get('start', '—')} 至 {meta.get('end', '—')}",
             f"- 参数：{meta['params']}", ""]
    for label, _ in METRICS:
        rows = rows_by_metric.get(label) or []
        lines += [f"## {label}-TTM", ""]
        if not rows:
            lines += ["（无数据）", ""]
            continue
        latest = rows[-1]
        lines += [f"最新有效交易日：{latest['日期']}；计入指数 {latest['计入指数数']}；"
                  f"低估 {_pct(latest['低估'])}；高估 {_pct(latest['高估'])}。", "",
                  "| 日期 | 低估 | 次低 | 中 | 次高 | 高估 | 计入指数数 |",
                  "|---|---:|---:|---:|---:|---:|---:|"]
        for r in rows[-120:]:
            lines.append(f"| {r['日期']} | {_pct(r['低估'])} | {_pct(r['次低'])} | "
                         f"{_pct(r['中'])} | {_pct(r['次高'])} | {_pct(r['高估'])} | {r['计入指数数']} |")
        lines += ["", "> 完整每日数据见 CSV；曲线见 HTML 报告。", ""]
    (out_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _parse_args(argv: list[str]) -> argparse.Namespace:
    if argv and argv[0] in TRIGGERS:
        argv = argv[1:]
    p = argparse.ArgumentParser(description="功能三：全指数估值分布")
    p.add_argument("--codes", default="", help="调试用：逗号分隔代码；默认全量")
    p.add_argument("--limit", type=int, default=0, help="调试用：只跑前 N 只")
    p.add_argument("--out", default="", help="输出目录；默认 reports_distribution/<YYYYMMDD>")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    focus = _focus_of(raw)
    args = _parse_args(raw)
    try:
        u = index_universe.get_universe()
    except Exception as e:  # noqa: BLE001
        print(f"❌ 指数清单加载失败：{e}", file=sys.stderr)
        return 1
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
    counts: dict[str, dict[dt.date, list[int]]] = {}
    failures: list[dict[str, str]] = []
    t0 = time.time()

    for i, info in enumerate(items, 1):
        try:
            dates, pcts, masks = load_one(info, ds)
            add_counts(counts, dates, pcts, masks)
            print(f"[{i}/{len(items)}] {info.area}/{info.code} {info.name}")
        except Exception as e:  # noqa: BLE001
            failures.append({"area": info.area, "code": info.code,
                             "name": info.name, "reason": f"{type(e).__name__}: {e}"})
            print(f"[{i}/{len(items)}] {info.area}/{info.code} {info.name}  跳过：{e}",
                  file=sys.stderr)

    rows_by_metric = {label: build_rows(counts.get(label, {})) for label, _ in METRICS}
    if not any(rows_by_metric.values()):
        print("❌ 没有任何有效数据，未输出报告。", file=sys.stderr)
        return 1

    all_dates = [r["日期"] for rows in rows_by_metric.values() for r in rows]
    meta = {
        "total": len(items), "loaded": len(items) - len(failures),
        "failures": failures, "start": min(all_dates) if all_dates else "",
        "end": max(all_dates) if all_dates else "",
        "params": {"window": percentile.WINDOW,
                   "bins": [0, 20, 35, 65, 80, 100],
                   "equal_weight": True},
    }
    for label, _ in METRICS:
        write_csv(out_dir / f"distribution_{label}.csv", rows_by_metric[label])
    write_report(out_dir, rows_by_metric, meta, focus)
    (out_dir / "failures.json").write_text(
        __import__("json").dumps(failures, ensure_ascii=False, indent=1), encoding="utf-8")
    elapsed = time.time() - t0
    print(f"\n完成：{len(items)} 只，成功 {meta['loaded']}，失败 {len(failures)}；"
          f"用时 {elapsed:.0f}s")
    print(f"报告：{out_dir / 'report.html'}（另见 report.md / distribution_PE/PB/PS.csv）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
