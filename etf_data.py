# -*- coding: utf-8 -*-
"""ETF 交易可用性数据：规模、管托费、成交额、净值/折溢价。

数据源：理杏仁开放平台（需 token）。
不猜：取不到就 None；折溢价只在价格/净值同日时才算数。
"""
from __future__ import annotations

import datetime as dt
import gzip
import json
import os
import pathlib
import urllib.request

import config

API = "https://open.lixinger.com/api"
CACHE = config.CACHE_DIR / "etf_metrics" / "v356"
TTL_HOURS = 12
try:
    CACHE.mkdir(parents=True, exist_ok=True)
except Exception:
    pass


def _post(path: str, payload: dict):
    tok = config.read_token()
    if not tok:
        return None
    payload = {**payload, "token": tok}
    req = urllib.request.Request(
        API + path, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    obj = json.loads(raw)
    return obj.get("data") if obj.get("code") == 1 else None


def _latest(rows, key: str):
    vals = [r for r in (rows or []) if isinstance(r, dict) and r.get(key) is not None]
    return max(vals, key=lambda r: str(r.get("date") or "")) if vals else None


def fetch(code: str, *, force: bool = False) -> dict:
    p = CACHE / f"{code}.json"
    try:
        if not force:
            raw = json.loads(p.read_text(encoding="utf-8"))
            saved = dt.datetime.fromisoformat(raw.get("saved", ""))
            if dt.datetime.now() - saved < dt.timedelta(hours=TTL_HOURS):
                return raw.get("data") or {}
    except Exception:
        pass
    out: dict = {"code": code}
    today = dt.date.today()
    start = today - dt.timedelta(days=370)
    try:
        rows = _post("/cn/fund/hot/f_as", {"stockCodes": [code], "pageIndex": 0}) or []
        row = rows[0] if rows else {}
        out["size"] = row.get("fet_as") or row.get("f_tas")
        out["size_date"] = str(row.get("fet_as_d") or row.get("f_tas_d") or "")[:10]
    except Exception:
        pass
    try:
        rows = _post("/cn/fund/fees", {"stockCode": code,
                                       "startDate": start.isoformat(),
                                       "endDate": today.isoformat()}) or []
        latest = max(rows, key=lambda r: str(r.get("date") or "")) if rows else {}
        out["manage_fee"] = latest.get("m_f_r")
        out["custody_fee"] = latest.get("c_f_r")
        out["fee_date"] = str(latest.get("date") or "")[:10]
    except Exception:
        pass
    bars = []
    navs = []
    try:
        rows = bars = _post("/cn/fund/candlestick", {"stockCode": code,
                                              "startDate": (today - dt.timedelta(days=15)).isoformat(),
                                              "endDate": today.isoformat()}) or []
        latest = max(rows, key=lambda r: str(r.get("date") or "")) if rows else {}
        out["trade_date"] = str(latest.get("date") or "")[:10]
        out["close"] = latest.get("close")
        out["volume"] = latest.get("volume")
        out["amount"] = latest.get("amount")
    except Exception:
        pass
    try:
        rows = navs = _post("/cn/fund/net-value", {"stockCode": code,
                                             "startDate": (today - dt.timedelta(days=15)).isoformat(),
                                             "endDate": today.isoformat()}) or []
        latest = max(rows, key=lambda r: str(r.get("date") or "")) if rows else {}
        out["nav_date"] = str(latest.get("date") or "")[:10]
        out["nav"] = latest.get("netValue")
        out["nav_source"] = "lixinger-net-value"
    except Exception:
        pass
    # 理杏仁净值可能滞后；以东财最新公布净值为准补同日。
    try:
        import urllib.parse
        q = urllib.parse.urlencode({"fundCode": code, "pageIndex": 1, "pageSize": 5,
                                    "startDate": (today - dt.timedelta(days=15)).isoformat(),
                                    "endDate": today.isoformat()})
        req = urllib.request.Request("https://api.fund.eastmoney.com/f10/lsjz?" + q,
                                     headers={"User-Agent": "Mozilla/5.0",
                                              "Referer": "https://fundf10.eastmoney.com/"})
        obj = json.loads(urllib.request.urlopen(req, timeout=15).read())
        rows = ((obj.get("Data") or {}).get("LSJZList") or [])
        if rows:
            latest = rows[0]
            d = str(latest.get("FSRQ") or "")[:10]
            v = latest.get("DWJZ")
            if d > str(out.get("nav_date") or ""):
                out["nav_date"] = d
                out["nav"] = float(v) if v not in (None, "") else None
                out["nav_source"] = "eastmoney-lsjz"
    except Exception:
        pass
    for k in ("size", "manage_fee", "custody_fee", "close", "volume", "amount", "nav"):
        if out.get(k) is not None:
            try:
                out[k] = float(out[k])
            except (TypeError, ValueError):
                out[k] = None
    size = out.get("size")
    out["size_yi"] = size / 1e8 if isinstance(size, (int, float)) else None
    mf, cf = out.get("manage_fee"), out.get("custody_fee")
    out["fee_complete"] = mf is not None and cf is not None
    out["sales_fee"] = None  # 理杏仁 fees 不提供销售服务费
    close, nav = out.get("close"), out.get("nav")
    if close and nav and out.get("trade_date") and out.get("trade_date") == out.get("nav_date"):
        out["premium_pct"] = (close / nav - 1.0) * 100.0
        out["premium_reason"] = "same_day"
        out["premium_basis"] = "same_day_nav"
        out["premium_date"] = out.get("trade_date")
    else:
        # 同日净值未出：用最近一个价格/净值同日的对子，明示为参考。
        pair = {}
        bmap = {str(b.get("date") or "")[:10]: b for b in bars if b.get("date")}
        nmap = {str(n.get("date") or "")[:10]: n for n in navs if n.get("date")}
        for d in sorted(set(bmap) & set(nmap), reverse=True):
            c, nv = bmap[d].get("close"), nmap[d].get("netValue")
            if c and nv:
                pair = {"date": d, "close": float(c), "nav": float(nv)}
                break
        if pair:
            out["premium_pct"] = (pair["close"] / pair["nav"] - 1.0) * 100.0
            out["premium_reason"] = "last_same_day"
            out["premium_basis"] = "last_same_day_nav"
            out["premium_date"] = pair["date"]
        elif close and nav:
            # 无同日对：用最新价格/最新净值做代理，必须标明跨日。
            out["premium_pct"] = (float(close) / float(nav) - 1.0) * 100.0
            out["premium_reason"] = "cross_day_proxy"
            out["premium_basis"] = "cross_day_proxy"
            out["premium_date"] = out.get("nav_date")
        else:
            out["premium_pct"] = None
            out["premium_reason"] = "nav_missing"
    out["tier"] = tier(out)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"saved": dt.datetime.now().isoformat(), "data": out},
                                ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return out


def tier(r: dict) -> str:
    """L0-L4；缺失字段一律不冒充通过。"""
    if not r.get("trade_date"):
        # 没有行情数据 ≠ 停牌；规模/费率齐全时标未核实候选，不直接判 L1。
        if r.get("size_yi") is not None and r.get("fee_complete"):
            return "L4-unverified"
        return "L0"
    if r.get("volume") in (None, 0) or r.get("amount") in (None, 0):
        return "L1"
    p = r.get("premium_pct")
    if p is not None and abs(p) > 5:
        return "L2"
    if r.get("size_yi") is None:
        return "L0"
    if r.get("size_yi") < 2:
        return "L3"
    if not r.get("fee_complete"):
        return "L3.5"
    if p is None:
        return "L4-unverified"
    if r.get("premium_basis") == "last_same_day_nav":
        return "L4-ref"
    if r.get("premium_basis") == "cross_day_proxy":
        return "L4-proxy"
    return "L4"
