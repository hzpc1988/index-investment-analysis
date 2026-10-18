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
import math
import random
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

    ⚠️⚠️ 这个生成器改过一次，原因记在这里（金融工程复核 P1-2 追到源头）：
    原实现对 PE 用 `pe *= exp(0.02*(16/pe − 1)*0.05 + shock)` 做均值回复。
    看起来是 OU 过程，实际上 `16/pe` 在 PE 低位会**爆掉**：
    PE=5 时该项 = +0.045/日，相当于年化 +1600% 的推力。
    结果 PE 被推到 **353.7**（真实沪深300 峰值约 50），
    点位 995 → 33641，20 年涨 **33.8 倍**（真实沪深300 约 4.6 倍）。
    于是持有 5 季的收益里出现大量 +500% 的样本，
    而统计层按方案要求照实报出「均值 +307% / 中位 −46%」——
    **数字没错，是数据不像市场**。合成数据必须落在真实量级里，
    否则拿它验证链路毫无意义，反而掩盖真问题。

    现在的做法：全部在**对数域**做 OU 均值回复（`ln(pe)` 回复到 `ln(PE_中枢)`），
    天然有界、不会爆；并给出**硬边界**兜底（PE 落在 [4, 60]），
    超出即说明过程参数坏了，直接断言失败而不是默默产出畸形数据。
    """
    # ⚠️ seed 必须掺进 code。v28 前 seed 只用传入值（默认都一样），
    # 于是「沪深300 / 恒生 / 标普500」三个市场跑出来的合成数据**完全相同**——
    # 实测三份报告的 HTML 大小分别是 130210 / 130216 / 130208 字节，
    # 末值 cp 精确相等。这很危险：它让人以为港股链路跑通了，
    # 实际只是同一份数据换了名字，港股特有的分支（无 r_cp、fs 类型不同）
    # 一个都没被真正区别于 A 股的路径覆盖到。
    # 用 hashlib 而不是内置 hash()：后者受 PYTHONHASHSEED 随机化影响，
    # 同一个 code 在不同进程里会得到不同种子 —— 实测两次运行末值
    # 1188.26 与 1456.94，报告不可复现，也就无法做回归对比。
    import hashlib
    code_key = int.from_bytes(
        hashlib.sha256(code.encode("utf-8")).digest()[:4], "big")
    seed = (seed * 1_000_003 + code_key % 999_983) & 0x7FFFFFFF
    rnd = random.Random(seed)
    start = dt.date(2005, 1, 4)
    dates: list[dt.date] = []
    d = start
    while len(dates) < days:
        if d.weekday() < 5:
            dates.append(d)
        d += dt.timedelta(days=1)

    # ---- 参数（对齐真实沪深300 的量级，不是随手编的）----
    PE_MID = 14.0              # PE 长期中枢
    PE_LO, PE_HI = 4.0, 60.0   # 硬边界；真实沪深300 约 8~50，留些余量
    OU_K = 0.0022              # ln(PE) 的日回复速度 → 半衰期约 315 交易日
    OU_SD = 0.014              # 日波动（估值的日波动本来就该大于点位的盈利部分）
    # 叠加一个约 5 年一轮的慢周期，让分位真的穿行五档。
    # 只靠纯 OU 的话，序列会在中枢附近堆着，被分位切成「尖峰」，高端格子几乎空。
    CYCLE_DAYS = 1250.0
    CYCLE_AMP = 0.22           # 对数域幅度 ≈ ±25%，够把 PE 从 10 推到 18
    EARN_GROWTH = 0.075        # 成分股利润年化增长（真实沪深300 十年约 8%）
    PE_SHOCK_BETA = 0.75       # 点位对估值冲击的暴露（<1，留一部分给盈利）

    rows: list[contracts.DailyPoint] = []
    cp = 1000.0
    pe = 15.0
    ln_pe_mid = math.log(PE_MID)
    div_cum = 1.0              # 累计分红因子（乘性，与 cp 同量纲）
    ln_pe = math.log(pe)

    # PB / PS 各自带独立因子（对数域 OU），避免与 PE 同源导致三套结果完全相同
    ln_pb_f, ln_ps_f = 0.0, 0.0

    for i_day, day in enumerate(dates):
        # --- 估值（PE）在对数域做 OU：天然有界，不会像 16/pe 那样爆掉
        cycle = CYCLE_AMP * math.sin(2 * math.pi * i_day / CYCLE_DAYS)
        ln_pe += OU_K * (ln_pe_mid + cycle - ln_pe) + rnd.gauss(0.0, OU_SD)
        pe_new = math.exp(ln_pe)
        if not (PE_LO <= pe_new <= PE_HI):
            # 过程参数坏了的信号：不静默夹紧（夹紧会伪造平稳），直接报错
            raise AssertionError(
                f"合成数据 PE={pe_new:.1f} 越出 [{PE_LO}, {PE_HI}]，"
                f"说明 OU 参数不合理（K={OU_K}, SD={OU_SD}）")
        pe_ret = math.log(pe_new / pe)       # 当日估值变动（对数）
        pe = pe_new

        # PB / PS 的独立扰动（对数域 OU，回复速度更快、幅度更小）
        ln_pb_f += 0.02 * (0.0 - ln_pb_f) + rnd.gauss(0.0, 0.006)
        ln_ps_f += 0.02 * (0.0 - ln_ps_f) + rnd.gauss(0.0, 0.007)

        # --- 点位：估值变动 × 暴露 + 盈利增长 + 特质噪声
        #     这样 Δln(cp) ≈ β·Δln(PE) + 盈利增长，与 §3.5 归因结构一致
        cp_ret = (PE_SHOCK_BETA * pe_ret
                  + EARN_GROWTH / 242.95
                  + rnd.gauss(0.0, 0.006))
        cp *= math.exp(cp_ret)
        div_cum *= math.exp(0.022 / 242.95)   # 年化 2.2% 股息连续计入

        # 港股 / 美股按方案没有 r_cp（全收益），合成数据也要如实置 None，
        # 否则「无 r_cp 时只列价格、标注未含股息」这条分支永远走不到。
        from config import route_of_code as _route
        has_tr = _route(code).has_total_return
        rows.append(contracts.DailyPoint(
            date=day, cp=cp, r_cp=(cp * div_cum) if has_tr else None,
            pe=pe,
            pb=(pe / 8.0) * math.exp(ln_pb_f),
            ps=(pe / 9.5) * math.exp(ln_ps_f),
            dyr=2.2 if has_tr else 0.0,
        ))
    return rows


def synthetic_fin(daily: Sequence[contracts.DailyPoint], seed: int = 7
                  ) -> list[contracts.FinPoint]:
    """由合成点位反推季度财务，保证三套归因能闭合、账本项与隐含项同量级。

    ⚠️ 这里踩过一个坑，记下来：最初每个季度的财务都取「**该季末那个点**」反推，
    即 `np_ttm = cp_at_quarter_end / pe_at_quarter_end`。这样账本口径会带进
    抽样噪声——两个季末的 `pe_extra` 独立随机游走因子差 100pct 量级，
    而持有期窗口的端点用的是**别的日期**的 cp，账本与隐含自然差 160pct。

    这不是 bug，是这条「隐含 vs 账本」检查**真的抓到了合成数据的缺陷**：
    真实财务是「成分股整体利润」，不随某一天的估值波动；合成数据也应当如此。
    现改为：财务序列是一条**独立的平滑增长曲线**（年化 ~8%），
    与点位噪声脱耦。这样账本 Δln 只反映基本面增长，隐含 Δln 的差额
    就干净地等于除数/估值噪声，量级合理。

    `daily` 只用来确定季度边界与最后可见日。
    """
    if not daily:
        return []
    rng = random.Random(seed)   # 保留：未来要给各行业基本面加速度差时用
    out: list[contracts.FinPoint] = []
    base = daily[0]
    np0 = (base.cp / base.pe) if (base.pe and base.cp) else 100.0
    eq0 = (base.cp / base.pb) if (base.pb and base.cp) else 500.0
    rev0 = (base.cp / base.ps) if (base.ps and base.cp) else 800.0

    seen: set[tuple[int, int]] = set()
    for p in daily:
        q = (p.date.year, (p.date.month - 1) // 3 + 1)
        if q in seen:
            continue
        seen.add(q)
        m = q[1] * 3
        period = dt.date(q[0], m, [31, 30, 30, 31][q[1] - 1])
        lag = 120 if q[1] == 4 else 60          # 年报披露更晚
        visible = period + dt.timedelta(days=lag)
        if visible > daily[-1].date + dt.timedelta(days=200):
            continue

        t = (period - base.date).days / 365.25
        # 独立的平滑基本面增长：年化 8%，叠一点点季节扰动（不是随机游走）
        g_np = math.exp(0.078 * t) * (1.0 + 0.02 * math.sin(t * 6.0))
        g_eq = math.exp(0.075 * t)
        g_rev = math.exp(0.065 * t) * (1.0 + 0.015 * math.cos(t * 5.0))

        out.append(contracts.FinPoint(
            period=period, visible_from=visible,
            np_ttm=np0 * g_np, equity=eq0 * g_eq, revenue_ttm=rev0 * g_rev,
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
    funds_missing: list[str] = []
    funds_fields: list[str] = []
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
            # E38：如实告诉报告「哪些方案要求的字段接口根本没给」
            funds_missing = list(r4.missing_fields)
            funds_fields = list(r4.fields_present)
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
    # 各档样本的时间分布：真实数据跑出来才发现高区 99.6% 集中在 2006-2007，
    # 不披露会让读者把"那个特殊年代的收益"当成"这类估值的普遍规律"。
    zone_spans: dict[str, dict[str, stats_hold.ZoneTimeSpan]] = {}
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
            zone_spans[m] = stats_hold.zone_time_spans(
                daily, seq, zone_index_fn=pct_mod.zone_index)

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
                hd = stats_hold.implicit_holding_steps(sub, cal) if sub else None
                window_blocks[(m, n)] = stats_hold.summarize(
                    sub, holding_days=hd, bootstrap_rounds=bootstrap_rounds)

    # ---------------- §六 段6 归因
    print("⑧ 归因（PE/PB/PS 三套）…")
    attribution: dict[tuple[str, int], attr_mod.AttributionSet] = {}
    attr_alerts: list[str] = []
    attr_cross: list[attr_mod.FundamentalCrossCheck] = []
    attr_cross_span = ""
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
        # ① 闭合检查：只能抓浮点/None 顶替（残差数学上恒为 0）
        for s in attribution.values():
            attr_alerts.extend(attr_mod.closure_check(
                [r for r in (s.pe, s.pb, s.ps) if r is not None]))
        # ② 一致性检查：隐含基本面 vs 账本基本面。**这条才有诊断力。**
        #    取样本量最大的格子做代表，避免 60 个格子刷屏。
        if fin:
            # ⚠️ 金融工程复核 P1-6：原先只挑「窗口最晚且期数最大」的**一个**格子，
            # 那是全表最极端的 12 季格（跨 18 年），拿它代表全部 60 格没有说服力——
            # 12 季窗口足以抹平所有短窗口特征，与读者关心的「3 季内归因」不是一回事。
            # 现改为**按 N 分桶各取一个代表**（同 N 内取窗口最晚的那格），
            # 报告里就是 12 行，每 N 一行，覆盖率真正提上来了。
            cand = [x for x in attribution.values() if x.start and x.end]
            spans: list[str] = []
            for n in range(1, max_quarters + 1):
                bucket = [x for x in cand if x.quarters == n]
                if not bucket:
                    continue
                # ⚠️ 这里的取样方式改过三次，前两次的教训都值得留着：
            #
            #  ① 原实现取「窗口最晚且期数最大」的**一格** → 只覆盖最极端的一格，
            #     12 季跨 18 年，代表不了全表（P1-6）。
            #  ② 改成「按 N 分桶、桶内取中位时点」→ 账本两端变成
            #     全是 [2005-03-31, 2024-xx]，因为**中位时点仍落在数据早期**
            #     （合成数据里 PE 一路向上，低分位格天然集中在前期）。
            #  ③ 再改成「该 N 全部格子窗口端点各取中位数」造「典型窗口」。
            #     **这条路是错的**，架构复核点破了：中位数端点拼出来的窗口
            #     不指向任何一笔真实交易，用它去校验「隐含 vs 账本」等于
            #     在检验一个不存在的东西；而且中位起点配中位终点，
            #     两端可能来自不同年代，Δln 本身没有意义。
            #
            # 现在的做法：**按 N 分桶，每桶取「持有期最贴近该 N 中位持有日数」
            # 的那笔真实交易**做代表。代表性用「接近中位」来保证，
            # 合法性用「是一笔真交易」来保证。这样每一行都能追到具体买入日/卖出日。
            for n in range(1, max_quarters + 1):
                bucket = [x for x in cand if x.quarters == n]
                if not bucket:
                    continue
                med_days = sorted((x.end - x.start).days for x in bucket)
                target = med_days[len(med_days) // 2]
                rep = min(bucket, key=lambda x: abs((x.end - x.start).days - target))
                if rep.start is None or rep.end is None or rep.end <= rep.start:
                    continue
                p0 = next((q for q in daily if q.date >= rep.start), None)
                p1 = next((q for q in reversed(daily) if q.date <= rep.end), None)
                if p0 is None or p1 is None:
                    continue
                # E37：窗口起点必须夹到**财务最早可见日**之后。真实数据里
                # 沪深300 低位格起点 2005-09-15 会被 `visible_as_of` 取到
                # 2005-06-30 那一期，而该期 np.ttm / toi.ttm 恰好为空。
                fin_start = attr_mod.earliest_visible(fin)
                if fin_start is not None and p0.date < fin_start:
                    p0 = next((q for q in daily if q.date >= fin_start), None)
                    if p0 is None:
                        continue
                real_attr = attr_mod.attribute_one(
                    cp0=p0.cp, cp1=p1.cp, pe0=p0.pe, pe1=p1.pe,
                    pb0=p0.pb, pb1=p1.pb, ps0=p0.ps, ps1=p1.ps,
                    zone=rep.zone, quarters=n, start=p0.date, end=p1.date)
                cc = attr_mod.cross_check_with_fundamentals(
                    real_attr, fin, d0=p0.date, d1=p1.date)
                attr_cross.extend(cc)
                spans.append(f"{n}季 {rep.zone} {p0.date}→{p1.date}"
                             f"（{len(bucket)} 格中位持有 {target} 天）")
                attr_alerts.extend(attr_mod.consistency_check(cc))
            if spans:
                attr_cross_span = (f"每 N 桶取「持有天数最贴近该桶中位」的**一笔真实交易**"
                                   f"作代表（不造聚合窗口），共 {len(spans)} 笔 × 3 套 = "
                                   f"{len(attr_cross)} 行：" + "；".join(spans))
        else:
            attr_alerts.append("无财务记录，账本口径不可算：归因只报隐含值，"
                               "「隐含 vs 账本」交叉核对列为空（须在报告标注）")
        # 36 行 × 每行至多 3 条 = 上百条同模板提示，逐条列出等于没提示。
        # 这里统一去重归并（与 consistency_check 内部同一套规则）。
        attr_alerts = report_mod.dedupe_alerts(attr_alerts)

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
        funds_missing=funds_missing, funds_fields=funds_fields,
        buy_window=buy_window, buy_window_hits=buy_hits,
        window_blocks=window_blocks, matrix=matrix,
        attribution=attribution, attr_alerts=attr_alerts, attr_cross=attr_cross, attr_cross_span=attr_cross_span,
        zone_spans=zone_spans,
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

    别名表来自 `config.TRACKING_FUND_FIELDS`（**唯一一处定义**）。
    §3.14.2 的字段名原本标注「待 P1 实测」，实测结论见 E38：
    接口只返回 stockCode/areaCode/exchange/market/name/shortName 六个，
    规模/费率/跟踪误差根本不存在。这里仍按别名表取值——
    哪天接口补上了，这张表会自动接住，不需要改两处。
    """
    def pick(row: dict[str, Any], key: str) -> Any:
        for n in config.TRACKING_FUND_FIELDS.get(key, (key,)):
            if n in row and row[n] not in (None, ""):
                return row[n]
        return None

    out: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        item = {k: pick(r, k) for k in
                ("code", "name", "type", "size", "fee", "tracking_error", "date")}
        if item["date"] is not None:
            item["date"] = str(item["date"])[:10]
        out.append(item)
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
