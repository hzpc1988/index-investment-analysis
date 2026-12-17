# -*- coding: utf-8 -*-
"""功能二：全市场「低区 + 高胜率 + 高盈亏比」ETF 筛选（§1.3 / §四）。

用法：
    python screen.py --screen-only                     # 单功能调试：全量 557 只
    python screen.py --screen-only --codes 931021,000300
    python screen.py --screen-only --limit 20 --resume
    python screen.py 选基                              # 触发词自动转 atlas（功能一+二）

输出：reports_screen/<日期>/ 下 选指报告_<日期>.html / report.md / selected.csv /
rejected.csv / unjudged.csv / size_unknown.csv / results.json
入选清单按 A 降序：A 只取当前 2/3 个低估指标的 ±2.5pp 窄窗（0/20 截断），
每个“指标 × 实际 N/N+1”块分别算扣费后净期望均值折季、样本真实收益中位折季；
所有块的均值等权平均为 M，所有块的真实中位等权平均为 T，A=(M+T)/2。
不含净期望中位、历史全低区 H、胜率、规模、费率。
报告“入选清单”处提供折叠按钮，展开只展示排名结果表，不展示公式。
退出码：0 全部判定；3 有未判定（≤5%）；4 中止（未判定 >5%）。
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
import fund_enrich
import index_universe
from stats import criteria, percentile

BASE = pathlib.Path(__file__).resolve().parent
CACHE_DIR = BASE / "cache" / "screen"
ETF_CACHE_DIR = BASE / "cache" / "etf"

#: 功能二全部阈值；任何一项改动都会改变 params_hash，旧缓存自动失效
AREA_ORDER = {"cn": 0, "hk": 1, "us": 2}
AREA_LABEL = {"cn": "A股", "hk": "港股", "us": "美股"}


#: 功能二缓存规则指纹：取 screen.py 全文件源码 hash。
#: 任何判定/展示/缓存代码变化都会自动失效，避免忘升手工版本。
def _screen_source_hash() -> str:
    from logic_hash import logic_hash_file
    h = hashlib.sha256(logic_hash_file(pathlib.Path(__file__)).encode("utf-8"))
    for rel in ("contracts.py", "config.py", "data_source.py", "stats/percentile.py",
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


def _fin_streak(fin, fld: str, daily=None) -> int:
    """连续多少个报告期的 TTM/时点值环比上升（严格大于，且报告期连续）。"""
    def value_of(point):
        if fld == "equity":
            eq = getattr(point, "equity", None)
            if eq is not None:
                return eq
            if daily:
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
                        as_of: dt.date | None = None) -> dict[str, Any]:
    """条件5：每个当前低区指标，对应财务指标最新报告期必须 > 上一报告期。

    优先归母净资产 q.bs.tetshaoehopc.t；缺失时用总权益 q.bs.toe.t；
    再无时才按同一时点的指数口径 mc/pb 反推，避免缺字段直接判未判定。
    """
    fields = {"PE": ("np_ttm", "归母净利润TTM"),
              "PB": ("equity", "归母净资产"),
              "PS": ("revenue_ttm", "营业总收入TTM")}

    def equity_of(point):
        eq = getattr(point, "equity", None)
        if eq is not None:
            return eq
        if not daily:
            return None
        for d in daily:
            if d.date >= point.visible_from and d.mc and d.pb:
                return d.mc / d.pb
        return None
    if as_of is None and daily:
        as_of = daily[-1].date
    # M-04：只用数据截止日前已经披露的报告；visible_from 缺失视为不可用。
    # 同一报告期只取最早可见版本（不被后续重述覆盖），并按报告期而不是披露日排序。
    eligible = _fin_visible_by_period(fin, as_of)
    if len(eligible) < 2:
        return {"passed": False, "status": "unjudged", "reason": "财务报告不足两期",
                "detail": "财务数据不足（按可见日截断）", "metrics": list(low_metrics),
                "parts": {}, "streaks": {}}
    prev, latest = eligible[-2], eligible[-1]
    # 条件 5 要求“最新报告期较上一报告期严格上升”，两期必须恰好相邻；
    # 缺季（如 2025-09-30 → 2026-03-31）没有可比上期，归未判定而不是通过/否决。
    if _quarter_idx(latest.period) - _quarter_idx(prev.period) != 1:
        return {"passed": False, "status": "unjudged", "reason": "财务报告期不相邻",
                "detail": (f"最近两期报告期不相邻（{str(prev.period)} → {str(latest.period)}），"
                           f"缺少可比上一报告期"),
                "metrics": list(low_metrics), "parts": {}, "streaks": {},
                "periods": [str(prev.period), str(latest.period)]}
    parts, streaks, bad, missing = {}, {}, [], []
    for m in low_metrics:
        fld, label = fields[m]
        if fld == "equity":
            a = equity_of(prev)
            b = equity_of(latest)
        else:
            a, b = getattr(prev, fld, None), getattr(latest, fld, None)
        if a is None or b is None:
            missing.append(m)
            parts[m] = f"{label}：缺数据"
            streaks[m] = 0
            continue
        streaks[m] = _fin_streak(eligible, fld, daily)
        chg = (b / a - 1) * 100 if a else None
        if chg is None or b <= a:
            bad.append(m)
            parts[m] = (f"{label}：{chg:+.2f}%" if chg is not None
                        else f"{label}：未上升")
        else:
            parts[m] = f"{label}：{chg:+.2f}%"
    detail = "；".join(f"{parts[m]}（连涨{streaks.get(m, 0)}季）" for m in parts)
    if missing:
        return {"passed": False, "status": "unjudged", "reason": "财务字段缺失",
                "detail": detail, "metrics": list(low_metrics), "parts": parts, "streaks": streaks,
                "periods": [str(prev.period), str(latest.period)]}
    if bad:
        return {"passed": False, "status": "rejected", "reason": "c5_financial_decline",
                "detail": detail, "metrics": bad, "parts": parts, "streaks": streaks,
                "periods": [str(prev.period), str(latest.period)]}
    return {"passed": True, "status": "pass", "reason": "",
            "detail": detail, "metrics": list(low_metrics), "parts": parts, "streaks": streaks,
            "periods": [str(prev.period), str(latest.period)]}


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


def _latest_etf_size(code: str) -> dict[str, Any] | None:
    """最新交易日 ETF 总市值（份额×收盘价），返回 {size,date}。

    腾讯行情字段 44/45 = 总市值/流通市值（亿元），字段 30 = 最新行情时间；
    比基金页的季报净资产更及时。腾讯接口不可用时返回 None，保留基金页规模。
    """
    if not (len(code) == 6 and code.isdigit()):
        return None
    prefix = "sh" if code[0] in "56" else "sz"
    u = f"https://qt.gtimg.cn/q={prefix}{code}"
    try:
        import urllib.request
        req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6) as r:
            text = r.read().decode("gbk", "replace")
    except Exception:  # noqa: BLE001
        return None
    try:
        payload = text.split('="', 1)[1].rsplit('";', 1)[0]
        fields = payload.split("~")
    except (IndexError, ValueError):
        return None
    size = None
    for idx in (44, 45):
        try:
            v = float(fields[idx])
        except (IndexError, TypeError, ValueError):
            continue
        if v > 0:
            size = v
            break
    if size is None:
        return None
    date = None
    ts = fields[30] if len(fields) > 30 else ""
    if len(ts) >= 8 and ts[:8].isdigit():
        date = f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}"
    return {"size": round(size, 4), "date": date}


def _latest_etf_sizes(codes: list[str]) -> dict[str, dict[str, Any]]:
    """批量取腾讯行情总市值（亿元）+ 行情日期；失败返回空，不猜。"""
    valid = [c for c in dict.fromkeys(codes) if len(c) == 6 and c.isdigit()]
    out: dict[str, dict[str, Any]] = {}
    import re
    import urllib.request
    for i in range(0, len(valid), 50):
        part = valid[i:i + 50]
        query = ",".join(("sh" if c[0] in "56" else "sz") + c for c in part)
        try:
            req = urllib.request.Request("https://qt.gtimg.cn/q=" + query,
                                         headers={"User-Agent": "Mozilla/5.0"})
            text = urllib.request.urlopen(req, timeout=8).read().decode("gbk", "replace")
        except Exception:  # noqa: BLE001
            continue
        for m in re.finditer(r'v_([a-z]{2})(\d{6})="([^"]*)"', text):
            code, payload = m.group(2), m.group(3)
            fields = payload.split("~")
            size = None
            for idx in (44, 45):
                try:
                    v = float(fields[idx])
                except (IndexError, TypeError, ValueError):
                    continue
                if v > 0:
                    size = v
                    break
            if size is None:
                continue
            ts = fields[30] if len(fields) > 30 else ""
            date = f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}" if len(ts) >= 8 and ts[:8].isdigit() else ""
            out[code] = {"size": round(size, 4), "date": date}
    return out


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


def _refresh_etf_sizes(rows: list["Row"]) -> None:
    """在写报告前统一刷新一次；报告渲染阶段仍不联网。

    R-05/R1：行情日期必须落在 [上一交易日, 目标截止日(RUN_END/数据截止)]。
    批量行情为空、缺该 ETF 代码、行情早于上一交易日或晚于目标截止日
    一律 fail-closed 记未判定，不把旧规模/未来规模静默当新鲜。
    仅显式历史截止日（RUN_END/IIA_DATA_END < today）跳过当前腾讯实时快照刷新；
    自动目标（今日最近已完成交易日）仍必须做收尾规模校验，不能当历史跳过。
    """
    if not rows:
        return

    today = dt.date.today()

    def _request_meta(r: "Row") -> tuple[dt.date | None, str]:
        if RUN_END is not None:
            return RUN_END, "explicit"
        raw = (os.environ.get(f"IIA_DATA_END_{str(r.area).upper()}")
               or os.environ.get("IIA_DATA_END") or "")
        if raw:
            try:
                _d = dt.date.fromisoformat(str(raw)[:10])
                _is_auto = _targets_from_auto()
                # 与 screen 自动 probe 缓存同值的目标也按自动处理（旧测试/P2 同时注入
                # env 与 AREA_TARGETS 的等价形状）；真实用户显式 env 时该缓存为空。
                if r.area in AREA_TARGETS and AREA_TARGETS.get(r.area) == _d:
                    _is_auto = True
                return _d, ("auto" if _is_auto else "explicit")
            except ValueError:
                pass
        return None, "auto"

    def _target_end(r: "Row") -> dt.date:
        req, src = _request_meta(r)
        if req is not None:
            if src == "auto" or req >= today:
                # 自动目标直接采用 atlas/snapshot 确认值；显式现时目标保持自然日上界。
                return req
            if r.area in AREA_TARGETS:
                return AREA_TARGETS[r.area]
            return etf_data.resolve_target_date(r.area, req)
        if r.area in AREA_TARGETS:
            return AREA_TARGETS[r.area]
        return etf_data.resolve_target_date(r.area, None)

    live_rows: list[tuple["Row", dt.date, dt.date | None]] = []
    for r in rows:
        etf = dict(r.etf or {})
        req, target_src = _request_meta(r)
        base = _target_end(r)
        # H-03/R1：价格/净值/折溢价/规模不新鲜的候选不得在收尾阶段仍保持 selected。
        _stale_price = (etf.get("data_fresh") is False
                        or bool(str(etf.get("fresh_reason") or "").strip()))
        if (not _stale_price
                and any(etf.get(k) for k in
                        ("trade_date", "nav_date", "premium_date", "size_date"))):
            # 兼容未带 data_fresh 标记的旧/手写记录：按目标交易日重算一次新鲜度。
            try:
                _exp = etf.get("expected_trade_date")
                if not _exp:
                    _exp = etf_data.expected_trade_date(r.area, base).isoformat()
                if _exp:
                    _bad_price = [k for k in ("trade_date", "nav_date", "premium_date",
                                              "size_date")
                                  if not etf.get(k) or str(etf.get(k))[:10] < str(_exp)[:10]]
                    if _bad_price:
                        _stale_price = True
                        etf["fresh_reason"] = (
                            f"ETF行情/净值/折溢价/规模未达最近交易日 {_exp}（"
                            + "、".join(f"{k}={etf.get(k) or '缺失'}" for k in _bad_price) + "）")
            except Exception:  # noqa: BLE001
                pass
        if _stale_price:
            etf["data_fresh"] = False
            try:
                etf["tier"] = etf_data.tier(etf)
            except Exception:  # noqa: BLE001
                pass
            r.etf = etf
            r.status = "unjudged"
            r.fail_reason = "ETF行情/净值/折溢价/规模未达最近交易日"
            r.note = etf.get("fresh_reason") or "ETF行情/净值/折溢价/规模未达最近交易日"
            r.a_speed = 0.0
            continue
        # H-01：仅真正用户显式历史截止日跳过实时刷新；atlas 自动探测目标即使
        # 是前日也不得伪装为历史（IIA_TARGETS_FROM_AUTO=1）。
        historical = (target_src == "explicit" and req is not None and req < today)
        if historical:
            # 历史/固定截止日快照：跳过当前实时规模刷新，不用未来实时值覆盖/降级已按 as_of 验证的结果。
            etf["size_refresh"] = "skipped-historical-asof"
            etf["size_refresh_base"] = base.isoformat()
            r.etf = etf
            continue
        if target_src == "auto":
            # 自动目标：上界用自然日 today，下界用已确认/解析出的最近交易日 base。
            live_rows.append((r, today, base))
        else:
            live_rows.append((r, req, None))
    if not live_rows:
        _persist_refreshed_rows(rows)
        return
    codes = [str((r.etf or {}).get("code") or "") for r, _base, _auto in live_rows]
    quotes = _latest_etf_sizes(codes) or {}
    checked = dt.datetime.now().isoformat(timespec="seconds")
    _cal_cache: dict[tuple[str, str, str], dt.date] = {}

    for r, base, auto_target in live_rows:
        etf = dict(r.etf or {})
        code = str(etf.get("code") or "")
        if auto_target is not None:
            expected_prev = auto_target
        else:
            _ck = (str(r.area), str(r.code), base.isoformat())
            if _ck not in _cal_cache:
                _cal_cache[_ck] = _previous_trading_day(
                    base, _market_trading_dates(r.area, r.code, base))
            expected_prev = _cal_cache[_ck]
        q = quotes.get(code) if (len(code) == 6 and code.isdigit()) else None
        if not q:
            etf["size"] = None
            etf["size_yi"] = None
            etf["date"] = ""
            etf["size_date"] = ""
            etf["size_stale"] = True
            etf["size_source"] = "quote-unavailable"
            etf["data_fresh"] = False
            etf["fresh_reason"] = "ETF实时规模未取到（行情不可用，不能沿用旧规模）"
            try:
                etf["tier"] = etf_data.tier(etf)
            except Exception:  # noqa: BLE001
                pass
            r.etf = etf
            r.status = "unjudged"
            r.fail_reason = "ETF实时规模未取到"
            r.note = ("实时行情不可用；不使用旧规模" if not quotes
                      else "批量行情中缺少该 ETF 代码；不使用旧规模")
            r.a_speed = 0.0
            continue
        etf["size_source"] = "eastmoney-quote"
        etf["size_checked_at"] = checked
        try:
            qdate = dt.date.fromisoformat(str(q.get("date") or "")[:10])
        except ValueError:
            qdate = None
        valid = bool(qdate and expected_prev <= qdate <= base)
        if not valid:
            # 不采用过期/未来行情，也不保留旧规模冒充刷新后的规模。
            etf["size"] = None
            etf["size_yi"] = None
            etf["date"] = ""
            etf["size_date"] = ""
            etf["size_stale"] = True
            etf["data_fresh"] = False
            r.etf = etf
            r.status = "unjudged"
            r.a_speed = 0.0
            if qdate is not None and qdate > base:
                etf["size_source"] = "quote-future"
                r.fail_reason = f"ETF规模行情晚于截止日（{qdate.isoformat()} > {base.isoformat()}）"
                r.note = f"行情日期 {qdate.isoformat()} 晚于目标截止日 {base.isoformat()}；疑似未来数据，拒绝采用"
            elif qdate is None:
                etf["size_source"] = "quote-date-missing"
                r.fail_reason = "ETF规模行情缺少日期"
                r.note = "行情缺少可验证日期；不使用无法确认新鲜度的规模"
            else:
                r.fail_reason = "ETF规模行情早于上一交易日"
                r.note = f"行情日期 {qdate.isoformat()}；不使用旧规模"
            etf["fresh_reason"] = r.note
            try:
                etf["tier"] = etf_data.tier(etf)
            except Exception:  # noqa: BLE001
                pass
            continue
        etf["size"] = q["size"]
        etf["size_yi"] = float(q["size"])
        etf["date"] = qdate.isoformat()
        etf["size_date"] = qdate.isoformat()
        etf["size_stale"] = False
        try:
            etf["tier"] = etf_data.tier(etf)
        except Exception:  # noqa: BLE001
            pass
        r.etf = etf
        # 条件2 的硬门槛用刷新后的规模重新确认，避免“报告显示新规模、状态还是旧判定”。
        if etf.get("size") is not None and float(etf["size"]) <= PARAMS["etf_size_min_yi"]:
            r.status = "rejected"
            r.fail_reason = "etf_size_below"
            r.note = f"刷新后规模 {etf['size']} 亿 <= {PARAMS['etf_size_min_yi']} 亿"
            r.a_speed = 0.0
    _persist_refreshed_rows(rows)


def _fetch_fund_info(code: str, as_of: str | None = None, *,
                     area: str | None = None) -> dict[str, Any]:
    """ETF 规模/费率多源抓取；7 天内命中磁盘缓存，不重复抓公开页。

    R-05：传入 as_of 时，实时规模/页面规模只有日期 <= as_of 才可用于覆盖；
    历史 as_of 不得被今天的实时规模或页面快照覆盖。
    历史 as_of 下东财页面/本地 ETF 信息缓存中的费率没有生效日期，不能当作
    历史已知：不读取当前缓存、不抓当前页面，历史费用只认 etf_data.fetch
    的 as_of 截断结果。
    """
    try:
        _asof_day = dt.date.fromisoformat(str(as_of)[:10]) if as_of else None
    except ValueError:
        _asof_day = None
    # M-02：按所属市场当前有效目标判断历史，不能用 CN 最近完成日代替 US/HK。
    _market_area = area
    if not _market_area:
        # 兼容旧直接调用：6 位数字默认 A 股基金；其它代码尽量按市场标识推断。
        if len(str(code)) == 6 and str(code).isdigit():
            _market_area = "cn"
        elif "." in str(code) or (str(code).isalpha() and str(code).isupper()):
            _market_area = "us"
        else:
            _market_area = etf_data._area_of_code(str(code))
    if _asof_day is not None:
        # R1/H-01/M-02：只有早于该市场当前有效目标的 as_of 才是真正历史回测；
        # 自动目标（含 atlas 自动探测传入）即使早于 today 也不是历史。
        _latest_completed = _current_market_target(_market_area)
        if _latest_completed is None:
            _latest_completed = dt.date.today()
        _is_historical = _asof_day < _latest_completed
        if _is_historical and area is None:
            # 旧无 area 参数直调：若另一个市场当前自动目标正是 as_of，则按该当前快照处理。
            # 正式调用方（_etf_judge）始终显式传指数所属 area。
            if any(a != _market_area and d == _asof_day
                   for a, d in AREA_TARGETS.items()):
                _is_historical = False
        if _is_historical:
            return {"source": "historical-unavailable", "size": None, "date": "",
                    "size_source": "historical-no-undated-info",
                    "fee": None, "fee_parts": None, "manage_fee": None,
                    "custody_fee": None, "fee_source": "", "fee_complete": False}
    cached = _read_etf_cache(code)
    if cached is not None:
        rec = dict(cached)
        q = _latest_etf_size(code)
        if q and _asof_ok(q.get("date"), as_of):
            rec["size"] = q["size"]
            rec["date"] = q.get("date") or rec.get("date")
            rec["size_source"] = "eastmoney-quote"
        else:
            # 实时行情不可用：不拿基金页/旧缓存的规模冒充当前规模。
            rec["size"] = None
            rec["date"] = ""
            rec["size_source"] = "quote-unavailable"
        return rec
    rec: dict[str, Any] = {"source": "eastmoney"}
    # 先读 jbgk 页：同一页同时有实际规模与分项费率
    try:
        jb_text = _retry(
            lambda: _http_text(f"https://fundf10.eastmoney.com/jbgk_{code}.html"),
            attempts=2, base_delay=0.5)
    except Exception:  # noqa: BLE001
        jb_text = ""
    if jb_text:
        size, date = _parse_size_text(jb_text)
        if size is not None:
            rec["size"] = size
            if date:
                rec["date"] = date
        fees = _parse_fee_components(jb_text)
        if fees and "管理费率" in fees and "托管费率" in fees:
            rec["fee_parts"] = fees
            rec["fee"] = round(sum(fees.values()), 4)
            rec["fee_source"] = "基金概况页实际分项"
            rec["fee_complete"] = True
    if not (rec.get("size") is not None and rec.get("fee_complete")):
        try:
            got = fund_enrich.fetch_fund(code)
            for k, v in got.items():
                if v is not None and k not in rec:
                    rec[k] = v
        except Exception:  # noqa: BLE001
            pass

    sources = (
        f"https://fund.eastmoney.com/{code}.html",
        f"https://fund.eastmoney.com/f10/jbgk_{code}.html",
        f"https://fundf10.eastmoney.com/jjfl_{code}.html",
        f"https://fundf10.eastmoney.com/gmbd_{code}.html",
    )
    for url in sources:
        try:
            text = _retry(lambda u=url: _http_text(u), attempts=2, base_delay=0.5)
        except Exception:  # noqa: BLE001
            continue
        size, date = _parse_size_text(text)
        if size is not None:
            rec["size"] = size
            if date:
                rec["date"] = date
            rec["source"] = "eastmoney-page"
        fees = _parse_fee_components(text)
        if fees and "管理费率" in fees and "托管费率" in fees:
            rec["fee_parts"] = fees
            rec["fee"] = round(sum(fees.values()), 4)
            rec["fee_complete"] = True
            rec["fee_source"] = "基金页面实际分项"
        if rec.get("size") is not None and rec.get("fee_complete"):
            break
    q = _latest_etf_size(code)
    if q and _asof_ok(q.get("date"), as_of):
        rec["size"] = q["size"]
        rec["date"] = q.get("date") or rec.get("date")
        rec["size_source"] = "eastmoney-quote"
    elif as_of:
        # 实时行情不属于该 as_of（缺失/未来日期）：不采用，也不写回缓存污染实时运行。
        rec["size"] = None
        rec["date"] = ""
        rec["size_source"] = "quote-unavailable"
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


def _etf_judge(info: index_universe.IndexInfo, ds: data_source.DataSource) -> dict[str, Any]:
    """条件 2：返回 {status: pass/reject/size_unknown, reason, etf, etfs, note}。"""
    r = _retry(lambda: ds.fetch_tracking_funds(info.code, area=info.area))
    if getattr(r, "degraded", False):
        return {"status": "unjudged", "reason": "tracking_degraded",
                "etf": None, "etfs": [],
                "note": f"跟踪基金关系来自降级缓存：{getattr(r, 'reason', '') or '数据未更新'}"}
    if not r.ok:
        # 接口明确“暂无跟踪基金数据”是事实：该指数没有可交易 ETF，属否决；
        # 超时/429/结构异常才是“没查成”，记未判定。
        if "暂无跟踪基金数据" in (r.reason or ""):
            return {"status": "reject", "reason": "no_etf_listed",
                    "etf": None, "etfs": [], "note": "接口明确返回空"}
        return {"status": "unjudged", "reason": f"跟踪基金取数失败：{r.reason or '未知'}",
                "etf": None, "etfs": []}
    rows = [x for x in (r.data or []) if isinstance(x, dict)]
    if not rows:
        return {"status": "reject", "reason": "no_etf_listed",
                "etf": None, "etfs": [], "note": "接口明确返回空"}
    etfs = [x for x in rows if _is_listed_etf(x)]
    if not etfs:
        return {"status": "reject", "reason": "no_etf_listed",
                "etf": None, "etfs": [], "note": "基金列表全部为场外（jj）"}

    out_etfs: list[dict[str, Any]] = []
    unknown: list[dict[str, Any]] = []
    stale: list[dict[str, Any]] = []
    as_of_str = str(_cached_end(info))
    for x in etfs:
        code = str(x.get("stockCode") or "").strip()
        rec = {"code": code,
               "name": str(x.get("shortName") or x.get("name") or ""),
               "full_name": str(x.get("name") or x.get("shortName") or ""),
               "exchange": str(x.get("exchange") or "").lower(), "size": None, "date": None}
        if len(code) == 6 and code.isdigit():
            # 理杏仁基金接口：规模/管托费/成交额/净值优先。
            try:
                m = etf_data.fetch(code, mode=os.environ.get("IIA_ETF_MODE", "postclose"),
                                   as_of=as_of_str)
                rec["size_yi"] = m.get("size_yi")
                rec["size_date"] = m.get("size_date")
                rec["trade_date"] = m.get("trade_date")
                rec["volume"] = m.get("volume")
                rec["amount"] = m.get("amount")
                rec["close"] = m.get("close")
                rec["nav"] = m.get("nav")
                rec["nav_date"] = m.get("nav_date")
                rec["premium_pct"] = m.get("premium_pct")
                rec["premium_basis"] = m.get("premium_basis")
                rec["premium_date"] = m.get("premium_date")
                rec["premium_reason"] = m.get("premium_reason")
                rec["manage_fee"] = m.get("manage_fee")
                rec["custody_fee"] = m.get("custody_fee")
                rec["sales_fee"] = m.get("sales_fee")
                rec["fee_date"] = m.get("fee_date")
                rec["fee_complete"] = bool(m.get("fee_complete"))
                rec["data_fresh"] = m.get("data_fresh")
                rec["fresh_reason"] = m.get("fresh_reason")
                rec["expected_trade_date"] = m.get("expected_trade_date")
                rec["tier"] = m.get("tier")
                if rec["size_yi"] is not None:
                    rec["size"] = rec["size_yi"]
                    rec["date"] = rec.get("size_date") or ""
                    rec["size_source"] = "lixinger-fund"
            except Exception:
                pass
            try:
                got = _retry(lambda c=code: _call_fetch_fund_info(c, as_of_str, info.area),
                             attempts=3, base_delay=0.6)
                _got_size_date = str(got.get("date") or got.get("size_date") or "")[:10]
                _rec_size_date = str(rec.get("size_date") or "")[:10]
                if (got.get("size") is not None
                        and _asof_ok(_got_size_date, as_of_str)
                        and (not _rec_size_date or _got_size_date >= _rec_size_date)):
                    rec["size"] = float(got["size"])
                    rec["date"] = _got_size_date or rec.get("date")
                    if _got_size_date:
                        rec["size_date"] = _got_size_date
                # M-05：按字段合并；东财不完整的结果不得把理杏仁已完整的 fee_complete 覆盖为 False。
                _got_complete = bool(got.get("fee_complete"))
                if _got_complete:
                    rec["fee_complete"] = True
                    # 两边都完整时，优先采用分项最全的东财 fee_parts 求和（含销售服务费/
                    # 其他费用/税费）或完整 fee；只有分项/汇总都取不到时才回落理杏仁管托。
                    _parts = got.get("fee_parts")
                    _used_parts = False
                    if isinstance(_parts, dict) and "管理费率" in _parts and "托管费率" in _parts:
                        try:
                            _sum = sum(float(v) for v in _parts.values() if v is not None)
                        except (TypeError, ValueError):
                            _sum = None
                        if _sum is not None:
                            # 汇总 fee 若比已解析分项更高（页面还有未分项费用），取较高者避免低估成本。
                            try:
                                _alt = (float(got["fee"])
                                        if got.get("fee") is not None else None)
                            except (TypeError, ValueError):
                                _alt = None
                            if _alt is not None and _alt > _sum:
                                _sum = _alt
                            rec["fee_parts"] = dict(_parts)
                            rec["fee"] = round(_sum, 4)
                            rec["fee_source"] = got.get("fee_source") or "基金页面实际分项"
                            _used_parts = True
                    if not _used_parts and got.get("fee") is not None:
                        try:
                            rec["fee"] = round(float(got["fee"]), 4)
                            rec["fee_source"] = got.get("fee_source") or "基金接口汇总"
                            _used_parts = True
                        except (TypeError, ValueError):
                            pass
                    if _used_parts:
                        # 保留费率来源与日期（东财页面无单独生效日时用本次 as_of 标注）。
                        rec["fee_date"] = got.get("fee_date") or got.get("date") or as_of_str
                        rec["fee_checked_at"] = dt.datetime.now().isoformat(timespec="seconds")
                    elif rec.get("fee_parts") is None and isinstance(_parts, dict):
                        rec["fee_parts"] = dict(_parts)
                else:
                    if rec.get("fee_complete") is None:
                        rec["fee_complete"] = False
                    # 已有完整的理杏仁管托费时，不采用“分项未解析”的汇总费率覆盖兜底路径。
                    if (rec.get("fee") is None and not rec.get("fee_complete")
                            and got.get("fee") is not None):
                        rec["fee"] = got.get("fee")
                        rec["fee_source"] = "基金接口汇总（分项未解析）"
                    if rec.get("fee_parts") is None and got.get("fee_parts") is not None:
                        rec["fee_parts"] = got.get("fee_parts")
                rec["tracking_error"] = got.get("tracking_error") or rec.get("tracking_error")
            except Exception as e:  # noqa: BLE001
                rec["note"] = f"规模取数失败：{type(e).__name__}"
            if not rec.get("trade_date"):
                try:
                    m = etf_data.fetch(code, force=True,
                                       mode=os.environ.get("IIA_ETF_MODE", "postclose"),
                                       as_of=as_of_str)
                    for k in ("trade_date", "close", "volume", "amount", "nav", "nav_date",
                              "premium_pct", "premium_basis", "premium_reason",
                              "premium_date", "size_yi", "size_date",
                              "data_fresh", "fresh_reason", "expected_trade_date"):
                        if m.get(k) is not None:
                            rec[k] = m[k]
                    if m.get("size_yi") is not None:
                        rec["size"] = m["size_yi"]
                    rec["tier"] = m.get("tier") or rec.get("tier")
                except Exception:
                    pass
            if rec.get("size") is not None:
                # 东财报价规模是当前实时规模（亿元），覆盖更旧的 f_as。
                rec["size_yi"] = float(rec["size"])
                rec["size_source"] = rec.get("size_source") or "eastmoney-size"
            # R1：规模日期与价格/净值/折溢价一起判新鲜度；东财新鲜规模可修复 f_as 旧规模。
            _exp_fresh = str(rec.get("expected_trade_date") or "")
            if _exp_fresh:
                _fkeys = ("trade_date", "nav_date", "premium_date", "size_date")
                _bad_f = [k for k in _fkeys
                          if not rec.get(k) or str(rec.get(k))[:10] < _exp_fresh[:10]]
                rec["data_fresh"] = not _bad_f
                if _bad_f:
                    rec["fresh_reason"] = (
                        f"ETF行情/净值/折溢价/规模未达最近交易日 {_exp_fresh}（"
                        + "、".join(f"{k}={rec.get(k) or '缺失'}" for k in _bad_f) + "）")
                else:
                    rec.pop("fresh_reason", None)
            try:
                rec["tier"] = etf_data.tier(rec)
            except Exception:
                pass
        if rec["size"] is None:
            d = _date(rec.get("date"))
            if d is not None and (dt.date.today() - d).days > 365:
                rec["_stale"] = True
                stale.append(rec)
            else:
                unknown.append(rec)
        out_etfs.append(rec)

    return _decide_etf(out_etfs)


def _decide_etf(etfs: list[dict[str, Any]]) -> dict[str, Any]:
    """条件 2 的纯决策（不取数，便于单测）。

    etfs 每项含 size（亿或 None）/ date / tier；现行口径（v365）：
    **显式只放行 tier == "L4"**（同日官方净值折溢价、规模≥2 亿、管托费完整），
    L4-ref/L4-proxy/L4-unverified 及未知/缺失 tier 不得落入“规模>2亿”的兜底 pass。
    """
    known = [x for x in etfs if x.get("size") is not None]
    unknown = [x for x in etfs if x.get("size") is None and not x.get("_stale")]
    min_size = PARAMS["etf_size_min_yi"]

    def _best_known():
        return max(known, key=lambda x: x["size"]) if known else None

    def _is_fresh(x):
        # H-02：只有明确新鲜且带 size_date 的候选才能进入规模/折溢价/停牌定性。
        # 缺失 data_fresh、fresh_reason、缺 size_date 或旧数据一律 unresolved。
        return (not x.get("_stale")
                and x.get("data_fresh") is True
                and not str(x.get("fresh_reason") or "").strip()
                and bool(str(x.get("size_date") or "").strip()))

    # R-04/H-03：显式白名单 + 新鲜度；仅新鲜 L4 且规模 >2 亿可放行。
    l4 = [x for x in known
          if _is_fresh(x) and x.get("tier") == "L4"
          and float(x["size"]) > min_size]
    if l4:
        best = max(l4, key=lambda x: x["size"])
        return {"status": "pass", "reason": "", "etf": best, "etfs": etfs,
                "note": "同日折溢价合格、规模≥2亿、管托费完整（L4）"}
    # M-01：逐只候选分类。只有“确定失败”的候选才能进入否决；
    # 只要还有可能达标的未完成候选（非 L4/规模未知/新鲜度不足），必须 unjudged。
    unresolved: list[dict[str, Any]] = []
    definite: list[tuple[str, dict[str, Any]]] = []
    for x in etfs:
        if x.get("_stale"):
            continue
        if not _is_fresh(x):
            unresolved.append(x)
            continue
        tier = x.get("tier")
        if x.get("size") is None:
            unresolved.append(x)
            continue
        sz = float(x["size"])
        if sz <= min_size:
            definite.append(("size_below_2yi", x))
            continue
        if tier == "L2":
            definite.append(("etf_premium_over_5", x))
        elif tier == "L3":
            definite.append(("size_below_2yi", x))
        elif tier == "L1":
            definite.append(("etf_not_tradable", x))
        elif tier == "L4":
            # 理论上上面已放行；保留为未判定兜底，绝不按规模兜底 pass。
            unresolved.append(x)
        else:
            unresolved.append(x)
    if unresolved:
        known_unres = [x for x in unresolved if x.get("size") is not None]
        cand_pool = known_unres or unresolved
        best = max(cand_pool, key=lambda x: (x.get("size") is not None,
                                             x.get("size") or 0,
                                             str(x.get("code") or "")))
        if all(not _is_fresh(x) for x in unresolved):
            return {"status": "unjudged", "reason": "etf_price_stale",
                    "etf": best, "etfs": etfs,
                    "note": best.get("fresh_reason")
                    or "ETF行情/净值/折溢价未达最近交易日"}
        if not known_unres:
            return {"status": "unjudged", "reason": "size_fetch_failed",
                    "etf": best, "etfs": etfs,
                    "note": f"有 ETF 但 {len(unresolved)} 只规模多源重试仍取不到"}
        tiers = sorted({str(x.get("tier") or "缺失") for x in unresolved})
        return {"status": "unjudged", "reason": "etf_data_incomplete",
                "etf": best, "etfs": etfs,
                "note": ("仅 L4 可放行；仍有候选未完成核验（tier="
                         + "、".join(tiers or ["缺失"]) + "），不能整组否决")}
    if definite:
        reason, best = sorted(
            definite, key=lambda it: (-float(it[1].get("size") or 0),
                                      str(it[1].get("code") or "")))[0]
        notes = {"etf_premium_over_5": "折溢价绝对值超过 5%",
                 "size_below_2yi": "规模不足 2 亿元",
                 "etf_not_tradable": "停牌/无成交"}
        return {"status": "reject", "reason": reason, "etf": best,
                "etfs": etfs, "note": notes.get(reason, reason)}
    if etfs and all(x.get("_stale") for x in etfs):
        return {"status": "reject", "reason": "etf_delisted", "etf": None,
                "etfs": etfs, "note": "全部 ETF 规模/净值超过 1 年未更新"}
    # 无任何可放行/可失败候选（防御性）：按数据不完整未判定，不使用规模兜底 pass。
    return {"status": "unjudged", "reason": "etf_data_incomplete",
            "etf": _best_known(), "etfs": etfs,
            "note": "仅 L4 可放行；当前 ETF 数据不完整待补齐"}


def _date(s: Any) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 单指数
@dataclass
class Row:
    area: str
    code: str
    name: str
    status: str = "unjudged"          # selected / rejected / unjudged / size_unknown
    fail_reason: str = ""
    note: str = ""
    current_pcts: dict[str, float | None] = field(default_factory=dict)
    current_values: dict[str, float | None] = field(default_factory=dict)
    data_end: str = ""                    # 实际最后交易日；不是运行日
    low_metrics: list[str] = field(default_factory=list)
    c4_metrics: list[str] = field(default_factory=list)
    c5_metrics: list[str] = field(default_factory=list)
    c4: dict[str, Any] = field(default_factory=dict)
    c5: dict[str, Any] = field(default_factory=dict)
    c6: dict[str, Any] = field(default_factory=dict)
    gate: dict[str, Any] = field(default_factory=dict)
    etf: dict[str, Any] | None = None
    etfs: list[dict[str, Any]] = field(default_factory=list)
    a_speed: float = 0.0                 # 入选清单排序用；不展示计算过程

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
    """数据请求终点：按该市场实际交易日历解析最近已完成交易日（M-02）。

    显式历史截止日为周末/节假日时回退到此前最近交易日；未指定目标时
    取该市场日历最近已完成交易日（不再用 A 股 items[0] 外推 HK/US）。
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
    if not r.ok:
        if "暂无跟踪基金数据" in (r.reason or ""):
            return False
        return None
    rows = [x for x in (r.data or []) if isinstance(x, dict)]
    return any(_is_listed_etf(x) for x in rows)


def _fund_lookup(points, field):
    """日期 -> 当时可见的最新财报值（reportDate <= date）。"""
    pairs = sorted((p.visible_from, getattr(p, field, None)) for p in points
                   if getattr(p, field, None) is not None)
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
    if has_etf is False:
        row.status = "rejected"
        if index_universe.is_hk_related(info):
            row.fail_reason = "hk_etf_out_of_scope"
            row.note = "仅境外账户 ETF 或接口未覆盖；本报告选指暂不纳入，不等于无 ETF"
        else:
            row.fail_reason = "no_etf_listed"
            row.note = "跟踪基金接口未返回沪深场内 ETF"
        return row
    if has_etf is None:
        row.status, row.fail_reason = "unjudged", "跟踪基金取数失败"
        return row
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
    # R-06：降级缓存（ok=True,degraded=True 的旧缓存）不得当作目标截止日快照。
    if getattr(r, "degraded", False):
        row.status = "unjudged"
        row.fail_reason = "日频使用降级缓存"
        row.note = (f"{getattr(r, 'reason', '') or '数据源返回降级缓存'}；"
                    f"末个交易日 {row.data_end or '缺失'}，目标截止日 {end.isoformat()}")
        return row
    # 日频末日必须正好等于目标截止日；落后（旧缓存）或超前（疑似前视）都不计算统计。
    _last_date = _date(row.data_end)
    if _last_date is None or _last_date != end:
        row.status = "unjudged"
        if _last_date is not None and _last_date > end:
            row.fail_reason = f"日频数据晚于目标截止日（{row.data_end} > {end.isoformat()}）"
        else:
            row.fail_reason = (f"日频数据未更新至目标截止日（末个交易日 "
                               f"{row.data_end or '缺失'}，目标 {end.isoformat()}）")
        row.note = "旧日频/非目标日快照不用于计算当前分位与条件"
        return row

    pcts, masks, current = _pcts(daily, f"{info.area}_{info.code}")
    row.current_pcts = current
    row.current_values = {"PE": last.pe, "PB": last.pb, "PS": last.ps}
    gates = {m: _gate_info(pcts[m]) for m in ("PE", "PB", "PS")}
    row.gate = gates
    if not any(g.get("ready") for g in gates.values()):
        row.status, row.fail_reason = "rejected", "c1_no_zone"
        row.note = "三指标均未进入估值分区"
        return row

    low_metrics = [m for m in ("PE", "PB", "PS")
                   if current.get(m) is not None and current[m] <= PARAMS["low_zone"]]
    row.low_metrics = low_metrics
    if not c3_ok(low_metrics):
        row.status, row.fail_reason = "rejected", "c3_not_low"
        row.note = (f"低区指标 {len(low_metrics)} 个（{('、'.join(low_metrics) or '无')}），"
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
    st = ej.get("status")
    if st == "reject":
        row.status, row.fail_reason = "rejected", ej.get("reason") or "no_etf_listed"
        row.note = ej.get("note") or ""
        return row
    if st != "pass":
        row.status, row.fail_reason = "unjudged", ej.get("reason") or "ETF 未判定"
        row.note = ej.get("note") or ""
        return row
    etf = row.etf or {}
    tier = str(etf.get("tier") or "")
    if tier == "L1":
        row.status, row.fail_reason = "rejected", "etf_not_tradable"
        row.note = "ETF 停牌/无成交（L1）"
        return row
    if tier == "L2":
        row.status, row.fail_reason = "rejected", "etf_premium_over_5"
        row.note = "ETF 折溢价绝对值超过 5%（L2）"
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
    if not c5_all_ok(c5_passed):
        row.status, row.fail_reason = "rejected", "c5_ev_not_positive"
        row.note = ("条件4：PE/PB/PS 三个指标须全部通过全低区净期望；"
                    f"当前通过 {('、'.join(c5_passed) or '无')}")
        return row

    c4_passed = [m for m in low_metrics
                 if tests[m]["_c4"] is not None and tests[m]["_c4"].passed]
    if not c4_all_ok(low_metrics, c4_passed):
        row.status, row.fail_reason = "rejected", "c4_ev_not_positive"
        row.note = ("条件3：所有当前 ≤20% 的指标都须通过窄窗净期望；"
                    f"当前低区 {('、'.join(low_metrics) or '无')}，"
                    f"通过 {('、'.join(c4_passed) or '无')}")
        return row
    row.c5_metrics = ["PE", "PB", "PS"]
    row.c4_metrics = list(low_metrics)
    # 条件5：当前低分位指标不论 2 个还是 3 个，对应财务都必须严格上升。
    # 三个分位均 ≤20% 不再直接通过；缺财报/不足两期记未判定。
    try:
        fin_metrics = list(config.FIN_METRICS) + ["q.bs.toe.t"]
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
        row.note = (f"{getattr(fr, 'reason', '') or '财务数据来自旧缓存'}；"
                    f"日频截止 {row.data_end}，不使用过时披露替代")
        return row
    fin_points, _ = contracts.normalize_fin(
        fr.data, code=info.code, allow_total_equity_fallback=True)
    _as_of = None
    try:
        _as_of = dt.date.fromisoformat(str(row.data_end)[:10]) if row.data_end else None
    except ValueError:
        _as_of = None
    c5f = c5_financial_growth(fin_points, low_metrics, daily, as_of=_as_of)
    row.c6 = c5f
    if c5f["status"] == "unjudged":
        row.status, row.fail_reason = "unjudged", "c5财务字段缺失：" + c5f["reason"]
        return row
    if not c5f["passed"]:
        row.status, row.fail_reason = "rejected", "c5_financial_decline"
        row.note = "条件5：" + c5f["detail"]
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
    """R4：缓存行必须仍达到当前目标日，selected 行还需 ETF 四类日期全部新鲜。"""
    if not isinstance(row, dict):
        return False
    status = row.get("status")
    data_end = str(row.get("data_end") or "")[:10]
    tgt = target.isoformat()
    if status in ("selected", "rejected") and data_end and data_end != tgt:
        return False
    if status == "selected":
        if data_end != tgt:
            return False
        etf = row.get("etf")
        if not isinstance(etf, dict):
            return False
        if etf.get("data_fresh") is False or str(etf.get("fresh_reason") or "").strip():
            return False
        exp = str(etf.get("expected_trade_date") or "")
        if not exp:
            try:
                exp = etf_data.expected_trade_date(info.area, target).isoformat()
            except Exception:  # noqa: BLE001
                return False
        for k in ("trade_date", "nav_date", "premium_date", "size_date"):
            v = str(etf.get(k) or "")[:10]
            if not v or v < exp:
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


def _persist_refreshed_rows(rows: list[Row]) -> None:
    """M-04：收尾实时规模/新鲜度刷新后的 Row 同步回已有 resume 缓存。

    只覆盖本次实际存在行缓存文件的标的（不凭空为直接单测新建缓存）；
    `_write_cache` 会重算 cache_sig，下一轮 --resume 读到 rejected/unjudged
    或更新后规模，不会复活刷新前的 selected。
    """
    for r in rows:
        try:
            if not getattr(r, "code", ""):
                continue
            info = index_universe.IndexInfo(area=r.area, code=r.code, name=r.name)
            if not _cache_path(info).is_file():
                continue
            _write_cache(info, r)
        except Exception:  # noqa: BLE001
            continue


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
    """当下估值/分位：PE/PB/PS 三行，供 CSV/MD 单列使用。"""
    lines = []
    for m in ("PE", "PB", "PS"):
        pct = r.current_pcts.get(m)
        val = (r.current_values or {}).get(m)
        ps = "—" if pct is None else f"{pct * 100:.1f}%"
        vs = "—" if val is None else f"{val:.1f}×"
        lines.append(f"{m} {vs}  {ps}")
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

def _selected_rows(rows: list[Row]) -> list[dict[str, Any]]:
    out = []
    holdings = _load_holdings()
    for r in sorted(rows, key=lambda x: (AREA_ORDER.get(x.area, 9),
                                          -(x.a_speed or _a_speed(x)), x.name or x.code)):
        etf = r.etf or {}
        # 报告只读冻结结果，渲染阶段不再请求 ETF 规模。
        r.current_values = _current_values(r)
        etf_code = str(etf.get("code", "") or "")
        etf_name = _etf_short(etf.get("name", "") or "")
        out.append({
            "区域": r.area,
            "指数/ETF/规模": (f"{r.name} {r.code}\n{etf_code} {etf_name}\n"
                              f"{_fmt_size(etf.get('size'))}"),
            "持有": (holdings.get(r.code, {}) or {}).get("etf", "已持有") if r.code in holdings else "",
            "A 综合/季": _pct2(r.a_speed or _a_speed(r)),
            "当下估值/分位": _valuation_text(r),
            "历史当下估值买入统计": _condition_details(r.c4, r.c4_metrics),
            "历史低估区买入统计": _condition_details(r.c5, ["PE", "PB", "PS"]),
            "业绩增长": (r.c6 or {}).get("detail", ""),
        })
    return out


def write_outputs(rows: list[Row], out_dir: pathlib.Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    # R-06：逐行核对数据截止日；落后/超出目标截止日的 selected/rejected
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
        data_lag_rows.append({"area": r.area, "code": r.code, "name": r.name,
                              "status": r.status, "data_end": r.data_end or "",
                              "target": target})
        r.status = "unjudged"
        if not r.data_end:
            r.fail_reason = f"数据截止日缺失（目标 {target}）"
        elif r.data_end < target:
            r.fail_reason = f"数据截止日落后（{r.data_end} < {target}）"
        else:
            r.fail_reason = f"数据截止日晚于目标截止日（{r.data_end} > {target}）"
        r.note = (r.note + "；" if r.note else "") + "数据截止日与目标不一致，不计入已判定"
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
    counts = {"total": len(rows), "selected": len(selected),
              "rejected": len(rejected), "unjudged": len(unjudged),
              "size_unknown": len(size_unknown),
              "judged": len(selected) + len(rejected),
              "data_cutoff": (min(area_end.values()) if area_end
                              else str(dt.date.today())),
              "data_end_by_area": area_end,
              "data_end_max_by_area": area_end_max,
              "data_lag_rows": data_lag_rows,
              "counts_by_area": area_count}
    _unconf_areas = _unconfirmed_areas()
    _atomic_write_text(out_dir / "results.json", json.dumps(
        {"params": PARAMS, "params_hash": PARAMS_HASH,
         "build_id": os.environ.get("IIA_BUILD_ID", ""), "counts": counts,
         "target_unconfirmed": _unconf_areas,
         "target_confirmed": not _unconf_areas,
         "rows": [r.as_dict() for r in rows]}, ensure_ascii=False, indent=1))

    def _csv(name: str, items: list[dict[str, Any]], cols: list[str]) -> None:
        tmp = out_dir / (name + ".tmp")
        with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(items)
        tmp.replace(out_dir / name)

    _csv("selected.csv", _selected_rows(selected),
         ["区域", "指数/ETF/规模", "持有", "A 综合/季", "当下估值/分位",
          "历史当下估值买入统计", "历史低估区买入统计", "业绩增长"])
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
    return counts


def _write_md(out_dir, rows, counts):
    lines = [f"# 选指报告 {dt.date.today().isoformat()}", ""]
    _area_names = {"cn": "A股", "hk": "港股", "us": "美股"}
    _ends = counts.get("data_end_by_area") or {}
    _date_text = " · ".join(f"{_area_names.get(a, a)} {_ends[a]}" for a in ("cn", "hk", "us") if a in _ends)
    lines += ["**五条同时满足才入选；没有 ETF 一律否决；取不到数据记“未判定”，不算否决。**",
              f"**数据截止：{_date_text or counts.get('data_cutoff', '')}。**", ""]
    _unconf = _unconfirmed_areas()
    if _unconf:
        lines += ["⚠️ **目标日未确认最新**：" + "、".join(_unconf) +
                  " 的探测未确认最新交易日（可能回退缓存/保持候选日），"
                  "本报告不能视为已确认最新。", ""]
    _lag = counts.get("data_lag_rows") or []
    if _lag:
        lines += ["**数据截止落后/不一致行（不计入已判定）**：" + "、".join(
            f"{x.get('area')}:{x.get('code')}（{x.get('data_end') or '缺失'} vs 目标 {x.get('target')}）"
            for x in _lag[:50]) + "。", ""]
    lines += ["第三列=当前低分位窗口；第四列=全历史低区。净期望=持有N季度平均收益（扣费后）；真实收益中位=样本中位数（扣费后）；实际收益=点位涨跌（扣费前）。归因Δln=估值贡献+反推基本面；反推基本面=真实基本面+残差；分红单列。ETF规模=份额×收盘价。PC估值排序：非负值在前、负值在后，负值按更高估值处理。", ""]
    lines += [f"- 本次 {counts['total']} 只：判定 {counts['judged']}（入选 {counts['selected']} / 否决 {counts['rejected']}）、"
              f"未判定 {counts['unjudged']}、规模未核实 {counts['size_unknown']}。",
              f"- 参数：{json.dumps(PARAMS, ensure_ascii=False)}", ""]
    sel = _selected_rows([r for r in rows if r.status == "selected"])
    lines += ["## 入选清单", ""]
    if sel:
        lines.append("| 指数/ETF/规模 | A 综合/季 | 当下估值/分位 | 历史当下估值买入统计 | 历史低估区买入统计 | 业绩增长 |")
        lines.append("|---|---:|---|---|---|---|")
        for x in sel:
            first = str(x["指数/ETF/规模"]).replace("\n", "<br>")
            a = str(x.get("A 综合/季", "")).replace("\n", "<br>")
            val = str(x["当下估值/分位"]).replace("\n", "<br>")
            c4 = str(x["历史当下估值买入统计"]).replace("\n", "<br>")
            c5 = str(x["历史低估区买入统计"]).replace("\n", "<br>")
            c6 = str(x.get("业绩增长", "")).replace("\n", "<br>")
            lines.append(f"| {first} | {a} | {val} | {c4} | {c5} | {c6} |")
    else:
        lines.append("（本次无入选）")
    for title, st in (("否决清单", "rejected"), ("未判定清单", "unjudged")):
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

    sel_rows = sorted([r for r in rows if r.status in ("selected",)],
                      key=lambda x: (AREA_ORDER.get(x.area, 9),
                                     -(x.a_speed or _a_speed(x)), x.name or x.code))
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
    def _area_ranks(items):
        out = {}
        seq = {}
        for x in items:
            seq[x.area] = seq.get(x.area, 0) + 1
            out[x.code] = (x.area, seq[x.area])
        return out

    curr_rank = _area_ranks(sel_rows)
    prev_rank = _area_ranks(sorted(prev_sel, key=lambda x: (AREA_ORDER.get(x.area, 9),
                                                             -(x.a_speed or _a_speed(x)),
                                                             x.name or x.code)))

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
            pa, pn = prev_rank[r.code]
            ca, cn = curr_rank[r.code]
            if pa == ca:
                flags.append(f"A 排名 {pn}→{cn}")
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
            pa, pn = prev_rank[code]
            ca, cn = curr_rank.get(code, (pa, 0))
            d = pn - cn if pa == ca else 0
            return "仍在入选", (f"A 排名 {pn}→{cn}" if d else "排名不变"), a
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
    for x, r in zip(sel, sel_rows):
        name, code, ecode, ename, size_txt = _index_etf_lines(x)
        held_mark = ("<span class='hold-badge'>已持有</span>" if r.code in held_codes else "")
        watch_mark = ("<span class='watch-badge'>已关注</span>" if r.code in watch_codes else "")
        watch_star = (
            f"<button type='button' class='watch-star' data-code='{esc(r.code)}' "
            f"title='加入/移除本页关注'>☆</button>")
        first_html = (
            f"<td class='idxcell' rowspan='3'>"
            f"<div class='idx-name'>{esc(name)}{held_mark}{watch_mark}{watch_star}</div>"
            f"<div class='idx-code'>{esc(code)}</div>"
            f"<div class='idx-etfcode'>{esc(ecode)}</div>"
            f"<div class='idx-etfname'>{esc(ename)}</div>"
            f"<div class='idx-size'>{esc(size_txt)}</div>"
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
            row_attr = f" class='sel-row' data-code='{esc(r.code)}'"
            if k == 0:
                selected_html += "<tr" + row_attr + ">" + first_html + cells + "</tr>"
            else:
                selected_html += "<tr" + row_attr + ">" + cells + "</tr>"

    if not sel_rows:
        selected_html = "<tr><td colspan='5' class='empty'>（本次无入选）</td></tr>"

    rank_html = ""
    _area_seq = {}
    for r in sel_rows:
        _area_seq[r.area] = _area_seq.get(r.area, 0) + 1
        i = _area_seq[r.area]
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
        tail.append(fold("未判定清单", len(unj), table(unj, ["名称/代码", "原因"])))
    if unk:
        tail.append(fold("规模未核实清单", len(unk), table(unk, ["名称/代码", "已确认ETF", "说明"])))
    empty_n = []
    if not unj:
        empty_n.append("未判定 <b>0</b>")
    if not unk:
        empty_n.append("规模未核实 <b>0</b>")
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
    _area_counts = counts.get("counts_by_area") or {}
    _date_bits = [f"{_area_labels.get(a, a)}（{_area_counts[a]}） {_ends.get(a, '—')}"
                  for a in ("cn", "hk", "us") if a in _area_counts]
    _date_text = " · ".join(_date_bits) or f"数据截止 {counts.get('data_cutoff', '')}"
    _complete = ("完整" if counts.get("unjudged", 0) == 0
                 else f"不完整：{counts['unjudged']} 只未判定")
    _unconf = _unconfirmed_areas()
    _warn_html = ""
    if _unconf:
        _warn_html = (
            "<div style='margin:10px 0;padding:9px 12px;border:1px solid #d9a441;"
            "background:#fff8e5;color:#6b4d14;border-radius:9px;font-size:12px;"
            "font-weight:700'>⚠️ 目标日未确认最新："
            + esc("、".join(_area_labels.get(a, a) for a in _unconf))
            + "。探测未确认最新交易日，本报告不能视为已确认最新。</div>")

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

    h = (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>选指报告 {report_date}</title><style>{css}</style></head><body>"
        "<div class='wrap'>"
        "<div class='top'><div>"
        "<h1>选指报告</h1>"
        f"<p class='sub'>数据日期：{_date_text}。数据完整度：{_complete}。</p>"
        + "</div></div>"
        + _warn_html
        +
        "<div class='kpis'>"
        f"<div class='kpi'><b>扫描指数</b><strong>{counts['total']}</strong></div>"
        f"<div class='kpi good'><b>入选</b><strong>{counts['selected']}</strong></div>"
        f"<div class='kpi warn'><b>否决</b><strong>{counts['rejected']}</strong></div>"
        f"<div class='kpi'><b>未判定 / 规模未核实</b><strong>{counts['unjudged']} / {counts['size_unknown']}</strong></div>"
        "</div>"
        + hold_strip
        + f"<div class='section'><h2><button type='button' class='list-toggle' onclick='toggleRank(this)'>入选清单 <span class='count'>{counts['selected']}</span></button></h2>"
        "<p class='sub'>第三列=当前低分位窗口；第四列=全历史低区。净期望=持有N季度平均收益（扣费后）；真实收益中位=样本中位数（扣费后）；实际收益=点位涨跌（扣费前）。归因Δln=估值贡献+反推基本面；反推基本面=真实基本面+残差；分红单列。ETF规模=份额×收盘价。</p>"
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
                 "etf": (r.etf or {}).get("code"), "etf_size": (r.etf or {}).get("size")}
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
    if DIRECT_TARGET_UNCONFIRMED:
        print("⚠️ 目标日未确认最新：" + "、".join(sorted(DIRECT_TARGET_UNCONFIRMED)) +
              "（probe 失败/滞后，保持候选日或回退；相关数据可能被判旧/未判定）", flush=True)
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
    _refresh_etf_sizes([r for r in rows if r.status == "selected"])
    counts = write_outputs(rows, out_dir)
    print(f"\n完成：{counts['total']} 只，判定 {counts['judged']}，未判定 {counts['unjudged']}，"
          f"规模未核实 {counts['size_unknown']}；用时 {time.time() - t0:.0f}s")
    print(f"报告：{_report_path(out_dir)}（另见 report.md / selected.csv / rejected.csv）")
    AREA_TARGETS.clear()
    DIRECT_TARGET_UNCONFIRMED.clear()
    if counts["total"] and counts["unjudged"] / counts["total"] > 0.05:
        return 4
    return 3 if counts["unjudged"] else 0


def _cli() -> int:
    """命令行入口壳（v385）：开始前与结束（成功或异常）后各清理一次；atlas 内部子进程由 atlas 统一清理。"""
    import iia_cleanup
    return iia_cleanup.run_guarded_cli("screen", main)


if __name__ == "__main__":
    sys.exit(_cli())
