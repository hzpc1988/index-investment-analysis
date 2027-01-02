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
    建日历                   stats.tradingcal.TradingCalendar
    3-(1) 五档×12期           stats.stats_hold.collect_trades + summarize_matrix
    3-(3) 区间±2.5pct          同上，加 mask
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
import json
import math
import random
import os
import shutil
import stat
import sys
import tempfile
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import config
import financial_fields
import index_universe
import contracts
import data_source
import etf_data
import fund_enrich
import scheme_enrich
import precompute
import report as report_mod
import report_backtest as bt_view
from stats import attribution as attr_mod
from stats import backtest as bt_mod
from stats import correlation as corr_mod
from stats import fundamentals as fund_mod
from stats import percentile as pct_mod
from stats import stats_hold
from stats.tradingcal import TradingCalendar

_AUTO_SINGLE_TRACE_DIRS: set[str] = set()


def _formal_single_seal_requested(*, synthetic: bool, offline: bool,
                                  out_dir: Path | None) -> bool:
    return (not synthetic and not offline
            and (out_dir is None or os.environ.get("IIA_SINGLE_SEALED", "").strip() == "1"))


def _validate_formal_single_backtest(backtest: bool,
                                     bt_bounds: Sequence[float] | None) -> None:
    """v470/B4：正式单指数封存只接受默认回测参数（P0 oracle 按默认策略重放）。"""
    default_bounds = tuple(float(x) for x in bt_mod.DEFAULT_BOUNDS)
    bounds = tuple(float(x) for x in (bt_bounds if bt_bounds is not None else default_bounds))
    if (not backtest) or bounds != default_bounds:
        raise ValueError(
            "正式单指数封存只接受默认回测参数：必须启用回测且 --bounds=20,35,65,80；"
            "不支持 --no-backtest 或自定义 --bounds（synthetic/offline 或自定义 --out 未设 "
            "IIA_SINGLE_SEALED=1 的未封存测试不受此限）")


def _discard_auto_single_trace(td: Path) -> None:
    """删除本次未封存的自动 trace；失败必须让调用方看见。"""
    _AUTO_SINGLE_TRACE_DIRS.discard(str(td))
    if os.environ.get("IIA_P1A_TRACE_DIR", "").strip() == str(td):
        os.environ.pop("IIA_P1A_TRACE_DIR", None)
    if not td.exists():
        return

    def _onerror(func, path, _exc):
        try:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
        func(path)

    try:
        shutil.rmtree(td, onerror=_onerror)
    except FileNotFoundError:
        return
    except Exception as exc:  # noqa: BLE001
        print(f"⚠️ 未封存自动 trace 清理失败：{td} → {type(exc).__name__}: {exc}",
              file=sys.stderr, flush=True)
        raise


def _ensure_single_data_trace(*, synthetic: bool, offline: bool,
                              out_dir: Path | None) -> Path | None:
    """正式单指数统一交付在取数前自动开启 P1a trace。

    默认输出（out_dir=None）或显式 IIA_SINGLE_SEALED=1 的自定义 --out 走封存；
    这两种正式路径必须有 P1a raw。未显式设置 IIA_P1A_TRACE_DIR 时，在仓库
    .iia_traces/ 下创建本次专用目录并在取数前安装记录器。
    """
    if synthetic or offline:
        return None
    if not (out_dir is None or os.environ.get("IIA_SINGLE_SEALED", "").strip() == "1"):
        return None
    raw = os.environ.get("IIA_P1A_TRACE_DIR", "").strip()
    _new_auto = False
    if not raw or raw in _AUTO_SINGLE_TRACE_DIRS:
        trace_root = Path(config.BASE_DIR) / ".iia_traces"
        trace_root.mkdir(parents=True, exist_ok=True)
        td = Path(tempfile.mkdtemp(
            prefix=f"single-{dt.datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}-",
            dir=str(trace_root)))
        os.environ["IIA_P1A_TRACE_DIR"] = str(td)
        _AUTO_SINGLE_TRACE_DIRS.add(str(td))
        _new_auto = True
    try:
        import p1a_trace
        if p1a_trace.install_from_env() is not True:
            raise RuntimeError("无法安装 P1a HTTP trace 记录器，正式单指数报告拒绝无原始回执签发")
        if _new_auto:
            # index_universe has its own cache; refresh live so the universe
            # metadata receipt exists in the fresh trace for P1a coverage.
            import index_universe as _iu
            _iu.get_universe(force=True)
    except BaseException:
        if _new_auto:
            try:
                _discard_auto_single_trace(td)
            except Exception:
                pass  # _discard 已把失败报到 stderr，这里保留原始异常
        raise
    return td if _new_auto else None


# ---------------------------------------------------------------- 指数名 → 代码

#: 保留 `ALIASES` 这个名字只为兼容旧引用（测试/外部脚本），
#: 真正解析已交给 `index_universe`（全量 557 条清单）。
#: **不要在这里再加别名** —— v32 硬编码 22 条，导致「上证指数」认不出、
#: 「沪深」被错解成沪深300。清单从接口拉，不靠记忆写。
ALIASES: dict[str, tuple[str, str]] = dict(index_universe.CORE_FALLBACK)


def resolve_code(name_or_code: str) -> tuple[str, str]:
    """把用户输入解析成 (area, code)。

    名称 / 简称 / 代码都行，走 `index_universe.Universe.resolve` 的四级降级：
    代码精确 → 名称精确 → 前后缀 → 包含（多命中即报错，绝不猜）。
    """
    it, _how = index_universe.get_universe().resolve(name_or_code)
    return it.area, it.code


def resolve_detail(name_or_code: str) -> tuple[str, str, "index_universe.IndexInfo", str]:
    """同 `resolve_code`，但把命中方式一起返回，供报告写明「靠什么认出来的」。"""
    it, how = index_universe.get_universe().resolve(name_or_code)
    return it.area, it.code, it, how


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
    """由合成点位反推季度财务，保证三套归因能闭合、账本项与反推项同量级。

    ⚠️ 这里踩过一个坑，记下来：最初每个季度的财务都取「**该季末那个点**」反推，
    即 `np_ttm = cp_at_quarter_end / pe_at_quarter_end`。这样账本口径会带进
    抽样噪声——两个季末的 `pe_extra` 独立随机游走因子差 100pct 量级，
    而持有期窗口的端点用的是**别的日期**的 cp，账本与反推自然差 160pct。

    这不是 bug，是这条「反推 vs 账本」检查**真的抓到了合成数据的缺陷**：
    真实财务是「成分股整体利润」，不随某一天的估值波动；合成数据也应当如此。
    现改为：财务序列是一条**独立的平滑增长曲线**（年化 ~8%），
    与点位噪声脱耦。这样账本 Δln 只反映基本面增长，反推 Δln 的差额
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
    #: v76：这颗 token 是从哪来的（如「启动时从 gitee 自动恢复」）。
    #: 与 `degraded` 严格分开——这是交代，不是故障。
    token_origin: str = ""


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


def _collect_zone_attributions(
    daily: Sequence[contracts.DailyPoint],
    pcts_gated: dict[str, list[float | None]],
    cal: TradingCalendar,
    by_date: dict[dt.date, contracts.DailyPoint],
    *,
    max_quarters: int,
    degraded: list[tuple[str, str]],
) -> dict[tuple[str, str, int], attr_mod.AttributionSet]:
    """3-(2) 五分区归因：**每个指标用自己的分位分区连续抽样**。

    R-09：PB 的「低区」只能是 PB 分位进入低区、且 PB 已过分区门控的交易日；
    PS 同理。三套样本彼此不同，因此结果按 ``(metric, zone, quarters)`` 分开存放，
    每格只汇总该指标自己的那一套（``suite=metric``），不允许再拿 PE 的样本
    给 PB/PS 列凑数。单指标失败只降级该指标，不影响其余两套。
    """
    out: dict[tuple[str, str, int], attr_mod.AttributionSet] = {}
    for m in ("PE", "PB", "PS"):
        seq = pcts_gated.get(m) or [None] * len(daily)
        if not any(v is not None for v in seq):
            continue
        try:
            tbz = stats_hold.collect_trades(
                daily, seq, cal, zone_index_fn=pct_mod.zone_index,
                max_quarters=max_quarters)
            flat = [t for trades in tbz.values() for t in trades]
            sm = attr_mod.summarize_attribution(
                flat, by_date, max_quarters=max_quarters,
                suite=m, sample_metric=m)
            for (zone, n), s in sm.items():
                out[(m, zone, n)] = s
        except Exception as e:  # noqa: BLE001 - 单指标降级，其余两套照常出
            msg = f"{type(e).__name__}: {e}"
            degraded.append((f"{m} 分区归因", msg))
            print(f"  ⚠️ {m} 分区归因降级：{msg}", file=sys.stderr)
    return out


def _collect_window_attributions(
    daily: Sequence[contracts.DailyPoint],
    pcts: dict[str, list[float | None]],
    latest_pct: dict[str, float | None],
    cal: TradingCalendar,
    by_date: dict[dt.date, contracts.DailyPoint],
    *,
    max_quarters: int,
    degraded: list[tuple[str, str]],
) -> dict[tuple[str, int], attr_mod.AttributionSet]:
    """3-(4) 最新分位 ±2.5pp 买入区间的归因：只取**落窗交易日**自己的样本。

    M-08：对每个指标分别用 ``in_buy_window(分位, 最新分位)`` 过滤信号日，
    再对这些交易做该指标自己的归因（与 3-(3) 持有期统计同一批交易）。
    返回 ``(metric, quarters) -> AttributionSet``；没有可用交易时该指标/期限
    不出现，由报告层明确显示「数据不足」，绝不用全样本 4.2 代替。
    """
    out: dict[tuple[str, int], attr_mod.AttributionSet] = {}
    for m in ("PE", "PB", "PS"):
        p = latest_pct.get(m)
        seq = pcts.get(m)
        if p is None or not seq:
            continue
        try:
            tbz = stats_hold.collect_trades(
                daily, seq, cal, zone_index_fn=pct_mod.zone_index,
                max_quarters=max_quarters,
                mask=lambda _d, v, _p=p: pct_mod.in_buy_window(v, _p))
            flat = [t for trades in tbz.values() for t in trades]
            wa = attr_mod.summarize_attribution(
                flat, by_date, max_quarters=max_quarters,
                suite=m, sample_metric=m, zone_label="买入区间")
            for (_zone, n), s in wa.items():
                out[(m, n)] = s
        except Exception as e:  # noqa: BLE001 - 单指标降级，其余两套照常出
            msg = f"{type(e).__name__}: {e}"
            degraded.append((f"{m} 买入区间归因", msg))
            print(f"  ⚠️ {m} 买入区间归因降级：{msg}", file=sys.stderr)
    return out


def _run_impl(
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
    backtest: bool = True,
    bt_bounds: Sequence[float] | None = None,
) -> RunOutcome:
    area, code, uinfo, how = resolve_detail(query)
    route = config.route_of(area)
    out = RunOutcome()
    degraded: list[tuple[str, str]] = out.degraded
    # B4：正式封存报告只接受默认回测参数；未封存/离线/合成保留原自由度。
    if _formal_single_seal_requested(synthetic=synthetic, offline=offline, out_dir=out_dir):
        _validate_formal_single_backtest(backtest, bt_bounds)
    # v84：指标适用性裁决（04-industry P0-3）。三套指标并列不等于三套都可比：
    # 银行/保险/证券的「营业收入」口径与工商企业不同，PS 基本不可比；
    # 地产/重资产受预收款影响，PS 也易误读。报告必须**披露**，不能静默并列。
    metric_notes: list[str] = []
    _name = str(uinfo.name or "")
    if any(k in _name for k in ("银行", "保险", "证券", "金融", "非银")):
        metric_notes.append(
            "指标适用性：本指数属金融行业，PS（市销率）不可比——金融企业营收口径"
            "与工商企业不同。请以 PE / PB / DYR 为主，PS 及其分位仅作形式披露。")
    elif any(k in _name for k in ("地产", "房地产")):
        metric_notes.append(
            "指标适用性：地产/重资产指数 PB 更适用；PS 受预收款与结算节奏影响，"
            "仅作辅助参考。")
    print(f"① 解析：{query} → {area}/{code} {uinfo.name}"
          f"（{how}；{'合成数据' if synthetic else '真实取数'}）")

    # ---------------- 取数
    daily: list[contracts.DailyPoint] = []
    fin: list[contracts.FinPoint] = []
    fin_stats: dict[str, Any] = {}
    meta: dict[str, Any] = {}
    scheme_extra: dict[str, Any] = {}
    funds: list[dict[str, Any]] = []
    funds_note = ""
    funds_missing: list[str] = []
    funds_fields: list[str] = []
    data_through: dt.date | None = None
    #: v80：缓存血缘/校验状态（precompute.cache_status），报告「本次数据状态」披露
    cache_notes: list[str] = []
    #: 财务实际用的报表类型（报告「数据状态」要写明，便于读者复现）
    fs_table_type = (uinfo.fs_table_type or route.fs_subtype)
    fs_route_note = ""
    #: v76：token 的**来源交代**（例：启动时从 gitee 自动恢复）。与 `degraded` 分开，
    #: 因为「自动恢复成功」不是降级，把它算成降级会把一次成功说成故障。
    token_origin_note = ""
    token_status = config.token_status()

    if synthetic:
        daily = synthetic_daily(code)
        fin = synthetic_fin(daily)
        data_through = daily[-1].date if daily else None
        funds_note = "合成模式：不取跟踪基金"
    elif offline:
        try:
            rows = precompute.load(area, code, "fundamental")
            frows = precompute.load(area, code, "fs")
        except RuntimeError as e:
            return RunOutcome(reason=f"--offline 读取缓存失败：{e}")
        if not rows:
            return RunOutcome(reason=f"--offline 但缓存里没有 {area}/{code} 的日频数据")
        with _guard(degraded, "日频规整"):
            daily = contracts.normalize_daily(rows, code=code)
        if frows:
            with _guard(degraded, "财务规整"):
                fin, fin_stats = contracts.normalize_fin(
                    frows, code=code, area=area)
        data_through = daily[-1].date if daily else None
        cache_notes = precompute.cache_status(area, code)
        # 离线也要用官方缓存把 1.1 编制方案填满；没有缓存才留 —。
        scheme_extra = scheme_enrich.fetch(area, code, allow_network=False, source=uinfo.source)
        # 离线读跟踪基金缓存 + 基金字段缓存；不再整段显示“数据不足”。
        try:
            cached_track = data_source._read_cache(
                "tracking", area, code, ttl=float("inf"))
        except Exception:  # noqa: BLE001
            cached_track = {}
        track_rows = (cached_track or {}).get("data") or []
        if track_rows:
            funds = _map_funds(track_rows)
            with _guard(degraded, "跟踪基金缓存补充"):
                funds = fund_enrich.enrich(funds, allow_network=False)
            funds_note = ""
        else:
            funds_note = "离线模式：跟踪基金缓存缺失（请先联网跑一次生成缓存）"
    else:
        # v470: a freshly auto-created trace must record raw receipts for every
        # required single-index input domain; cache hits would leave tracking/
        # universe receipts absent and fail the P1a completeness gate. Force
        # live fetches only for this auto trace; explicit reusable trace dirs
        # keep normal cache behavior.
        _fresh_auto = (os.environ.get("IIA_P1A_TRACE_DIR", "").strip()
                       in _AUTO_SINGLE_TRACE_DIRS)
        ds = data_source.DataSource(token=token, use_cache=not _fresh_auto,
                                    allow_degraded=True)
        print("② 取日频…")
        s = start or dt.date(2005, 1, 1)
        e = end or dt.date.today()
        # v78：必须把 area 一并传给数据层。旧代码只传 code，数据层只好
        # 按代码形状猜市场 —— 39/557 个 cn 字母代码（H30184/H11052…）
        # 被猜成 hk，chunk 白烧后报「接口未返回日频数据」。area 来自清单解析，
        # 是唯一权威，不许再猜。
        r1 = ds.fetch_fundamental(code, s, e, area=area)
        if not r1.ok:
            return RunOutcome(reason=f"日频取数失败：{r1.reason}")
        daily = r1.daily
        data_through = r1.data_through
        if r1.degraded:
            degraded.append(("日频数据", r1.reason))
            print(f"  ⚠️ 日频降级：{r1.reason}", file=sys.stderr)

        print("③ 取财务…")
        # 财务可回溯范围远小于行情，单独用较短的起点试，失败不影响主流程。
        # 报表类型取**这个指数自己的**（`fs_table_type`，来自理杏仁指数清单）：
        #   按市场硬编码 hybrid 是错的 —— 931152 CS创新药 是 non_financial，
        #   走 hybrid 返回空数组，报告就会谎称「接口没数据」。v38 实测修正。
        r2 = ds.fetch_fs(code, dt.date(2000, 1, 1), e, area=area,
                         metrics=list(financial_fields.fin_metrics(area)),
                         fs_table_type=uinfo.fs_table_type or None)
        if r2.ok:
            fin, fin_stats = r2.fin, r2.fin_stats
            if r2.data:
                _fin2, _stats2 = contracts.normalize_fin(
                    r2.data, code=code, area=area)
                if _fin2:
                    fin, fin_stats = _fin2, _stats2
            fs_table_type = r2.fs_table_type
            fs_route_note = r2.fs_route_note
            if fs_route_note:
                # 不是降级，但读者必须知道「换了张表才拿到数」
                degraded.append(("财务报表类型", fs_route_note))
            if r2.degraded:
                degraded.append(("财务数据", r2.reason))
        else:
            fs_table_type = uinfo.fs_table_type or route.fs_subtype
            degraded.append(("财务数据", r2.reason))

        print("④ 取元数据/跟踪基金…")
        r3 = ds.fetch_index_meta(code, area=area)
        if r3.ok and r3.data:
            meta = r3.data[0] if isinstance(r3.data[0], dict) else {}
        else:
            degraded.append(("指数元数据", r3.reason))
        # v93：方案空白用中证指数官网补（基准日/基点/全称/简介）；取不到就留 —
        scheme_extra = scheme_enrich.fetch(area, code, source=uinfo.source)

        r4 = ds.fetch_tracking_funds(code, area=area)
        if r4.ok:
            funds = _map_funds(r4.data)
            # v93：规模/费率/跟踪误差不在理杏仁开放接口（E38），用天天基金公开页补齐
            if funds:
                with _guard(degraded, "跟踪基金补充"):
                    funds = fund_enrich.enrich(funds)
            # E38：如实告诉报告「哪些方案要求的字段接口根本没给」
            funds_missing = list(r4.missing_fields)
            funds_fields = list(r4.fields_present)
        else:
            funds_note = r4.reason

        # v52：这一轮换过 token 的话，必须写进报告，不能只在内存里发生。
        # 为什么不只在终端打印：终端关了就没有证据了；而「这份报告用的到底是哪颗
        # token 取的数」是复核口径的一部分。轮换日志里只有指纹，没有明文。
        #
        # ⚠️ v76：`rotate_log` 里混着两种性质完全不同的话——
        #   ① 「启动：已自动恢复——从 gitee 拉回 1 颗」= **成功通知**，
        #      而且正是这条链起死回生的证据；
        #   ② 「xx：返回 401，已换到 yy」= 真的降级了，值得在报告里标黄。
        #   v76 之前一律塞进 `degraded`，于是新沙箱**零配置跑通**的那一次，
        #   报告末尾却印着「⚠️ 1 个环节降级：token 轮换（启动：已自动恢复…）」。
        #   这句会被读成「自动恢复是坏事」，方向正好反了——与 E67 同一形状：
        #   结论没错，措辞把人往反方向带。
        #   判据用「这条日志是不是在讲失败」，而不是「日志非空」。
        if ds.rotate_log:
            _fail = [ln for ln in ds.rotate_log
                     if ("未生效" in ln or "异常" in ln or "401" in ln
                         or "换满" in ln or "不再换" in ln)]
            _startup = [ln for ln in ds.rotate_log if ln not in _fail]
            for ln in ds.rotate_log:
                print(f"  🔁 {ln}", file=sys.stderr)
            if _fail:
                degraded.append(("token 轮换", "；".join(_fail)))
            if _startup:
                # 只是「交代这颗 token 从哪来」，不是降级；单独记，供报告脚注引用。
                token_origin_note = "；".join(_startup)
                out.token_origin = token_origin_note

        token_status = config.token_status()
        cache_notes = precompute.cache_status(area, code)

    # M-07：日频按请求区间统一裁剪（离线缓存不会自己截断；在线返回亦不假设已截断）。
    # 这样行情、财务、分位、归因、回测全部落在同一个「截止日 as-of」上。
    if start is not None:
        daily = [p for p in daily if p.date >= start]
    if end is not None:
        daily = [p for p in daily if p.date <= end]
    if not daily:
        return RunOutcome(reason="无日频数据，无法生成报告（请求区间内没有交易日）")
    # 截止日以裁剪后的最后一个交易日为准，不取请求 end 本身：
    # 若 end 落在周末/节假日，as-of 应是之前最后一个有行情的交易日。
    data_through = daily[-1].date
    cutoff = data_through
    # 最新交易日是日历事实（盘中可为当天、不要求已收盘），具体采用值所属日是最新
    # 数据日期；默认运行按已取得的日终成品出报告，日频落到 T-1/T-2 属正常，不再
    # 因为“还没到当天日终数据”而记为降级。页面页头用“最新数据日期”如实展示。

    # M-07：财务可见性统一入口。§5.7 只认 reportDate（contracts.FinPoint.visible_from），
    # 任何在 cutoff 当日尚未披露的记录都不能进入摘要/分位/环比或其它基本面路径。
    # 之前离线分支把 fs 缓存全量交给 fundamentals.build，行情月底而财报次月才披露时
    # 就会把「未来才可见」的年报当成最新值；在线历史 --to 也缺这层兜底。
    # v466：冻结 as-of 过滤前的规整财务点（含未来才披露记录），供独立 oracle 复核 PIT。
    _fin_raw = list(fin)
    _fin_total = len(fin)
    fin = [r for r in fin if r.visible_from <= cutoff]
    fin_trimmed = _fin_total - len(fin)
    if fin_trimmed:
        print(f"  ⚠️ 财务可见性：按截止日 {cutoff} 过滤，剔除 {fin_trimmed} 条"
              f"披露日（reportDate）晚于截止日的记录", file=sys.stderr)

    print(f"⑤ 日频 {len(daily)} 个交易日（{daily[0].date} ~ {daily[-1].date}）"
          f"，财务 {len(fin)} 季（截止日 {cutoff}）")

    # ---------------- 分位
    cal = TradingCalendar(p.date for p in daily)
    pcts: dict[str, list[float | None]] = {}
    for m, key in (("PE", "pe"), ("PB", "pb"), ("PS", "ps")):
        vals = [getattr(p, key) for p in daily]
        with _guard(degraded, f"{m} 分位"):
            # 不填充：缺失日分位为 None，禁止未来值前填。
            pcts[m] = pct_mod.expanding_percentiles_missing(vals)
    if not pcts:
        pcts = {"PE": [None] * len(daily)}

    # ---------------- v100：估值五分区「进入条件」（用户方案）
    # 累计有效观测达到100个并产生分位后，历史分位曾≤20%且曾>80%（先后不限）才允许分区；
    # 未满足的交易日不进入五分区（各档统计同样只算已进入的交易日）。
    zone_masks: dict[str, list[bool]] = {}
    zone_gate: dict[str, dict] = {}
    for m in ("PE", "PB", "PS"):
        seq = pcts.get(m) or [None] * len(daily)
        zone_masks[m] = pct_mod.zone_gate_mask(seq)
        zone_gate[m] = pct_mod.zone_gate_status(seq)
    pcts_gated: dict[str, list[float | None]] = {
        m: [v if (i < len(zone_masks[m]) and zone_masks[m][i]) else None
            for i, v in enumerate(pcts.get(m) or [])]
        for m in ("PE", "PB", "PS")
    }

    latest_pct = {m: _latest_percentile(v) for m, v in pcts.items()}
    latest_zone = {
        m: (pct_mod.zone_of(v) if (v is not None and zone_masks.get(m) and zone_masks[m][-1]) else "")
        for m, v in latest_pct.items() if v is not None
    }

    # ---------------- §六 段5 主矩阵
    matrix: dict[tuple[str, int, str], stats_hold.IndicatorBlock] = {}
    # 各档样本的时间分布：真实数据跑出来才发现高区 99.6% 集中在 2006-2007，
    # 不披露会让读者把"那个特殊年代的收益"当成"这类估值的普遍规律"。
    zone_spans: dict[str, dict[str, stats_hold.ZoneTimeSpan]] = {}
    print("⑥ 五档 × 12 期 主表…")
    for m in ("PE", "PB", "PS"):
        seq = pcts_gated.get(m)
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
    by_date = {p.date: p for p in daily}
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

    # M-08 / 3-(4)：窗口归因与上面的窗口持有期统计用同一批「落窗交易日」样本；
    # 每个指标只用自己的 ±2.5pp 窗口 + 自己那一套归因，不拿 4.2 的全分区结果冒充。
    print("⑦b 买入区间归因（3-(4)，按各指标自身窗口样本）…")
    window_attribution: dict[tuple[str, int], attr_mod.AttributionSet] = {}
    window_attribution = _collect_window_attributions(
        daily, pcts, latest_pct, cal, by_date,
        max_quarters=max_quarters, degraded=degraded)

    # v80：把「分位 ±2.5 个百分点」换算成**历史估值区间**，让买入区间可读。
    # 注意：这不是价格触发线（价格 = 估值 × 盈利，还要看盈利变化）；
    # 报告里必须写明「估值中枢变化时同一价格对应不同估值」。
    buy_value_range: dict[str, tuple[float | None, float | None]] = {}
    _val_attr = {"PE": "pe", "PB": "pb", "PS": "ps"}
    for m, (lo, hi) in buy_window.items():
        seq = pcts.get(m) or []
        vals: list[float] = []
        for pt, pv in zip(daily, seq):
            if pv is None or not (lo <= pv <= hi):
                continue
            v = getattr(pt, _val_attr.get(m, "pe"), None)
            if v is not None:
                vals.append(float(v))
        if vals:
            buy_value_range[m] = (min(vals), max(vals))

    # ---------------- §六 段6 归因
    print("⑧ 归因（PE/PB/PS 各按自身分位分区独立取样）…")
    attribution: dict[tuple[str, str, int], attr_mod.AttributionSet] = {}
    attr_alerts: list[str] = []
    # R-09：每个指标分别用 pcts_gated[m] 生成交易，再汇总该指标自己的一套。
    # 返回键 (metric, zone, quarters)；report 按指标分表，不再「一套 PE 左端配三套」。
    attribution = _collect_zone_attributions(
        daily, pcts_gated, cal, by_date,
        max_quarters=max_quarters, degraded=degraded)
    with _guard(degraded, "归因自检"):
        # ① 闭合检查：只能抓浮点/None 顶替（残差数学上恒为 0）
        for s in attribution.values():
            attr_alerts.extend(attr_mod.closure_check(
                [r for r in (s.pe, s.pb, s.ps) if r is not None]))
        # ② 与财务口径的交叉核对：**v33 已删**。方案要求按点位归因，
        #    `E ≡ cp/PE` 是方案本意，不需要第二个来源背书；财务只受一条约束
        #    ——不得引入未来函数，靠 reportDate 可见性已满足。详见
        #    stats/attribution.py 脚注。此处不再生成 attr_cross。
        # 36 行 × 每行至多 3 条 = 上百条同模板提示，逐条列出等于没提示。
        # 这里统一去重归并（模板相同的告警只留首条并计数）。
        attr_alerts = report_mod.dedupe_alerts(attr_alerts)

    # ---------------- §六 段7 相关性 + 财务
    print("⑨ 相关性（四频率）+ 财务分位与环比…")
    corr_cells: list[corr_mod.CorrCell] = []
    with _guard(degraded, "相关性"):
        dates, series = corr_mod.build_series(daily)
        corr_cells = corr_mod.correlate(dates, series)

    fin_summary: list[fund_mod.FinSummary] = []
    fin_qoq: dict[str, dict[str, Any]] = {}
    fin_points: list[Any] = []
    fin_warn = ""
    gap_results: dict = {}
    with _guard(degraded, "财务分位与环比"):
        verified_missing: set[dt.date] = set()
        gap_results = {}
        anomaly_periods: set[dt.date] = set()
        import fs_gaps
        if fin and not synthetic and not offline:
            try:
                fin, gap_results = fs_gaps.resolve_financial_gaps(
                    ds, code, area, fin, fs_table_type=fs_table_type,
                    metrics=list(financial_fields.fin_metrics(area)), as_of=cutoff)
                verified_missing = {dt.date.fromisoformat(iso)
                                    for iso, r in gap_results.items() if r.get("state") == "E"}
                if any(r.get("state") != "E" for r in gap_results.values()):
                    print("  ⚠️ 季度缺口定向核查存在未确认/字段不可用/核心期缺口；不计算跨期或记数据异常待核",
                          file=sys.stderr)
            except Exception as e:  # noqa: BLE001
                print(f"  ⚠️ 季度缺口定向核查失败（未核实）：{type(e).__name__}: {e}", file=sys.stderr)
        anomalies = fs_gaps.detect_financial_anomalies(fin) if fin else {}
        anomaly_periods = set(anomalies)
        if anomalies:
            degraded.append(("财务数据质量", fs_gaps.DATA_ANOMALY_LABEL + "：" + next(iter(anomalies.values()))))
        pts = fund_mod.build(fin, verified_missing=verified_missing, gap_results=gap_results,
                             anomaly_periods=anomaly_periods) if fin else []
        if gap_results:
            fin_stats = {**(fin_stats or {}),
                         "gap_checks": len(gap_results),
                         "gap_unresolved": sum(1 for r in gap_results.values()
                                               if r.get("state") not in ("E", "B"))}
        fin_summary = fund_mod.summarize(pts) if pts else []
        fin_points = pts or []
        for fld, _ in fund_mod.FIN_FIELDS:
            fin_qoq[fld] = fund_mod.qoq_distribution(pts, fld)
        if not pts:
            fin_warn = "无可用财务记录（可能超出接口免费额度可回溯范围）"
            if fin_trimmed:
                fin_warn = (f"截至 {cutoff} 无已披露财务记录：已按 reportDate 剔除 "
                            f"{fin_trimmed} 条晚于日频截止日的记录（前视过滤）")

    # ---------------- 回测（v56 并入旧技能口径）
    # 这一段**不影响**上面任何一段，失败只让本段显示「数据不足」。
    # T 日信号 / T+1 成交口径写在摘要里跟着走，不藏在文档里。
    bt_results: dict[str, bt_mod.MetricResult] = {}
    bt_bounds = tuple(bt_bounds) if bt_bounds else bt_mod.DEFAULT_BOUNDS
    print("⑩ 纪律回测…")
    # `stats/backtest.py` 吃的是「字段名即计算用名」的 dict——
    # 直接复用 `contracts.DailyPoint`，不再另建一层映射表：
    # 两张表迟早对不上，而对不上的时候没人会收到通知。
    for m in ("PE", "PB", "PS"):
        bt_rows: list[dict[str, Any]] = []
        for i, p in enumerate(daily):
            row = {"date": p.date.isoformat(), "cp": p.cp,
                   "pe_ttm.mcw": p.pe, "pb.mcw": p.pb,
                   "ps_ttm.mcw": p.ps, "dyr.mcw": p.dyr}
            if m in zone_masks:
                row["zone_ready"] = bool(zone_masks[m][i])
            bt_rows.append(row)
        with _guard(degraded, f"回测（{m}）"):
            r = bt_mod.run(bt_rows, metric=m, bounds=bt_bounds)
            if r.rows:
                bt_results[m] = r
                s = bt_mod.summarize(r)
                print(f"   {m}: XIRR {s['xirr'] if s['xirr'] is None else round(s['xirr'] * 100, 1)}%"
                      f"  买入持有 {round(s['bh_return'] * 100, 1)}%"
                      f"  空仓 {s['zero_hold_days']}/{s['days']} 天")

    # ---------------- 报告
    # v79：最新估值绝对值（行业复核：只有分位没有绝对值 → 无法换算成可执行的估值线）
    latest_value: dict[str, float | None] = {}
    latest_cp: float | None = None
    if daily:
        _last_d = daily[-1]
        latest_value = {"PE": _last_d.pe, "PB": _last_d.pb,
                        "PS": _last_d.ps, "DYR": _last_d.dyr}
        latest_cp = _last_d.cp

    # v81：分位带 → **点位区间**（不是价格预测）。假设最新一期的盈利/净资产/营收不变，
    # 则点位与估值同比例；报告必须写清这个假设与「不是预测」。
    buy_price_range: dict[str, tuple[float, float]] = {}
    if latest_cp and latest_value:
        for _m, (_vmin, _vmax) in buy_value_range.items():
            _cur_v = latest_value.get(_m)
            if _cur_v and _vmin and _vmax:
                buy_price_range[_m] = (latest_cp * _vmin / _cur_v,
                                       latest_cp * _vmax / _cur_v)
    print("⑪ 生成报告…")
    rd = report_mod.ReportData(
        code=code, name=str(meta.get("shortName") or meta.get("name") or query),
        full_name=str(meta.get("name") or query), area=area,
        latest_date=daily[-1].date,
        latest_pct=latest_pct, latest_zone=latest_zone,
        latest_value=latest_value, cache_status=cache_notes,
        metric_notes=metric_notes,
        zone_masks=zone_masks, zone_gate=zone_gate,
        buy_value_range=buy_value_range, latest_cp=latest_cp,
        buy_price_range=buy_price_range,
        data_through=data_through, token_status=token_status,
        fs_table_type=fs_table_type,
        degraded_note=("；".join(f"{k}：{v}" for k, v in degraded)
                       if degraded else ""),
        missing_sections=list(degraded),
        synthetic=synthetic, backend=precompute.backend(),
        meta=meta, universe=uinfo, scheme_extra=scheme_extra,
        manual_base={},   # §3.14.1：基准日/基点人工补录，程序不猜
        chart_dates=[p.date for p in daily],
        chart_cp=[p.cp for p in daily],
        chart_pct=pcts,
        funds=funds, funds_note=funds_note,
        funds_missing=funds_missing, funds_fields=funds_fields,
        buy_window=buy_window, buy_window_hits=buy_hits,
        window_blocks=window_blocks, window_attribution=window_attribution,
        matrix=matrix,
        attribution=attribution, attr_alerts=attr_alerts,
        zone_spans=zone_spans,
        corr_cells=corr_cells, fin_summary=fin_summary, fin_qoq=fin_qoq,
        fin_points=fin_points,
        fin_warn=fin_warn,
        version=_read_version(),
        notes=_build_notes(daily, fin, fin_stats, degraded, synthetic,
                           fin_trimmed=fin_trimmed, cutoff=cutoff),
        bt_html=(bt_view.render_backtest(
            bt_results, bt_bounds,
            caveat=(bt_mod.summarize(next(iter(bt_results.values())))["caveat"]
                    if bt_results else
                    "T 日收盘信号、T+1 日收盘成交（与持有期统计一致）"))
            if backtest else ""),
    )

    outdir = out_dir or config.REPORTS_DIR
    # 文件名带指数名，让人一眼认得出（v47）。
    # 起因：甲方原话「麻痹的，我去143个全部产物里翻吗」——
    # 旧名 `000300_20261016.html` 只有代码+日期，跑几十只指数后目录里
    # 全是同样的形状，除了逐个打开没有第二办法。
    # 指数名可能含 / \ : * ? " < > | 与空格（如「中证 500」「S&P 500」），
    # 一律换成下划线，否则在 Windows / 某些网盘同步里会写不进去。
    label = _safe_label(rd.name)
    code_s = _safe_label(code.replace(".", "_")) or code.replace(".", "_")
    # 命名规则（甲方 v47 指定）：**指数简称 + 指数代码 + 分析报告 + 日期**
    #   沪深300_000300_分析报告_20261016.html
    # 简称放最前，是为了在文件管理器里按名称排序时同一指数的产物挨在一起。
    target = outdir / (f"{label + '_' if label else ''}"
                       f"{code_s}"
                       f"{'_合成数据' if synthetic else ''}"
                       f"_分析报告_{daily[-1].date:%Y%m%d}.html")
    with _guard(degraded, "HTML 输出"):
        out.html = report_mod.write(target, rd)
    with _guard(degraded, "CSV 附件"):
        out.csvs = report_mod.write_csv_attachments(outdir, rd)
    if bt_results:
        with _guard(degraded, "回测 CSV"):
            prefix = outdir / (f"{label + '_' if label else ''}{code_s}_")
            for c in bt_view.write_csv(outdir, bt_results):
                # 给 CSV 加指数前缀：附件散在同一个目录里，
                # 不带前缀的话跑十只指数就有十份「回测明细_PE.csv」互相覆盖。
                tgt = prefix.parent / (prefix.name + c.name)
                try:
                    c.replace(tgt)
                    out.csvs.append(tgt)
                except OSError:
                    out.csvs.append(c)

    # 数字血缘清单 + v466 P0 证据冻结：报告页头/回测表/财务摘要的关键数字，
    # 供独立 oracle 审计与人工复核。冻结输入只由生成输入构造，不回抄输出值。
    _audit_failure = ""
    try:
        import audit_oracle as _ao
        import gzip as _gzip
        import single_oracle_ext as _soe
        import single_report_audit as _sra

        _date_tag = f"{daily[-1].date:%Y%m%d}"
        _bt_manifest = {}
        _bt_evidence = {}
        for m, r in bt_results.items():
            _flows: list[list[Any]] = []
            for _row in r.rows:
                if _row.action == "买入" and _row.amount > 0:
                    _flows.append([_row.date.isoformat(), -float(_row.amount)])
                elif _row.action == "卖出" and _row.amount > 0:
                    _flows.append([_row.date.isoformat(), float(_row.amount)])
            if r.market_value > 0 and r.rows:
                _flows.append([r.rows[-1].date.isoformat(), float(r.market_value)])
            _first_buy = next((_r for _r in r.rows
                               if _r.action == "买入" and _r.amount > 0), None)
            _priced = [_r for _r in r.rows if not _r.price_missing and _r.price > 0]
            _last_price = _priced[-1].price if _priced else None
            _first_price = _first_buy.price if _first_buy is not None else None
            _cal_days = ((_priced[-1].date - _first_buy.date).days
                         if _priced and _first_buy is not None else 0)
            _ann = _ao.annualized_return(r.bh_same_start, _cal_days)
            _bt_manifest[m] = {
                "xirr": r.xirr, "bh_same_start": r.bh_same_start,
                "annualized_bh": _ann,
                "peak_net": r.peak_net, "invested": r.invested,
                "recovered": r.recovered, "market_value": r.market_value,
                "pnl": r.market_value - (r.invested - r.recovered),
            }
            _bt_evidence[m] = {
                "flows": _flows, "last_price": _last_price,
                "first_buy_price": _first_price,
                "first_buy_date": _first_buy.date.isoformat() if _first_buy is not None else None,
                "last_date": _priced[-1].date.isoformat() if _priced else None,
                "calendar_days": _cal_days, "annualized_bh": _ann,
            }
        _ev_name = ""
        if bt_results:
            _ev_obj = {
                "schema": "iia-single-oracle-evidence/1", "code": code, "area": area,
                "as_of": daily[-1].date.isoformat() if daily else None,
                "latest": {
                    "series": {
                        "PE": [getattr(p, "pe", None) for p in daily],
                        "PB": [getattr(p, "pb", None) for p in daily],
                        "PS": [getattr(p, "ps", None) for p in daily],
                    },
                    "cp": latest_cp, "pct": dict(latest_pct or {}),
                },
                "backtest": _bt_evidence,
            }
            _ev_name = f"single_oracle_evidence_{code_s}_{_date_tag}.json"
            (outdir / _ev_name).write_text(
                json.dumps(_ev_obj, ensure_ascii=False, sort_keys=True, indent=1) + "\n",
                encoding="utf-8")

        # v466：冻结原始输入（完整日频序列 / PIT 财务点与缺口观测 / 策略参数）。
        _in_name = f"single_oracle_inputs_{code_s}_{_date_tag}.json.gz"
        _in_obj = _soe.build_inputs(
            area=area, code=code, name=str(rd.name or ""), as_of=daily[-1].date,
            cutoff=cutoff, synthetic=bool(synthetic), offline=bool(offline),
            fs_table_type=fs_table_type,
            request={"start": start.isoformat() if start is not None else None,
                     "end": end.isoformat() if end is not None else None},
            daily=daily, fin_raw=_fin_raw, fin_used=fin,
            fin_trimmed=fin_trimmed, gap_results=gap_results,
            backtest={
                # run.py 无论 --no-backtest 都会计算 bt_results 并写入 manifest；
                # 该开关只影响 HTML 是否展示回测段，故冻结输入恒为 enabled=True。
                "enabled": True,
                "display": bool(backtest),
                "bounds": [float(x) for x in bt_bounds],
                "min_days": int(bt_mod.MIN_DAYS),
                "buy_max": None, "sell_min": None,
                "metrics": ["PE", "PB", "PS"],
                "zone_gate": {"warmup": int(pct_mod.WINDOW),
                              "low": 0.20, "high": 0.80},
            },
        )
        _in_bytes = _gzip.compress(
            (json.dumps(_in_obj, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8"),
            mtime=0)
        (outdir / _in_name).write_bytes(_in_bytes)

        _num_manifest = {
            "feature": "功能三",
            "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
            "data_through": daily[-1].date.isoformat() if daily else None,
            "latest": {"PE": latest_value.get("PE"), "PB": latest_value.get("PB"),
                       "PS": latest_value.get("PS"), "DYR": latest_value.get("DYR"),
                       "cp": latest_cp,
                       "pct": {k: v for k, v in (latest_pct or {}).items()},
                       "pct_history_sha256": {
                           m: _soe.pct_history_digest(pcts.get(m) or [])
                           for m in ("PE", "PB", "PS")}},
            "fin": _soe.freeze_fin_summary(fin_summary),
            "backtest": _bt_manifest,
            "files": [x.name for x in ([out.html] + list(out.csvs or [])) if x],
            "oracle_evidence": _ev_name,
            "oracle_inputs": _in_name,
            "oracle_audit": "single_oracle_audit.json",
        }
        (outdir / "number_manifest.json").write_text(
            json.dumps(_num_manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        # number_manifest 在报告写出后被扩展（fin/oracle_inputs/pct_history_sha256），
        # report.write 早先按旧清单签发的出生证 number_sha256 会失效 → 按最终清单重签。
        if (outdir / "display_manifest.json").is_file():
            import birth_certificate as _birth
            _birth.write(outdir, "功能三")
        # v500：单指数完整 oracle 审计只在 single_delivery 的最终目标目录执行一次；
        # 旧版本仍在生成阶段执行（旧报告兼容路径）。
        _live_audit_skip = False
        try:
            _live_audit_skip = int(
                (Path(config.BASE_DIR) / "VERSION").read_text(encoding="utf-8").strip()) >= 500
        except Exception:  # noqa: BLE001
            _live_audit_skip = False
        _will_seal_single = bool(
            not synthetic and not offline and out.html is not None
            and (out_dir is None or os.environ.get("IIA_SINGLE_SEALED", "").strip() == "1"))
        if not (_live_audit_skip and _will_seal_single):
            _sa = _sra.audit_single(outdir / "number_manifest.json")
            if not _sa.get("passed"):
                _bad = ",".join(str(c.get("id")) for c in _sa.get("checks", [])
                                if not c.get("ok"))
                _audit_failure = "单指数报告 oracle 审计未通过：" + (_bad or "unknown")
    except Exception as _exc:  # noqa: BLE001
        _audit_failure = f"单指数报告 oracle 审计异常：{type(_exc).__name__}: {_exc}"
    # v466: formal single-index report -> independent single profile (reports_single/...)
    # unified frozen P0 oracle + read-only snapshot + seal + external anchor.
    # v469: default formal runs (no --out) seal automatically; custom --out runs
    # must opt in with IIA_SINGLE_SEALED=1 so tests/temporary outputs do not
    # pollute the managed reports_single tree.
    if (not _audit_failure and not synthetic and not offline and out.html is not None
            and (out_dir is None or os.environ.get("IIA_SINGLE_SEALED", "").strip() == "1")):
        _sguard = None
        _sd_success = False
        try:
            import single_delivery as _sd
            import shutil as _shutil
            import stat as _stat
            _day = f"{daily[-1].date:%Y%m%d}"
            _root = Path(config.BASE_DIR)
            _target = _sd.single_out_dir(_root, area, code, _day)
            # 只要目标目录已有任何旧内容就进入 guard；abort 会整目录恢复，成功才 commit。
            if _target.exists():
                _sguard = _sd.begin_single_build(_root, _target)
            _target.mkdir(parents=True, exist_ok=True)
            _names = [out.html.name, *[Path(c).name for c in (out.csvs or [])],
                      "number_manifest.json", "display_manifest.json", "birth_certificates.json",
                      "single_oracle_audit.json", _ev_name, _in_name,
                      f"single_audit_report_{code_s}_{_date_tag}.json"]
            # v467/v470: 正式单指数统一交付必须有 P1a raw；run() 入口已默认建 trace。
            _td_env = os.environ.get("IIA_P1A_TRACE_DIR", "").strip()
            if not _td_env:
                raise RuntimeError("单指数统一交付缺少 P1a trace 目录（正式路径应在取数前自动安装）")
            try:
                import calendar_provenance as _CP
                import p1a_trace as _PT
                import single_raw_receipts as _SRR
                _td = Path(_td_env)
                _CP.capture_calendar_sources(
                    trace_dir=_td, timeout=20.0,
                    calendar_path=_root / "market_calendar.json",
                    archive_dir=outdir / "calendar_sources",
                    retries=4, retry_delay=2.0,
                    reuse_scope={"report_key": f"single/{area}/{code}/{_day}"})
                _CP.build_calendar_provenance(
                    calendar_path=_root / "market_calendar.json",
                    report_path=outdir / "calendar_provenance_report.json",
                    trace_dir=_td, archive_dir=outdir / "calendar_sources")
                _PT.finalize_trace(_td)
                _sraw = _SRR.build(_root, outdir, area, code, _day, _td,
                                   calendar_report_path=outdir / "calendar_provenance_report.json")
                # v470: ledger is finalized now; later external-anchor HTTP
                # requests must not append transactions to the archived trace.
                _PT.uninstall()
                _names += ["p1a_raw_receipts.json", "p1a_raw_archive_manifest.json",
                           "calendar_provenance_report.json"]
                _p1a_complete = bool((_sraw.get("coverage") or {}).get("p1a_complete"))
                if not _p1a_complete:
                    _miss = [k for k, v in (_sraw.get("domains") or {}).items() if (v or {}).get("missing_count")]
                    raise RuntimeError(f"单指数 P1a raw 覆盖不完整：{_miss}")
            except Exception as _p1a_exc:  # noqa: BLE001
                raise RuntimeError(f"单指数 P1a raw 生成失败：{type(_p1a_exc).__name__}: {_p1a_exc}") from _p1a_exc
            for _nm in _names:
                _src = outdir / _nm
                _dst = _target / _nm
                if not _src.is_file() or _src.resolve() == _dst.resolve():
                    continue
                if _dst.exists():
                    try:
                        os.chmod(_dst, _stat.S_IWRITE | _stat.S_IREAD)
                    except OSError:
                        pass
                _shutil.copy2(_src, _dst)
            # nested official calendar raw archive (when present) is part of the bundle.
            if (outdir / "calendar_sources").is_dir() and outdir.resolve() != _target.resolve():
                _calsrc = _target / "calendar_sources"
                if _calsrc.exists():
                    try:
                        _shutil.rmtree(_calsrc)
                    except PermissionError:
                        # 旧交付目录由封存流程置只读；Windows 上 rmtree 会因
                        # read-only 属性失败，先显式清属性再原子替换旧归档。
                        for _p in _calsrc.rglob("*"):
                            try:
                                os.chmod(_p, _stat.S_IWRITE | _stat.S_IREAD)
                            except OSError:
                                pass
                        _shutil.rmtree(_calsrc)
                _shutil.copytree(outdir / "calendar_sources", _calsrc)
            _fin = _sd.finalize_single_report(_root, _target, area, code, _day, guard=_sguard)
            if not _fin.get("passed"):
                _audit_failure = "单指数统一交付审计失败：" + ",".join(
                    str(c.get("id")) for c in ((_fin.get("audit") or {}).get("checks") or [])
                    if not c.get("ok"))[:300]
            elif _fin.get("rolled_back"):
                _audit_failure = "单指数统一交付外部锚定失败，已回滚旧代"
            else:
                out.single_seal = str(_target / "seal.json")
                out.single_delivery_state = _fin.get("delivery_state")
                out.single_report_key = f"single/{area}/{code}/{_day}"
                _sd_success = True
        except Exception as _sd_exc:  # noqa: BLE001
            _audit_failure = f"单指数统一交付异常：{type(_sd_exc).__name__}: {_sd_exc}"
        finally:
            if _sguard is not None:
                try:
                    if _sd_success:
                        _sd.commit_single_build(_sguard)
                    else:
                        _sd.abort_single_build(_sguard)
                except Exception as _guard_exc:  # noqa: BLE001
                    _sd_success = False
                    _gmsg = f"单指数统一交付 guard 收尾异常：{type(_guard_exc).__name__}: {_guard_exc}"
                    _audit_failure = (_audit_failure + "；" + _gmsg) if _audit_failure else _gmsg
    if _audit_failure:
        degraded.append(("独立oracle审计", _audit_failure))
        print(f"  ⚠️ 独立oracle审计：{_audit_failure}", file=sys.stderr)

    out.ok = out.html is not None
    if not out.ok:
        out.reason = "报告生成失败"
    # v466：正式（非 synthetic/offline）单指数输出审计失败即不可交付；
    # 离线/合成只做降级标记，保持既有离线测试对返回值的期待。
    if _audit_failure and not synthetic and not offline:
        out.ok = False
        out.reason = _audit_failure
    return out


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
    backtest: bool = True,
    bt_bounds: Sequence[float] | None = None,
) -> RunOutcome:
    """分析入口：先准备自动 trace，结束时只保留已封存报告引用的 trace。"""
    auto_trace = _ensure_single_data_trace(
        synthetic=synthetic, offline=offline, out_dir=out_dir)
    sealed = False
    pending_exc = False
    try:
        out = _run_impl(
            query, start=start, end=end, synthetic=synthetic, offline=offline,
            out_dir=out_dir, max_quarters=max_quarters,
            bootstrap_rounds=bootstrap_rounds, token=token, backtest=backtest,
            bt_bounds=bt_bounds)
        seal_path = getattr(out, "single_seal", None)
        sealed = bool(seal_path and Path(seal_path).is_file())
        return out
    except BaseException:
        pending_exc = True
        raise
    finally:
        if auto_trace is not None and not sealed:
            try:
                _discard_auto_single_trace(auto_trace)
            except Exception:
                if not pending_exc:
                    raise


def _safe_label(name: str) -> str:
    """把指数名变成可安全做文件名的片段（v47）。

    只保留中日韩文字、字母、数字；其余（空格、`/\\:*?"<>|`、`&`、`.` 等）
    一律并成一个下划线。空名或全是符号 → 返回空串，调用方退化成只有代码。
    """
    if not name:
        return ""
    out: list[str] = []
    for ch in name:
        if ch.isalnum():          # 汉字/字母/数字都算
            out.append(ch)
        else:
            out.append("_")
    s = "".join(out)
    while "__" in s:
        s = s.replace("__", "_")
    return s.strip("_")[:24]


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


def _build_notes(daily, fin, fin_stats, degraded, synthetic, *,
                 fin_trimmed: int = 0, cutoff: dt.date | None = None) -> list[str]:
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
    if fin_trimmed:
        notes.append(
            f"财务可见性：按日频截止日 {cutoff or (daily[-1].date if daily else '—')} "
            f"（reportDate 判据 visible_from ≤ 截止日）过滤，剔除 {fin_trimmed} 条"
            f"晚于截止日才披露的记录；财务摘要、分位、环比与归因均不使用被剔除记录。")
    if degraded:
        notes.append("以下环节降级/失败，相关段落已显示「数据不足 + 原因」："
                     + "；".join(f"{k}（{v}）" for k, v in degraded))
    return notes


# ---------------------------------------------------------------- CLI

def main(argv: Sequence[str] | None = None) -> int:
    argv = list(argv) if argv is not None else list(sys.argv[1:])
    if "--no-emoji" in argv:
        os.environ["IIA_NO_EMOJI"] = "1"
    config.ensure_utf8_stdio()
    ap = argparse.ArgumentParser(
        prog="run.py", description="指数投资分析 · 生成单文件 HTML 报告",
        epilog=("正式单指数（非 --synthetic/--offline）默认自动创建 P1a trace"
                "（.iia_traces/）；也可显式设 IIA_P1A_TRACE_DIR 指定。"
                "默认无 --out 自动封存到 reports_single/；自定义 --out 需设 "
                "IIA_SINGLE_SEALED=1 才封存，否则只写普通报告目录。"
                "正式封存报告只接受默认回测参数（启用回测，bounds=20,35,65,80）。"))
    ap.add_argument("index", help="指数名称或代码，如 沪深300 / 000300 / HSI")
    ap.add_argument("--from", dest="start", help="起始日 YYYY-MM-DD")
    ap.add_argument("--to", dest="end", help="结束日 YYYY-MM-DD")
    ap.add_argument("--synthetic", action="store_true",
                    help="用合成数据（无 token 时验证链路；报告会强制标注）")
    ap.add_argument("--offline", action="store_true", help="只用已落盘缓存")
    ap.add_argument(
        "--out",
        help=("输出目录（默认 reports/，且正式单指数会自动封存到 reports_single/；"
              "自定义 --out 需 IIA_SINGLE_SEALED=1 才封存）"))
    ap.add_argument("--bootstrap", type=int, default=config.RunConfig.bootstrap_rounds,
                    help="block bootstrap 重抽次数（默认 1000）")
    ap.add_argument("--no-backtest", action="store_true",
                    help="跳过第八段「纪律回测」（仅未封存/离线/合成；正式封存报告拒绝）")
    ap.add_argument("--bounds", default=None,
                    help="回测四档边界，逗号分隔，默认 20,35,65,80（正式封存只接受默认值）")
    ap.add_argument("--no-emoji", action="store_true",
                    help="输出用 [OK]/[X]/[!] 等 ASCII 标记替代 emoji（老终端/日志采集）")
    args = ap.parse_args(argv)

    def d(s: str | None) -> dt.date | None:
        return dt.date.fromisoformat(s) if s else None

    try:
        res = run(args.index, start=d(args.start), end=d(args.end),
                  synthetic=args.synthetic, offline=args.offline,
                  out_dir=Path(args.out) if args.out else None,
                  bootstrap_rounds=args.bootstrap,
                  backtest=not args.no_backtest,
                  bt_bounds=([float(x) for x in args.bounds.split(",")]
                             if args.bounds else None))
    except ValueError as e:
        print(f"❌ {e}", file=sys.stderr)
        return 2
    except config.TokenMissing as e:
        print(f"❌ {e}", file=sys.stderr)
        return 1
    except Exception as e:                     # noqa: BLE001
        traceback.print_exc()
        print(f"❌ {type(e).__name__}: {e}", file=sys.stderr)
        return 1

    if res.ok:
        print(f"\n✅ 报告：{res.html}")
        for c in res.csvs:
            print(f"   附件：{c}")
        # v76：token 来源交代单独一行，不带 ⚠️ —— 它是「这颗 token 从哪来」，
        # 不是「哪里坏了」。混进降级计数会让人以为自动恢复本身是个故障。
        origin = getattr(res, "token_origin", "")
        if origin:
            print(f"   🔑 token 来源：{origin}")
        if res.degraded:
            print(f"   ⚠️ {len(res.degraded)} 个环节降级（报告内已标注）")
        return 0
    print(f"\n❌ 失败：{res.reason}", file=sys.stderr)
    return 1


def _cli() -> int:
    """命令行入口壳（v385）：开始前与结束（成功或异常）后各清理一次；不影响主流程返回值/stdout。"""
    import iia_cleanup
    return iia_cleanup.run_guarded_cli("run", main)


if __name__ == "__main__":
    sys.exit(_cli())
