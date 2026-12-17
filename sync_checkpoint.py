# -*- coding: utf-8 -*-
"""检查点同步：默认只读对账；--apply 上传变更并删除远端多余受管文件。

不是每次保存自动推，而是 CI 通过后的检查点：
  python sync_checkpoint.py --check
  python sync_checkpoint.py --apply --allow-delete
"""
from __future__ import annotations

import argparse
import pathlib
import subprocess
import sys

import remote_sync


def _token() -> str:
    tok = remote_sync.read_token()
    if tok:
        return tok
    # 本机工作区的私有凭据（不写入仓库、不进 tar）。
    for p in (remote_sync.BASE.parent / "_secrets" / "gitee_credential.txt",
              remote_sync.BASE / "_secrets" / "gitee_credential.txt"):
        try:
            raw = p.read_text(encoding="utf-8").strip()
            if raw:
                from urllib.parse import urlparse
                u = urlparse(raw if raw.startswith("http") else "https://" + raw)
                if u.password:
                    return u.password
        except OSError:
            pass
    return ""


def _sets():
    token = _token() or None
    _, remote = remote_sync.remote_snapshot("main", include_skipped=False, token=token)
    local = remote_sync.local_files(remote_sync.BASE)
    changed = sorted(p for p, h in local.items() if p in remote and remote[p]["sha"] != h)
    added = sorted(p for p in local if p not in remote)
    deleted = sorted(p for p in remote if p not in local)
    return changed, added, deleted


def _install_tasks() -> int:
    """安装每日只读对账 + 每周检查点同步。失败显式返回，不静默。"""
    if sys.platform != "win32":
        print("✗ 当前平台不支持 schtasks；请用 cron/launchd 调用 --check", file=sys.stderr)
        return 1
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
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if r.returncode != 0:
            print(f"⚠️ schtasks 安装失败：{r.stderr.strip()[:200]}", file=sys.stderr)
            return _install_startup()
        print(f"✓ 已安装 {cmd[4]}")
    return 0


def _install_startup() -> int:
    """无 Task Scheduler 权限时，退回用户 Startup 文件夹做登录只读对账。"""
    import os
    appdata = os.environ.get("APPDATA", "")
    if not appdata:
        print("✗ 无 APPDATA，无法安装启动项", file=sys.stderr)
        return 1
    startup = pathlib.Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    startup.mkdir(parents=True, exist_ok=True)
    cmd = startup / "iia-sync-check.cmd"
    log = startup / "iia-sync-check.log"
    script = remote_sync.BASE / "sync_checkpoint.py"
    try:
        cmd.write_text(
            "@echo off\r\n"
            f'"{sys.executable}" "{script}" --check --quiet >> "{log}" 2>&1\r\n',
            encoding="utf-8")
        print(f"✓ 已安装登录只读对账：{cmd}")
        return 0
    except OSError:
        pass
    # Startup 目录被沙箱拒绝时，退回 HKCU Run（仍只读检查）。
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r"Software\Microsoft\Windows\CurrentVersion\Run",
                             0, winreg.KEY_SET_VALUE)
        winreg.SetValueEx(key, "IIA-Sync-Check", 0, winreg.REG_SZ,
                          f'"{sys.executable}" "{script}" --check --quiet')
        winreg.CloseKey(key)
        print("✓ 已安装 HKCU Run 登录只读对账：IIA-Sync-Check")
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"✗ 登录启动项安装失败：{type(e).__name__}: {e}", file=sys.stderr)
        return 1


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
    if not changed and not added and not deleted:
        print("✓ 无差异，无需同步。")
        return 0
    if deleted and not a.allow_delete:
        print("✗ 有远端多余文件；需显式 --allow-delete。", file=sys.stderr)
        return 3
    rc = subprocess.run([sys.executable, "ci_check.py"],
                        cwd=str(remote_sync.BASE)).returncode
    if rc != 0:
        print("✗ CI 未通过，拒绝同步。", file=sys.stderr)
        return 4
    # 同文件差异先做规则裁决；输家已备份到 _sync_conflicts。
    try:
        import sync_resolve
        sync_resolve.resolve(apply=True, prefer="local")
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ 冲突裁决未完成：{type(e).__name__}: {e}", file=sys.stderr)
        return 6
    # R-02 第二道防线：即使有人绕过 remote_sync.local_files，也在上传子进程前
    # 再做一次路径 + 内容级凭据扫描；命中则整次拒绝（不删除远端、不上传）。
    try:
        problems = remote_sync.scan_upload_secrets(changed + added)
    except Exception as e:  # noqa: BLE001
        print(f"✗ 凭据扫描无法完成，拒绝同步：{type(e).__name__}: {e}", file=sys.stderr)
        return 7
    if problems:
        print("✗ 检查点同步前凭据扫描命中敏感文件/内容，拒绝上传：", file=sys.stderr)
        for x in problems[:30]:
            print("  - " + x, file=sys.stderr)
        return 7
    cmd = [sys.executable, "remote_sync.py", "push", "-m", "checkpoint: sync",
           "--branch", "main"]
    env = dict(__import__("os").environ)
    tok = _token()
    if tok:
        env["GITEE_TOKEN"] = tok
    rc = subprocess.run(cmd, cwd=str(remote_sync.BASE), env=env).returncode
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
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
