# -*- coding: utf-8 -*-
"""缓存巡检/清理。默认只报告；--prune-mirror 才删除可安全回收的镜像。

镜像路径：cache/{area}/{code}/{kind}.json
主缓存：  cache/{kind}/{area}/{code}.json
仅当主缓存存在且不旧于镜像时才删除镜像。
"""
from __future__ import annotations

import argparse
import pathlib
import shutil

BASE = pathlib.Path(__file__).resolve().parent
CACHE = BASE / "cache"
MIRROR_AREAS = ("cn", "hk", "us")


def _size(p: pathlib.Path) -> int:
    try:
        return sum(x.stat().st_size for x in p.rglob("*") if x.is_file())
    except OSError:
        return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="缓存巡检（默认只读）")
    ap.add_argument("--prune-mirror", action="store_true", help="删除可安全回收的镜像")
    a = ap.parse_args(argv)
    total = _size(CACHE)
    print(f"cache 总大小：{total / 1024 / 1024:.1f} MB")
    reclaimed = 0
    for area in MIRROR_AREAS:
        root = CACHE / area
        if not root.is_dir():
            continue
        for code_dir in root.iterdir():
            if not code_dir.is_dir():
                continue
            for f in code_dir.glob("*.json"):
                main = CACHE / f.stem / area / f"{code_dir.name}.json"
                if main.is_file() and main.stat().st_mtime >= f.stat().st_mtime:
                    reclaimed += f.stat().st_size
                    if a.prune_mirror:
                        f.unlink(missing_ok=True)
            if a.prune_mirror:
                try:
                    code_dir.rmdir()
                except OSError:
                    pass
    print(f"可回收镜像：{reclaimed / 1024 / 1024:.1f} MB")
    if a.prune_mirror:
        print("已删除可回收镜像。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
