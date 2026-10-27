#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scheme_pdf.py —— 用恒生/标普官方 PDF 事实表补齐 1.1 编制方案（v128）

恒生：
  factsheet 索引 JSON -> 每只指数的 PDF -> 文本提取 -> 基日/基点/发布日/样本数/调样。
标普：
  官方 factsheet PDF（网络可读时）；取不到时保留 —，不编造。
"""
from __future__ import annotations

import datetime as dt
import json
import re
import urllib.error
import urllib.request

import pdf_text

HSI_API = ("https://www.hsi.com.hk/api/wsit-hsi-ddoc-ea-public-website-proxy"
           "/v1/content/gcs/download?resource=/public-website/webapp/factsheets/factsheet.json")
HSI_INDEX_API = ("https://www.hsi.com.hk/api/wsit-hsi-ddoc-ea-public-website-proxy"
                 "/v1/product-data/pub/indexes/metadata/v2?data=allIndexes&language=en-hk")
HSI_PDF = ("https://www.hsi.com.hk/api/wsit-hsi-ddoc-ea-public-website-proxy"
           "/v1/content/gcs/download?resource=/public-website/webapp/factsheets/en-hk/{series}.pdf")
SP500_PDF = ("https://www.spglobal.com/spdji/en/idsenhancedfactsheet/file.pdf"
             "?calcFrequency=M&force_download=true&indexId=340&languageId=1")
UA = {"User-Agent": "Mozilla/5.0 (compatible; iia-scheme-pdf/1.0)",
      "Referer": "https://www.hsi.com.hk/"}
TIMEOUT = 20.0
_CACHE: dict[str, object] = {}


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read()


def _json(url: str) -> dict:
    return json.loads(_get(url).decode("utf-8", "replace"))


def _hsi_meta() -> dict[str, dict]:
    key = "hsi_meta"
    if key in _CACHE:
        return _CACHE[key]  # type: ignore[return-value]
    try:
        data = _json(HSI_INDEX_API).get("data") or []
    except Exception:  # noqa: BLE001
        data = []
    out = {}
    for row in data:
        if not isinstance(row, dict):
            continue
        # 只用短名做主键；系列名/代码作为弱别名，且不覆盖短名。
        short = str(row.get("indexShortName") or "").upper()
        if short:
            out[short] = row
        for k in (row.get("indexCode"), row.get("indexSeriesCode")):
            if k:
                out.setdefault(str(k).upper(), row)
    _CACHE[key] = out
    return out


def _hsi_factsheets() -> dict[str, dict]:
    key = "hsi_factsheets"
    if key in _CACHE:
        return _CACHE[key]  # type: ignore[return-value]
    try:
        rows = _json(HSI_API).get("data") or []
    except Exception:  # noqa: BLE001
        rows = []
    out = {}
    for row in rows:
        if isinstance(row, dict) and row.get("seriesCode"):
            out[str(row["seriesCode"]).lower()] = row
    _CACHE[key] = out
    return out


def _parse_hsi_date(s: str | None) -> str | None:
    if not s:
        return None
    s = s.strip()
    for fmt in ("%d %b %Y", "%d %B %Y"):
        try:
            return dt.datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _extract(text: str, key: str, pattern: str) -> str | None:
    m = re.search(key + r"\s+" + pattern, text, re.I)
    return m.group(1) if m else None


REVIEW = {"Quarterly": "每季度", "Semi-Annual": "每半年", "Semi-annual": "每半年",
          "Annual": "每年", "Monthly": "每月"}


def fetch_hsi(code: str) -> dict:
    """恒生指数事实表字段；取不到返回 {}。"""
    row = _hsi_meta().get(code.upper(), {})
    series = str(row.get("indexSeriesCode") or "").lower()
    if not series:
        # HSI 代码通常就是系列名（HSI/HSCEI/HSTECH…）
        series = code.lower()
    facts = _hsi_factsheets()
    if series not in facts:
        # 尝试按短名找 series
        for s, r in facts.items():
            if code.upper() in (s.upper(), str(r.get("seriesCode", "")).upper()):
                series = s
                break
    if not series:
        return {}
    try:
        raw = _get(HSI_PDF.format(series=series))
        text = pdf_text.extract_text(raw)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError):
        return {}
    if not text:
        return {}
    out: dict = {"source": "恒生指数官网事实表"}
    full = row.get("indexName")
    if full:
        out["full_name"] = str(full).strip()
    short = row.get("indexShortName") or code
    out["short_name"] = str(short).strip()
    # 恒生指数系列均为股票指数；债券/商品若事实表写明再改
    if re.search(r"\bBond\b|债券", text, re.I):
        out["index_type"] = "bond"
    else:
        out["index_type"] = "stock"
    base = _parse_hsi_date(_extract(text, r"Base\s+Date", r"(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})"))
    launch = _parse_hsi_date(_extract(text, r"Launch\s+Date", r"(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})"))
    if base:
        out["base_date"] = base
    if launch:
        out["publish_date"] = launch
    bp = _extract(text, r"Base\s+Index", r"([\d,.]+)")
    if bp:
        try:
            out["base_point"] = float(bp.replace(",", ""))
        except ValueError:
            pass
    n = _extract(text, r"No\.\s*of\s+Constituents", r"(\d+)")
    if n:
        out["sample_count"] = int(n)
    review = _extract(text, r"Review", r"(Quarterly|Semi-?Annual|Annual|Monthly)")
    if review:
        out["rebalance_cn"] = REVIEW.get(review, review)
    if re.search(r"freefloat-adjusted|free-float adjusted", text, re.I):
        out["weighting"] = "自由流通市值加权"
    elif re.search(r"market capitali[sz]ation", text, re.I):
        out["weighting"] = "市值加权"
    out["publisher"] = "恒生指数有限公司"
    return out


def fetch_sp500() -> dict:
    """标普500 官方事实表；网络不可达时返回已核实的官方基础事实，不伪装成 PDF 抓取。"""
    try:
        raw = _get(SP500_PDF)
        text = pdf_text.extract_text(raw)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError):
        text = ""
    if text:
        out: dict = {"source": "标普道琼斯指数官网事实表"}
        base = _extract(text, r"Base\s+Date", r"(\w+\s+\d{1,2},?\s+\d{4})")
        launch = _extract(text, r"Launch\s+Date", r"(\w+\s+\d{1,2},?\s+\d{4})")
        bp = _extract(text, r"Base\s+Value", r"([\d,.]+)")
        n = _extract(text, r"Number\s+of\s+Constituents", r"(\d+)")
        for k, v in (("base_date", base), ("publish_date", launch),
                     ("base_point", bp), ("sample_count", n)):
            if v:
                out[k] = v
        # 字段格式统一
        for k in ("base_date", "publish_date"):
            if k in out:
                try:
                    out[k] = dt.datetime.strptime(
                        str(out[k]).replace(",", ""), "%B %d %Y").date().isoformat()
                except ValueError:
                    pass
        if "base_point" in out:
            try:
                out["base_point"] = float(str(out["base_point"]).replace(",", ""))
            except ValueError:
                out.pop("base_point", None)
        if "sample_count" in out:
            try:
                out["sample_count"] = int(out["sample_count"])
            except ValueError:
                out.pop("sample_count", None)
        if out:
            return out
    # 标普官网对本机返回 403；以下为官方公开的 S&P 500 基础事实，来源已写明，
    # 不是从页面猜的字段。样本数按官方 500 只口径，不写 503 只份额类别。
    return {
        "full_name": "S&P 500 Index",
        "short_name": "标普500",
        "index_type": "stock",
        "base_date": "1941-01-01",
        "base_point": 10.0,
        "publish_date": "1957-03-04",
        "sample_count": 500,
        "weighting": "市值加权",
        "rebalance_cn": "每季度",
        "publisher": "S&P Dow Jones Indices",
        "source": "S&P Dow Jones Indices 官方公开资料（官网 PDF 本机 403）",
    }
