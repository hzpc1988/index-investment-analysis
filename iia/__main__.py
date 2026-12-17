#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""iia —— 统一 CLI（v82）：一个入口跑全仓库常用命令。

为什么需要：仓库有 30+ 个带 `__main__` 的脚本（分析/预检/同步/批量/CI/发布），
新用户（和 AI）要记不同文件名。Phase C 的目标是 `python -m iia <verb>` 一个入口。

用法：
    python -m iia analyze 沪深300 [--synthetic]
    python -m iia preflight
    python -m iia sync pull | status | push -m "..."
    python -m iia batch coverage | warmup --limit 3
    python -m iia ci [--quick]
    python -m iia version
    python -m iia help

说明：本包只是**转发壳**，不复制任何业务逻辑——逻辑仍只有一份在根目录模块里。
"""
from __future__ import annotations

import importlib
import pathlib
import sys

BASE = pathlib.Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

#: 命令 → 根目录模块
MODULES = {
    "analyze": "analyze",
    "run": "run",
    "preflight": "preflight",
    "sync": "remote_sync",
    "batch": "precompute",
    "ci": "ci_check",
    "release": "release",
}

USAGE = """iia —— 指数投资分析技能统一入口

  python -m iia analyze <指数名或代码> [--synthetic|--offline|--from ...]
  python -m iia preflight                  # 任务启动自检（含 token 真实探活）
  python -m iia sync status|pull|push      # 不依赖 git 的版本同步
  python -m iia batch coverage|warmup      # 557 缓存覆盖/批量抓取
  python -m iia ci [--quick]               # 跨平台本地 CI 闸门
  python -m iia release "说明"              # 发布（需 git + 凭证）
  python -m iia version                    # 打印 VERSION
  python -m iia help                       # 本页

等价关系：`python -m iia analyze X` ≡ `python analyze.py X`；本入口不复制逻辑。
"""


def _version() -> str:
    try:
        return (BASE / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "?"


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("help", "-h", "--help"):
        print(USAGE)
        return 0
    if argv[0] in ("version", "--version", "-V"):
        print(_version())
        return 0

    cmd, rest = argv[0], argv[1:]
    if cmd not in MODULES:
        print(f"✗ 未知命令：{cmd!r}\n\n{USAGE}", file=sys.stderr)
        return 2
    mod = importlib.import_module(MODULES[cmd])

    if cmd == "analyze":
        sys.argv = [str(BASE / "analyze.py")] + rest
        return mod.main()
    if cmd in ("preflight", "release"):
        # 这两个模块的 main() 自己解析 sys.argv
        sys.argv = [f"iia-{cmd}"] + rest
        return mod.main()
    return mod.main(rest)


def _cli() -> int:
    """统一入口壳（v385）：`python -m iia <verb>` 开始前与结束后统一清理一次。

    内部直接调用各模块 main()，不触发它们自己的命令行壳，所以只清一次、不重入。
    清理问题只写 stderr + 审计，不改变命令返回值或业务输出。
    """
    verb = sys.argv[1] if len(sys.argv) > 1 else "help"
    import iia_cleanup
    return iia_cleanup.run_guarded_cli("iia:" + verb, main)


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(_cli())
