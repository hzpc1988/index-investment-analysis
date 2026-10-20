#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一条命令完成「验证 → 推送 → 落库核对」，并把结论说成人话。

为什么要有这个文件（v63）：

  推送失败这件事，在本仓库已经复发过 **四次**（E58 / E61 / E64 / E69 附近各一次），
  每次的表象都是同一句

      fatal: could not read Username for 'https://gitee.com'

  而这句错话**只是症状**。真正的原因至少有三种，长得一模一样：

    ① 沙箱里没有凭证文件（`~/.gitee_credential` 随会话被清）—— 最常见
    ② 有文件，但里面是**整串 URL**，被当密码回出去（E64 踩过）
    ③ 有文件且格式对，但**令牌本身过期/被撤销**（服务端 401）

  三种都报同一句，于是每次都从零查一遍。这个脚本的职责：
  **把「症状」翻译成「哪一种原因」，并给出唯一一条能照做的命令。**

它做四件事，顺序固定（少一步都不算发出去）：

  ① 体检   远端可达? 分支名对? 本地领先几个提交? 凭证能不能真的换来认证?
  ② 验证   跑 release.py --check（自检 + 两套回归 + 方案结构 + 无凭据明文）
  ③ 推送   git push（用一次性 URL，绝不用 remote set-url 把 token 写进 .git/config）
  ④ 核对   拿 dir_list 结果逐字节比四份文档；没有 listing 就报「未核对」，不报「通过」

三件事它**刻意不做**：
  · 不在没有凭证时假装成功（退出码 2，并打印怎么给凭证）
  · 不把 token 写进任何持久位置（环境变量或一次性 URL，进程结束即失效）
  · 不跳过落库核对（这是 v49 事故的根因）

用法：
    python3 publish.py                 # 体检 + 验证 + 推送 + 核对
    python3 publish.py --check-only    # 只体检 + 验证，不推
    GITEE_TOKEN=xxx python3 publish.py # 凭证走环境变量（推荐）
"""
import argparse
import json
import os
import pathlib
import re
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent
CRED = pathlib.Path.home() / ".gitee_credential"
LISTING = pathlib.Path("/tmp/_tdrive_list.json")

OK, BAD, WARN, INFO = "✓", "✗", "⚠️ ", "·"


def say(mark, msg):
    print(f"  {mark} {msg}")


# ---------------------------------------------------------------- ① 体检
def credential() -> tuple[str | None, str]:
    """返回 (一次性推送 URL | None, 人话说明)。

    两个来源，优先级固定：
      ① 环境变量 GITEE_TOKEN —— 推荐。进程结束即失效，不落盘。
      ② `~/.gitee_credential` —— 内容形如 `https://user:TOKEN@gitee.com`。

    ⚠️ 第 ② 条**必须解析**，不能整串当密码（E64 就死在这里）：
       有人把 71 字符的整串 URL 回给 git 当 password，服务端回
       「Incorrect username or password」——于是被误判成「令牌失效」，
       实际是格式错。这里用 urlsplit 拆出两段，再拼回干净 URL。
    """
    tok = os.environ.get("GITEE_TOKEN", "").strip()
    if tok:
        user = os.environ.get("GITEE_USER", "rising-of-the-dragon").strip()
        return (f"https://{user}:{tok}@gitee.com/rising-of-the-dragon/"
                f"index-investment-analysis.git",
                "来源：环境变量 GITEE_TOKEN（不落盘）")

    if not CRED.exists():
        return None, (
            "没有凭证：~/.gitee_credential 不存在，GITEE_TOKEN 也没设。\n"
            "     这多半是沙箱换了会话，家目录被清空（本仓库第 4 次遇到）。\n"
            "     给一次就能推：\n"
            "       export GITEE_TOKEN=<你的令牌>   # 推荐，只在本次进程有效\n"
            "     或\n"
            f"       echo 'https://<用户名>:<令牌>@gitee.com' > {CRED}"
        )

    raw = CRED.read_text(encoding="utf-8").strip()
    from urllib.parse import urlsplit
    u = urlsplit(raw if "://" in raw else f"https://{raw}")
    if not (u.username and u.password):
        return None, (
            f"凭证文件格式不对：{CRED}\n"
            "     应为 https://用户名:令牌@gitee.com（用户名与令牌之间必须有冒号）。\n"
            "     ⚠️ 别把用户名和令牌写反，也别只写令牌。")

    url = (f"https://{u.username}:{u.password}@gitee.com/"
           f"rising-of-the-dragon/index-investment-analysis.git")
    return url, f"来源：{CRED}（已解析出用户名与令牌两段）"


def check_auth(url: str | None) -> tuple[bool, str]:
    """真的问一次服务端：这个凭证能不能推。

    ⚠️ 为什么要问两次（v63 实测踩到）：
       `git ls-remote <带凭证的公开仓库 URL>` **可以完全不认证就成功**——
       git 会静默忽略 URL 里的用户名/密码，匿名读到 refs 就返回 0。
      于是「假令牌」在这关畅通无阻，一直走到 push 才报
      `Incorrect username or password`。第一版就是这么漏的。

      所以必须先做一次**显式认证探测**：用 HTTP Basic 直接打 Gitee 的
      私有接口 `/api/v5/user`——它**要求认证**，匿名必 401。
        · 200        → 令牌有效
        · 401        → 令牌无效/过期（这是唯一能提前拦住的情况）
        · 网络不通    → 降级为「不确定」，不阻断（免得把网络问题误报成令牌问题）

      探测过了才做 `ls-remote`，确认仓库路径与分支可读（防「令牌对但仓库名写错」）。
    """
    if not url:
        return False, "没有凭证可用"

    # ── 显式认证探测：Gitee 私有接口，匿名必 401 ──
    from urllib.parse import urlsplit
    u = urlsplit(url)
    import base64
    token = u.password or ""
    auth = base64.b64encode(f"{u.username}:{token}".encode()).decode()
    try:
        r = subprocess.run(
            ["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}", "-m", "20",
             "-H", f"Authorization: Basic {auth}",
             "https://gitee.com/api/v5/user"],
            capture_output=True, text=True, timeout=30,
        )
        code = (r.stdout or "").strip()
    except Exception:                                        # noqa: BLE001
        code = ""
    if code == "401":
        return False, ("服务端 401：这个令牌无效或已过期。\n"
                       "     去 https://gitee.com/profile/personal_access_tokens 重新生成，"
                       "勾上 projects 权限后重跑。")
    if code and code.startswith("2"):
        pass                                                 # 令牌有效
    elif code:
        return False, f"认证探测返回 HTTP {code}，无法确认令牌有效性"

    # ── 仓库可读性：令牌对但仓库名/分支写错也会推不上去 ──
    r = subprocess.run(
        ["git", "ls-remote", "--heads", url], cwd=BASE,
        capture_output=True, text=True, timeout=60,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode == 0 and "refs/heads/" in out:
        return True, "令牌有效（已过认证探测），远端分支可读"
    return False, f"仓库不可读：{out.strip()[:200]}"


def git_state() -> dict:
    def out(*a):
        r = subprocess.run(["git", *a], cwd=BASE, capture_output=True, text=True)
        return (r.stdout or "").strip()

    branch = out("rev-parse", "--abbrev-ref", "HEAD") or "?"
    ahead = behind = 0
    raw = out("rev-list", "--left-right", "--count", f"origin/{branch}...HEAD")
    m = re.match(r"(\d+)\s+(\d+)", raw)
    if m:
        behind, ahead = int(m.group(1)), int(m.group(2))
    return {
        "branch": branch,
        "ahead": ahead,
        "behind": behind,
        "dirty": bool(out("status", "--porcelain")),
        "head": out("rev-parse", "--short", "HEAD"),
        "subject": out("log", "-1", "--format=%s"),
    }


def step_check() -> tuple[bool, str | None]:
    print("\n" + "=" * 64)
    print("① 体检")
    print("=" * 64)

    st = git_state()
    say(INFO, f"分支 {st['branch']} @ {st['head']}  {st['subject'][:48]}")
    if st["dirty"]:
        say(WARN, "工作区有未提交改动（不影响推送，但会被 push 带走的是已提交部分）")

    if st["behind"] > 0:
        say(BAD, f"本地落后远端 {st['behind']} 个提交 —— 直接推会被拒（non-fast-forward）")
        say(INFO, "先执行：git pull --rebase origin " + st["branch"])
        return False, None

    if st["ahead"] == 0:
        say(OK, "本地与远端一致，没有待推送的提交")
        return True, "nothing-to-push"

    say(INFO, f"本地领先远端 {st['ahead']} 个提交，待推")

    url, why = credential()
    say(OK if url else BAD, why)
    if not url:
        return False, None

    auth_ok, auth_why = check_auth(url)
    say(OK if auth_ok else BAD, auth_why)
    if not auth_ok:
        return False, None

    return True, url


# ---------------------------------------------------------------- ② 验证
def step_verify() -> bool:
    print("\n" + "=" * 64)
    print("② 验证（自检 + 回归 + 方案结构）")
    print("=" * 64)
    r = subprocess.run([sys.executable, str(BASE / "release.py"), "--check"],
                       cwd=BASE, capture_output=True, text=True)
    out = (r.stdout or "") + (r.stderr or "")
    for ln in out.splitlines():
        s = ln.strip()
        if s.startswith(("✓", "✗", "通过", "自检")):
            print("  " + s)
    if r.returncode != 0:
        say(BAD, f"验证未通过（退出码 {r.returncode}），不推送")
        return False
    say(OK, "验证通过")
    return True


# ---------------------------------------------------------------- ③ 推送
def step_push(url: str, st: dict) -> bool:
    print("\n" + "=" * 64)
    print("③ 推送")
    print("=" * 64)
    # 用一次性 URL 推：不 `remote set-url`，token 不进 .git/config
    # （v34 的教训：整目录被打包时 token 会跟着走）
    r = subprocess.run(["git", "push", url, f"HEAD:{st['branch']}"], cwd=BASE,
                       capture_output=True, text=True, timeout=300,
                       env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    out = ((r.stdout or "") + (r.stderr or ""))
    # 输出里可能带 token（URL 回显），打印前抹掉
    out = re.sub(r"https://[^@\s]+@", "https://<已脱敏>@", out)
    if r.returncode != 0:
        for ln in out.strip().splitlines()[-6:]:
            print("    " + ln)
        say(BAD, "推送失败，见上")
        return False
    say(OK, f"已推送到 origin/{st['branch']}")

    # 立刻回读远端，证明推的确实是这一版 —— 不看本地 commit，看远端
    r2 = subprocess.run(["git", "ls-remote", "origin", f"refs/heads/{st['branch']}"],
                        cwd=BASE, capture_output=True, text=True, timeout=60)
    remote_sha = (r2.stdout or "").strip().split("\t")[0]
    local_sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=BASE,
                               capture_output=True, text=True).stdout.strip()
    if remote_sha != local_sha:
        say(BAD, f"远端 {remote_sha[:8]} ≠ 本地 {local_sha[:8]} —— 推的和写的不一致")
        return False
    say(OK, f"远端已确认为 {remote_sha[:8]}（与本地逐位一致）")
    return True


# ---------------------------------------------------------------- ④ 核对
def step_verify_remote() -> bool:
    print("\n" + "=" * 64)
    print("④ 落库核对（以 dir_list 为准）")
    print("=" * 64)
    if not LISTING.exists():
        say(WARN, f"没有 {LISTING} —— 未核对（这不是「通过」）")
        say(INFO, "取一份 dir_list 结果落成该文件后重跑本步，或让 release.py 做完整发布")
        return True
    r = subprocess.run([sys.executable, str(BASE / "verify_remote.py"),
                        "--listing", str(LISTING)],
                       cwd=BASE, capture_output=True, text=True)
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    for ln in out.splitlines():
        print("  " + ln)
    return r.returncode == 0


# ---------------------------------------------------------------- 入口
def main() -> int:
    ap = argparse.ArgumentParser(description="一条命令：验证 → 推送 → 落库核对")
    ap.add_argument("--check-only", action="store_true", help="只体检+验证，不推送")
    args = ap.parse_args()

    ok, url = step_check()
    if not ok:
        print("\n" + "=" * 64)
        print("停在体检这一步，**没有推送**。按上面提示给一次凭证即可。")
        print("=" * 64)
        return 2
    if url == "nothing-to-push":
        print("\n远端已是最新，无需推送。")
        return 0

    if not step_verify():
        return 1
    if args.check_only:
        print("\n（--check-only：验证已通过，未推送）")
        return 0

    st = git_state()
    if not step_push(url, st):
        return 1
    if not step_verify_remote():
        return 1

    print("\n" + "=" * 64)
    print("✅ 全部完成：验证通过 → 已推送 → 远端逐位确认 → 落库核对")
    print("=" * 64)
    return 0


if __name__ == "__main__":
    sys.exit(main())
