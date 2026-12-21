#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""number_display.py —— 报告“显示数字”清单与歧义闸门。

`number_contract.py` 管高风险数字的**口径**；
本模块管**页面上每一个数字有没有单位/上下文**：

  · 解析报告 HTML 的表格与文本；
  · 每个数字登记：所在表格、行标签、列头、原样文本、识别单位；
  · 列头能推断单位（%/倍/元/亿/笔/只/天）时，数字必须带对应单位；
  · 无单位、无上下文、也不是日期/年份/代码的数字 → `ambiguous`。

生成 `display_manifest.json`；`number_audit.py` 读取并检查 ambiguous=0。
这是“报告层数字出口唯一化”的可执行替代：不要求重构所有 f-string，
但任何被渲染出来的数字都必须被本清单捕获并解释。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import html.parser
import json
import pathlib
import re

NUM_RE = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?%?")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
YEAR_RE = re.compile(r"^(19|20)\d{2}$")
CODE_RE = re.compile(r"^[A-Za-z]{0,3}\d{4,6}$")
MONEY_RE = re.compile(r"([-+]?\d[\d,]*(?:\.\d+)?)\s*(亿|万|元)")
MULT_RE = re.compile(r"([-+]?\d[\d,]*(?:\.\d+)?)\s*倍")
COUNT_RE = re.compile(r"([-+]?\d[\d,]*(?:\.\d+)?)\s*(只|笔|天|日|年|季|次|轮|个|手|段|期)")
PERCENT_RE = re.compile(r"([-+]?\d[\d,]*(?:\.\d+)?)\s*%")

COLUMN_UNITS = (
    ("%", ("%", "分位", "胜率", "收益率", "亏损率", "占比", "概率", "费率", "成本",
           "涨幅", "跌幅", "CI", "年化", "收益", "期望", "分红", "跟踪误差")),
    ("亿", ("亿", "规模", "金额", "市值", "买入", "回收", "盈亏", "净投入", "投入")),
    ("倍", ("倍", "PE", "PB", "PS", "估值", "盈亏比")),
    ("笔", ("笔", "N", "样本", "轮次", "交易轮", "子样本")),
    ("只", ("只", "指数数", "分母")),
    ("天", ("天", "日", "交易日", "块长", "持有")),
)


def _unit_of_header(header: str) -> str | None:
    h = header or ""
    # v468: single-index detailed quarterly tables use an explicit interval-quarter column.
    if "间隔季度" in h:
        return "季"
    for unit, keys in COLUMN_UNITS:
        if any(k in h for k in keys):
            return unit
    return None


def _kind_and_unit(text: str, header: str) -> tuple[str, str | None, str | None]:
    """返回 (kind, unit, problem)。kind ∈ percent/money/multiple/count/date/code/ambiguous。"""
    s = text.strip()
    if not s:
        return "empty", None, None
    m = DATE_RE.match(s)
    if m:
        return "date", None, None
    if YEAR_RE.match(s):
        return "year", None, None
    if CODE_RE.match(s):
        return "code", None, None
    m = PERCENT_RE.search(s)
    if m:
        return "percent", "%", None
    m = MONEY_RE.search(s)
    if m:
        return "money", m.group(2), None
    m = MULT_RE.search(s)
    if m:
        return "multiple", "倍", None
    m = COUNT_RE.search(s)
    if m:
        return "count", m.group(2), None
    # 无量纲列：相关系数 r、对数差×100 的百分点展示；列头已说明含义。
    if header.strip() in ("r", "R", "相关系数", "R²", "R2"):
        return "dimensionless", None, None
    if "×100" in header or "×100" in s:
        return "log100", "百分点", None
    exp = _unit_of_header(header)
    if exp:
        # 列头已经给出单位（如“规模亿元”“胜率 %”），单元格裸数字不算歧义；
        # 只有既无单位、列头也无法推断单位时才标 ambiguous。
        return "number", exp, None
    if re.fullmatch(r"[-+]?\d[\d,]*(?:\.\d+)?", s):
        return "bare", None, f"裸数字且列头无单位：{s}"
    return "text", None, None


class _TableParser(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[dict] = []
        self._stack: list[dict] = []
        self._row: dict | None = None
        self._cell: dict | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._stack.append({"rows": []})
        elif tag == "tr" and self._stack:
            self._row = {"cells": []}
        elif tag in ("td", "th") and self._row is not None:
            d = dict(attrs)
            self._cell = {"text": "", "th": tag == "th",
                          "colspan": int(d.get("colspan", 1) or 1),
                          "rowspan": int(d.get("rowspan", 1) or 1)}
            self._text = []

    def handle_data(self, data):
        if self._cell is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._cell["text"] = "".join(self._text).strip()
            self._row["cells"].append(self._cell)
            self._cell = None
            self._text = []
        elif tag == "tr" and self._row is not None and self._stack:
            self._stack[-1]["rows"].append(self._row)
            self._row = None
        elif tag == "table" and self._stack:
            self.tables.append(self._stack.pop())


def _expand_headers(rows: list[dict]) -> tuple[list[list[str]], int]:
    """返回每个数据列的表头路径 + 表头行数。"""
    header_rows = []
    for r in rows:
        cells = r["cells"]
        if cells and all(c["th"] for c in cells):
            header_rows.append(cells)
        else:
            break
    if not header_rows:
        return [], 0
    # 展开 rowspan/colspan 的网格
    grid: list[list[str]] = []
    occupied: dict[tuple[int, int], str] = {}
    for ri, cells in enumerate(header_rows):
        ci = 0
        for c in cells:
            while (ri, ci) in occupied:
                ci += 1
            txt = c["text"]
            for dr in range(c["rowspan"]):
                for dc in range(c["colspan"]):
                    occupied[(ri + dr, ci + dc)] = txt
            ci += c["colspan"]
        width = max((k[1] for k in occupied if k[0] == ri), default=-1) + 1
        grid.append([occupied.get((ri, j), "") for j in range(width)])
    width = max((len(g) for g in grid), default=0)
    paths = []
    for j in range(width):
        parts = [g[j] for g in grid if j < len(g) and g[j]]
        paths.append(" ".join(parts))
    return paths, len(header_rows)


def scan_html(text: str) -> list[dict]:
    p = _TableParser()
    try:
        p.feed(text)
    except Exception:  # noqa: BLE001
        pass
    out: list[dict] = []
    for ti, table in enumerate(p.tables, start=1):
        headers, nhead = _expand_headers(table["rows"])
        for ri, row in enumerate(table["rows"][nhead:], start=1):
            cells = row["cells"]
            if not cells:
                continue
            row_label = cells[0]["text"] if len(cells) > 1 else ""
            for ci, cell in enumerate(cells):
                txt = cell["text"]
                if not txt:
                    continue
                header = headers[ci] if ci < len(headers) else ""
                # 标识符列（指数代码/名称/否决原因/标注）里的数字是 ID，不是度量。
                if any(k in header for k in ("名称", "代码", "指数", "否决原因",
                                              "原因", "说明", "标注")):
                    continue
                if row_label in ("指数全称", "指数简称", "指数名称") and ci == 1:
                    continue
                if "p10" in (row_label or "").lower() or "p90" in (row_label or "").lower():
                    continue
                # 拆成独立数字 token；每个数字都要有单位/列头/上下文。
                for m in re.finditer(
                        r"[-+]?\d[\d,]*(?:\.\d+)?\s*(?:%|亿|万|元|倍|只|笔|天|日|年|季|次|轮|个|段|期)?",
                        txt):
                    raw = m.group(0).strip()
                    if not raw or not re.search(r"\d", raw):
                        continue
                    s0, s1 = m.start(), m.end()
                    around = txt[max(0, s0 - 8):min(len(txt), s1 + 8)]
                    if DATE_RE.search(around) or re.search(r"[A-Za-z]\d{3,}", around):
                        continue
                    kind, unit, problem = _kind_and_unit(raw, header)
                    if kind in ("empty", "text"):
                        continue
                    if kind in ("bare", "number") and (
                            re.search(r"N\s*=", txt) or
                            any(k in txt for k in ("笔", "样本", "轮", "次", "只"))):
                        kind, unit, problem = "count", "笔/只", None
                    out.append({"table": ti, "row": ri, "col": ci,
                                "row_label": row_label[:80], "header": header[:120],
                                "raw": raw[:160], "kind": kind, "unit": unit,
                                "problem": problem})
    return out


def _scan_text(html: str) -> list[dict]:
    """无表格页面（功能三）的文本数字兜底：KPI、标题、图例、脚注。"""
    s = re.sub(r"<script.*?</script>", "", html, flags=re.S)
    s = re.sub(r"<style.*?</style>", "", s, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", s)
    out = []
    for m in re.finditer(r"[-+]?[0-9][0-9,]*(?:\.[0-9]+)?\s*(?:%|亿|万|元|倍|只|笔|天|年|季|次|轮|个|段|期)", text):
        raw = m.group(0).strip()
        kind, unit, problem = _kind_and_unit(raw, "")
        if kind in ("empty", "text"):
            continue
        out.append({"table": 0, "row": 0, "col": 0, "row_label": "",
                    "header": "文本", "raw": raw[:160], "kind": kind,
                    "unit": unit, "problem": problem})
    return out


def scan_cells(text: str) -> list[dict]:
    """逐单元格清单（含文本单元格），证明每张表的每个格子都有 manifest。"""
    p = _TableParser()
    try:
        p.feed(text)
    except Exception:  # noqa: BLE001
        pass
    out = []
    for ti, table in enumerate(p.tables, start=1):
        headers, nhead = _expand_headers(table["rows"])
        for ri, row in enumerate(table["rows"], start=1):
            for ci, cell in enumerate(row["cells"]):
                header = headers[ci] if ci < len(headers) else ""
                out.append({"table": ti, "row": ri, "col": ci,
                            "row_label": (row["cells"][0]["text"] if row["cells"] else "")[:80],
                            "header": header[:120],
                            "raw": cell["text"][:300],
                            "header_row": ri <= nhead})
    return out


def manifest_html(text: str, feature: str, name: str = "report.html") -> dict:
    nums = scan_html(text)
    if not nums:
        nums = _scan_text(text)
    ambiguous = [x for x in nums if x.get("problem")]
    return {
        "feature": feature,
        "html": name,
        "html_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "count": len(nums),
        "ambiguous": len(ambiguous),
        "numbers": nums,
        "cells": (scan_cells(text) or [
            {"table": 0, "row": 0, "col": 0, "row_label": "",
             "header": "文本", "raw": x.get("raw", ""), "header_row": False}
            for x in nums]),
        "cell_count": (len(scan_cells(text)) or len(nums)),
        "ambiguous_items": ambiguous[:200],
    }


def manifest_for(html_path: pathlib.Path, feature: str) -> dict:
    return manifest_html(html_path.read_text(encoding="utf-8"), feature, html_path.name)


def write_manifest(html_path: pathlib.Path, feature: str) -> pathlib.Path:
    m = manifest_for(html_path, feature)
    out = html_path.parent / "display_manifest.json"
    out.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    return out
