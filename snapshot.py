#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""snapshot.py —— 不可变快照（MVP + 可选 payload/restore）。

用法：
  python snapshot.py create --out _snapshots/v159
  python snapshot.py create --out _snapshots/v159 --copy-payload   # 连文件一起复制
  python snapshot.py verify --dir _snapshots/v159
  python snapshot.py restore --dir _snapshots/v159 --yes
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import pathlib
import shutil

BASE = pathlib.Path(__file__).resolve().parent
EXCLUDE = {"cache", "__pycache__", ".test_tmp", "pytest-of-投资部",
           ".pytest_cache", "reports", "reports_screen", "reports_distribution",
           "_snapshots", "_idx"}
EXCLUDE_FILES = {".tdrive.json", ".gitee_credential", "version_lock.json"}


def sha(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def files(include_cache: bool = True) -> list[pathlib.Path]:
    out = []
    for p in BASE.rglob("*"):
        if not p.is_file() or p.name in EXCLUDE_FILES:
            continue
        rel = p.relative_to(BASE)
        if any(part in EXCLUDE for part in rel.parts):
            if not (include_cache and rel.parts[0] == "cache"):
                continue
        if p.suffix in {".pyc", ".log"}:
            continue
        if p.name.startswith(".") and p.name not in (".gitignore", ".gitattributes"):
            continue
        out.append(p)
    return sorted(out)


def create(out: pathlib.Path, include_cache: bool = True,
           copy_payload: bool = False) -> pathlib.Path:
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    entries = {}
    picked = files(include_cache)
    for p in picked:
        rel = str(p.relative_to(BASE)).replace("\\", "/")
        entries[rel] = {"sha256": sha(p), "size": p.stat().st_size}
    mf = {
        "snapshot_version": 1,
        "created_at": dt.datetime.now().isoformat(timespec="seconds"),
        "repo": str(BASE),
        "version": (BASE / "VERSION").read_text(encoding="utf-8").strip(),
        "include_cache": include_cache,
        "payload": "payload/" if copy_payload else None,
        "file_count": len(entries),
        "files": entries,
    }
    if copy_payload:
        for p in picked:
            rel = p.relative_to(BASE)
            dst = out / "payload" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
    (out / "manifest.json").write_text(json.dumps(mf, ensure_ascii=False, indent=1),
                                      encoding="utf-8", newline="\n")
    (out / "README.md").write_text(
        "# 快照\n\n"
        f"- 版本：{mf['version']}\n- 创建：{mf['created_at']}\n"
        f"- 文件数：{len(entries)}\n- 缓存：{'包含哈希' if include_cache else '未包含'}\n"
        f"- payload：{'有，可 restore' if copy_payload else '无，只可 verify'}\n\n"
        "验证：`python snapshot.py verify --dir <本目录>`\n"
        "恢复：`python snapshot.py restore --dir <本目录> --yes`\n",
        encoding="utf-8", newline="\n")
    return out


def verify(snapshot_dir: pathlib.Path) -> int:
    mf = json.loads((snapshot_dir / "manifest.json").read_text(encoding="utf-8"))
    cur = {str(p.relative_to(BASE)).replace("\\", "/"): p
           for p in files(bool(mf.get("include_cache")))}
    bad = []
    for rel, meta in (mf.get("files") or {}).items():
        p = BASE / rel
        if not p.exists():
            bad.append(f"缺失 {rel}")
            continue
        if p.stat().st_size != meta["size"] or sha(p) != meta["sha256"]:
            bad.append(f"变化 {rel}")
    extra = sorted(set(cur) - set((mf.get("files") or {}).keys()))
    if extra:
        bad.extend(f"新增 {x}" for x in extra[:10])
    print(f"快照 v{mf.get('version')}：{len(mf.get('files') or {})} 个文件，问题 {len(bad)}")
    for x in bad[:30]:
        print("  ✗", x)
    return 0 if not bad else 1


def restore(snapshot_dir: pathlib.Path, yes: bool = False) -> int:
    mf = json.loads((snapshot_dir / "manifest.json").read_text(encoding="utf-8"))
    if not mf.get("payload"):
        print("✗ 快照没有 payload，只能 verify，不能 restore")
        return 1
    if not yes:
        print("✗ restore 会覆盖当前仓库文件；加 --yes 才执行")
        return 1
    if verify(snapshot_dir) != 0:
        print("✗ 快照自身校验失败，拒绝恢复")
        return 1
    payload = snapshot_dir / "payload"
    for rel in (mf.get("files") or {}).keys():
        src = payload / rel
        if not src.exists():
            print(f"✗ payload 缺少 {rel}")
            return 1
    for rel in (mf.get("files") or {}).keys():
        dst = BASE / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(payload / rel, dst)
    print(f"✓ 已从快照恢复 {len(mf.get('files') or {})} 个文件")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=("create", "verify", "restore"))
    ap.add_argument("--out", default="_snapshots/latest")
    ap.add_argument("--dir", default="")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--copy-payload", action="store_true")
    ap.add_argument("--yes", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "create":
        print(create(pathlib.Path(a.out), include_cache=not a.no_cache,
                     copy_payload=a.copy_payload))
        return 0
    if a.cmd == "restore":
        return restore(pathlib.Path(a.dir or a.out), yes=a.yes)
    return verify(pathlib.Path(a.dir or a.out))


if __name__ == "__main__":
    raise SystemExit(main())
