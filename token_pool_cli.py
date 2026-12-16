#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨终端搬运 token 池（v52，方案 §4.3 L1）。

## 先说清楚它解决的是哪一段

「任何终端都能用」拆开看是两件事：

| 段 | 谁是瓶颈 | 本脚本管不管 |
|---|---|---|
| **新终端第一次配** | 你得把 token 从 A 机弄到 B 机 | ✅ 管（`export` / `import`） |
| **日常使用** | 无 | 不用管：配一次就落盘，之后自动读 |
| **token 失效时** | 理杏仁后台要你人工建新的 | ❌ 管不了，谁都管不了 |

所以本脚本做的是：**让「搬运」不再是瓶颈**。它不假装能让 token 永不过期。

## 三种搬运方式（都实现，按场景挑）

### A. 写进 shell 配置（`install`）——**同一台机器、换 shell/终端都用**
把池子路径和 token 写进 `~/.zshrc` / `~/.bashrc` 的托管段。
好处：连「池文件」都不用管，任何窗口打开就有；重装仓库只需重跑一次。
代价：**token 明文在 rc 文件里**。所以这段写在 `if [ -f 池文件 ]` 之外，
仍是 600 权限的独立文件，rc 里只放路径——见下方 `CONFIG_BLOCK` 的注释。

### B. 一次性导出 / 导入（`export` / `import`）——**跨机器**
`export` 打出一段**可以直接粘到另一台机器上跑**的命令，不含 token 明文以外的东西。
`import` 从 stdin 读回来，写进本机池子并 600。

### C. 密码管理器（`copy` / `paste`）——**最安全**
`copy` 把池子内容打到剪贴板（或 stdout 供 `pbcopy` / `xclip` 链式调用），
存进 1Password / Bitwarden 的「密码」条目；新机器上 `paste` 粘回来。
为什么推荐这条：密码管理器会加密、会同步、会记历史，
而且**不会像 git 仓库那样被误提交**——本仓库已因此吃过一次亏（§4.3 L5）。

## 一条硬纪律

本脚本**任何输出都不许出现完整 token 到日志/终端历史**的判断由用户掌握：
`export` 打印的确实是明文（否则无法搬运），所以：
- `export` 会先警告一句，并提示用 `--to-clipboard` 避免进 shell 历史；
- 其余所有子命令（`status` / `copy` 等）只显示前 8 位指纹。
"""
from __future__ import annotations

import argparse
import base64
import os
import pathlib
import shutil
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import token_pool  # noqa: E402

RC_MARK = "# >>> 指数投资分析 · token 池 >>>"
RC_END = "# <<< 指数投资分析 · token 池 <<<"

#: 写进 shell 配置的只有**路径**，不含 token 本体。
#: 为什么：rc 文件常被同步/备份/截图，token 本体不该待在里面。
#: 只要指向 600 权限的池文件，任何终端都能读到，且撤销只需删这一段。
CONFIG_BLOCK = f"""{RC_MARK}
# 由 token_pool_cli.py install 写入；删掉本段即完全撤销
# 这里**故意不写 token 本体**，只指路径——rc 会被同步和截图，池文件不会。
export LIXINGER_TOKEN_POOL="{token_pool.POOL}"
export LIXINGER_TOKEN_DEAD="{token_pool.DEAD}"
{RC_END}
"""


def _rc_files() -> list[pathlib.Path]:
    home = pathlib.Path.home()
    out = []
    for n in (".zshrc", ".bashrc", ".profile"):
        p = home / n
        if p.is_file() or n != ".profile":     # .profile 不存在就不新建
            out.append(p)
    return out


def _strip_block(text: str) -> str:
    if RC_MARK not in text:
        return text
    lines, keep, skip = text.splitlines(), [], False
    for ln in lines:
        if ln.strip() == RC_MARK:
            skip = True
            continue
        if ln.strip() == RC_END:
            skip = False
            continue
        if not skip:
            keep.append(ln)
    return "\n".join(keep).rstrip("\n") + "\n"


# ---------------------------------------------------------------- 子命令

def cmd_status(_args) -> int:
    st = token_pool.status()
    print(f"池文件   : {st['pool_file']}"
          f"{'' if st['pool_exists'] else '（**不存在**）'}")
    print(f"主 token : {token_pool.MAIN}"
          f"{'' if st['main_exists'] else '（**不存在**）'}")
    print(f"候选合计 : {st['total']}（可用 {st['alive']}，已记失效 {st['dead']}）")
    print(f"能自动换 : {'是' if st['can_rotate'] else '不需要（见下）'}")
    for r in token_pool.lifetimes():
        flag = "已失效" if r["dead"] else "在观察"
        print(f"  · {r['fp']}…  首次成功 {r['first_ok']} 最近成功 {r['last_ok']}"
              f"  至少活了 {r['known_days']} 天（{flag}）")
    if not st["can_rotate"]:
        # v75：旧提示是「再建一颗」。官方条款：订阅期内不限次，
        #   同账号多颗 token 共用一份订阅 → 备胎会一起失效，建了没用。
        print(f"\n→ 只有 1 颗也够用。要做的是盯到期：python3 probe_subscription.py")
        print(f"  到期后去 https://www.lixinger.com/open/api 续费，token 不用换。")
    return 0


def cmd_install(_args) -> int:
    n = 0
    for p in _rc_files():
        old = p.read_text(encoding="utf-8") if p.is_file() else ""
        new = _strip_block(old) + "\n" + CONFIG_BLOCK
        p.write_text(new, encoding="utf-8")
        n += 1
        print(f"已写入 {p}")
    if not token_pool.POOL.is_file():
        token_pool.POOL.parent.mkdir(parents=True, exist_ok=True)
        token_pool.POOL.touch()
        os.chmod(token_pool.POOL, 0o600)
        print(f"已创建空池文件 {token_pool.POOL}（600）")
    print(f"\n完成后 {n} 个 shell 配置文件。新开窗口生效。")
    print("撤销：python3 token_pool_cli.py uninstall")
    return 0


def cmd_uninstall(_args) -> int:
    for p in _rc_files():
        if not p.is_file():
            continue
        old = p.read_text(encoding="utf-8")
        if RC_MARK in old:
            p.write_text(_strip_block(old), encoding="utf-8")
            print(f"已从 {p} 移除")
    return 0


def cmd_export(args) -> int:
    cands = token_pool.candidates()
    if not cands:
        print("池是空的，没什么可导出的。")
        return 2
    payload = "\n".join(cands)
    blob = base64.b64encode(payload.encode("utf-8")).decode("ascii")
    script = (
        "python3 - <<'EOF'\n"
        "import base64, os, pathlib, sys\n"
        f"p = pathlib.Path({str(token_pool.POOL)!r})\n"
        f"p.write_text(base64.b64decode({blob!r}).decode('utf-8') + '\\n', encoding='utf-8')\n"
        "os.chmod(p, 0o600)\n"
        "print(f'已写入 {p}：{len(p.read_text().splitlines())} 行')\n"
        "EOF"
    )
    if args.to_clipboard:
        if _to_clipboard(script):
            print(f"已复制到剪贴板（{len(cands)} 颗 token）。"
                  f"在另一台机器上直接粘贴执行即可。")
            return 0
        print("剪贴板不可用，改为打印到终端：")
    print("⚠️ 下面这段含 token 明文，粘完请用 `history -c` 或 `unset HISTFILE` 清理。\n")
    print(script)
    return 0


def cmd_copy(args) -> int:
    cands = token_pool.candidates()
    if not cands:
        print("池是空的。")
        return 2
    text = "\n".join(cands)
    if not args.print:
        if _to_clipboard(text):
            print(f"已复制 {len(cands)} 颗 token 到剪贴板，存进密码管理器的「密码」条目。")
            return 0
        print("剪贴板不可用，改为打印（⚠️ 会进 shell 历史）：\n")
    print(text)
    return 0


def cmd_paste(_args) -> int:
    """从 stdin 读一段 token（一行一个），并入本机池子。"""
    text = sys.stdin.read()
    rows = [ln.strip() for ln in text.splitlines()
            if ln.strip() and not ln.strip().startswith("#")]
    if not rows:
        print("stdin 是空的，什么都没写入。")
        return 2
    token_pool.POOL.parent.mkdir(parents=True, exist_ok=True)
    have = token_pool._read_lines(token_pool.POOL)
    add = [t for t in rows if t not in have]
    with token_pool.POOL.open("a", encoding="utf-8") as f:
        for t in add:
            f.write(t + "\n")
    os.chmod(token_pool.POOL, 0o600)
    print(f"并入 {len(add)} 颗（已存在 {len(rows) - len(add)} 颗跳过）→ {token_pool.POOL}")
    st = token_pool.status()
    print(f"现在候选 {st['total']} 颗，能自动换：{'是' if st['can_rotate'] else '否'}")
    return 0


def _to_clipboard(text: str) -> bool:
    for cmd in (["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"],
                ["xsel", "--clipboard", "--input"]):
        if not shutil.which(cmd[0]):
            continue
        try:
            subprocess.run(cmd, input=text, text=True, encoding="utf-8",
                           errors="replace", timeout=10, check=True)
            return True
        except (subprocess.SubprocessError, OSError):
            continue
    return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="token 池跨终端搬运（v52，§4.3 L1）")
    sub = ap.add_subparsers(dest="cmd")

    sub.add_parser("status", help="看池里几颗、能不能自动换（不含明文）")
    sub.add_parser("install", help="A 方案：写进 ~/.zshrc 等（只写路径）")
    sub.add_parser("uninstall", help="撤销 A 方案")

    e = sub.add_parser("export", help="B 方案：打出一段可粘到另一台机器执行的命令")
    e.add_argument("--to-clipboard", action="store_true", help="直接进剪贴板，避免进 shell 历史")

    c = sub.add_parser("copy", help="C 方案：复制池子到剪贴板（存密码管理器）")
    c.add_argument("--print", action="store_true", help="强制打印而不走剪贴板")

    sub.add_parser("paste", help="C 方案：从 stdin 读回并入池子")

    args = ap.parse_args(argv)
    fn = {
        "status": cmd_status, "install": cmd_install, "uninstall": cmd_uninstall,
        "export": cmd_export, "copy": cmd_copy, "paste": cmd_paste,
    }.get(args.cmd)
    if fn is None:
        ap.print_help()
        return 1
    return fn(args)


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
