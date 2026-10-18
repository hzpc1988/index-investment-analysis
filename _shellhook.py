#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""shell 钩子：**敲什么词都直接跑分析**，不加 `zhisu`、不加 `./`。

用户的抱怨：“我不想输入 zhisu 这 5 个字母。” 这不是挑刺，是常识——
工具应该迁就人的说法，而不是让人背命令名。

做法：zsh/bash 在没有这个命令时会调用 `command_not_found_handler` /
`command_not_found_handle`。原来那里只打印 `command not found`，
现在先问一句“这像不像一个指数？”，像就去分析；不像再老老实实报没找到。

⚠️ 两条红线，破了就是灾难：

  ① **绝不能抢掉真命令**。这个函数**只在命令找不到时**才被调用，
     所以 `ls` `git` `cd` 永远不会经过我们。这是选这个机制的唯一原因。
  ② **绝不能猜**。词里没有一个指数名，就不接管，原样报错。
     用户打 `gti status`（git 打错）时，我们要让它照常报错，
     而不是拿“gti”去分析出一个荒唐结果。

退出码：非指数词返回 127（shell 的「命令未找到」），保持原生语义。
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys

#: 仓库位置。本脚本与 analyze.py 同在根目录；换位置用 ZHISU_HOME 指过去。
BASE = pathlib.Path(os.environ.get("ZHISU_HOME") or pathlib.Path(__file__).resolve().parent)
ANALYZE = BASE / "analyze.py"


def _looks_like_index(word: str) -> bool:
    """这个词像不像指数名/代码？

    只做**保守判断**：能唯一解析、或多义（能匹配到多个）都算「像」——
    多义交给 analyze.py 去列候选，那是它的事。
    完全匹配不到（比如 `gti`、`ll`、`python3`）就不接管。
    """
    try:
        sys.path.insert(0, str(BASE))
        import index_universe as iu
    except Exception:                                   # noqa: BLE001
        return False

    try:
        uni = iu.get_universe()
    except Exception:                                   # noqa: BLE001
        return False

    try:
        uni.resolve(word)
        return True
    except iu.AmbiguousIndex:
        return True                                     # 多义 → 交给它列候选
    except Exception:                                   # noqa: BLE001
        return False                                    # 压根不认识 → 不接管


def main() -> int:
    argv = sys.argv[1:]
    if not argv:
        return 127

    # 第一个参数是「被当成命令的那个词」；后面的是用户跟着打的参数。
    word, rest = argv[0], argv[1:]

    # 带路径分隔符的（`./x`、`/usr/bin/x`）说明用户明确指某个文件，
    # 解析失败就是解析失败，不该被我们接管。
    if "/" in word:
        return 127

    if not _looks_like_index(word):
        return 127                                      # 不是指数 → 原样报「未找到」

    if not ANALYZE.is_file():
        sys.stderr.write(f"❌ 找不到分析程序：{ANALYZE}\n")
        return 127

    # 直接替换进程：退出码、Ctrl-C 都原样透传，不留中间层
    os.execv(sys.executable, [sys.executable, str(ANALYZE), word, *rest])
    return 127                                          # 不会执行到


if __name__ == "__main__":
    sys.exit(main())
