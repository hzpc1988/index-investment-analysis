#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批量取票 + 上传 + 落票据（v73 用）。

为什么不用手工拼 JSON：票据里的 `Authorization` 有 282 字符、`x-cos-security-token`
有 1024 字符、还含 6 个 `&`。手工复制粘贴一次就错一次（历史上踩过 E88）。
这里把「file_upload 返回值 → sync.upload_one → 写票据 json」串成一条命令，
人只负责把 MCP 返回的两段（domain / path / headers）喂进来。

用法：
    python3 batch_upload.py <tickets.json>
其中 tickets.json 形如：
    {"架构论证方案_v73.md": {"domain": "...", "path": "...", "headers": {...}}, ...}
"""
import json
import pathlib
import sys

BASE = pathlib.Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import sync  # noqa: E402

#: 远端名 → 本地文件
LOCAL_OF = {
    "架构论证方案_v73.md": "架构论证方案.md",
    "架构论证方案_v73.html": "架构论证方案.html",
    "论证过程记录_v73.md": "论证过程记录.md",
    "论证过程记录_v73.html": "论证过程记录.html",
}


def main() -> int:
    tickets = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
    out = {}
    bad = 0
    for remote, tk in tickets.items():
        local = BASE / LOCAL_OF[remote]
        if not local.is_file():
            print(f"  ✗ {remote}：本地 {local} 不存在")
            bad += 1
            continue
        if int(tk.get("file_size", -1)) != local.stat().st_size:
            print(f"  ✗ {remote}：票据大小 {tk.get('file_size')} ≠ 本地 {local.stat().st_size}")
            bad += 1
            continue
        ok, msg = sync.upload_one(local, tk, remote)
        print(("  ✓ " if ok else "  ✗ ") + remote + "：" + msg)
        if not ok:
            bad += 1
            continue
        # 票据留档：release.py --already-uploaded 要用 expected_size 与 file_name
        out[remote] = {**tk, "expected_size": local.stat().st_size}
    pathlib.Path("/tmp/_tickets_v73.json").write_text(
        json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"\n成功 {len(out)} / 共 {len(tickets)}；票据已写 /tmp/_tickets_v73.json")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
