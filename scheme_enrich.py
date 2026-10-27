#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scheme_enrich.py —— 用编制机构官方接口补齐 1.1 指数编制方案（v126）

数据源（按指数来源路由）：
  · 中证指数官网（csi）：basic-info + index-feature
  · 国证指数官网（cni）：selectIndexByCode + index-intro + sample-detail
返回字段（取到才写，取不到不猜）：
  full_name / short_name / base_date / base_point / publish_date /
  rebalance_cn / publisher / description / index_type / sample_count / weighting

成功结果落盘缓存；离线模式读缓存，避免 `--offline` 时整张 1.1 空白。
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
import urllib.error
import urllib.request

import scheme_pdf

UA = {"User-Agent": "Mozilla/5.0 (compatible; iia-scheme-enrich/1.0)",
      "Referer": "https://www.csindex.com.cn/"}
URL = "https://www.csindex.com.cn/csindex-home/indexInfo/index-basic-info/{code}"
FEATURE_URL = "https://www.csindex.com.cn/csindex-home/indexInfo/index-feature/{code}"
CNI_INFO = "https://www.cnindex.com.cn/index/selectIndexByCode?codeValue={code}"
CNI_INTRO = "https://www.cnindex.com.cn/index-intro?indexcode={code}"
CNI_SAMPLE = ("https://www.cnindex.com.cn/sample-detail/detail?"
              "indexcode={code}&pageNum=1&rows=1")
BASE = pathlib.Path(__file__).resolve().parent
CACHE_DIR = BASE / "cache" / "scheme"
#: 官方 basic-info 的 weightingType 为空时的兜底（来源：中证指数编制方案/基金招募说明书）。
#: 只放已核实过的条目，未核实一律不填。
KNOWN_WEIGHTING = {
    "931021": ("调整市值加权（单样本≤15%，前五合计≤60%）",
               "中证指数编制方案/基金招募说明书"),
    # 930721 中证智能汽车主题指数：官方 basic-info 的 weightingType 为空；
    # 富国中证智能汽车基金招募说明书披露标的指数采用调整市值加权。
    "930721": ("调整市值加权", "富国中证智能汽车基金招募说明书"),
}
CNI_REBAL = {1: "每年", 2: "每半年", 4: "每季度", 12: "每月",
             24: "每半个月", 0: "不定期"}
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


def _fetch_csi(code: str) -> dict:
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
    wt = d.get("weightingType") or d.get("weightingTypeEn")
    if wt not in (None, ""):
        out["weighting"] = str(wt).strip()
        out["weighting_source"] = "中证指数官网"
    elif code in KNOWN_WEIGHTING:
        out["weighting"], out["weighting_source"] = KNOWN_WEIGHTING[code]
    if out:
        out["source"] = "中证指数官网"
    return out


def _fetch_cni(code: str) -> dict:
    try:
        info = _get_json(CNI_INFO.format(code=code)).get("data") or {}
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError):
        return {}
    if not isinstance(info, dict) or not info:
        return {}
    out: dict = {}
    if info.get("indexfullcname"):
        out["full_name"] = str(info["indexfullcname"]).strip()
    if info.get("indexname"):
        out["short_name"] = str(info["indexname"]).strip()
    if info.get("jr"):
        out["base_date"] = str(info["jr"])[:10]
    typ = str(info.get("indextype") or "")
    if typ in ("106", "206"):
        out["index_type"] = "bond"
    elif typ == "100":
        out["index_type"] = "stock"
    try:
        intro = _get_json(CNI_INTRO.format(code=code)).get("data") or {}
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError):
        intro = {}
    if isinstance(intro, dict):
        if intro.get("jsjj"):
            out["description"] = str(intro["jsjj"]).strip()
        if intro.get("jd") not in (None, ""):
            try:
                out["base_point"] = float(intro["jd"])
            except (TypeError, ValueError):
                pass
        if intro.get("fbrq"):
            out["publish_date"] = str(intro["fbrq"])[:10]
        if intro.get("jsfs"):
            out["weighting"] = str(intro["jsfs"]).strip()
        try:
            rb = CNI_REBAL.get(int(float(intro.get("typl"))))
        except (TypeError, ValueError):
            rb = None
        if rb:
            out["rebalance_cn"] = rb
    try:
        smp = _get_json(CNI_SAMPLE.format(code=code))
        if smp.get("total") is not None:
            out["sample_count"] = int(smp["total"])
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError,
            TypeError):
        pass
    if out:
        out["source"] = "国证指数官网"
    return out


def fetch(area: str, code: str, *, allow_network: bool = True,
          source: str | None = None) -> dict:
    """取 1.1 官方字段；成功写缓存，离线只读缓存。"""
    cached = _read_cache(area, code)
    if not allow_network:
        return cached
    out: dict = {}
    if area == "cn":
        if source in (None, "", "csi"):
            out = _fetch_csi(code)
        if not out and source in (None, "", "cni"):
            out = _fetch_cni(code)
    elif area == "hk":
        out = scheme_pdf.fetch_hsi(code)
    elif area == "us" and code.upper() == ".INX":
        out = scheme_pdf.fetch_sp500()
    if out:
        _write_cache(area, code, out)
        return out
    return cached
