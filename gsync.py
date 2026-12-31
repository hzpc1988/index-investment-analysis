#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gsync.py —— 用 Gitee 做跨对话版本中枢

解决的事：不同对话、不同机器拿到的是**同一份**最新方案与代码，且坏东西进不了仓库。

用法：
  python3 gsync.py init                  # 首次初始化（git init + 首次提交）
  python3 gsync.py status                # 看本地与远端差多少
  python3 gsync.py commit -m "说明"      # 自检 → 暂存 → 提交
  python3 gsync.py push                  # 自检 → 触发网盘发布 → 提交 → 推送
  python3 gsync.py pull                  # 拉取最新 → 自检 → 提示是否要重新发布
  python3 gsync.py handoff               # 打印交接快照（贴给新对话用）

退出码：
  0  成功
  1  自检未通过（拒绝提交/推送）
  2  git 操作失败
  3  网盘发布未通过（本地已提交，但未推送）

设计约束（写在最前面，避免误期待）：
  * 本脚本**不会**监听文件变化。它只在你显式调用时跑。
  * 远端（Gitee）到本地的方向只能靠 `pull` 触发，没有 webhook 反向驱动。
  * 因此「变更即同步」的真实含义是：**任何一次提交都要过闸门**，而不是无人值守。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import re
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent
MANIFEST = BASE / "manifest.json"

# 需要纳入版本控制的路径（其余如 .sync_state.json、__pycache__ 不入库）
TRACK = [
    "manifest.json",
    "指数投资分析Skill方案.md",
    "论证过程记录.md",
    "sync.py",
    "build_html.py",
    "selfcheck.py",
    "gsync.py",
    "stats/",
    "复核证据/",
]
IGNORE = """__pycache__/
*.pyc
.sync_state.json
/tmp/
*.log
.DS_Store
report*.html
"""


def run(cmd: list[str], check=True, capture=True):
    r = subprocess.run(cmd, cwd=BASE, capture_output=capture, text=True,
                       encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        print(f"  ✗ {' '.join(cmd)}\n{r.stdout}\n{r.stderr}")
        raise SystemExit(2)
    return r


def git(*args, check=True):
    return run(["git", *args], check=check)


def out(*args) -> str:
    return git(*args).stdout.strip()


def has_remote() -> bool:
    r = git("remote", check=False)
    return bool(r.stdout.strip())


# ---------- init ----------
def cmd_init(args):
    if (BASE / ".git").exists():
        print("  已是 git 仓库，跳过 init")
    else:
        git("init", "-b", "main")
        git("config", "user.name", "index-skill-bot")
        git("config", "user.email", "index-skill@local")
        print("  ✓ git init")

    gi = BASE / ".gitignore"
    if not gi.exists():
        gi.write_text(IGNORE, encoding="utf-8")
        print("  ✓ 写入 .gitignore")

    for t in TRACK:
        if (BASE / t).exists():
            git("add", t)
    # 显式排除状态文件
    git("rm", "--cached", "-r", "--ignore-unmatch", ".sync_state.json", check=False)
    r = git("status", "--porcelain", check=False)
    if r.stdout.strip():
        git("commit", "-m", f"chore: 初始化仓库 v{version()}")
        print(f"  ✓ 首次提交 v{version()}")
    else:
        print("  无变更，未提交")

    print("\n下一步：在 Gitee 建**私有**仓库，然后")
    print("  python3 gsync.py remote https://<用户名>:<私人令牌>@gitee.com/<用户名>/<仓库>.git")
    return 0


def cmd_remote(args):
    url = args.url
    if "@" in url and ":" in url.split("@")[0]:
        print("  ⚠️  令牌会写进 .git/config。私有仓库可接受，但请勿在此处用主密码；")
        print("     更稳妥的做法是给仓库单独生成一个只读/可写令牌，用完可吊销。")
    if has_remote():
        git("remote", "set-url", "origin", url)
    else:
        git("remote", "add", "origin", url)
    print("  ✓ 已设置 origin（地址已隐去令牌）")
    print("     " + re.sub(r"//[^@]+@", "//***@", url))
    return 0


# ---------- 闸门 ----------
def gate() -> bool:
    """跑 selfcheck.py。不过就不许提交/推送。"""
    print("── 闸门：自检 ──")
    r = subprocess.run([sys.executable, str(BASE / "selfcheck.py")], cwd=BASE, text=True,
                       encoding="utf-8", errors="replace")
    return r.returncode == 0


def version() -> int:
    try:
        return int(json.loads(MANIFEST.read_text(encoding="utf-8"))["version"])
    except Exception:  # noqa: BLE001
        return 0


# ---------- commit ----------
def cmd_commit(args):
    if not gate():
        print("\n自检未通过，拒绝提交。")
        return 1
    for t in TRACK:
        if (BASE / t).exists():
            git("add", t)
    git("rm", "--cached", "-r", "--ignore-unmatch", ".sync_state.json", check=False)
    if not git("status", "--porcelain").stdout.strip():
        print("  无变更可提交")
        return 0
    msg = args.message or f"docs: v{version()}"
    git("commit", "-m", msg)
    print(f"  ✓ 已提交：{msg}")
    return 0


# ---------- push ----------
def cmd_push(args):
    if not gate():
        print("\n自检未通过，拒绝推送。")
        return 1

    # 1) 先动网盘：网盘失败则本地不留「已推送」的假象
    if not args.skip_publish:
        print("\n── 发布闸门：sync.py（检查 → 构建 → 上传 → 核对）──")
        r = subprocess.run([sys.executable, str(BASE / "sync.py"), "--dry-run"], cwd=BASE)
        if r.returncode != 0:
            print("\n文档闸门未通过，拒绝推送。")
            return 3
        print("  （--dry-run 只到构建；真正上传需先备票据，见 sync.py 头注释）")

    for t in TRACK:
        if (BASE / t).exists():
            git("add", t)
    git("rm", "--cached", "-r", "--ignore-unmatch", ".sync_state.json", check=False)
    if git("status", "--porcelain").stdout.strip():
        git("commit", "-m", f"chore: v{version()} 发布快照")
        print(f"  ✓ 提交 v{version()}")

    if not has_remote():
        print("\n  未配置 origin，仅本地提交。用 gsync.py remote <url> 设置后重试。")
        return 0

    r = git("push", "-u", "origin", "HEAD", check=False)
    if r.returncode != 0:
        print("  ✗ push 失败（常见原因：远端有新提交 → 先 pull；或令牌无写权限）")
        return 2
    print(f"  ✓ 已推送 v{version()} → {out('rev-parse', '--short', 'HEAD')}")
    return 0


# ---------- pull ----------
def cmd_pull(args):
    if not has_remote():
        print("  未配置 origin。用 gsync.py remote <url> 设置。")
        return 2
    print("── 拉取 ──")
    git("fetch", "origin")
    head = out("rev-parse", "HEAD")
    remote = out("rev-parse", "origin/main")
    if head == remote:
        print("  已是最新，无更新")
    else:
        r = git("rebase", "origin/main", check=False)
        if r.returncode != 0:
            print("  ✗ rebase 冲突，需手工处理：git status")
            return 2
        print(f"  ✓ 已更新 {head[:7]} → {remote[:7]}")

    if not gate():
        print("\n自检未通过 —— 拉到的东西是坏的，请勿据此执行分析。")
        return 1

    print("\n提示：若 manifest.version 有变化，本地方案已更新；")
    print("      请重新读取 指数投资分析Skill方案.md 再执行分析（不要用记忆里的旧口径）。")
    return 0


# ---------- handoff ----------
def cmd_handoff(args):
    mf = json.loads(MANIFEST.read_text(encoding="utf-8"))
    head = out("rev-parse", "--short", "HEAD") if (BASE / ".git").exists() else "(无 git)"
    dirty = git("status", "--porcelain", check=False).stdout.strip()
    url = out("remote", "get-url", "origin") if has_remote() else "(未配置)"
    url = re.sub(r"//[^@]+@", "//***@", url)

    print("=" * 64)
    print("交接快照（把整段贴给新对话即可）")
    print("=" * 64)
    print(f"项目：{mf['project']}")
    print(f"方案版本：v{mf['version']}（{mf.get('date', '')}）")
    print(f"提交：{head}{'  ⚠️ 有未提交改动' if dirty else ''}")
    print(f"仓库：{url}")
    print("文档：指数投资分析Skill方案.md / 论证过程记录.md")
    print()
    print("新对话开场必须做的三件事：")
    print("  1. python3 gsync.py pull        # 取最新，别用记忆里的口径")
    print("  2. python3 selfcheck.py         # 确认拉下来的是好的")
    print("  3. 读 指数投资分析Skill方案.md 与 SKILL.md 再动手")
    print()
    print("不变量（代码必须服从，见 manifest.invariants）：")
    for inv in mf["invariants"]:
        print(f"  {inv['id']}  {inv['rule']}   [{inv['ref']}]")
    if mf.get("pending"):
        print()
        print("未完成：")
        for p in mf["pending"]:
            print(f"  - {p}")
    print("=" * 64)
    return 0


def cmd_status(args):
    if not (BASE / ".git").exists():
        print("  尚未 git init")
        return 2
    print(f"  版本：v{version()}")
    print(f"  HEAD：{out('rev-parse', '--short', 'HEAD')}")
    print(f"  分支：{out('rev-parse', '--abbrev-ref', 'HEAD')}")
    remote = out("remote", "get-url", "origin") if has_remote() else "(未配置)"
    print(f"  远端：{re.sub(r'//[^@]+@', '//***@', remote)}")
    st = git("status", "--porcelain", check=False).stdout.strip()
    print("  工作区：" + ("干净" if not st else f"{len(st.splitlines())} 个文件有改动"))
    if st:
        for line in st.splitlines()[:20]:
            print("    " + line)
    return 0


def main():
    ap = argparse.ArgumentParser(description="Gitee 跨对话版本中枢")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init")
    p = sub.add_parser("remote"); p.add_argument("url")
    p = sub.add_parser("commit"); p.add_argument("-m", "--message", default="")
    p = sub.add_parser("push"); p.add_argument("--skip-publish", action="store_true")
    sub.add_parser("pull")
    sub.add_parser("handoff")
    sub.add_parser("status")

    args = ap.parse_args()
    fn = {
        "init": cmd_init, "remote": cmd_remote, "commit": cmd_commit,
        "push": cmd_push, "pull": cmd_pull, "handoff": cmd_handoff, "status": cmd_status,
    }[args.cmd]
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
