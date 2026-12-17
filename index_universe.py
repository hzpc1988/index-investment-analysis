#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""index_universe.py —— 指数清单：名称 / 简称 / 代码 → (area, code)

## 为什么有这个文件（v33 修正）

v32 及之前，`run.py` 里硬编码了 **22 条**别名。结果：
  · 「上证指数」→ 报错「无法识别」（最常用的指数之一！）
  · 「沪深」    → **错解成沪深300**（包含匹配，「沪深」实际指沪深两市）
  · 「纳斯达克」→ 报错

这不是接口限制。**理杏仁 `/api/{area}/index` 只传 token 就返回该市场全部指数**，
`stockCodes` 是**可选**参数（文档原文：「可返回所有指数列表」）。实测：
  cn 520 条 / hk 36 条 / us 1 条 = **557 条**

所以正确做法是：拉全量清单 → 本地缓存 → 精确匹配，而不是凭记忆写几十个别名。

## 匹配优先级（**逐级降级，任一级唯一命中即返回**）

1. 代码精确（`000300` / `HSI` / `.INX`）
2. 规范化名称精确（`沪深300`；全角转半角、去空格、大小写不敏感）
3. 规范化名称前缀/后缀（`创业板` → `创业板指`）
4. 包含匹配（**仅当唯一命中**；多条命中一律报错并列出候选，绝不猜）

第 4 级是「沪深」踩坑的地方：v32 因为别名表里只有 HS300 一条含「沪深」，
唯一命中就返回了沪深300。现在清单里含「沪深」的有十几条 —— **多命中就报错**，
让用户自己选，而不是替他猜。

## 缓存策略

清单变化极慢（一年新增几十条），落盘后 7 天内不重拉。拉不到（无 token / 断网）
时**退回内置核心表**（只保证常见几十条），并在返回结果里标注 `source="fallback"`，
让调用方能在报告里如实写明「本次用的是内置简表」。
"""
from __future__ import annotations

import datetime as dt
import json
import math
import pathlib
import re
import unicodedata

import config
from dataclasses import dataclass, field
from typing import Any

BASE = pathlib.Path(__file__).resolve().parent
CACHE_DIR = BASE / "cache" / "universe"

#: 清单缓存有效期（天）。超过就重拉，拉失败仍用旧的。
TTL_DAYS = 7

#: 三个市场的清单接口（都是 POST，只传 token 即可拿全量）
AREA_ENDPOINTS = {"cn": "cn/index", "hk": "hk/index", "us": "us/index"}
REQUIRED_AREAS = ("cn", "hk", "us")
#: 正常全量覆盖基线（2026-12 实测 cn 520 / hk 36 / us 1）。
#: M-06：不再使用 90% 容差静默放行；低于已知完整基线/上次完整缓存即视为不完整。
FULL_UNIVERSE_BASELINE = {"cn": 520, "hk": 36, "us": 1}
MIN_COVERAGE_RATIO = 1.0
MIN_AREA_COVERAGE = dict(FULL_UNIVERSE_BASELINE)
#: R5：合法缩减只允许 live 源且幅度极小（<=2% 或至少 1 条）并记录；
#: 520→519 / 36→35 允许；468/33、520/32 等仍明确拒绝。
MAX_LEGAL_SHRINK_RATIO = 0.02

_HK_RE = re.compile("港股|香港|沪港深|沪深港|沪港通|深港通|大湾区|恒生")


def is_hk_related(info: "IndexInfo") -> bool:
    """港股相关：港交所指数，或沪深上市但标的明确含港股/跨市场的指数。"""
    return getattr(info, "area", "") == "hk" or bool(_HK_RE.search(getattr(info, "name", "")))


@dataclass
class IndexInfo:
    """一条指数元信息。字段名与理杏仁 `/api/{area}/index` 返回一致。"""
    area: str
    code: str
    name: str
    market: str = ""
    source: str = ""              # csi 中证 / cni 国证 / lxri 理杏仁
    series: str = ""              # size 规模 / sector 行业 / style 风格 …
    launch_date: str = ""         # 发布时间
    rebalancing: str = ""         # 调样频率
    calculation: str = ""         # 计算方式（加权）
    fs_table_type: str = ""       # 财务报表类型

    def as_row(self) -> dict[str, Any]:
        return {"area": self.area, "code": self.code, "name": self.name,
                "market": self.market, "source": self.source, "series": self.series,
                "launch_date": self.launch_date, "rebalancing": self.rebalancing,
                "calculation": self.calculation, "fs_table_type": self.fs_table_type}


#: 拉不到清单时的兜底（只覆盖最常用，够跑通主流程，不假装是全量）
CORE_FALLBACK: dict[str, tuple[str, str]] = {
    "沪深300": ("cn", "000300"), "上证指数": ("cn", "000001"),
    "上证50": ("cn", "000016"), "中证500": ("cn", "000905"),
    "中证1000": ("cn", "000852"), "创业板指": ("cn", "399006"),
    "科创50": ("cn", "000688"), "中证2000": ("cn", "932000"),
    "恒生指数": ("hk", "HSI"), "恒生国企": ("hk", "HSCEI"),
    "恒生科技": ("hk", "HSTECH"), "标普500": ("us", ".INX"),
}


def normalize(s: str) -> str:
    """规范化：全角→半角、去所有空白、大小写折叠。

    `沪深 300`（带空格）、`Ａ股`（全角）都要能认。
    """
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", s)
    s = re.sub(r"\s+", "", s)
    return s.casefold()


def _cache_path(area: str) -> pathlib.Path:
    return CACHE_DIR / f"{area}.json"


def _read_cache(area: str, *, allow_stale: bool = False) -> list[dict] | None:
    p = _cache_path(area)
    if not p.is_file():
        return None
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not allow_stale:
        try:
            at = dt.date.fromisoformat(payload.get("fetched_at", ""))
        except ValueError:
            return None
        if (dt.date.today() - at).days > TTL_DAYS:
            return None
    data = payload.get("data")
    return data if isinstance(data, list) else None


def _cache_payload(area: str) -> dict | None:
    p = _cache_path(area)
    if not p.is_file():
        return None
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError):
        return None


def _write_cache(area: str, rows: list[dict], *, complete: bool = True) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    p = _cache_path(area)
    tmp = p.with_suffix(".tmp")
    cnt = _valid_unique_count(rows)
    # H-03：高水位不可下降；合法缩减只记录当次接受，不改写完整基线。
    try:
        _prev_hi = int(_known_full_baseline().get(area, 0) or 0)
    except Exception:  # noqa: BLE001
        _prev_hi = 0
    _hi = max(_prev_hi, cnt, FULL_UNIVERSE_BASELINE.get(area, 0))
    tmp.write_text(json.dumps({"fetched_at": dt.date.today().isoformat(), "data": rows,
                               "complete": bool(complete),
                               "unique_count": cnt,
                               "high_watermark": _hi},
                              ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def _valid_unique_count(rows) -> int:
    codes: set[str] = set()
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        c = str(r.get("stockCode") or "").strip()
        if c and r.get("name"):
            codes.add(normalize(c))
    return len(codes)


def _known_full_baseline() -> dict[str, int]:
    """不可变高水位完整基线：内置实测基线、历史最大完整数/持久 high_watermark 取大。

    H-03：合法小幅缩减只接受当次 live 结果，绝不降低此高水位；下一次缓存低于
    高水位仍需 live 确认，validate 始终以高水位为参考，防累计缩水。
    """
    base = dict(FULL_UNIVERSE_BASELINE)
    for a in REQUIRED_AREAS:
        payload = _cache_payload(a)
        rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(payload, dict):
            continue
        vals = [base.get(a, 0)]
        if isinstance(rows, list) and rows:
            vals.append(_valid_unique_count(rows))
        try:
            if payload.get("high_watermark") is not None:
                vals.append(int(payload.get("high_watermark") or 0))
        except (TypeError, ValueError):
            pass
        # 旧版无 high_watermark：complete/unique_count 或旧缓存行数只可抬高、不可降低。
        try:
            if payload.get("unique_count") is not None:
                vals.append(int(payload.get("unique_count") or 0))
        except (TypeError, ValueError):
            pass
        base[a] = max(vals)
    return base


def _shrink_allowance(baseline: int) -> int:
    return max(1, int(baseline * MAX_LEGAL_SHRINK_RATIO))


def fetch_universe_detailed(*, force: bool = False
                            ) -> tuple[list[IndexInfo], str, dict[str, str], dict[str, str]]:
    """拉全量清单并保留真实覆盖状态。

    返回 `(清单, 来源标记, area_status, area_errors)`：
      · 来源 `live`   三个市场都来自本次接口（或 live+新鲜缓存）且无缺失/过期；
      · 来源 `cache`  三个市场都来自 TTL 内的新鲜缓存；
      · 来源 `stale`  至少一个市场退回过期缓存（哪怕其它市场 live）；
      · 来源 `partial` 至少一个市场缺失（哪怕其它市场 live）；
      · 来源 `fallback` 全部市场失败，退回内置 12 条核心表。
    **绝不把部分失败/过期缓存/兜底表标成完整 live。**
    """
    out: list[IndexInfo] = []
    used_live = False
    area_status: dict[str, str] = {}
    area_errors: dict[str, str] = {}
    for area, path in AREA_ENDPOINTS.items():
        rows = None if force else _read_cache(area)
        fetched = False
        err = ""
        cache_short_rows = None
        if rows is not None:
            _need0 = _known_full_baseline().get(area, 1)
            if _valid_unique_count(rows) < _need0:
                # R5：新鲜但覆盖不足的短缓存不能直接当完整缓存返回；
                # 保留作 fallback，并强制尝试 live 自愈。
                cache_short_rows = rows
                rows = None
            else:
                area_status[area] = "cache"
        if rows is None:
            try:
                # 复用数据层的 `_request_with_retry`：限流桶、429 退避、gzip 解压
                # 都在那一处实现。清单模块**不另起一套 HTTP**（v32 的教训：
                # 同一件事两处实现，迟早一处被改一处忘）。
                import data_source as ds
                payload = ds._request_with_retry(
                    "https://open.lixinger.com/api/" + path, {"token": config.read_token()})
                raw = payload.get("data") if isinstance(payload, dict) else None
                if isinstance(raw, list) and raw:
                    rows = raw
                    _need = _known_full_baseline().get(area, 1)
                    _cnt = _valid_unique_count(rows)
                    if _cnt >= _need:
                        _write_cache(area, rows, complete=True)
                        fetched = True
                        area_status[area] = "live"
                    elif _cnt > 0 and _cnt >= _need - _shrink_allowance(_need):
                        # R5/H-03：合法小幅缩减（live 源且差异很小）受控接受并记录；
                        # 高水位仍保持不变，下一次仍需 live 确认，防累计缩水。
                        _write_cache(area, rows, complete=True)
                        fetched = True
                        area_status[area] = "live"
                        area_errors[area] = f"覆盖缩减已记录：{_need}->{_cnt}"
                    else:
                        # M-06：截断的 live 清单不得覆盖完整缓存，也不得标为完整 live。
                        area_status[area] = "short"
                        area_errors[area] = f"清单覆盖不足：{_cnt}/{_need}"
                else:
                    err = "接口返回空清单"
            except Exception as e:                              # noqa: BLE001
                # **缓存过期不等于服务中断**：拉不到就退回旧缓存。
                # 旧技能在这一点上返回空列表，于是整条链路判「找不到指数」，
                # 而用户手上明明有有效 token——只是那条代码路径不去读它。
                err = f"{type(e).__name__}: {e}"
            if rows is None:
                rows = _read_cache(area, allow_stale=True)
                if rows:
                    if cache_short_rows is not None:
                        # 新鲜短缓存尝试 live 失败：明确 short，不能当完整缓存放行。
                        area_status[area] = "short"
                        _need_s = _known_full_baseline().get(area, 1)
                        area_errors[area] = (
                            f"{err}；缓存覆盖不足：{_valid_unique_count(rows)}/{_need_s}"
                        ).strip("；")
                    else:
                        area_status[area] = "stale"
                        area_errors[area] = (err + "；已退回过期缓存").strip("；")
                else:
                    area_status[area] = "missing"
                    area_errors[area] = err or "无缓存且接口失败"
        if rows is None:
            continue
        used_live = used_live or fetched
        for r in rows:
            if not isinstance(r, dict):
                continue
            code = r.get("stockCode")
            name = r.get("name")
            if not code or not name:
                continue
            out.append(IndexInfo(
                area=area, code=str(code), name=str(name),
                market=str(r.get("market") or ""),
                source=str(r.get("source") or ""),
                series=str(r.get("series") or ""),
                launch_date=str(r.get("launchDate") or "")[:10],
                rebalancing=str(r.get("rebalancingFrequency") or ""),
                calculation=str(r.get("calculationMethod") or ""),
                fs_table_type=str(r.get("fsTableType") or ""),
            ))
    # 新鲜缓存/接口清单若低于完整基线，同样不得按完整 live/cache 放行。
    if out:
        _base = _known_full_baseline()
        for area in REQUIRED_AREAS:
            if area_status.get(area) in ("live", "cache"):
                # out 中可能含重复代码，按唯一代码计数更严格。
                _cnt = len({normalize(it.code) for it in out if it.area == area})
                if _cnt < _base.get(area, 1):
                    _allow = _shrink_allowance(_base.get(area, 1))
                    if (area_status.get(area) == "live"
                            and _cnt >= _base.get(area, 1) - _allow):
                        area_errors[area] = (
                            f"覆盖缩减已记录：{_base.get(area, 1)}->{_cnt}")
                    else:
                        area_status[area] = "short"
                        area_errors[area] = (f"清单覆盖不足：{_cnt}/{_base.get(area, 1)}")
    if not out:
        _LAST_FETCH_STATUS.clear()
        _LAST_FETCH_STATUS.update({"area_status": dict(area_status),
                                   "area_errors": dict(area_errors)})
        return ([IndexInfo(area=a, code=c, name=n) for n, (a, c) in CORE_FALLBACK.items()],
                "fallback", area_status, area_errors)
    if any(v in ("missing", "short") for v in area_status.values()):
        source = "partial"
    elif any(v == "stale" for v in area_status.values()):
        source = "stale"
    elif used_live:
        source = "live"
    else:
        source = "cache"
    _LAST_FETCH_STATUS.clear()
    _LAST_FETCH_STATUS.update({"area_status": dict(area_status),
                               "area_errors": dict(area_errors)})
    return out, source, area_status, area_errors


_LAST_FETCH_STATUS: dict[str, dict[str, str]] = {}


def fetch_universe(*, force: bool = False) -> tuple[list[IndexInfo], str]:
    """拉全量清单。返回 `(清单, 来源标记)`，来源为 `cache` / `live` / `stale` / `partial` / `fallback`。

    **不抛异常**：单指数解析等场景拉不到清单时退回内置表 + 明确标注；
    全市场批量入口须再用 `validate_full_universe()` 校验覆盖（见 screen/distribution）。
    """
    items, source, _status, _errors = fetch_universe_detailed(force=force)
    return items, source


def validate_full_universe(u: "Universe") -> list[str]:
    """全市场批量入口的指数池校验；返回问题列表（空=可生成全市场报告）。"""
    problems: list[str] = []
    if u.source == "fallback":
        problems.append(f"指数池为内置兜底表（{len(u.items)} 条），不是全市场")
    elif u.source == "partial":
        _st = getattr(u, "area_status", None) or {}
        _miss = [a for a in REQUIRED_AREAS if _st.get(a) in ("missing", "short")]
        problems.append("指数池部分市场缺失：" + ("、".join(_miss) or "未知市场") +
                        (f"（{getattr(u, 'area_errors', {})}）" if getattr(u, "area_errors", None) else ""))
    elif u.source == "stale":
        _st = getattr(u, "area_status", None) or {}
        _stale = [a for a in REQUIRED_AREAS if _st.get(a) == "stale"]
        problems.append("指数池含过期缓存，未确认全市场最新：" + ("、".join(_stale) or "未知市场"))
    elif u.source not in ("live", "cache"):
        problems.append(f"指数池来源 {u.source!r} 不是完整 live/cache")
    # M-06：严格以已知完整基线（内置实测值与上次完整缓存取大）为下限；
    # 不再用 90% 容差放行缺失条目；合法增长写入缓存后基线随之提高。
    baseline = _known_full_baseline()
    codes_by_area: dict[str, list[str]] = {a: [] for a in REQUIRED_AREAS}
    for it in u.items:
        if it.area in codes_by_area:
            codes_by_area[it.area].append(str(it.code or "").strip())
    for a in REQUIRED_AREAS:
        raw_codes = codes_by_area[a]
        seen: set[str] = set()
        dups: list[str] = []
        for c in raw_codes:
            if not c:
                continue
            k = normalize(c)
            if k in seen:
                dups.append(c)
            seen.add(k)
        if dups:
            problems.append(f"市场 {a} 清单存在重复代码：{'、'.join(sorted(set(dups))[:8])}")
        unique_n = len(seen)
        need = max(1, baseline.get(a, 0))
        if unique_n <= 0:
            problems.append(f"指数池缺少市场 {a}")
        elif unique_n < need:
            _note = str((getattr(u, "area_errors", None) or {}).get(a, ""))
            _allowed_shrink = (u.source == "live"
                               and unique_n >= need - _shrink_allowance(need)
                               and _note.startswith("覆盖缩减已记录"))
            if not _allowed_shrink:
                problems.append(f"市场 {a} 仅 {unique_n} 条（唯一代码），低于完整覆盖基线 {need}"
                                f"（基线 {baseline.get(a)}）")
    return problems


#: 用户口语简称 → 清单里的正式名。
#:
#: 为什么还要这一层：全量清单只收录**官方名称**，但人说的是口语
#: （`hs300` / `创业板` / `hs300` 的拼音缩写）。清单四级降级处理不了这类。
#: **本表只维护「口语 → 官方名」这一件事**，不做别的事；值必须是清单里的名字，
#: 由 `test_universe_prefers_official_names` 校验，防止手误写进不存在的名字。
SPOKEN_ALIASES: dict[str, str] = {
    "hs300": "沪深300", "沪深三百": "沪深300", "csi300": "沪深300",
    "上证五十": "上证50", "sz50": "上证50",
    "中证五百": "中证500", "zz500": "中证500",
    "中证一千": "中证1000", "zz1000": "中证1000",
    # 「创业板」口语专指创业板指，但清单里另有 创业板50/创业板综 等 5 条，
    # 包含匹配会多义报错。口语约定俗成就是「指」，所以显式指定。
    "创业板": "创业板指", "cyb": "创业板指",
    "科创": "科创50", "kc50": "科创50",
    "恒指": "恒生指数", "hsi": "恒生指数",
    "国企指数": "恒生国企", "hscei": "恒生国企",
    "hstech": "恒生科技",
    "标普": "标普500", "s&p500": "标普500", "sp500": "标普500", "spx": "标普500",
    "上证综指": "上证指数", "上证": "上证指数", "sh000001": "上证指数",
}


def spoken_alias(key: str) -> str | None:
    """口语简称 → 官方名。**表里没有的，按规则推一条，不再逐个人工登记。**

    v34 之前这张表是纯手工枚举（30 条），问题很实在：清单 557 条指数，靠人登记
    永远登记不完。用户打「中证白酒」「科创芯片」「恒生医疗」，表里没有 → 落到
    包含匹配 → 可能多义 → 弹菜单。用户凭直觉打的简称，十次有三次要选一次。

    现按**构词规则**生成候选，命中且唯一就直接认，不唯一再交给上层报多义：

      ① 去尾字：「中证白酒**指数**」→「中证白酒」；「沪深300**指数**」→「沪深300」
      ② 补族字：「白酒」→「中证白酒」（中证系口语常省「中证」）
      ③ 去前缀：「中证白酒」→「白酒」
      ④ 拼音首字母：`hs300` / `zz500` / `cyb` 这类字母串按首字母表反查

    规则推不出就返回 None（**不猜**）。多义照样报错，规矩没变——变的是
    「本来就没歧义、只是名字没登记」这种情况不再刁难人。
    """
    k = normalize(key)

    # 手工表优先：几条约定俗成但构词规则推不出的（创业板→创业板指、标普→标普500）
    if k in SPOKEN_ALIASES:
        return SPOKEN_ALIASES[k]

    # ④ 纯字母数字串：按拼音首字母反查（hs300→沪深300，zz500→中证500）
    if re.fullmatch(r"[a-z0-9&]+", k):
        pack = _pinyin_pack()
        if k in pack:
            return pack[k]
        return None

    # ①②③ 中文：按构词规则推候选。**只推一个、且只推最像的那个**，
    # 多推几个再挑第一个就等于替用户猜——规矩是「多义不猜」，这里同样不许猜。
    variants = _derive_name_variants(k)
    return variants[0] if variants else None


_PINYIN_CACHE: dict[str, str] | None = None


def _pinyin_pack() -> dict[str, str]:
    """全清单的「拼音首字母 → 官方名」映射，**从清单自己生成**，不手工维护。

    `hs300` 这种写法是用户习惯（沪深300→hs300、中证500→zz500），靠人一条条
    登记不可能穷尽。这里用汉字→首字母的粗略对照生成一遍，只收录**映射唯一**的：
    若 `zz500` 同时能对应到两个指数，就不收进表，让它走后面的多义报错，
    绝不替用户挑一个。
    """
    global _PINYIN_CACHE
    if _PINYIN_CACHE is not None:
        return _PINYIN_CACHE

    initials = {
        "沪深": "hs", "中证": "zz", "上证": "sz", "深证": "sz", "创业": "cy",
        "科创": "kc", "恒生": "hs", "国企": "gq", "标普": "bp", "纳斯": "ns",
        "道琼": "dq", "日经": "rj", "德国": "dg", "法国": "fg", "全指": "qz",
        "红利": "hl", "消费": "xf", "医药": "yy", "白酒": "bj", "军工": "jg",
        "证券": "zq", "银行": "yh", "地产": "dc", "有色": "ys", "钢铁": "gt",
        "煤炭": "mt", "芯片": "xp", "新能": "xn", "光伏": "gf", "环保": "hb",
    }
    try:
        uni = get_universe()
        items = uni.items
    except Exception:                                   # noqa: BLE001
        _PINYIN_CACHE = {}
        return _PINYIN_CACHE

    buckets: dict[str, set[str]] = {}
    for it in items:
        nm = normalize(it.name)
        # 逐段翻译：把名称里的已知词根换成首字母，数字原样保留
        out, rest = [], nm
        for zh, py in sorted(initials.items(), key=lambda x: -len(x[0])):
            if rest.startswith(zh):
                out.append(py)
                rest = rest[len(zh):]
        body = "".join(out)
        tail = re.sub(r"[^0-9a-z]", "", rest.lower())
        key = body + tail
        if key and re.fullmatch(r"[a-z0-9]+", key):
            buckets.setdefault(key, set()).add(it.name)

    # 只留唯一映射；有歧义的键直接丢弃（宁可报多义，不许猜）
    _PINYIN_CACHE = {k: next(iter(v)) for k, v in buckets.items() if len(v) == 1}
    return _PINYIN_CACHE


def _derive_name_variants(k: str) -> list[str]:
    """按构词规则推**一个**最可信的官方名。推不出就返回空，绝不硬凑。

    ⚠️ 这里刻意**不补族字**（不给「红利」补成「中证红利」）。

    试过，实测后果很坏：「红利」补族字 → 中证红利（000922），但行业里说
    「红利指数」默认指**上证红利（000015）**，两者成分完全不同。补族字等于
    用规则替用户拍板，而拍错了比不拍更糟——用户拿到一份「红利」报告，
    却是另一个指数的，**看不出错、也不会怀疑**。同理「银行」→ 中证银行，
    而真实语境可能是中证银行/中证800银行/银行业ETF 好几个。

    结论：只做「去掉冗余尾巴」这种**不改变所指**的推导（「中证白酒指数」→「中证白酒」），
    其余交给多义菜单。菜单多按一次键远好过拿到错指数的报告。
    """
    out = []
    for suffix in ("指数", "全收益", "净收益"):
        if k.endswith(suffix) and len(k) > len(suffix):
            out.append(k[: -len(suffix)])
    return out


class AmbiguousIndex(ValueError):
    """「能匹配到多个，需要人来选」。

    为什么要单独一个异常类：v32 之前遇到多义就抛一条长字符串，CLI 只能整段打印
    「能匹配到 N 个…请改用完整名称或代码」，然后让用户**重敲整条命令**。
    用户明确要求「列候选让我选，别让我重敲」。要做到这点，CLI 必须能拿到
    **结构化的候选列表**，而不是从错误消息里正则抠。故这里把候选挂到异常上。
    """

    def __init__(self, msg: str, raw: str, cands: list["IndexInfo"]):
        super().__init__(msg)
        self.raw = raw
        self.candidates = cands


class Universe:
    """清单的内存索引。`resolve()` 是唯一对外入口。"""

    def __init__(self, items: list[IndexInfo], source: str = "cache",
                 area_status: dict[str, str] | None = None,
                 area_errors: dict[str, str] | None = None):
        self.items = items
        self.source = source
        self.area_status = dict(area_status or {})
        self.area_errors = dict(area_errors or {})
        self.by_code: dict[str, IndexInfo] = {}
        self.by_name: dict[str, list[IndexInfo]] = {}
        for it in items:
            # 同一代码在不同市场可能重复（cn 000001 vs 其他），用 (area,code) 才是唯一键
            self.by_code.setdefault(normalize(it.code), it)
            self.by_name.setdefault(normalize(it.name), []).append(it)

    # ---------------------------------------------------------------- 解析
    def resolve(self, raw: str) -> tuple[IndexInfo, str]:
        """返回 `(IndexInfo, 命中方式)`。命中方式用于报告里写明「靠什么认出来的」。

        降级顺序：**口语别名 → 代码 → 名称 → 前后缀 → 包含**，
        **任一级出现多义就报错，不猜**。
        """
        key = normalize(raw)
        if not key:
            raise ValueError("请给出指数名称、简称或代码")

        # ⓿ 口语简称（`hs300` / `创业板` / `中证白酒`）→ 先翻译成官方名再往下走。
        #    用 spoken_alias 而不是直接查表：表只登记了 30 条约定俗成，
        #    清单有 557 条，剩下的靠构词规则推，推不出就不猜。
        official = spoken_alias(key)
        if official:
            cand = self.by_name.get(normalize(official))
            if cand:
                return self._pick(cand, raw, "口语简称")

        # ① 代码精确
        hit = self.by_code.get(key)
        if hit is not None:
            return hit, "代码"

        # ② 名称精确
        cand = self.by_name.get(key)
        if cand:
            return self._pick(cand, raw, "名称")

        # ③ 前缀/后缀（`创业板` → `创业板指`）
        cand = [it for n, its in self.by_name.items()
                for it in its
                if n.startswith(key) or key.startswith(n)]
        if cand:
            self._guard_fuzzy(cand, key, raw)
            return self._pick(cand, raw, "简称")

        # ④ 包含（`沪深` 会在此处**多命中** → 报错并给候选，这正是 v32 的错解点）
        cand = [it for n, its in self.by_name.items() for it in its
                if key in n or n in key]
        if cand:
            self._guard_fuzzy(cand, key, raw)
            return self._pick(cand, raw, "包含")

        raise ValueError(self._not_found_msg(raw))

    #: 允许「补上尾巴但不改变所指」的唯一模糊放行（去尾字的反向）。
    _SAFE_FUZZY_SUFFIXES = ("指数", "全收益", "净收益")

    def _guard_fuzzy(self, cand: list[IndexInfo], key: str, raw: str) -> None:
        """③/④ 级模糊匹配的「绝不猜」闸门（v80 修 04-industry P0-2）。

        旧实现 ③/④ 只要唯一命中就直接返回，于是：
        · `中证100` → **中证1000**（数字被截断，所指完全变了）；
        · `银行` / `煤炭` / `地产` 等行业裸词 → 银行AH / 煤炭等权 / 地产等权
          （04-industry 实测 41 个行业裸词里 13 个被这样静默指到非默认基准）。

        现在只放行一种：候选名 = 输入 +「指数/全收益/净收益」（去尾字，不改变所指）。
        其余唯一命中一律列候选让人选——多按一次键，远好过拿到错指数的报告。
        """
        uniq = {f"{it.area}:{it.code}": it for it in cand}
        if len(uniq) != 1:
            return                       # 多义交给 _pick 报错
        it = next(iter(uniq.values()))
        name = normalize(it.name)
        if name.startswith(key) and name[len(key):] in self._SAFE_FUZZY_SUFFIXES:
            return
        ordered = sorted(uniq.values(), key=lambda x: (x.area, x.code))[:12]
        raise AmbiguousIndex(
            f"「{raw}」只能模糊匹配到「{it.name}」（{it.code}，{it.area}）；"
            f"按「绝不猜」的规矩，这种推测不能直接当作你的意思。\n"
            f"  请给完整名称或代码；若就是它，直接输入 {it.code}。", raw, ordered)

    def _pick(self, cand: list[IndexInfo], raw: str, how: str) -> tuple[IndexInfo, str]:
        uniq = {f"{it.area}:{it.code}": it for it in cand}
        if len(uniq) == 1:
            return next(iter(uniq.values())), how
        # 多义：优先「名称完全相等的那个」，否则报错
        exact = [it for it in uniq.values() if normalize(it.name) == normalize(raw)]
        if len(exact) == 1:
            return exact[0], how
        ordered = sorted(uniq.values(), key=lambda x: (x.area, x.code))[:12]
        lines = "\n".join(f"    · {it.name}（{it.code}，{it.area}）" for it in ordered)
        raise AmbiguousIndex(
            f"「{raw}」能匹配到 {len(uniq)} 个指数，无法确定是哪一个：\n{lines}\n"
            f"  请改用完整名称或代码。", raw, ordered)

    def _not_found_msg(self, raw: str) -> str:
        hint = "、".join(it.name for it in self.items[:8])
        # 三种兜底状态的提示**必须不一样**，否则读者分不清「世上没这个指数」
        # 和「今天没连上」。这正是 v56 那次事故里用户看到的那句
        # 「找不到这个指数」——他手上有有效 token，只是代码没去读。
        tail = {
            "fallback": "（当前用的是内置简表，未取到全量清单；"
                        "配好 token 后重试可覆盖全部指数）",
            "partial": "（当前指数清单部分市场缺失——本次未能取全，"
                       "**清单可能不全**，不代表这个指数不存在；"
                       "连上后重试，或直接给代码试试）",
            "stale": "（当前清单来自本地旧缓存——本次未能连上理杏仁，"
                     "**清单可能不全**，不代表这个指数不存在；"
                     "连上后重试，或直接给代码试试）",
            "cache": "（清单来自本地缓存，可能是上一交易日拉取的）",
        }.get(self.source, "")
        return (f"清单里没有「{raw}」。共 {len(self.items)} 个指数{tail}。"
                f"例如：{hint} …。也可以直接给代码（000300 / HSI / .INX）。")

    def info(self, area: str, code: str) -> IndexInfo | None:
        """按 (area, code) 精确取元信息，供报告「编制方案」段使用。"""
        return self.by_code.get(normalize(code))


_UNI: Universe | None = None


def get_universe(*, force: bool = False) -> Universe:
    """进程内单例。`force=True` 强制重拉（清单更新时用）。"""
    global _UNI
    if _UNI is None or force:
        _LAST_FETCH_STATUS.clear()
        items, src = fetch_universe(force=force)
        _UNI = Universe(items, src,
                        area_status=dict(_LAST_FETCH_STATUS.get("area_status") or {}),
                        area_errors=dict(_LAST_FETCH_STATUS.get("area_errors") or {}))
    return _UNI
