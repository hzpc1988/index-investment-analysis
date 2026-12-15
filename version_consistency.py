#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""version_consistency.py —— 版本/文档/代码一致性闸门。

解决的问题：
  1. VERSION / manifest / SKILL / 架构方案 / 论证记录 必须同一个版本号；
  2. 文档内容必须对应 manifest.docs_sha256 指纹；
  3. 代码/文档/配置的当前树必须对应 `version_lock.json` 的指纹。

“更新”：release 时同步版本并重写 lock。
“回退”：必须同时回退 VERSION、manifest、方案/记录、代码和 lock；只回退其中一部分
会被 `--check` 立即拒绝——这是可检测的原子性，不是口头保证。

用法：
  python version_consistency.py --check
  python version_consistency.py --write     # 发布/回退后写锁
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import sys

BASE = pathlib.Path(__file__).resolve().parent
LOCK = BASE / "version_lock.json"
EXCLUDE_DIRS = {".git", "cache", "__pycache__", ".test_tmp", ".pytest_tmp",
                ".pytest_cache", "reports", "reports_screen", "reports_distribution",
                "reports_atlas", "_snapshots", "_sync_conflicts"}
EXCLUDE_FILES = {".tdrive.json", ".gitee_credential", "version_lock.json"}


def version() -> int:
    return int((BASE / "VERSION").read_text(encoding="utf-8").strip())


def carriers() -> dict[str, int | None]:
    out: dict[str, int | None] = {"VERSION": version()}
    try:
        out["manifest"] = int(json.loads((BASE / "manifest.json").read_text(encoding="utf-8"))["version"])
    except Exception:
        out["manifest"] = None
    try:
        m = re.search(r"(?m)^version:\s*(\d+)\s*$", (BASE / "SKILL.md").read_text(encoding="utf-8"))
        out["SKILL"] = int(m.group(1)) if m else None
    except Exception:
        out["SKILL"] = None
    for name, path, pat in (
        ("架构方案", BASE / "架构论证方案.md", r"\*\*版本\s*(\d+)\*\*"),
        ("论证记录", BASE / "论证过程记录.md", r"\*\*版本\s*(\d+)\*\*"),
    ):
        try:
            m = re.search(pat, path.read_text(encoding="utf-8"))
            out[name] = int(m.group(1)) if m else None
        except Exception:
            out[name] = None
    return out


def code_hash() -> str:
    h = hashlib.sha256()
    for p in sorted(BASE.rglob("*")):
        if not p.is_file() or p.name in EXCLUDE_FILES:
            continue
        rel = p.relative_to(BASE)
        if any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        if p.name.startswith(".") and p.name not in (".gitignore", ".gitattributes"):
            continue
        if p.suffix in {".pyc", ".log"}:
            continue
        h.update(str(rel).replace("\\", "/").encode("utf-8"))
        h.update(b"\0")
        h.update(p.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def docs_hash() -> str | None:
    try:
        import precommit_check as pcc
        return pcc.docs_fingerprint(list(pcc.DOC_FILES))
    except Exception:
        return None


def check() -> tuple[bool, list[str], dict]:
    msgs = []
    c = carriers()
    vals = {k: v for k, v in c.items() if v is not None}
    if len(set(vals.values())) != 1:
        msgs.append(f"版本载体不一致：{c}")
    try:
        mf = json.loads((BASE / "manifest.json").read_text(encoding="utf-8"))
        rec = mf.get("docs_sha256")
        live = docs_hash()
        if rec and live and rec != live:
            msgs.append("文档指纹不一致：改了方案/记录但未重记账")
    except Exception as e:  # noqa: BLE001
        msgs.append(f"manifest 读取失败：{type(e).__name__}: {e}")
    cur = code_hash()
    lock = None
    if LOCK.exists():
        try:
            lock = json.loads(LOCK.read_text(encoding="utf-8"))
            if int(lock.get("version", -1)) != c["VERSION"]:
                msgs.append(f"version_lock 版本 {lock.get('version')} ≠ VERSION {c['VERSION']}")
            if lock.get("code_sha256") != cur:
                msgs.append("代码/文档树与 version_lock 不一致（回退不完整或发布未写锁）")
        except Exception as e:  # noqa: BLE001
            msgs.append(f"version_lock 读取失败：{type(e).__name__}: {e}")
    else:
        msgs.append("缺少 version_lock.json（--write 生成）")
    return (not msgs), msgs, {"carriers": c, "lock": lock, "code_sha256": cur}


def write_lock() -> None:
    c = carriers()
    if len(set(v for v in c.values() if v is not None)) != 1:
        raise SystemExit(f"版本载体不一致，拒绝写锁：{c}")
    LOCK.write_text(json.dumps({
        "version": c["VERSION"],
        "docs_sha256": docs_hash(),
        "code_sha256": code_hash(),
        "note": "回退时必须整体恢复 VERSION/manifest/文档/代码/lock，--check 才通过",
    }, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"version_lock.json v{c['VERSION']} 已写入")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args(argv)
    if args.write:
        write_lock()
        return 0
    ok, msgs, info = check()
    print(("✓ 版本/文档/代码锁一致" if ok else "✗ 版本一致性失败"))
    for m in msgs:
        print("  ✗ " + m)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
