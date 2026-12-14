#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""analyze.py —— 分析入口（唯一 CLI 契约，方案 §0.2）

三种写法都行，**不必记 `python3` 前缀**：

    python3 analyze.py 沪深300          # 完整写法
    ./analyze.py 沪深300                # 直接执行（已 chmod +x，shebang 生效）
    zhisu 沪深300                       # 装了命令别名后最省事

指数可以给 **名称 / 简称 / 代码**，任一即可：
    沪深300 / 000300 / hs300 / 沪深三百 → cn/000300
    上证指数 / 上证综指 / 000001        → cn/000001
    恒生指数 / HSI / hsi                → hk/HSI
    标普500 / sp500                     → us/.INX

## 输入有歧义时：列候选让人选，不让人重敲命令

    $ ./analyze.py 沪深
    「沪深」能匹配到 2 个指数，请选择：
      1) 沪深300      000300   cn
      2) 沪深B股      1000008  cn
      q) 退出
    请输入序号 [1-2]: 1
    → 继续按 cn/000300 跑

**为什么要这么做**：v32 遇到多义直接报错退出，用户得把整条命令重打一遍，
还常常记不住候选里的代码。列成菜单敲个数字，少一步心智负担，也少一次打错的机会。

非交互环境（管道、CI、`| tee log`）**不会卡住等输入**：直接打印候选并以退出码 2 结束，
提示里给出完整写法，复制即可。

退出码：
  0 成功 / 1 运行失败 / 2 参数或指数名无法识别（含歧义未选）
"""

from __future__ import annotations

import os
import pathlib
import sys

import run as _run

#: 对外暴露的版本标记（由 VERSION 文件决定，非硬编码）
VERSION = _run._read_version()

#: 交互式选菜单最多列几条。超过这个数，菜单本身就成了负担，
#: 不如直接告诉用户「换更精确的名字」。
MAX_CHOICES = 12


def _interactive() -> bool:
    """只有在真人在终端里敲命令时才算交互。

    `python3 analyze.py 沪深 | tee log` 或 CI 里 stdin 不是 tty，
    此时绝不能 `input()`——那会永久挂住、看起来像卡死。
    """
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except Exception:                      # noqa: BLE001
        return False


def _ask(cands) -> str | None:
    """列候选让用户选，返回选中的指数代码；用户放弃则返回 None。"""
    print(f"\n能匹配到 {len(cands)} 个指数，请选择：")
    for i, it in enumerate(cands[:MAX_CHOICES], 1):
        print(f"  {i:>2}) {it.name:<14s} {it.code:<10s} {it.area}")
    print("   q) 退出")
    top = min(len(cands), MAX_CHOICES)
    while True:
        try:
            ans = input(f"请输入序号 [1-{top}]: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if ans.lower() in ("q", "quit", "exit", ""):
            return None
        if ans.isdigit() and 1 <= int(ans) <= top:
            return cands[int(ans) - 1].code
        print("  输入无效，请重试（或 q 退出）。")


def _maybe_auto_update(argv: list[str]) -> None:
    """v85：用户输入指数名时，先把程序静默拉到最新，再跑分析。

    为什么需要：要求用户/AI 每次都先跑 session_start 不现实。装了「入口自更新」后，
    只要这份副本是 remote_sync 安装的（有 `.iia_sync.json`），
    `analyze.py 沪深300` 自己会先 pull 一次最新代码；版本变了就 `execv` 重载。

    边界（不越界）：
      · 只对 remote_sync 安装副本生效，开发副本 / git clone 不动；
      · `--offline` 不动（尊重「只用缓存」意图）；`--help` 不动；
      · `IIA_SKIP_AUTOUPDATE=1` 可关；网络失败静默放过（不能因此跑不了分析）；
      · 更新后重载一次，`IIA_AUTO_UPDATED=1` 防止循环。
    """
    if any(a in ("-h", "--help", "--offline") for a in argv):
        return
    if os.environ.get("IIA_SKIP_AUTOUPDATE", "").strip() not in ("", "0", "false"):
        return
    if os.environ.get("IIA_AUTO_UPDATED", "") == "1":
        return
    base = pathlib.Path(__file__).resolve().parent
    if not (base / ".iia_sync.json").is_file():
        return
    try:
        before = (base / "VERSION").read_bytes()
    except OSError:
        return
    try:
        import remote_sync
        remote_sync.main(["pull", "--quiet", "--ref", "main"])
    except Exception:  # noqa: BLE001
        return
    try:
        after = (base / "VERSION").read_bytes()
    except OSError:
        return
    if after != before:
        os.environ["IIA_AUTO_UPDATED"] = "1"
        print(f"↻ 已自动更新到 v{after.decode('utf-8', 'replace').strip()}"
              f"（原 v{before.decode('utf-8', 'replace').strip()}），重新加载…",
              file=sys.stderr)
        os.execv(sys.executable, [sys.executable, str(base / "analyze.py"), *argv])


def main() -> int:
    # v78：入口统一 UTF-8 输出（中文 Windows / 管道 / CI 下 emoji 不再崩）。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    """先自己拦一次「多义」，能拦下就给菜单；拦不下再交给 run.main。

    为什么不在 run.main 里做：`run.py` 是编排层，职责是「给什么跑什么」；
    问人要不要选、怎么问，属于**入口/交互层**的事。
    v29 曾把展示决策塞进统计层被架构复核判为分层错误，这里不重犯。
    """
    argv = sys.argv[1:]
    _maybe_auto_update(argv)
    if argv and argv[0] in __import__("triggers").ALL:
        import atlas
        return atlas.main(argv)
    # 只处理「第一个非选项参数」——选项（--from 等）原样透传
    target = next((a for a in argv if not a.startswith("-")), None)
    if target:
        try:
            import index_universe as iu
            iu.get_universe().resolve(target)
        except iu.AmbiguousIndex as e:
            if not _interactive():
                # 非交互：绝不阻塞。打印候选 + 可直接复制的写法。
                print(f"❌ {e}", file=sys.stderr)
                print("\n  可选其一后重跑（把第一个词换成下面任一）：", file=sys.stderr)
                for it in e.candidates:
                    print(f"    {it.code}      # {it.name}", file=sys.stderr)
                return 2
            code = _ask(e.candidates)
            if code is None:
                print("已取消。")
                return 2
            # 用选中的代码替换原词，其余参数（--from 等）保持不变
            argv = [code if a == target else a for a in argv]
        except Exception:                  # noqa: BLE001
            # 解析失败（含「清单里没有」）交给 run.main 统一报警，这里不抢话语权
            pass
    return _run.main(argv)


def _cli() -> int:
    """命令行收尾（v384）：单个指数/触发词分析结束（含失败）都强制跑本地卫生清理。

    只挂在 __main__，测试直接调用 analyze.main() 不会触发；IIA_NO_AUTO_CLEANUP=1 可显式关闭。
    """
    rc = 1
    try:
        rc = main()
    finally:
        try:
            import iia_cleanup
            res = iia_cleanup.auto_cleanup("analyze")
            iia_cleanup.report_auto(res)
            if not res.get("ok", False) and rc == 0:
                rc = 1
        except Exception as e:  # noqa: BLE001
            print(f"  ✗ 本地清理异常：{type(e).__name__}: {e}")
            if rc == 0:
                rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(_cli())
