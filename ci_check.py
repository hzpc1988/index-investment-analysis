#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ci_check.py —— 跨平台最小 CI 闸门（v81，不依赖 git/网络）

为什么需要：v77 及以前「无 CI、无测试配置、无静态检查」（02/05 报告的流程缺陷）。
Gitee Go / GitHub Actions 可以跑，但**本机中文 Windows 没有 git 也没有 CI runner**，
所以先给一条任何环境都能执行的本地闸门；平台 CI 再复用同一套命令。

检查项：
  ① 语法：`compileall`（全仓库）
  ② 版本一致性：VERSION / manifest.version / SKILL.md version 三者相等；
     且四份文档指纹与 manifest.docs_sha256 一致（防止「改了文档没升版」）。
  ③ 平台回归：`pytest stats/test_platform.py`（跨平台/结论单位/路由/缓存/安全）
  ④ 凭据扫描：`check_no_secret.py`（无 git 时回落到目录遍历）

用法：
  python ci_check.py --quick     # 只做 ① ②（秒级；提交前用）
  python ci_check.py             # 全部（CI 用）
退出码：0 通过 / 1 失败
"""
from __future__ import annotations

import json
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
    try:
        r = subprocess.run(cmd, cwd=BASE, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except FileNotFoundError:
        return -1, f"命令不存在：{cmd[0]}"
    except Exception as e:  # noqa: BLE001
        return -1, f"{type(e).__name__}: {e}"


def step_compile() -> bool:
    rc, out = _run([sys.executable, "-m", "compileall", "-q", "."], timeout=300)
    ok = rc == 0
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
    # 文档指纹：防止「改了方案/记录却没升版」
    try:
        sys.path.insert(0, str(BASE))
        import precommit_check as pcc
        live = pcc.docs_fingerprint(list(pcc.DOC_FILES))
        rec = mf.get("docs_sha256")
        if not live or live != rec:
            print(f"  ✗ 文档指纹不一致（live={str(live)[:12]}… rec={str(rec)[:12]}…）"
                  f"—— 改了方案/记录必须升版并重记账")
            ok = False
    except Exception as e:  # noqa: BLE001
        print(f"  ⚠️ 文档指纹检查跳过：{type(e).__name__}: {e}")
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
    return ok


def step_tests() -> bool:
    rc, out = _run([sys.executable, "-m", "pytest",
                    "stats/test_platform.py", "stats/test_number_contract.py", "stats/test_properties.py", "stats/test_backtest.py",
                    "stats/test_cache_gc.py", "stats/test_hygiene.py", "stats/test_distribution_median.py", "stats/test_valuation_order.py", "stats/test_contract_sentinel.py", "stats/test_report_static.py", "stats/test_sync_resolve.py", "stats/test_snapshot_target.py", "stats/test_distribution_cache.py", "stats/test_etf_data.py",
                    "-q", "-p", "no:cacheprovider", "-p", "no:tmpdir"], timeout=600)
    ok = rc == 0
    print(("  ✓" if ok else "  ✗") + " 平台回归（test_platform）")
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
    results = [step_compile(), step_version(), step_docs_current()]
    if not quick:
        results += [step_version_lock(), step_tests(), step_secrets()]
    failed = not all(results)
    print("\n" + ("✗ CI 未通过" if failed else "✓ CI 通过"))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
