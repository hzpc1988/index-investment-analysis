#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""preflight.py —— 每个新任务/新对话开头 FIRST 跑，一次列出所有缺口

把「跑到一半才发现版本不对 / 缺 token / 数据源不通」前置成一张清单。
三态输出：✅ 正常 / ⚠️ 可跑但需注意 / ❌ 硬缺口必须先补。

检查项：
  A 真源对齐：本地版本 vs Gitee 远端版本（落后 → 必须先 pull）
  B 工作区状态：有未提交改动时提醒（分析本身不受影响）
  C 仓库与 hook：origin 就位、core.hooksPath 指向 githooks/
  D 代码自检：selfcheck.py（版本四方一致 / 结构完整 / 引擎回归）
  E 数据源凭证：LIXINGER_TOKEN **真实请求校验**（只查文件存在会把过期当可用）
  F 分析引擎：§五 全部模块齐备 + 合成链路冒烟跑通

用法：
  python3 preflight.py               # 人读
  python3 preflight.py --json        # 机读（上层编排消费）
  python3 preflight.py --no-network  # 跳过 token 真实校验

退出码：0 全部通过 / 1 有 ❌ / 2 仅 ⚠️
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys
import tempfile

BASE = pathlib.Path(__file__).resolve().parent

#: --no-network：跳过 token 真实请求校验（离线环境）
NO_NETWORK = False
ROWS: list[tuple[str, str, str]] = []  # (项, 状态, 说明)


def add(item: str, status: str, detail: str) -> None:
    ROWS.append((item, status, detail))


def run(cmd, cwd=BASE, timeout=120):
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:  # noqa: BLE001
        return -1, str(e)


def local_version() -> int | None:
    p = BASE / "VERSION"
    if not p.exists():
        return None
    try:
        return int(p.read_text(encoding="utf-8").strip())
    except ValueError:
        return None


# ---------- A ----------
def _hook_installed() -> bool:
    """`~/.zshrc` / `~/.bashrc` 里有没有源入本仓库的 shellhook.rc。

    只查文件里有没有那一行，不真起 shell 去验——预检要快，
    而起 shell 验会互相污染环境变量。真验证在回归测试里做。
    """
    for name in (".zshrc", ".bashrc"):
        f = pathlib.Path.home() / name
        try:
            if "shellhook.rc" in f.read_text(encoding="utf-8"):
                return True
        except OSError:
            continue
    return False


def check_alignment():
    lv = local_version()
    if lv is None:
        add("A1 本地版本", "❌", "VERSION 缺失或非整数")
        return
    rc, url = run(["git", "config", "--get", "remote.origin.url"])
    if rc != 0 or not url.strip():
        add("A1 本地版本", "⚠️", f"v{lv}；无 origin，无法比对远端（离线可用）")
        return
    # 远端版本用 ls-remote 取 HEAD 的 VERSION 需 clone 内容，改用轻量探测：
    # git fetch 后比较 VERSION 文件。为免大仓库耗时，仅 fetch（浅）该文件不可行，
    # 这里退化为「比提交号」：落后即提示 pull。
    rc2, _ = run(["git", "fetch", "origin", "--quiet"], timeout=60)
    if rc2 != 0:
        add("A1 远比对", "⚠️", f"v{lv}；fetch 失败（离线？），按本地版本继续")
        return
    # 远端分支不一定是 origin/HEAD（Gitee 默认 master，本地常为 main）。
    # 依次尝试：origin/HEAD → origin/main → origin/master → 当前分支的 upstream。
    upstream = None
    for cand in ("origin/HEAD", "origin/main", "origin/master"):
        rc_chk, _ = run(["git", "rev-parse", "--verify", "--quiet", cand])
        if rc_chk == 0:
            upstream = cand
            break
    if upstream is None:
        rc_br, cur = run(["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"])
        if rc_br == 0 and cur.strip():
            upstream = cur.strip()

    if upstream is None:
        # 远端可达但找不到可比对分支 → 这是硬缺口，不能软化成 ⚠️
        add("A1 真源对齐", "❌",
            f"v{lv}；远端可访问但找不到可比对分支"
            f"（已试 origin/HEAD、origin/main、origin/master、@{{u}}）—— 无法确认是否为最新版本")
        return

    rc3, counts = run(["git", "rev-list", "--left-right", "--count", f"HEAD...{upstream}"])
    if rc3 != 0:
        add("A1 真源对齐", "❌", f"v{lv}；无法比较 HEAD 与 {upstream}：{counts.strip()[:60]}")
        return
    try:
        ahead, behind = [int(x) for x in counts.split()[:2]]
    except ValueError:
        add("A1 远比对", "⚠️", f"v{lv}；返回异常：{counts.strip()[:60]}")
        return
    if behind > 0:
        add("A1 真源对齐", "❌", f"本地 v{lv} 落后 {upstream} {behind} 个提交 —— 先 python3 bootstrap.py --pull-only")
    elif ahead > 0:
        add("A1 真源对齐", "⚠️", f"本地 v{lv} 领先远端 {ahead} 个提交（未发布）")
    else:
        add("A1 真源对齐", "✅", f"v{lv}，与远端一致")


# ---------- B ----------
def check_worktree():
    rc, out = run(["git", "status", "--porcelain"])
    if rc != 0:
        add("B1 工作区", "⚠️", "非 git 仓库")
        return
    n = len([x for x in out.splitlines() if x.strip()])
    add("B1 工作区", "✅" if n == 0 else "⚠️", "干净" if n == 0 else f"{n} 个文件有未提交改动")


# ---------- C ----------
def check_hooks():
    rc, hp = run(["git", "config", "--get", "core.hooksPath"])
    if rc == 0 and hp.strip():
        t = BASE / hp.strip()
        ok = (t / "pre-commit").is_file() and (t / "pre-push").is_file()
        add("C1 git hooks", "✅" if ok else "⚠️",
            f"core.hooksPath={hp.strip()}" + ("" if ok else "（脚本缺失，跑 install_hooks.py）"))
    else:
        add("C1 git hooks", "⚠️", "未部署 —— 手工 commit 不受校验拦截，跑 python3 install_hooks.py")


# ---------- D ----------
def check_selfcheck():
    rc, out = run([sys.executable, str(BASE / "selfcheck.py")])
    if rc == 0:
        last = [l for l in out.strip().splitlines() if l.strip()][-1:]
        add("D1 代码自检", "✅", last[0].strip() if last else "通过")
    else:
        bad = [l.strip() for l in out.splitlines() if "✗" in l]
        add("D1 代码自检", "❌", "；".join(bad[:3]) or "未通过")


# ---------- E ----------
def check_token():
    """D3 教训：**「有 token 文件」≠「token 能用」**。

    旧版只看文件是否存在，token 过期也报 ✅，结果预检全绿、取数全 401。
    现在区分三态：
      ✅ 文件有 + 真实请求通过
      ⚠️ 文件有但未验证（--no-network 或请求异常）
      ❌ 真实请求被 401
    """
    import config as _cfg

    st = _cfg.token_status()
    if not st["configured"]:
        add("E1 理杏仁 token", "⚠️",
            "未配置 —— 只能跑 --offline / --synthetic，不能取真实数据"
            f"（python3 token_probe.py 看具体该做什么；"
            f"或 export {_cfg.TOKEN_ENV}=…）")
        return

    if NO_NETWORK:
        add("E1 理杏仁 token", "⚠️", f"已配置（来源 {st['source']}），--no-network 跳过真实校验")
        return

    try:
        import data_source
        ds = data_source.DataSource()
        ok, msg = ds.health()
    except Exception as e:                       # noqa: BLE001
        add("E1 理杏仁 token", "⚠️", f"已配置（来源 {st['source']}）但校验异常：{type(e).__name__}")
        return

    if ok:
        detail = f"已配置（来源 {st['source']}）且真实请求通过"
        add("E1 理杏仁 token", "✅", detail)
    else:
        add("E1 理杏仁 token", "❌",
            f"已配置但不可用：{msg}（可先用 --offline / --synthetic 出报告）")
        # v53：失效时把「怎么换」直接印出来，而不是让人去翻文档。
        add("E1 怎么办", " ", one_liner("none_alive"))
        check_token_pool()
        return
    check_token_pool()


def one_liner(reason: str) -> str:
    """预检表格里只放**一句话**，完整三步让人去看 `token_probe.py`。

    为什么不在这里铺开：预检的价值是一屏看完（7 项三态）。
    v53 第一版把十来行步骤塞进表格，把整张表撑散了，
    反而让 A–F 七项对不齐——**提醒挤掉了正文，就不是提醒了**。
    """
    import token_probe
    steps = [x.strip() for x in token_probe.action_steps({}, reason) if x.strip()]
    # 取「① …」那一条作为摘要，其余让人去看脚本
    first = next((x for x in steps if x.startswith("①")), "")
    if reason == "empty":
        first = f"① 登录理杏仁建一颗，写入 {token_probe.token_pool.POOL}"
    return f"{first}  详细三步：python3 token_probe.py"


def check_token_pool():
    """v52：池里有几颗活的？这决定「失效立即换」到底成不成立。

    ⚠️ 只有 1 颗时**不算错**（能跑），但必须把话说明白：
    这颗一死，下一次运行只能降级。旧版连这个数都不报，
    等于让用户以为「有自动换」，其实池里从来没第二颗。
    """
    try:
        import token_pool
        import token_probe
        st = token_pool.status()
    except Exception as e:                       # noqa: BLE001
        add("E2 token 池", "⚠️", f"读不了池状态：{type(e).__name__}")
        return

    if st["total"] == 0:
        add("E2 token 池", "⚠️", "池为空 —— 没有 token 就跑不了真实取数")
        add("E2 怎么办", " ", "一句话：" + one_liner("empty"))
    elif st["can_rotate"]:
        add("E2 token 池", "✅",
            f"可用 {st['alive']} / 共 {st['total']} —— 401 时能自动换")
    else:
        # v53：不只报「换不了」，直接把「怎么补」的三步印出来。
        # 用户原话：「当其失效时提醒我怎么做」——只报状态不算提醒。
        reason = "none_alive" if st["alive"] == 0 else "only_one"
        add("E2 token 池", "⚠️",
            f"可用 {st['alive']} / 共 {st['total']} —— **换不了**")
        add("E2 怎么办", " ", one_liner(reason))


# ---------- F ----------
#: 方案 §五 要求的全部模块（缺一个就报出来，不自欺）
REQUIRED_MODULES = (
    "config.py", "contracts.py", "data_source.py", "precompute.py",
    "stats/percentile.py", "stats/tradingcal.py", "stats/stats_hold.py",
    "stats/attribution.py", "stats/correlation.py", "stats/fundamentals.py",
    "report.py", "run.py", "analyze.py", "SKILL.md",
)


def check_engine():
    """区分「有入口」与「6 层齐备且能出报告」。

    旧版靠「文件里有没有『未实现』三个字」判断，容易被一句注释骗过。
    现在改为**逐个检查 §五 模块是否存在 + 实跑一次合成链路**。
    """
    missing = [m for m in REQUIRED_MODULES if not (BASE / m).exists()]
    if missing:
        add("F1 分析引擎", "❌", f"§五 模块缺失 {len(missing)} 个：{', '.join(missing[:4])}"
                                 + ("…" if len(missing) > 4 else ""))
        return

    # 冒烟：合成数据跑通一次（不取数、不联网），只验证链路不崩
    if NO_NETWORK is False:
        pass  # synthetic 不需要网络，但仍尊重 --no-network 的意图：都跑
    rc, out = run([sys.executable, str(BASE / "run.py"), "沪深300", "--synthetic",
                   "--out", str(pathlib.Path(tempfile.gettempdir()) / "_pf_smoke")],
                  cwd=BASE, timeout=180)
    if rc == 0:
        add("F1 分析引擎", "✅", "§五 模块齐备，合成链路冒烟通过（能出报告）")
    else:
        tail = (out or "").strip().splitlines()[-2:]
        add("F1 分析引擎", "❌", "模块齐备但冒烟失败：" + " / ".join(tail))


def summarize(json_mode: bool) -> int:
    hard = [r for r in ROWS if r[1] == "❌"]
    warn = [r for r in ROWS if r[1] == "⚠️"]

    if json_mode:
        print(json.dumps({
            "version": local_version(),
            "ready": not hard,
            "hard": [{"item": a, "detail": c} for a, _, c in hard],
            "warn": [{"item": a, "detail": c} for a, _, c in warn],
            "rows": [{"item": a, "status": b, "detail": c} for a, b, c in ROWS],
        }, ensure_ascii=False, indent=2))
    else:
        print("=" * 64)
        print(f"preflight · 指数投资分析技能 v{local_version()}")
        print("=" * 64)
        for item, st, detail in ROWS:
            print(f"  {st}  {item:<14} {detail}")
        print("-" * 64)
        if hard:
            print(f"  结论：不可无人值守 —— {len(hard)} 项硬缺口")
        elif warn:
            print(f"  结论：可跑，{len(warn)} 项需注意")
        else:
            print("  结论：全部就绪")
        # 这段「开工须知」是刻意留在这里的，不是装饰。
        # 本环境没有「自动加载 AGENTS.md」的记忆机制，任何一段新对话都不会自己
        # 去读仓库根的那份须知。preflight 是每段对话开工必跑的一步，把这几行挂在
        # 它的输出末尾，是让「用户只报指数名就能跑」这条规矩被看见的唯一硬手段。
        # 钩子没挂上时，用户敲裸指数词会得到「command not found」——
        # 从用户视角就是「功能坏了」。这里当场提醒，而不是等他撞墙再查。
        if not _hook_installed():
            warn.append("shell 钩子未安装：敲裸指数词会报 command not found")
            print("  ⚠️  「敲指数词直接跑」没生效（~/.zshrc 里没有源入段）")
            print("      先跑一次：python3 install_shell.py")
        print("=" * 64)
        print("  开工须知（详见仓库根 AGENTS.md）")
        print("    · 用户只报指数名/代码/简称，就是在让你跑；直接敲那个词本身")
        print("      （敲 `沪深300`，不是 `zhisu 沪深300`，也不是 `python3 run.py 沪深300`）")
        print("    · 不要反问用哪条命令，不要教用户敲命令，不要替他猜歧义")
        print("    · 多义时会自己列候选；人不在终端则打印可直接复制的代码")

    return 1 if hard else (2 if warn else 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-network", action="store_true",
                    help="跳过 token 真实校验（离线环境用）")
    args = ap.parse_args()

    global NO_NETWORK
    NO_NETWORK = args.no_network

    check_alignment()
    check_worktree()
    check_hooks()
    check_selfcheck()
    check_token()
    check_engine()
    return summarize(args.json)


if __name__ == "__main__":
    sys.exit(main())
