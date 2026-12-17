#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fund_enrich.py —— 用权威公开源补齐跟踪基金字段（v93）

## 背景

理杏仁 `/index/tracking-fund` 的响应只有 areaCode/exchange/market/name/shortName/stockCode
（E38 实测），方案要求的「规模 / 综合费率 / 跟踪误差 / 数据日期」不在开放接口里。
v93 报告改版要求「必须用理杏仁 API 或权威数据补齐空白」，本模块用**天天基金（东方财富）**
公开页面补齐，取不到就留 `—`（不猜、不编）。

数据源：`https://fundf10.eastmoney.com/`
  · `jbgk_{code}.html`：净资产规模、管理费率、托管费率、销售服务费率
  · `tsdata_{code}.html`：年化跟踪误差（本基金 vs 同类平均）

口径：
  · 规模 = 最新一期「净资产规模」（亿元），并记截止日；
  · 综合费率 = 管理费率 + 托管费率 + 销售服务费率（%/年，页面各自标注）；
  · 跟踪误差 = 页面「年化跟踪误差」列（%/年，截止日随页面）；
  · 数据日期 = 各字段截止日的较晚者。
失败/超时/解析不到 → 对应字段 None，报告显示 `—`，不写解释性长文（v93 要求）。
"""
from __future__ import annotations

import datetime as dt
import html
import json
import pathlib
import re
import urllib.error
import urllib.request

UA = {"User-Agent": "Mozilla/5.0 (compatible; iia-fund-enrich/1.0)",
      "Referer": "https://fund.eastmoney.com/"}
_TIMEOUT = 8.0
BASE = pathlib.Path(__file__).resolve().parent
CACHE_DIR = BASE / "cache" / "fund_enrich"


def _get(url: str) -> str:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as r:
        return r.read().decode("utf-8", "replace")


def _text(s: str) -> list[str]:
    s = re.sub(r"<script.*?</script>", "", s, flags=re.S)
    s = re.sub(r"<style.*?</style>", "", s, flags=re.S)
    s = html.unescape(re.sub(r"<[^>]+>", "\n", s))
    return [x.strip() for x in s.splitlines() if x.strip()]


def _pct_after(lines: list[str], label: str) -> float | None:
    """只认 `label` 的**紧邻下一行**里的百分数。

    页面是「标签 / 值 / 标签 / 值」的表格；若下一行不是百分数（如 `---`），
    该费率就是 0/未披露，绝不能继续往后抓——否则会把下一项的
    「最高认购费率 1.00%」当成销售服务费。
    """
    for i, ln in enumerate(lines):
        if ln == label and i + 1 < len(lines):
            m = re.search(r"(\d+(?:\.\d+)?)\s*%", lines[i + 1])
            return float(m.group(1)) if m else None
    return None


def _parse_size_line(line: str) -> float | None:
    """从 `1,068.79亿元（截止至：...）` 解析规模，支持千分位。"""
    m = re.search(r"([\d,]+(?:\.\d+)?)\s*亿元", line)
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def _date_after(lines: list[str], label: str) -> str | None:
    for i, ln in enumerate(lines):
        if label in ln:
            for nxt in lines[i:i + 4]:
                m = re.search(r"(20\d{2}-\d{2}-\d{2})", nxt)
                if m:
                    return m.group(1)
    return None


def _read_cache(code: str) -> dict:
    try:
        obj = json.loads((CACHE_DIR / f"{code}.json").read_text(encoding="utf-8"))
        saved = dt.datetime.fromisoformat(obj.get("saved", ""))
        data = obj.get("data")
        if isinstance(data, dict) and (dt.datetime.now() - saved).days <= 30:
            return data
    except Exception:  # noqa: BLE001
        pass
    return {}


def _write_cache(code: str, data: dict) -> None:
    if not data.get("fee_complete") and data.get("size") is None:
        return
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        (CACHE_DIR / f"{code}.json").write_text(
            json.dumps({"saved": dt.datetime.now().isoformat(), "data": data},
                       ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def fetch_fund(code: str, *, allow_network: bool = True) -> dict:
    """抓一只基金；返回 {size,size_date,fee,tracking_error,te_date,date,source}。

    成功结果缓存 30 天；`--offline` 或网络失败时读缓存，避免报告出现
    「离线模式：不取跟踪基金」这种数据不足。
    """
    cached = _read_cache(code)
    if not allow_network:
        return cached
    out: dict = {"source": "天天基金"}
    try:
        lines = _text(_get(f"https://fundf10.eastmoney.com/jbgk_{code}.html"))
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError):
        lines = []

    # 净资产规模：标签行 "净资产规模" 的下一行 "0.27亿元（截止至：2026年06月30日）"
    for i, ln in enumerate(lines):
        if ln == "净资产规模" and i + 1 < len(lines):
            size = _parse_size_line(lines[i + 1])
            if size is not None:
                out["size"] = size
                d = re.search(r"截止至[：:]\s*(\d{4})年(\d{1,2})月(\d{1,2})日", lines[i + 1])
                if d:
                    out["size_date"] = f"{d.group(1)}-{int(d.group(2)):02d}-{int(d.group(3)):02d}"
            break
    fees = []
    for label in ("管理费率", "托管费率", "销售服务费率"):
        v = _pct_after(lines, label)
        if v is not None:
            fees.append(v)
    if fees:
        out["fee"] = round(sum(fees), 4)

    try:
        tl = _text(_get(f"https://fundf10.eastmoney.com/tsdata_{code}.html"))
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError):
        tl = []
    # 指数基金指标表：跟踪指数 | 年化跟踪误差 | 同类平均跟踪误差
    # 表头顺序不固定（有的基金先「跟踪指数」列），从标签后 12 行里找第一个百分数；
    # ETF 常为 `--`（页面未算），此时留空而不是硬填「同类平均」。
    for i, ln in enumerate(tl):
        if ln == "年化跟踪误差":
            for nxt in tl[i + 1:i + 12]:
                m = re.search(r"(\d+(?:\.\d+)?)\s*%", nxt)
                if m:
                    out["tracking_error"] = float(m.group(1))
                    out["te_date"] = _date_after(tl[i:i + 16], "截止至")
                    break
            break
    dates = [d for d in (out.get("size_date"), out.get("te_date")) if d]
    if dates:
        out["date"] = max(dates)
    if out.get("size") is not None or out.get("fee") is not None:
        _write_cache(code, out)
        return out
    return cached or out


def enrich(funds: list[dict], *, allow_network: bool = True) -> list[dict]:
    """原地补字段并返回；单只失败不影响其他只。"""
    for f in funds:
        code = str(f.get("code") or "").strip()
        if not re.fullmatch(r"\d{6}", code):
            continue
        try:
            got = fetch_fund(code, allow_network=allow_network)
        except Exception:  # noqa: BLE001 - 外部站点异常一律降级为 `—`
            continue
        for k in ("size", "fee", "tracking_error", "date"):
            if got.get(k) is not None:
                f[k] = got[k]
        f["source"] = got.get("source", "天天基金")
        # 类型：理杏仁只给代码/名称，按名称推断（不猜规模等数字字段）
        if not f.get("type"):
            name = str(f.get("name") or "")
            if "联接" in name:
                f["type"] = "ETF联接"
            elif "交易型开放式" in name or "ETF" in name:
                f["type"] = "ETF"
            elif "指数C" in name:
                f["type"] = "场外指数C"
            elif "指数" in name:
                f["type"] = "场外指数基金"
    funds.sort(key=lambda x: (-(x.get("size") or 0), str(x.get("code") or "")))
    return funds
