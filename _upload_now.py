#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 file_upload 的原始返回生成票据 + 立刻 PUT 上传（v52）。

用法：

    python3 _upload_now.py <原始返回json路径> <文档名> <md|html> <字节数>

它做三件事，缺一不可：
  1. 落成 `sync.py` 要的 `/tmp/_tdrive_<doc>_<ext>.json`（补 file_name / expected_size）
  2. 按返回里的 domain+path+headers 发 **一次** PUT
  3. 校验服务端返回 200 且本地字节数与票据一致

⚠️ **一张票据只能 PUT 一次**（E43）。本脚本不做重试——
   重试必然 403，而那个 403 会把人引向「AK 坏了 / 签名过期」的错误方向。
"""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent


def main(argv: list[str]) -> int:
    if len(argv) != 5:
        print(__doc__)
        return 1
    raw_path, doc, ext, size = argv[1], argv[2], argv[3], int(argv[4])
    raw = pathlib.Path(raw_path).read_text(encoding="utf-8")
    s, e = raw.find("{"), raw.rfind("}")
    obj = json.loads(raw[s:e + 1])

    ver = (BASE / "VERSION").read_text(encoding="utf-8").strip()
    name = f"{doc}_v{ver}.{ext}"
    local = BASE / f"{doc}.{ext}"
    if local.stat().st_size != size:
        print(f"✗ 本地 {local.name} 是 {local.stat().st_size} 字节，与传入的 {size} 不符")
        return 2

    ticket = {
        "domain": obj["domain"], "path": obj["path"], "headers": obj["headers"],
        "expected_size": size, "file_name": name,
        "confirm_key": obj["confirm_key"], "task_id": obj["task_id"],
    }
    tp = pathlib.Path(f"/tmp/_tdrive_{doc}_{ext}.json")
    tp.write_text(json.dumps(ticket, ensure_ascii=False), encoding="utf-8")
    print(f"票据 → {tp.name}（{name}，{size} 字节）")

    url = "https://" + obj["domain"] + obj["path"]
    cmd = ["curl", "-sS", "-o", "/tmp/_put_resp.txt", "-w", "%{http_code}",
           "-X", "PUT"]
    for k, v in obj["headers"].items():
        cmd += ["-H", f"{k}: {v}"]
    cmd += ["-T", str(local), url]

    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    code = (r.stdout or "").strip()
    if code != "200":
        body = pathlib.Path("/tmp/_put_resp.txt").read_text(errors="replace")[:300]
        print(f"✗ PUT {code}：{body}")
        return 3
    print(f"✓ PUT 200（{size} 字节）→ 待 confirm_key={obj['confirm_key'][:12]}…")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
