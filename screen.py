# -*- coding: utf-8 -*-
"""功能二：全市场「低区 + 高胜率 + 高盈亏比」ETF 筛选（§1.3 / §四）。

用法：
    python screen.py                    # 全量 557 只
    python screen.py --codes 931021,000300
    python screen.py --limit 20 --resume
    python screen.py 选指数              # 触发词也接受

输出：reports_screen/<日期>/ 下 report.md / report.html / selected.csv /
rejected.csv / unjudged.csv / size_unknown.csv / results.json
退出码：0 全部判定；3 有未判定（≤5%）；4 中止（未判定 >5%）。
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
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
import fund_enrich
import index_universe
from stats import criteria, percentile

BASE = pathlib.Path(__file__).resolve().parent
CACHE_DIR = BASE / "cache" / "screen"

#: 功能二全部阈值；任何一项改动都会改变 params_hash，旧缓存自动失效
PARAMS: dict[str, Any] = {
    "low_zone": 0.20,
    "zone_gate_low": 0.20,
    "zone_gate_high": 0.80,
    "max_quarters": 12,
    "current_window": 0.01,
    "win_threshold": 0.60,
    "plr_threshold": 1.5,
    "etf_size_min_yi": 2.0,
    "etf_exchanges": ["sh", "sz"],
    "min_losses_for_plr": 0,
    "min_low_metrics": 2,
    "trade_cost": 0.001,
}
PARAMS_HASH = hashlib.sha256(
    json.dumps(PARAMS, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]

TRIGGERS = {"选指数", "选指", "选基金", "选基", "选ETF",
            "筛选指数", "筛选基金", "筛选ETF"}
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


def _gate_info(seq: list[float | None]) -> dict[str, Any]:
    return percentile.zone_gate_status(seq)


def _expanding_pcts(values: list[float]) -> list[float | None]:
    """功能二专用快速扩张分位：有序插入 + bisect，语义与功能一逐点 avg_rank 一致。

    功能二每只要算 3 条长序列，逐点重扫是主要 CPU；此函数只在本文件使用，
    不修改功能一共用的 stats/percentile.py（功能一零改动）。
    """
    from bisect import bisect_left, bisect_right, insort_left

    s = [float(v) for v in values]
    for k, v in enumerate(s):
        if v != v:
            raise ValueError(f"序列第 {k} 个值是 NaN")
    out: list[float | None] = []
    ordered: list[float] = []
    for i, x in enumerate(s):
        insort_left(ordered, x)
        n = i + 1
        if n < percentile.WINDOW:
            out.append(None)
            continue
        lo = bisect_left(ordered, x)
        hi = bisect_right(ordered, x)
        rank = (lo + 1 + hi) / 2.0
        out.append((rank - 1.0) / (n - 1.0))
    return out


def _pcts(daily: list) -> tuple[dict[str, list[float | None]], dict[str, list[bool]], dict[str, float | None]]:
    pcts: dict[str, list[float | None]] = {}
    masks: dict[str, list[bool]] = {}
    current: dict[str, float | None] = {}
    for label, fld in (("PE", "pe"), ("PB", "pb"), ("PS", "ps")):
        vals = [getattr(p, fld) for p in daily]
        if all(v is None for v in vals):
            pcts[label] = [None] * len(daily)
            masks[label] = [False] * len(daily)
            current[label] = None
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
            current[label] = None
            continue
        seq = _expanding_pcts([float(v) for v in filled])
        pcts[label] = seq
        masks[label] = percentile.zone_gate_mask(seq)
        current[label] = next((v for v in reversed(seq) if v is not None), None)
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
    """从基金页面解析规模（亿元）与日期；支持常见两种写法。"""
    pats = (
        # 东财页面实际是 <a ...>规模</a>：2.16亿元（date）
        r"规模</a>\s*[：:]\s*([\d.]+)\s*亿元[（(]?\s*(\d{4}-\d{2}-\d{2})?",
        r"规模[：:]\s*([\d.]+)\s*亿元[（(]?\s*(\d{4}-\d{2}-\d{2})?",
        r"净资产规模[：:]?\s*([\d.]+)\s*亿元[（(]?\s*(\d{4}-\d{2}-\d{2})?",
        r"基金规模[：:]?\s*([\d.]+)\s*亿元[（(]?\s*(\d{4}-\d{2}-\d{2})?",
    )
    for p in pats:
        m = re.search(p, text)
        if m:
            try:
                return float(m.group(1)), (m.group(2) if m.lastindex and m.lastindex >= 2 else None)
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


def _fetch_fund_info(code: str) -> dict[str, Any]:
    """ETF 规模/费率/跟踪误差多源抓取：东财基金页 → 天天基金 jbgk → 规模变动页。

    取不到就继续重试/换源；仍取不到由上层记“未判定”，不伪造“规模未核实”。
    """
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
    try:
        got = fund_enrich.fetch_fund(code)
        for k, v in got.items():
            if v is not None and k not in rec:
                rec[k] = v
    except Exception:  # noqa: BLE001
        pass

    sources = (
        f"https://fund.eastmoney.com/{code}.html",
        f"https://fundf10.eastmoney.com/jbgk_{code}.html",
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
    return rec


def _etf_judge(info: index_universe.IndexInfo, ds: data_source.DataSource) -> dict[str, Any]:
    """条件 2：返回 {status: pass/reject/size_unknown, reason, etf, etfs, note}。"""
    r = _retry(lambda: ds.fetch_tracking_funds(info.code, area=info.area))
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
    for x in etfs:
        code = str(x.get("stockCode") or "").strip()
        rec = {"code": code, "name": str(x.get("name") or x.get("shortName") or ""),
               "exchange": str(x.get("exchange") or "").lower(), "size": None, "date": None}
        if len(code) == 6 and code.isdigit():
            try:
                got = _retry(lambda c=code: _fetch_fund_info(c), attempts=3, base_delay=0.6)
                if got.get("size") is not None:
                    rec["size"] = float(got["size"])
                rec["date"] = got.get("date") or got.get("size_date")
                if rec.get("fee") is None:
                    rec["fee"] = got.get("fee")
                    rec["fee_source"] = "基金接口汇总（分项未解析）"
                if rec.get("fee_parts") is None:
                    rec["fee_parts"] = got.get("fee_parts")
                rec["fee_complete"] = bool(got.get("fee_complete"))
                rec["tracking_error"] = got.get("tracking_error") or rec.get("tracking_error")
            except Exception as e:  # noqa: BLE001
                rec["note"] = f"规模取数失败：{type(e).__name__}"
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

    etfs 每项含 size（亿或 None）/ date；返回 pass / size_unknown /
    etf_delisted / size_below_2yi 与选中的 ETF。
    """
    known = [x for x in etfs if x.get("size") is not None]
    unknown = [x for x in etfs if x.get("size") is None and not x.get("_stale")]
    if known:
        best = max(known, key=lambda x: x["size"])
        if best["size"] > PARAMS["etf_size_min_yi"]:
            return {"status": "pass", "reason": "", "etf": best, "etfs": etfs,
                    "note": "规模最大 ETF 已超过 2 亿元"}
    if unknown:
        # 规模是硬数据，缺失说明本次取数未完成；不允许用“规模未核实”当结果。
        return {"status": "unjudged", "reason": "size_fetch_failed",
                "etf": max(known, key=lambda x: x["size"]) if known else None,
                "etfs": etfs,
                "note": f"有 ETF 但 {len(unknown)} 只规模多源重试仍取不到"}
    if etfs and all(x.get("_stale") for x in etfs):
        return {"status": "reject", "reason": "etf_delisted", "etf": None,
                "etfs": etfs, "note": "全部 ETF 规模/净值超过 1 年未更新"}
    return {"status": "reject", "reason": "size_below_2yi",
            "etf": max(known, key=lambda x: x["size"]) if known else None,
            "etfs": etfs, "note": "规模最大 ETF ≤2 亿元"}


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
    low_metrics: list[str] = field(default_factory=list)
    c4_metrics: list[str] = field(default_factory=list)
    c5_metrics: list[str] = field(default_factory=list)
    c4: dict[str, Any] = field(default_factory=dict)
    c5: dict[str, Any] = field(default_factory=dict)
    gate: dict[str, Any] = field(default_factory=dict)
    etf: dict[str, Any] | None = None
    etfs: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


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


def _cached_end(info: index_universe.IndexInfo) -> dt.date | None:
    """取本机缓存的最后日期；近 7 天则作为 end，避免周末/节假日的空增量请求。"""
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
    except Exception:  # noqa: BLE001 - 缓存不可读就按今天取
        pass
    return None


def screen_one(info: index_universe.IndexInfo, ds: data_source.DataSource) -> Row:
    row = Row(area=info.area, code=info.code, name=info.name)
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

    pcts, masks, current = _pcts(daily)
    row.current_pcts = current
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

    # 条件4/5 的净期望需要实际 ETF 费率，所以先过 ETF（条件2/规模/费率），再算 EV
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
    fee_pct = etf.get("fee")
    if fee_pct is None or not etf.get("fee_complete"):
        raise FeeUnavailable(
            f"{info.area}/{info.code} {info.name} 的 ETF {etf.get('code', '')} "
            f"实际管理费/托管费取不到（已多源重试）；本次筛选不允许放行")
    try:
        annual_fee = float(fee_pct) / 100.0
    except (TypeError, ValueError):
        raise FeeUnavailable(
            f"{info.area}/{info.code} 的 ETF 费率不是数值：{fee_pct!r}")

    tests = criteria.summary_for_screen(
        daily, pcts, masks, current,
        max_quarters=PARAMS["max_quarters"],
        annual_fee=annual_fee,
        trade_cost=PARAMS["trade_cost"])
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
    row.status = "selected"
    return row


# ---------------------------------------------------------------- 缓存
def _cache_path(info: index_universe.IndexInfo) -> pathlib.Path:
    return CACHE_DIR / info.area / f"{info.code}.json"


def _read_cache(info: index_universe.IndexInfo) -> dict | None:
    p = _cache_path(info)
    if not p.is_file():
        return None
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        if obj.get("params_hash") != PARAMS_HASH:
            return None
        return obj.get("row")
    except Exception:  # noqa: BLE001
        return None


def _write_cache(info: index_universe.IndexInfo, row: Row) -> None:
    p = _cache_path(info)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"params_hash": PARAMS_HASH, "row": row.as_dict()},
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
        return "—" if a is None or b is None else f"{a:.2f} / {b:.2f}"

    def _signed_pair(key: str) -> str:
        a, b = q1.get(key), q2.get(key)
        return "—" if a is None or b is None else f"{a * 100:+.2f}% / {b * 100:+.2f}%"

    def _div_pair() -> str:
        vals = [q.get("avg_div") for q in (q1, q2)]
        return "—" if any(v is None for v in vals) else f"{vals[0] * 100:+.2f}% / {vals[1] * 100:+.2f}%"

    flags = list(d.get("flags") or [])
    if q1.get("loss_n", 0) < 5 or q2.get("loss_n", 0) < 5:
        if "pl_thin_display" not in flags:
            flags.append("pl_thin_display")
    return {"metric": metric, "pair": f"N={n1}~{n2}",
            "win": _pct_pair("win_rate"), "plr": _num_pair("plr"),
            "sample": f"{q1.get('n', 0)}/{q2.get('n', 0)} 笔",
            "ev": f"净均值 {_signed_pair('ev_mean_net')}；净中位 {_signed_pair('ev_med_net')}",
            "cost": _signed_pair("cost"), "div": _div_pair(),
            "clips": str(d.get("clips", "")), "years": str(d.get("years", "")),
            "flags": "、".join(flags)}


def _selected_rows(rows: list[Row]) -> list[dict[str, Any]]:
    out = []
    for r in sorted(rows, key=lambda x: (x.name or x.code)):
        etf = r.etf or {}
        c4 = _condition_view(r.c4, r.c4_metrics[0]) if r.c4_metrics else {}
        c5 = _condition_view(r.c5, r.c5_metrics[0]) if r.c5_metrics else {}
        out.append({
            "area": r.area, "code": r.code, "name": r.name,
            "PE": r.current_pcts.get("PE"), "PB": r.current_pcts.get("PB"),
            "PS": r.current_pcts.get("PS"),
            "low_metrics": "、".join(r.low_metrics),
            "c4_metrics": "、".join(r.c4_metrics),
            "c5_metrics": "、".join(r.c5_metrics),
            "c4_metric": c4.get("metric", ""), "c4_pair": c4.get("pair", ""),
            "c4_win": c4.get("win", ""), "c4_plr": c4.get("plr", ""),
            "c4_sample": c4.get("sample", ""), "c4_ev": c4.get("ev", ""),
            "c4_cost": c4.get("cost", ""), "c4_div": c4.get("div", ""),
            "c4_clips": c4.get("clips", ""),
            "c4_years": c4.get("years", ""), "c4_flags": c4.get("flags", ""),
            "c5_metric": c5.get("metric", ""), "c5_pair": c5.get("pair", ""),
            "c5_win": c5.get("win", ""), "c5_plr": c5.get("plr", ""),
            "c5_sample": c5.get("sample", ""), "c5_ev": c5.get("ev", ""),
            "c5_cost": c5.get("cost", ""), "c5_div": c5.get("div", ""),
            "c5_clips": c5.get("clips", ""),
            "c5_years": c5.get("years", ""), "c5_flags": c5.get("flags", ""),
            "etf_code": etf.get("code", ""), "etf_name": etf.get("name", ""),
            "etf_size": etf.get("size"), "etf_date": etf.get("date", ""),
        })
    return out


def write_outputs(rows: list[Row], out_dir: pathlib.Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    selected = [r for r in rows if r.status == "selected"]
    rejected = [r for r in rows if r.status == "rejected"]
    unjudged = [r for r in rows if r.status == "unjudged"]
    size_unknown = [r for r in rows if r.status == "size_unknown"]
    counts = {"total": len(rows), "selected": len(selected),
              "rejected": len(rejected), "unjudged": len(unjudged),
              "size_unknown": len(size_unknown),
              "judged": len(selected) + len(rejected)}
    (out_dir / "results.json").write_text(json.dumps(
        {"params": PARAMS, "params_hash": PARAMS_HASH, "counts": counts,
         "rows": [r.as_dict() for r in rows]}, ensure_ascii=False, indent=1),
        encoding="utf-8")

    def _csv(name: str, items: list[dict[str, Any]], cols: list[str]) -> None:
        with open(out_dir / name, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(items)

    _csv("selected.csv", _selected_rows(selected),
         ["area", "code", "name", "PE", "PB", "PS", "low_metrics",
          "c4_metrics", "c4_metric", "c4_pair", "c4_win", "c4_plr", "c4_sample",
          "c4_ev", "c4_cost", "c4_div", "c4_clips", "c4_years", "c4_flags",
          "c5_metrics", "c5_metric", "c5_pair", "c5_win", "c5_plr", "c5_sample",
          "c5_ev", "c5_cost", "c5_div", "c5_clips", "c5_years", "c5_flags",
          "etf_code", "etf_name", "etf_size", "etf_date"])
    _csv("rejected.csv", [{"area": r.area, "code": r.code, "name": r.name,
                           "fail_reason": r.fail_reason, "note": r.note} for r in rejected],
         ["area", "code", "name", "fail_reason", "note"])
    _csv("unjudged.csv", [{"area": r.area, "code": r.code, "name": r.name,
                           "reason": r.fail_reason} for r in unjudged],
         ["area", "code", "name", "reason"])
    _csv("size_unknown.csv", [{"area": r.area, "code": r.code, "name": r.name,
                               "etf": (r.etf or {}).get("code", ""),
                               "note": r.note} for r in size_unknown],
         ["area", "code", "name", "etf", "note"])

    _write_md(out_dir, rows, counts)
    _write_html(out_dir, rows, counts)
    return counts


def _write_md(out_dir, rows, counts):
    lines = ["# 功能二：筛选指数基金ETF", ""]
    lines += ["**四条同时满足才入选；没有 ETF 一律否决；取不到数据记未判定，不算否决。**", ""]
    lines += [f"- 本次 {counts['total']} 只：判定 {counts['judged']}（入选 {counts['selected']} / 否决 {counts['rejected']}）、"
              f"未判定 {counts['unjudged']}、规模未核实 {counts['size_unknown']}。",
              f"- 参数：{json.dumps(PARAMS, ensure_ascii=False)}", ""]
    sel = _selected_rows([r for r in rows if r.status == "selected"])
    lines += ["## 入选清单", ""]
    if sel:
        lines.append("| 指数 | 代码 | PE | PB | PS | 低区 | 条件3窄窗（指标/区间/胜率/盈亏比/样本） | 条件4全低区（指标/区间/胜率/盈亏比/样本） | ETF | 规模 |")
        lines.append("|---|---|---|---|---|---|---|---|---|---|")
        for x in sel:
            c4 = (f"{x['c4_metric']} {x['c4_pair']}：胜率 {x['c4_win']}，"
                  f"盈亏比 {x['c4_plr']}，样本 {x['c4_sample']}，分红 {x['c4_div']}（{x['c4_clips']} 段/{x['c4_years']} 年）")
            c5 = (f"{x['c5_metric']} {x['c5_pair']}：胜率 {x['c5_win']}，"
                  f"盈亏比 {x['c5_plr']}，样本 {x['c5_sample']}，分红 {x['c5_div']}（{x['c5_clips']} 段/{x['c5_years']} 年）")
            if x.get("c4_flags"):
                c4 += f" ⚠️{x['c4_flags']}"
            if x.get("c5_flags"):
                c5 += f" ⚠️{x['c5_flags']}"
            lines.append(f"| {x['name']} | {x['code']} | {_fmt_pct(x['PE'])} | {_fmt_pct(x['PB'])} | "
                         f"{_fmt_pct(x['PS'])} | {x['low_metrics']} | {c4} | {c5} | "
                         f"{x['etf_code']} {x['etf_name']} | {_fmt_size(x['etf_size'])} |")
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
    (out_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_html(out_dir, rows, counts):
    esc = html.escape

    def table(items, cols):
        if not items:
            return "<p>（无）</p>"
        h = "".join(f"<th>{esc(c)}</th>" for c in cols)
        body = ""
        for x in items:
            body += "<tr>" + "".join(f"<td>{esc(str(x.get(c, '')))}</td>" for c in cols) + "</tr>"
        return f"<table><thead><tr>{h}</tr></thead><tbody>{body}</tbody></table>"

    sel = []
    for x in _selected_rows([r for r in rows if r.status == "selected"]):
        x = dict(x)
        x["PE"] = _fmt_pct(x.get("PE"))
        x["PB"] = _fmt_pct(x.get("PB"))
        x["PS"] = _fmt_pct(x.get("PS"))
        x["etf_size"] = _fmt_size(x.get("etf_size"))
        sel.append(x)
    rej = [{"name": r.name, "code": r.code, "fail_reason": r.fail_reason, "note": r.note}
           for r in rows if r.status == "rejected"]
    unj = [{"name": r.name, "code": r.code, "reason": r.fail_reason}
           for r in rows if r.status == "unjudged"]
    unk = [{"name": r.name, "code": r.code, "etf": (r.etf or {}).get("code", ""), "note": r.note}
           for r in rows if r.status == "size_unknown"]
    h = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>功能二：筛选指数基金ETF</title>
<style>body{{background:#0f1419;color:#dbe4ee;font:14px/1.6 -apple-system,"Microsoft YaHei",sans-serif;margin:0;padding:28px}}
h1{{font-size:24px}}h2{{font-size:18px;margin-top:28px;color:#8fd3ff}}
table{{border-collapse:collapse;width:100%;margin:8px 0 20px;font-size:13px}}
th,td{{border:1px solid #2a333e;padding:7px 8px;text-align:left;vertical-align:top}}
th{{background:#1e252e;color:#9fb3c8}}.sub{{color:#9aa8b8}}
</style></head><body>
<h1>功能二：筛选指数基金ETF</h1>
<p class="sub">四条同时满足才入选；没有 ETF 一律否决；取不到数据记“未判定”，不算否决。</p>
<p>本次 {counts['total']} 只：判定 {counts['judged']}（入选 {counts['selected']} / 否决 {counts['rejected']}）、
未判定 {counts['unjudged']}、规模未核实 {counts['size_unknown']}。</p>
<h2>入选清单</h2>{table(sel, ["name", "code", "PE", "PB", "PS", "low_metrics", "c4_metric", "c4_pair", "c4_win", "c4_plr", "c4_sample", "c4_ev", "c4_cost", "c4_div", "c4_flags", "c5_metric", "c5_pair", "c5_win", "c5_plr", "c5_sample", "c5_ev", "c5_cost", "c5_div", "c5_flags", "etf_code", "etf_name", "etf_size"])}
<h2>否决清单</h2>{table(rej, ["name", "code", "fail_reason", "note"])}
<h2>未判定清单</h2>{table(unj, ["name", "code", "reason"])}
<h2>规模未核实清单</h2>{table(unk, ["name", "code", "etf", "note"])}
</body></html>"""
    (out_dir / "report.html").write_text(h, encoding="utf-8")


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
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    config.ensure_utf8_stdio()
    args = _parse_args(list(sys.argv[1:] if argv is None else argv))
    try:
        u = index_universe.get_universe()
    except Exception as e:  # noqa: BLE001
        print(f"❌ 指数清单加载失败：{e}", file=sys.stderr)
        return 1
    items = u.items
    if args.codes:
        codes = [x.strip() for x in args.codes.split(",") if x.strip()]
        items = [it for it in items if it.code in codes or f"{it.area}:{it.code}" in codes]
        if not items:
            print("❌ --codes 没有匹配到任何指数", file=sys.stderr)
            return 2
    if args.limit:
        items = items[:args.limit]
    ds = data_source.DataSource(use_cache=True, allow_degraded=True)
    out_dir = pathlib.Path(args.out or f"reports_screen/{dt.date.today():%Y%m%d}")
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
    counts = write_outputs(rows, out_dir)
    print(f"\n完成：{counts['total']} 只，判定 {counts['judged']}，未判定 {counts['unjudged']}，"
          f"规模未核实 {counts['size_unknown']}；用时 {time.time() - t0:.0f}s")
    print(f"报告：{out_dir / 'report.html'}（另见 report.md / selected.csv / rejected.csv）")
    if counts["total"] and counts["unjudged"] / counts["total"] > 0.05:
        return 4
    return 3 if counts["unjudged"] else 0


if __name__ == "__main__":
    sys.exit(main())
