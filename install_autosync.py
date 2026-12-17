#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""install_autosync.py —— 进 shell 自动 `git pull` 对齐真源（v60，借鉴 analysis-engine）。

**为什么需要它**（这是「任意终端都能跑最新版」缺的最后一环）：

  `bootstrap.py` 解决的是「第一次到手」，`zhisu --sync` 解决的是「我想主动对齐」。
  两者都要求**有人记得敲**。而真实的失败是这样的：

  · 用户在 A 机器上跑，拿到的是 v55；
  · 我在 B 机器上把仓库推到 v60；
  · 用户回到 A 机器，什么都不敲，于是继续跑 v55 —— 而且**看不出任何异常**，
    所有报告都正常生成，只是代码是旧的。

  v59 那次「新终端克隆下来是 v55」就是这么来的：远端确实落后，但即便远端追上了，
  本地副本也不会自己更新。**「最新版本」不是靠人记得拉，只能靠自动。**

**借鉴来源**：`gitee.com/rising-of-the-dragon/analysis-engine` 的
`install_autosync.py`（绩优成长股票深度分析引擎）。它的两个设计我原样保留：

  ① **只在工作区干净时才 pull**——绝不用自动行为覆盖用户未提交的改动；
  ② **跳过/失败必须留痕**——原作者踩过的坑是「脏工作区时静默 return 0」，
     于是自愈机制主动停摆而人零感知。这条与我的 L10f「静默的成功不算成功」
     是同一条教训，所以日志一定要写。

**与参照项目的差异**（不照抄的地方，说明理由）：

  · 它挂 `~/.zshrc.d/`（依赖 zsh 的目录加载约定）。我的用户可能用 bash，
    且 `install_shell.py` 已经负责写 rc 文件——这里复用同一套 rc 定位，
    不另造一套加载机制。
  · 它的仓库路径写死在钩子正文里（`/root/analysis-engine`）。我改为
    **部署时把真实路径写进钩子**，换机器重跑一次即可，避免路径不存在时静默失效。

用法：
  python3 install_autosync.py            # 部署（幂等）
  python3 install_autosync.py --verify   # 只校验是否已部署
  python3 install_autosync.py --uninstall

退出码：0 成功/已就绪，1 失败。
"""
from __future__ import annotations

import argparse
import os
import pathlib
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent
MARK_BEGIN = "# >>> index-investment-analysis autosync >>>"
MARK_END = "# <<< index-investment-analysis autosync <<<"

#: 钩子正文。`{repo}` 由部署时填入真实绝对路径。
HOOK_BODY = """\
{MARK_BEGIN}
# 进入 shell 时后台静默把技能仓库对齐到最新版（由 install_autosync.py 生成，勿手改）。
#
# 三条硬约束，任何一条被违反都请直接删掉本段：
#   1. **只在工作区干净时 pull**：有未提交改动就跳过，绝不覆盖你的修改；
#   2. **跳过与失败都写日志**：静默停摆比报错更危险（改了却不生效，且看不出）；
#   3. **后台执行、绝不阻塞**：shell 启动不该等网络。
__zhisu_autosync() {{
  local repo="{repo}"
  local log="$repo/.autosync.log"
  [ -d "$repo/.git" ] || return 0
  (
    cd "$repo" 2>/dev/null || exit 0
    ts="$(date '+%Y-%m-%d %H:%M:%S')"
    if [ -n "$(git status --porcelain 2>/dev/null)" ]; then
      echo "$ts SKIP 工作区有未提交改动，未执行 pull" >>"$log" 2>&1
      exit 0
    fi
    before="$(git rev-parse --short HEAD 2>/dev/null)"
    if git pull --rebase --autostash --quiet >/dev/null 2>&1; then
      after="$(git rev-parse --short HEAD 2>/dev/null)"
      if [ "$before" != "$after" ]; then
        echo "$ts OK 已对齐 $before -> $after" >>"$log" 2>&1
      fi
    else
      echo "$ts FAIL pull 失败（离线或需认证），仍在使用 $before" >>"$log" 2>&1
    fi
  ) >/dev/null 2>&1 &
}}
__zhisu_autosync
{MARK_END}
"""


def rc_files() -> list[pathlib.Path]:
    """定位要写入的 shell rc 文件。

    **不猜用户用哪个 shell**：zsh 和 bash 各写一份，存在哪份写哪份；
    两份都不存在时新建 `.profile`（POSIX 兜底）。
    """
    home = pathlib.Path.home()
    out = []
    for name in (".zshrc", ".bashrc"):
        p = home / name
        if p.is_file():
            out.append(p)
    if not out:
        out.append(home / ".profile")
    return out


def _body() -> str:
    return HOOK_BODY.format(MARK_BEGIN=MARK_BEGIN, MARK_END=MARK_END, repo=BASE)


def _strip(text: str) -> str:
    """去掉已有的本工具段落（用于幂等重写/卸载）。"""
    if MARK_BEGIN not in text:
        return text
    out, skipping = [], False
    for ln in text.splitlines(keepends=True):
        if MARK_BEGIN in ln:
            skipping = True
        if not skipping:
            out.append(ln)
        if MARK_END in ln:
            skipping = False
    return "".join(out)


def install() -> int:
    body = _body()
    for rc in rc_files():
        old = rc.read_text(encoding="utf-8", errors="replace") if rc.is_file() else ""
        new = _strip(old).rstrip("\n") + "\n\n" + body
        rc.write_text(new, encoding="utf-8")
        print(f"  ✓ 已写入 {rc}")
    print(f"\n  仓库：{BASE}")
    print("  生效方式：新开一个终端（或 `source` 上面那个 rc 文件）。")
    print(f"  日志：{BASE / '.autosync.log'}（只在「有更新 / 跳过 / 失败」时写，正常无事不写）")
    return 0


def verify() -> int:
    ok = True
    for rc in rc_files():
        if not rc.is_file():
            print(f"  ✗ {rc} 不存在")
            ok = False
            continue
        text = rc.read_text(encoding="utf-8", errors="replace")
        if MARK_BEGIN in text and f'repo="{BASE}"' in text:
            print(f"  ✓ {rc} 已部署，且指向 {BASE}")
        elif MARK_BEGIN in text:
            # 段落存在但指向别的仓库——这正是「换了机器没重跑」的典型症状
            print(f"  ✗ {rc} 有段落但仓库路径不是 {BASE}（换机器后没重跑本脚本）")
            ok = False
        else:
            print(f"  ✗ {rc} 未部署")
            ok = False
    return 0 if ok else 1


def uninstall() -> int:
    for rc in rc_files():
        if not rc.is_file():
            continue
        text = rc.read_text(encoding="utf-8", errors="replace")
        if MARK_BEGIN in text:
            rc.write_text(_strip(text), encoding="utf-8")
            print(f"  ✓ 已从 {rc} 移除")
        else:
            print(f"  · {rc} 本来就没有本工具段落")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--verify", action="store_true", help="只校验，不落盘")
    ap.add_argument("--uninstall", action="store_true", help="卸载")
    a = ap.parse_args()
    if a.verify:
        return verify()
    if a.uninstall:
        return uninstall()
    return install()


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
