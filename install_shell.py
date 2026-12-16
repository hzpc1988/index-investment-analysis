#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把「敲指数词直接跑」挂到 shell 上。**幂等，跑多少遍都行。**

为什么要有这个脚本：仓库能管自己的文件，管不了 `~/.zshrc`。
但 `.zshrc` 里只要一行 `source <repo>/shellhook.zsh`，之后仓库怎么改都不用再碰它。
所以这是「一次性配置」，不是「每次安装」——重装仓库、换机器都只需跑一次。

也会顺手把仓库目录加进 PATH（`zhisu` 仍可作备用写法），以及放一条软链，
让不走 shell 配置的自动化调用（cron、脚本、AI 工具）也能用。
"""
from __future__ import annotations

import os
import pathlib
import sys

BASE = pathlib.Path(__file__).resolve().parent
MARK = "# >>> 指数投资分析 · 敲指数词直接跑 >>>"
END = "# <<< 指数投资分析 <<<"

BLOCK = f"""{MARK}
# 由 install_shell.py 写入；删除本段即完全撤销
# 本段**只做一件事**：让「敲指数词直接跑」的钩子生效。
# 刻意不把仓库目录塞进 PATH——那会让 run.py / analyze.py / precompute.py
# 等内部模块在终端里也变成「命令」，敲 `report` 可能撞上本仓库的 report.py，
# 这是典型的抢命令，与本功能初衷相反。备用写法 zhisu 走软链，不靠 PATH。
export ZHISU_HOME="${{ZHISU_HOME:-{BASE}}}"
[ -f "$ZHISU_HOME/shellhook.rc" ] && source "$ZHISU_HOME/shellhook.rc"
{END}
"""


def patch(rc: pathlib.Path, kind: str) -> str:
    """在 rc 文件里替换/追加本项目的配置段。返回动作描述。

    `kind` 只影响提示文案；实际 source 的是 `shellhook.rc`（zsh/bash 语法兼容的那份），
    它自己判断当前是哪个 shell 再挂对应的钩子函数名。
    """
    old = rc.read_text(encoding="utf-8") if rc.is_file() else ""
    block = BLOCK
    if MARK in old and END in old:
        # 已存在：整段换掉（内容可能因仓库搬家而变）
        head = old[: old.index(MARK)]
        tail = old[old.index(END) + len(END):]
        new = head + block + tail
        action = "已更新"
    else:
        sep = "" if old.endswith("\n") or not old else "\n"
        new = old + sep + "\n" + block
        action = "已写入"
    rc.write_text(new, encoding="utf-8")
    return f"{action} {rc}"


def main() -> int:
    targets = []
    for name, kind in ((".zshrc", "zsh"), (".bashrc", "bash")):
        p = pathlib.Path.home() / name
        # 不存在就建：用户可能只用其中一种 shell，建空文件无害
        targets.append((p, kind))

    print(f"仓库：{BASE}")
    for p, kind in targets:
        print("  " + patch(p, kind))

    # 软链：给不走 shell 配置的调用方（脚本、cron、AI 工具）兜底。
    # 只是指针，不是副本——改仓库立即生效。
    for d in ("/usr/local/bin", str(pathlib.Path.home() / ".local/bin")):
        dd = pathlib.Path(d)
        try:
            dd.mkdir(parents=True, exist_ok=True)
            link = dd / "zhisu"
            if link.is_symlink() or link.exists():
                link.unlink()
            link.symlink_to(BASE / "zhisu")
            print(f"  已链接 {link} → {BASE / 'zhisu'}")
        except Exception as e:                          # noqa: BLE001
            print(f"  ⚠️ 跳过 {dd/'zhisu'}：{e}")

    print("\n完成。**新开一个终端**（或 `source ~/.zshrc`）之后：")
    print("    上证50            ← 直接这么打就行")
    print("    000016            ← 代码也行")
    print("    hs300             ← 简称也行")
    print("    gti status        ← 打错的真命令照常报错，不会被瞎解释")
    return 0


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
