#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bootstrap.py —— 换终端/换对话后跑一次，之后零手工

对齐参照项目的「零凭证」设计：仓库公开，**跑任务只需要读**，匿名 HTTPS 即可克隆。
写权限（push 回仓库）是可选能力，只在改方案/代码后才需要。

做五件事（幂等，重复跑无害）：
  ① clone 或 pull 对齐真源（公开仓库，无需任何凭证）
  ② 部署 git hooks（pre-commit / pre-push，恢复强制校验，防换机后裸奔）
  ③ 校验第三方依赖（缺则提示安装命令，不擅自 pip）
  ④ 跑 preflight.py 打印就绪清单
  ⑤ 收尾提示下一步该敲什么

用法：
  python3 bootstrap.py                # 全量初始化
  python3 bootstrap.py --pull-only    # 只对齐（已有仓库时最常用）
  python3 bootstrap.py --no-hooks     # 跳过 hook 部署（CI 场景）

退出码：0 就绪 / 1 有硬缺口
"""
from __future__ import annotations

import argparse
import os
import pathlib
import subprocess
import sys

REPO_NAME = "index-investment-analysis"
HTTPS = f"https://gitee.com/rising-of-the-dragon/{REPO_NAME}.git"

HERE = pathlib.Path(__file__).resolve().parent


def _git_available() -> bool:
    """v79：没有 git 时走 remote_sync（中文 Windows / DSH 是常态，不是异常）。"""
    import shutil
    return shutil.which("git") is not None


def run(cmd, cwd=None, timeout=600):
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:  # noqa: BLE001
        return -1, str(e)


def step_repo(pull_only: bool) -> pathlib.Path:
    """① 定位/克隆/对齐仓库，返回仓库根目录。"""
    print("① 仓库")
    if not _git_available():
        root = HERE if (HERE / "analyze.py").is_file() else (HERE / REPO_NAME)
        print(f"  ↪ 未检测到 git，改用 remote_sync（HTTPS + sha 校验）→ {root}")
        try:
            import remote_sync as rs
            n, total, sha = rs.download_to(root, "main")
        except Exception as e:  # noqa: BLE001
            print(f"  ✗ 安装/更新失败：{type(e).__name__}: {e}")
            raise SystemExit(1)
        print(f"  ✓ remote_sync：更新 {n}/{total} 个文件（远端 {sha[:10]}）")
        return root
    if (HERE / ".git").is_dir():
        root = HERE
        print(f"  ℹ️  当前目录已是仓库：{root}")
    elif (HERE / REPO_NAME / ".git").is_dir():
        root = HERE / REPO_NAME
        print(f"  ℹ️  使用子目录仓库：{root}")
    elif pull_only:
        print(f"  ✗ 当前不是仓库，--pull-only 无法使用。去掉该参数以克隆。")
        raise SystemExit(1)
    else:
        print(f"  ↪ 克隆到 ./{REPO_NAME}/ ...")
        rc, out = run(["git", "clone", "--depth", "1", HTTPS, REPO_NAME], cwd=HERE)
        if rc != 0:
            print(f"  ✗ 克隆失败：{out[:300]}")
            raise SystemExit(1)
        root = HERE / REPO_NAME

    if pull_only or (root / ".git").is_dir():
        rc, out = run(["git", "pull", "--rebase", "--autostash"], cwd=root)
        if rc == 0:
            print("  ✓ 已对齐远端")
        else:
            print("  ⚠️  pull 未成功（本地有改动或离线）：")
            print("      " + out.strip().splitlines()[-1][:200] if out.strip() else "")
    return root


def step_hooks(root: pathlib.Path) -> None:
    """② 部署 hooks。"""
    print("\n② git hooks（提交前强制校验）")
    p = root / "install_hooks.py"
    if not p.exists():
        print("  ⚠️  install_hooks.py 不存在，跳过")
        return
    rc, out = run([sys.executable, str(p)], cwd=root, timeout=60)
    for line in out.strip().splitlines():
        print("  " + line)


def step_deps(root: pathlib.Path) -> None:
    """③ 依赖检查（只提示，不擅自装）。"""
    print("\n③ 依赖")
    ok = True
    r = run([sys.executable, "-c", "import sys; print(sys.version_info[:2])"], timeout=30)
    print(f"  ✓ Python {r[1].strip()}")
    for mod in ("json", "pathlib", "urllib.request"):
        rc, _ = run([sys.executable, "-c", f"import {mod}"], timeout=30)
        if rc != 0:
            print(f"  ✗ 缺标准库 {mod}（异常环境）")
            ok = False
    print("  ℹ️  当前不需第三方库；取数阶段再引入 requests（届时会提示）")
    if not ok:
        print("  ⚠️  环境异常，但未必阻塞自检")


def step_git_identity(root: pathlib.Path) -> None:
    """git 身份兜底：新沙箱常缺 user.name/email，会导致 commit 直接失败。
    只在本仓库内设置（不动全局），已有则跳过。"""
    print("\n②b git 身份")
    if not (root / ".git").is_dir():
        print("  ⚠️  非仓库，跳过")
        return
    for key, val in (("user.name", "index-skill"), ("user.email", "index-skill@local")):
        rc, cur = run(["git", "config", "--local", "--get", key], cwd=root)
        if rc == 0 and cur.strip():
            print(f"  ✓ {key} = {cur.strip()}")
        else:
            run(["git", "config", "--local", key, val], cwd=root)
            print(f"  ↪ 已设置 {key} = {val}（仅本仓库）")


def step_preflight(root: pathlib.Path) -> int:
    print("\n④ 启动自检")
    p = root / "preflight.py"
    if not p.exists():
        print("  ⚠️  preflight.py 不存在")
        return 0
    r = subprocess.run([sys.executable, str(p)], cwd=root)
    return r.returncode


def step_done(root: pathlib.Path) -> None:
    print("\n⑤ 就绪，下一步")
    print("   python3 preflight.py              # 每次新对话开头自检")
    print("   python3 analyze.py 沪深300        # 跑分析（P0 完成后可用）")
    print("   python3 release.py \"说明\"         # 改完方案/代码后唯一发布入口")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pull-only", action="store_true")
    ap.add_argument("--no-hooks", action="store_true")
    args = ap.parse_args()

    print("=" * 60)
    print(f"bootstrap · {REPO_NAME}")
    print("=" * 60)
    root = step_repo(args.pull_only)
    if not args.no_hooks:
        step_hooks(root)
    step_git_identity(root)
    step_deps(root)
    rc = step_preflight(root)
    step_done(root)
    return rc


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
