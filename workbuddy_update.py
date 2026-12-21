# -*- coding: utf-8 -*-
"""总开关更新步骤：git 仓库优先走 git fetch + 快进，非 git 才走 remote_sync。

remote_sync 直接改工作树、不动 git HEAD；在 git 仓库里会让 preflight A1 报
“本地落后 origin/HEAD”。因此 git 仓库必须用 git 通道把 HEAD、索引、工作树一起对齐。
"""
from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent


def main() -> int:
    if (BASE / ".git").is_dir() and shutil.which("git"):
        for args in (["fetch", "origin", "main"],
                     ["merge", "--ff-only", "FETCH_HEAD"]):
            cp = subprocess.run(["git", "-C", str(BASE), *args],
                                capture_output=True, text=True, encoding="utf-8", errors="replace")
            if cp.returncode != 0:
                sys.stderr.write((cp.stdout or "") + (cp.stderr or ""))
                print(f"✗ git {' '.join(args)} 失败；未对齐，停止", file=sys.stderr)
                return cp.returncode or 1
        print("✓ git 快进对齐 origin/main 完成")
        return 0
    import remote_sync
    return remote_sync.main(["pull", "--ref", "main"])


if __name__ == "__main__":
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
