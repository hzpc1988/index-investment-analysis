# -*- coding: utf-8 -*-
"""计算用于缓存的“逻辑指纹”：忽略大段 HTML/CSS/JS 字符串，保留函数/数值逻辑。

目的：只改颜色、hover、模板等视觉字符串时，不复用旧数据缓存失效。
"""
from __future__ import annotations

import ast
import hashlib
import pathlib


class _Clean(ast.NodeTransformer):
    def visit_Constant(self, node: ast.Constant):
        v = node.value
        if isinstance(v, str):
            # CSS/HTML/JS 都是长字符串或含标签；短逻辑标记保留
            if len(v) > 40 or "<" in v or "{" in v or "function" in v:
                return ast.Constant(value="")
        return node


def logic_hash_text(text: str) -> str:
    tree = ast.parse(text)
    tree = _Clean().visit(tree)
    ast.fix_missing_locations(tree)
    return hashlib.sha256(ast.dump(tree, include_attributes=False).encode("utf-8")).hexdigest()


def logic_hash_file(path: pathlib.Path) -> str:
    return logic_hash_text(path.read_text(encoding="utf-8"))
