#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""票据落盘 + 上传（由 sync.py 读取票据后 PUT）。

用法：python3 复核证据/mk_ticket.py <本地文件> <票据json>
票据 json 由 MCP file_upload 返回，这里补 expected_size = 本地真实字节数。
"""
import json
import pathlib
import sys

local = pathlib.Path(sys.argv[1])
dst = pathlib.Path(sys.argv[2])
t = json.loads(pathlib.Path(sys.argv[3]).read_text(encoding="utf-8"))
t["expected_size"] = local.stat().st_size
dst.write_text(json.dumps(t, ensure_ascii=False), encoding="utf-8")
print(f"{dst.name}: expected_size={t['expected_size']}")
