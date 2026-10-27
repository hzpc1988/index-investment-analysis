#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pdf_text.py —— 纯标准库 PDF 文本提取（v128）

只做一件事：从官方指数事实表 PDF 中提取可读文本，供编制方案字段解析。
不依赖 pypdf/pdfminer；支持 FlateDecode、Type0 ToUnicode 字体、Form XObject。

设计边界：这是事实表字段抽取的**最小实现**，不是通用 PDF 阅读器。
遇到无法识别的字体/编码返回空串，调用方保留“—”并披露，不猜。
"""
from __future__ import annotations

import re
import zlib


def _objects(pdf: bytes) -> dict[int, tuple[bytes, bytes | None]]:
    out: dict[int, tuple[bytes, bytes | None]] = {}
    for m in re.finditer(rb"(\d+)\s+0\s+obj\b", pdf):
        num = int(m.group(1))
        start = m.end()
        end = pdf.find(b"endobj", start)
        if end < 0:
            continue
        body = pdf[start:end]
        sm = re.search(rb"stream\r?\n", body)
        stream = None
        head = body
        if sm:
            head = body[:sm.start()]
            raw = body[sm.end():]
            raw = raw.rsplit(b"endstream", 1)[0].rstrip(b"\r\n")
            if b"FlateDecode" in head:
                try:
                    raw = zlib.decompress(raw)
                except Exception:  # noqa: BLE001
                    raw = b""
            stream = raw
        out[num] = (head, stream)
    return out


def _cmap(data: bytes) -> dict[int, str]:
    text = data.decode("latin1", "replace")
    mp: dict[int, str] = {}
    for block in re.findall(r"beginbfchar(.*?)endbfchar", text, re.S):
        for a, b in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
            try:
                mp[int(a, 16)] = bytes.fromhex(b).decode("utf-16-be", "replace")
            except Exception:  # noqa: BLE001
                pass
    for block in re.findall(r"beginbfrange(.*?)endbfrange", text, re.S):
        for a, b, c in re.findall(
                r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
            lo, hi, base = int(a, 16), int(b, 16), int(c, 16)
            for code in range(lo, hi + 1):
                try:
                    mp[code] = chr(base + code - lo)
                except Exception:  # noqa: BLE001
                    pass
    return mp


def _font_maps(objs: dict[int, tuple[bytes, bytes | None]]) -> dict[int, dict[int, str]]:
    out = {}
    for num, (head, _) in objs.items():
        m = re.search(rb"/ToUnicode\s+(\d+)\s+0\s+R", head)
        if m:
            ref = int(m.group(1))
            if ref in objs and objs[ref][1]:
                out[num] = _cmap(objs[ref][1])
    return out


def _font_dict(head: bytes) -> dict[str, int]:
    m = re.search(rb"/Font\s*<<(.*?)>>", head, re.S)
    if not m:
        return {}
    return {name.decode(): int(num) for name, num in
            re.findall(rb"/(\w+)\s+(\d+)\s+0\s+R", m.group(1))}


def _hex_text(hx: str, mp: dict[int, str]) -> str:
    if not mp:
        # 无 ToUnicode：按单字节 ASCII 处理（少数事实表）
        try:
            return bytes.fromhex(hx).decode("latin1", "replace")
        except ValueError:
            return ""
    out = []
    for i in range(0, len(hx) - 1, 2):
        code = int(hx[i:i + 2], 16)
        out.append(mp.get(code, ""))
    if "".join(out):
        return "".join(out)
    # Identity-H 的双字节编码
    out = []
    for i in range(0, len(hx) - 3, 4):
        code = int(hx[i:i + 4], 16)
        out.append(mp.get(code, ""))
    return "".join(out)


def _unescape_literal(s: str) -> str:
    return (s.replace("\\(", "(").replace("\\)", ")")
            .replace("\\\\", "\\").replace("\\n", " ").replace("\\r", " "))


def _content_text(data: bytes, fonts: dict[str, int],
                  toc: dict[int, dict[int, str]]) -> str:
    text = data.decode("latin1", "replace")
    cur: str | None = None
    out: list[str] = []
    token = re.compile(
        r"/(\w+)\s+[\d.]+\s+Tf|<([0-9A-Fa-f]+)>\s*Tj|\(((?:\\.|[^()])*)\)\s*Tj"
        r"|\[(.*?)\]\s*TJ|(-?[\d.]+)\s+(-?[\d.]+)\s+(?:Td|TD)|T\*|ET", re.S)
    for m in token.finditer(text):
        tok = m.group(0)
        if tok.endswith("Tf"):
            cur = m.group(1)
        elif m.group(2):
            out.append(_hex_text(m.group(2), toc.get(fonts.get(cur or "", -1), {})))
        elif m.group(3) is not None:
            out.append(_unescape_literal(m.group(3)))
        elif m.group(4):
            for hx in re.findall(r"<([0-9A-Fa-f]+)>", m.group(4)):
                out.append(_hex_text(hx, toc.get(fonts.get(cur or "", -1), {})))
            for lit in re.findall(r"\(((?:\\.|[^()])*)\)", m.group(4)):
                out.append(_unescape_literal(lit))
        else:
            out.append(" ")
    return "".join(out)


def extract_text(pdf: bytes) -> str:
    objs = _objects(pdf)
    if not objs:
        return ""
    toc = _font_maps(objs)
    chunks: list[str] = []
    # 页面直接内容
    for num, (head, _) in objs.items():
        if b"/Type/Page" not in head or b"/Type/Pages" in head:
            continue
        fonts = _font_dict(head)
        m = re.search(rb"/Contents\s+(\d+)\s+0\s+R", head)
        if m and int(m.group(1)) in objs and objs[int(m.group(1))][1]:
            chunks.append(_content_text(objs[int(m.group(1))][1], fonts, toc))
    # Form XObject（HSI 事实表把正文放在 Form 里）
    for num, (head, stream) in objs.items():
        if b"/Subtype/Form" not in head or not stream:
            continue
        fonts = _font_dict(head)
        chunks.append(_content_text(stream, fonts, toc))
    # 兜底：直接含 BT/Tj 的流
    if not "".join(chunks).strip():
        for num, (head, stream) in objs.items():
            if stream and b"BT" in stream and (b"Tj" in stream or b"TJ" in stream):
                chunks.append(_content_text(stream, _font_dict(head), toc))
    return re.sub(r"\s+", " ", " ".join(chunks)).strip()
