#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""_shellhook.py —— shell「命令找不到」钩子的判断与转发（v89 恢复）

v78 瘦身时误删了本文件，而 `shellhook.rc` 仍在 `source` 后调用它，并检查
`-x "$ZHISU_HOME/_shellhook.py"` —— 结果是「敲指数词直接跑」功能整体失效，
且 selfcheck 的 shellhook 测试失败（WorkBuddy 实测发现）。

行为（两条红线）：
  · 真命令永远不进钩子（由 shell 的 command_not_found 机制保证，本文件只处理漏进来的词）；
  · 不是指数词 → 返回 127，保持原生 `command not found` 语义，**绝不猜**。
    多义词（如「沪深」）交给 analyze.py 去列候选菜单，不在这里替用户选。
"""
from __future__ import annotations

import os
import sys
import pathlib

BASE = pathlib.Path(__file__).resolve().parent


def main() -> int:
    argv = sys.argv[1:]
    if not argv:
        return 127
    word = argv[0]
    # 带路径的（./x、/usr/bin/x）说明用户明确指某个文件；选项开头也不接管。
    if not word or word.startswith("-") or "/" in word or "\\" in word:
        return 127
    try:
        from triggers import ALL
        if word in ALL:
            target = BASE / "atlas.py"
            if target.is_file():
                os.execv(sys.executable, [sys.executable, str(target), *argv])
            return 127
    except Exception:  # noqa: BLE001
        pass
    try:
        import index_universe as iu
        try:
            iu.get_universe().resolve(word)
        except iu.AmbiguousIndex:
            pass                    # 多义：转给 analyze.py 列候选，不替用户选
    except Exception:               # noqa: BLE001 - 解析失败/清单不可用 → 不接管
        return 127
    target = BASE / "analyze.py"
    if not target.is_file():
        return 127
    # exec 而不是 subprocess：不留中间进程，退出码/信号原样透传。
    os.execv(sys.executable, [sys.executable, str(target), *argv])
    return 127


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
