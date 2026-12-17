# -*- coding: utf-8 -*-
"""冲突自动裁决：备份两边、硬门禁、版本优先、任务意图兜底。

默认只读；--apply 才写回本地。
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import pathlib
import shutil
import subprocess
import sys

import remote_sync
import sync_checkpoint

BASE = remote_sync.BASE
CONFLICTS = BASE / "_sync_conflicts"


def _remote_bytes(path: str) -> bytes | None:
    token = sync_checkpoint._token()
    try:
        meta = remote_sync._contents_get(path, "main", token)
        if not meta or not meta.get("content"):
            return None
        return base64.b64decode(meta["content"])
    except Exception:
        return None


def _compile_bytes(name: str, data: bytes) -> bool:
    if not name.lower().endswith(".py"):
        return True
    try:
        compile(data, name, "exec")
        return True
    except Exception:
        return False


def choose(local_ok: bool, remote_ok: bool, local_ver: str,
           remote_ver: str, prefer: str = "local") -> str:
    """可测试的裁决核心：门禁 > 版本 > 任务意图。"""
    if local_ok != remote_ok:
        return "local" if local_ok else "remote"
    if local_ver.isdigit() and remote_ver.isdigit() and local_ver != remote_ver:
        return "local" if int(local_ver) > int(remote_ver) else "remote"
    return "remote" if prefer == "remote" else "local"


def _compile_ok(path: pathlib.Path) -> bool:
    if path.suffix.lower() != ".py":
        return True
    r = subprocess.run([sys.executable, "-m", "py_compile", str(path)],
                       capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return r.returncode == 0


def resolve(*, apply: bool = False, prefer: str = "local") -> list[dict]:
    changed, added, deleted = sync_checkpoint._sets()
    if not changed:
        print("✓ 没有同文件差异。")
        return []
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    root = CONFLICTS / stamp
    records = []
    for rel in changed:
        local_path = BASE / rel
        remote = _remote_bytes(rel)
        if remote is None:
            print(f"⚠️ 无法读取远端 {rel}，保留本地")
            continue
        local_ok = _compile_ok(local_path)
        remote_ok = _compile_bytes(rel, remote)
        if apply:
            remote_path = root / "remote" / rel
            local_backup = root / "local" / rel
            remote_path.parent.mkdir(parents=True, exist_ok=True)
            local_backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(local_path, local_backup)
            remote_path.write_bytes(remote)
        lv = (BASE / "VERSION").read_text(encoding="utf-8").strip()
        # 远端版本从 manifest 取；取不到按本地版本。
        try:
            rv = json.loads(_remote_bytes("manifest.json") or b"{}").get("version", lv)
            rv = str(rv)
        except Exception:
            rv = lv
        winner = choose(local_ok, remote_ok, lv, rv, prefer)
        records.append({"path": rel, "local_ok": local_ok, "remote_ok": remote_ok,
                        "local_version": lv, "remote_version": rv, "winner": winner})
        if apply and winner == "remote":
            local_path.write_bytes(remote)
        print(f"{'APPLY' if apply else 'DRY'} {rel}: {winner}")
    if apply:
        root.mkdir(parents=True, exist_ok=True)
        (root / "decision.json").write_text(json.dumps(records, ensure_ascii=False, indent=2),
                                            encoding="utf-8", newline="\n")
    return records


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="同步冲突裁决（默认只读）")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--prefer", choices=("local", "remote"), default="local")
    a = ap.parse_args(argv)
    try:
        resolve(apply=a.apply, prefer=a.prefer)
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"✗ 冲突裁决失败：{type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
