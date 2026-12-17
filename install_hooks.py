#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一键部署 git hooks（让「提交前强制校验」跨终端复制）

背景：`.git/hooks/` 不随仓库提交（git 安全设计），hook 只在本机生效。
换设备/新克隆后之前的 hook 就丢了，强制变成裸奔。本脚本把部署自动化：
  * 首选 `core.hooksPath` 指向仓库内 `githooks/`（随仓库跟踪，克隆即带）
  * 兜底把 `githooks/*` 拷进 `.git/hooks/`（兼容不支持 hooksPath 的旧 git）

用法：
  python3 install_hooks.py            # 部署（幂等）
  python3 install_hooks.py --verify   # 只校验
  python3 install_hooks.py --uninstall

退出码：0 就绪 / 1 失败
"""
from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent
SRC = BASE / "githooks"
HOOKS = ("pre-commit", "pre-push")


def git(*a) -> tuple[int, str]:
    r = subprocess.run(["git", *a], cwd=BASE, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return r.returncode, (r.stdout or "").strip()


def verify() -> tuple[bool, str]:
    rc, hp = git("config", "--get", "core.hooksPath")
    if rc == 0 and hp:
        target = pathlib.Path(hp)
        if not target.is_absolute():
            target = BASE / hp
        if target.is_dir() and all((target / h).is_file() for h in HOOKS):
            return True, f"core.hooksPath={hp}（随仓库跟踪）"
    gh = BASE / ".git" / "hooks"
    if gh.is_dir() and all((gh / h).is_file() for h in HOOKS):
        return True, ".git/hooks 已拷贝"
    return False, "未部署"


def install() -> int:
    if not SRC.is_dir():
        print(f"  ✗ {SRC} 不存在")
        return 1
    for h in HOOKS:
        p = SRC / h
        if p.exists():
            os.chmod(p, 0o755)
    rc, _ = git("config", "core.hooksPath", "githooks")
    if rc == 0:
        print("  ✓ core.hooksPath = githooks")
    else:
        gh = BASE / ".git" / "hooks"
        gh.mkdir(parents=True, exist_ok=True)
        for h in HOOKS:
            shutil.copy2(SRC / h, gh / h)
            os.chmod(gh / h, 0o755)
        print("  ✓ 已拷贝到 .git/hooks")
    ok, msg = verify()
    print(f"  {'✓' if ok else '✗'} {msg}")
    return 0 if ok else 1


def uninstall() -> int:
    git("config", "--unset", "core.hooksPath")
    print("  ✓ 已取消 core.hooksPath")
    return 0


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    if "--uninstall" in sys.argv:
        sys.exit(uninstall())
    if "--verify" in sys.argv:
        ok, msg = verify()
        print(f"  {'✓' if ok else '✗'} {msg}")
        sys.exit(0 if ok else 1)
    sys.exit(install())
