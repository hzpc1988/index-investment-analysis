#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""敏感文件权限加固（v81）。

背景（02-code P1）：仓库大量用 `path.chmod(0o600)` 保护 token/密钥文件，
但 **Windows 上 chmod 只影响只读位**，实测权限仍是 0o666（其他本机用户可读）。
而用户主力环境正是中文 Windows。

本模块：
  · POSIX：仍用 chmod(mode)；
  · Windows：额外用 `icacls /inheritance:r /grant:r <user>:F` 断开继承、只给当前用户；
  · 任何一步失败都**不抛**（权限加固失败不该让主流程崩），但返回说明供日志/自检。
"""
from __future__ import annotations

import os
import subprocess
import sys


def harden(path, *, mode: int = 0o600) -> str:
    """尽力收紧 `path` 的权限，返回实际采用的方式（`chmod` / `icacls` / `none`）。"""
    path = os.fspath(path)
    used = "none"
    try:
        os.chmod(path, mode)
        used = "chmod"
    except OSError:
        pass
    if os.name == "nt":
        user = os.environ.get("USERNAME", "").strip()
        if user:
            try:
                r = subprocess.run(
                    ["icacls", path, "/inheritance:r", "/grant:r", f"{user}:F"],
                    capture_output=True, text=True, timeout=15,
                    encoding="utf-8", errors="replace")
                if r.returncode == 0:
                    used = "icacls"
            except Exception:  # noqa: BLE001
                pass
    return used


def describe() -> str:
    if os.name == "nt":
        return "Windows：icacls 只授当前用户（chmod 在 Windows 只改只读位）"
    return "POSIX：chmod 600"


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    import sys as _sys
    if len(_sys.argv) < 2:
        print(describe())
        raise SystemExit(0)
    print(harden(_sys.argv[1]), "→", _sys.argv[1])
