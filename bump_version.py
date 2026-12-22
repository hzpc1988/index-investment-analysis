#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bump_version.py —— 只改版本号，不动别的（v60，借鉴 analysis-engine）。

**它存在的唯一理由**：`release.py` 是一条「改动 → 自检 → 同步 → 构建 → 上传 →
提交 → 推送」的整链。但有一类改动**不涉及对外文档**，只需要把版本号推上去：

  · 只改了 `sync.py` 里的一句提示文案；
  · 只补了一个测试；
  · 只动了 `.tdrive.json` 这种位置配置。

  这类改动走整链会连带重建四份文档、重传网盘、写一节论证记录——成本远大于改动本身。
  但它又**必须升版本号**，否则 `pre-commit` 的版本漂移检查会拒绝提交
  （「内容变了 VERSION 未升版」），于是人就想手工 `echo 60 > VERSION` 绕过去——
  而手工改版本号恰恰会漏掉 `manifest.json` 和两份文档的版本行，
  造出「VERSION 是 60、方案还写着 59」的半成品版本。

  **所以给一条合法的窄路**，而不是让人去走违规的歪路。

**关键设计：不自己实现同步逻辑。**
  版本号要落到 `VERSION` / `manifest.json` / 指数投资分析Skill方案 / 论证过程记录 四处，
  `release.py` 里已经有 `sync_version()`（带备份与整体回滚）。本脚本直接 import 它。
  另写一份就是「第二个来源」——v59 那次自检七项全绿、注册副本却停在 v57，
  正是同一个病。**同步逻辑只能有一处。**

用法：
  python3 bump_version.py            # 查看当前版本，不做改动
  python3 bump_version.py 60         # 把全套同步到 v60
  python3 bump_version.py --next     # 当前版本 +1
  python3 bump_version.py 60 --dry-run   # 只报告会改哪些文件

退出码：0 成功 / 1 参数或同步失败。
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

BASE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))


def current() -> int:
    return int((BASE / "VERSION").read_text(encoding="utf-8").strip())


def describe() -> list[str]:
    """列出四处版本载体**此刻**各自写的数字，用于发现「已经不一致」。"""
    rows = []
    rows.append(f"  VERSION                : {current()}")

    mf_p = BASE / "manifest.json"
    try:
        rows.append(f"  manifest.json          : {json.loads(mf_p.read_text(encoding='utf-8')).get('version')}")
    except Exception as e:  # noqa: BLE001
        rows.append(f"  manifest.json          : 读取失败 {type(e).__name__}")

    for name in ("指数投资分析Skill方案.md", "论证过程记录.md"):
        p = BASE / name
        if not p.is_file():
            rows.append(f"  {name:<22} : 文件不存在")
            continue
        # ⚠️ 扫描前 12 行而不是前 3 行：`论证过程记录.md` 的版本行在第 5 行
        #    （标题 + 两条引用说明之后）。第一版只扫 3 行，于是永远报「未找到版本行」——
        #    那会让这个诊断**看起来在工作、实际什么都没看**（新版 L10 「检查器返回空集」
        #    的同一个病）。
        head = p.read_text(encoding="utf-8").splitlines()[:12]
        found = "（未找到版本行）"
        for ln in head:
            if "版本" in ln and any(ch.isdigit() for ch in ln):
                found = ln.strip()[:40]
                break
        rows.append(f"  {name:<22} : {found}")
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ver", nargs="?", type=int, help="目标版本号")
    ap.add_argument("--next", action="store_true", help="当前版本 +1")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    old = current()
    print(f"当前版本载体：")
    for r in describe():
        print(r)

    if a.ver is None and not a.next:
        print("\n未指定目标版本，未做改动。用 `bump_version.py --next` 或 `bump_version.py <数字>`。")
        return 0

    new = a.ver if a.ver is not None else old + 1
    if new < old:
        print(f"\n❌ 拒绝降版（{old} → {new}）。版本是一次全量快照，只增不减。")
        return 1
    if new == old:
        print(f"\n版本已是 v{new}，无需改动。")
        return 0

    print(f"\n版本：v{old} → v{new}")
    if a.dry_run:
        print("  （--dry-run：将改动 VERSION / manifest.json / 指数投资分析Skill方案.md / 论证过程记录.md，此处未落盘）")
        return 0

    # ⚠️ 复用 release.py 的同步函数：它自带「四处全改或全不改」的回滚。
    import release  # noqa: PLC0415

    try:
        release.sync_version(new)
    except Exception as e:  # noqa: BLE001
        print(f"  ✗ 同步失败已整体回滚：{type(e).__name__}: {e}")
        return 1

    print("  ✓ 四处已同步。")
    print("\n接下来：")
    print('  git add -A && git commit -m "chore: bump v%d" && git push origin main' % new)
    print("  （或者直接跑 `python3 release.py \"说明\"` 走完整链路）")
    return 0


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
