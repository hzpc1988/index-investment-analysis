#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scheme_enrich.py —— 用中证指数官网补齐编制方案空白（v93）

理杏仁 `/index/meta` 只给 launchDate/name/stockCode/rebalancingFrequency/series 等，
方案要求的「基准日 / 基点 / 指数全称 / 构建说明」不在其中（E28）。
v93 报告改版要求「必须用理杏仁 API 或指数发布官网补充空白」，
本模块读中证指数官网公开接口（仅 cn 且 6 位代码）：

    https://www.csindex.com.cn/csindex-home/indexInfo/index-basic-info/{code}

返回字段（取到才写）：
    full_name / short_name / base_date / base_point / publish_date /
    rebalance_cn / publisher / description / index_type

失败/非中证指数 → 返回 {}，报告留 `—`，不猜、不硬编码。
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

UA = {"User-Agent": "Mozilla/5.0 (compatible; iia-scheme-enrich/1.0)",
      "Referer": "https://www.csindex.com.cn/"}
URL = "https://www.csindex.com.cn/csindex-home/indexInfo/index-basic-info/{code}"
_TIMEOUT = 8.0


def _get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def fetch(area: str, code: str) -> dict:
    if area != "cn" or not re.fullmatch(r"\d{6}", str(code or "")):
        return {}
    try:
        obj = _get_json(URL.format(code=code))
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError):
        return {}
    d = obj.get("data") if isinstance(obj, dict) else None
    if not isinstance(d, dict):
        return {}
    out: dict = {}
    for key, src in (("full_name", "indexFullNameCn"),
                     ("short_name", "indexShortNameCn"),
                     ("base_date", "basicDate"),
                     ("publish_date", "publishDate"),
                     ("rebalance_cn", "adjFreqCn"),
                     ("description", "indexCnDesc"),
                     ("index_type", "indexType")):
        v = d.get(src)
        if v not in (None, ""):
            out[key] = str(v).strip()
    bp = d.get("basicIndex")
    if bp not in (None, ""):
        try:
            out["base_point"] = float(bp)
        except (TypeError, ValueError):
            pass
    if out:
        out["source"] = "中证指数官网"
    return out
