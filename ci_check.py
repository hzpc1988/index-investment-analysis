#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ci_check.py —— 跨平台最小 CI 闸门（v81，不依赖 git/网络；v395 起 quick 也查版本锁）

为什么需要：v77 及以前「无 CI、无测试配置、无静态检查」（02/05 报告的流程缺陷）。
Gitee Go / GitHub Actions 可以跑，但**本机中文 Windows 没有 git 也没有 CI runner**，
所以先给一条任何环境都能执行的本地闸门；平台 CI 再复用同一套命令。

检查项：
  ① 语法：`compileall`（全仓库）
  ② 版本一致性：VERSION / manifest.version / SKILL.md version 三者相等；
     且两份交付文档（指数投资分析Skill方案.md / 论证过程记录.md）的指纹与
     manifest.docs_sha256 一致（防止「改了文档没升版」）。
  ③ 生成文档版本/路径（docs_current.py --check，quick / 完整模式都跑）
  ④ 版本/文档/代码锁：version_consistency.py --check（**quick 也跑**；
     改任何受控文件却不更新 version_lock.json 会被拦下）
  ⑤ 凭据扫描：`check_no_secret.py`（无 git 时回落到目录遍历；**quick 也跑**）
  ⑥ 平台回归：自动发现 `stats/` 全部测试（仅完整模式；平台 CI 的测试任务直接运行
     `pytest stats`，静态任务运行 `ci_check.py --quick`，不再重复跑静态检查）

用法：
  python ci_check.py --quick     # ① ② ③ ④ ⑤（不含回归；CI 静态任务用）
  python ci_check.py             # 全部 ①–⑥（本地完整闸门；会跑整套 pytest）
退出码：0 通过 / 1 失败
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent

try:
    import config
    config.ensure_utf8_stdio()
except Exception:  # noqa: BLE001
    pass


def _run(cmd: list[str], timeout: int = 600) -> tuple[int, str]:
    # 子进程（docs_current/compileall/check_no_secret/pytest/selfcheck）也用 UTF-8，
    # 否则中文 Windows 默认 GBK 管道会在打印 ✓/中文说明时 UnicodeEncodeError。
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    try:
        r = subprocess.run(cmd, cwd=BASE, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout,
                           env=env)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except FileNotFoundError:
        return -1, f"命令不存在：{cmd[0]}"
    except Exception as e:  # noqa: BLE001
        return -1, f"{type(e).__name__}: {e}"


def step_compile() -> bool:
    # 只编译源码 .py，跳过缓存/报告/测试临时目录：这些目录可能正在被测试写入，
    # 或在 DSH 沙箱里权限不可读，不能让 `compileall .` 因遍历它们而误红。
    skip_dirs = {".git", "__pycache__", ".pytest_tmp", ".test_tmp", ".pytest_cache",
                 "cache", "reports", "_sync_conflicts"}
    files: list[str] = []
    for dp, dns, fns in os.walk(BASE, topdown=True, followlinks=False):
        dns[:] = [d for d in dns
                  if d not in skip_dirs and not d.startswith("reports_")]
        for fn in fns:
            if fn.endswith(".py"):
                files.append(str(pathlib.Path(dp) / fn))
    # v483：不能把全部源文件一次性塞进命令行。隔离门禁副本位于
    # .test_tmp/<hash>/gate_copy 这类较长路径下，新增测试文件后整条命令会
    # 超过 Windows 约 32K 字符上限，CreateProcess 失败会被误报为
    # “命令不存在”。按文件数与字符数分批，仍是全仓语法检查。
    chunks: list[list[str]] = []
    cur: list[str] = []
    cur_chars = len(sys.executable) + 64
    for f in files:
        add = len(f) + 3
        if cur and (len(cur) >= 100 or cur_chars + add > 12000):
            chunks.append(cur)
            cur = []
            cur_chars = len(sys.executable) + 64
        cur.append(f)
        cur_chars += add
    if cur:
        chunks.append(cur)
    ok = True
    out = ""
    for chunk in chunks:
        rc, part = _run([sys.executable, "-m", "compileall", "-q", *chunk], timeout=300)
        out += part
        if rc != 0:
            ok = False
            break
    print(("  ✓" if ok else "  ✗") + " 语法检查（compileall）")
    if not ok:
        print(out[-800:])
    return ok


def step_version() -> bool:
    ok = True
    try:
        ver = int((BASE / "VERSION").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        print("  ✗ VERSION 缺失或非整数")
        return False
    mf = json.loads((BASE / "manifest.json").read_text(encoding="utf-8"))
    if mf.get("version") != ver:
        print(f"  ✗ manifest.version={mf.get('version')} ≠ VERSION={ver}")
        ok = False
    m = re.search(r"(?m)^version:\s*(\d+)\s*$",
                  (BASE / "SKILL.md").read_text(encoding="utf-8"))
    if not m or int(m.group(1)) != ver:
        print(f"  ✗ SKILL.md version={m.group(1) if m else None} ≠ VERSION={ver}")
        ok = False
    # 文档指纹：防止「改了方案/记录却没升版」。唯一实现在 version_consistency，
    # 与 release.py / version_lock 共用同一算法与文件清单。
    try:
        sys.path.insert(0, str(BASE))
        import version_consistency as vc
        live = vc.docs_fingerprint(list(vc.DOC_FILES), base=BASE)
        rec = mf.get("docs_sha256")
        if not live or live != rec:
            print(f"  ✗ 文档指纹不一致（live={str(live)[:12]}… rec={str(rec)[:12]}…）"
                  f"—— 改了方案/记录必须升版并重记账")
            ok = False
    except Exception as e:  # noqa: BLE001
        # 文档指纹算不出来不是「跳过」，是闸门失效：必须失败（fail-closed）。
        print(f"  ✗ 文档指纹检查失败：{type(e).__name__}: {e}")
        ok = False
    if ok:
        print(f"  ✓ 版本一致性 v{ver}")
    return ok


def step_docs_current() -> bool:
    rc, out = _run([sys.executable, "docs_current.py", "--check"], timeout=60)
    ok = rc == 0
    print(("  ✓" if ok else "  ✗") + " 生成文档版本/路径")
    if not ok:
        print(out[-1000:])
    return ok


def step_version_lock() -> bool:
    rc, out = _run([sys.executable, "version_consistency.py", "--check"], timeout=120)
    ok = rc == 0
    print(("  ✓" if ok else "  ✗") + " 版本/文档/代码锁")
    if not ok:
        print(out[-1000:])
        print("  → 改了受控文件后需重建锁：python version_consistency.py --write"
              "（完整发布走 python release.py …）")
    return ok


def step_tests() -> bool:
    # v394：不再用手工白名单——新增的 test_review_*.py 曾因漏登记而不在闸门里。
    # 自动发现整个 stats/，新增测试文件无需再改闸门；当前全量在本地/CI 均通过。
    rc, out = _run([sys.executable, "-m", "pytest", "stats",
                    "-q", "-p", "no:cacheprovider", "-p", "no:tmpdir"], timeout=2400)
    ok = rc == 0
    print(("  ✓" if ok else "  ✗") + " 全量回归（stats/）")
    if not ok:
        print(out[-1500:])
    return ok


def step_secrets() -> bool:
    rc, out = _run([sys.executable, "check_no_secret.py"], timeout=300)
    ok = rc == 0
    print(("  ✓" if ok else "  ✗") + " 凭据明文扫描")
    if not ok:
        print(out[-1200:])
    return ok


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    quick = "--quick" in argv
    if any(a in ("-h", "--help") for a in argv):
        print(__doc__)
        return 0
    print(f"ci_check（{'quick' if quick else 'full'}）")
    # 凭据扫描与版本锁必须始终在闸门里：quick 也不得跳过（M-13/M-18）。
    results = [step_compile(), step_version(), step_docs_current(),
               step_version_lock(), step_secrets()]
    if not quick:
        results += [step_tests()]
    failed = not all(results)
    print("\n" + ("✗ CI 未通过" if failed else "✓ CI 通过"))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
