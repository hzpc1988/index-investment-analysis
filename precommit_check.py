#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""提交前强制校验（git hook 的核心逻辑，可独立测试）

五个闸门，任一不过即非零退出，git 拒绝提交：
  ① 版本漂移：内容文件有改动但 VERSION 没升 → 拒
  ② 自检：selfcheck.py 不过 → 拒
  ③ 凭据明文：check_no_secret.py 命中 → 拒（v48 新增）
  ④ 版本一致：selfcheck 已覆盖（VERSION/manifest/方案/记录四方）
  ⑤ 绕过检测：release 类提交必须带版本号，且与 VERSION 一致

设计要点（吸取教训）：
  * 内容文件清单**不手写**，用 git ls-files 动态判定（手写名单必漏）。
  * 「内容」= 所有被跟踪文件，排除版本管理自身（VERSION / CHANGELOG / manifest / 记录表行）。
  * 不做网络请求，纯本地，秒级返回。

用法：
  python3 precommit_check.py
退出码：0 放行 / 1 拒绝
"""
from __future__ import annotations

import pathlib
import re
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent
VERSION_FILE = BASE / "VERSION"

# 版本管理自身：改动它们不要求 bump（它们本来就是被 bump 的对象）
VERSION_ONLY = {
    "VERSION",
    "CHANGELOG.md",
    "manifest.json",
    "论证过程记录.md",
    "架构论证方案.md",
    "架构论证方案.html",
    "论证过程记录.html",
}

# 不参与「内容」判定的路径前缀
EXCLUDE_PREFIX = ("复核证据/", "reports/", "engine/__pycache__/")


def git(*a) -> str:
    r = subprocess.run(["git", *a], cwd=BASE, capture_output=True, text=True)
    return r.stdout


def changed() -> list[str]:
    staged = set(git("diff", "--cached", "--name-only").split("\n"))
    unstaged = set(git("diff", "--name-only").split("\n"))
    untracked = set(git("ls-files", "--others", "--exclude-standard").split("\n"))
    return sorted(x for x in (staged | unstaged | untracked) if x.strip())


def is_content(f: str) -> bool:
    if f in VERSION_ONLY:
        return False
    if f.startswith(EXCLUDE_PREFIX):
        return False
    if f.endswith((".pyc", ".log")):
        return False
    return True


def staged_version_bumped() -> bool:
    """暂存区里的 VERSION 是否与 HEAD 不同（即本次提交升了版本）。"""
    diff = git("diff", "--cached", "--", "VERSION").strip()
    return bool(diff)


def run_selfcheck() -> tuple[bool, str]:
    r = subprocess.run([sys.executable, str(BASE / "selfcheck.py")],
                       cwd=BASE, capture_output=True, text=True)
    return r.returncode == 0, (r.stdout or "") + (r.stderr or "")


def main() -> int:
    files = [f for f in changed() if f]
    content = [f for f in files if is_content(f)]

    print(f"改动 {len(files)} 个文件，其中内容文件 {len(content)} 个")
    for f in content[:20]:
        print(f"  · {f}")

    # ① 版本漂移
    if content and not staged_version_bumped():
        print("\n❌ 拒绝提交：内容文件有改动，但 VERSION 未升版。")
        print("   走唯一入口：python3 release.py \"一句话说明\"")
        return 1

    # ② 自检
    ok, log = run_selfcheck()
    if not ok:
        print("\n❌ 拒绝提交：selfcheck 未通过。")
        print(log)
        return 1

    # ③ 凭据明文（v48 新增）
    # 为什么放在最前面而不是最后：泄漏一旦 push 出去就收不回来。
    # 这道闸门与「版本漂移」同级——都属于「发生即事故」。
    import check_no_secret
    secrets = check_no_secret.check()
    if secrets:
        print("\n❌ 拒绝提交：发现凭据明文。")
        for s in secrets:
            print("   ", s)
        print("   改成从 config.read_token() 或环境变量读；"
              "已泄漏的 token 必须去理杏仁后台作废重发。")
        return 1

    # ⑤ 绕过检测：commit message 若自称 release vN，必须与 VERSION 一致
    # 注意：COMMIT_EDITMSG 是上一次的残留，只在它是「本次」消息时才可信。
    # 判据：该文件修改时间晚于 .git/index（暂存动作）或与之同秒。
    msg_file = BASE / ".git" / "COMMIT_EDITMSG"
    idx = BASE / ".git" / "index"
    if msg_file.exists() and (not idx.exists() or msg_file.stat().st_mtime >= idx.stat().st_mtime - 1):
        msg = msg_file.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"release:\s*v(\d+)", msg)
        if m:
            real = int(VERSION_FILE.read_text(encoding="utf-8").strip())
            if int(m.group(1)) != real:
                print(f"\n❌ 拒绝提交：提交信息写 v{m.group(1)}，VERSION 是 v{real}。")
                return 1

    print("\n✓ 闸门通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
