#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""取一张票 → 立刻 PUT → 写票据文件。一次只处理一个文件。

为什么要独立成脚本：签名有有效期（q-key-time 约 2 小时），
        4 张票一次性取完再逐个上传，最后一张可能已过期（v45 就踩过
        `InvalidAccessKeyId`）。所以每次只取一张、立刻用完。

用法：
    python3 _put_one.py <doc> <ext> <domain> <path> <headers_json> <size> <confirm_key> <task_id>
"""
import json
import pathlib
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent


def main() -> int:
    doc, ext, domain, path, headers_json, size, ck, tid = sys.argv[1:9]
    headers = json.loads(headers_json)
    local = BASE / f"{doc}.{ext}"
    assert local.is_file(), f"本地文件不存在：{local}"

    # 票据文件：release.py 约定在 /tmp，且必须含 domain/path/headers 三个字段
    ticket = {
        "domain": domain, "path": path, "headers": headers,
        "expected_size": int(size), "file_name": f"{doc}_v{_ver()}.{ext}",
        "confirm_key": ck, "task_id": tid,
    }
    tp = pathlib.Path("/tmp") / f"_tdrive_{doc}_{ext}.json"
    tp.write_text(json.dumps(ticket, ensure_ascii=False), encoding="utf-8")

    # 按签名声明的 q-header-list 顺序发头，一个都不能少（少一个必 SignatureDoesNotMatch）
    auth = headers.get("Authorization", "")
    declared = []
    for part in auth.split("&"):
        if part.startswith("q-header-list="):
            declared = [h for h in part.split("=", 1)[1].split(";") if h]

    cmd = ["curl", "-sS", "-X", "PUT", "-o", "/tmp/_r.txt", "-w", "%{http_code}"]
    for h in declared:
        if h == "host":
            continue
        real = next((k for k in headers if k.lower() == h.lower()), None)
        if real is None:
            print(f"✗ 签名声明的头 {h} 缺失")
            return 1
        cmd += ["-H", f"{real}: {headers[real]}"]
    for k, v in headers.items():
        if k not in declared:
            cmd += ["-H", f"{k}: {v}"]
    cmd += ["-T", str(local), f"https://{domain}{path}"]

    r = subprocess.run(cmd, capture_output=True, text=True)
    code = (r.stdout or "").strip().split("\n")[-1]
    print(f"{doc}.{ext}: PUT HTTP {code}")
    return 0 if code == "200" else 1


def _ver() -> int:
    return int((BASE / "VERSION").read_text(encoding="utf-8").strip())


if __name__ == "__main__":
    sys.exit(main())
