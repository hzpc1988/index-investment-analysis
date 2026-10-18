#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 pending_tickets.json（MCP file_upload 返回的票据集合）落成 sync.py 认的票据文件并上传。

用法：python3 复核证据/put_pending.py pending_tickets.json
"""
import json
import pathlib
import sys

BASE = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from sync import upload_one  # noqa: E402

raw = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
ok_all = True
for name, t in raw.items():
    local = BASE / name
    if not local.exists():
        print(f"✗ {name} 本地不存在")
        ok_all = False
        continue
    t["expected_size"] = local.stat().st_size
    (pathlib.Path("/tmp") / f"_tdrive_{pathlib.Path(name).stem}_{pathlib.Path(name).suffix[1:]}.json").write_text(
        json.dumps(t, ensure_ascii=False), encoding="utf-8")
    ok, msg = upload_one(local, t, t.get("file_name", name))
    print(f"{'OK ' if ok else 'FAIL'} {name} {local.stat().st_size}B {msg}")
    ok_all = ok_all and ok

print(json.dumps({"all_ok": ok_all,
                  "confirm": {n: {"confirm_key": t["confirm_key"], "task_id": t["task_id"],
                                  "file_name": t.get("file_name"), "size": (BASE / n).stat().st_size}
                              for n, t in raw.items() if (BASE / n).exists()}},
                 ensure_ascii=False, indent=2))
sys.exit(0 if ok_all else 1)
