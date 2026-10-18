#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑥ 编排层：指数名/代码 → 全报告（方案 §五 L519）

    python3 run.py 沪深300
    python3 run.py 000300 --from 2016-01-01
    python3 run.py 沪深300 --synthetic          # 无 token 时验证链路
    python3 run.py 沪深300 --offline            # 只用已落盘缓存

流程（对应 §七 P0–P6）：

    指数名 → 代码            resolve_code()
    取日频                   data_source.fetch_fundamental
    取财务                   data_source.fetch_fs
    取元数据/跟踪基金         data_source.fetch_index_meta / fetch_tracking_funds
    算分位（PE/PB/PS 各一遍） stats.percentile.expanding_percentiles
    建日历                   stats.calendar.TradingCalendar
    3-(1) 五档×12期           stats.stats_hold.collect_trades + summarize_matrix
    3-(3) 区间±1pct          同上，加 mask
    3-(2)(4) 归因             stats.attribution.summarize_attribution
    3-(5) 相关性              stats.correlation.correlate
    3-(6) 财务分位/环比        stats.fundamentals.build + summarize
    出 HTML + CSV            report.write / write_csv_attachments

容错（§六）：**任一段失败只降级该段**，其余照常输出，不整份失败。
所以这里每个 try/except 都不是"防御性编程"，而是方案要求的行为。
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import config
import contracts
import data_source
import precompute
import report as report_mod
from stats import attribution as attr_mod
from stats import correlation as corr_mod
from stats import fundamentals as fund_mod
from stats import percentile as pct_mod
from stats import stats_hold
from stats.calendar import TradingCalendar

# ---------------------------------------------------------------- 指数名 → 代码

#: 常见别名（用户说「沪深300」而不是「000300」）
#: 注意：**这里只做名字映射，不猜数据**。查不到就让用户给代码，不模糊匹配。
ALIASES: dict[str, tuple[str, str]] = {
    "沪深300": ("cn", "000300"), "沪深三百": ("cn", "000300"), "hs300": ("cn", "000300"),
    "中证500": ("cn", "000905"), "中证五百": ("cn", "000905"),
    "上证50": ("cn", "000016"), "上证五十": ("cn", "000016"),
    "中证1000": ("cn", "000852"), "中证一千": ("cn", "000852"),
    "创业板指": ("cn", "399006"), "创业板": ("cn", "399006"),
    "科创50": ("cn", "000688"),
    "中证2000": ("cn", "932000"),
    "恒生指数": ("hk", "HSI"), "恒指": ("hk", "HSI"), "hsi": ("hk", "HSI"),
    "恒生国企": ("hk", "HSCEI"), "国企指数": ("hk", "HSCEI"),
    "恒生科技": ("hk", "HSTECH"),
    "标普500": ("us", ".INX"), "s&p500": ("us", ".INX"), "sp500": ("us", ".INX"),
}


def resolve_code(name_or_code: str) -> tuple[str, str]:
    """把用户输入解析成 (area, code)。解析不出就报错并给出候选，**不猜**。"""
    key = (name_or_code or "").strip()
    if not key:
        raise ValueError("请给出指数名称或代码")

    if key.lower() in ALIASES:
        return ALIASES[key.lower()]

    # 直接是代码形态
    try:
        route = config.route_of_code(key)
        return route.area, key
    except ValueError:
        pass

    # 兜底：在别名表里找包含关系（只在唯一匹配时采用）
    hits = [v for k, v in ALIASES.items() if key.lower() in k or k in key.lower()]
    if len({h for h in hits}) == 1:
        return hits[0]
    raise ValueError(
        f"无法识别「{key}」。请直接给指数代码（如 000300 / HSI / .INX）。"
        f"已内置别名：{'、'.join(sorted(ALIASES)[:12])} …")


# ---------------------------------------------------------------- 合成数据

def synthetic_daily(code: str, *, days: int = 5200, seed: int = 20250101
                    ) -> list[contracts.DailyPoint]:
    """生成**合成**日频数据，仅供无 token 时验证计算链路。

    设计要点（为了让链路真的被走到，而不是走过场）：
      · 点位与 PE 共享一个「估值牛熊」因子 → 变化率相关性高、水平值低（模拟 §3.9 实测形态）
      · 估值分位会在五档之间真实穿行，不是均匀分布
      · r_cp = cp × 累计分红因子，使分红贡献为正（模拟 §3.5.4）

    ⚠️ 报告里会强制打上「合成数据」横幅，不允许被当成真实结果。
    """
    import math
    import random

    rnd = random.Random(seed)
    start = dt.date(2005, 1, 4)
    dates: list[dt.date] = []
    d = start
    while len(dates) < days:
        if d.weekday() < 5:
            dates.append(d)
        d += dt.timedelta(days=1)

    rows: list[contracts.DailyPoint] = []
    cp = 1000.0
    pe = 18.0
    div = 0.0
    # 慢周期估值因子（约 4 年一轮），驱动 PE 均值回复
    phase = 0.0
    # PB / PS 各自带独立噪声因子，避免与 PE 同源导致三套指标结果完全相同
    pb_extra = 0.0
    ps_extra = 0.0
    for i, day in enumerate(dates):
        phase += 2 * math.pi / 1000.0
        val_shock = 0.010 * math.sin(phase) + rnd.gauss(0, 0.004)
        # PE 缓慢均值回复
        pe *= math.exp(0.02 * (16.0 / pe - 1.0) * 0.05 + val_shock)
        pb_extra += rnd.gauss(0, 0.008)
        pb_extra *= 0.995                      # 弱均值回复，避免无限漂移
        ps_extra += rnd.gauss(0, 0.010)
        ps_extra *= 0.995
        # 点位：跟随 PE 变动 + 温和的盈利增长
        cp *= math.exp(val_shock * 0.85 + 0.00018 + rnd.gauss(0, 0.002))
        div += 0.022 / 252.0          # 年化 2.2% 股息，连续计入
        rows.append(contracts.DailyPoint(
            date=day, cp=cp, r_cp=cp * (1 + div),
            pe=pe,
            pb=pe / 8.0 * math.exp(pb_extra),
            ps=pe / 9.5 * math.exp(ps_extra),
            dyr=2.2,
        ))
    return rows


def synthetic_fin(daily: Sequence[contracts.DailyPoint], seed: int = 7
                  ) -> list[contracts.FinPoint]:
    """由合成点位反推季度财务，保证三套归因能闭合、账本项与隐含项同量级。"""
    if not daily:
        return []
    out: list[contracts.FinPoint] = []
    # 每季末取一个点作为报告期
    seen: set[tuple[int, int]] = set()
    for p in daily:
        q = (p.date.year, (p.date.month - 1) // 3 + 1)
        if q in seen:
            continue
        seen.add(q)
        m = q[1] * 3
        period = dt.date(q[0], m, [31, 30, 30, 31][q[1] - 1])
        # reportDate 滞后 45~120 天（模拟真实披露节奏，年报更晚）
        lag = 120 if q[1] == 4 else 60
        visible = period + dt.timedelta(days=lag)
        if visible > daily[-1].date + dt.timedelta(days=200):
            continue
        pe = p.pe or 15.0
        pb = p.pb or 1.5
        ps = p.ps or 1.5
        out.append(contracts.FinPoint(
            period=period, visible_from=visible,
            np_ttm=p.cp / pe, equity=p.cp / pb, revenue_ttm=p.cp / ps,
        ))
    return out


# ---------------------------------------------------------------- 主流程

@dataclass
class RunOutcome:
    ok: bool = False
    html: Path | None = None
    csvs: list[Path] = field(default_factory=list)
    reason: str = ""
    degraded: list[tuple[str, str]] = field(default_factory=list)


def _guard(degraded: list[tuple[str, str]], name: str):
    """上下文管理器：任何异常都只降级当前段（§六 失败降级）。"""
    class _Ctx:
        def __enter__(self_inner):
            return self_inner

        def __exit__(self_inner, et, ev, tb):
            if et is not None:
                msg = f"{et.__name__}: {ev}"
                degraded.append((name, msg))
                print(f"  ⚠️ {name} 降级：{msg}", file=sys.stderr)
                if et is KeyboardInterrupt:
                    raise
                return True
            return False

    return _Ctx()


def _latest_percentile(pcts: Sequence[float | None]) -> float | None:
    for v in reversed(pcts):
        if v is not None:
            return v
    return None


def run(
    query: str,
    *,
    start: dt.date | None = None,
    end: dt.date | None = None,
    synthetic: bool = False,
    offline: bool = False,
    out_dir: Path | None = None,
    max_quarters: int = 12,
    bootstrap_rounds: int = config.RunConfig.bootstrap_rounds,
    token: str | None = None,
) -> RunOutcome:
    area, code = resolve_code(query)
    route = config.route_of(area)
    out = RunOutcome()
    degraded: list[tuple[str, str]] = out.degraded

    print(f"① 解析：{query} → {area}/{code}（{'合成数据' if synthetic else '真实取数'}）")

    # ---------------- 取数
    daily: list[contracts.DailyPoint] = []
    fin: list[contracts.FinPoint] = []
    fin_stats: dict[str, Any] = {}
    meta: dict[str, Any] = {}
    funds: list[dict[str, Any]] = []
    funds_note = ""
    data_through: dt.date | None = None
    token_status = config.token_status()

    if synthetic:
        daily = synthetic_daily(code)
        fin = synthetic_fin(daily)
        data_through = daily[-1].date if daily else None
        funds_note = "合成模式：不取跟踪基金"
    elif offline:
        rows = precompute.load(area, code, "fundamental")
        frows = precompute.load(area, code, "fs")
        if not rows:
            return RunOutcome(reason=f"--offline 但缓存里没有 {area}/{code} 的日频数据")
        with _guard(degraded, "日频规整"):
            daily = contracts.normalize_daily(rows, code=code)
        if frows:
            with _guard(degraded, "财务规整"):
                fin, fin_stats = contracts.normalize_fin(
                    frows, code=code, allow_us_fallback=not route.has_parent_equity)
        data_through = daily[-1].date if daily else None
        funds_note = "离线模式：不取跟踪基金"
    else:
        ds = data_source.DataSource(token=token, use_cache=True, allow_degraded=True)
        print("② 取日频…")
        s = start or dt.date(2005, 1, 1)
        e = end or dt.date.today()
        r1 = ds.fetch_fundamental(code, s, e)
        if not r1.ok:
            return RunOutcome(reason=f"日频取数失败：{r1.reason}")
        daily = r1.daily
        data_through = r1.data_through
        if r1.degraded:
            degraded.append(("日频数据", r1.reason))
            print(f"  ⚠️ 日频降级：{r1.reason}", file=sys.stderr)

        print("③ 取财务…")
        # 财务可回溯范围远小于行情，单独用较短的起点试，失败不影响主流程
        r2 = ds.fetch_fs(code, dt.date(2000, 1, 1), e)
        if r2.ok:
            fin, fin_stats = r2.fin, r2.fin_stats
            if r2.degraded:
                degraded.append(("财务数据", r2.reason))
        else:
            degraded.append(("财务数据", r2.reason))

        print("④ 取元数据/跟踪基金…")
        r3 = ds.fetch_index_meta(code)
        if r3.ok and r3.data:
            meta = r3.data[0] if isinstance(r3.data[0], dict) else {}
        else:
            degraded.append(("指数元数据", r3.reason))

        r4 = ds.fetch_tracking_funds(code)
        if r4.ok:
            funds = _map_funds(r4.data)
        else:
            funds_note = r4.reason

        token_status = config.token_status()

    if not daily:
        return RunOutcome(reason="无日频数据，无法生成报告")

    print(f"⑤ 日频 {len(daily)} 个交易日（{daily[0].date} ~ {daily[-1].date}）"
          f"，财务 {len(fin)} 季")

    # ---------------- 分位
    cal = TradingCalendar(p.date for p in daily)
    pcts: dict[str, list[float | None]] = {}
    for m, key in (("PE", "pe"), ("PB", "pb"), ("PS", "ps")):
        vals = [getattr(p, key) for p in daily]
        with _guard(degraded, f"{m} 分位"):
            if all(v is None for v in vals):
                pcts[m] = [None] * len(daily)
            else:
                # 缺失点用 None 占位：percentile 会报错，所以先做前向填充再记 None
                filled = _forward_fill(vals)
                if filled is None:
                    pcts[m] = [None] * len(daily)
                else:
                    pcts[m] = pct_mod.expanding_percentiles(filled)
    if not pcts:
        pcts = {"PE": [None] * len(daily)}

    latest_pct = {m: _latest_percentile(v) for m, v in pcts.items()}
    latest_zone = {m: (pct_mod.zone_of(v) if v is not None else "")
                   for m, v in latest_pct.items() if v is not None}

    # ---------------- §六 段5 主矩阵
    matrix: dict[tuple[str, int, str], stats_hold.IndicatorBlock] = {}
    print("⑥ 五档 × 12 期 主表…")
    for m in ("PE", "PB", "PS"):
        seq = pcts.get(m)
        if not seq or all(v is None for v in seq):
            continue
        with _guard(degraded, f"{m} 主矩阵"):
            tbz = stats_hold.collect_trades(
                daily, seq, cal, zone_index_fn=pct_mod.zone_index,
                max_quarters=max_quarters)
            sm = stats_hold.summarize_matrix(
                tbz, cal, max_quarters=max_quarters, bootstrap_rounds=bootstrap_rounds)
            for (zone, n), blk in sm.items():
                matrix[(zone, n, m)] = blk

    # ---------------- §六 段4 买入区间
    print("⑦ 最新分位买入区间…")
    buy_window: dict[str, tuple[float, float]] = {}
    buy_hits: dict[str, int] = {}
    window_blocks: dict[tuple[str, int], stats_hold.IndicatorBlock] = {}
    for m in ("PE", "PB", "PS"):
        p = latest_pct.get(m)
        seq = pcts.get(m)
        if p is None or not seq:
            continue
        with _guard(degraded, f"{m} 买入区间"):
            lo, hi = pct_mod.buy_window(p)
            buy_window[m] = (lo, hi)
            hits = sum(1 for v in seq if v is not None and pct_mod.in_buy_window(v, p))
            buy_hits[m] = hits
            tbz = stats_hold.collect_trades(
                daily, seq, cal, zone_index_fn=pct_mod.zone_index,
                max_quarters=max_quarters,
                mask=lambda _d, v, _p=p: pct_mod.in_buy_window(v, _p))
            flat = [t for z in tbz.values() for t in z]
            for n in range(1, max_quarters + 1):
                sub = [t for t in flat if t.quarters == n]
                hd = stats_hold._implicit_holding_days(sub) if sub else None
                window_blocks[(m, n)] = stats_hold.summarize(
                    sub, holding_days=hd, bootstrap_rounds=bootstrap_rounds)

    # ---------------- §六 段6 归因
    print("⑧ 归因（PE/PB/PS 三套）…")
    attribution: dict[tuple[str, int], attr_mod.AttributionSet] = {}
    attr_alerts: list[str] = []
    with _guard(degraded, "归因"):
        by_date = {p.date: p for p in daily}
        # 用 PE 分位的分档做主分组（三套共用同一批交易日）
        seq = pcts.get("PE") or [None] * len(daily)
        tbz = stats_hold.collect_trades(daily, seq, cal,
                                        zone_index_fn=pct_mod.zone_index,
                                        max_quarters=max_quarters)
        # collect_trades 已把 zone 写进 Trade.zone，这里只需摊平
        flat = [t for trades in tbz.values() for t in trades]
        attribution = attr_mod.summarize_attribution(flat, by_date,
                                                     max_quarters=max_quarters)
        for s in attribution.values():
            attr_alerts.extend(attr_mod.self_check([r for r in (s.pe, s.pb, s.ps)
                                                    if r is not None]))

    # ---------------- §六 段7 相关性 + 财务
    print("⑨ 相关性（四频率）+ 财务分位与环比…")
    corr_cells: list[corr_mod.CorrCell] = []
    with _guard(degraded, "相关性"):
        dates, series = corr_mod.build_series(daily)
        corr_cells = corr_mod.correlate(dates, series)

    fin_summary: list[fund_mod.FinSummary] = []
    fin_qoq: dict[str, dict[str, Any]] = {}
    fin_warn = ""
    with _guard(degraded, "财务分位与环比"):
        pts = fund_mod.build(fin) if fin else []
        fin_summary = fund_mod.summarize(pts) if pts else []
        for fld, _ in fund_mod.FIN_FIELDS:
            fin_qoq[fld] = fund_mod.qoq_distribution(pts, fld)
        if not pts:
            fin_warn = "无可用财务记录（可能超出接口免费额度可回溯范围）"

    # ---------------- 报告
    print("⑩ 生成报告…")
    rd = report_mod.ReportData(
        code=code, name=str(meta.get("shortName") or meta.get("name") or query),
        full_name=str(meta.get("name") or query), area=area,
        latest_date=daily[-1].date,
        latest_pct=latest_pct, latest_zone=latest_zone,
        data_through=data_through, token_status=token_status,
        degraded_note=("；".join(f"{k}：{v}" for k, v in degraded)
                       if degraded else ""),
        missing_sections=list(degraded),
        synthetic=synthetic, backend=precompute.backend(),
        meta=meta,
        manual_base={},   # §3.14.1：基准日/基点人工补录，程序不猜
        funds=funds, funds_note=funds_note,
        buy_window=buy_window, buy_window_hits=buy_hits,
        window_blocks=window_blocks, matrix=matrix,
        attribution=attribution, attr_alerts=attr_alerts,
        corr_cells=corr_cells, fin_summary=fin_summary, fin_qoq=fin_qoq,
        fin_warn=fin_warn,
        version=_read_version(),
        notes=_build_notes(daily, fin, fin_stats, degraded, synthetic),
    )

    outdir = out_dir or config.REPORTS_DIR
    target = outdir / f"{code.replace('.', '_')}_{'synthetic_' if synthetic else ''}{daily[-1].date:%Y%m%d}.html"
    with _guard(degraded, "HTML 输出"):
        out.html = report_mod.write(target, rd)
    with _guard(degraded, "CSV 附件"):
        out.csvs = report_mod.write_csv_attachments(outdir, rd)

    out.ok = out.html is not None
    if not out.ok:
        out.reason = "报告生成失败"
    return out


def _forward_fill(vals: Sequence[float | None]) -> list[float] | None:
    """缺失点用上一个有效值填充（保证分位序列长度与日期对齐）。

    为什么要填而不是丢：丢点会让「第 100 个交易日」错位，分位窗口跟着错。
    填的理由：停牌/字段缺失当天，市场看到的就是上一个已知值。
    若开头就缺，向后找第一个有效值；全缺返回 None。
    """
    xs = list(vals)
    first = next((v for v in xs if v is not None), None)
    if first is None:
        return None
    last = first
    out: list[float] = []
    for v in xs:
        if v is not None:
            last = v
        out.append(float(last))
    return out


def _map_funds(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """把 tracking-fund 原始行映射成报告列。

    §3.14.2：字段名「待 P1 实测」，**未确认前不硬编码猜测**。
    这里只做「多候选名试探 + 取不到就留空」，绝不编数。
    """
    def pick(row: dict[str, Any], *names: str) -> Any:
        for n in names:
            if n in row and row[n] not in (None, ""):
                return row[n]
        return None

    out: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        out.append({
            "code": pick(r, "stockCode", "code", "fundCode"),
            "name": pick(r, "name", "fundName", "shortName"),
            "type": pick(r, "type", "fundType", "category"),
            "size": pick(r, "size", "aum", "scale", "netAsset"),
            "fee": pick(r, "fee", "manageFee", "totalFee"),
            "tracking_error": pick(r, "trackingError", "te"),
            "date": str(pick(r, "date", "latestDate") or "")[:10] or None,
        })
    # §3.14.2：按规模降序，同规模按代码升序
    out.sort(key=lambda x: (-(x["size"] or 0), str(x.get("code") or "")))
    return out


def _read_version() -> str:
    try:
        return (config.BASE_DIR / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _build_notes(daily, fin, fin_stats, degraded, synthetic) -> list[str]:
    notes: list[str] = []
    if synthetic:
        notes.append("本报告使用合成数据（非真实行情），全部数字仅用于验证计算链路，不可用于任何实际判断。")
    notes.append(f"日频样本：{daily[0].date} ~ {daily[-1].date}，共 {len(daily)} 个交易日。")
    if fin:
        s = contracts.fin_stats_summary(fin)
        notes.append(
            f"财务样本：{s['quarters']} 个报告期（{s['first_period']} ~ {s['last_period']}），"
            f"披露日 {s['first_visible']} ~ {s['last_visible']}；"
            f"读数 {s['count']} 条。")
        if fin_stats:
            notes.append(
                "财务记录规整计数：" + "、".join(f"{k}={v}" for k, v in fin_stats.items())
                + "（`no_report_date` 表示因缺披露日被丢弃——这是防未来函数的必要丢弃）。")
    if degraded:
        notes.append("以下环节降级/失败，相关段落已显示「数据不足 + 原因」："
                     + "；".join(f"{k}（{v}）" for k, v in degraded))
    return notes


# ---------------------------------------------------------------- CLI

def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="run.py", description="指数投资分析 · 生成单文件 HTML 报告")
    ap.add_argument("index", help="指数名称或代码，如 沪深300 / 000300 / HSI")
    ap.add_argument("--from", dest="start", help="起始日 YYYY-MM-DD")
    ap.add_argument("--to", dest="end", help="结束日 YYYY-MM-DD")
    ap.add_argument("--synthetic", action="store_true",
                    help="用合成数据（无 token 时验证链路；报告会强制标注）")
    ap.add_argument("--offline", action="store_true", help="只用已落盘缓存")
    ap.add_argument("--out", help="输出目录（默认 reports/）")
    ap.add_argument("--bootstrap", type=int, default=config.RunConfig.bootstrap_rounds,
                    help="block bootstrap 重抽次数（默认 1000）")
    args = ap.parse_args(argv)

    def d(s: str | None) -> dt.date | None:
        return dt.date.fromisoformat(s) if s else None

    try:
        res = run(args.index, start=d(args.start), end=d(args.end),
                  synthetic=args.synthetic, offline=args.offline,
                  out_dir=Path(args.out) if args.out else None,
                  bootstrap_rounds=args.bootstrap)
    except ValueError as e:
        print(f"❌ {e}", file=sys.stderr)
        return 2
    except Exception as e:                     # noqa: BLE001
        traceback.print_exc()
        print(f"❌ {type(e).__name__}: {e}", file=sys.stderr)
        return 1

    if res.ok:
        print(f"\n✅ 报告：{res.html}")
        for c in res.csvs:
            print(f"   附件：{c}")
        if res.degraded:
            print(f"   ⚠️ {len(res.degraded)} 个环节降级（报告内已标注）")
        return 0
    print(f"\n❌ 失败：{res.reason}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
