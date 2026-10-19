#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把一次 file_upload 的返回落成 sync.py 能吃的票据文件（v52）。

用法（从 stdin 读 file_upload 的原始 JSON）：

    echo '<json>' | python3 _ticket_save.py 架构论证方案 md 78412

为什么要有这个小工具：
sync.py 读的是 `/tmp/_tdrive_<文档>_<扩展名>.json`，字段名与
`file_upload` 的返回不完全一样（要补 `file_name`、`expected_size`）。
以前是手写 heredoc 拼 JSON——**手工拼 JSON 会拼错，而拼错的票据
要么 403，要么把内容传进一个名字不对的格子**（v50 记录 §8.7 第 3 条）。
"""
from __future__ import annotations

import json
import sys

DOCS = {"架构论证方案", "论证过程记录"}
EXTS = {"md", "html"}


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print(__doc__)
        return 1
    doc, ext, size = argv[1], argv[2], int(argv[3])
    if doc not in DOCS or ext not in EXTS:
        print(f"文档名或扩展名不认识：{doc} / {ext}")
        return 2

    raw = sys.stdin.read()
    # 容忍外层包了一层 {"result": {...}} 或前后有日志行
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end < 0:
        print("stdin 里没有 JSON")
        return 2
    obj = json.loads(raw[start:end + 1])

    for k in ("domain", "path", "headers", "confirm_key", "task_id"):
        if k not in obj:
            print(f"返回里缺字段 {k}，不能生成票据")
            return 3

    ticket = {
        "domain": obj["domain"],
        "path": obj["path"],
        "headers": obj["headers"],
        "expected_size": size,
        "file_name": f"{doc}_v{open('VERSION').read().strip()}.{ext}",
        "confirm_key": obj["confirm_key"],
        "task_id": obj["task_id"],
    }
    out = f"/tmp/_tdrive_{doc}_{ext}.json"
    with open(out, "w", encoding="utf-8") as f:
        json.dump(ticket, f, ensure_ascii=False)
    print(f"已写 {out}：{ticket['file_name']}，{size} 字节")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
