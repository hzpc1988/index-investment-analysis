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


def _write_cache(area: str, rows: list[dict]) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    p = _cache_path(area)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"fetched_at": dt.date.today().isoformat(), "data": rows},
                              ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def fetch_universe(*, force: bool = False) -> tuple[list[IndexInfo], str]:
    """拉全量清单。返回 `(清单, 来源标记)`，来源为 `cache` / `live` / `fallback`。

    **不抛异常**：清单拉不到不该让整个分析失败——退回内置表 + 明确标注即可。
    """
    out: list[IndexInfo] = []
    used_live = False
    for area, path in AREA_ENDPOINTS.items():
        rows = None if force else _read_cache(area)
        fetched = False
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
                    _write_cache(area, rows)
                    fetched = True
            except Exception:                                   # noqa: BLE001
                rows = _read_cache(area, allow_stale=True)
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
    if not out:
        return [IndexInfo(area=a, code=c, name=n) for n, (a, c) in CORE_FALLBACK.items()], "fallback"
    return out, ("live" if used_live else "cache")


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

    def __init__(self, items: list[IndexInfo], source: str = "cache"):
        self.items = items
        self.source = source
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

        # ⓿ 口语简称（`hs300` / `创业板`）→ 先翻译成官方名再往下走
        official = SPOKEN_ALIASES.get(key)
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
            return self._pick(cand, raw, "简称")

        # ④ 包含（`沪深` 会在此处**多命中** → 报错并给候选，这正是 v32 的错解点）
        cand = [it for n, its in self.by_name.items() for it in its
                if key in n or n in key]
        if cand:
            return self._pick(cand, raw, "包含")

        raise ValueError(self._not_found_msg(raw))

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
        tail = ("" if self.source != "fallback"
                else "（当前用的是内置简表，未取到全量清单；配好 token 后重试可覆盖全部指数）")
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
        items, src = fetch_universe(force=force)
        _UNI = Universe(items, src)
    return _UNI
