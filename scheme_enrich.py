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

import datetime as dt
import json
import pathlib
import re
import urllib.error
import urllib.request

UA = {"User-Agent": "Mozilla/5.0 (compatible; iia-scheme-enrich/1.0)",
      "Referer": "https://www.csindex.com.cn/"}
URL = "https://www.csindex.com.cn/csindex-home/indexInfo/index-basic-info/{code}"
BASE = pathlib.Path(__file__).resolve().parent
CACHE_DIR = BASE / "cache" / "scheme"
FEATURE_URL = "https://www.csindex.com.cn/csindex-home/indexInfo/index-feature/{code}"
#: 官方 basic-info 的 weightingType 为空时的兜底（来源：中证指数编制方案/基金招募说明书）。
#: 只放已核实过的条目，未核实一律留 —（不猜）。
KNOWN_WEIGHTING = {
    "931021": ("调整市值加权（单样本≤15%，前五合计≤60%）",
               "中证指数编制方案/基金招募说明书"),
}
_TIMEOUT = 8.0


def _get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _cache_path(area: str, code: str) -> pathlib.Path:
    return CACHE_DIR / area / f"{code}.json"


def _read_cache(area: str, code: str) -> dict:
    try:
        obj = json.loads(_cache_path(area, code).read_text(encoding="utf-8"))
        data = obj.get("data")
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _write_cache(area: str, code: str, data: dict) -> None:
    try:
        path = _cache_path(area, code)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"saved": dt.datetime.now().isoformat(),
                                    "data": data}, ensure_ascii=False),
                        encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def fetch(area: str, code: str, *, allow_network: bool = True) -> dict:
    if area != "cn" or not re.fullmatch(r"\d{6}", str(code or "")):
        return _read_cache(area, code)
    cached = _read_cache(area, code)
    if not allow_network:
        return cached
    try:
        obj = _get_json(URL.format(code=code))
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError):
        return cached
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
    # 样本数：中证「指数特征」接口，带交易日期（官方、单次请求、最快）
    try:
        fo = _get_json(FEATURE_URL.format(code=code))
        fd = fo.get("data") if isinstance(fo, dict) else None
        if isinstance(fd, dict) and fd.get("consNum") is not None:
            out["sample_count"] = int(float(fd["consNum"]))
            td = str(fd.get("tradeDate") or "")
            if len(td) == 8:
                out["sample_date"] = f"{td[:4]}-{td[4:6]}-{td[6:]}"
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError):
        pass

    # 加权方式：basic-info 的 weightingType；官方为空时用已核实兜底（含来源）
    wt = d.get("weightingType") or d.get("weightingTypeEn")
    if wt not in (None, ""):
        out["weighting"] = str(wt).strip()
        out["weighting_source"] = "中证指数官网"
    elif code in KNOWN_WEIGHTING:
        out["weighting"], out["weighting_source"] = KNOWN_WEIGHTING[code]

    if out:
        out["source"] = "中证指数官网"
        _write_cache(area, code, out)
        return out
    return cached
