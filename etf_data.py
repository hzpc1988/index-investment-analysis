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
# R-05：旧缓存可能是按 today 取数、未按 as_of 截断的结果，升级缓存目录强制重取。
CACHE = config.CACHE_DIR / "etf_metrics" / "v394"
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


def _asof_iso(as_of) -> str | None:
    """规范化 as_of 为 YYYY-MM-DD；非法值视为未指定（按今天，已受 <= today 约束）。"""
    if not as_of:
        return None
    try:
        return dt.date.fromisoformat(str(as_of)[:10]).isoformat()
    except ValueError:
        return None


def _rows_asof(rows, cutoff: str) -> list[dict]:
    """R-05：只保留日期 <= cutoff 的行；无日期/非法日期在给定 cutoff 时丢弃。"""
    out: list[dict] = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        d = str(r.get("date") or "")[:10]
        if d and d <= cutoff:
            out.append(r)
    return out


def _path(code: str, mode: str, as_of: str | None = None) -> pathlib.Path:
    return CACHE / f"{code}_{mode}_{as_of or 'auto'}.json"


def _tencent_live(code: str) -> dict:
    """腾讯快照：price/iopv/shares/asof。免费、批量、仅快照。"""
    prefix = "sh" if code[:1] in ("5", "6") else "sz"
    try:
        u = f"https://qt.gtimg.cn/q={prefix}{code}"
        raw = urllib.request.urlopen(urllib.request.Request(
            u, headers={"User-Agent": "Mozilla/5.0"}), timeout=10).read()
        txt = raw.decode("gbk", "replace")
        a = txt.split("~")
        if len(a) < 79:
            return {}
        out = {"live_price": float(a[3]) if a[3] else None,
               "live_iopv": float(a[78]) if a[78] else None,
               "live_asof": str(a[30] or ""),
               "shares": float(a[72]) if a[72] else None,
               "quote_source": "tencent-snapshot"}
        if out["live_price"] and out["live_iopv"]:
            out["live_premium_pct"] = (out["live_price"] / out["live_iopv"] - 1) * 100
        if out["shares"] and out["live_price"]:
            out["live_size_yi"] = out["shares"] * out["live_price"] / 1e8
        return out
    except Exception:
        return {}


def _tencent_daily(code: str, as_of: str | None = None) -> dict:
    prefix = "sh" if code[:1] in ("5", "6") else "sz"
    today = dt.date.today()
    end = today
    if as_of:
        try:
            end = min(today, dt.date.fromisoformat(str(as_of)[:10]))
        except ValueError:
            end = today
    u = (f"https://web.ifzq.gtimg.cn/appstock/app/kline/kline?"
         f"param={prefix}{code},day,{(end - dt.timedelta(days=20)).isoformat()},"
         f"{end.isoformat()},30")
    for _ in range(2):
        try:
            obj = json.loads(urllib.request.urlopen(u, timeout=15).read())
            days = ((obj.get("data") or {}).get(prefix + code) or {}).get("day") or []
            if days:
                usable = [r for r in days if not as_of or str(r[0])[:10] <= end.isoformat()]
                if not usable:
                    return {}
                r = usable[-1]
                return {"trade_date": str(r[0])[:10],
                        "close": float(r[2]) if r[2] else None,
                        "volume": float(r[5]) if r[5] else None,
                        "trade_source": "tencent-day"}
        except Exception:
            pass
    return {}


def fetch(code: str, *, force: bool = False, mode: str = "auto",
          as_of: str | None = None) -> dict:
    as_of_iso = _asof_iso(as_of)
    p = _path(code, mode, as_of_iso)
    try:
        if not force:
            raw = json.loads(p.read_text(encoding="utf-8"))
            saved = dt.datetime.fromisoformat(raw.get("saved", ""))
            ttl = dt.timedelta(seconds=60) if mode == "intraday" else dt.timedelta(hours=TTL_HOURS)
            if dt.datetime.now() - saved < ttl:
                return raw.get("data") or {}
    except Exception:
        pass
    out: dict = {"code": code, "mode": mode, "as_of": as_of_iso}
    today = dt.date.today()
    try:
        end_date = min(today, dt.date.fromisoformat(as_of_iso)) if as_of_iso else today
    except ValueError:
        end_date = today
    end_iso = end_date.isoformat()
    start = end_date - dt.timedelta(days=370)
    # R-05：实时快照只在显式盘中模式拉取，且必须与目标截止日同日才允许用于覆盖。
    live: dict = {}
    if mode == "intraday":
        _live = _tencent_live(code) or {}
        _live_day = str(_live.get("live_asof") or "").replace("-", "")[:8]
        if _live_day and _live_day == end_date.strftime("%Y%m%d"):
            live = _live
    # 所有来源统一按 as_of 截断：请求窗口以 as_of 结尾，返回行再按日期硬截断。
    try:
        rows = _post("/cn/fund/hot/f_as", {"stockCodes": [code], "pageIndex": 0}) or []
        if isinstance(rows, dict):
            rows = [rows]
        def _fas_date(r):
            return str(r.get("fet_as_d") or r.get("f_tas_d") or "")[:10]
        rows = [r for r in rows if isinstance(r, dict)
                and _fas_date(r) and _fas_date(r) <= end_iso]
        row = max(rows, key=_fas_date) if rows else {}
        out["size"] = row.get("fet_as") or row.get("f_tas")
        out["size_date"] = _fas_date(row)
    except Exception:
        pass
    try:
        rows = _post("/cn/fund/fees", {"stockCode": code,
                                       "startDate": start.isoformat(),
                                       "endDate": end_iso}) or []
        rows = _rows_asof(rows, end_iso)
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
                                              "startDate": (end_date - dt.timedelta(days=15)).isoformat(),
                                              "endDate": end_iso}) or []
        rows = _rows_asof(rows, end_iso)
        bars = rows
        latest = max(rows, key=lambda r: str(r.get("date") or "")) if rows else {}
        out["trade_date"] = str(latest.get("date") or "")[:10]
        out["close"] = latest.get("close")
        out["volume"] = latest.get("volume")
        out["amount"] = latest.get("amount")
    except Exception:
        pass
    if not out.get("close") or not out.get("volume"):
        out.update(_tencent_daily(code, end_iso))
    try:
        rows = navs = _post("/cn/fund/net-value", {"stockCode": code,
                                             "startDate": (end_date - dt.timedelta(days=15)).isoformat(),
                                             "endDate": end_iso}) or []
        rows = _rows_asof(rows, end_iso)
        navs = rows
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
                                    "startDate": (end_date - dt.timedelta(days=15)).isoformat(),
                                    "endDate": end_iso})
        req = urllib.request.Request("https://api.fund.eastmoney.com/f10/lsjz?" + q,
                                     headers={"User-Agent": "Mozilla/5.0",
                                              "Referer": "https://fundf10.eastmoney.com/"})
        obj = json.loads(urllib.request.urlopen(req, timeout=15).read())
        rows = [r for r in ((obj.get("Data") or {}).get("LSJZList") or [])
                if isinstance(r, dict)
                and str(r.get("FSRQ") or "")[:10]
                and str(r.get("FSRQ") or "")[:10] <= end_iso]
        if rows:
            latest = max(rows, key=lambda r: str(r.get("FSRQ") or ""))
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
    # R-05：默认 postclose/auto 永远以官方同日净值为准，不得被实时 IOPV 覆盖；
    # 只有显式 intraday 且快照日==目标截止日时才采用实时值（上面已过滤 live）。
    if mode == "intraday" and live:
        out.update({k: live.get(k) for k in
                    ("live_price", "live_iopv", "live_asof", "live_premium_pct",
                     "live_size_yi", "shares") if live.get(k) is not None})
        if live.get("live_premium_pct") is not None:
            out["premium_pct"] = float(live["live_premium_pct"])
            out["premium_basis"] = "iopv_live"
            out["premium_reason"] = "intraday_iopv"
            out["premium_date"] = end_iso
        if live.get("live_size_yi") is not None:
            out["size_yi"] = float(live["live_size_yi"])
            out["size"] = out["size_yi"] * 1e8
            out["size_source"] = "tencent-shares*price"
            out["size_asof"] = live.get("live_asof")
            out["size_date"] = end_iso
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
    if r.get("volume") in (None, 0):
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
    basis = r.get("premium_basis")
    if basis == "same_day_nav":
        return "L4"
    if basis == "last_same_day_nav":
        return "L4-ref"
    if basis == "cross_day_proxy":
        return "L4-proxy"
    # 未知/缺 basis（包括 iopv_live、旧缓存缺字段）：不得默认当成 L4。
    return "L4-unverified"
