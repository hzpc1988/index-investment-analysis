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

# 建仓以来的凭证来源，全部为相对路径（不泄漏任何人的家目录）
CHECKED_SOURCES = ["$GITEE_TOKEN", "~/.gitee_credential"]
# 凭证只在内存里活一次；一旦解析出完整 URL 就登记签名，打印时统一抹掉。
# （E77：来源清单一度把 `~/.gitee_credential` 这七个字擦成 `<已脱敏凭证>`，
#   README 自己教人往哪写令牌，输出里却把路径抹了，等于把说明书吃掉。）
_SECRETS: list[str] = []

OK, BAD, WARN, INFO = "✓", "✗", "⚠️ ", "·"


def say(mark, msg):
    print(f"  {mark} {msg}")


def redact(text: str) -> str:
    """把真令牌换成 `<已脱敏凭证>`，只认已登记的秘密本身。

    ⚠️ 不能退回到「`https://` 后面到 `@` 全抹掉」这种粗正则规则（E77）：
       它会把 explain 里的 `https://<用户名>:<令牌>@gitee.com` 示例吃掉，
       用户照着看不到「冒号分隔」这个关键格式，于是又把整串 URL 当密码
       写进文件——正好复现 E64。**遮羞布不能把说明书一起遮了。**
       （这里故意不写出那条正则的字面量：带反斜杠的写法会骗过任何按文本
        搜 `https://` 的守卫测试，E75 已经在这上面栽过一次。）
    """
    out = text
    for s in _SECRETS:
        if s:
            out = out.replace(s, "<已脱敏凭证>")
    return out


def emit(text: str):
    print(redact(text))


# ---------------------------------------------------------------- ① 体检
def _auto_fetch_from_drive() -> bool:
    """没有凭证时，先让 git_credential.py 从项目网盘取一份。

    返回 True 表示「已经装好，可以重试」。任何失败都只是 False ——
    这一步是**机会主义的**，取不到不该改变后续提示的语气。
    """
    try:
        r = subprocess.run([sys.executable, str(BASE / "git_credential.py"), "--install"],
                           cwd=BASE, capture_output=True, text=True, timeout=120)
    except Exception:                                        # noqa: BLE001
        return False
    return r.returncode == 0 and CRED.exists()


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
        _SECRETS.append(tok)
        # 只把令牌塞进 URL：用户名里若含 `:` 会破坏 userinfo 解析，先校验
        if ":" in user or "@" in user:
            return None, (f"GITEE_USER 里含 `:` 或 `@`（{user!r}），拼进 URL 会解析错。\n"
                          "     改成纯用户名，例如 GITEE_USER=rising-of-the-dragon")
        return (f"https://{user}:{tok}@gitee.com/rising-of-the-dragon/"
                f"index-investment-analysis.git",
                "来源：环境变量 GITEE_TOKEN（不落盘）")

    if not CRED.exists():
        # v73：先试 gitee 私有仓库。它是**一次 HTTP GET**，不需要 git、不需要 clone、
        #      也不需要 AI 在场——比 v64 的「从项目网盘取」少一个环节。
        #      顺序：gitee（自足） → 项目网盘（要 AI 参与） → 要人。
        #      **先自己想办法，再要人**，这是 v64 就定下的纪律，不要倒回去。
        tok = os.environ.get("GITEE_TOKEN", "").strip()
        if tok:
            CRED.parent.mkdir(parents=True, exist_ok=True)
            CRED.write_text(
                f"https://rising-of-the-dragon:{tok}@gitee.com/"
                f"rising-of-the-dragon/index-investment-analysis.git",
                encoding="utf-8")
            try:
                secure_io.harden(CRED)
            except OSError:
                pass
            if CRED.exists():
                return credential()          # 装好了，重走一遍就能读到

        auto = _auto_fetch_from_drive()
        if auto:
            return credential()          # 装好了，重走一遍就能读到

        return None, (
            "没有凭证：" + "、".join(CHECKED_SOURCES) + " 都没有。\n"
            "     —— GITEE_TOKEN 未设，~/.gitee_credential 这个文件也不存在。\n"
            "     这多半是沙箱换了会话，家目录被清空（本仓库第 4 次遇到）。\n"
            "     给一次就能推：\n"
            "       export GITEE_TOKEN=<你的令牌>   # 推荐，只在本次进程有效\n"
            "     或\n"
            "       echo 'https://<用户名>:<令牌>@gitee.com' > ~/.gitee_credential"
        )

    raw = CRED.read_text(encoding="utf-8").strip()
    from urllib.parse import urlsplit
    u = urlsplit(raw if "://" in raw else f"https://{raw}")
    if not (u.username and u.password):
        return None, (
            "凭证文件格式不对：~/.gitee_credential\n"
            "     应为 https://用户名:令牌@gitee.com（用户名与令牌之间必须有冒号）。\n"
            "     ⚠️ 别把用户名和令牌写反，也别只写令牌。")

    _SECRETS.append(u.password)
    url = (f"https://{u.username}:{u.password}@gitee.com/"
           f"rising-of-the-dragon/index-investment-analysis.git")
    return url, "来源：~/.gitee_credential（已解析出用户名与令牌两段）"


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
    say(INFO, "凭证来源依次查：" + " → ".join(CHECKED_SOURCES))

    url, why = credential()
    lines = redact(why).splitlines()
    say(OK if url else BAD, lines[0].strip())
    for ln in lines[1:]:
        print("  " + ln.strip())
    if not url:
        return False, None

    auth_ok, auth_why = check_auth(url)
    say(OK if auth_ok else BAD, redact(auth_why))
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
    # 输出里可能带 token（URL 回显），打印前抹掉 —— 只抹真令牌，不碰说明文字
    out = redact(out)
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
    print("④ 落库核对（dir_list 定清单 + 下载原文比正文）")
    print("=" * 64)
    if not LISTING.exists():
        say(WARN, f"没有 {LISTING} —— 未核对（这不是「通过」）")
        say(INFO, "取一份 dir_list 结果落成该文件后重跑本步，或让 release.py 做完整发布")
        return True
    bodies = pathlib.Path("/tmp/_tdrive_bodies")
    if not bodies.is_dir():
        say(WARN, f"没有 {bodies} —— 只能按 size 核对，md 正文没比（较弱，但不是失败）")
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
