#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 token 定时探测挂到系统上。**幂等，跑多少遍都行。**

## 为什么必须装到系统，而不是「写个说明让人自己挂」

「每天探测一次」这句话写在文档里，等于没写——没人会记得手敲。
它必须变成系统里真实存在的一行调度，明早自己会跑。
这与记录 §8.7 第四条是同一条纪律：**建议不落成机制就等于不存在。**

## 装了去哪

按可用的顺序挑第一个，挑到就停：

1. **cron**（`crontab` 存在）—— 大多数 Linux / macOS
2. **systemd 用户定时器**（`systemctl --user` 可用）—— 无 cron 的发行版
3. 都没有 → 打印**手动挂的方式**并返回非零，绝不假装装好了

被调用的命令是 `python3 token_probe.py --quiet`：
正常什么都不输出，出问题才输出（cron 会把它的输出邮件/日志给你）。

## 撤销

    python3 install_probe.py --uninstall
"""
from __future__ import annotations

import argparse
import os
import pathlib
import shutil
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent
PY = sys.executable or "python3"
CMD = f"{PY} {BASE / 'token_probe.py'} --quiet"
MARK = "指数投资分析-token探测"
SCHEDULE = "17 9 * * *"          # 每天 09:17，避开整点（整点是各种任务的高峰）
UNIT = "zhisu-token-probe"


def _run(args: list[str]) -> tuple[int, str]:
    try:
        r = subprocess.run(args, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=20)
        return r.returncode, (r.stdout + r.stderr).strip()
    except (subprocess.SubprocessError, FileNotFoundError) as e:
        return 1, str(e)


# ---------------------------------------------------------------- cron

def cron_available() -> bool:
    return bool(shutil.which("crontab"))


def cron_install() -> tuple[bool, str]:
    code, cur = _run(["crontab", "-l"])
    if code != 0:
        cur = ""                   # 没装过任何 crontab 时 -l 返回非零，这是正常的
    keep = [ln for ln in cur.splitlines() if MARK not in ln]
    keep.append(f"{SCHEDULE} {CMD}  # {MARK}")
    new = "\n".join(keep).strip() + "\n"
    p = subprocess.run(["crontab", "-"], input=new, text=True,
                       encoding="utf-8", errors="replace",
                       capture_output=True, timeout=20)
    if p.returncode != 0:
        return False, f"写入 crontab 失败：{p.stderr.strip()}"
    return True, f"已写入 crontab（{SCHEDULE}）"


def cron_uninstall() -> tuple[bool, str]:
    code, cur = _run(["crontab", "-l"])
    if code != 0:
        return True, "本来就没有 crontab"
    keep = [ln for ln in cur.splitlines() if MARK not in ln]
    new = "\n".join(keep).strip()
    subprocess.run(["crontab", "-"], input=(new + "\n" if new else ""),
                   text=True, encoding="utf-8", errors="replace",
                   capture_output=True, timeout=20)
    return True, "已从 crontab 移除"


# ---------------------------------------------------------------- systemd

def systemd_available() -> bool:
    if not shutil.which("systemctl"):
        return False
    code, out = _run(["systemctl", "--user", "is-system-running"])
    # degraded 也算「能用」：只是别的 unit 有问题，不影响我们注册定时器
    return code == 0 or "degraded" in out.lower() or "running" in out.lower()


def systemd_install() -> tuple[bool, str]:
    d = pathlib.Path.home() / ".config" / "systemd" / "user"
    d.mkdir(parents=True, exist_ok=True)

    (d / f"{UNIT}.service").write_text(
        "[Unit]\n"
        f"Description={MARK}\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"WorkingDirectory={BASE}\n"
        f"ExecStart={PY} {BASE / 'token_probe.py'} --quiet\n",
        encoding="utf-8")

    (d / f"{UNIT}.timer").write_text(
        "[Unit]\n"
        f"Description={MARK}（每天一次）\n\n"
        "[Timer]\n"
        "OnCalendar=*-*-* 09:17:00\n"
        "Persistent=true\n\n"      # 关机错过的那次，开机补跑
        "[Install]\n"
        "WantedBy=timers.target\n",
        encoding="utf-8")

    for args in (["systemctl", "--user", "daemon-reload"],
                 ["systemctl", "--user", "enable", "--now", f"{UNIT}.timer"]):
        code, out = _run(args)
        if code != 0:
            return False, f"{' '.join(args)} 失败：{out}"
    return True, f"已安装 systemd 用户定时器 {UNIT}.timer（每天 09:17）"


def systemd_uninstall() -> tuple[bool, str]:
    _run(["systemctl", "--user", "disable", "--now", f"{UNIT}.timer"])
    d = pathlib.Path.home() / ".config" / "systemd" / "user"
    for n in (f"{UNIT}.timer", f"{UNIT}.service"):
        p = d / n
        if p.is_file():
            p.unlink()
    _run(["systemctl", "--user", "daemon-reload"])
    return True, "已移除 systemd 定时器"


# ---------------------------------------------------------------- 手动说明

def manual_instructions() -> str:
    return (
        "本机既没有 crontab，也没有可用的 systemd 用户实例。\n"
        "请任选一种手动挂（都不依赖本脚本）：\n"
        f"  · 每天一跑：{CMD}\n"
        "  · 想省事就在你的启动脚本 / 任务计划里加这一行；\n"
        "  · 或者把探测挂到已有的自动化平台上，命令同上。\n"
        f"探测本身随时可手敲：{PY} {BASE / 'token_probe.py'}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="安装 token 定时探测（v52）")
    ap.add_argument("--uninstall", action="store_true", help="卸载")
    ap.add_argument("--status", action="store_true", help="只看装在哪，不改动")
    args = ap.parse_args(argv)

    if args.status:
        code, cur = _run(["crontab", "-l"]) if cron_available() else (1, "")
        hit = [ln for ln in cur.splitlines() if MARK in ln]
        unit = pathlib.Path.home() / ".config" / "systemd" / "user" / f"{UNIT}.timer"
        print(f"cron   : {'已挂 ' + hit[0].split('#')[0].strip() if hit else '未挂'}")
        print(f"systemd: {'已挂 ' + str(unit) if unit.is_file() else '未挂'}")
        return 0 if (hit or unit.is_file()) else 1

    if args.uninstall:
        done = []
        if cron_available():
            ok, msg = cron_uninstall()
            done.append(f"cron   : {msg}")
        if systemd_available():
            ok, msg = systemd_uninstall()
            done.append(f"systemd: {msg}")
        for ln in done or ["没有找到可卸载的调度"]:
            print(ln)
        return 0

    if cron_available():
        ok, msg = cron_install()
        print(f"cron   : {msg}")
        if ok:
            print(f"命令   : {CMD}")
            return 0

    if systemd_available():
        ok, msg = systemd_install()
        print(f"systemd: {msg}")
        if ok:
            print(f"命令   : {CMD}")
            return 0

    print(manual_instructions())
    return 3        # 3 = 没装上。绝不返回 0 假装成功（§4.3 L6 的同一条纪律）


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
