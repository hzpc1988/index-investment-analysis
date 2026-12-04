# -*- coding: utf-8 -*-
"""检查点同步：默认只读对账；--apply 上传变更并删除远端多余受管文件。

不是每次保存自动推，而是 CI 通过后的检查点：
  python sync_checkpoint.py --check
  python sync_checkpoint.py --apply --allow-delete
"""
from __future__ import annotations

import argparse
import subprocess
import sys

import remote_sync


def _sets():
    _, remote = remote_sync.remote_snapshot("main", include_skipped=False)
    local = remote_sync.local_files(remote_sync.BASE)
    changed = sorted(p for p, h in local.items() if p in remote and remote[p]["sha"] != h)
    added = sorted(p for p in local if p not in remote)
    deleted = sorted(p for p in remote if p not in local)
    return changed, added, deleted


def _install_tasks() -> int:
    """安装每日只读对账 + 每周检查点同步。失败显式返回，不静默。"""
    base = str(remote_sync.BASE)
    py = sys.executable
    check = f'"{py}" "{base}\\sync_checkpoint.py" --check'
    apply = f'"{py}" "{base}\\sync_checkpoint.py" --apply --allow-delete --quiet'
    cmds = [
        ["schtasks", "/Create", "/SC", "DAILY", "/TN", "IIA-Sync-Check",
         "/TR", check, "/ST", "09:00", "/F"],
        ["schtasks", "/Create", "/SC", "WEEKLY", "/D", "SUN", "/TN", "IIA-Sync-Apply",
         "/TR", apply, "/ST", "09:30", "/F"],
    ]
    for cmd in cmds:
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            print(f"✗ 任务安装失败：{' '.join(cmd[:4])}：{r.stderr.strip()[:300]}", file=sys.stderr)
            return 1
        print(f"✓ 已安装 {cmd[4]}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Gitee 检查点同步")
    ap.add_argument("--check", action="store_true", help="只读对账（默认）")
    ap.add_argument("--apply", action="store_true", help="CI 通过后上传并受控删除")
    ap.add_argument("--allow-delete", action="store_true",
                    help="允许删除远端受管目录中本地不存在的文件")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--install-task", action="store_true", help="安装 Windows 每日对账/每周同步任务")
    a = ap.parse_args(argv)
    if a.install_task:
        return _install_tasks()
    try:
        changed, added, deleted = _sets()
    except Exception as e:  # noqa: BLE001
        print(f"✗ 远端对账失败：{type(e).__name__}: {e}", file=sys.stderr)
        return 2
    if not a.quiet:
        print(f"变更 {len(changed)} / 新增 {len(added)} / 远端多余 {len(deleted)}")
        for p in (changed + added + deleted)[:30]:
            print("  ", p)
    if not a.apply:
        return 0
    if deleted and not a.allow_delete:
        print("✗ 有远端多余文件；需显式 --allow-delete。", file=sys.stderr)
        return 3
    rc = subprocess.run([sys.executable, "ci_check.py", "--quick"],
                        cwd=str(remote_sync.BASE)).returncode
    if rc != 0:
        print("✗ CI 未通过，拒绝同步。", file=sys.stderr)
        return 4
    cmd = [sys.executable, "remote_sync.py", "push", "-m", "checkpoint: sync",
           "--branch", "main"]
    rc = subprocess.run(cmd, cwd=str(remote_sync.BASE)).returncode
    if rc != 0:
        print(f"✗ 同步失败，remote_sync 退出码 {rc}", file=sys.stderr)
        return rc
    try:
        changed, added, deleted = _sets()
    except Exception as e:  # noqa: BLE001
        print(f"✗ 同步后校验失败：{type(e).__name__}: {e}", file=sys.stderr)
        return 2
    if changed or added or deleted:
        print(f"✗ 同步后仍有差异：改 {len(changed)} 增 {len(added)} 删 {len(deleted)}",
              file=sys.stderr)
        return 5
    print("✓ 检查点同步完成，远端与本地受管树一致。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
