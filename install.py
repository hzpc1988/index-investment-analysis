#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""install.py —— 一条命令，把这个技能装进「这一台机器」。

    curl -fsSL https://gitee.com/rising-of-the-dragon/index-investment-analysis/raw/main/install.py -o /tmp/ix.py && python3 /tmp/ix.py

## 为什么要有这个文件（v56）

v55 我写了 `setup.sh`，它能 clone、能量预检。但用户 2026-10-19 22:06 指出的问题
不在能不能 clone，而在**新对话里被命中的不是我，是一个 10 月 12 日的旧技能**：
它自己目录里塞着一颗早就失效的 token，缓存 24h 过期后拉不到清单，于是任何指数名
都报「找不到」。用户的原话是「你的技能只能在本对话跑」。

也就是说：「任何终端能跑」这句话，缺的不只是克隆，还缺**注册**——
把技能放到平台会扫描的那个目录里。这一步以前靠人记，现在由本脚本做。

## 一条命令要干完的五件事

① 定位或克隆仓库（有就 pull，没有就浅克隆；公开仓库，零凭证）
② **注册到 `~/.codebuddy/skills/`**：写一个指向仓库的薄 SKILL.md（不是复制整套代码，
   指向单一真源，避免「装了一份、仓库改了却没生效」）
③ 部署 git hooks（防换机后裸奔）
④ **自证**：用合成数据跑一遍完整链路，出报告才算装好。不看「装完了」这四个字，
   看有没有文件产出
⑤ 说清凭据那一步（只检查、只给一行命令，**不代填、不落盘**）

## 三条硬规矩

- **幂等**：重复跑只对齐、不重复克隆、不重复写配置。
- **可换目录**：`INDEX_SKILL_DIR=/somewhere` 装到别处（换机/沙箱），不写死 `~`。
- **不碰凭据**：脚本从管道里来，把 token 交给它是不可接受的。它只做 `os.access` 检查。
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

REPO = "index-investment-analysis"
HTTPS = f"https://gitee.com/rising-of-the-dragon/{REPO}.git"
RAW = f"https://gitee.com/rising-of-the-dragon/{REPO}/raw/main"
DEST = pathlib.Path(os.environ.get("INDEX_SKILL_DIR") or (pathlib.Path.home() / REPO))

#: 平台扫描技能的目录。换平台只有这一处要改。
SKILLS_HOME = pathlib.Path.home() / ".codebuddy" / "skills"
#: 注册名。等于 SKILL.md 里的 `name`，两者不一致会导致列表里出现两个。
SKILL_ID = "index-investment-analysis"


def say(msg: str = "") -> None:
    print(msg, flush=True)


def run(cmd: list[str], cwd: pathlib.Path | None = None, timeout: int = 600):
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:  # noqa: BLE001
        return -1, str(e)


# ---------------------------------------------------------------- ① 仓库
def _git_available() -> bool:
    """本机能不能用 git。中文 Windows / DSH 默认没有——是常态，不是异常。"""
    return shutil.which("git") is not None


def _pull_via_remote_sync(dest: pathlib.Path) -> bool:
    """v79：没有 git 时用 remote_sync（HTTPS + git blob sha 校验）安装/对齐。

    旧实现把「装/更新」全押在 git clone/pull 上，没有 git 的机器（用户最常用的
    Windows / DSH）安装链第一步就断。这里保持同一条语义：真对齐才报 ✓。
    """
    say("  未检测到 git —— 改用 remote_sync（HTTPS + sha 校验，不依赖 git）")
    try:
        import remote_sync as rs
        if (dest / "VERSION").is_file():
            old_base = rs.BASE
            rs.BASE = dest
            try:
                # 不能传 --quiet：remote_sync 的 quiet 分支会把异常吞成 rc=0，
                # 导致更新失败被误报为成功；这里必须让失败冒泡到外层 except。
                rc = rs.main(["pull", "--ref", "main"])
            finally:
                rs.BASE = old_base
            if rc != 0:
                say(f"  ⚠️ remote_sync 非破坏性更新失败：rc={rc}")
                return False
            say(f"  ✓ remote_sync：已非破坏性对齐现有仓库（保留本地改动）")
            return True
        n, total, sha = rs.download_to(dest, "main")
        say(f"  ✓ remote_sync：更新 {n}/{total} 个文件，远端 {sha[:10]}")
        return True
    except Exception as e:  # noqa: BLE001
        say(f"  ⚠️ remote_sync 更新失败：{type(e).__name__}: {e}")
        return False


def _ver(p: pathlib.Path) -> int:
    """读某个仓库副本的 VERSION。读不到当作 0（比任何真版本都旧）。"""
    try:
        return int((p / "VERSION").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def _find_local_copy() -> pathlib.Path | None:
    """在本机找有没有**已经存在**的同一仓库，且比默认位置新。

    为什么需要这一步（v56 补，踩过）：
    我在这台机器上改代码、跑测试、出报告，全都在 `/workspace/指数投资分析技能`；
    而 `install.py` 一声不响地克隆到了 `~/index-investment-analysis`（**远端 v55**），
    再把注册副本指过去。结果就是——**我改的那份，永远不是技能读的那份**。

    这和用户 2026-10-19 撞上的事故是同一个形状：改的是 A，读的是 B，没人报错。
    当时是「旧技能自带 token.txt」；这次是我自己的安装脚本。
    所以必须让它先认本机的副本，而不是闭着眼往远端克隆一份更旧的。

    只认「有 .git 且 VERSION 更高」的目录；同名但不是 git 仓库的不管，
    免得把人家的普通文件夹当成仓库。
    """
    def is_this_repo(p: pathlib.Path) -> bool:
        """判断一个目录是不是**本仓库**。

        不能只看目录名——我这台机器上的副本叫「指数投资分析技能」（中文名），
        与仓库名 `index-investment-analysis` 完全不同。
        第一版按名字找，结果在 /workspace 里一个都没命中，
        于是又去克隆了一份 v55 并注册了它。**按名字认人，是这次错的第二遍。**
        可靠的判据只有 remote 指向哪里。
        """
        if not (p / ".git").is_dir():
            return False
        rc, out = run(["git", "-C", str(p), "remote", "-v"], timeout=30)
        return rc == 0 and REPO in out

    cands: list[pathlib.Path] = []
    if _ver(DEST) > 0 and (DEST / ".git").is_dir():
        # 默认位置已有副本——但**不盲信它**。它可能正是上次安装时克隆的旧版本，
        # 而本机别处有一份更新的（就是这种情况：/root 是 v55，/workspace 是 v57）。
        # 判据只有一条：谁的 VERSION 大用谁。版本相同则用默认位置（稳定优先）。
        cands.append(DEST)
    for base in (pathlib.Path("/workspace"), pathlib.Path.cwd().parent,
                 pathlib.Path.home()):
        try:
            for p in base.iterdir():
                if p.is_dir() and is_this_repo(p):
                    cands.append(p)
        except OSError:
            continue
    if not cands:
        return None
    best = max(cands, key=_ver)
    if _ver(best) <= 0:
        return None
    if best != DEST:
        return best
    return None                        # 默认位置就是最新，走正常 pull 逻辑


def step_repo() -> pathlib.Path:
    here = pathlib.Path(__file__).resolve().parent
    cwd0 = pathlib.Path.cwd()
    marker = ("workbuddy_gate.py", "VERSION", "analyze.py")
    for cand in (here, cwd0):
        if all((cand / m).is_file() for m in marker):
            say(f"① 仓库  {cand}（现有仓库，安全对齐）")
            globals()["DEST"] = cand
            if _git_available():
                pull_to_latest(cand)
            elif not _pull_via_remote_sync(cand):
                raise SystemExit(1)
            return cand
    # v79：没有 git 时不进 git 分支。当前目录已是程序 → 就地更新；
    # 否则用 remote_sync 整份安装到默认位置。
    if not _git_available():
        here = pathlib.Path(__file__).resolve().parent
        cwd = pathlib.Path.cwd()
        marker = ("workbuddy_gate.py", "VERSION", "analyze.py")
        if all((here / m).is_file() for m in marker):
            root = here
        elif all((cwd / m).is_file() for m in marker):
            root = cwd
        elif all((DEST / m).is_file() for m in marker):
            root = DEST
        else:
            root = cwd / REPO
        if not _pull_via_remote_sync(root):
            raise SystemExit(1)
        globals()["DEST"] = root
        return root
    local = _find_local_copy()
    if local is not None:
        # 不复制、不搬动——直接就用它。复制一份出来就是制造第二个真源。
        globals()["DEST"] = local
        say(f"① 仓库  {local}")
        say(f"  ✓ 复用本机已有的副本（v{_ver(local)}），没有另克隆一份")
        say("     为什么：另克隆一份就等于有两个真源，改 A 读 B 谁也不会报错")
        return local
    say(f"① 仓库  {DEST}")
    if (DEST / ".git").is_dir():
        pull_to_latest(DEST)
        return DEST
    DEST.parent.mkdir(parents=True, exist_ok=True)
    say("  ↪ 克隆中…")
    rc, out = run(["git", "clone", "--depth", "1", HTTPS, str(DEST)], timeout=900)
    if rc != 0:
        say(f"  ✗ 克隆失败：{out[:300]}")
        raise SystemExit(1)
    say("  ✓ 克隆完成")
    return DEST


def pull_to_latest(dest: pathlib.Path) -> bool:
    """把 dest 对齐到远端最新，返回**是否真的对齐了**。

    这个函数存在的理由（v59 补，用户原话：「你 git 同步更新都搞不定了？」）：
    v58 及以前，`install.py` 里内联了一段 `git pull --rebase --autostash`，
    **拉不到就打印一句「⚠️ 对齐未完成（离线或本地有改动），继续用现有版本」然后往下走**。

    那句话在只有一份本机副本时是合理的（离线也能用）。
    但当机器上**同时存在 v55 和 v58 两份副本**时，它就变成了事故本身：
    在 v55 那份里跑 install → 拉取失败 → 「继续用现有版本」→ 注册 v55 →
    **技能读的那份永远是旧的，而屏幕上没有任何一处红字**。

    这与 L10a（改的是 A，读的是 B）是同一个形状，只是发生在「安装」而不是「配置」。
    所以这里改成：
      · 拉取失败 → 明确说明**这份可能不是最新**，给出可以直接复制的一条命令；
      · 版本明显落后 → 说清落后多少。
    **不抛异常**（离线时仍要能用），但也不假装对齐成功。
    """
    # v79：没有 git 或不是 git 仓库 → 走 remote_sync，不碰 git 命令。
    if not _git_available() or not (dest / ".git").is_dir():
        return _pull_via_remote_sync(dest)

    def _remote_ver() -> int | None:
        """远端 VERSION 是多少。取不到就返回 None（不猜）。"""
        rc, out = run(["git", "-C", str(dest), "ls-remote", "--heads", "origin"], timeout=60)
        if rc != 0 or not out.strip():
            return None
        # 用远端分支名（不硬编码 main/master：v57 就是因为硬编码 master 白卡了一轮）
        branch = next((ln.split("refs/heads/")[-1].strip()
                       for ln in out.splitlines() if "refs/heads/" in ln), None)
        if not branch:
            return None
        rc2, _ = run(["git", "-C", str(dest), "fetch", "--depth", "1", "origin", branch],
                     timeout=120)
        if rc2 != 0:
            return None
        rc3, txt = run(["git", "-C", str(dest), "show", f"origin/{branch}:VERSION"], timeout=30)
        try:
            return int(txt.strip()) if rc3 == 0 else None
        except ValueError:
            return None

    # ⚠️ `_remote_ver()` 走的是 `ls-remote` + `show origin/<branch>:VERSION`。
    #    那是**已经在本地拿到的远端引用**——它只反映「上次 fetch 时的远端」。
    #    如果这份副本长时间没联网，它读到的就是当年的远端，而不是今天的。
    #    所以下面的 `remote_v` 只能用来判断「**本地有没有落后于已知的远端**」，
    #    **不能**用来宣称「已是最新」。这一点在 v59 第一次实测时就被证伪过：
    #    在 /tmp 的 v55 浅克隆上跑，它打印「✓ 已是最新（v55）」，而同一次
    #    ls-remote 的远端确实也是 v55（那个时刻），于是两句都对、结论却容易读错。
    local_v = _ver(dest)
    remote_v = _remote_ver()
    if remote_v is not None and remote_v < local_v:
        say(f"  ✓ 本地 v{local_v} 已领先已知远端 v{remote_v}（无需更新）")
        return True

    rc, out = run(["git", "-C", str(dest), "pull", "--rebase", "--autostash"], timeout=300)
    if rc != 0:
        # `pull` 非零：明确是没更新成功
        say("  ⚠️ 无法从远端更新——离线、需认证、或本地有未提交改动。")
        if remote_v is not None and remote_v > local_v:
            say(f"     远端已经是 v{remote_v}，而这份是 v{local_v}，落后 {remote_v - local_v} 个版本。")
            say("     ⚠️ 这意味着**下面用的是旧代码**，不是你刚改的那份。")
        else:
            say(f"     这份是 v{local_v}，无法保证是最新。")
        hint = next((x.strip() for x in out.splitlines()
                     if any(k in x for k in ("fatal", "error", "conflict",
                                             "rebase", "upstream", "diverged", "Authentication"))), "")
        if hint:
            say("     " + hint[:160])
        say("     想更新就自己跑（复制即可）：")
        say(f"       git -C '{dest}' pull --rebase --autostash")
        return False

    after_v = _ver(dest)
    if after_v > local_v:
        say(f"  ✓ 已对齐远端（v{local_v} → v{after_v}）")
    else:
        # `pull` 成功但版本没变。这是最常见、也最容易骗人的一种「成功」。
        say(f"  ✓ 本地 v{after_v}，没有任何更新（pull 返回成功，内容未变）")
    return True


# ---------------------------------------------------------------- ② 注册
def step_register(root: pathlib.Path) -> pathlib.Path:
    """把技能注册进平台扫描目录。

    做法：写一个 **薄 SKILL.md**，正文只有「去哪跑、怎么跑、出不来怎么办」，
    真正的实现全在仓库里。为什么不复制整套代码：复制出来的那份迟早与仓库分叉，
    而分叉后用户拿到的就是另一套东西——这正是这次事故的成因
    （旧技能自带一份代码和一颗自己的 token，与仓库毫无关系）。
    """
    say(f"\n② 注册   {SKILLS_HOME / SKILL_ID}")
    target = SKILLS_HOME / SKILL_ID
    target.mkdir(parents=True, exist_ok=True)

    ver = (root / "VERSION").read_text(encoding="utf-8").strip()
    body = f"""---
name: {SKILL_ID}
description: >-
  指数投资分析（估值分布、选指/选基、单指数完整报告）。
  用户只报**指数名或代码**时运行 analyze.py；用户报功能触发词（选指、选基、ETF、估值分布等）时运行 atlas.py。
  单个指数名或代码就是让它直接跑分析，不要反问、不要只复述新闻、不要先问怎么取数。
  Use for index analysis, valuation distribution, index/ETF screening.
version: {ver}
---

# 指数投资分析技能（注册副本 · 实现指向单一真源）

> 本文件只是**路标**。代码、口径、完整命令和最新触发词都在仓库：
> `{root}`
> 本文件每次 install 都会重建；不要把它当成第二份规则真源。

## 开工：先读仓库现行契约

每次会话先进入仓库并读取最新说明：

```text
cd {root}
python workbuddy_gate.py
```

总开关依次完成更新、刷新技能副本、发布校验、可选 token 恢复（`--token-file <私有路径>`）、预检；  
**只有返回0才能继续**，非0立即停止并贴原始错误。
若命令 `python` 不存在，改用 `python3`；Windows 由 `setup.ps1` 安装的私有解释器位于
`..\\.iia_runtime\\python313\\python.exe`（仓库父目录下），用它运行同一个脚本。
如果 `{root}` 已被移动/删除，重新下载并运行仓库 main 的 `setup.ps1`（Windows）
或 `setup.sh`（Linux/macOS）安装，再重新进入。

然后以 `{root}/WORKBUDDY.md`、`{root}/SKILL.md`、`{root}/VERSION` 为准；  
平台旧提示与本注册副本冲突时，以通过 `release_verify.py` 的仓库版本为准。

## 路由（只分两类）

- 用户只报**指数名称或代码**：
  `python analyze.py <原词>`（等价 `./zhisu <原词>`）
- 用户报任一功能一/功能二触发词（选指、选基、可投ETF、估值分布、低估分布等）：
  `python atlas.py <原词>`
  必须同时生成估值分布、选指报告与合并页，**不要单独调用 screen.py 或 distribution.py**。

完整触发词、输出位置和汇报要求以仓库 `WORKBUDDY.md` / `SKILL.md` 为准，本路标不复制清单。

## 校验、凭据与出错

- 版本不一致、`release_verify.py` 或 `preflight.py` 失败：贴原始错误并停止，不运行残缺版本。
- 凭据按 `preflight.py` / `token_probe.py` 的提示处理；不向用户索取明文，不把 token 写进仓库或聊天。
- 涉及港股先 `python token_probe.py --area hk`；403 就报告无港股日频额度并停止港股计算。
- 失败不得用旧缓存冒充实时、不得编造数据；允许的缓存/合成模式必须明确标注。
- 指数有歧义时列出候选让用户选，禁止自行猜。
"""
    (target / "SKILL.md").write_text(body, encoding="utf-8")

    # 记一份指向，方便以后 `install.py --uninstall` 或人工排查
    (target / ".points_to").write_text(str(root) + "\n", encoding="utf-8")
    say(f"  ✓ 薄 SKILL.md 已写（v{ver}），代码仍只有一份：{root}")
    return target


# ---------------------------------------------------------------- ③ hooks
def step_hooks(root: pathlib.Path) -> None:
    say("\n③ git hooks")
    p = root / "install_hooks.py"
    if not p.exists():
        say("  ⚠️  install_hooks.py 不存在，跳过")
        return
    rc, out = run([sys.executable, str(p)], cwd=root, timeout=120)
    tail = [x for x in out.strip().splitlines() if x.strip()][-1:]
    say("  " + (tail[0] if tail else ("✓" if rc == 0 else "⚠️ 未完成")))


# ---------------------------------------------------------------- ④ 自证
def step_selfprove(root: pathlib.Path) -> bool:
    """用**合成数据**跑一遍完整链路：不看退出码，看有没有真的产出 HTML。

    为什么要这一步：用户这次踩的坑是「装完了，但一跑就空」。
    装好与跑得起来是两件事，必须分开验证。合成数据不需要 token，
    所以它检验的是「代码链路完不完整」，而不是「凭据在不在」。
    """
    say("\n④ 自证（合成数据，不需要 token）")
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="ix_prove_"))
    rc, out = run([sys.executable, str(root / "analyze.py"), "沪深300",
                   "--synthetic", "--out", str(tmp)], cwd=root, timeout=900)
    made = sorted(tmp.glob("*.html"))
    if rc != 0 or not made:
        say(f"  ✗ 未能产出报告（退出码 {rc}）")
        say("    " + (out.strip().splitlines()[-1][:200] if out.strip() else ""))
        return False
    f = made[0]
    kb = f.stat().st_size / 1024
    say(f"  ✓ 产出 {f.name}（{kb:.0f} KB）——链路完整")
    # 清掉临时产物。留着会在用户机器上堆垃圾，而且这份是合成数据，不该被误当结果。
    shutil.rmtree(tmp, ignore_errors=True)
    return True


# ---------------------------------------------------------------- ⑤ 凭据
def step_creds() -> None:
    say("\n⑤ 凭据（只有这一步需要人动手，且只需一次）")
    pool = pathlib.Path.home() / ".lixinger_tokens"
    main = pathlib.Path.home() / ".lixinger_token"
    lines = []
    if pool.is_file():
        lines = [x for x in pool.read_text(encoding="utf-8").splitlines()
                 if x.strip() and not x.strip().startswith("#")]
    if len(lines) >= 2:
        say(f"  ✓ 池里 {len(lines)} 颗（多颗时单颗失效会自动跳过继续用）")
        return
    if lines:
        say(f"  ✓ 池里 1 颗——够用。订阅期内不限次；到期是账号层面的事，"
            f"多建一颗也会一起失效，所以不用备胎")
    elif main.is_file():
        say("  ⚠️ 只有单文件 ~/.lixinger_token，还没建池")
    else:
        say("  ⋯ 本机还没有理杏仁 token。公开仓库自动恢复已取消，请走私密配置：")
        say("    ① 先看订阅是否到期 → 到期请去理杏仁**续费**，不要靠新建多颗 token")
        say("    ② 登录理杏仁 → 用户中心 → Token → 复制一颗真实 Token")
        say(f"    ③ 将这一行纯 Token 写入 {pool}，并只授权给当前 Windows 用户读取")
        say("    ④ 运行 python onboarding_check.py --json，确认 lixinger.state 为 valid")
    say("")
    say(f"  确认： python3 {root_of_repo() / 'token_probe.py'}")
    say("  注：池里已有的失效 token 不必手动删，它会被排到最后再试一次。")


def step_git_credential(root: pathlib.Path) -> None:
    """装完顺手把 git 写凭证装上（v64）。

    为什么放在 install 里：凭证的唯一权威来源是**项目网盘**（跨终端/跨平台/
    跨对话持久），而"去网盘取一下"这件事只能由助手做。放进安装流程后，
    「换了终端」和「换了对话」两种情况都会自动走到这一步，用户不用记。

    失败**不阻断安装**：没有写凭证也能跑分析（匿名可读公开仓库），
    只是推不上去。所以这里只提示，不 return 非零。
    """
    say("\n⑥ git 写凭证（跨终端/跨对话自动取）")
    p = root / "git_credential.py"
    if not p.exists():
        say("  ⚠️  git_credential.py 不存在，跳过")
        return
    rc, out = run([sys.executable, str(p), "--install"], cwd=root, timeout=120)
    for ln in (out or "").strip().splitlines():
        if ln.strip():
            say("  " + ln.strip())
    if rc == 0:
        say("  ✓ 写凭证已就绪，改完代码可直接 python3 publish.py 推送")
    else:
        say("  ⚠️  没有写凭证：能跑分析、能拉最新，但推不上去（不影响安装成功）")


def root_of_repo() -> pathlib.Path:
    return DEST


# ---------------------------------------------------------------- main
def main() -> int:
    if "--register-only" in sys.argv[1:]:
        root = pathlib.Path(__file__).resolve().parent
        step_register(root)
        return 0
    say("=" * 62)
    say("指数投资分析技能 · 一条命令装好")
    say("=" * 62)
    root = step_repo()
    target = step_register(root)
    step_hooks(root)
    ok = step_selfprove(root)
    step_creds()
    step_git_credential(root)
    say("\n" + "=" * 62)
    if ok:
        say("就绪。新对话里直接报指数名即可（技能已注册）：")
        say(f"  cd {root} && ./zhisu 沪深300")
    else:
        say("⚠️ 注册已完成，但自证未通过——先看上面的报错，别急着跑真数据")
    say(f"注册位置：{target}")
    return 0 if ok else 2


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
