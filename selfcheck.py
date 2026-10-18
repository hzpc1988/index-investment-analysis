#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自检（self-check）：不需要网盘票据、不需要调接口，任何人 clone 后即可跑。

检查三件事：
  1. manifest.json 结构合法、版本与方案一致
  2. engine 统计层回归测试全绿
  3. 方案文档结构完整（版本行、章节编号、交叉引用）

用法：
  python3 selfcheck.py
  python3 selfcheck.py -v

退出码：0 通过 / 1 不通过
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

BASE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

errors: list[str] = []
warns: list[str] = []
oks: list[str] = []


def err(m):
    errors.append(m)


def warn(m):
    warns.append(m)


def ok(m):
    oks.append(m)


# ---------- 1. manifest ----------
def check_manifest():
    p = BASE / "manifest.json"
    if not p.exists():
        err("manifest.json 不存在")
        return None
    try:
        mf = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        err(f"manifest.json 不是合法 JSON：{e}")
        return None

    for k in ("project", "version", "source_of_truth", "docs", "invariants"):
        if k not in mf:
            err(f"manifest 缺字段 {k}")
    if errors:
        return mf

    # 版本必须与方案一致
    plan = BASE / mf["source_of_truth"]
    if not plan.exists():
        err(f"真源文档 {mf['source_of_truth']} 不存在")
        return mf
    txt = plan.read_text(encoding="utf-8")
    mv = re.search(r"\*\*版本\s*(\d+)\*\*", txt)
    if not mv:
        err("方案正文找不到『**版本 N**』")
        return mf
    if int(mv.group(1)) != int(mf["version"]):
        err(f"manifest version={mf['version']} 与方案 v{mv.group(1)} 不一致")

    # docs 里列的文件都得存在
    for d in mf["docs"]:
        for ext in ("md", "html"):
            if ext in d and not (BASE / d[ext]).exists():
                warn(f"docs 声明的 {d[ext]} 不存在（构建后应生成）")

    ok(f"manifest v{mf['version']}，{len(mf['docs'])} 份文档，{len(mf['invariants'])} 条不变量")
    return mf


# ---------- 2. 统计层回归 ----------
def check_engine():
    try:
        from engine.test_stats import run_all
    except Exception as e:  # noqa: BLE001
        err(f"engine 无法导入：{type(e).__name__} {e}")
        return
    passed, failed = run_all()
    for f in failed:
        err(f"回归失败 {f}")
    if not failed:
        ok(f"engine 回归 {passed}/{passed} 通过")


# ---------- 3. 文档结构 ----------
def check_docs():
    for name in ("架构论证方案.md", "论证过程记录.md"):
        p = BASE / name
        if not p.exists():
            err(f"{name} 不存在")
            continue
        t = p.read_text(encoding="utf-8")
        if "\ufffd" in t:
            err(f"{name} 含乱码 U+FFFD")

    plan = BASE / "架构论证方案.md"
    if not plan.exists():
        return
    t = plan.read_text(encoding="utf-8")
    lines = t.split("\n")
    if len(lines) < 3 or not re.match(r"^\*\*版本\s*\d+\*\*", (lines[2] if len(lines) > 2 else "").strip()):
        err("方案第 3 行不是版本行")

    heads = re.findall(r"^#{2,4}\s+([\d.]+)", t, re.M)
    hs = set(heads)
    nums = sorted({int(h.split(".")[1]) for h in heads if h.startswith("3.") and h.count(".") == 1})
    if nums:
        expect = list(range(1, max(nums) + 1))
        if nums != expect:
            err(f"第三章小节编号不连续，缺 {sorted(set(expect) - set(nums))}")
    dangling = {r for r in set(re.findall(r"§([\d.]+)", t)) if r.rstrip(".") not in hs}
    if dangling:
        err(f"交叉引用悬空：{sorted(dangling)}")
    if not dangling:
        ok("方案结构完整（版本行、章节连续、引用无悬空）")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    mf = check_manifest()
    check_engine()
    check_docs()

    for x in oks:
        print(f"  ✓ {x}")
    for x in warns:
        print(f"  ⚠️  {x}")
    for x in errors:
        print(f"  ✗ {x}")

    if errors:
        print(f"\n自检未通过：{len(errors)} 项错误")
        return 1
    print(f"\n自检通过（{len(oks)} 项，{len(warns)} 项提示）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
