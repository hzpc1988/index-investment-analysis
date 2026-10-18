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
  E 数据源凭证：LIXINGER_TOKEN（没有则只能跑离线口径，不能取数）
  F 编排依赖：analyze.py 是否已实现（P0 前不存在，如实说）

用法：
  python3 preflight.py           # 人读
  python3 preflight.py --json    # 机读（上层编排消费）

退出码：0 全部通过 / 1 有 ❌ / 2 仅 ⚠️
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent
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
    rc3, counts = run(["git", "rev-list", "--left-right", "--count", "HEAD...origin/HEAD"])
    if rc3 != 0:
        add("A1 远比对", "⚠️", f"v{lv}；无法比较分支（可能无 origin/HEAD）")
        return
    try:
        ahead, behind = [int(x) for x in counts.split()[:2]]
    except ValueError:
        add("A1 远比对", "⚠️", f"v{lv}；返回异常：{counts.strip()[:60]}")
        return
    if behind > 0:
        add("A1 真源对齐", "❌", f"本地 v{lv} 落后远端 {behind} 个提交 —— 先 python3 bootstrap.py --pull-only")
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
    tok = os.environ.get("LIXINGER_TOKEN", "").strip()
    cred = pathlib.Path.home() / ".lixinger_token"
    if tok:
        add("E1 理杏仁 token", "✅", "环境变量 LIXINGER_TOKEN 已设置")
    elif cred.exists():
        add("E1 理杏仁 token", "✅", f"读取 {cred}")
    else:
        add("E1 理杏仁 token", "⚠️", "未设置 —— 只能跑离线统计，不能取数（export LIXINGER_TOKEN=…）")


# ---------- F ----------
def check_engine():
    """区分「有入口」与「能出报告」——入口存在不等于功能实现（防止假就绪）。"""
    top = BASE / "analyze.py"
    if not top.exists():
        add("F1 分析引擎", "❌", "analyze.py 不存在")
        return
    txt = top.read_text(encoding="utf-8", errors="replace")
    if "未实现" in txt or "P0 未开工" in txt:
        add("F1 分析引擎", "❌", "analyze.py 存在但为占位（P0 未开工）—— 只能读方案，不能出报告")
    else:
        add("F1 分析引擎", "✅", "analyze.py 已实现")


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

    return 1 if hard else (2 if warn else 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    check_alignment()
    check_worktree()
    check_hooks()
    check_selfcheck()
    check_token()
    check_engine()
    return summarize(args.json)


if __name__ == "__main__":
    sys.exit(main())
