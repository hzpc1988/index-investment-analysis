#!/usr/bin/env python3
"""网盘上传助手：调 tdrive.file_upload 拿票 → curl PUT → 校验 HTTP 200 才允许 complete。

用法（由 Agent 在拿到 file_upload 返回的 JSON 后调用）：
    python3 tdrive_put.py <payload.json> <local_file>

payload.json = file_upload 的原始返回。
退出码 0 表示 HTTP 200，可以调 file_upload_complete；非 0 表示失败，不要 complete。
"""
import json
import os
import subprocess
import sys

# 这些头在签名范围（q-header-list）内，一个都不能省，否则 SignatureDoesNotMatch
REQUIRED = ("Authorization",)


def main():
    if len(sys.argv) < 3:
        sys.exit("用法: tdrive_put.py <payload.json> <local_file>")
    payload = json.load(open(sys.argv[1], encoding="utf-8"))
    local = sys.argv[2]

    url = "https://" + payload["domain"] + payload["path"]
    headers = payload["headers"]

    missing = [h for h in REQUIRED if h not in headers]
    if missing:
        sys.exit(f"缺少必需头: {missing}")
    # 签名里声明了哪些头，就必须都发出去
    auth = headers["Authorization"]
    for part in auth.split("&"):
        if part.startswith("q-header-list="):
            declared = [h for h in part.split("=", 1)[1].split(";") if h]
            for h in declared:
                if h == "host":
                    continue
                real = next((k for k in headers if k.lower() == h.lower()), None)
                if real is None:
                    sys.exit(f"签名声明的头 {h} 在 headers 里找不到 → 必然 SignatureDoesNotMatch")

    cmd = ["curl", "-sS", "-X", "PUT", "-o", "/tmp/_tdrive_resp.txt", "-w", "%{http_code}"]
    for k, v in headers.items():
        cmd += ["-H", f"{k}: {v}"]
    if "Content-Type" in headers:
        cmd += ["-H", f"Content-Type: {headers['Content-Type']}"]
    cmd += ["-T", os.path.abspath(local), url]

    env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
    r = subprocess.run(cmd, capture_output=True, text=True, env=env)
    code = (r.stdout or "").strip().split("\n")[-1]
    body = open("/tmp/_tdrive_resp.txt", encoding="utf-8", errors="replace").read()[:400]

    print(f"HTTP {code}")
    if code != "200":
        print(body)
        sys.exit(1)
    print("OK，可调 file_upload_complete")
    print("confirm_key =", payload["confirm_key"])
    print("task_id     =", payload["task_id"])


if __name__ == "__main__":
    main()
