# -*- coding: utf-8 -*-
"""功能二：全市场「低区 + 高胜率 + 高盈亏比」ETF 筛选（§1.3 / §四）。

用法：
    python screen.py --screen-only                     # 单功能调试：全量 557 只
    python screen.py --screen-only --codes 931021,000300
    python screen.py --screen-only --limit 20 --resume
    python screen.py 选基                              # 触发词自动转 atlas（功能一+二）

输出：reports_screen/<日期>/ 下 选指报告_<日期>.html / report.md / selected.csv /
rejected.csv / unjudged.csv / size_unknown.csv / results.json
入选清单按全市场 A 值统一降序、连续编号（不再区域先排或分区重置名次）：
A 只取当前 2/3 个低估指标的 ±2.5pp 窄窗（0/20 截断），
每个“指标 × 实际 N/N+1”块分别算扣费后净期望均值折季、样本真实收益中位折季；
所有块的均值等权平均为 M，所有块的真实中位等权平均为 T，A=(M+T)/2。
不含净期望中位、历史全低区 H、胜率、规模、费率。
报告“入选清单”处提供折叠按钮，展开只展示排名结果表，不展示公式。
退出码：0 全部判定；3 有未判定（无论几只，均如实列示资料不全）；4 中止（费率等必需数据取不到）；1/2 为入口或参数错误。
"""
from __future__ import annotations

import argparse
import os
import bisect
import csv
import datetime as dt
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import html
import json
import math
import pathlib
import re
import urllib.request
import sys
import threading


class FeeUnavailable(RuntimeError):
    """ETF 实际管理费/托管费取不到：本次筛选不允许放行。"""

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, asdict
from typing import Any

import config
import contracts
import data_source
import etf_data
import financial_fields
import fs_gaps
import fund_enrich
import index_universe
import calc_oracle
import valuation_window as _vw
from stats import criteria, percentile

BASE = pathlib.Path(__file__).resolve().parent
CACHE_DIR = BASE / "cache" / "screen"
ETF_CACHE_DIR = BASE / "cache" / "etf"

#: 功能二全部阈值；任何一项改动都会改变 params_hash，旧缓存自动失效
AREA_ORDER = {"cn": 0, "hk": 1, "us": 2}
AREA_LABEL = {"cn": "A股", "hk": "港股", "us": "美股"}
ETF_PRUNED_TEXT = "规模比已选ETF小，其他没查；不等于不合格。"
ETF_UNJUDGED_LIST_UNCONFIRMED = "list_unconfirmed"


#: 功能二缓存规则指纹：取 screen.py 全文件源码 hash。
#: 任何判定/展示/缓存代码变化都会自动失效，避免忘升手工版本。
def _screen_source_hash() -> str:
    from logic_hash import logic_hash_file
    h = hashlib.sha256(logic_hash_file(pathlib.Path(__file__)).encode("utf-8"))
    for rel in ("contracts.py", "config.py", "data_source.py", "etf_shares.py",
                "financial_fields.py", "stats/percentile.py",
                "stats/market_data.py", "stats/criteria.py", "stats/stats_hold.py"):
        fp = BASE / rel
        if fp.is_file():
            h.update(rel.encode()); h.update(fp.read_bytes())
    return h.hexdigest()[:16]


SCREEN_SOURCE_HASH = _screen_source_hash()

PARAMS: dict[str, Any] = {
    "low_zone": 0.20,
    "zone_gate_low": 0.20,
    "zone_gate_high": 0.80,
    "max_quarters": 8,
    "current_window": 0.025,
    "etf_size_min_yi": 2.0,
    "etf_exchanges": ["sh", "sz"],
    "min_low_metrics": 2,
    "trade_cost": 0.001,
    "require_c5_fin_growth": True,
    "rule_version": "src-" + SCREEN_SOURCE_HASH,
}
PARAMS_HASH = hashlib.sha256(
    json.dumps(PARAMS, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]

from triggers import ALL as ALL_TRIGGERS, FEATURE2 as TRIGGERS
RETRIES = 3


# ---------------------------------------------------------------- 数据对象
def _retry(fn, *, attempts: int = RETRIES, base_delay: float = 0.6):
    last = None
    for k in range(attempts):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(base_delay * (2 ** k))
    raise last if last else RuntimeError("unknown")


def c3_ok(low_metrics: list[str]) -> bool:
    """条件3 的“当下低区”：至少 N 个指标 ≤20%（N=2）。"""
    return len([m for m in low_metrics if m]) >= PARAMS["min_low_metrics"]


def c4_all_ok(low_metrics: list[str], passed_metrics: list[str]) -> bool:
    """条件3 的“窄窗”部分：所有当前低区指标都必须通过。"""
    return bool(low_metrics) and all(m in passed_metrics for m in low_metrics)


def c5_all_ok(passed_metrics: list[str]) -> bool:
    """条件4：PE/PB/PS 三个指标都必须通过。"""
    return set(passed_metrics) == {"PE", "PB", "PS"}


def _quarter_idx(d) -> int:
    return d.year * 4 + (d.month - 1) // 3


def _fin_streak(fin, fld: str, daily=None, area: str = "cn") -> int:
    """连续多少个报告期的 TTM/时点值环比上升（严格大于，且报告期连续）。

    财报原值优先；仅美股保留既有 mc/pb 反推例外（A/港不得用 PB 倒推替代）。
    """
    def value_of(point):
        if fld == "equity":
            eq = getattr(point, "equity", None)
            if eq is not None:
                return eq
            if daily and area == "us":
                for d in daily:
                    if d.date >= point.visible_from and d.mc and d.pb:
                        return d.mc / d.pb
            return None
        return getattr(point, fld, None)

    # M-04：同一报告期的多次披露/重述只保留最早可见版本，再按报告期升序。
    by_period: dict[Any, Any] = {}
    for x in fin:
        p = getattr(x, "period", None)
        if p is None:
            continue
        cur = by_period.get(p)
        if cur is None:
            by_period[p] = x
        else:
            try:
                if getattr(x, "visible_from", dt.date.max) < getattr(cur, "visible_from", dt.date.max):
                    by_period[p] = x
            except TypeError:
                pass
    pts = [by_period[k] for k in sorted(by_period)]
    vals = [(x.period, value_of(x)) for x in pts]
    vals = [(p, v) for p, v in vals if v is not None]
    if len(vals) < 2:
        return 0
    n = 0
    j = len(vals) - 1
    while j > 0:
        if _quarter_idx(vals[j][0]) - _quarter_idx(vals[j - 1][0]) != 1:
            break
        if vals[j][1] <= vals[j - 1][1]:
            break
        n += 1
        j -= 1
    return n


def _fin_visible_by_period(fin, as_of: dt.date | None = None):
    """M-04：按可见日截断 → 同一报告期取最早可见版本 → 按报告期升序。"""
    by_period: dict[Any, Any] = {}
    for p in fin:
        vf = getattr(p, "visible_from", None)
        period = getattr(p, "period", None)
        if vf is None or period is None:
            continue
        if as_of is not None and vf > as_of:
            continue
        cur = by_period.get(period)
        if cur is None:
            by_period[period] = p
            continue
        cur_vf = getattr(cur, "visible_from", None)
        try:
            if cur_vf is None or vf < cur_vf:
                by_period[period] = p
        except TypeError:
            pass
    return [by_period[k] for k in sorted(by_period)]


def c5_financial_growth(fin, low_metrics: list[str], daily=None,
                        as_of: dt.date | None = None, *, verify_missing=None,
                        gap_results=None, area: str = "cn") -> dict[str, Any]:
    """条件5：最新实际报告期值必须严格高于上一实际报告期值。

    正常相邻季度直接比较，不加标记。最新实际报告期与上一实际报告期之间缺季度时，
    只对该指数缺失季度做定向理杏仁核查：未核实/取数缺失→未判定；确认理杏仁季度
    数据未披露且间隔≤12个月，才按两期实际报告值比较并显示统一标记。
    """
    import fs_gaps
    import calc_oracle as _co

    def _exp(oi: dict[str, Any]) -> Any:
        """v448：C5 终态由独立真值表 oracle 决定，生产只组装冻结输入。"""
        state = _co.C5State(
            g_anomaly=bool(oi["g_anomaly"]),
            insufficient_periods=bool(oi["insufficient_periods"]),
            gap_pending=bool(oi.get("gap_pending", False)),
            quarter_gap=int(oi["period_gap"]), gap_states=tuple(oi["gap_states"]),
            confirmed_decline=bool(oi["confirmed_decline"]),
            missing_fields=bool(oi["missing_fields"]),
            missing_parent_equity=bool(oi.get("missing_parent_equity", False)))
        return _co.evaluate_c5(state)

    def _oi(*, g_anomaly=False, insufficient=False, gap=1, states=(),
            decline=False, missing=False, pending=False,
            missing_equity=False) -> dict[str, Any]:
        out = {"g_anomaly": bool(g_anomaly), "insufficient_periods": bool(insufficient),
               "gap_pending": bool(pending), "period_gap": max(1, int(gap)),
               "gap_states": [str(x) for x in states], "confirmed_decline": bool(decline),
               "missing_fields": bool(missing)}
        if missing_equity:
            out["missing_parent_equity"] = True
        return out

    def _attach(out: dict[str, Any], oi: dict[str, Any], exp) -> dict[str, Any]:
        out["oracle_inputs"] = oi
        out["oracle_expected"] = {"status": exp.status, "reason": exp.reason}
        return out
    fields = {
        metric: (financial_fields.INTERNAL_FIELDS[metric],
                 financial_fields.METRIC_LABELS[metric])
        for metric in financial_fields.METRICS
    }

    if as_of is None and daily:
        as_of = daily[-1].date
    eligible = _fin_visible_by_period(fin, as_of)
    if len(eligible) < 2:
        oi = _oi(insufficient=True)
        exp = _exp(oi)
        return _attach({"passed": False, "status": exp.status, "reason": exp.reason,
                        "detail": "财务数据不足（按可见日截断）", "metrics": list(low_metrics),
                        "parts": {}, "streaks": {}}, oi, exp)
    latest, prev = eligible[-1], eligible[-2]
    # A股/港股缺财报权益字段：直接标记，不比较、不看异常/缺口。
    if area in ("cn", "hk") and "PB" in low_metrics and (
            getattr(prev, "equity", None) is None or getattr(latest, "equity", None) is None):
        _gap_early = _quarter_idx(latest.period) - _quarter_idx(prev.period)
        _missing_early = [d.isoformat() for d in fs_gaps.missing_quarter_ends(prev.period, latest.period)]
        _states_early = [str(((gap_results or {}).get(p) or {}).get("state") or "D") for p in _missing_early]
        oi = _oi(gap=_gap_early, states=_states_early, missing=True, missing_equity=True)
        exp = _exp(oi)
        return _attach({"passed": False, "status": exp.status, "reason": exp.reason,
                        "detail": calc_oracle.C5_REASON_MISSING_PARENT_EQUITY
                                  + "：条件5不计算、不比较、不通过",
                        "metrics": list(low_metrics),
                        "parts": {"PB": calc_oracle.C5_REASON_MISSING_PARENT_EQUITY},
                        "streaks": {"PB": 0}, "periods": [str(prev.period), str(latest.period)],
                        "interval_quarters": _gap_early, "missing_quarters": _missing_early,
                        "gap_states": _states_early,
                        "metric_pairs": {"PB": {
                            "prev": None if getattr(prev, "equity", None) is None else float(prev.equity),
                            "current": None if getattr(latest, "equity", None) is None else float(latest.equity)}},
                        "marker": ""}, oi, exp)
    _gap_all = _quarter_idx(latest.period) - _quarter_idx(prev.period)
    _missing_all = [d.isoformat() for d in fs_gaps.missing_quarter_ends(prev.period, latest.period)]
    _states_all = [str(((gap_results or {}).get(p) or {}).get("state") or "D") for p in _missing_all]
    anomalies = fs_gaps.detect_financial_anomalies(eligible)
    if latest.period in anomalies or prev.period in anomalies:
        oi = _oi(g_anomaly=True, gap=_gap_all, states=_states_all)
        exp = _exp(oi)
        return _attach({"passed": False, "status": exp.status, "reason": exp.reason,
                        "detail": f"{fs_gaps.DATA_ANOMALY_LABEL}：{anomalies.get(latest.period) or anomalies.get(prev.period)}；"
                                  f"相关报告期 {prev.period}→{latest.period} 不计算下降结论，先向理杏仁/指数公司核实",
                        "metrics": list(low_metrics), "parts": {}, "streaks": {},
                        "periods": [str(prev.period), str(latest.period)],
                        "interval_quarters": _gap_all, "missing_quarters": _missing_all,
                        "gap_states": _states_all,
                        "anomaly_periods": [str(x) for x in (latest.period, prev.period)
                                            if x in anomalies],
                        "marker": ""}, oi, exp)
    periods = [str(prev.period), str(latest.period)]
    gap = _quarter_idx(latest.period) - _quarter_idx(prev.period)
    missing = [d.isoformat() for d in fs_gaps.missing_quarter_ends(prev.period, latest.period)]
    base_out = {"metrics": list(low_metrics), "periods": periods,
                "interval_quarters": gap, "missing_quarters": missing, "marker": ""}
    if missing:
        base_out["gap_states"] = _states_all
    verification = None
    gap_c = False
    if missing:
        if gap > 4:
            oi = _oi(gap=gap, states=_states_all)
            exp = _exp(oi)
            return _attach({"passed": False, "status": exp.status, "reason": exp.reason,
                            "detail": (f"最新实际报告期 {latest.period} 与上一实际报告期 {prev.period} "
                                       f"间隔 {gap} 个季度，超过12个月不可比"), **base_out}, oi, exp)
        if gap_results is not None:
            resmap = gap_results
            states = [str((resmap.get(p) or {}).get("state") or "D") for p in missing]
            base_out["gap_states"] = states
            if any(s == "H" for s in states):
                oi = _oi(gap=gap, states=states)
                exp = _exp(oi)
                return _attach({"passed": False, "status": exp.status, "reason": exp.reason,
                                "detail": "半年报/年报等核心报告期缺失（理杏仁数据源层），不得跨期替代：" + ",".join(missing),
                                "gap_states": states, **base_out}, oi, exp)
            if any(s not in ("C", "E") for s in states):
                oi = _oi(gap=gap, states=states)
                exp = _exp(oi)
                return _attach({"passed": False, "status": exp.status, "reason": exp.reason,
                                "detail": f"缺季度 {','.join(missing)} 定向核查未确认；不得标未披露或跨期计算",
                                "gap_states": states, **base_out}, oi, exp)
            if any(s == "C" for s in states):
                # C：记录存在但字段缺失，不能冒充未披露/跨期；但可见端点已确认下降时优先否决。
                gap_c = True
                verification = {"verified": [], "results": resmap}
            else:
                verified = set(missing)
                # 取得核查证据；不重发网络请求
                verification = {"verified": sorted(verified), "results": resmap}
        else:
            if verify_missing is None:
                oi = _oi(gap=gap, states=["D"] * len(missing), pending=True)
                exp = _exp(oi)
                return _attach({"passed": False, "status": exp.status, "reason": exp.reason,
                                "detail": (f"最新实际报告期 {latest.period} 与上一实际报告期 {prev.period} "
                                           f"之间缺季度 {','.join(missing)}；未完成理杏仁定向核查"), **base_out}, oi, exp)
            try:
                got = verify_missing(missing)
                verified = set(got.get("verified") or []) if isinstance(got, dict) else set(got)
                verification = got if isinstance(got, dict) else None
            except Exception as e:  # noqa: BLE001
                verified = set()
                verification = {"unverified": [{"period": p, "reason": f"{type(e).__name__}:{e}"}
                                              for p in missing]}
            if not all(p in verified for p in missing):
                bad_verify = (verification or {}).get("unverified") or []
                oi = _oi(gap=gap, states=["D"] * len(missing))
                exp = _exp(oi)
                return _attach({"passed": False, "status": exp.status, "reason": exp.reason,
                                "detail": (f"最新实际报告期 {latest.period} 与上一实际报告期 {prev.period} "
                                           f"之间缺季度 {','.join(missing)}；理杏仁定向核查未确认未披露"),
                                "verification": bad_verify, **base_out}, oi, exp)
        if not gap_c:
            base_out["marker"] = fs_gaps.GAP_MARKER
            base_out["gap_states"] = [
                ("E" if p in verified else "D") for p in missing]
        base_out["verification"] = verification or {"verified": sorted(verified)}
    parts, streaks, bad, missing_fields = {}, {}, [], []
    missing_parent_equity = False
    metric_pairs: dict[str, dict[str, Any]] = {}
    for m in low_metrics:
        fld, label = fields[m]
        a, b = getattr(prev, fld, None), getattr(latest, fld, None)
        if a is None or b is None:
            metric_pairs[m] = {"prev": None if a is None else float(a),
                               "current": None if b is None else float(b)}
            missing_fields.append(m)
            if fld == "equity" and area in ("cn", "hk"):
                missing_parent_equity = True
                parts[m] = calc_oracle.C5_REASON_MISSING_PARENT_EQUITY
            else:
                parts[m] = f"{label}：缺数据"
            streaks[m] = 0
            continue
        metric_pairs[m] = {"prev": float(a), "current": float(b)}
        streaks[m] = _fin_streak(eligible, fld, daily, area=area) if not missing else 0
        chg = (b - a) / abs(a) * 100.0 if a != 0 else None
        if b <= a:
            bad.append(m)
            parts[m] = (f"{label}：{chg:+.2f}%" if chg is not None else f"{label}：未上升")
        else:
            parts[m] = f"{label}：{chg:+.2f}%" if chg is not None else f"{label}：上升（上期为0，%不适用）"
    if base_out["marker"]:
        detail = (f"{base_out['marker']}（最新报告期 {latest.period}；上一实际报告期 {prev.period}；"
                  f"间隔 {gap} 个季度；缺失季度：{'、'.join(missing)}）：" + "；".join(parts[m] for m in parts))
    else:
        detail = "；".join(f"{parts[m]}（连涨{streaks.get(m, 0)}季）" for m in parts)
    states_final = (list(base_out.get("gap_states") or [])
                    if missing else [])
    base_out["metric_pairs"] = metric_pairs
    oi = _oi(gap=gap, states=states_final, decline=bool(bad),
             missing=bool(missing_fields), missing_equity=missing_parent_equity)
    exp = _exp(oi)
    if exp.status == _co.STATUS_REJECTED:
        return _attach({"passed": False, "status": exp.status, "reason": exp.reason,
                        "detail": detail, "parts": parts, "streaks": streaks, **base_out}, oi, exp)
    if exp.reason == _co.C5_REASON_RECORD_UNUSABLE:
        return _attach({"passed": False, "status": exp.status, "reason": exp.reason,
                        "detail": "理杏仁有报告期记录但所需财务字段缺失/不可用（非未披露），不计算跨期：" + ",".join(missing),
                        "parts": parts, "streaks": streaks, **base_out}, oi, exp)
    if exp.reason in (_co.C5_REASON_FIELD_MISSING, _co.C5_REASON_MISSING_PARENT_EQUITY):
        return _attach({"passed": False, "status": exp.status, "reason": exp.reason,
                        "detail": detail, "parts": parts, "streaks": streaks, **base_out}, oi, exp)
    if exp.status == _co.STATUS_PASS:
        return _attach({"passed": True, "status": exp.status, "reason": exp.reason,
                        "detail": detail, "parts": parts, "streaks": streaks, **base_out}, oi, exp)
    # 生产状态与 oracle 不一致属于实现缺陷：fail-closed 为资料不全，不得放行。
    return _attach({"passed": False, "status": "unjudged", "reason": "oracle状态不一致",
                    "detail": f"生产={exp.status}/{exp.reason} 与冻结真值表不一致",
                    "parts": parts, "streaks": streaks, **base_out}, oi, exp)


def _gate_info(seq: list[float | None]) -> dict[str, Any]:
    return percentile.zone_gate_status(seq)


def _expanding_pcts(values: list[float]) -> list[float | None]:
    """单指数分位；排序键集中在 stats.percentile.valuation_key。"""
    s = [float(v) for v in values]
    for k, v in enumerate(s):
        if v != v:
            raise ValueError(f"序列第 {k} 个值是 NaN")
    return percentile.expanding_percentiles(s)


def _pcts(daily: list, key: str | None = None) -> tuple[
        dict[str, list[float | None]], dict[str, list[bool]], dict[str, float | None]]:
    from stats import market_data
    pcts, masks = market_data.cached(daily, key)
    current: dict[str, float | None] = {}
    for label in ("PE", "PB", "PS"):
        seq = pcts[label]
        current[label] = seq[-1] if seq else None
    return pcts, masks, current


# ---------------------------------------------------------------- ETF
def _is_listed_etf(row: dict[str, Any]) -> bool:
    """真的 ETF：在沪深交易所交易，且名称/类型是 ETF，不是 LOF/联接。

    ⚠️ 实测纠正：`exchange` 单独不够——LOF 也在 sh/sz 交易
    （如 160625「鹏华中证800证券保险指数型证券投资基金（LOF）」`exchange=sz`），
    只看 exchange 会把 LOF 错当 ETF。
    """
    ex = str(row.get("exchange") or "").lower()
    if ex not in PARAMS["etf_exchanges"]:
        return False
    name = str(row.get("name") or row.get("shortName") or "")
    if "联接" in name or "LOF" in name.upper():
        return False
    return ("ETF" in name.upper()) or ("交易型开放式" in name)


_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
       "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36")


def _http_text(url: str) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": _UA,
        "Referer": "https://fund.eastmoney.com/",
        "Accept-Language": "zh-CN,zh;q=0.9",
    })
    raw = urllib.request.urlopen(req, timeout=25).read()
    return raw.decode("utf-8", "replace")


def _parse_size_text(text: str) -> tuple[float | None, str | None]:
    """从基金页面解析规模（亿元）与日期；支持千分位、`<span>` 等标签。"""
    plain = re.sub(r"<[^>]+>", " ", text)
    pats = (
        r"净资产规模\s*[：:]\s*([\d,]+(?:\.\d+)?)\s*亿元\s*[（(]?\s*(?:截止至[：:])?\s*(\d{4}-\d{2}-\d{2})?",
        r"基金规模\s*[：:]?\s*([\d,]+(?:\.\d+)?)\s*亿元\s*[（(]?\s*(?:截止至[：:])?\s*(\d{4}-\d{2}-\d{2})?",
        r"规模\s*[：:]\s*([\d,]+(?:\.\d+)?)\s*亿元\s*[（(]?\s*(?:截止至[：:])?\s*(\d{4}-\d{2}-\d{2})?",
    )
    for pat in pats:
        m = re.search(pat, plain)
        if m:
            try:
                return float(m.group(1).replace(",", "")), (
                    m.group(2) if m.lastindex and m.lastindex >= 2 else None)
            except ValueError:
                pass
    return None, None


def _parse_fee_components(text: str) -> dict[str, float]:
    """解析实际年费率（百分数）：管理费/托管费/销售服务费/其他费用/税费。"""
    parts: dict[str, float] = {}
    for label in ("管理费率", "托管费率", "销售服务费率", "其他费用", "税费"):
        m = re.search(label + r"</th>\s*<td>\s*([\d.]+)\s*%", text)
        if m:
            parts[label] = float(m.group(1))
    return parts


def _fee_complete(rec: dict[str, Any]) -> bool:
    """管理费、托管费是 ETF 必备项；缺一即视为费率不可用。"""
    parts = rec.get("fee_parts") or {}
    return "管理费率" in parts and "托管费率" in parts


def _read_etf_cache(code: str, as_of: str | None = None) -> dict[str, Any] | None:
    p = ETF_CACHE_DIR / f"{code}.json"
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        saved = dt.datetime.fromisoformat(obj["saved"])
        rec = obj.get("data")
        if isinstance(rec, dict) and (dt.datetime.now() - saved).days <= 7:
            # 历史 as_of：本地 ETF 信息缓存里的费率没有生效日期，不能当作历史已知。
            if as_of:
                try:
                    _hist = dt.date.fromisoformat(str(as_of)[:10]) < dt.date.today()
                except ValueError:
                    _hist = False
                if _hist:
                    rec = dict(rec)
                    for k in ("fee", "fee_parts", "fee_source", "fee_complete",
                              "fee_date", "sales_fee"):
                        rec.pop(k, None)
                    rec["fee_complete"] = False
                    rec["fee_source"] = "historical-cache-undated-stripped"
            return rec
    except Exception:  # noqa: BLE001
        pass
    return None


def _write_etf_cache(code: str, rec: dict[str, Any]) -> None:
    if not (rec.get("size") is not None and rec.get("fee_complete")):
        return
    try:
        ETF_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        p = ETF_CACHE_DIR / f"{code}.json"
        p.write_text(json.dumps({"saved": dt.datetime.now().isoformat(),
                                 "data": rec}, ensure_ascii=False),
                     encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _previous_weekday(d: dt.date) -> dt.date:
    d -= dt.timedelta(days=1)
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


def _market_trading_dates(area: str, code: str, base: dt.date) -> list[dt.date]:
    """对应市场 <=base 的真实交易日序列（独立基准日历 + 该 code 缓存）。"""
    try:
        return etf_data.market_trading_dates(area, end=base, code=code or None)
    except Exception:  # noqa: BLE001
        return []


def _previous_trading_day(base: dt.date, dates: list[dt.date] | None = None) -> dt.date:
    """求 base 的上一交易日；无可用日频日历时退回上一自然工作日。

    · base 本身是交易日 → 取 < base 的最近交易日；
    · base 是周末/周中假期 → 取 <= base 的最近交易日。
    """
    ds = sorted({d for d in (dates or []) if d <= base})
    if ds:
        if ds[-1] == base:
            return ds[-2] if len(ds) >= 2 else _previous_weekday(base)
        return ds[-1]
    return _previous_weekday(base)


def _asof_ok(value: Any, as_of: str | None) -> bool:
    """R-05：有 as_of 时，只有可解析且 <= as_of 的数据日期才可采用。"""
    if not as_of:
        return True
    try:
        d = dt.date.fromisoformat(str(value or "")[:10])
        return d <= dt.date.fromisoformat(str(as_of)[:10])
    except ValueError:
        return False


def _fetch_fund_info(code: str, as_of: str | None = None, *,
                     area: str | None = None) -> dict[str, Any]:
    """v399：只抓取 ETF 实际费率分项，不取规模、不取实时价。

    历史 as_of 下当前页面没有生效日，不能把当前费率当历史已知；历史费用只认
    etf_data.fetch 的 as_of 截断结果。当前/自动目标才允许读页面费率缓存。
    """
    try:
        _asof_day = dt.date.fromisoformat(str(as_of)[:10]) if as_of else None
    except ValueError:
        _asof_day = None
    _market_area = area
    if not _market_area:
        if len(str(code)) == 6 and str(code).isdigit():
            _market_area = "cn"
        elif "." in str(code) or (str(code).isalpha() and str(code).isupper()):
            _market_area = "us"
        else:
            _market_area = etf_data._area_of_code(str(code))
    if _asof_day is not None:
        _latest_completed = _current_market_target(_market_area) or dt.date.today()
        _is_historical = _asof_day < _latest_completed
        if _is_historical and area is None:
            if any(a != _market_area and d == _asof_day for a, d in AREA_TARGETS.items()):
                _is_historical = False
        if _is_historical:
            return {"source": "historical-unavailable", "fee": None, "fee_parts": None,
                    "manage_fee": None, "custody_fee": None, "fee_source": "",
                    "fee_complete": False}
    cached = _read_etf_cache(code)
    fee_keys = ("source", "fee", "fee_parts", "fee_source", "fee_complete", "fee_date",
                "fee_checked_at", "manage_fee", "custody_fee", "sales_fee", "fee_note",
                "fee_missing_components", "tracking_error")
    if cached is not None:
        return {k: cached.get(k) for k in fee_keys if k in cached}
    rec: dict[str, Any] = {"source": "eastmoney"}
    try:
        jb_text = _retry(
            lambda: _http_text(f"https://fundf10.eastmoney.com/jbgk_{code}.html"),
            attempts=2, base_delay=0.5)
    except Exception:  # noqa: BLE001
        jb_text = ""
    if jb_text:
        fees = _parse_fee_components(jb_text)
        if fees and "管理费率" in fees and "托管费率" in fees:
            rec["fee_parts"] = fees
            rec["fee"] = round(sum(fees.values()), 4)
            rec["fee_source"] = "基金概况页实际分项"
            rec["fee_complete"] = True
    if not rec.get("fee_complete"):
        try:
            got = fund_enrich.fetch_fund(code)
            for k in fee_keys:
                if k == "source":
                    continue
                if got.get(k) is not None and k not in rec:
                    rec[k] = got[k]
        except Exception:  # noqa: BLE001
            pass
    sources = (
        f"https://fund.eastmoney.com/{code}.html",
        f"https://fund.eastmoney.com/f10/jbgk_{code}.html",
        f"https://fundf10.eastmoney.com/jjfl_{code}.html",
    )
    for url in sources:
        if rec.get("fee_complete"):
            break
        try:
            text = _retry(lambda u=url: _http_text(u), attempts=2, base_delay=0.5)
        except Exception:  # noqa: BLE001
            continue
        fees = _parse_fee_components(text)
        if fees and "管理费率" in fees and "托管费率" in fees:
            rec["fee_parts"] = fees
            rec["fee"] = round(sum(fees.values()), 4)
            rec["fee_complete"] = True
            rec["fee_source"] = "基金页面实际分项"
    try:
        _is_live = not as_of or dt.date.fromisoformat(str(as_of)[:10]) >= dt.date.today()
    except ValueError:
        _is_live = False
    if _is_live:
        _write_etf_cache(code, rec)
    return rec


def _call_fetch_fund_info(code: str, as_of: str,
                          area: str | None = None) -> dict[str, Any]:
    """调用 `_fetch_fund_info`，兼容只接收 code/as_of 的测试桩/旧调用方。"""
    import inspect
    try:
        sig = inspect.signature(_fetch_fund_info)
        accepts_asof = ("as_of" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()))
        accepts_area = ("area" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()))
    except (TypeError, ValueError):
        accepts_asof = False
        accepts_area = False
    if accepts_area:
        return _fetch_fund_info(code, as_of=as_of, area=area)
    if accepts_asof:
        return _fetch_fund_info(code, as_of=as_of)
    return _fetch_fund_info(code)


def _candidate_b_lookup(info: index_universe.IndexInfo, as_of: Any = None) -> dict[str, Any]:
    """v461：交易所目录 B 按可交易市场存放；港股相关指数还要查 A 股场内 B(cn)。"""
    try:
        import candidate_b
    except Exception:  # noqa: BLE001
        return {"available": False, "rows": [], "confirmed_empty": False}
    areas = [info.area]
    try:
        if info.area != "cn" and index_universe.is_hk_related(info):
            areas.append("cn")
    except Exception:  # noqa: BLE001
        pass
    out: dict[str, Any] = {"available": False, "rows": [], "confirmed_empty": False}
    for area in areas:
        try:
            cb = candidate_b.candidates(area, info.code, as_of=as_of)
        except Exception:  # noqa: BLE001
            continue
        if cb.get("available"):
            cb = {**cb, "source_area": area}
            if cb.get("rows") or cb.get("confirmed_empty"):
                return cb
            out = cb
    return out


def _set_candidate_b_meta(row: "Row", cb: dict[str, Any]) -> None:
    """记录候选 B 快照实际日期与回退标记（取到 T-1/T-2 不得冒充 T）。"""
    snap = str(cb.get("snapshot_as_of") or "")[:10]
    if snap:
        row.candidate_b_date = snap
        row.candidate_b_fallback = bool(cb.get("fallback"))
        row.candidate_b_fallback_label = str(cb.get("fallback_label") or ("T" if not cb.get("fallback") else ""))
        if row.candidate_b_fallback:
            _set_row_note(row, f"候选B快照实际日期 {snap}（{row.candidate_b_fallback_label}，"
                               f"目标 T={row.target_date or _cached_end_date_text(row.area)}）")
    elif cb.get("checked_window"):
        row.candidate_b_fallback_label = "未覆盖"


def _cached_end_date_text(area: str) -> str:
    try:
        if RUN_END is not None:
            return RUN_END.isoformat()
        raw = (os.environ.get(f"IIA_DATA_END_{area.upper()}")
               or os.environ.get("IIA_DATA_END") or "")
        if raw:
            return raw[:10]
        return etf_data.resolve_target_date(area, None).isoformat()
    except Exception:  # noqa: BLE001
        return ""


def _candidate_unverified_text(info: index_universe.IndexInfo, cb: dict[str, Any]) -> str:
    t = _cached_end_date_text(info.area) or "最新交易日"
    try:
        win = _vw.trading_window(info.area, dt.date.fromisoformat(t), code=info.code)
        win_txt = "/".join(d.isoformat() for d in win)
    except Exception:  # noqa: BLE001
        win_txt = t
    if cb.get("available"):
        checked = "、".join(cb.get("checked_snapshots") or []) or "无"
        return (f"资料不全：候选 A 未列出场内 ETF；独立候选 B 在 T/T-1/T-2 窗口 {win_txt} 内"
                f"已核对快照 {checked}，未覆盖该指数（无候选行也无明确查询结果），"
                f"不能确认是否无 ETF，目标 {t} 暂不判定")
    return (f"资料不全：候选 A 未列出场内 ETF；独立候选 B 在 T/T-1/T-2 窗口 {win_txt} 内"
            f"没有可用且快照哈希与可行性闸门一致的快照（仅检查 T/T-1/T-2，不向更早或未来借用），"
            f"无法确认目标 {t} 是否无 ETF")


def _humanize_fresh_reason(text: str) -> str:
    s = str(text or "").strip()
    if not s:
        return ""
    s = s.replace("ETF数据不完整或日期不符：", "")
    s = s.replace("trade_date=", "收盘价日期 ")
    s = s.replace("shares_date=", "正式份额日期 ")
    s = s.replace("nav_date=", "官方单位净值日期 ")
    s = s.replace("price_source=tencent_single_source（腾讯价格单源无硬决策权限）",
                  "收盘价仅腾讯日线单源（无硬决策权限）")
    return s


def _etf_failure_text(x: dict[str, Any]) -> str:
    detail = str(x.get("fresh_detail") or "").strip()
    if detail:
        return detail
    return _humanize_fresh_reason(str(x.get("fresh_reason") or x.get("verification_reason") or "")) \
        or "收盘价/份额/净值日期或交易数据未核实"


def _etf_unjudged_reason_text(unknown: list[dict[str, Any]], *, stale_only: bool) -> str:
    head = ("资料不全：ETF 收盘价/交易日期未能核实，暂无资料完整且达标的候选，暂时不能判定"
            if stale_only else
            "资料不全：ETF 候选的交易/份额/净值/规模资料不完整，暂无资料完整且达标的候选，暂时不能判定")
    parts = []
    for x in unknown[:3]:
        code = str(x.get("code") or "?")
        parts.append(f"{code}：{_etf_failure_text(x)}")
    if len(unknown) > 3:
        parts.append(f"另有 {len(unknown) - 3} 只候选同类未核实")
    if not parts:
        return head
    return head + "（" + "；".join(parts) + "）"


_ETF_DEEP_COPY_KEYS = (
    "shares", "shares_date", "shares_source", "shares_raw_unit", "shares_raw_value", "shares_raw_text",
    "trade_date", "close", "volume", "amount", "amount_avg_20d", "amount_window", "amount_avg_source",
    "trade_source", "price_source_url", "volume_check_calibration",
    "nav", "nav_date", "nav_source", "nav_raw_value", "nav_source_status", "nav_sources",
    "nav_observations", "nav_cross_checks", "nav_official", "nav_official_manager",
    "nav_official_access", "nav_official_evidence", "nav_official_evidence_sha256",
    "premium_pct", "premium_basis", "premium_reason", "nav_date_relation",
    "nav_lag_days", "nav_is_target_day", "manage_fee", "custody_fee", "sales_fee",
    "fee_date", "fee_complete", "fee_effective_date", "fee_history", "fee_source",
    "fee_snapshot_only", "size_yi", "size_exact_yi", "size_yuan", "size_source", "size_label",
    "fee", "fee_parts", "fee_checked_at", "fee_missing_components", "fee_note", "tracking_error",
    "price_authority_ok", "price_conflict", "volume_conflict", "nav_conflict",
    "price_check_status", "volume_check_status", "nav_source_status", "nav_source_error",
    "price_sources", "price_observations", "price_source_error", "shares_freshness", "nav_freshness",
    "evidence_grade", "legacy_cache_fallback", "legacy_fallback_fields",
    "data_fresh", "fresh_reason", "fresh_detail",
    "price_target_date", "price_actual_date", "price_fallback",
    "price_fallback_label", "price_fallback_reason", "price_fallback_source",
    "price_fallback_snapshot", "price_fallback_observed", "expected_trade_date", "tier",
)
_ETF_PROBE_CLEAR_KEYS = (
    "shares", "shares_date", "shares_source", "shares_raw_unit", "shares_raw_value", "shares_raw_text",
    "nav", "nav_date", "nav_source", "nav_raw_value", "nav_source_status", "size_yuan",
    "size", "size_exact_yi", "size_yi", "size_source", "size_probe", "size_probe_valid",
    "nav_official_access", "nav_official_evidence",
)


def _etf_tie_inputs(x: dict[str, Any]) -> dict[str, Any]:
    """同规模择优输入：综合年费率、折溢价绝对值、同一固定区间日均成交额。

    仅双方都完整可核实时才进入该步比较；不齐就跳过进入下一项，不把缺项当零。
    """
    from decimal import Decimal
    fee_s = None
    fee_ok = bool(x.get("fee_complete")) and x.get("fee") is not None \
        and not x.get("fee_missing_components")
    if fee_ok:
        try:
            d = Decimal(str(x.get("fee")))
            if d.is_finite():
                fee_s = str(d)
            else:
                fee_ok = False
        except Exception:  # noqa: BLE001
            fee_ok = False
    prem_s = None
    if x.get("premium_pct") is not None:
        try:
            d = abs(Decimal(str(x.get("premium_pct"))))
            if d.is_finite():
                prem_s = str(d)
        except Exception:  # noqa: BLE001
            prem_s = None
    amt_s = None
    if x.get("amount_avg_20d") is not None:
        try:
            d = Decimal(str(x.get("amount_avg_20d")))
            if d.is_finite():
                amt_s = str(d)
        except Exception:  # noqa: BLE001
            amt_s = None
    return {"fee_pct": fee_s, "fee_comparable": fee_ok,
            "premium_abs": prem_s, "premium_basis": str(x.get("premium_basis") or ""),
            "amount_avg_20d": amt_s,
            "shares_date": str(x.get("shares_date") or "")[:10],
            "nav_date": str(x.get("nav_date") or "")[:10],
            "trade_date": str(x.get("trade_date") or "")[:10]}


def _etf_tie_prefer(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """规模严格相同时返回 a 是否胜出。

    仅当双方份额/净值实际日期相同（同口径同日）才启动全序；异日数字相等不
    具有经济同规模意义，直接按基金代码兜底。关键费率缺失不跳项用后项定胜负；
    折溢价须同口径同日；成交额缺失/截止日不同不默认更差，只按代码兜底。
    """
    from decimal import Decimal
    ta, tb = _etf_tie_inputs(a), _etf_tie_inputs(b)
    code_cmp = str(a.get("code") or "") < str(b.get("code") or "")
    if not (ta["shares_date"] and ta["nav_date"]
            and ta["shares_date"] == tb["shares_date"]
            and ta["nav_date"] == tb["nav_date"]):
        return code_cmp
    if not (ta["fee_comparable"] and tb["fee_comparable"]):
        return code_cmp
    if ta["fee_comparable"] and tb["fee_comparable"]:
        da, db = Decimal(ta["fee_pct"]), Decimal(tb["fee_pct"])
        if da != db:
            return da < db
    if not (ta["trade_date"] and ta["trade_date"] == tb["trade_date"]
            and ta["nav_date"] == tb["nav_date"]
            and ta["premium_abs"] is not None and tb["premium_abs"] is not None):
        return code_cmp
    if (ta["premium_abs"] is not None and tb["premium_abs"] is not None
            and ta["premium_basis"] == tb["premium_basis"]):
        da, db = Decimal(ta["premium_abs"]), Decimal(tb["premium_abs"])
        if da != db:
            return da < db
    if not (ta["trade_date"] and ta["trade_date"] == tb["trade_date"]
            and ta["amount_avg_20d"] is not None and tb["amount_avg_20d"] is not None):
        return code_cmp
    if ta["amount_avg_20d"] is not None and tb["amount_avg_20d"] is not None:
        da, db = Decimal(ta["amount_avg_20d"]), Decimal(tb["amount_avg_20d"])
        if da != db:
            return da > db
    return code_cmp


def _etf_better(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """已核实合格候选间择优：未舍入规模严格最大者胜，规模相同才走同口径择优。"""
    from decimal import Decimal
    sa, sb = _etf_size_dec(a), _etf_size_dec(b)
    sa = sa if sa is not None else Decimal(0)
    sb = sb if sb is not None else Decimal(0)
    if sa != sb:
        return sa > sb
    return _etf_tie_prefer(a, b)


def _etf_same_size_dates(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """双方份额、净值实际日期均已核实且同口径同日。"""
    sa, sb = str(a.get("shares_date") or "")[:10], str(b.get("shares_date") or "")[:10]
    na, nb = str(a.get("nav_date") or "")[:10], str(b.get("nav_date") or "")[:10]
    return bool(sa and na and sa == sb and na == nb)


def _etf_unknown_is_threat(candidate: dict[str, Any], best: dict[str, Any]) -> bool:
    """未完成核验候选是否仍为“未证实最大”的威胁（与 calc_oracle 同口径）。"""
    cs, bs = _etf_size_dec(candidate), _etf_size_dec(best)
    if cs is None or bs is None:
        return True
    if cs < bs:
        return not _etf_same_size_dates(candidate, best)
    return True


def _etf_size_can_stop_lookup(candidate: dict[str, Any], best: dict[str, Any]) -> bool:
    """只允许“同口径同日、未舍入规模严格更小”的候选提前停止深查。

    严格更小意味着按规模主序不可能胜出；异日规模不具可比性，同规模仍可能靠
    费率/折溢价/成交额胜出，未知规模更必须继续查。
    """
    cs, bs = _etf_size_dec(candidate), _etf_size_dec(best)
    return bool(
        cs is not None and bs is not None and cs < bs
        and _etf_same_size_dates(candidate, best)
    )


def _size_unproven_note(n_threats: int, *, list_confirmed: bool) -> str:
    """入选但未能证明绝对最大时的简短提示，不列候选流水账。"""
    bits = []
    if not list_confirmed:
        bits.append("跟踪ETF名单未完全确认，可能还有未列出的合格候选")
    if n_threats:
        bits.append(f"另有 {n_threats} 只候选资料不全，可能规模更大或同规模更优")
    detail = "；".join(bits) or "存在未完成的候选核验"
    return f"{SIZE_MAX_UNPROVEN_LABEL}：{detail}。"


def _etf_size_probe_valid(rec: dict[str, Any], target: dt.date, info: index_universe.IndexInfo,
                          is_qdii: bool) -> bool:
    """可核实规模用于提前停止深查前，校验来源、窗口与冲突。"""
    probe = rec.get("size_probe") or {}
    if probe.get("conflict") or rec.get("size_yuan") is None:
        return False
    if probe.get("nav_authority") not in ("manager_official", "dual_third_party_match"):
        return False
    try:
        win = [d.isoformat() for d in _vw.trading_window(info.area, target, code=rec.get("code"))]
    except Exception:  # noqa: BLE001
        return False
    if not win:
        return False
    shares_date = str(rec.get("shares_date") or "")[:10]
    nav_date = str(rec.get("nav_date") or "")[:10]
    # 第 6 轮最终理解：正式份额与官方净值（境内/QDII 统一）均为 T/T-1/T-2。
    return (shares_date in win[:3] and bool(rec.get("shares_source"))
            and nav_date in win[:3])


def _etf_probe_size(rec: dict[str, Any]):
    if not rec.get("size_probe_valid"):
        return None
    return _etf_size_dec(rec)


def _etf_size_preflight(rec: dict[str, Any], as_of_str: str, info: index_universe.IndexInfo,
                        target: dt.date, is_qdii: bool) -> None:
    """只取规模（正式份额×官方净值），不做价格/费率/资格判定。"""
    code = str(rec.get("code") or "")
    if not (len(code) == 6 and code.isdigit()):
        return
    try:
        m = etf_data.fetch_size(code, as_of=as_of_str, is_qdii=is_qdii)
    except Exception as e:  # noqa: BLE001
        rec["size_probe_error"] = f"{type(e).__name__}: {e}"
        rec["size_probe_valid"] = False
        return
    rec["size_probe"] = dict(m.get("size_probe") or {})
    rec["size_probe_sources"] = {"shares_source": m.get("shares_source"),
                                 "nav_source": m.get("nav_source")}
    for k in ("shares", "shares_date", "shares_source", "shares_raw_unit", "shares_raw_value",
              "shares_raw_text", "nav", "nav_date", "nav_source", "nav_raw_value", "nav_source_status",
              "size", "size_yi", "size_exact_yi", "size_yuan", "size_source",
              "nav_official_access", "nav_official_evidence"):
        if k in m:
            rec[k] = m[k]
    if rec.get("size") is None and rec.get("size_yi") is not None:
        # 预取只算规模；兼容展示/审计所需 float size 与 size_yi 同值。
        rec["size"] = rec["size_yi"]
    rec["size_probe_valid"] = _etf_size_probe_valid(rec, target, info, is_qdii)


def _etf_deep_fetch(rec: dict[str, Any], as_of_str: str, info: index_universe.IndexInfo,
                    is_qdii: bool, *, force: bool = False) -> None:
    """对一个可能胜出的候选做完整资格核验；这是唯一会取价格/成交/费率的路径。"""
    code = str(rec.get("code") or "")
    for key in _ETF_PROBE_CLEAR_KEYS:
        rec.pop(key, None)
    try:
        try:
            m = etf_data.fetch(code, force=force, as_of=as_of_str, is_qdii=is_qdii)
        except Exception:  # noqa: BLE001 - 首次取数异常也强制重试一次
            m = etf_data.fetch(code, force=True, as_of=as_of_str, is_qdii=is_qdii)
        if not m.get("trade_date"):
            m = etf_data.fetch(code, force=True, as_of=as_of_str, is_qdii=is_qdii)
        for k in _ETF_DEEP_COPY_KEYS:
            if k in m:
                rec[k] = m[k]
        rec["size"] = m.get("size_yi")
        # 兼容旧 ETF 缓存：缺少精确值时从原始万份与 NAV 现场补算。
        if rec.get("size_yuan") is None and rec.get("shares_raw_value") and rec.get("nav"):
            try:
                from decimal import Decimal
                _sy = (Decimal(str(rec["shares_raw_value"])) * Decimal("10000")
                       * Decimal(str(rec["nav"])))
                if _sy.is_finite() and _sy > 0:
                    rec["size_yuan"] = str(_sy)
                    rec["size_exact_yi"] = str(_sy / Decimal("100000000"))
            except Exception:  # noqa: BLE001
                pass
    except Exception as e:  # noqa: BLE001
        rec["note"] = f"ETF数据取数失败：{type(e).__name__}: {e}"
    try:
        _d = dt.date.fromisoformat(str(as_of_str)[:10]) if as_of_str else None
        _live_now = (not as_of_str or _d >= dt.date.today()
                     or _d == _current_market_target(info.area))
    except ValueError:
        _live_now = False
    try:
        got = _retry(lambda c=code: _call_fetch_fund_info(c, as_of_str, info.area),
                     attempts=3, base_delay=0.6)
        if got.get("fee_complete") and _live_now:
            rec["fee_complete"] = True
            rec["fee_snapshot_only"] = True
            parts = got.get("fee_parts")
            used_parts = False
            if isinstance(parts, dict) and "管理费率" in parts and "托管费率" in parts:
                try:
                    _sum = sum(float(v) for v in parts.values() if v is not None)
                except (TypeError, ValueError):
                    _sum = None
                if _sum is not None:
                    try:
                        _alt = float(got["fee"]) if got.get("fee") is not None else None
                    except (TypeError, ValueError):
                        _alt = None
                    if _alt is not None and _alt > _sum:
                        _sum = _alt
                    rec["fee_parts"] = dict(parts)
                    rec["fee"] = round(_sum, 4)
                    rec["fee_source"] = got.get("fee_source") or "基金页面实际分项"
                    rec["fee_effective_date"] = None
                    used_parts = True
            if not used_parts and got.get("fee") is not None:
                try:
                    rec["fee"] = round(float(got["fee"]), 4)
                    rec["fee_source"] = got.get("fee_source") or "基金接口汇总"
                    rec["fee_effective_date"] = None
                    used_parts = True
                except (TypeError, ValueError):
                    pass
            if used_parts:
                rec["fee_date"] = got.get("fee_date") or got.get("date") or as_of_str
                rec["fee_checked_at"] = dt.datetime.now().isoformat(timespec="seconds")
        else:
            if got.get("fee_complete") and not _live_now:
                rec["fee_page_ignored_for_history"] = True
            if rec.get("fee_complete") is None:
                rec["fee_complete"] = False
            if (rec.get("fee") is None and not rec.get("fee_complete")
                    and got.get("fee") is not None):
                rec["fee"] = got.get("fee")
                rec["fee_source"] = "基金接口汇总（分项未解析）"
        if got.get("tracking_error"):
            rec["tracking_error"] = got.get("tracking_error")
        rec.pop("note", None)
    except Exception as e:  # noqa: BLE001
        rec["note"] = f"费率取数失败：{type(e).__name__}: {e}"
    try:
        _etf_fee_pct(rec)
    except Exception:  # noqa: BLE001
        pass
    rec["tier"] = etf_data.tier(rec)
    try:
        if _live_now:
            _write_etf_cache(code, rec)
    except Exception:  # noqa: BLE001
        pass


def _mark_etf_pruned(rec: dict[str, Any], best: dict[str, Any]) -> None:
    """规模较小而提前停止深查的候选：只记录停止查的原因，不写成合格或不合格。"""
    def _yuan(x: dict[str, Any]) -> str:
        if x.get("size_yuan") is not None:
            return str(x["size_yuan"])
        from decimal import Decimal
        v = _etf_size_dec(x)
        return str(v * Decimal("100000000")) if v is not None else ""

    rec["verification_state"] = "not_evaluated"
    rec["verification_reason"] = ETF_PRUNED_TEXT
    rec["verification_label"] = ETF_PRUNED_TEXT
    rec["pruned"] = True
    rec["not_evaluated"] = True
    rec["prune_basis"] = {
        "reason": "same_caliber_dates_size_strictly_smaller_than_qualified_best",
        "best_code": str(best.get("code") or ""),
        "best_size_yuan": _yuan(best),
        "candidate_size_yuan": _yuan(rec),
        "best_shares_date": str(best.get("shares_date") or "")[:10],
        "candidate_shares_date": str(rec.get("shares_date") or "")[:10],
        "best_nav_date": str(best.get("nav_date") or "")[:10],
        "candidate_nav_date": str(rec.get("nav_date") or "")[:10],
    }


def _etf_set_size_window_valid(rec: dict[str, Any], target: dt.date,
                               area: str) -> None:
    """标记规模所用份额/净值是否都在目标 T 的 T/T-1/T-2 内（统一口径）。"""
    try:
        win = [d.isoformat() for d in _vw.trading_window(area, target, code=rec.get("code"))]
    except Exception:  # noqa: BLE001
        win = []
    has_size = any(rec.get(k) is not None for k in ("size_yuan", "size_exact_yi", "size"))
    rec["size_window_valid"] = bool(
        win and has_size and rec.get("shares_date")
        and str(rec.get("shares_date"))[:10] in win
        and rec.get("nav_date")
        and str(rec.get("nav_date"))[:10] in win
        and rec.get("shares_source")
    )


def _etf_judge(info: index_universe.IndexInfo, ds: data_source.DataSource) -> dict[str, Any]:
    """条件2：生命周期先硬筛；只对可能成为最大/翻盘的候选做深层核验。"""
    r = _retry(lambda: ds.fetch_tracking_funds(info.code, area=info.area))
    if getattr(r, "degraded", False):
        return {"status": "unjudged", "reason": "tracking_degraded",
                "reason_text": ("资料不全：跟踪基金关系来自降级缓存（"
                                f"{getattr(r, 'reason', '') or '数据未更新'}），"
                                "不是最新交易日有效关系，不能判定 ETF"),
                "etf": None, "etfs": [],
                "note": f"跟踪基金关系来自降级缓存：{getattr(r, 'reason', '') or '数据未更新'}"}
    if not r.ok:
        if "暂无跟踪基金数据" in (r.reason or ""):
            a_rows = []
            a_confirmed_empty = True
        else:
            return {"status": "unjudged", "reason": f"跟踪基金取数失败：{r.reason or '未知'}",
                    "reason_text": (f"资料不全：跟踪基金取数失败（{r.reason or '无返回'}），"
                                    "无法确认场内 ETF"),
                    "etf": None, "etfs": []}
    else:
        a_rows = [x for x in (r.data or []) if isinstance(x, dict)]
        a_confirmed_empty = not any(_is_listed_etf(x) for x in a_rows)
    # A 源列表先按代码去重（同一代码只算一只）。
    etfs: list[dict[str, Any]] = []
    _seen: set[str] = set()
    for x in a_rows:
        if not _is_listed_etf(x):
            continue
        _c = str(x.get("stockCode") or x.get("code") or "").strip()
        if not _c or _c in _seen:
            continue
        _seen.add(_c)
        etfs.append(x)
    # v450 P1b：候选 B 独立源并集；B 不可用时 A 空不能判“无 ETF”。
    try:
        import candidate_b
        cb = _candidate_b_lookup(info, _cached_end(info).isoformat())
    except Exception:  # noqa: BLE001
        cb = {"available": False, "rows": [], "confirmed_empty": False}
    if cb.get("available"):
        for br in cb.get("rows") or []:
            code_b = str(br.get("stockCode") or "").strip()
            if code_b and code_b not in _seen:
                etfs.append(br)
                _seen.add(code_b)
    if not etfs:
        if (cb.get("available") and a_confirmed_empty
                and cb.get("historical_complete", True)
                and not cb.get("fallback")
                and cb.get("confirmed_empty")):
            return {"status": "reject", "reason": "no_etf_listed",
                    "etf": None, "etfs": [], "note": "候选 A+B 两个独立源均确认无场内 ETF"}
        return {"status": "unjudged", "reason": "candidate_unverified",
                "etf": None, "etfs": [],
                "note": "候选 A 空结果、候选 B 不可用/回退/未确认，或候选全集未确认；不得判无 ETF，只能资料不全"}
    target = _cached_end(info)
    as_of_str = str(target)
    try:
        import etf_lifecycle
    except Exception:  # noqa: BLE001
        etf_lifecycle = None
    list_confirmed = bool(
        cb.get("available") and cb.get("historical_complete", True)
        and not cb.get("fallback") and (cb.get("rows") or cb.get("confirmed_empty")))
    min_size = PARAMS["etf_size_min_yi"]
    all_recs: list[dict[str, Any]] = []
    alive: list[dict[str, Any]] = []
    lifecycle_recs: list[dict[str, Any]] = []
    for x in etfs:
        code = str(x.get("stockCode") or x.get("code") or "").strip()
        name = str(x.get("shortName") or x.get("name") or "")
        rec = {"code": code, "name": name,
               "full_name": str(x.get("name") or x.get("shortName") or ""),
               "exchange": str(x.get("exchange") or "").lower(),
               "size": None, "size_yi": None,
               "is_qdii": ("QDII" in (name + str(x.get("name") or "")).upper())}
        lc = (etf_lifecycle.lookup(code, as_of_str) if etf_lifecycle is not None
              else {"hard_disqualified": False, "state": "unknown", "status_text": "",
                    "evidence": []})
        rec["lifecycle_state"] = lc.get("state")
        rec["lifecycle_status_text"] = lc.get("status_text")
        rec["lifecycle_evidence"] = lc.get("evidence") or []
        if lc.get("hard_disqualified"):
            rec.update({
                "lifecycle_disqualified": True,
                "lifecycle_reject_reason_code": lc.get("reject_reason_code"),
                "lifecycle_reject_reason_text": lc.get("reject_reason_text"),
                "verification_state": "disqualified",
                "verification_reason": lc.get("reject_reason_text") or "已终止上市/清算",
                "oracle_other_checks": "fail",
                "oracle_size_yuan": None,
                "tier": "LC",
                "no_fetch_reason": "生命周期硬筛：官方确认终止上市/清算/停牌，不再补价格/净值/份额",
            })
            lifecycle_recs.append(rec)
        else:
            alive.append(rec)
        all_recs.append(rec)

    order: list[dict[str, Any]] = list(alive)
    deep: list[dict[str, Any]] = []
    if len(alive) > 1 and list_confirmed:
        for rec in alive:
            _etf_size_preflight(rec, as_of_str, info, target, bool(rec.get("is_qdii")))
        known = [r for r in alive if _etf_probe_size(r) is not None]
        known.sort(key=lambda r: (-_etf_probe_size(r), str(r.get("code") or "")))
        unknown = [r for r in alive if _etf_probe_size(r) is None]
        best: dict[str, Any] | None = None
        order = known + unknown
        for rec in order:
            ps = _etf_probe_size(rec)
            if best is not None and ps is not None and _etf_size_can_stop_lookup(rec, best):
                _mark_etf_pruned(rec, best)
                continue
            _etf_deep_fetch(rec, as_of_str, info, bool(rec.get("is_qdii")))
            _etf_set_size_window_valid(rec, target, info.area)
            deep.append(rec)
            st, why = _etf_verification(rec, min_size)
            rec["verification_state"] = st
            rec["verification_reason"] = why
            if st == "qualified" and (best is None or _etf_better(rec, best)):
                best = rec
    else:
        for rec in alive:
            _etf_deep_fetch(rec, as_of_str, info, bool(rec.get("is_qdii")))
            _etf_set_size_window_valid(rec, target, info.area)
            deep.append(rec)
    # 没有缓存不是“跳过”的理由：深查候选里规模仍缺失的，最多 3 轮定向重取。
    for _round in range(3):
        missing = [r for r in deep
                   if r.get("size") is None and r.get("size_yuan") is None
                   and r.get("size_exact_yi") is None
                   and len(str(r.get("code") or "")) == 6 and str(r.get("code") or "").isdigit()]
        if not missing:
            break
        if _round:
            import time as _time
            _time.sleep(0.5 * _round)
        for rec in missing:
            _etf_deep_fetch(rec, as_of_str, info, bool(rec.get("is_qdii")), force=True)
            _etf_set_size_window_valid(rec, target, info.area)
            rec["size_retry_rounds"] = _round + 1
    decision_input = [r for r in all_recs if not r.get("pruned")]
    res = _decide_etf(decision_input, list_confirmed=list_confirmed)
    res["etfs"] = all_recs
    pruned = [r for r in all_recs if r.get("pruned")]
    res["pruned_candidates"] = [str(r.get("code") or "") for r in pruned]
    res["pruned_count"] = len(pruned)
    res["list_confirmed"] = list_confirmed
    if res.get("status") == "pass" and pruned:
        # 对外只保留统一短句；其他被跳过候选不列名称、不展示内部状态码。
        res["note"] = ((res.get("note") or "") + "；" if res.get("note") else "") + ETF_PRUNED_TEXT
    return res


SIZE_MAX_UNPROVEN_LABEL = "未证实为该指数规模最大的合格 ETF"


def _etf_size_dec(x: dict[str, Any]):
    """未舍入规模（亿元）的 Decimal；用于门槛/排序/并列判断。"""
    try:
        from decimal import Decimal
        if x.get("size_yuan") is not None:
            return Decimal(str(x["size_yuan"])) / Decimal("100000000")
        if x.get("size_exact_yi") is not None:
            return Decimal(str(x["size_exact_yi"]))
        if x.get("size") is not None:
            return Decimal(str(x["size"]))
    except Exception:  # noqa: BLE001
        return None
    return None


def _etf_verification(x: dict[str, Any], min_size: float) -> tuple[str, str]:
    """返回(qualified/disqualified/unknown, 原因)；unknown=资料不全，不能当不合格。"""
    from decimal import Decimal
    if x.get("lifecycle_disqualified"):
        return "disqualified", str(x.get("verification_reason")
                                   or x.get("lifecycle_reject_reason_text")
                                   or "已终止上市/清算")
    fresh = (x.get("data_fresh") is True
             and not str(x.get("fresh_reason") or "").strip()
             and str(x.get("trade_date") or "").strip()
             and str(x.get("nav_date") or "").strip()
             and str(x.get("shares_date") or "").strip())
    # 明确否决优先：规模所用份额/净值都在 T/T-1/T-2 窗口内、且规模≤2亿元时，
    # 即使价量/费率等其它硬条件未核实，也直接不合格；旧日期规模不算硬失败。
    size = x.get("size")
    has_size = not (size is None and x.get("size_exact_yi") is None
                    and x.get("size_yuan") is None)
    sz = _etf_size_dec(x) if has_size else None
    _size_window_valid = x.get("size_window_valid")
    if _size_window_valid is None:
        _size_window_valid = fresh
    if has_size and sz is not None and _size_window_valid and sz <= Decimal(str(min_size)):
        return "disqualified", "规模≤2亿元"
    # 规模缺失与日期未核实同属资料不全时，按新鲜度归类；与 oracle 路径的
    # “先判未核实，再判规模未取到”保持同一优先级。
    if not fresh:
        return "unknown", "日期或交易数据未核实"
    if not has_size:
        return "unknown", "规模未取到"
    if sz is None:
        return "unknown", "规模不是有效数值"
    tier = str(x.get("tier") or "")
    if sz <= Decimal(str(min_size)) or tier == "L3":
        return "disqualified", "规模≤2亿元"
    if tier == "L2":
        return "disqualified", "官方净值折溢价绝对值超过5%"
    if tier == "L1":
        return "disqualified", "停牌/无成交"
    if tier == "L4":
        return "qualified", ""
    return "unknown", f"仍有未完成核验项（tier={tier or '缺失'}）"


def _decide_etf(etfs: list[dict[str, Any]], *,
                list_confirmed: bool = True) -> dict[str, Any]:
    """选 ETF：在资料完整且全部硬条件通过的候选中选规模最大者。

    不能证明它是全部合格 ETF 中规模最大时仍入选，但必须标记；不因资料不全候选阻断
    已能选出的合格 ETF。没有任何合格候选时，资料不全记未判定（对外可显示资料不全）；
    只有名单经两源确认完整且全部明确不合格才否决，名单不完整一律资料不全。
    """
    min_size = PARAMS["etf_size_min_yi"]
    if not etfs:
        return {"status": "unjudged", "reason": "size_fetch_failed", "etf": None, "etfs": [],
                "reason_text": ("资料不全：跟踪基金关系未返回可用的场内 ETF 候选"
                                "（候选 A/B 均无可用候选行），无法判定"),
                "note": "没有有效场内 ETF 候选"}
    # v448：真实候选具备原始万份份额时，最终阈值/最大候选/同规模威胁/终态全部由
    # 独立 calc_oracle 真值表给出；旧测试夹具（仅有已舍入 size_yuan）走兼容路径。
    # 不能把“同时有 nav”作为进入 oracle 路径的条件：目标日官方净值缺失时候选
    # 仍带有真实 shares_raw_value，必须由 oracle 以 unknown/未判定处理并写出
    # oracle 证据（否则会落入 legacy 路径、etf_decision.oracle 为 null，独立审计
    # oracle.etf_full 失败）。
    if any(x.get("shares_raw_value") is not None or x.get("shares_raw_text") is not None
           or x.get("lifecycle_disqualified") is True for x in etfs):
        return _decide_etf_oracle(etfs, min_size, list_confirmed=list_confirmed)
    return _decide_etf_legacy(etfs, min_size, list_confirmed=list_confirmed)


def _decide_etf_oracle(etfs: list[dict[str, Any]],
                       min_size: float, *,
                       list_confirmed: bool = True) -> dict[str, Any]:
    import calc_oracle as _co
    if str(min_size) not in ("2", "2.0"):
        raise RuntimeError(f"ETF 规模门槛与冻结 oracle 不一致：{min_size!r} != 2亿")
    cands: list[dict[str, Any]] = []
    by_code: dict[str, dict[str, Any]] = {}
    for x in etfs:
        code = str(x.get("code") or "")
        fresh = (x.get("data_fresh") is True
                 and not str(x.get("fresh_reason") or "").strip()
                 and str(x.get("trade_date") or "").strip()
                 and str(x.get("nav_date") or "").strip()
                 and str(x.get("shares_date") or "").strip())
        tier = str(x.get("tier") or "")
        if x.get("lifecycle_disqualified"):
            other = "fail"
        elif not fresh:
            other = "unknown"
        elif tier in ("L1", "L2"):
            other = "fail"
        elif tier in ("L3", "L4"):
            other = "pass"       # 规模门槛由 oracle 从原始份额/NAV 独立算，不信任 tier=L3
        else:
            other = "unknown"
        raw = x.get("shares_raw_text")
        if raw is None:
            raw = x.get("shares_raw_value")
            if isinstance(raw, float):
                raw = str(raw)
        nav = x.get("nav_raw_value")
        if nav is None:
            nav = x.get("nav")
            if isinstance(nav, float):
                nav = str(nav)
        cands.append({"code": code, "raw_wan": raw, "nav": nav, "other_checks": other,
                      "size_window_valid": bool(x.get("size_window_valid", True)),
                      **_etf_tie_inputs(x)})
        by_code[code] = x
    try:
        dec = _co.decide_etf(cands, list_confirmed=list_confirmed)
    except Exception as exc:  # noqa: BLE001 - 原始输入不合法：fail-closed 资料不全
        for x in etfs:
            x["verification_state"] = "unknown"
            x["verification_reason"] = f"oracle输入无效：{type(exc).__name__}"
        return {"status": "unjudged", "reason": "etf_data_incomplete", "etf": etfs[0],
                "etfs": etfs, "qualified_candidates": [], "unknown_candidates": [],
                "size_max_proven": False, "size_max_label": "",
                "reason_text": (f"资料不全：ETF 原始份额/净值输入无法由独立 oracle "
                                f"安全解释（{type(exc).__name__}），不判定"),
                "note": f"资料不全：ETF 输入无法由独立 oracle 安全解释（{type(exc).__name__}）"}
    for c in cands:
        x = by_code[c["code"]]
        state, size = _co.classify_etf_candidate(c["raw_wan"], c["nav"],
                                                 other_checks=c["other_checks"])
        tier = str(x.get("tier") or "")
        if state == "qualified":
            why = ""
        elif state == "disqualified":
            if x.get("lifecycle_disqualified"):
                why = str(x.get("verification_reason")
                          or x.get("lifecycle_reject_reason_text") or "已终止上市/清算")
            elif c["other_checks"] == "fail" and tier == "L2":
                why = "官方净值折溢价绝对值超过5%"
            elif c["other_checks"] == "fail" and tier == "L1":
                why = "停牌/无成交"
            elif size is not None and not _co.etf_size_passes_min(size):
                why = "规模≤2亿元"
            else:
                why = "不满足硬条件"
        else:
            if not (x.get("data_fresh") is True and not str(x.get("fresh_reason") or "").strip()
                    and str(x.get("trade_date") or "").strip()
                    and str(x.get("nav_date") or "").strip()
                    and str(x.get("shares_date") or "").strip()):
                why = "日期或交易数据未核实"
            elif size is None and (c["raw_wan"] is None or c["nav"] is None):
                why = "规模未取到"
            elif size is None:
                why = "规模不是有效数值"
            else:
                why = f"仍有未完成核验项（tier={tier or '缺失'}）"
        x["verification_state"] = state
        x["verification_reason"] = why
        x["oracle_other_checks"] = c["other_checks"]
        x["oracle_size_yuan"] = str(size) if size is not None else None
    if dec.status == _co.STATUS_PASS:
        best = by_code[dec.selected_code]
        best_sz = dec.size_yuan
        threats = [by_code[c] for c in dec.threats]
        proven = dec.size_max_proven
        note = ""
        if not proven:
            note = _size_unproven_note(len(threats), list_confirmed=list_confirmed)
        return {"status": "pass", "reason": "", "etf": best, "etfs": etfs,
                "qualified_candidates": list(dec.qualified_codes),
                "unknown_candidates": list(dec.unknown_codes),
                "size_max_proven": proven,
                "size_max_label": "" if proven else SIZE_MAX_UNPROVEN_LABEL,
                "note": note or "已核实合格候选中规模最大；全部有效候选口径下为最大",
                "oracle": {"decision": dec.status, "reason": dec.reason,
                           "selected_code": dec.selected_code,
                           "size_yuan": str(best_sz) if best_sz is not None else None,
                           "threats": list(dec.threats)}}
    if dec.status == _co.STATUS_UNJUDGED:
        if dec.reason == _co.ETF_UNJUDGED_LIST_UNCONFIRMED:
            return {"status": "unjudged", "reason": ETF_UNJUDGED_LIST_UNCONFIRMED,
                    "reason_text": ("资料不全：跟踪ETF名单未完全确认，已有候选均不满足硬条件，"
                                    "不能排除还有未列出的合格ETF，暂不否决"),
                    "etf": None, "etfs": etfs,
                    "qualified_candidates": [], "unknown_candidates": [],
                    "size_max_proven": False, "size_max_label": "",
                    "note": ("资料不全：跟踪ETF名单未完全确认，已有候选均不满足硬条件；"
                             "不据此否决"),
                    "oracle": {"decision": dec.status, "reason": dec.reason,
                               "selected_code": None, "threats": []}}
        unknown = [x for x in etfs if x.get("verification_state") == "unknown"]
        stale_only = all((("日期" in str(x.get("verification_reason") or ""))
                          or ("未核实" in str(x.get("verification_reason") or "")))
                         for x in unknown)
        first_why = _etf_failure_text(unknown[0]) if unknown else ""
        reason = "etf_data_incomplete"
        if stale_only:
            reason = "etf_price_stale"
        return {"status": "unjudged", "reason": reason,
                "reason_text": _etf_unjudged_reason_text(unknown, stale_only=stale_only),
                "etf": unknown[0] if unknown else None, "etfs": etfs,
                "qualified_candidates": list(dec.qualified_codes),
                "unknown_candidates": list(dec.unknown_codes),
                "size_max_proven": False, "size_max_label": "",
                "note": (f"资料不全：没有资料完整且全部达标的 ETF；"
                         f"{len(unknown)} 只候选资料不全，暂时不能判定"
                         + (f"；首因：{first_why}" if first_why else "")),
                "oracle": {"decision": dec.status, "reason": dec.reason,
                           "selected_code": dec.selected_code, "threats": []}}
    # 全部明确不合格：有生命周期硬事实时以它为主因（无合格ETF，不是资料不全）。
    disq = [x for x in etfs if x.get("verification_state") == "disqualified"]
    life = [x for x in disq if x.get("lifecycle_disqualified")]
    if life:
        best = sorted(life, key=lambda x: str(x.get("code") or ""))[0]
        reason = str(best.get("lifecycle_reject_reason_code") or "etf_terminated_liquidated")
        why = str(best.get("lifecycle_reject_reason_text") or "无合格ETF：候选ETF已终止上市/清算")
        return {"status": "reject", "reason": reason, "etf": best, "etfs": etfs,
                "reason_text": why,
                "qualified_candidates": [], "unknown_candidates": [],
                "size_max_proven": False, "size_max_label": "",
                "note": why,
                "oracle": {"decision": dec.status, "reason": dec.reason,
                           "selected_code": None, "threats": []}}
    def _sz(x: dict[str, Any]):
        try:
            from decimal import Decimal
            v = x.get("oracle_size_yuan")
            return Decimal(str(v)) if v is not None else None
        except Exception:  # noqa: BLE001
            return None
    best = sorted(disq, key=lambda x: (-(_sz(x) if _sz(x) is not None else 0),
                                        str(x.get("code") or "")))[0]
    tier = str(best.get("tier") or "")
    if tier == "L2":
        reason, why = "etf_premium_over_5", "官方净值折溢价绝对值超过5%"
    elif tier == "L1":
        reason, why = "etf_not_tradable", "停牌/无成交"
    else:
        reason, why = "size_below_2yi", "规模最大ETF的基金净资产规模（估算）≤2亿元"
    return {"status": "reject", "reason": reason, "etf": best, "etfs": etfs,
            "qualified_candidates": [], "unknown_candidates": [],
            "size_max_proven": False, "size_max_label": "",
            "note": "资料完整，但所有候选均不满足硬条件：" + why,
            "oracle": {"decision": dec.status, "reason": dec.reason,
                       "selected_code": None, "threats": []}}


def _decide_etf_legacy(etfs: list[dict[str, Any]],
                       min_size: float, *,
                       list_confirmed: bool = True) -> dict[str, Any]:
    qualified: list[dict] = []
    disqualified: list[dict] = []
    unknown: list[dict] = []
    for x in etfs:
        state, why = _etf_verification(x, min_size)
        x["verification_state"] = state
        x["verification_reason"] = why
        {"qualified": qualified, "disqualified": disqualified, "unknown": unknown}[state].append(x)
    if qualified:
        best = qualified[0]
        for x in qualified[1:]:
            if _etf_better(x, best):
                best = x
        best_sz = _etf_size_dec(best) or 0
        threats = []
        for x in unknown:
            # 同规模未知候选可能靠费率/折溢价/成交额胜出；异日数字更小也不可比。
            # 只有同口径同日、未舍入规模严格更小才不再是威胁。
            if _etf_unknown_is_threat(x, best):
                threats.append(x)
        proven = list_confirmed and not threats
        note = ""
        if not proven:
            note = _size_unproven_note(len(threats), list_confirmed=list_confirmed)
        return {"status": "pass", "reason": "", "etf": best, "etfs": etfs,
                "qualified_candidates": [x.get("code") for x in qualified],
                "unknown_candidates": [x.get("code") for x in unknown],
                "size_max_proven": proven,
                "size_max_label": "" if proven else SIZE_MAX_UNPROVEN_LABEL,
                "note": note or "已核实合格候选中规模最大；全部有效候选口径下为最大"}
    if unknown:
        stale_only = all((("日期" in str(x.get("verification_reason") or ""))
                          or ("未核实" in str(x.get("verification_reason") or "")))
                         for x in unknown)
        first_why = _etf_failure_text(unknown[0])
        return {"status": "unjudged",
                **({"reason": "etf_price_stale"} if stale_only else {"reason": "etf_data_incomplete"}),
                "reason_text": _etf_unjudged_reason_text(unknown, stale_only=stale_only),
                "etf": unknown[0], "etfs": etfs,
                "qualified_candidates": [], "unknown_candidates": [x.get("code") for x in unknown],
                "size_max_proven": False, "size_max_label": "",
                "note": (f"资料不全：没有资料完整且全部达标的 ETF；"
                         f"{len(unknown)} 只候选资料不全，暂时不能判定"
                         + (f"；首因：{first_why}" if first_why else ""))}
    if not list_confirmed:
        return {"status": "unjudged", "reason": ETF_UNJUDGED_LIST_UNCONFIRMED,
                "reason_text": ("资料不全：跟踪ETF名单未完全确认，已有候选均不满足硬条件，"
                                "不能排除还有未列出的合格ETF，暂不否决"),
                "etf": None, "etfs": etfs,
                "qualified_candidates": [], "unknown_candidates": [],
                "size_max_proven": False, "size_max_label": "",
                "note": ("资料不全：跟踪ETF名单未完全确认，已有候选均不满足硬条件；"
                         "不据此否决")}
    # 全部明确不合格：生命周期硬事实优先。
    life = [x for x in disqualified if x.get("lifecycle_disqualified")]
    if life:
        best = sorted(life, key=lambda x: str(x.get("code") or ""))[0]
        reason = str(best.get("lifecycle_reject_reason_code") or "etf_terminated_liquidated")
        why = str(best.get("lifecycle_reject_reason_text") or "无合格ETF：候选ETF已终止上市/清算")
        return {"status": "reject", "reason": reason, "etf": best, "etfs": etfs,
                "reason_text": why,
                "qualified_candidates": [], "unknown_candidates": [],
                "size_max_proven": False, "size_max_label": "",
                "note": why}
    # 全部明确不合格：以规模最大的已核实不合格候选给出主因
    best = sorted(disqualified, key=lambda x: (-(_etf_size_dec(x) or 0),
                                              str(x.get("code") or "")))[0]
    tier = str(best.get("tier") or "")
    if tier == "L2":
        reason, why = "etf_premium_over_5", "官方净值折溢价绝对值超过5%"
    elif tier == "L1":
        reason, why = "etf_not_tradable", "停牌/无成交"
    else:
        reason, why = "size_below_2yi", "规模最大ETF的基金净资产规模（估算）≤2亿元"
    return {"status": "reject", "reason": reason, "etf": best, "etfs": etfs,
            "qualified_candidates": [], "unknown_candidates": [],
            "size_max_proven": False, "size_max_label": "",
            "note": "资料完整，但所有候选均不满足硬条件：" + why}


def _date(s: Any) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def _set_row_note(row: "Row", text: str) -> None:
    """设置说明；已有估值回退说明时保留在前，避免后续分支覆盖。"""
    base = row.fallback_note or ""
    if base and text and base not in text:
        row.note = f"{base}；{text}"
    else:
        row.note = text or base


# ---------------------------------------------------------------- 单指数
@dataclass
class Row:
    area: str
    code: str
    name: str
    status: str = "unjudged"          # selected / rejected / unjudged / size_unknown
    fail_reason: str = ""
    fail_reason_code: str = ""        # 内部归类码（仅审计/排障用，不当作对外原因展示）
    note: str = ""
    current_pcts: dict[str, float | None] = field(default_factory=dict)
    current_values: dict[str, float | None] = field(default_factory=dict)
    data_end: str = ""                    # 实际最后交易日；不是运行日
    target_date: str = ""                 # 最新交易日 T（该市场日历最近交易日；历史模式为指定历史交易日）
    valuation_window: list[str] = field(default_factory=list)  # [T, T-1, T-2]
    # 每指标实际采用日期/值/分位与回退标记：非 T 取值必须标 T-1回退/T-2回退；
    # 窗口内无有效值标 EMPTY_REASON（T/T-1/T-2均无有效数据）。
    metric_dates: dict[str, str | None] = field(default_factory=dict)
    metric_fallback: dict[str, bool] = field(default_factory=dict)
    metric_fallback_reason: dict[str, str] = field(default_factory=dict)
    metric_detail: dict[str, Any] = field(default_factory=dict)
    fallback_note: str = ""
    financial_as_of: str = ""             # C5 财务可见日（与采用数据日期一致）
    low_metrics: list[str] = field(default_factory=list)
    c4_metrics: list[str] = field(default_factory=list)
    c5_metrics: list[str] = field(default_factory=list)
    c4: dict[str, Any] = field(default_factory=dict)
    c5: dict[str, Any] = field(default_factory=dict)
    c6: dict[str, Any] = field(default_factory=dict)
    gate: dict[str, Any] = field(default_factory=dict)
    etf: dict[str, Any] | None = None
    etfs: list[dict[str, Any]] = field(default_factory=list)
    etf_decision: dict[str, Any] | None = None
    size_max_proven: bool = False
    size_max_label: str = ""
    candidate_source_status: str = ""
    candidate_unverified: bool = False
    candidate_historical_pit_complete: bool = True
    candidate_b_date: str = ""          # 实际采用的候选 B 快照日期
    candidate_b_fallback: bool = False
    candidate_b_fallback_label: str = ""
    a_speed: float = 0.0                 # 入选清单排序用；不展示计算过程
    # v446/v449：仅用于冻结的独立 oracle 输入快照（写入独立 .json.gz，不进 results.json）。
    oracle_inputs: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _true_median_stat(r: Row) -> float:
    """当前低区：样本真实收益中位（扣费后），逐块按 N 折成每季后平均。"""
    vals: list[float] = []
    for m in r.low_metrics:
        c = (r.c4 or {}).get(m) or {}
        qs = {q.get("quarter"): q for q in (c.get("quarters") or [])}
        for n in (c.get("best_pair") or []):
            q = qs.get(n)
            if not q:
                continue
            tm = q.get("true_median_net")
            if tm is None:
                continue
            base = 1.0 + float(tm)
            if base > 0:
                vals.append(base ** (1.0 / n) - 1.0)
    return sum(vals) / len(vals) if vals else 0.0


def _a_speed(r: Row) -> float:
    """A = 每季净期望均值与样本真实收益中位的等权平均。

    净期望均值：C 的每季净期望均值，按 2/3 个指标、N/N+1 全部等权；
    真实中位：C 的样本真实收益中位（扣费后），逐块折季后平均。
    不含净期望中位、H、胜率、规模/费率。
    """
    cmean, _ = _speed_stats(r, "c4")
    return (cmean + _true_median_stat(r)) / 2.0


def _speed_stats(r: Row, source: str) -> tuple[float, float]:
    """当前/历史低区：只取低估值指标，实际 N/N+1，每季净期望的均值、中位。"""
    means: list[float] = []
    meds: list[float] = []
    for m in r.low_metrics:
        c = (getattr(r, source) or {}).get(m) or {}
        pair = c.get("best_pair") or []
        qs = {q.get("quarter"): q for q in (c.get("quarters") or [])}
        for n in pair:
            q = qs.get(n)
            if not q:
                continue
            for key, out in (("ev_mean_net", means), ("ev_med_net", meds)):
                ev = q.get(key)
                if ev is None:
                    continue
                base = 1.0 + float(ev)
                if base > 0:
                    out.append(base ** (1.0 / n) - 1.0)
    return (sum(means) / len(means) if means else 0.0,
            sum(meds) / len(meds) if meds else 0.0)


def _pct2(x: float) -> str:
    d = Decimal(str(x * 100.0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{d:+.2f}%"


def _hist_note(cmean: float, cmed: float, hmean: float, hmed: float) -> str:
    """仅展示用的历史佐证，不参与 A，不影响排序。"""
    if hmean > cmean * 2 and hmed > cmed * 2:
        return "历史远强"
    if hmean > cmean and hmed > cmed:
        return "历史更强"
    if cmean > hmean and cmed > hmed:
        if cmean > hmean * 1.3 and cmed > hmed * 1.3:
            return "当下更强"
    return "一致"


def _load_holdings() -> dict[str, dict]:
    """本地持仓配置：仓库根目录 holdings.json。文件不入库。"""
    f = pathlib.Path(__file__).resolve().parent / "holdings.json"
    try:
        data = json.loads(f.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    if isinstance(data, dict):
        data = data.get("holdings") or []
    out: dict[str, dict] = {}
    for x in data if isinstance(data, list) else []:
        if isinstance(x, dict) and x.get("code"):
            out[str(x["code"])] = x
    return out


def _load_previous_snapshot(out_dir: pathlib.Path) -> tuple[str, list[Row]]:
    """读取当前输出目录之前最近一次 results.json；没有则返回 ("", [])。"""
    parent = out_dir.parent
    if not parent.is_dir():
        return "", []
    import re as _re
    dirs = sorted((d for d in parent.iterdir()
                   if d.is_dir() and _re.fullmatch(r"\d{8}", d.name)),
                  key=lambda d: d.name, reverse=True)
    for d in dirs:
        if d.name >= out_dir.name:
            continue
        f = d / "results.json"
        if not f.is_file():
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        fields = Row.__dataclass_fields__
        rows = [Row(**{k: v for k, v in x.items() if k in fields})
                for x in data.get("rows") or [] if isinstance(x, dict)]
        if rows:
            return str(data.get("counts", {}).get("data_cutoff") or d.name), rows
    return "", []


def _constituent_set(code: str, area: str = "cn") -> tuple[set[str], str]:
    """只读本地成分缓存；报告生成阶段禁止联网。"""
    try:
        cached = data_source._read_cache("constituents", area, code, ttl=float("inf"))
        rows = (cached or {}).get("data") if isinstance(cached, dict) else cached
        if not rows:
            return set(), "本地无成分缓存（报告不联网）"
        return {str(x.get("stockCode")) for x in rows
                if isinstance(x, dict) and x.get("stockCode")}, ""
    except Exception as e:  # noqa: BLE001
        return set(), f"{type(e).__name__}：{e}"


def _fmt_money(x: float | None) -> str:
    return "—" if x is None else f"{x:,.2f}"


def _report_path(out_dir: pathlib.Path, date: str | None = None) -> pathlib.Path:
    d = date or dt.date.today().isoformat()
    return out_dir / f"选指报告_{d}.html"


def _atomic_write_text(path: pathlib.Path, text: str, encoding: str = "utf-8") -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding=encoding)
    tmp.replace(path)


def _fetch_start(info: index_universe.IndexInfo) -> dt.date:
    """从指数上市日开始取数，避免为“上市前”白建 10 年分片。

    上市日缺失/异常时退回 2000-01-01（宁可多取，不误删历史）。
    数据层按 ≤10 年切片；2022 年上市的指数从 2000 取要 3 片，从上市日取只要 1 片。
    """
    raw = str(getattr(info, "launch_date", "") or "")[:10]
    try:
        d = dt.date.fromisoformat(raw)
    except ValueError:
        return dt.date(2000, 1, 1)
    return max(d, dt.date(2000, 1, 1))


RUN_END: dt.date | None = None
#: S1：本次 main 入口经 live probe/数据确认后的逐市场实际目标（仅无显式目标时使用）。
AREA_TARGETS: dict[str, dt.date] = {}
#: N4：直接入口本次 probe 未确认（失败/滞后/仅缓存证据）的市场，写入报告告警。
DIRECT_TARGET_UNCONFIRMED: set[str] = set()


def _targets_from_auto() -> bool:
    """H-01：atlas/自动探测传入的目标不是用户显式历史快照。"""
    return os.environ.get("IIA_TARGETS_FROM_AUTO") == "1"


def _unconfirmed_areas() -> list[str]:
    """N2/N3：atlas/snapshot 目标未确认最新（probe 失败或仅滞后）的市场。"""
    raw = os.environ.get("IIA_TARGETS_UNCONFIRMED") or ""
    vals = {x.strip() for x in raw.split(",")
            if x.strip() in ("cn", "hk", "us")}
    vals |= set(DIRECT_TARGET_UNCONFIRMED)
    return sorted(vals)


def _current_market_target(area: str) -> dt.date | None:
    """当前有效目标（区分自动来源）：用于 M-02 判断 as_of 是否真正历史。"""
    if area in AREA_TARGETS:
        return AREA_TARGETS[area]
    if _targets_from_auto():
        raw = (os.environ.get(f"IIA_DATA_END_{area.upper()}")
               or os.environ.get("IIA_DATA_END") or "")
        if raw:
            try:
                return dt.date.fromisoformat(str(raw)[:10])
            except ValueError:
                pass
    try:
        return etf_data.resolve_target_date(area, None)
    except Exception:  # noqa: BLE001
        return None


def _cached_end(info: index_universe.IndexInfo) -> dt.date | None:
    """数据请求终点：按该市场交易日历解析最新交易日（历史模式为指定历史交易日）。

    显式历史日期为周末/节假日时回退到此前最近交易日；未指定目标时
    按该市场日历取最新交易日（盘中可为当天；不再用 A 股 items[0] 外推 HK/US）。
    """
    requested: dt.date | None = None
    if RUN_END is not None:
        requested = RUN_END
    else:
        raw = (os.environ.get(f"IIA_DATA_END_{info.area.upper()}")
               or os.environ.get("IIA_DATA_END") or "")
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

def _tracking_has_etf(info: index_universe.IndexInfo,
                      ds: data_source.DataSource) -> bool | None:
    """只查跟踪基金，不抓基金页面：确认有没有场内 ETF。

    返回 True=有 ETF，False=接口明确无 ETF，None=没查成。
    """
    try:
        r = _retry(lambda: ds.fetch_tracking_funds(info.code, area=info.area))
    except Exception:  # noqa: BLE001
        return None
    # M-05：降级缓存（旧关系）不能当有效关系，也不能当“暂无 ETF”否决。
    if getattr(r, "degraded", False):
        return None
    a_confirmed_empty = False
    rows: list[dict[str, Any]] = []
    if not r.ok:
        if "暂无跟踪基金数据" in (r.reason or ""):
            a_confirmed_empty = True
        else:
            return None
    else:
        rows = [x for x in (r.data or []) if isinstance(x, dict)]
        if any(_is_listed_etf(x) for x in rows):
            return True
        a_confirmed_empty = not any(_is_listed_etf(x) for x in rows)
    # v450 P1b：候选 A 单源空结果不得判 no_etf_listed；需独立 B 源共同确认。
    try:
        import candidate_b
        _hist = bool(RUN_END is not None
                     or os.environ.get(f"IIA_DATA_END_{info.area.upper()}")
                     or os.environ.get("IIA_DATA_END"))
        _as_of = _cached_end(info).isoformat() if _hist else None
        cb = _candidate_b_lookup(info, _as_of)
    except Exception:  # noqa: BLE001
        cb = {"available": False, "rows": [], "confirmed_empty": False}
    if cb.get("available"):
        if cb.get("rows"):
            return True
        # 港股相关指数若无境内候选（仅境外账户ETF或接口未覆盖），沿用范围外
        # 的既定归类，不等于“无 ETF”；这也保证 anchor59 以来 15 只范围外
        # 港股指数不因 B 未覆盖而被新规则误升为资料不全。
        if a_confirmed_empty and index_universe.is_hk_related(info):
            return False
        # 非港股范围外：只有 B 可用、覆盖完整且未回退、并明确确认空，
        # 才可和 A 一起确认无 ETF。B 未确认时先按资料不全。
        if (a_confirmed_empty and cb.get("confirmed_empty")
                and cb.get("historical_complete", True)
                and not cb.get("fallback")):
            return False
        return "candidate_unverified"  # type: ignore[return-value]
    if a_confirmed_empty and index_universe.is_hk_related(info):
        return False
    return "candidate_unverified"  # type: ignore[return-value]


def _fund_lookup(points, field):
    """日期 -> 当时可见的财报值：同一报告期只认最早披露原版，不取重述。

    先把每个报告期收敛为最早可见版本（与 C5、财务季度序列同口径），再按
    ``visible_from`` 排序做 bisect；原版该字段缺失时不得用后来的重述补值。
    """
    points = _fin_visible_by_period(points)
    pairs = sorted(
        ((p.visible_from, getattr(p, field, None)) for p in points
         if getattr(p, field, None) is not None),
        key=lambda x: x[0],
    )
    dates = [x[0] for x in pairs]
    vals = [x[1] for x in pairs]

    def lookup(d):
        i = bisect.bisect_right(dates, d) - 1
        return vals[i] if i >= 0 else None
    return lookup


def _refresh_actual_attribution(row, daily, pcts, masks, current, annual_fee, fin_points):
    lookups = {
        "PE": _fund_lookup(fin_points, "np_ttm"),
        "PB": _fund_lookup(fin_points, "equity"),
        "PS": _fund_lookup(fin_points, "revenue_ttm"),
    }
    tests2 = criteria.summary_for_screen(
        daily, pcts, masks, current,
        max_quarters=PARAMS["max_quarters"],
        annual_fee=annual_fee,
        trade_cost=PARAMS["trade_cost"],
        fundamental_lookup=lookups)
    row.c5 = {m: tests2[m]["c5"] for m in ("PE", "PB", "PS")}
    row.c4 = {m: tests2[m]["c4"] for m in ("PE", "PB", "PS")}



def _etf_fee_pct(etf: dict[str, Any]) -> float | None:
    """M-05：实际年费率（%）。优先用完整 fee/最全分项和；缺失时用理杏仁管托兜底并标注缺项。"""
    if etf.get("fee_complete") and etf.get("fee") is None and not etf.get("manage_fee"):
        etf["fee_complete"] = False
    fee_pct = etf.get("fee")
    if fee_pct is None:
        parts = etf.get("fee_parts")
        if isinstance(parts, dict) and "管理费率" in parts and "托管费率" in parts:
            try:
                fee_pct = sum(float(v) for v in parts.values() if v is not None)
            except (TypeError, ValueError):
                fee_pct = None
            if fee_pct is not None:
                etf["fee"] = round(fee_pct, 4)
                etf["fee_source"] = etf.get("fee_source") or "费率分项求和"
    if fee_pct is None and etf.get("manage_fee") is not None and etf.get("custody_fee") is not None:
        fee_pct = (float(etf["manage_fee"]) + float(etf["custody_fee"])) * 100.0
        etf["fee"] = round(fee_pct, 4)
        etf["fee_source"] = "理杏仁 fees（管+托）"
        etf["fee_missing_components"] = ["销售服务费", "其他费用", "税费"]
        etf["fee_note"] = "仅管理费+托管费，销售服务费/其他费用/税费未取得"
    return fee_pct


def screen_one(info: index_universe.IndexInfo, ds: data_source.DataSource) -> Row:
    row = Row(area=info.area, code=info.code, name=info.name)
    # 条件2 的无 ETF 分支先判：没有场内 ETF 的指数不必再取日频/算分位。
    has_etf = _tracking_has_etf(info, ds)
    try:
        _cb_now = _candidate_b_lookup(info, _cached_end(info).isoformat())
    except Exception:  # noqa: BLE001
        _cb_now = {"available": False, "rows": [], "confirmed_empty": False}
    if has_etf is False:
        row.status = "rejected"
        if index_universe.is_hk_related(info):
            row.fail_reason = "hk_etf_out_of_scope"
            row.note = "仅境外账户 ETF 或接口未覆盖；本报告选指暂不纳入，不等于无 ETF"
            row.candidate_source_status = "A_empty_hk_out_of_scope"
        else:
            row.fail_reason = "no_etf_listed"
            row.note = "跟踪基金接口未返回沪深场内 ETF"
            row.candidate_source_status = "A+B_confirmed_empty"
            _set_candidate_b_meta(row, _cb_now)
        return row
    if has_etf == "candidate_unverified":
        row.status = "unjudged"
        row.fail_reason = _candidate_unverified_text(info, _cb_now)
        row.fail_reason_code = "candidate_unverified"
        row.candidate_unverified = True
        row.candidate_source_status = "A_confirmed_empty_B_unavailable"
        row.note = ("候选 A 单源返回空；独立候选 B 源不可用/未确认，"
                    "不得判 no_etf_listed，按 v3.0 记资料不全")
        _set_candidate_b_meta(row, _cb_now)
        return row
    if has_etf is None:
        row.status, row.fail_reason = "unjudged", "跟踪基金取数失败"
        return row
    try:
        _has_b_rows = bool(_cb_now.get("available") and _cb_now.get("rows"))
        _hist_ok = bool(_cb_now.get("historical_complete", True))
        row.candidate_historical_pit_complete = _hist_ok
        row.candidate_source_status = ("A+B" if _has_b_rows else "A_single_source_nonempty")
        if not _hist_ok:
            row.candidate_source_status = "A+B_historical_pit_partial"
        row.candidate_unverified = (not _has_b_rows) or (not _hist_ok)
        if _cb_now.get("available"):
            _set_candidate_b_meta(row, _cb_now)
    except Exception:  # noqa: BLE001
        row.candidate_source_status = "A_single_source_nonempty"
        row.candidate_unverified = True
    end = _cached_end(info) or dt.date.today()
    try:
        r = _retry(lambda: ds.fetch_fundamental(
            info.code, _fetch_start(info), end, area=info.area))
    except Exception as e:  # noqa: BLE001
        row.status, row.fail_reason = "unjudged", f"日频取数失败：{type(e).__name__}: {e}"
        return row
    if not r.ok or not r.daily:
        row.status, row.fail_reason = "unjudged", f"日频取数失败：{r.reason or '无数据'}"
        return row
    daily = r.daily
    if len(daily) < 120:
        row.status, row.fail_reason = "unjudged", f"历史不足（{len(daily)} 个交易日）"
        return row

    last = daily[-1]
    row.data_end = str(getattr(last, "date", "") or "")
    _mode_word = ("指定历史交易日" if _vw.date_mode(RUN_END is not None) == "historical"
                  else "最新交易日")
    # R-06：降级缓存（ok=True,degraded=True 的旧缓存）不得当作最新交易日快照。
    if getattr(r, "degraded", False):
        row.status = "unjudged"
        row.fail_reason = "日频使用降级缓存"
        row.note = (f"{getattr(r, 'reason', '') or '数据源返回降级缓存'}；"
                    f"末个交易日 {row.data_end or '缺失'}，{_mode_word} {end.isoformat()}")
        return row
    row.target_date = end.isoformat()
    # 最新交易日 T 及其前两个市场交易日（T-1/T-2，不是自然日，不向 T-3 扩展）。
    window = _vw.trading_window(info.area, end, code=info.code)
    row.valuation_window = [d.isoformat() for d in window]
    _last_date = _date(row.data_end)
    _future = any((_date(getattr(p, "date", "")) or dt.date.min) > end for p in daily)
    # 未来数据仍一律排除：不得用晚于 T 的任何日频行计算当前分位与条件。
    if _last_date is None or _last_date > end or _future:
        row.status = "unjudged"
        row.fail_reason = f"日频数据晚于{_mode_word}（{row.data_end} > {end.isoformat()}）"
        row.note = "未来日频不得用于最新交易日计算（前视排除）"
        return row
    # 日频整体末日须落在 [T,T-1,T-2]；早于 T-2 不再回退，直接资料不全。
    if _last_date < window[-1] or _last_date not in set(window):
        row.status = "unjudged"
        row.fail_reason = (f"日频数据未更新至{_mode_word}（末个交易日 "
                           f"{row.data_end or '缺失'}，{_mode_word} {end.isoformat()}，"
                           f"仅允许取至 {window[-1].isoformat()}）")
        row.note = "旧日频/非最新交易日快照不用于计算当前分位与条件（超出 T/T-1/T-2 窗口）"
        return row

    pcts, masks, _legacy_current = _pcts(daily, f"{info.area}_{info.code}")
    picks = _vw.pick_metrics(daily, window)
    row.metric_dates = {m: picks[m]["date"] for m in _vw.METRICS}
    row.metric_fallback = {m: bool(picks[m]["fallback"]) for m in _vw.METRICS}
    row.metric_fallback_reason = {
        m: (picks[m]["label"] if picks[m]["date"] is not None else _vw.EMPTY_REASON)
        for m in _vw.METRICS}
    current: dict[str, float | None] = {}
    row.metric_detail = {}
    for m in _vw.METRICS:
        rec = picks[m]
        seq = pcts.get(m) or []
        idx = rec["index"]
        if idx is None:
            pct = None
        elif idx < len(seq):
            pct = seq[idx]
        elif len(seq) == 1:
            # 兼容旧调用/测试桩：_pcts 返回非对齐的单值序列时按末值处理；
            # 生产 market_data.compute 始终返回与 daily 等长的序列。
            pct = seq[0]
        else:
            pct = None
        current[m] = pct
        row.metric_detail[m] = {
            "metric": m, "date": rec["date"], "value": rec["value"],
            "pct": pct, "offset": rec["offset"], "fallback": bool(rec["fallback"]),
            "label": rec["label"], "reason": rec["reason"],
        }
    row.current_pcts = current
    row.current_values = {m: picks[m]["value"] for m in _vw.METRICS}
    _fallback_note = _vw.fallback_summary(
        picks, end, mode=_vw.date_mode(RUN_END is not None))
    if _fallback_note:
        _prev_note = row.note or ""
        row.fallback_note = (_fallback_note if not _prev_note or _prev_note == _fallback_note
                             else f"{_fallback_note}；{_prev_note}")
        row.note = row.fallback_note
    else:
        row.fallback_note = row.note or ""
    _adopted = [dt.date.fromisoformat(picks[m]["date"]) for m in _vw.METRICS
                if picks[m]["date"]]
    row.financial_as_of = min(_adopted).isoformat() if _adopted else ""
    try:
        row.oracle_inputs = {
            "series": {
                "PE": [getattr(p, "pe", None) for p in daily],
                "PB": [getattr(p, "pb", None) for p in daily],
                "PS": [getattr(p, "ps", None) for p in daily],
            },
            "dates": [str(getattr(p, "date", ""))[:10] for p in daily],
        }
    except Exception:  # noqa: BLE001
        row.oracle_inputs = None
    gates = {}
    for m in _vw.METRICS:
        idx = picks[m]["index"]
        seq = pcts.get(m) or []
        gates[m] = _gate_info(seq[:idx + 1]) if idx is not None else _gate_info([])
    row.gate = gates
    _missing_metrics = [m for m in _vw.METRICS if picks[m]["date"] is None]
    if _missing_metrics:
        row.status = "unjudged"
        row.fail_reason = "资料不全：" + "、".join(
            f"{m} {_vw.EMPTY_REASON}" for m in _missing_metrics)
        return row
    if not any(g.get("ready") for g in gates.values()):
        row.status, row.fail_reason = "rejected", "c1_no_zone"
        _set_row_note(row, "三指标均未进入估值分区")
        return row

    low_metrics = [m for m in _vw.METRICS
                   if current.get(m) is not None and current[m] <= PARAMS["low_zone"]]
    row.low_metrics = low_metrics
    # 条件3低区预检：只有走到这里（跟踪基金已有候选、日频落到 T/T-1/T-2、
    # 三指标均有有效值）才检查“当前≤20% 指标不足两个→c3_not_low 明确否决”。
    # 它只是条件3的提前明确失败判断，不是第6条件；也不计算或替代扣费净期望。
    # 真正扣费净期望仍须等条件2选出最终ETF并取得实际年费率后再算。
    if not c3_ok(low_metrics):
        row.status, row.fail_reason = "rejected", "c3_not_low"
        _set_row_note(row, f"低区指标 {len(low_metrics)} 个（{('、'.join(low_metrics) or '无')}），"
                           f"要求 ≥{PARAMS['min_low_metrics']} 个")
        return row

    # 条件3/4 的净期望需要实际 ETF 费率，所以先过 ETF（条件2/规模/费率），再算 EV
    try:
        ej = _etf_judge(info, ds)
    except Exception as e:  # noqa: BLE001
        row.status, row.fail_reason = "unjudged", f"ETF 取数失败：{type(e).__name__}: {e}"
        return row
    row.etf = ej.get("etf")
    row.etfs = ej.get("etfs") or []
    _fb_txt = ""
    if isinstance(row.etf, dict) and row.etf.get("price_fallback"):
        _fb_lbl = str(row.etf.get("price_fallback_label") or "").replace("回退", "")
        _fb_txt = (f"ETF {row.etf.get('code', '')} 收盘价最新数据日期"
                   f"{row.etf.get('trade_date', '')}（{_fb_lbl}，"
                   f"最新交易日 T={row.target_date}），来源 "
                   f"{row.etf.get('price_fallback_source') or row.etf.get('trade_source') or ''}")
        if _fb_txt not in (row.fallback_note or ""):
            row.fallback_note = (f"{row.fallback_note}；{_fb_txt}"
                                 if row.fallback_note else _fb_txt)
        if _fb_txt not in (row.note or ""):
            row.note = f"{row.note}；{_fb_txt}" if row.note else _fb_txt
    row.etf_decision = {
        "status": ej.get("status"), "reason": ej.get("reason"),
        "reason_text": ej.get("reason_text"),
        "qualified_candidates": list(ej.get("qualified_candidates") or []),
        "unknown_candidates": list(ej.get("unknown_candidates") or []),
        "qualified_count": len(ej.get("qualified_candidates") or []),
        "unknown_count": len(ej.get("unknown_candidates") or []),
        "pruned_candidates": list(ej.get("pruned_candidates") or []),
        "pruned_count": len(ej.get("pruned_candidates") or []),
        "list_confirmed": bool(ej.get("list_confirmed", True)),
        "size_max_proven": bool(ej.get("size_max_proven")),
        "selected_code": (ej.get("etf") or {}).get("code") if ej.get("status") == "pass" else None,
        "oracle": ej.get("oracle"),
    }
    row.size_max_proven = bool(ej.get("size_max_proven"))
    row.size_max_label = str(ej.get("size_max_label") or "")
    st = ej.get("status")
    if st == "reject":
        row.status, row.fail_reason = "rejected", (
            ej.get("reason_text") or ej.get("reason") or "no_etf_listed")
        row.fail_reason_code = str(ej.get("reason") or "")
        _set_row_note(row, ej.get("note") or "")
        return row
    if st != "pass":
        _best_check = row.etf or {}
        try:
            _best_sz = float(_best_check.get("size") or 0.0)
        except (TypeError, ValueError):
            _best_sz = 0.0
        if (st == "unjudged" and ej.get("reason") == "etf_data_incomplete"
                and _best_sz > PARAMS["etf_size_min_yi"]
                and not _best_check.get("fee_complete")):
            raise FeeUnavailable(
                f"{info.area}/{info.code} {info.name} 的最大规模 ETF "
                f"{_best_check.get('code', '')} 管理费/托管费不完整；整批中止")
        row.status = "unjudged"
        if ej.get("reason_text"):
            row.fail_reason = str(ej.get("reason_text"))
            row.fail_reason_code = str(ej.get("reason") or "")
        else:
            row.fail_reason = ej.get("reason") or "ETF 未判定"
        _set_row_note(row, ej.get("note") or "")
        return row
    if ej.get("size_max_label"):
        _set_row_note(row, ej.get("note") or str(ej.get("size_max_label")))
    etf = row.etf or {}
    tier = str(etf.get("tier") or "")
    if tier == "L1":
        row.status, row.fail_reason = "rejected", "etf_not_tradable"
        _set_row_note(row, "ETF 停牌/无成交（L1）")
        return row
    if tier == "L2":
        row.status, row.fail_reason = "rejected", "etf_premium_over_5"
        _set_row_note(row, "ETF 折溢价绝对值超过 5%（L2）")
        return row
    fee_pct = _etf_fee_pct(etf)
    if fee_pct is None or not etf.get("fee_complete"):
        raise FeeUnavailable(
            f"{info.area}/{info.code} {info.name} 的 ETF {etf.get('code', '')} "
            f"实际管理费/托管费取不到（已多源重试）；本次筛选不允许放行")
    try:
        annual_fee = float(fee_pct) / 100.0
    except (TypeError, ValueError):
        raise FeeUnavailable(
            f"{info.area}/{info.code} 的 ETF 费率不是数值：{fee_pct!r}")

    from stats import criteria_cache
    tests = criteria_cache.get_or_compute(
        info.area, info.code, daily, pcts, masks, current,
        annual_fee, PARAMS)
    row.c5 = {m: tests[m]["c5"] for m in ("PE", "PB", "PS")}
    row.c4 = {m: tests[m]["c4"] for m in ("PE", "PB", "PS")}
    c5_passed = [m for m in ("PE", "PB", "PS") if tests[m]["_c5"].passed]
    c4_passed = [m for m in low_metrics
                 if tests[m]["_c4"] is not None and tests[m]["_c4"].passed]
    if not c4_all_ok(low_metrics, c4_passed):
        row.status, row.fail_reason = "rejected", "条件3_当前低区净期望不通过"
        _set_row_note(row, "条件3：所有当前 ≤20% 的指标都须通过窄窗净期望；"
                           f"当前低区 {('、'.join(low_metrics) or '无')}，"
                           f"通过 {('、'.join(c4_passed) or '无')}")
        return row

    if not c5_all_ok(c5_passed):
        row.status, row.fail_reason = "rejected", "条件4_全低区净期望不通过"
        _set_row_note(row, "条件4：PE/PB/PS 三个指标须全部通过全低区净期望；"
                           f"当前通过 {('、'.join(c5_passed) or '无')}")
        return row
    row.c5_metrics = ["PE", "PB", "PS"]
    row.c4_metrics = list(low_metrics)
    # 条件5：当前低分位指标不论 2 个还是 3 个，对应财务都必须严格上升。
    # 三个分位均 ≤20% 不再直接通过；缺财报/不足两期记未判定。
    try:
        fin_metrics = list(financial_fields.fin_metrics(info.area))
        fr = _retry(lambda: ds.fetch_fs(
            info.code, _fetch_start(info), _cached_end(info),
            area=info.area, metrics=fin_metrics))
    except Exception as e:  # noqa: BLE001
        row.status, row.fail_reason = "unjudged", f"c5财务取数失败：{type(e).__name__}: {e}"
        return row
    if not fr.ok or not fr.fin:
        row.status, row.fail_reason = "unjudged", "c5财务取数失败：" + (fr.reason or "无财务数据")
        return row
    # R-06：财务降级缓存（旧披露）不得替代目标日可见披露。
    if getattr(fr, "degraded", False):
        row.status, row.fail_reason = "unjudged", "c5财务使用降级缓存"
        _set_row_note(row, f"{getattr(fr, 'reason', '') or '财务数据来自旧缓存'}；"
                           f"日频截止 {row.data_end}，不使用过时披露替代")
        return row
    fin_points, _ = contracts.normalize_fin(
        fr.data, code=info.code, area=info.area)
    # C5 财务可见日与本次采用的估值数据日期保持一致（取各指标采用日的最早者），
    # 避免采用 T-1/T-2 估值却引入随后才披露的财务。
    _fin_as_of = row.financial_as_of or (str(row.data_end)[:10] if row.data_end else "")
    try:
        _as_of = dt.date.fromisoformat(_fin_as_of) if _fin_as_of else None
    except ValueError:
        _as_of = None
    gap_results = {}
    try:
        fin_points, gap_results = fs_gaps.resolve_financial_gaps(
            ds, info.code, info.area, fin_points,
            fs_table_type=getattr(fr, "fs_table_type", None) or getattr(info, "fs_table_type", None),
            metrics=fin_metrics, as_of=_as_of)
    except Exception:  # noqa: BLE001 - 核查失败留待 c5 按未核实处理
        gap_results = {}
    c5f = c5_financial_growth(fin_points, low_metrics, daily, as_of=_as_of,
                              gap_results=gap_results, area=info.area)
    row.c6 = c5f
    if c5f["status"] == "unjudged":
        row.status = "unjudged"
        if c5f["reason"] == calc_oracle.C5_REASON_MISSING_PARENT_EQUITY:
            row.fail_reason = calc_oracle.C5_REASON_MISSING_PARENT_EQUITY
            _set_row_note(row, "条件5：" + c5f["detail"])
        else:
            row.fail_reason = "c5财务字段缺失：" + c5f["reason"]
        return row
    if not c5f["passed"]:
        row.status, row.fail_reason = "rejected", "条件5_财务未上升"
        _set_row_note(row, "条件5：" + c5f["detail"])
        return row
    _refresh_actual_attribution(row, daily, pcts, masks, current, annual_fee, fin_points)
    row.status = "selected"
    return row


# ---------------------------------------------------------------- 缓存
def _cache_path(info: index_universe.IndexInfo) -> pathlib.Path:
    return CACHE_DIR / info.area / f"{info.code}.json"


def _cache_dependency_sig(info: index_universe.IndexInfo, row: dict[str, Any]) -> str:
    """R4：resume 行缓存依赖签名（build_id/目标日/相关主缓存/ETF 指标缓存状态）。"""
    parts: list[str] = [str(PARAMS_HASH), str(_cached_end(info)),
                        str(os.environ.get("IIA_BUILD_ID") or "")]
    now = time.time()
    for kind in ("fundamental", "fs", "tracking"):
        try:
            p = pathlib.Path(str(data_source._cache_path(kind, info.area, info.code)))
            if p.is_file():
                st = p.stat()
                ttl = float(config.CACHE_TTL_SECONDS.get(
                    kind, config.CACHE_TTL_SECONDS.get("tracking-fund",
                                                       config.CACHE_TTL_DEFAULT)))
                expired = (now - st.st_mtime) > ttl
                parts.append(f"{kind}:{st.st_mtime_ns}:{st.st_size}:{int(expired)}")
            else:
                parts.append(f"{kind}:missing")
        except Exception:  # noqa: BLE001
            parts.append(f"{kind}:err")
    codes: set[str] = set()
    if isinstance(row.get("etf"), dict):
        c = str((row.get("etf") or {}).get("code") or "")
        if c:
            codes.add(c)
    for e in row.get("etfs") or []:
        if isinstance(e, dict) and e.get("code"):
            codes.add(str(e["code"]))
    try:
        parts.append("etf:" + etf_data.metric_cache_state(sorted(codes)))
    except Exception:  # noqa: BLE001
        parts.append("etf:err")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:32]


def _row_cache_fresh(info: index_universe.IndexInfo, row: dict[str, Any],
                     target: dt.date) -> bool:
    """R4：缓存行须达到目标日；selected 行的价格/正式份额/最新官方净值必须仍有效。"""
    if not isinstance(row, dict):
        return False
    status = row.get("status")
    data_end = str(row.get("data_end") or "")[:10]
    tgt = target.isoformat()
    if status in ("selected", "rejected") and data_end and data_end != tgt:
        # 合法的 T-1/T-2 窗口回退：data_end 在 [T,T-1,T-2] 内且该行带有
        # 一致的每指标实际日期/回退元数据才可复用；旧缓存/超窗/前视仍拒绝。
        window = _vw.trading_window(info.area, target, code=info.code)
        if not _vw.valid_fallback_row(row, window):
            return False
    if status == "selected":
        if not data_end:
            return False
        etf = row.get("etf")
        if not isinstance(etf, dict):
            return False
        if etf.get("data_fresh") is not True or str(etf.get("fresh_reason") or "").strip():
            return False
        exp = str(etf.get("expected_trade_date") or "")
        if not exp:
            try:
                exp = etf_data.expected_trade_date(info.area, target).isoformat()
            except Exception:  # noqa: BLE001
                return False
        try:
            _win = _vw.trading_window(info.area, target, code=info.code)
            _off = _vw.window_offset(etf.get("trade_date"), _win)
        except Exception:  # noqa: BLE001
            return False
        if _off is None:
            return False
        if _off > 0:
            # 合法价格回退必须带实际日期与 T-1/T-2 标记，且来源仍具硬决策权限。
            if etf.get("price_fallback") is not True or etf.get("price_authority_ok") is not True:
                return False
            _want = _vw.FALLBACK_LABELS[_off] if _off < len(_vw.FALLBACK_LABELS) else f"T-{_off}"
            if str(etf.get("price_fallback_label") or "") != _want:
                return False
            if str(etf.get("price_actual_date") or "")[:10] != str(etf.get("trade_date") or "")[:10]:
                return False
        shares_date = str(etf.get("shares_date") or "")[:10]
        if not shares_date or shares_date > exp:
            return False
        nav_date = str(etf.get("nav_date") or "")[:10]
        if not nav_date or nav_date > exp:
            return False
    return True


def _read_cache(info: index_universe.IndexInfo) -> dict | None:
    p = _cache_path(info)
    if not p.is_file():
        return None
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        if obj.get("params_hash") != PARAMS_HASH:
            return None
        target = _cached_end(info)
        if obj.get("data_cutoff") != str(target):
            return None
        row = obj.get("row")
        if not isinstance(row, dict):
            return None
        # 旧缓存无签名/依赖已变（build_id、目标日、主缓存或 ETF 指标 TTL/内容变化）不得复用。
        if obj.get("cache_sig") != _cache_dependency_sig(info, row):
            return None
        if not _row_cache_fresh(info, row, target):
            return None
        return row
    except Exception:  # noqa: BLE001
        return None


def _write_cache(info: index_universe.IndexInfo, row: Row) -> None:
    p = _cache_path(info)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    rd = row.as_dict()
    tmp.write_text(json.dumps({"params_hash": PARAMS_HASH,
                              "data_cutoff": str(_cached_end(info)),
                              "cache_sig": _cache_dependency_sig(info, rd),
                              "row": rd},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


# ---------------------------------------------------------------- 输出
def _fmt_pct(x: Any, d: int = 2) -> str:
    return "—" if x is None else f"{float(x) * 100:.{d}f}%"


def _fmt_size(x: Any) -> str:
    return "—" if x is None else f"{float(x):.2f} 亿"


def _pct_pair(q1: dict, q2: dict, key: str) -> str:
    a, b = q1.get(key), q2.get(key)
    return "—" if a is None or b is None else f"{a * 100:.1f}% / {b * 100:.1f}%"


def _num_pair(q1: dict, q2: dict, key: str) -> str:
    a, b = q1.get(key), q2.get(key)
    return "—" if a is None or b is None else f"{a:.2f} / {b:.2f}"


def _div_pair(q1: dict, q2: dict) -> str:
    """分红展示：逐笔（全收益−点位）均值；只展示，不参与条件。"""
    vals = [q.get("avg_div") for q in (q1, q2)]
    return ("—" if any(v is None for v in vals)
            else f"{vals[0] * 100:+.2f}% / {vals[1] * 100:+.2f}%")


FLAG_TEXT = {
    "sample_negligible": "样本极少，仅作描述",
    "sample_thin": "样本偏少",
    "pl_inf": "盈亏比含无亏损期，已封顶",
    "pl_thin_display": "亏损样本少，盈亏比不稳定",
    "ev_unestimable": "历史旧标记：EV不可算（v173 起不再产生）",
    "sample_empty": "无样本",
    "no_forward": "未来数据不足",
    "window_left_truncated": "窗口下界截断（0%）",
    "window_right_truncated": "窗口上界截断（20%）",
}


def _condition_view(block: dict[str, Any], metric: str) -> dict[str, Any]:
    d = (block or {}).get(metric)
    if not d or not d.get("best_pair"):
        return {"metric": "", "pair": "", "win": "", "plr": "", "sample": "",
                "ev": "", "cost": "", "div": "", "clips": "", "years": "", "flags": ""}
    qmap = {q["quarter"]: q for q in d.get("quarters") or []}
    n1, n2 = d["best_pair"]
    q1, q2 = qmap.get(n1, {}), qmap.get(n2, {})

    def _pct_pair(key: str) -> str:
        a, b = q1.get(key), q2.get(key)
        return "—" if a is None or b is None else f"{a * 100:.1f}% / {b * 100:.1f}%"

    def _num_pair(key: str) -> str:
        a, b = q1.get(key), q2.get(key)
        if key in ("plr", "plr_med"):
            def one(q, v):
                if v is not None:
                    return f"{v:.2f}"
                return "∞" if q.get("pl_inf") else "—"
            return f"{one(q1, a)} / {one(q2, b)}"
        return "—" if a is None or b is None else f"{a:.2f} / {b:.2f}"

    def _signed_pair(key: str) -> str:
        a, b = q1.get(key), q2.get(key)
        return "—" if a is None or b is None else f"{a * 100:+.2f}% / {b * 100:+.2f}%"

    def _signed_pair_field(key: str) -> str:
        a, b = q1.get(key), q2.get(key)
        return "—" if a is None or b is None else f"{a * 100:+.2f}% / {b * 100:+.2f}%"

    def _diff_pair(k1: str, k2: str) -> str:
        a, b = q1.get(k1), q1.get(k2)
        c, d2 = q2.get(k1), q2.get(k2)
        if None in (a, b, c, d2):
            return "—"
        return f"{(a - b) * 100:+.2f}% / {(c - d2) * 100:+.2f}%"

    def _div_pair() -> str:
        vals = [q.get("avg_div") for q in (q1, q2)]
        return "—" if any(v is None for v in vals) else f"{vals[0] * 100:+.2f}% / {vals[1] * 100:+.2f}%"

    flags = [f for f in (d.get("flags") or [])
             if f not in ("pl_inf", "pl_thin_display")]
    inf_ns = [str(n) for n, q in ((n1, q1), (n2, q2)) if q.get("pl_inf")]
    if inf_ns:
        flags.append("N=" + "、".join(inf_ns) + " 无亏损样本，盈亏比为∞（不封顶）")

    return {"metric": metric, "pair": f"N={n1}~{n2}",
            "win": _pct_pair("win_rate"), "plr": _num_pair("plr"),
            "plr_med": _num_pair("plr_med"),
            "val": _signed_pair_field("val_contrib_mean"),
            "fund": _signed_pair_field("fund_contrib_mean"),
            "resid": _signed_pair_field("residual_mean"),
            "price": _signed_pair_field("price_contrib_mean"),
            "price_actual": _signed_pair_field("actual_price_mean"),
            "rev": _diff_pair("price_contrib_mean", "val_contrib_mean"),
            "sample": (f"{q1.get('n', 0)}/{q2.get('n', 0)}笔"
                       f"（亏损 {q1.get('loss_n', 0)}/{q2.get('loss_n', 0)}笔）"),
            "ev_mean": _signed_pair("ev_mean_net"),
            "ev_med": _signed_pair("ev_med_net"),
            "ev_true": _signed_pair("true_median_net"),
            "div": _div_pair(),
            "flags": "、".join(FLAG_TEXT.get(f, f) for f in flags)}


def _metric_detail(block: dict[str, Any], metric: str) -> str:
    """一个指标的完整明细（CSV/Markdown 用）。"""
    v = _condition_view(block, metric)
    if not v.get("pair"):
        return f"{metric}：—"
    div = f"；分红 {v['div']}" if v.get("div") not in (None, "", "—") else ""
    return (f"{metric}：{v['pair']}；样本 {v['sample']}；"
            f"净期望（扣费后）均值 {v['ev_mean']}；中位 {v['ev_med']}；"
            f"样本真实收益中位（扣费后） {v['ev_true']}；"
            f"胜率 {v['win']}；盈亏比 均值 {v['plr']}；中位 {v['plr_med']}；"
            f"平均实际收益（扣费前） {v['price_actual']}；"
            f"归因合计Δln {v['price']}；"
            f"估值贡献 {v['val']}；反推基本面 {v['rev']}；"
            f"其中真实基本面 {v['fund']}；残差 {v['resid']}{div}")


def _condition_details(block: dict[str, Any], metrics: list[str]) -> str:
    return "\n".join(_metric_detail(block, m) for m in metrics)


def _current_values(r: Row) -> dict[str, float | None]:
    """results.json 来自旧版本时也能补出当前估值倍数（只读 fundamental 缓存）。"""
    if r.current_values:
        return r.current_values
    try:
        p = pathlib.Path("cache/fundamental") / r.area / f"{r.code}.json"
        obj = json.loads(p.read_text(encoding="utf-8"))
        rows = obj.get("data") or []
        if rows:
            last = rows[-1]
            return {"PE": last.get("pe_ttm.mcw"), "PB": last.get("pb.mcw"),
                    "PS": last.get("ps_ttm.mcw")}
    except Exception:  # noqa: BLE001
        pass
    return {}


def _pct_value(pct: float | None, value: float | None) -> str:
    p = _fmt_pct(pct)
    if value is None:
        return p
    return f"{p} / {value:.2f}"


def _etf_short(name: str) -> str:
    """把基金全称压成可读的 ETF 简称。"""
    s = str(name or "").strip()
    if not s:
        return ""
    for suffix in ("交易型开放式指数证券投资基金", "交易型开放式指数基金",
                   "交易型开放式指数", "指数证券投资基金", "证券投资基金",
                   "指数型发起式证券投资基金", "指数型证券投资基金"):
        if s.endswith(suffix):
            s = s[:-len(suffix)] + "ETF"
            break
    s = s.replace("（LOF）", "").replace("(LOF)", "")
    return s


def _condition_html(block: dict[str, Any], metrics: list[str]) -> str:
    """条件明细：交易指标在上，归因分解在下，分红最后。"""
    out = []
    for m in metrics:
        v = _condition_view(block, m)
        if not v.get("pair"):
            out.append(f'<div class="cond-item"><b>{m}</b><span class="cond-na">—</span></div>')
            continue
        tip = (f' title="{html.escape(v["flags"], quote=True)}"'
               if v.get("flags") else "")
        sample = f'<span class="cond-sample">样本{v["sample"]}</span>'
        div_line = (f'<div class="cond-line cond-divline"><span class="cond-k">分红</span>'
                    f'{v["div"]}</div>' if v.get("div") not in (None, "", "—") else "")
        # 真实基本面和残差折叠在“反推基本面”下面，默认不展开。
        attr_rows = []
        if v.get("fund") not in (None, "", "—"):
            attr_rows.append(f'<div class="cond-attr-row"><span class="cond-k">真实基本面</span>'
                             f'{v["fund"]}</div>')
        if v.get("resid") not in (None, "", "—"):
            attr_rows.append(f'<div class="cond-attr-row"><span class="cond-k">残差</span>'
                             f'{v["resid"]}</div>')
        attr_detail = (f'<details class="cond-attr"><summary>其中：真实基本面 / 残差</summary>'
                       + "".join(attr_rows) + '</details>') if attr_rows else ""
        out.append(
            f'<div class="cond-item">'
            f'<div class="cond-top"><b>{m}</b>&nbsp;&nbsp;'
            f'<span class="cond-pair"{tip}>{v["pair"]}</span>&nbsp;&nbsp;'
            f'{sample}</div>'
            f'<div class="cond-line cond-ev cond-nowrap"><span class="cond-k">净期望（扣费后）</span>'
            f'均值 {v["ev_mean"]}　中位 {v["ev_med"]}</div>'
            f'<div class="cond-line"><span class="cond-k">样本真实收益中位（扣费后）</span>'
            f'{v["ev_true"]}</div>'
            f'<div class="cond-line cond-wl">'
            f'<span class="cond-k">胜率</span>{v["win"]}'
            f'<span class="cond-sep">盈亏比</span>均值 {v["plr"]}　中位 {v["plr_med"]}</div>'
            f'<div class="cond-line"><span class="cond-k">平均实际收益（扣费前）</span>'
            f'{v["price_actual"]}</div>'
            f'<div class="cond-line"><span class="cond-k">归因合计Δln</span>'
            f'{v["price"]}</div>'
            f'<div class="cond-line"><span class="cond-k">估值贡献</span>{v["val"]}</div>'
            f'<div class="cond-line"><span class="cond-k">反推基本面</span>{v["rev"]}</div>'
            f'{attr_detail}'
            f'{div_line}'
            f'</div>')
    return "".join(out) or '<span class="cond-na">—</span>'


def _valuation_text(r: Row) -> str:
    """当下估值/分位：PE/PB/PS 三行，供 CSV/MD 单列使用。

    非 T 取值必须标出最新数据日期与 T-1/T-2；窗口内无有效值标资料不全原因。
    """
    lines = []
    for m in ("PE", "PB", "PS"):
        pct = r.current_pcts.get(m)
        val = (r.current_values or {}).get(m)
        ps = "—" if pct is None else f"{pct * 100:.1f}%"
        vs = "—" if val is None else f"{val:.1f}×"
        if not (r.metric_detail or r.metric_dates):
            # 旧结果/手工构造行没有每指标元数据：保持原展示，不臆造回退。
            lines.append(f"{m} {vs}  {ps}")
            continue
        rec = (r.metric_detail or {}).get(m) or {}
        date = rec.get("date") if rec else (r.metric_dates or {}).get(m)
        label = rec.get("label") if rec else (r.metric_fallback_reason or {}).get(m)
        if not date:
            extra = f"  {_vw.EMPTY_REASON}"
        elif rec.get("fallback") or r.metric_fallback.get(m):
            extra = f"  最新数据日期 {date}（{label or 'T-1'}）"
        else:
            extra = ""
        lines.append(f"{m} {vs}  {ps}{extra}")
    return "\n".join(lines)


def _index_etf_lines(x: dict[str, Any]) -> tuple[str, str, str, str, str]:
    """解析首列多行：名称/代码、ETF代码/简称、规模。"""
    lines = str(x.get("指数/ETF/规模", "")).splitlines()
    while len(lines) < 3:
        lines.append("")
    raw = lines[0].strip()
    parts = raw.rsplit(" ", 1)
    name, code = (parts[0], parts[1]) if len(parts) == 2 and any(c.isdigit() for c in parts[1]) else (raw, "")
    etf_raw = lines[1].strip()
    ep = etf_raw.split(" ", 1)
    ecode, ename = (ep[0], ep[1]) if len(ep) == 2 and ep[0].isdigit() else ("", etf_raw)
    return name, code, ecode, ename, lines[2].strip()

def _selected_rank(rows: list[Row]) -> list[Row]:
    """全市场入选排序：A 值统一降序，不再区域先排或分区重置名次。"""
    return sorted(rows, key=lambda x: (-(x.a_speed or _a_speed(x)),
                                       x.name or x.code, x.code,
                                       AREA_ORDER.get(x.area, 9)))


def _selected_rows(rows: list[Row]) -> list[dict[str, Any]]:
    out = []
    holdings = _load_holdings()
    for rank, r in enumerate(_selected_rank(rows), 1):
        etf = r.etf or {}
        # 报告只读冻结结果，渲染阶段不再请求 ETF 规模。
        r.current_values = _current_values(r)
        etf_code = str(etf.get("code", "") or "")
        etf_name = _etf_short(etf.get("name", "") or "")
        price_date = str(etf.get("trade_date") or "")
        if etf.get("price_fallback") and etf.get("price_fallback_label"):
            _lbl = str(etf.get("price_fallback_label") or "").replace("回退", "")
            price_date = f"最新数据日期{price_date}（{_lbl}）"
        out.append({
            "名次": rank,
            "区域": r.area,
            "指数/ETF/规模": (f"{r.name} {r.code}\n{etf_code} {etf_name}\n"
                              f"{_fmt_size(etf.get('size'))}"),
            "最新正式份额日期": str(etf.get("shares_date") or ""),
            "最新官方净值日期": str(etf.get("nav_date") or ""),
            "最新收盘价日期": price_date,
            "持有": (holdings.get(r.code, {}) or {}).get("etf", "已持有") if r.code in holdings else "",
            "A 综合/季": _pct2(r.a_speed or _a_speed(r)),
            "当下估值/分位": _valuation_text(r),
            "历史当下估值买入统计": _condition_details(r.c4, r.c4_metrics),
            "历史低估区买入统计": _condition_details(r.c5, ["PE", "PB", "PS"]),
            "业绩增长": (r.c6 or {}).get("detail", ""),
            "规模最大核验": r.note or "",
        })
    return out


def write_outputs(rows: list[Row], out_dir: pathlib.Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    # R-06：逐行核对最新数据日期；落后/超出最新交易日的 selected/rejected
    # 不得计入“已判定”，统一降为未判定并明确列出（不再用同市场单条最大日期掩盖）。
    area_max_end: dict[str, str] = {}
    for r in rows:
        if r.data_end:
            area_max_end[r.area] = max(area_max_end.get(r.area, ""), r.data_end)

    def _target_of(area: str) -> str:
        requested: dt.date | None = None
        if RUN_END is not None:
            requested = RUN_END
        else:
            raw = (os.environ.get(f"IIA_DATA_END_{area.upper()}")
                   or os.environ.get("IIA_DATA_END") or "")
            if raw:
                try:
                    requested = dt.date.fromisoformat(str(raw)[:10])
                except ValueError:
                    pass
        if requested is None and not area_max_end.get(area):
            return ""
        if requested is None and area in AREA_TARGETS:
            return AREA_TARGETS[area].isoformat()
        # M-02：报告阶段与 screen_one 同口径，按市场日历解析最近交易日。
        return etf_data.resolve_target_date(area, requested).isoformat()

    _areas = set(area_max_end) | {r.area for r in rows
                                  if r.status in ("selected", "rejected")}
    area_target = {a: _target_of(a) for a in _areas}
    data_lag_rows: list[dict[str, Any]] = []
    for r in rows:
        if r.fallback_note and r.fallback_note not in (r.note or ""):
            r.note = f"{r.fallback_note}；{r.note}" if r.note else r.fallback_note
        target = area_target.get(r.area, "")
        if not target:
            continue
        if r.status == "selected":
            needs_check = True
        elif r.status == "rejected":
            # 早于日频取数就被否决的行（如无场内 ETF）本就没有 data_end，不在此列。
            needs_check = bool(r.data_end)
        else:
            needs_check = False
        if not needs_check or r.data_end == target:
            continue
        # 合法窗口回退（T-1/T-2，且带一致的每指标实际日期元数据）不降级；
        # 旧行/超窗/前视/缺元数据仍按 R-06 降为未判定。
        try:
            _tgt = dt.date.fromisoformat(target)
            _win = _vw.trading_window(r.area, _tgt, code=r.code)
        except Exception:  # noqa: BLE001
            _win = []
        if _win and _vw.valid_fallback_row(r, _win):
            continue
        data_lag_rows.append({"area": r.area, "code": r.code, "name": r.name,
                              "status": r.status, "data_end": r.data_end or "",
                              "target": target})
        r.status = "unjudged"
        _mode_word = ("指定历史交易日" if _vw.date_mode(RUN_END is not None) == "historical"
                      else "最新交易日")
        if not r.data_end:
            r.fail_reason = f"最新数据日期缺失（{_mode_word} {target}）"
        elif r.data_end < target:
            r.fail_reason = f"最新数据日期落后（{r.data_end} < {target}）"
        else:
            r.fail_reason = f"最新数据日期晚于{_mode_word}（{r.data_end} > {target}）"
        r.note = (r.note + "；" if r.note else "") + f"最新数据日期与{_mode_word}不一致，不计入已判定"
        r.a_speed = 0.0
    selected = [r for r in rows if r.status == "selected"]
    rejected = [r for r in rows if r.status == "rejected"]
    unjudged = [r for r in rows if r.status == "unjudged"]
    size_unknown = [r for r in rows if r.status == "size_unknown"]
    area_end: dict[str, str] = {}
    area_end_max: dict[str, str] = {}
    area_count: dict[str, int] = {}
    for r in rows:
        area_count[r.area] = area_count.get(r.area, 0) + 1
        if r.data_end:
            # 最小截止日：任何落后行都不会被同市场更新的一行遮住。
            area_end[r.area] = min(area_end.get(r.area, r.data_end), r.data_end)
            area_end_max[r.area] = max(area_end_max.get(r.area, ""), r.data_end)
    for r in selected:
        r.a_speed = _a_speed(r)
    latest_trading_day_by_area = {a: area_target.get(a, "") for a in ("cn", "hk", "us")
                                  if area_target.get(a)}
    counts = {"total": len(rows), "selected": len(selected),
              "rejected": len(rejected), "unjudged": len(unjudged),
              "size_unknown": len(size_unknown),
              "judged": len(selected) + len(rejected),
              "data_cutoff": (min(area_end.values()) if area_end
                              else str(dt.date.today())),
              "data_end_by_area": area_end,
              "latest_data_date_by_area": area_end,
              "latest_trading_day_by_area": latest_trading_day_by_area,
              "date_mode": _vw.date_mode(RUN_END is not None),
              "data_end_max_by_area": area_end_max,
              "data_lag_rows": data_lag_rows,
              "counts_by_area": area_count}
    _unconf_areas = _unconfirmed_areas()
    oracle_evidence: dict[str, Any] = {}
    output_rows: list[dict[str, Any]] = []
    for r in rows:
        rd = r.as_dict()
        oi = rd.pop("oracle_inputs", None)
        if isinstance(oi, dict) and r.current_pcts:
            oracle_evidence[f"{r.area}:{r.code}"] = oi
        output_rows.append(rd)
    results_obj = {"params": PARAMS, "params_hash": PARAMS_HASH,
                   "build_id": os.environ.get("IIA_BUILD_ID", ""), "counts": counts,
                   "target_unconfirmed": _unconf_areas,
                   "target_confirmed": not _unconf_areas,
                   "rows": output_rows}
    _atomic_write_text(out_dir / "results.json", json.dumps(
        results_obj, ensure_ascii=False, indent=1))
    try:
        import gzip as _gzip
        _ev = json.dumps({"schema": "iia-screen-oracle-inputs/1",
                          "series": oracle_evidence}, ensure_ascii=False,
                         sort_keys=True, separators=(",", ":")).encode("utf-8")
        _evtmp = out_dir / "oracle_inputs.json.gz.tmp"
        with _gzip.open(_evtmp, "wb", compresslevel=6) as _f:
            _f.write(_ev)
        _evtmp.replace(out_dir / "oracle_inputs.json.gz")
    except Exception:  # noqa: BLE001
        pass
    # v464：冻结独立收益/财务 oracle 所需的原始输入（行情/费率/财务可见点/缺口原始观测）。
    try:
        import gzip as _gzip
        import audit_oracle_returns as _AOR
        # 仅在正式产出目录冻结（测试用临时 --out 不为每个用例复制全市场原始输入）。
        _or = None
        if out_dir.resolve() == (BASE / "reports_screen" / out_dir.name).resolve():
            _or = _AOR.build_oracle_inputs_from_cache(BASE, params=results_obj.get("params"))
        for _fname, _key in (("return_oracle_inputs.json.gz", "return_oracle_inputs"),
                             ("c6_oracle_inputs.json.gz", "c6_oracle_inputs")):
            if _or is None:
                break
            _blob = json.dumps(_or[_key], ensure_ascii=False, sort_keys=True,
                               separators=(",", ":")).encode("utf-8")
            _tmp = out_dir / (_fname + ".tmp")
            with _gzip.open(_tmp, "wb", compresslevel=6) as _hf:
                _hf.write(_blob)
            _tmp.replace(out_dir / _fname)
    except Exception as _or_exc:  # noqa: BLE001
        print(f"⚠️ 收益/财务 oracle 输入冻结失败：{type(_or_exc).__name__}: {_or_exc}", file=sys.stderr)
    # v460 P1a：冻结全部 oracle 序列的逐日扩张分位历史（生产侧），供独立审计逐点复算。
    try:
        import gzip as _gzip
        from stats import percentile as _prod_pct
        _hist: dict[str, dict[str, list[Any]]] = {}
        for _key in sorted(oracle_evidence):
            _ev = oracle_evidence[_key]
            _metrics: dict[str, list[Any]] = {}
            for _metric, _vals in (_ev.get("series") or {}).items():
                if isinstance(_vals, list) and _vals:
                    _metrics[_metric] = _prod_pct.expanding_percentiles_missing(_vals)
            if _metrics:
                _hist[_key] = _metrics
        _hobj = {"schema": "iia-screen-history-percentiles/1",
                 "window": 100, "series": _hist}
        _htmp = out_dir / "history_percentiles_full.json.gz.tmp"
        with _gzip.open(_htmp, "wb", compresslevel=6) as _hf:
            _hf.write(json.dumps(_hobj, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":")).encode("utf-8"))
        _htmp.replace(out_dir / "history_percentiles_full.json.gz")
    except Exception:  # noqa: BLE001
        pass

    def _csv(name: str, items: list[dict[str, Any]], cols: list[str]) -> None:
        tmp = out_dir / (name + ".tmp")
        with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(items)
        tmp.replace(out_dir / name)

    _csv("selected.csv", _selected_rows(selected),
         ["名次", "区域", "指数/ETF/规模", "最新正式份额日期", "最新官方净值日期", "最新收盘价日期",
          "持有", "A 综合/季", "当下估值/分位",
          "历史当下估值买入统计", "历史低估区买入统计", "业绩增长", "规模最大核验"])
    _csv("rejected.csv", [{"区域": r.area, "代码": r.code, "名称": r.name,
                           "否决原因": r.fail_reason, "说明": r.note} for r in rejected],
         ["区域", "代码", "名称", "否决原因", "说明"])
    try:
        (out_dir / "build_info.json").write_text(json.dumps({
            "build_id": os.environ.get("IIA_BUILD_ID", ""),
            "version": (BASE / "VERSION").read_text(encoding="utf-8").strip(),
            "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
            "target_unconfirmed": _unconf_areas,
            "target_confirmed": not _unconf_areas,
        }, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    except Exception:
        pass
    _csv("unjudged.csv", [{"区域": r.area, "代码": r.code, "名称": r.name,
                           "原因": r.fail_reason} for r in unjudged],
         ["区域", "代码", "名称", "原因"])
    _csv("size_unknown.csv", [{"区域": r.area, "代码": r.code, "名称": r.name,
                               "已确认ETF": (r.etf or {}).get("code", ""),
                               "说明": r.note} for r in size_unknown],
         ["区域", "代码", "名称", "已确认ETF", "说明"])

    _write_md(out_dir, rows, counts)
    _write_html(out_dir, rows, counts)
    # v446：claims 的唯一生产快照；审计器独立核对 HTML/CSV/Markdown 三面。
    try:
        import claims as _claims
        _day = out_dir.name
        _report_date = (f"{_day[:4]}-{_day[4:6]}-{_day[6:]}"
                        if len(_day) == 8 and _day.isdigit() else dt.date.today().isoformat())
        _ver = (BASE / "VERSION").read_text(encoding="utf-8").strip()
        _cl = _claims.claims_from_results(
            results_obj, version=_ver, report_date=_report_date,
            build_id=results_obj.get("build_id") or "")
        _claims.validate_claims(_cl)
        _atomic_write_text(out_dir / "claims.json",
                           json.dumps(_cl, ensure_ascii=False, sort_keys=True, indent=1) + "\n")
    except Exception as _claims_exc:  # noqa: BLE001 - 由独立审计硬阻断，不能静默签发
        _atomic_write_text(out_dir / "claims.json",
                           json.dumps({"schema": _claims.CLAIMS_SCHEMA,
                                       "error": f"{type(_claims_exc).__name__}: {_claims_exc}"},
                                      ensure_ascii=False, indent=1) + "\n")
    return counts


def _write_md(out_dir, rows, counts):
    lines = [f"# 选指报告 {dt.date.today().isoformat()}", ""]
    _area_names = {"cn": "A股", "hk": "港股", "us": "美股"}
    _ends = counts.get("data_end_by_area") or {}
    _days = counts.get("latest_trading_day_by_area") or {}
    _ac = counts.get("counts_by_area") or {}
    _wb = {r.area: r.valuation_window for r in rows if r.valuation_window}
    _unconf = set(_unconfirmed_areas())
    _mode = counts.get("date_mode") or _vw.date_mode(RUN_END is not None)
    _shown = _days or _ends
    _date_text = " · ".join(
        _vw.area_date_fact(_area_names.get(a, a), _ac.get(a, "—"), _shown[a], _wb.get(a),
                           unconfirmed=(a in _unconf), mode=_mode)
        for a in ("cn", "hk", "us") if a in _shown)
    lines += ["**五条同时满足才入选；有明确失败原因才否决；资料没取全记“资料不全”，不构成否决。**",
              f"**{_date_text or counts.get('data_cutoff', '')}。**", ""]
    _lag = counts.get("data_lag_rows") or []
    if _lag:
        lines += ["**最新数据日期落后/不一致行（不计入已判定）**：" + "、".join(
            f"{x.get('area')}:{x.get('code')}（{x.get('data_end') or '缺失'} vs 目标 {x.get('target')}）"
            for x in _lag[:50]) + "。", ""]
    lines += ["第三列=当前低分位窗口；第四列=全历史低区。净期望=持有N季度平均收益（扣费后）；真实收益中位=样本中位数（扣费后）；实际收益=点位涨跌（扣费前）。归因Δln=估值贡献+反推基本面；反推基本面=真实基本面+残差；分红单列。基金净资产规模（估算）=最新正式披露总份额×最新已公布官方单位净值，并标注最新正式份额日期与最新官方净值日期；最新官方净值可早于最新交易日，但按最新数据日期展示。规模最大核验：只在资料完整且全部条件达标的ETF中按未舍入规模选最大；存在资料不全且无法排除规模更大或同规模更优的候选时，仍入选但标“未证实为该指数规模最大的合格 ETF”。PC估值排序：非负值在前、负值在后、同号内升序，负值按更高估值处理。", ""]
    lines += [f"- 本次 {counts['total']} 只：判定 {counts['judged']}（入选 {counts['selected']} / 否决 {counts['rejected']}）、"
              f"资料不全 {counts['unjudged']}（其中规模未核实 {counts['size_unknown']}）。",
              f"- 参数：{json.dumps(PARAMS, ensure_ascii=False)}", ""]
    sel = _selected_rows([r for r in rows if r.status == "selected"])
    lines += ["## 入选清单", ""]
    if sel:
        lines.append("| 名次 | 指数/ETF/规模 | 最新正式份额日期 | 最新官方净值日期 | 最新收盘价日期 | A 综合/季 | 当下估值/分位 | 历史当下估值买入统计 | 历史低估区买入统计 | 业绩增长 | 规模最大核验 |")
        lines.append("|---:|---|---|---|---|---:|---|---|---|---|---|")
        for x in sel:
            first = str(x["指数/ETF/规模"]).replace("\n", "<br>")
            a = str(x.get("A 综合/季", "")).replace("\n", "<br>")
            val = str(x["当下估值/分位"]).replace("\n", "<br>")
            c4 = str(x["历史当下估值买入统计"]).replace("\n", "<br>")
            c5 = str(x["历史低估区买入统计"]).replace("\n", "<br>")
            c6 = str(x.get("业绩增长", "")).replace("\n", "<br>")
            alert = str(x.get("规模最大核验", "")).replace("\n", "<br>")
            lines.append(f"| {x.get('名次', '')} | {first} | {x.get('最新正式份额日期', '')} | {x.get('最新官方净值日期', '')} | {x.get('最新收盘价日期', '')} | {a} | {val} | {c4} | {c5} | {c6} | {alert} |")
    else:
        lines.append("（本次无入选）")
    for title, st in (("否决清单", "rejected"), ("资料不全清单", "unjudged")):
        lines += ["", f"## {title}", ""]
        items = [r for r in rows if r.status == st]
        if items:
            lines.append("| 指数 | 代码 | 原因 | 说明 |")
            lines.append("|---|---|---|---|")
            for r in items:
                lines.append(f"| {r.name} | {r.code} | {r.fail_reason} | {r.note} |")
        else:
            lines.append("（无）")
    lines += ["", "## 规模未核实清单", ""]
    items = [r for r in rows if r.status == "size_unknown"]
    if items:
        lines.append("| 指数 | 代码 | 已确认 ETF | 说明 |")
        lines.append("|---|---|---|---|")
        for r in items:
            lines.append(f"| {r.name} | {r.code} | {(r.etf or {}).get('code', '')} | {r.note} |")
    else:
        lines.append("（无）")
    _atomic_write_text(out_dir / "report.md", "\n".join(lines) + "\n")


def _write_html(out_dir, rows, counts):
    esc = html.escape
    report_date = dt.date.today().isoformat()

    def table(items, cols):
        if not items:
            return "<p class='empty'>（无）</p>"
        head = "".join(f"<th>{esc(c)}</th>" for c in cols)
        body = ""
        for x in items:
            body += "<tr>" + "".join(
                f"<td>{esc(str(x.get(c, ''))).replace(chr(10), '<br>')}</td>"
                for c in cols) + "</tr>"
        return f"<div class='table-wrap'><table class='plain'><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"

    sel_rows = _selected_rank([r for r in rows if r.status in ("selected",)])
    for r in sel_rows:
        r.a_speed = _a_speed(r)
    holdings = _load_holdings()
    held_items = [(c, h) for c, h in holdings.items()
                  if str(h.get("state") or "held") == "held"]
    watch_items = [(c, h) for c, h in holdings.items()
                   if str(h.get("state") or "held") == "watch"]
    held_codes = {c for c, _ in held_items}
    watch_codes = {c for c, _ in watch_items}

    prev_date, prev_rows = _load_previous_snapshot(out_dir)
    prev_sel = [r for r in prev_rows if r.status == "selected"]
    prev_by = {r.code: r for r in prev_rows}
    curr_codes = {r.code for r in sel_rows}
    prev_codes = {r.code for r in prev_sel}
    new_codes = (curr_codes - prev_codes) if prev_date else set()
    drop_codes = (prev_codes - curr_codes) if prev_date else set()
    def _market_ranks(items):
        return {x.code: i for i, x in enumerate(_selected_rank(list(items)), 1)}

    curr_rank = _market_ranks(sel_rows)
    prev_rank = _market_ranks(prev_sel)

    def _change_flags(r: Row) -> list[str]:
        flags: list[str] = []
        if not prev_date:
            return flags
        p = prev_by.get(r.code)
        if r.code in new_codes:
            flags.append("本期新进")
        if p is None:
            return flags
        if r.code in prev_rank and r.code in curr_rank and prev_rank[r.code] != curr_rank[r.code]:
            pn, cn = prev_rank[r.code], curr_rank[r.code]
            flags.append(f"全市场 A 排名 {pn}→{cn}")
        old_low = "/".join(p.low_metrics) or "—"
        new_low = "/".join(r.low_metrics) or "—"
        if old_low != new_low:
            flags.append(f"低估指标 {old_low}→{new_low}")
        for m in ("PE", "PB", "PS"):
            a, b = (p.current_pcts or {}).get(m), (r.current_pcts or {}).get(m)
            if a is None or b is None:
                continue
            if abs(float(b) - float(a)) * 100 >= 0.1:
                flags.append(f"{m}分位 {a*100:.1f}%→{b*100:.1f}%")
        return flags

    change_rows: list[str] = []
    for r in sel_rows:
        flags = _change_flags(r)
        if not flags:
            continue
        kind = "本期新进" if r.code in new_codes else "调整"
        change_rows.append(
            "<tr><td class='hname'>" + esc(r.name) + "</td><td>" + esc(r.code) +
            "</td><td>" + kind + "</td><td>" + esc("；".join(flags)) + "</td></tr>")
    for code in sorted(drop_codes):
        r = prev_by.get(code)
        if r is None:
            continue
        change_rows.append(
            "<tr><td class='hname'>" + esc(r.name) + "</td><td>" + esc(code) +
            "</td><td>本期掉出</td><td>上期入选，本期未入选</td></tr>")

    change_section = ""
    if prev_date:
        change_section = (
            "<div class='section'><h2>本期变化 <span class='count'>" +
            str(len(change_rows)) + "</span></h2>"
            f"<p class='sub'>对比上期：{esc(prev_date)}；新进 {len(new_codes)}，掉出 {len(drop_codes)}。</p>"
            "<div class='hold-scroll'><table class='holdtable'><thead><tr>"
            "<th>指数</th><th>代码</th><th>类型</th><th>变化</th></tr></thead><tbody>"
            + ("".join(change_rows) if change_rows else
               "<tr><td colspan='4' class='hreason'>本期无变化</td></tr>")
            + "</tbody></table></div></div>"
        )

    # 持仓/关注计数条属于赘述，报告不再展示；实际持仓表保留。
    hold_strip = ""

    def _status_and_change(code: str) -> tuple[str, str, float | None]:
        r = next((x for x in rows if x.code == code), None)
        if r is None:
            return "不在本次清单", "未扫描", None
        if r.status != "selected":
            return "本次未入选", (r.fail_reason or r.note or "未通过"), None
        a = _a_speed(r)
        if not prev_date:
            return "仍在入选", "—", a
        if code in new_codes:
            return "仍在入选", "本期新进", a
        p = prev_by.get(code)
        if p is not None and code in prev_rank:
            pn = prev_rank[code]
            cn = curr_rank.get(code)
            d = pn - cn if cn is not None else 0
            return "仍在入选", (f"全市场 A 排名 {pn}→{cn}" if d else "排名不变"), a
        return "仍在入选", "—", a

    hrows: list[str] = []
    total_mv = 0.0
    total_pnl = 0.0
    for code, h in held_items:
        r = next((x for x in rows if x.code == code), None)
        state, change, a = _status_and_change(code)
        mv = h.get("market_value")
        if mv is not None:
            total_mv += float(mv)
        if h.get("pnl") is not None:
            total_pnl += float(h["pnl"])
        low = "/".join(r.low_metrics) if r is not None else "—"
        note = "；".join(x for x in (str(h.get("note") or ""), str(h.get("review") or "")) if x) or "—"
        hrows.append(
            "<tr data-code='" + esc(code) + "'><td class='hname'>" + esc(str(h.get("name") or (r.name if r else code))) +
            "<span class='hold-badge'>已持有</span></td>"
            f"<td>{esc(str(h.get('etf') or '—'))}</td><td>{esc(state)}</td>"
            f"<td>{_pct2(a) if a is not None else '—'}</td>"
            f"<td>{esc(low)}</td><td class='hreason'>{esc(change + '；' + note if note != '—' else change)}</td></tr>")

    overlap_html = ""
    if held_items:
        cset: dict[str, set[str]] = {}
        cerr: list[str] = []
        for code, _ in held_items:
            hr = next((x for x in rows if x.code == code), None)
            s, err = _constituent_set(code, hr.area if hr else "cn")
            if s:
                cset[code] = s
            elif err:
                cerr.append(f"{code}: {err}")
        if len(cset) >= 2:
            names = {code: str(h.get("name") or code) for code, h in held_items}
            pairs = []
            codes = list(cset)
            for i, a in enumerate(codes):
                for b in codes[i + 1:]:
                    inter = cset[a] & cset[b]
                    if inter:
                        pairs.append((names.get(a, a), names.get(b, b), len(inter),
                                      len(inter) / len(cset[a]) * 100,
                                      len(inter) / len(cset[b]) * 100))
            if pairs:
                pair_rows = "".join(
                    f"<tr><td>{esc(a)}</td><td>{esc(b)}</td><td>{n}</td>"
                    f"<td>{pa:.1f}%</td><td>{pb:.1f}%</td></tr>"
                    for a, b, n, pa, pb in pairs)
                overlap_html = (
                    "<div class='overlap-title'>成分股重叠</div>"
                    "<div class='table-wrap'><table class='holdtable'><thead><tr>"
                    "<th>指数 A</th><th>指数 B</th><th>共同样本</th><th>占 A</th><th>占 B</th>"
                    "</tr></thead><tbody>" + pair_rows + "</tbody></table></div>")
            else:
                overlap_html = "<div class='overlap-title'>成分股重叠：未发现共同样本</div>"
        elif cerr:
            overlap_html = "<div class='overlap-title'>成分股重叠：样本不可用（" + esc("；".join(cerr)) + "）</div>"
        else:
            overlap_html = "<div class='overlap-title'>成分股重叠：样本不足</div>"

    hold_section = ""
    if held_items:
        dup = len(held_items) - len({c for c, _ in held_items})
        overlap = ("指数层面：" + (f"发现 {dup} 个重复" if dup else f"{len(held_items)} 个不同指数，无重复")
                   + "；成分股重叠见下表")
        hold_section = (
            "<div class='section'><h2>我的持仓 <span class='count'>" + str(len(held_items)) + "</span></h2>"
            + f"<div class='hold-overlap'>{esc(overlap)}</div>"
            "<div class='hold-scroll'><table class='holdtable'><thead><tr>"
            "<th>持仓标的</th><th>跟踪标的</th><th>本次状态</th><th>A 综合/季</th>"
            "<th>低估值指标</th><th>变化 / 说明</th>"
            "</tr></thead><tbody>" + "".join(hrows) + "</tbody></table></div>"
            + overlap_html + "</div>"
        )

    watch_section = ""
    if watch_items:
        wrows = []
        for code, h in watch_items:
            r = next((x for x in rows if x.code == code), None)
            selected = bool(r and r.status == "selected")
            wrows.append(
                "<tr data-code='" + esc(code) + "'><td class='hname'>" +
                esc(str(h.get("name") or (r.name if r else code))) +
                "<span class='watch-badge'>已关注</span></td>"
                f"<td>{esc(str(h.get('etf') or '—'))}</td>"
                f"<td>{'本次入选' if selected else '本次未入选'}</td>"
                f"<td>{_pct2(_a_speed(r)) if selected and r else '—'}</td>"
                "<td><button type='button' class='watch-remove' data-code='" +
                esc(code) + "'>移除</button></td></tr>")
        watch_section = (
            "<div class='section'><h2>我的关注 <span class='count'>" + str(len(watch_items)) + "</span></h2>"
            "<p class='sub'>仅观察，不代表持仓。点入选清单星标可临时加入本页关注。</p>"
            "<div class='hold-scroll'><table class='holdtable'><thead><tr>"
            "<th>关注标的</th><th>跟踪标的</th><th>本次状态</th><th>A 综合/季</th><th>操作</th>"
            "</tr></thead><tbody>" + "".join(wrows) + "</tbody></table></div></div>"
        )

    def _sel_tools() -> str:
        return (
            "<div class='sel-tools'><b>筛选</b>"
            f"<button type='button' class='sel-filter active' data-kind='all'>全部 {len(sel_rows)}</button>"
            f"<button type='button' class='sel-filter' data-kind='held'>已持有 {len(held_codes)}</button>"
            f"<button type='button' class='sel-filter' data-kind='watch'>已关注 <span id='watch-btn-count'>{len(watch_codes)}</span></button>"
            "</div>"
        )

    # 供 JS 使用
    watch_json = json.dumps(sorted(watch_codes), ensure_ascii=False)
    held_json = json.dumps(sorted(held_codes), ensure_ascii=False)

    sel = _selected_rows(sel_rows)
    rej = [{"名称/代码": f"{r.name} {r.code}", "否决原因": r.fail_reason, "说明": r.note}
           for r in rows if r.status == "rejected"]
    unj = [{"名称/代码": f"{r.name} {r.code}", "原因": r.fail_reason}
           for r in rows if r.status == "unjudged"]
    unk = [{"名称/代码": f"{r.name} {r.code}", "已确认ETF": (r.etf or {}).get("code", ""),
            "说明": r.note} for r in rows if r.status == "size_unknown"]

    def _pct_cell(txt):
        raw = str(txt or "").strip()
        if not raw or raw == "—":
            return "<td class='metric one' title='—'><span class='na'>—</span></td>"
        parts = [x.strip() for x in raw.split(" / ", 1)]
        pct = parts[0]
        val = parts[1] if len(parts) > 1 else ""
        try:
            num = float(pct.rstrip("%"))
        except ValueError:
            num = 999
        cls = "z-low" if num <= 20 else "z-low2" if num <= 35 else "z-mid" if num <= 65 else "z-high2" if num <= 80 else "z-high"
        try:
            pshow = f"{num:.1f}%"
        except Exception:  # noqa: BLE001
            pshow = pct
        try:
            vshow = f"{float(val):.1f}×"
        except Exception:  # noqa: BLE001
            vshow = (val + "×") if val else ""
        return (f"<td class='metric' title='{esc(pct)} / {esc(val)}'>"
                f"<span class='metric-pct {cls}'>{esc(pshow)}</span>"
                f"<span class='metric-val'>{esc(vshow)}</span></td>")

    def _name_cell(txt):
        raw = str(txt or "").strip()
        parts = raw.rsplit(" ", 1)
        if len(parts) == 2 and any(ch.isdigit() for ch in parts[1]):
            return (f"<td class='name-cell'><div class='name'>{esc(parts[0])}</div>"
                    f"<div class='code'>{esc(parts[1])}</div></td>")
        return f"<td class='name-cell'><div class='name'>{esc(raw)}</div></td>"

    def _etf_cell(txt):
        raw = str(txt or "").strip()
        parts = raw.split(" ", 1)
        if len(parts) == 2 and parts[0].isdigit():
            return (f"<td class='etf-cell'><span class='etf-code'>{esc(parts[0])}</span>"
                    f"<div class='etf-name'>{esc(parts[1])}</div></td>")
        return f"<td class='etf-cell'><div class='etf-name'>{esc(raw)}</div></td>"

    def _etf_size_cell(txt, size):
        raw = str(txt or "").strip()
        parts = raw.split(" ", 1)
        code = parts[0] if len(parts) == 2 and parts[0].isdigit() else ""
        name = parts[1] if code else raw
        badge = f"<span class='etf-code'>{esc(code)}</span>" if code else ""
        return (f"<td class='etf-cell'>{badge}<div class='etf-name'>{esc(name)}</div>"
                f"<div class='etf-size-big'>{esc(str(size or '—'))}</div></td>")

    selected_html = ""
    for sel_idx, (x, r) in enumerate(zip(sel, sel_rows), 1):
        name, code, ecode, ename, size_txt = _index_etf_lines(x)
        held_mark = ("<span class='hold-badge'>已持有</span>" if r.code in held_codes else "")
        watch_mark = ("<span class='watch-badge'>已关注</span>" if r.code in watch_codes else "")
        watch_star = (
            f"<button type='button' class='watch-star' data-code='{esc(r.code)}' "
            f"title='加入/移除本页关注'>☆</button>")
        first_html = (
            f"<td class='idxcell' rowspan='3'>"
            f"<div class='idx-rank'>全市场 A 第 {sel_idx} 名</div>"
            f"<div class='idx-name'>{esc(name)}{held_mark}{watch_mark}{watch_star}</div>"
            f"<div class='idx-code'>{esc(code)}</div>"
            f"<div class='idx-etfcode'>{esc(ecode)}</div>"
            f"<div class='idx-etfname'>{esc(ename)}</div>"
            f"<div class='idx-size'>{esc(size_txt)}</div>"
            f"<div style='font-size:10px;color:#4c5d51;margin-top:3px;line-height:1.4'>"
            f"最新正式份额日期：{esc(str(x.get('最新正式份额日期') or '—'))}<br>"
            f"最新官方净值日期：{esc(str(x.get('最新官方净值日期') or '—'))}<br>"
            f"最新收盘价日期：{esc(str(x.get('最新收盘价日期') or '—'))}</div>"
            + (f"<div style='font-size:10px;color:#9a5b13;margin-top:3px;line-height:1.4'>⚠ {esc(r.note)}</div>"
               if r.note else "")
            +
            f"</td>"
        )
        c6parts = (r.c6 or {}).get("parts", {})
        for k, m in enumerate(("PE", "PB", "PS")):
            pct = r.current_pcts.get(m)
            val = (r.current_values or {}).get(m)
            vs = "—" if val is None else f"{val:.1f}×"
            ps = "—" if pct is None else f"{pct * 100:.1f}%"
            pcls = "pct-low" if pct is not None and pct <= PARAMS["low_zone"] else ""
            vline = (f"<div class='vline'><b>{m}</b><span>{vs}</span>"
                     f"<span class='{pcls}'>{ps}</span></div>")
            cond3 = (_condition_html(r.c4, [m]) if m in r.c4_metrics
                     else "<span class='cond-na'>—</span>")
            cond4 = _condition_html(r.c5, [m])
            c6_text = c6parts.get(m, "—") if m in r.low_metrics else "—"
            if c6_text and c6_text != "—" and "：" in c6_text:
                glabel, _, gval = c6_text.partition("：")
                gcls = "pos" if gval.startswith("+") else ("neg" if gval.startswith("-") else "")
                streak = (r.c6 or {}).get("streaks", {}).get(m, 0)
                c6_inner = (f"<div class='glabel'>{esc(glabel)}</div>"
                            f"<div class='gnum {gcls}'>{esc(gval)}</div>"
                            f"<div class='gstreak'>连涨{int(streak)}季</div>")
            else:
                c6_inner = "<div class='gna'>—</div>"
            c6_cell = f"<td class='c6cell'>{c6_inner}</td>"
            cells = (f"<td class='valcell'>{vline}</td>"
                     f"<td class='cond'>{cond3}</td>"
                     f"<td class='cond'>{cond4}</td>"
                     f"{c6_cell}")
            row_attr = f" class='sel-row' data-code='{esc(r.code)}' data-rank='{sel_idx}'"
            if k == 0:
                selected_html += "<tr" + row_attr + ">" + first_html + cells + "</tr>"
            else:
                selected_html += "<tr" + row_attr + ">" + cells + "</tr>"

    if not sel_rows:
        selected_html = "<tr><td colspan='5' class='empty'>（本次无入选）</td></tr>"

    rank_html = ""
    for i, r in enumerate(sel_rows, 1):
        cmean, cmed = _speed_stats(r, "c4")
        hmean, hmed = _speed_stats(r, "c5")
        true_med = _true_median_stat(r)
        a = (cmean + true_med) / 2.0
        rank_html += (
            "<tr>"
            f"<td class='rk'>{i}</td>"
            f"<td class='ra'>{esc(AREA_LABEL.get(r.area, r.area))}</td>"
            f"<td class='rn'>{esc(r.name)} <span class='rc'>{esc(r.code)}</span></td>"
            f"<td class='rn'>{len(r.low_metrics)}</td>"
            f"<td><b>{_pct2(a)}</b></td>"
            f"<td>{_pct2(cmean)}</td><td>{_pct2(true_med)}</td>"
            f"<td>{_pct2(cmed)}</td>"
            f"<td>{_pct2(hmean)}</td><td>{_pct2(hmed)}</td>"
            f"<td class='rh'>{_hist_note(cmean, cmed, hmean, hmed)}</td>"
            "</tr>"
        )
    rank_panel = (
        "<div class='rank-panel' id='rankcalc'><div class='table-wrap'>"
        "<table class='rankcalc'><thead><tr>"
        "<th>名次</th><th>区域</th><th>指数</th><th>低估数</th><th>A 综合/季</th>"
        "<th>净期望均值/季</th><th>真实中位/季</th><th>C 中位/季</th>"
        "<th>H 均值/季</th><th>H 中位/季</th>"
        "<th>历史佐证</th></tr></thead><tbody>" + rank_html + "</tbody></table></div></div>"
    )

    css = r"""
    :root{--bg:#f6f3ea;--panel:#fffdf8;--panel2:#f7f3e9;--line:#e4ddcd;
      --text:#1e2b22;--muted:#6d7a6e;--accent:#2f6b47;--good:#1d7d52;
      --warn:#a66a18;--bad:#b23a34}
    body{background:
      radial-gradient(1100px 620px at 8% -10%,#e8f0df 0%,transparent 58%),
      radial-gradient(900px 520px at 100% 0%,#f7e9d9 0%,transparent 55%),var(--bg);
      color:var(--text);font:13.5px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI",
      "Noto Sans CJK SC","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
    .wrap{max-width:1680px;margin:0 auto;padding:34px 28px 70px}
    .top{margin:0 0 8px}
    h1{font-family:Georgia,"Songti SC","Noto Serif CJK SC",serif;font-size:36px;
      line-height:1.18;letter-spacing:-.9px;color:#1b2b21;margin:0 0 6px}
    .date{color:#fffdf7;background:#20352a;border:0;font-size:12px;font-weight:700;
      padding:4px 11px;border-radius:999px;margin-left:8px;vertical-align:middle}
    .sub{color:#738176;font-size:12px;margin:0}
    h2{font-family:Georgia,"Songti SC",serif;font-size:23px;color:#1e3025;
      margin:0 0 6px;letter-spacing:-.2px;display:flex;align-items:center;gap:8px}
    .count{display:inline-flex;align-items:center;justify-content:center;min-width:26px;
      height:22px;padding:0 8px;border-radius:999px;background:#e7f1e6;
      color:#2f6b47;font-size:11.5px;font-weight:800}
    .section{margin-top:30px}
    .kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;
      margin:16px 0 18px;background:rgba(255,253,248,.7);border:1px solid var(--line);
      border-radius:14px;padding:7px}
    .kpi{display:flex;align-items:baseline;gap:8px;background:#fbf8ef;
      border:1px solid #e8e1d2;border-radius:10px;padding:8px 11px}
    .kpi b{display:inline;color:#6f7c71;font-size:10px;font-weight:700;white-space:nowrap}
    .kpi strong{font-size:19px;font-weight:750;color:#23382a;line-height:1.1}
    .kpi.good{border-left:2px solid var(--good)}.kpi.good strong{color:var(--good)}
    .kpi.warn{border-left:2px solid var(--warn)}.kpi.warn strong{color:var(--warn)}
    .kpi.gap{border-left:2px solid #c58a27;background:linear-gradient(135deg,#fffaf0,#fffdf7);cursor:help;position:relative}
    .kpi.gap strong{color:#9a5b13}
    .kpi.gap .gap-info{display:inline-flex;align-items:center;justify-content:center;width:15px;height:15px;margin-left:3px;border:1px solid #d9a441;border-radius:50%;font-size:10px;color:#9a5b13;vertical-align:1px}
    .kpi.gap .gap-more{margin-left:auto;color:#9a5b13;font-size:10px;font-weight:750;text-decoration:none;white-space:nowrap;border-bottom:1px dashed #d9a441}
    .kpi.gap .gap-more:hover{color:#6b4d14}
    .kpi.gap .gap-tip{display:none;position:absolute;left:0;top:calc(100% + 9px);width:360px;max-width:min(86vw,420px);padding:13px 15px;background:#fffdf8;border:1px solid #e4d3ae;border-radius:13px;box-shadow:0 16px 38px rgba(73,50,17,.18);z-index:120;text-align:left;font-size:12px;line-height:1.6;color:#314234}
    .kpi.gap:hover .gap-tip,.kpi.gap:focus-within .gap-tip,.kpi.gap.open .gap-tip{display:block}
    .kpi.gap .gap-tip:before{content:"";position:absolute;left:26px;top:-6px;width:10px;height:10px;background:#fffdf8;border-left:1px solid #e4d3ae;border-top:1px solid #e4d3ae;transform:rotate(45deg)}
    .gap-tip .tip-title{font-weight:800;color:#6b4d14;font-size:12.5px;margin-bottom:8px}
    .gap-tip ul{list-style:none;margin:0;padding:0;display:grid;gap:8px}
    .gap-tip li{display:flex;align-items:flex-start;gap:7px;margin:0;padding:0;background:none;border:0;box-shadow:none}
    .gap-tip li .tip-dot{flex:0 0 6px;width:6px;height:6px;margin-top:7px;border-radius:50%;background:#c58a27}
    .gap-tip li b{display:block;color:#23382a;font-size:12px;line-height:1.45;white-space:normal}
    .gap-tip li .tip-why{display:block;color:#7a5a22;font-size:11.5px;line-height:1.5;margin-top:1px;white-space:normal}
    .gap-tip .tip-foot{margin-top:9px;padding-top:8px;border-top:1px dashed #eadcbe;color:#858f84;font-size:10.5px}
    @media(max-width:900px){.kpi.gap .gap-more{display:none}.kpi.gap .gap-tip{width:min(88vw,360px)}}
    @media print{.kpi.gap .gap-tip{display:none!important}}
    .table-wrap{background:var(--panel);border:1px solid var(--line);border-radius:16px;
      box-shadow:0 12px 32px rgba(60,50,25,.06);margin-top:14px;overflow:auto}
    table.selected{font-size:11.5px;background:var(--panel)}
    table.selected thead th{background:#efe9dc;color:#536656;border-bottom:2px solid #ddd3c0;
      font-size:10px;font-weight:700;padding:9px 8px;letter-spacing:.02em;position:sticky;top:0;z-index:4}
    table.selected thead tr:first-child th{text-align:center}
    table.selected thead th:first-child{text-align:left}
    table.selected td{border-bottom:1px solid #ece6d8;padding:8px 8px;vertical-align:top;background:var(--panel)}
    table.selected tbody tr:nth-child(even) td{background:#fbf8f0}
    table.selected tbody tr:hover td:not(.idxcell){background:#f2f7ee}
    table.selected td:first-child,table.selected th:first-child{position:sticky;left:0;z-index:3;
      background:#fcfaf5;box-shadow:1px 0 0 #e8e0d0}
    table.selected thead th:first-child{background:#efe9dc;z-index:5}
    table.selected td:nth-child(-n+5){padding:6px 6px}
    .name{color:#1f3326;font-size:11.5px;font-weight:700;white-space:normal;line-height:1.25}
    .code{color:#869289;font-size:9.5px;margin-top:2px}
    .metric{padding:5px 3px!important;text-align:left;white-space:nowrap}
    .metric-pct{display:block;font-size:10.5px;font-weight:750;line-height:1.35;
      padding:0 3px;border-radius:4px;width:max-content}
    .metric-val{display:block;color:#7e8b81;font-size:9px;line-height:1.3;margin-top:1px}
    .z-low{color:#052e16;background:#86efac}.z-low2{color:#1a2e05;background:#bef264}
    .z-mid{color:#334155;background:#e2e8f0}.z-high2{color:#451a03;background:#fcd34d}
    .z-high{color:#450a0a;background:#fca5a5}
    .lowcell{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
    .lowtext{display:inline-block;max-width:fit-content;color:#2f6b47;background:#e7f1e6;
      border:1px solid #c7ddca;border-radius:4px;padding:0 4px;font-size:8.5px;white-space:nowrap}
    .etf-code{display:inline-block;color:#23506b;background:#e8f2f7;border:1px solid #c7dce8;
      border-radius:5px;padding:0 4px;font-size:9.5px}
    .etf-name{color:#4c5d51;font-size:10.5px;margin-top:3px;line-height:1.35}
    .etf-size-big{color:#1e3828;font-size:12px;font-weight:750;margin-top:4px}
    table.selected thead th.condcol{width:252px;min-width:252px;max-width:252px}
    table.selected thead th.c6col{width:190px;min-width:190px;max-width:190px}
    table.selected{min-width:1120px;table-layout:fixed}
    table.selected th:nth-child(1){width:205px}
    table.selected th:nth-child(2){width:112px}
    table.selected th:nth-child(3),table.selected th:nth-child(4){width:335px}
    table.selected th:nth-child(5){width:165px}
    td.idxcell{width:205px;min-width:205px;max-width:205px;padding:10px 9px;
      background:linear-gradient(180deg,#fcfaf4,#f6f1e5)!important;vertical-align:middle}
    .idx-name{font-size:13px;font-weight:800;color:#1e3828;line-height:1.3}
    .idx-rank{font-size:8.5px;color:#8a611c;font-weight:750;line-height:1.3;margin-bottom:2px;white-space:nowrap}
    .idx-code{font-size:10px;color:#7c8a7f;letter-spacing:.03em;margin:1px 0 6px}
    .idx-etfcode{display:inline-block;font-size:10px;font-weight:700;color:#23506b;
      background:#e8f2f7;border:1px solid #c7dce8;border-radius:5px;padding:0 5px}
    .idx-etfname{font-size:10.5px;color:#4c5d51;line-height:1.35;margin-top:3px}
    .idx-size{font-size:13px;font-weight:800;color:#1e3828;margin-top:4px;
      font-variant-numeric:tabular-nums}
    td.cond{width:335px;min-width:335px;max-width:335px;padding:6px 7px}
    td.c6cell{width:165px;min-width:165px;max-width:165px}
    td.valcell{width:112px;min-width:112px;max-width:112px;padding:8px 7px;
      font-variant-numeric:tabular-nums;vertical-align:middle}
    .vline{display:block;font-size:11px;line-height:1.35;white-space:nowrap}
    .vline b,.vline span{display:block}
    .vline b{color:#536656;font-size:10px;font-weight:700;line-height:1.2}
    .vline .vval{color:#1e3828;font-weight:750;font-size:11.5px}
    .vline .pct-low{color:#1d7d52;font-weight:800;background:#e7f3ea;border-radius:4px;padding:0 4px;width:max-content}
    td.c6cell{white-space:normal;width:190px;min-width:190px;max-width:190px;
      padding:6px 7px;color:#3f6650;font-size:10.5px;line-height:1.45;
      background:#f5f9f2 !important}
    td.c6cell .na{color:#9aa498}
    td.cond{white-space:normal;width:252px;min-width:252px;max-width:252px;padding:5px 6px}
    .cond-item{background:#fbf8ef;border:1px solid #ebe3d3;border-left:2px solid #8eb79a;
      border-radius:7px;padding:5px 7px 4px;margin:3px 0}
    .cond-top{display:grid;grid-template-columns:auto minmax(48px,48px) minmax(0,1fr);
      align-items:center;gap:5px;font-size:11px;color:#2c4635;line-height:1.28}
    .cond-top b{color:#1e3828;white-space:nowrap}
    .cond-pair{justify-self:end;text-align:right;white-space:nowrap;
      color:#5b7162;font-size:10px;font-variant-numeric:tabular-nums;
      background:#f0ece1;padding:0 5px;border-radius:999px}
    .cond-line{display:flex;align-items:baseline;gap:5px;flex-wrap:wrap;color:#6b796e;
      font-size:10.5px;line-height:1.42;margin-top:1px}
    .cond-k{color:#8b978d;font-size:9px;min-width:30px;flex:0 0 30px}
    .cond-ev{color:#2d5740;font-size:10.5px}
    .cond-ev .cond-k{color:#397a53}
    .cond-sep{color:#9aa498;font-size:8.5px;margin-left:6px}
    .cond-divline{color:#397a53}
    details summary{color:#4b7a5c;font-size:9.5px;cursor:pointer;margin-top:2px}
    .cond-extra{color:#7d8b80;font-size:9.5px;margin-top:2px;line-height:1.42}
    .cond-na{color:#9aa498}
    details.fold{margin-top:18px;border:1px solid var(--line);border-radius:14px;
      background:var(--panel);overflow:hidden;box-shadow:0 5px 18px rgba(60,50,25,.035)}
    details.fold>summary{list-style:none;cursor:pointer;display:flex;align-items:center;gap:8px;
      padding:10px 14px;color:#2c4635;font-size:13px;font-weight:700}
    details.fold>summary::-webkit-details-marker{display:none}
    details.fold>summary:before{content:"▸";color:#7cae89;font-size:12px}
    details.fold[open]>summary:before{content:"▾"}
    details.fold>summary b{color:#7c8a7f;font-size:11px;font-weight:650}
    details.fold>summary .fold-hint{margin-left:auto;color:#98a399;font-size:10px}
    details.fold .fold-body{padding:0 10px 10px}
    details.fold .table-wrap{margin-top:2px;border:0;box-shadow:none}
    .empty-line{color:#7c8a7f;font-size:11px;margin-top:14px;padding:8px 11px;
      background:#fbf8ef;border:1px dashed #ddd5c5;border-radius:9px}
    .empty-line b{color:#2c4635}
    table.plain{background:var(--panel);font-size:11.5px}
    table.plain th{background:#efe9dc;color:#536656;border-bottom:2px solid #ddd3c0;text-align:left}
    table.plain td{border-bottom:1px solid #ece6d8;color:#4b5d50;text-align:left}
    table.plain tbody tr:nth-child(even) td{background:#fbf8f0}
    .empty{color:#8b978d;padding:16px}
    .foot{color:#8e9a90;font-size:10.5px;margin-top:34px;border-top:1px solid #e4ddcd;padding-top:14px}
    @media(max-width:900px){.wrap{padding:22px 12px 50px}.kpis{grid-template-columns:repeat(2,1fr)}
      h1{font-size:28px}.date{font-size:10px}}
    """

    def fold(title, count, body, cls=""):
        return (f"<details class='fold {cls}'><summary><span>{title}</span>"
                f"<b>{count}</b><span class='fold-hint'>点击展开</span></summary>"
                f"<div class='fold-body'>{body}</div></details>")

    tail = []
    if rej:
        tail.append(fold("否决清单", len(rej), table(rej, ["名称/代码", "否决原因", "说明"])))
    if unj:
        tail.append("<div id='gap-list'>" + fold("资料不全清单", len(unj), table(unj, ["名称/代码", "原因"])) + "</div>")
    if unk:
        tail.append(fold("规模未核实清单", len(unk), table(unk, ["名称/代码", "已确认ETF", "说明"])))
    empty_n = []
    if not unj:
        empty_n.append("资料不全 <b>0</b>")
    if empty_n:
        tail.append(f"<div class='empty-line'>{' · '.join(empty_n)}</div>")
    tail_sections = "".join(tail)

    css += r"""
    table.selected{min-width:932px!important;table-layout:fixed!important}
    table.selected th:nth-child(1){width:120px!important}
    table.selected th:nth-child(2){width:72px!important}
    table.selected th:nth-child(3),table.selected th:nth-child(4){width:320px!important}
    table.selected th:nth-child(5){width:100px!important}
    table.selected th:nth-child(n+2),table.selected td:nth-child(n+2){text-align:left!important}
    td.idxcell{width:120px!important;min-width:120px!important;max-width:120px!important;
      padding:5px 6px!important;vertical-align:middle!important}
    .idx-head{display:flex;align-items:baseline;gap:4px;flex-wrap:nowrap;line-height:1.15}
    .idx-name{font-size:11px!important;font-weight:800;white-space:nowrap}
    .idx-code{font-size:8px!important;color:#8a978b;margin-left:auto}
    .idx-etf{display:flex;align-items:baseline;gap:3px;margin-top:2px;line-height:1.2;overflow:hidden}
    .idx-etfcode{font-size:8px!important;padding:0 3px!important}
    .idx-etfname{font-size:8.5px!important;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .idx-size{font-size:11px!important;font-weight:800;margin-top:2px;line-height:1.15}
    td.valcell{width:72px!important;min-width:72px!important;max-width:72px!important;
      padding:9px 3px 3px!important;text-align:left!important;vertical-align:top!important}
    .vline{display:flex;flex-direction:column;align-items:flex-start;gap:0;line-height:1.12}
    .vline b{font-size:11px!important;letter-spacing:.06em}
    .vline .vval{font-size:13px!important;font-weight:800}
    .vline .pct-low{font-size:11px!important;padding:0 3px!important;margin-top:0}
    td.cond{width:320px!important;min-width:320px!important;max-width:320px!important;
      padding:4px 5px!important;vertical-align:top!important}
    td.c6cell{width:100px!important;min-width:100px!important;max-width:100px!important;
      padding:9px 6px 3px!important;text-align:left!important;vertical-align:top!important}
    .glabel{font-size:9.5px!important;line-height:1.15;white-space:nowrap;color:#7d8b80}
    .gnum{font-size:13px!important;line-height:1.15;margin-top:0}
    .gstreak{font-size:9.5px!important;line-height:1.2;color:#6f8f78;margin-top:1px;white-space:nowrap}
    .gbypass{font-size:9.5px!important;line-height:1.2;color:#1d7d52;font-weight:800;white-space:nowrap}
    td.cond .cond-item{padding:3px 5px 2px!important;margin:2px 0!important}
    td.cond .cond-top{font-size:10px!important;line-height:1.15!important}
    td.cond .cond-line{font-size:9.5px!important;line-height:1.3!important;margin-top:1px!important;gap:4px!important}
    td.cond .cond-k{font-size:8.5px!important;min-width:28px!important}
    td.cond .cond-ev{font-size:10px!important}
    td.cond details summary{font-size:8.5px!important;margin-top:1px!important}
    td.cond .cond-extra{font-size:8.5px!important;line-height:1.35!important}

    """

    css += r"""
    table.selected th:nth-child(n+2),table.selected td:nth-child(n+2){text-align:left!important}
    table.selected th:nth-child(n+2){padding-left:9px!important}
    td.valcell{padding-left:9px!important;padding-right:3px!important}
    td.cond{padding-left:0!important;padding-right:0!important}
    td.cond .cond-item{padding-left:9px!important;padding-right:7px!important}
    td.c6cell{padding-left:9px!important;padding-right:4px!important}
    """

    css += r"""
    /* v219: same-line key metrics; fold attribution detail; narrower growth col */
    table.selected{min-width:900px!important}
    table.selected th:nth-child(3),table.selected th:nth-child(4){width:312px!important}
    td.cond{width:312px!important;min-width:312px!important;max-width:312px!important}
    table.selected th:nth-child(5){width:92px!important}
    td.c6cell{width:92px!important;min-width:92px!important;max-width:92px!important;
      padding-left:5px!important;padding-right:2px!important}
    td.c6cell .glabel{font-size:8px!important}
    td.c6cell .gnum{font-size:9.5px!important;margin-left:2px!important;font-weight:800!important}
    td.c6cell .gstreak{font-size:8px!important}
    td.cond .cond-nowrap{white-space:nowrap!important}
    td.cond .cond-wl{white-space:nowrap!important;font-size:8px!important;gap:4px!important}
    td.cond .cond-wl .cond-k{font-size:7.5px!important}
    td.cond .cond-attr{margin-top:1px!important}
    td.cond .cond-attr summary{font-size:7.5px!important;color:#8b978d!important;
      cursor:pointer;line-height:1.2;list-style:none}
    td.cond .cond-attr summary::-webkit-details-marker{display:none}
    td.cond .cond-attr summary:before{content:"▸ ";color:#9aa498}
    td.cond .cond-attr[open] summary:before{content:"▾ "}
    td.cond .cond-attr-row{padding-left:9px!important;font-size:8px!important;
      line-height:1.25!important;color:#6b796e!important;white-space:nowrap!important}
    """

    css += r"""
    /* v219 final table */
    table.selected{min-width:908px!important;table-layout:fixed!important}
    table.selected thead th{font-size:9.5px!important;font-weight:700!important;
      padding:6px 4px!important;white-space:nowrap!important;line-height:1.2!important;
      letter-spacing:.02em!important}
    table.selected th:nth-child(1){width:120px!important}
    table.selected th:nth-child(2){width:72px!important;font-size:9.5px!important}
    table.selected th:nth-child(3),table.selected th:nth-child(4){width:312px!important}
    table.selected th:nth-child(5){width:92px!important}
    td.idxcell{width:120px!important;min-width:120px!important;max-width:120px!important;
      padding:5px 6px!important;vertical-align:middle!important}
    td.valcell{width:72px!important;min-width:72px!important;max-width:72px!important;
      padding:5px 4px 4px!important;vertical-align:top!important;
      font-variant-numeric:tabular-nums}
    td.valcell .vline{display:flex!important;flex-direction:column!important;
      align-items:flex-start!important;gap:0!important;white-space:nowrap!important;
      line-height:1.08!important}
    td.valcell .vline b{display:block!important;font-size:8px!important;font-weight:650!important;
      color:#8a978b!important;letter-spacing:.13em!important;line-height:1.1!important}
    td.valcell .vline span{display:block!important}
    td.valcell .vline span:not(.pct-low){font-size:12px!important;font-weight:800!important;
      color:#1e3828!important;line-height:1.15!important;margin-top:1px!important}
    td.valcell .pct-low{display:inline-block!important;font-size:9px!important;font-weight:800!important;
      color:#1d7d52!important;background:#e9f4ec!important;border-radius:3px!important;
      padding:0 3px!important;margin-top:1px!important;line-height:1.35!important;
      width:max-content!important}
    td.cond{width:312px!important;min-width:312px!important;max-width:312px!important;
      padding:3px 5px 3px 8px!important;vertical-align:top!important}
    td.cond .cond-item{background:none!important;border:0!important;border-radius:0!important;
      box-shadow:none!important;padding:2px 0!important;margin:0!important}
    td.cond .cond-item + .cond-item{border-top:1px solid #eee7d8!important;
      margin-top:3px!important;padding-top:3px!important}
    td.cond .cond-top{display:flex!important;align-items:baseline!important;gap:6px!important;
      flex-wrap:wrap!important;line-height:1.2!important}
    td.cond .cond-pair{background:none!important;border:0!important;border-radius:0!important;
      padding:0!important;color:#5b7162!important}
    td.cond .cond-sample{font-size:8.5px!important;color:#6f8f78!important;white-space:nowrap!important}
    td.cond .cond-flags{display:none!important}
    td.cond .cond-line{display:flex!important;align-items:baseline!important;gap:4px!important;
      flex-wrap:wrap!important;font-size:9.5px!important;line-height:1.3!important;
      margin-top:1px!important;color:#6b796e!important}
    td.cond .cond-k{font-size:8.5px!important;min-width:0!important;flex:0 0 auto!important;
      white-space:nowrap!important;color:#8b978d!important}
    td.cond .cond-ev{color:#2d5740!important}
    td.cond .cond-nowrap{white-space:nowrap!important}
    td.cond .cond-wl{white-space:nowrap!important;font-size:8px!important;gap:4px!important}
    td.cond .cond-wl .cond-k{font-size:7.5px!important}
    td.cond .cond-attr{margin-top:1px!important}
    td.cond .cond-attr summary{font-size:7.5px!important;color:#8b978d!important;
      cursor:pointer;line-height:1.2;list-style:none}
    td.cond .cond-attr summary::-webkit-details-marker{display:none}
    td.cond .cond-attr summary:before{content:"▸ ";color:#9aa498}
    td.cond .cond-attr[open] summary:before{content:"▾ "}
    td.cond .cond-attr-row{padding-left:9px!important;font-size:8px!important;
      line-height:1.25!important;color:#6b796e!important;white-space:nowrap!important}
    td.cond .cond-divline{color:#397a53!important}
    td.c6cell{width:92px!important;min-width:92px!important;max-width:92px!important;
      padding:6px 2px 4px 5px!important;vertical-align:top!important}
    td.c6cell .glabel{display:inline!important;font-size:8px!important;white-space:nowrap!important}
    td.c6cell .gnum{display:inline!important;font-size:9.5px!important;margin-left:2px!important;
      font-weight:800!important}
    td.c6cell .gstreak{display:block!important;font-size:8px!important;margin-top:0!important;
      white-space:nowrap!important}
    """

    css += r"""
    /* v222: first column 100px; free width to condition columns */
    table.selected{min-width:908px!important}
    table.selected thead th:first-child{text-align:left!important;white-space:nowrap!important}
    table.selected th:nth-child(1){width:100px!important}
    table.selected th:nth-child(3),table.selected th:nth-child(4){width:322px!important}
    td.idxcell{width:100px!important;min-width:100px!important;max-width:100px!important;
      padding:5px 5px!important;text-align:left!important;vertical-align:middle!important}
    td.idxcell .idx-name{font-size:11px!important;line-height:1.15!important;
      white-space:nowrap!important;overflow:hidden;text-overflow:ellipsis}
    td.idxcell .idx-code{font-size:8px!important;line-height:1.1!important;margin:1px 0 3px!important}
    td.idxcell .idx-etfcode{font-size:8px!important;padding:0 3px!important;line-height:1.25!important}
    td.idxcell .idx-etfname{font-size:8px!important;line-height:1.15!important;
      margin-top:2px!important;white-space:normal!important;overflow:hidden!important;
      text-overflow:clip!important;display:-webkit-box!important;
      -webkit-line-clamp:2!important;-webkit-box-orient:vertical!important;
      overflow-wrap:anywhere!important}
    td.idxcell .idx-size{font-size:11px!important;line-height:1.15!important;margin-top:3px!important}
    td.cond{width:322px!important;min-width:322px!important;max-width:322px!important}
    """

    css += r"""
    /* v223: 净期望与胜率/盈亏比强制单行 */
    td.cond .cond-ev{display:flex!important;flex-wrap:nowrap!important;
      white-space:nowrap!important;gap:2px!important;font-size:9px!important;
      overflow:hidden!important}
    td.cond .cond-ev .cond-k{font-size:8px!important;flex:0 0 auto!important}
    td.cond .cond-ev .cond-k + *{flex:0 0 auto!important}
    td.cond .cond-wl{display:flex!important;flex-wrap:nowrap!important;
      white-space:nowrap!important;gap:3px!important;font-size:7.8px!important;
      overflow:hidden!important}
    td.cond .cond-wl .cond-k{font-size:7.2px!important;flex:0 0 auto!important}
    """

    css += r"""
    /* v224: narrower 2/5 columns; left headers; compact first line */
    table.selected{min-width:908px!important}
    table.selected th:nth-child(2),
    table.selected th:nth-child(5){text-align:left!important;white-space:nowrap!important}
    table.selected th:nth-child(2){width:70px!important}
    table.selected th:nth-child(5){width:80px!important}
    table.selected th:nth-child(3),table.selected th:nth-child(4){width:329px!important}
    td.valcell{width:70px!important;min-width:70px!important;max-width:70px!important}
    td.cond{width:329px!important;min-width:329px!important;max-width:329px!important}
    td.c6cell{width:80px!important;min-width:80px!important;max-width:80px!important}
    td.cond .cond-top{display:flex!important;align-items:baseline!important;
      gap:0!important;column-gap:0!important;flex-wrap:nowrap!important;
      white-space:nowrap!important;line-height:1.15!important}
    td.cond .cond-top b{font-size:10px!important;flex:0 0 auto!important}
    td.cond .cond-pair{font-size:8.5px!important;flex:0 0 auto!important;
      margin:0!important;padding:0!important}
    td.cond .cond-sample{font-size:8px!important;flex:0 0 auto!important;
      margin:0!important;padding:0!important}
    """

    css += r"""
    /* v225: first line fields start immediately after each other */
    td.cond .cond-top{display:flex!important;justify-content:flex-start!important;
      align-items:baseline!important;gap:4px!important;column-gap:4px!important;
      flex-wrap:nowrap!important;white-space:nowrap!important;line-height:1.15!important}
    td.cond .cond-top > *{flex:0 0 auto!important}
    td.cond .cond-pair{margin-left:0!important}
    td.cond .cond-sample{margin-left:0!important}
    """

    css += r"""
    /* v226: exactly two spaces between the three top fields */
    td.cond .cond-top{gap:0!important;column-gap:0!important}
    td.cond .cond-top > *{margin-left:0!important;margin-right:0!important}
    """

    css += r"""
    /* v248: selected table fits viewport; no horizontal scrollbar */
    .table-wrap{overflow-x:hidden!important}
    table.selected{width:100%!important;min-width:0!important;table-layout:fixed!important}
    table.selected th:nth-child(1),
    td.idxcell{width:80px!important;min-width:80px!important;max-width:80px!important;
      padding-left:5px!important;padding-right:5px!important}
    table.selected th:nth-child(2),
    td.valcell{width:64px!important;min-width:64px!important;max-width:64px!important}
    table.selected th:nth-child(3),
    table.selected th:nth-child(4),
    td.cond{width:auto!important;min-width:0!important;max-width:none!important}
    table.selected th:nth-child(5),
    td.c6cell{width:78px!important;min-width:78px!important;max-width:78px!important}
    """

    css += r"""
    /* v249: second header left aligned, wrap instead of clip; 64 -> 66px */
    table.selected thead th:nth-child(2){
      width:66px!important;min-width:66px!important;max-width:66px!important;
      text-align:left!important;padding:5px 2px 5px 3px!important;
      white-space:normal!important;overflow:visible!important;
      text-overflow:clip!important;font-size:8.8px!important;line-height:1.15!important;
      letter-spacing:0!important}
    table.selected td.valcell{width:66px!important;min-width:66px!important;max-width:66px!important}
    """

    css += r"""
    table.rankcalc{width:100%;border-collapse:collapse;font-size:11px;font-variant-numeric:tabular-nums}
    table.rankcalc th,table.rankcalc td{padding:5px 7px;border-bottom:1px solid #ece6d8;text-align:right;white-space:nowrap}
    table.rankcalc th:first-child,table.rankcalc td:first-child,
    table.rankcalc th:nth-child(2),table.rankcalc td:nth-child(2),
    table.rankcalc th:nth-child(3),table.rankcalc td:nth-child(3),
    table.rankcalc th:last-child,table.rankcalc td:last-child{text-align:left}
    table.rankcalc thead th{background:#efe9dc;color:#536656;font-weight:700}
    table.rankcalc .rc{color:#869289;font-size:9px}
    table.rankcalc .rh{color:#4b7a5c}
    h2 .list-toggle{border:0;background:none;color:inherit;font:inherit;letter-spacing:inherit;
      padding:0;cursor:pointer;display:inline-flex;align-items:center;gap:6px}
    h2 .list-toggle:after{content:"▸";color:#7cae89;font-size:13px}
    h2 .list-toggle.open:after{content:"▾"}
    .rank-panel{display:none;margin-top:10px}
    .rank-panel.on{display:block}
    """
    css += r"""
    /* v260: selected table column rebalance
       第三/第四列各缩 1~2 个汉字，把宽度让给第五列“业绩增长” */
    table.selected th:nth-child(3),
    table.selected th:nth-child(4),
    td.cond{width:310px!important;min-width:310px!important;max-width:310px!important}
    table.selected th:nth-child(5),
    td.c6cell{width:225px!important;min-width:225px!important;max-width:225px!important}
    """

    css += r"""
    .hold-strip{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:10px 0 2px;
      padding:10px 14px;border:1px solid #c9ddcf;border-radius:10px;background:#f1f8f2;
      color:#315b42;font-size:12.5px}
    .hold-strip b{font-size:13px;color:#1e4a31}
    .hold-strip span{color:#5d7865}
    .hold-badge{display:inline-block;margin-left:5px;padding:1px 6px;border-radius:999px;
      background:#e5f2e7;color:#1f6b4a;border:1px solid #b9d8c2;font-size:10px;
      font-weight:700;vertical-align:middle;white-space:nowrap}
    table.holdtable{width:100%;border-collapse:collapse;font-size:12px}
    table.holdtable th,table.holdtable td{padding:8px 9px;border-bottom:1px solid var(--line);text-align:left}
    table.holdtable th{background:var(--panel2);color:var(--muted);font-size:10.5px}
    table.holdtable td.hname{font-weight:800;color:#1f2d24!important;font-size:13px!important;
      line-height:1.35;white-space:normal}
    table.holdtable td.hreason{font-size:10.5px;color:#a9bfd4;white-space:normal}
    """

    css += r"""
    .sel-tools{display:flex;flex-wrap:wrap;align-items:center;gap:7px;margin:8px 0 6px;
      color:#9fb2c4;font-size:11px}
    .sel-tools b{font-size:10px;letter-spacing:.08em;color:#7f95a8}
    .sel-filter{border:1px solid #304255;background:#15212d;color:#b8c9d8;
      border-radius:999px;padding:3px 10px;font-size:11px;cursor:pointer}
    .sel-filter.active{background:#1f6b4a;border-color:#3b9b6a;color:#fff}
    .sel-empty{display:none;padding:18px 12px;color:#9fb2c4;font-size:12px;text-align:center}
    .watch-star{border:0;background:transparent;color:#f0c15a;font-size:15px;cursor:pointer;
      padding:0 2px;vertical-align:middle;line-height:1}
    .watch-badge{display:inline-block;margin-left:5px;padding:1px 6px;border-radius:999px;
      background:#fff4d7;color:#8a611c;border:1px solid #e5c98b;font-size:10px;
      font-weight:700;vertical-align:middle;white-space:nowrap}
    .hold-scroll{overflow-x:auto!important;max-height:none;border:1px solid var(--line);
      border-radius:10px}
    .overlap-title{font-size:11px;font-weight:700;color:#9fb2c4;margin:12px 0 6px;
      letter-spacing:.04em}
    .hold-overlap{font-size:11.5px;color:#8fa3ba;margin:2px 0 10px;padding:8px 11px;
      border-left:2px solid #b98a3c;background:rgba(185,138,60,.07)}
    .watch-remove{border:1px solid #4a5a68;background:#17242f;color:#9fb2c4;
      border-radius:6px;padding:2px 7px;font-size:10px;cursor:pointer}
    table.holdtable{min-width:760px}
    """

    _area_labels = {"cn": "A股", "hk": "港股", "us": "美股"}
    _ends = counts.get("data_end_by_area") or {}
    _days = counts.get("latest_trading_day_by_area") or {}
    _area_counts = counts.get("counts_by_area") or {}
    _wb = {r.area: r.valuation_window for r in rows if r.valuation_window}
    _unconf = set(_unconfirmed_areas())
    _mode = counts.get("date_mode") or _vw.date_mode(RUN_END is not None)
    _shown = _days or _ends
    _date_bits = [_vw.area_date_fact(_area_labels.get(a, a), _area_counts[a],
                                     _shown.get(a, "—"), _wb.get(a),
                                     unconfirmed=(a in _unconf), mode=_mode)
                  for a in ("cn", "hk", "us") if a in _area_counts]
    _date_text = " · ".join(_date_bits) or f"最新交易日 {counts.get('data_cutoff', '')}"
    _complete = ("完整" if counts.get("unjudged", 0) == 0
                 else f"{counts['unjudged']} 只资料不全")

    css += r"""
    /* v266: 指数名称不再省略，折行显示 */
    table.selected td.idxcell .idx-name{
      white-space:normal!important;
      overflow:visible!important;
      text-overflow:clip!important;
      display:block!important;
      line-height:1.35!important;
      overflow-wrap:anywhere!important;
      word-break:break-word!important;
      max-width:100%!important;
    }
    """

    # v304：取消第一列固定宽度；第五列不再被 hidden overflow 裁掉。
    css += r"""
    .table-wrap{overflow-x:auto!important;overflow-y:auto!important}
    table.selected{width:100%!important;min-width:0!important;table-layout:auto!important}
    table.selected th:nth-child(1),
    table.selected td.idxcell{
      width:auto!important;min-width:0!important;max-width:none!important;
      white-space:normal!important;overflow:visible!important;text-overflow:clip!important;
    }
    table.selected th:nth-child(3),
    table.selected th:nth-child(4),
    table.selected th:nth-child(5),
    table.selected td.cond,
    table.selected td.c6cell{
      width:auto!important;min-width:0!important;max-width:none!important;
      white-space:normal!important;overflow:visible!important;text-overflow:clip!important;
    }
    table.selected th:nth-child(5){white-space:normal!important;line-height:1.25!important}
    table.selected td.c6cell{word-break:break-word!important;overflow-wrap:anywhere!important}
    """

    css += r"""
    /* v380: 可读性/聚焦/悬停，仅颜色与状态，不改文字、间距、列宽、顺序 */
    :root{--muted:#5f6c61}
    ::selection{background:#dcebdc;color:#17291e}
    a:focus-visible,button:focus-visible,summary:focus-visible{outline:2px solid #2f6b47;outline-offset:2px}
    table.selected tbody tr:hover td:not(.idxcell){background:#f2f7ee!important}
    table.selected tbody tr.sel-row.row-hover td:not(.idxcell){background:#eaf3e6!important}
    @media(prefers-reduced-motion:reduce){*,*::before,*::after{animation-duration:.01ms!important;transition-duration:.01ms!important;scroll-behavior:auto!important}}
    """

    gap_rows = [r for r in rows if r.status == "unjudged"]

    def _gap_short_reason(r):
        raw = str(r.note or r.fail_reason or "资料不全").strip()
        if "首因：" in raw:
            raw = raw.split("首因：", 1)[1]
        raw = raw.replace("资料不全：", "")
        if raw.startswith("c5财务字段缺失："):
            raw = raw.split("：", 1)[1]
        if raw.startswith("没有资料完整且全部达标的 ETF"):
            raw = str(r.fail_reason or raw)
        return raw[:120]

    gap_items = "".join(
        f"<li><span class='tip-dot'></span><div><b>{esc(r.code)} {esc(r.name)}</b>"
        f"<span class='tip-why'>{esc(_gap_short_reason(r))}</span></div></li>"
        for r in gap_rows[:12])
    if len(gap_rows) > 12:
        gap_items += f"<li><span class='tip-dot'></span><div><b>另有 {len(gap_rows)-12} 只，见下方资料不全清单</b></div></li>"
    gap_foot = (f"其中规模未核实 {counts['size_unknown']} 只"
                if counts.get("size_unknown") else "")
    if gap_rows:
        gap_tip = (f"<div class='gap-tip' id='gap-tip' role='tooltip'>"
                   f"<div class='tip-title'>资料不全（{counts['unjudged']} 只）</div>"
                   f"<ul>{gap_items}</ul>"
                   + (f"<div class='tip-foot'>{esc(gap_foot)}</div>" if gap_foot else "")
                   + "</div>")
        gap_card = (f"<div class='kpi gap' tabindex='0' role='group' aria-label='资料不全 {counts['unjudged']} 只，详情请见悬浮说明' aria-describedby='gap-tip'>"
                    f"<b>资料不全 <span class='gap-info' aria-hidden='true'>i</span></b><strong><span data-claim='counts.unjudged' data-claim-value='{counts['unjudged']}'>{counts['unjudged']}</span> 只</strong>"
                    f"<a class='gap-more' href='#gap-list'>查看明细 ↓</a>{gap_tip}</div>")
    else:
        gap_card = "<div class='kpi'><b>资料不全</b><strong>0 只</strong></div>"
    h = (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>选指报告 {report_date}</title><style>{css}</style></head><body>"
        "<div class='wrap'>"
        "<div class='top'><div>"
        "<h1>选指报告</h1>"
        f"<p class='sub'>{_date_text}。数据完整度：{_complete}。</p>"
        + "</div></div>"
        + "<div class='kpis'>"
        f"<div class='kpi'><b>扫描指数</b><strong><span data-claim='counts.total' data-claim-value='{counts['total']}'>{counts['total']}</span></strong></div>"
        f"<div class='kpi good'><b>入选</b><strong><span data-claim='counts.selected' data-claim-value='{counts['selected']}'>{counts['selected']}</span></strong></div>"
        f"<div class='kpi warn'><b>否决</b><strong><span data-claim='counts.rejected' data-claim-value='{counts['rejected']}'>{counts['rejected']}</span></strong></div>"
        + gap_card + "\n"
        "</div>"
        + hold_strip
        + f"<div class='section'><h2><button type='button' class='list-toggle' onclick='toggleRank(this)'>入选清单 <span class='count'>{counts['selected']}</span></button></h2>"
        "<p class='sub'>全市场入选清单按 A 值统一降序、连续编号（不再按区域先排或分区重置名次）。第三列=当前低分位窗口；第四列=全历史低区。净期望=持有N季度平均收益（扣费后）；真实收益中位=样本中位数（扣费后）；实际收益=点位涨跌（扣费前）。归因Δln=估值贡献+反推基本面；反推基本面=真实基本面+残差；分红单列。基金净资产规模（估算）=最新正式披露总份额×最新已公布官方单位净值，并标注最新正式份额日期与最新官方净值日期；最新官方净值可早于最新交易日，但按最新数据日期展示。规模最大核验：只在资料完整且全部条件达标的 ETF 中按未舍入规模选最大；若有资料不全候选无法排除规模更大或同规模更优，仍入选但标记“未证实为该指数规模最大的合格 ETF”。</p>"
        + rank_panel
        + _sel_tools()
        + "<div class='table-wrap'><table class='selected'><thead>"
        "<tr><th>指数/ETF/规模</th><th>当下估值/分位</th>"
        "<th class='condcol'>历史当下估值买入统计</th>"
        "<th class='condcol'>历史低估区买入统计</th>"
        "<th class='c6col'>业绩增长</th></tr>"
        f"</thead><tbody>{selected_html}</tbody></table></div></div>"
        + "<div id='sel-empty' class='sel-empty'>当前筛选没有符合条件的指数</div>"
        + hold_section
        + watch_section
        + tail_sections
        + "<script>function toggleRank(b){var p=document.getElementById('rankcalc');p.classList.toggle('on');b.classList.toggle('open');}</script>"
        + "<script>(function(){document.querySelectorAll('.kpi-gap').forEach(function(c){c.addEventListener('click',function(e){if(e.target.closest('a'))return;c.classList.toggle('open');c.setAttribute('aria-expanded',c.classList.contains('open')?'true':'false');});c.addEventListener('keydown',function(e){if(e.key==='Enter'||e.key===' '){e.preventDefault();c.classList.toggle('open');}});});document.addEventListener('click',function(e){if(!e.target.closest('.kpi-gap'))document.querySelectorAll('.kpi-gap.open').forEach(function(c){c.classList.remove('open');});});})();</script>"
        f"<script>(function(){{const held=new Set({held_json});let watch=new Set({watch_json});"
        "try{const raw=localStorage.getItem('iia_watch_v1');if(raw){for(const c of JSON.parse(raw))watch.add(c)}}catch(e){}"
        "function save(){try{localStorage.setItem('iia_watch_v1',JSON.stringify([...watch]))}catch(e){}}"
        "function paint(){document.querySelectorAll('.watch-star').forEach(b=>{b.textContent=watch.has(b.dataset.code)?'★':'☆'});"
        "const hc=document.getElementById('hold-watch-count');if(hc)hc.textContent='我的关注 '+watch.size;"
        "const wc=document.getElementById('watch-btn-count');if(wc)wc.textContent=watch.size;"
        "let a=document.querySelector('.sel-filter.active');if(a)apply(a.dataset.kind);}"
        "function apply(kind){let n=0;document.querySelectorAll('tr.sel-row').forEach(tr=>{"
        "const c=tr.dataset.code;let ok=kind==='all'||(kind==='held'&&held.has(c))||(kind==='watch'&&watch.has(c));"
        "tr.style.display=ok?'':'none';if(ok)n++;});"
        "const e=document.getElementById('sel-empty');if(e)e.style.display=n?'none':'block';}"
        "document.querySelectorAll('.watch-star').forEach(b=>b.addEventListener('click',()=>{"
        "const c=b.dataset.code;if(watch.has(c))watch.delete(c);else watch.add(c);save();paint();}));"
        "document.querySelectorAll('.sel-filter').forEach(b=>b.addEventListener('click',()=>{"
        "document.querySelectorAll('.sel-filter').forEach(x=>x.classList.remove('active'));b.classList.add('active');apply(b.dataset.kind);}));"
        "document.querySelectorAll('.watch-remove').forEach(b=>b.addEventListener('click',()=>{watch.delete(b.dataset.code);save();"
        "b.closest('tr').style.display='none';paint();}));paint();})();"
        "<script>(function(){"
        "document.querySelectorAll('tr.sel-row').forEach(tr=>{"
        "tr.addEventListener('mouseenter',()=>{const c=tr.dataset.code;document.querySelectorAll('tr.sel-row').forEach(x=>{if(x.dataset.code===c)x.classList.add('row-hover')})});"
        "tr.addEventListener('mouseleave',()=>{const c=tr.dataset.code;document.querySelectorAll('tr.sel-row').forEach(x=>{if(x.dataset.code===c)x.classList.remove('row-hover')})});"
        "});})();</script></div></body></html>"
    )
    _report_file = _report_path(out_dir)
    _atomic_write_text(_report_file, h)
    try:
        import number_display
        number_display.write_manifest(_report_file, "功能二")
        import birth_certificate
        birth_certificate.write(out_dir, "功能二")
    except Exception:  # noqa: BLE001
        pass
    try:
        (out_dir / "number_manifest.json").write_text(json.dumps({
            "feature": "功能二",
            "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
            "counts": counts,
            "selected": [
                {"name": r.name, "code": r.code, "area": r.area,
                 "current_pcts": r.current_pcts, "current_values": r.current_values,
                 "etf": (r.etf or {}).get("code"), "etf_size": (r.etf or {}).get("size"),
                 "shares_date": (r.etf or {}).get("shares_date"),
                 "nav_date": (r.etf or {}).get("nav_date"),
                 "trade_date": (r.etf or {}).get("trade_date")}
                for r in sorted(rows, key=lambda x: (x.name or x.code))
                if r.status == "selected"],
        }, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- CLI
def _parse_args(argv: list[str]) -> argparse.Namespace:
    if argv and argv[0] in TRIGGERS:
        argv = argv[1:]
    p = argparse.ArgumentParser(description="功能二：筛选指数基金ETF")
    p.add_argument("--codes", default="", help="逗号分隔的代码；默认全量 557 只")
    p.add_argument("--limit", type=int, default=0, help="只跑前 N 只（调试用）")
    p.add_argument("--resume", action="store_true", help="复用同参数缓存")
    p.add_argument("--out", default="", help="输出目录；默认 reports_screen/<YYYYMMDD>")
    p.add_argument("--workers", type=int, default=1,
                   help="并发取数线程数（默认 1；全量建议 8，仍受 36次/2秒 全局限流）")
    p.add_argument("--explain", action="store_true", help="打印每只的判定细节")
    p.add_argument("--screen-only", action="store_true", help=argparse.SUPPRESS)
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] in ALL_TRIGGERS:
        return __import__("atlas").main(raw)
    # v245：旧技能/旧脚本如果直接调用 screen.py（没有触发词），也统一转到 atlas，
    # 避免 WorkBuddy 只输出功能二。--help / --screen-only 保留原生行为。
    if (os.environ.get("IIA_ATLAS_CHILD") != "1"
            and not any(a in ("-h", "--help", "--screen-only") for a in raw)):
        return __import__("atlas").main(["选指"])
    config.ensure_utf8_stdio()
    args = _parse_args(raw)
    AREA_TARGETS.clear()
    DIRECT_TARGET_UNCONFIRMED.clear()
    try:
        u = index_universe.get_universe()
    except Exception as e:  # noqa: BLE001
        print(f"❌ 指数清单加载失败：{e}", file=sys.stderr)
        return 1
    # R-08：全市场批量入口必须校验指数池来源/三市场/合理覆盖；
    # 仅 --codes / --limit 的单指数或调试查询允许使用退回清单（仍提示可能不全）。
    _targeted = bool(args.codes or args.limit)
    if not _targeted:
        _u_problems = index_universe.validate_full_universe(u)
        if _u_problems:
            print("❌ 指数池不完整，拒绝生成“全市场”选指报告：" +
                  "；".join(_u_problems), file=sys.stderr)
            return 1
    elif u.source in ("partial", "stale", "fallback"):
        print(f"⚠️ 指数池不完整（{u.source}），本次为指定代码/调试查询；"
              "结论不代表全市场。", file=sys.stderr)
    items = u.items
    if args.codes:
        codes = [x.strip() for x in args.codes.split(",") if x.strip()]
        items = [it for it in items if it.code in codes or f"{it.area}:{it.code}" in codes]
        if not items:
            print("❌ --codes 没有匹配到任何指数", file=sys.stderr)
            return 2
    if args.limit:
        items = items[:args.limit]
    global RUN_END
    # M-02：直接入口按各市场自己的交易日历解析目标，不能用 items[0]（通常 A 股）
    # 的日期外推 HK/US；无显式环境变量时由 _cached_end(info) 逐市场解析。
    RUN_END = None
    ds = data_source.DataSource(use_cache=True, allow_degraded=True)
    # S1：无显式目标时，对每个市场做一次有限 live probe 确认实际最后交易日；
    # 假期源端只返回节前日（如 09-30）则目标为节前日；新交易日返回新日期（如 12-16）
    # 仍主动推进；probe 失败按已知休市/保守交易日处理，不冻结缓存末日。
    for _area in sorted({it.area for it in items}):
        _has_explicit = (RUN_END is not None
                         or bool(os.environ.get(f"IIA_DATA_END_{_area.upper()}"))
                         or bool(os.environ.get("IIA_DATA_END")))
        if _has_explicit:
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
    if args.out:
        out_dir = pathlib.Path(args.out)
    elif args.codes or args.limit:
        out_dir = pathlib.Path(f"reports_screen/{dt.date.today():%Y%m%d}/_debug")
    else:
        out_dir = pathlib.Path(f"reports_screen/{dt.date.today():%Y%m%d}")
    rows: list[Row] = []
    t0 = time.time()

    def _one(info, ds_local):
        cached = _read_cache(info) if args.resume else None
        if cached:
            return Row(**cached), True
        row = screen_one(info, ds_local)
        try:
            _write_cache(info, row)
        except Exception:  # noqa: BLE001
            pass
        return row, False

    if args.workers <= 1:
        for i, info in enumerate(items, 1):
            try:
                row, cached = _one(info, ds)
            except FeeUnavailable as e:
                print(f"❌ 费率取不到：{e}", file=sys.stderr)
                print("本次筛选中止（退出码 4）；请检查网络/数据源后重试。", file=sys.stderr)
                AREA_TARGETS.clear()
                DIRECT_TARGET_UNCONFIRMED.clear()
                return 4
            print(f"[{i}/{len(items)}] {info.area}/{info.code} {info.name}  "
                  f"{'cached ' if cached else ''}{row.status}"
                  f"{(' / ' + row.fail_reason) if row.fail_reason else ''}", flush=True)
            if args.explain:
                print("   ", json.dumps({"current_pcts": row.current_pcts,
                                         "low": row.low_metrics, "c4": row.c4_metrics,
                                         "c5": row.c5_metrics, "etf": row.etf},
                                        ensure_ascii=False)[:1000])
            rows.append(row)
    else:
        # 每个线程一个 DataSource（限流令牌桶全进程共享），按输入顺序保存结果
        _tls = threading.local()

        def _thread_ds():
            if not hasattr(_tls, "ds"):
                _tls.ds = data_source.DataSource(use_cache=True, allow_degraded=True)
            return _tls.ds

        def _task(info):
            return _one(info, _thread_ds())

        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = [ex.submit(_task, info) for info in items]
            for i, (info, fut) in enumerate(zip(items, futs), 1):
                try:
                    row, cached = fut.result()
                except FeeUnavailable as e:
                    print(f"❌ 费率取不到：{e}", file=sys.stderr)
                    print("本次筛选中止（退出码 4）。", file=sys.stderr)
                    AREA_TARGETS.clear()
                    DIRECT_TARGET_UNCONFIRMED.clear()
                    return 4
                except Exception as e:  # noqa: BLE001
                    row = Row(area=info.area, code=info.code, name=info.name,
                              status="unjudged", fail_reason=f"{type(e).__name__}: {e}")
                    cached = False
                print(f"[{i}/{len(items)}] {info.area}/{info.code} {info.name}  "
                      f"{'cached ' if cached else ''}{row.status}"
                      f"{(' / ' + row.fail_reason) if row.fail_reason else ''}", flush=True)
                if args.explain:
                    print("   ", json.dumps({"current_pcts": row.current_pcts,
                                             "low": row.low_metrics, "c4": row.c4_metrics,
                                             "c5": row.c5_metrics, "etf": row.etf},
                                            ensure_ascii=False)[:1000])
                rows.append(row)
    for r in rows:
        if r.status == "rejected" and not (r.fail_reason or "").strip():
            r.status = "unjudged"
            r.fail_reason = "reason_missing"
            r.note = "否决理由缺失，不能作为否决"
    counts = write_outputs(rows, out_dir)
    print(f"\n完成：{counts['total']} 只，判定 {counts['judged']}，未判定 {counts['unjudged']}，"
          f"规模未核实 {counts['size_unknown']}；用时 {time.time() - t0:.0f}s")
    print(f"报告：{_report_path(out_dir)}（另见 report.md / selected.csv / rejected.csv）")
    AREA_TARGETS.clear()
    DIRECT_TARGET_UNCONFIRMED.clear()
    return 3 if counts["unjudged"] else 0


def _cli() -> int:
    """命令行入口壳（v385）：开始前与结束（成功或异常）后各清理一次；atlas 内部子进程由 atlas 统一清理。"""
    import iia_cleanup
    return iia_cleanup.run_guarded_cli("screen", main)


if __name__ == "__main__":
    sys.exit(_cli())
