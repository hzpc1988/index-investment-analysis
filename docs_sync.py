#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""docs_sync.py —— 让「网盘/本地文档」与 Gitee 最新版保持一致（v88）

## 背景（WorkBuddy 现场问题）

WorkBuddy 的项目网盘里存着 v77 的《指数投资分析Skill方案》《论证过程记录》四份文档。
它不知道 Gitee 地址、也没有持久凭证，于是「只会读网盘老版本」。
但本项目的**唯一真源是 Gitee `main`**：网盘只能当镜像/备份，不能当真源。

本工具只做一件事：**把 Gitee main 的两份 md 文档同步到本地**（可选重建 html），
然后你可以用任何私有网盘工具上传这 4 份文件替换旧版。
**它不碰代码、不碰 token、不改 VERSION**（版本号只由 release.py/bump_version.py 管）。

## 用法

    python docs_sync.py --status          # 本地 vs 远端：版本、文档 sha、是否落后
    python docs_sync.py --pull            # 下载远端最新 md（旧文件先备份为 *.bak_vN）
    python docs_sync.py --build           # 用 build_html.py 重新生成两份 html（需 markdown）
    python docs_sync.py --pull --build    # 一条龙

    # 给平台 AI 的完整流程（WorkBuddy/千问等）：
    #   python docs_sync.py --pull --build
    #   → 用你的项目网盘工具上传这 4 份到原目录（旧的先改名 _backup）
    #   → 不必再问用户要仓库地址：地址已写死在本文件里（公开仓库，匿名可读）

退出码：0 一致/成功；1 有文档落后或同步失败。
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = pathlib.Path(__file__).resolve().parent
REPO = "rising-of-the-dragon/index-investment-analysis"
RAW = f"https://gitee.com/{REPO}/raw/main"
DOCS = ("指数投资分析Skill方案.md", "论证过程记录.md")


def _fetch(name: str, timeout: float = 20.0, retries: int = 3) -> bytes | None:
    url = f"{RAW}/{urllib.parse.quote(name)}"
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "iia-docs-sync/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except (urllib.error.URLError, urllib.error.HTTPError) as e:
            last = e
            import time
            time.sleep(0.8 * (i + 1))
    print(f"  ⚠️ 取不到 {name}：{last}", file=sys.stderr)
    return None


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _ver(text: str | None) -> str:
    if not text:
        return "?"
    import re
    m = re.search(r"\*\*版本\s*(\d+)\*\*", text)
    return m.group(1) if m else "?"


def cmd_status() -> int:
    print(f"真源：{RAW}")
    local_ver = "?"
    try:
        local_ver = (BASE / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        pass
    remote_ver_b = _fetch("VERSION")
    remote_ver = remote_ver_b.decode("utf-8", "replace").strip() if remote_ver_b else "?"
    print(f"程序版本：本地 v{local_ver} / 远端 v{remote_ver}")
    behind = False
    for name in DOCS:
        p = BASE / name
        local = p.read_bytes() if p.is_file() else b""
        remote = _fetch(name)
        if remote is None:
            print(f"  {name}: 本地 {len(local)}B，远端取不到")
            continue
        same = _sha(local) == _sha(remote)
        print(f"  {name}: 本地 {len(local)}B / 远端 {len(remote)}B → "
              f"{'一致' if same else '不同（本地旧/被改）'}；本地版本行 v{_ver(local.decode('utf-8', 'replace'))}")
        behind = behind or not same
    if local_ver != remote_ver:
        behind = True
        print("  ⚠️ 程序版本不一致：跑 python remote_sync.py pull（不要只同步文档）")
    print("→ 本地文档落后，请跑：python docs_sync.py --pull --build" if behind else "✓ 本地文档与远端一致")
    return 1 if behind else 0


def cmd_pull() -> int:
    local_ver = "?"
    try:
        local_ver = (BASE / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        pass
    changed = 0
    for name in DOCS:
        remote = _fetch(name)
        if remote is None:
            return 1
        p = BASE / name
        if p.is_file() and p.read_bytes() == remote:
            print(f"  ✓ {name} 已是最新")
            continue
        if p.is_file():
            backup = p.with_name(p.name + f".bak_v{local_ver}")
            backup.write_bytes(p.read_bytes())
            print(f"  ↪ 旧文件已备份：{backup.name}")
        p.write_bytes(remote)
        changed += 1
        print(f"  ✓ 已更新 {name}（{len(remote)}B，版本行 v{_ver(remote.decode('utf-8', 'replace'))}）")
    print(f"✓ 文档同步完成：更新 {changed} 份")
    print("下一步：用私有网盘工具把 指数投资分析Skill方案.md / 论证过程记录.md（及 build 出的 html）"
          "上传到原目录替换旧版；旧版先改名 _backup。")
    return 0


def cmd_build() -> int:
    script = BASE / "build_html.py"
    if not script.is_file():
        print("✗ build_html.py 不存在", file=sys.stderr)
        return 1
    ok = True
    for name in DOCS:
        src = BASE / name
        out = src.with_suffix(".html")
        r = subprocess.run([sys.executable, str(script), str(src), str(out)],
                           cwd=str(BASE), capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if r.returncode != 0:
            ok = False
            print(f"  ✗ 生成 {out.name} 失败（{r.stderr.strip()[-200:]}）")
            print("    需要 markdown：pip install markdown（或先只传 md）")
        else:
            print(f"  ✓ 已生成 {out.name}")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(
        prog="docs_sync.py",
        description="让本地/网盘文档与 Gitee main 最新版一致（v88；不碰代码与 token）")
    ap.add_argument("--status", action="store_true", help="只比对，不写文件")
    ap.add_argument("--pull", action="store_true", help="下载远端最新 md（旧文件备份）")
    ap.add_argument("--build", action="store_true", help="重新生成 html（需 markdown）")
    args = ap.parse_args(argv)
    if args.status:
        return cmd_status()
    rc = 0
    if args.pull:
        rc = max(rc, cmd_pull())
    if args.build:
        rc = max(rc, cmd_build())
    if not (args.pull or args.build):
        print(__doc__)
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
