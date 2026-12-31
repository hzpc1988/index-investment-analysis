#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""session_start.py —— 会话开场一条命令，尽量零手动（v83）

设计目标（用户原话）：「全自动，少手动，没手动」。
这条命令把「新对话/新终端」开场的四件事串起来：

  ① 程序对齐：`remote_sync.pull`（不依赖 git；只在本机是从 remote_sync 安装的副本时自动做）
  ② token 自恢复：本机没有 token 时，按 IIA_TOKEN_FILE / IIA_TOKEN_URL 私有渠道取回
  ③ 预检：跑 `preflight.py`（真实探活 token / 版本 / 引擎）
  ④ 汇总：明确「就绪」或「缺什么」，并给出**平台相关的下一步**

用法：
  python session_start.py                 # 全自动（推荐给任何 AI 的开场命令）
  python session_start.py --no-update     # 跳过程序对齐
  python session_start.py --token-file /tmp/lixinger_token.txt
                                          # 平台已把私有 token 文件下载到本地时，直接导入
  python session_start.py --json          # 机器可读汇总（给 AI 判断用）

退出码：0 就绪 / 1 有缺口（缺 token、预检未过）
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))


def _out(msg: str = "") -> None:
    print(msg)


def step_update(enabled: bool) -> str:
    if not enabled:
        return "skipped"
    # 只在「用 remote_sync 安装出来的副本」上自动对齐；开发副本里有本地改动，
    # 自动覆盖会吃掉工作区（pull 有本地改动保护，但开发副本没有同步状态文件）。
    if not (BASE / ".iia_sync.json").is_file():
        _out("① 程序对齐：跳过（不是 remote_sync 安装的副本；开发副本请手动 pull）")
        return "skipped"
    try:
        import remote_sync
        rc = remote_sync.main(["pull", "--quiet", "--ref", "main"])
        _out(f"① 程序对齐：{'✓ 已尝试对齐' if rc == 0 else '⚠️ 对齐有告警'}")
        return "ok" if rc == 0 else "warn"
    except Exception as e:  # noqa: BLE001
        _out(f"① 程序对齐：⚠️ 跳过（{type(e).__name__}: {e}）")
        return "warn"


def ready_state(token: str, pre_rc: int) -> bool:
    """v91：preflight 退出码 2 表示「可跑，有提示」，不是未就绪。

    preflight 的约定：0=全绿，1=有硬缺口，2=只有提示（B1 非 git、C1 未装 hooks、E2 池空等）。
    之前 session_start 把 rc!=0 一律判「未就绪」——WorkBuddy 的 v89 预检明明写着
    「结论：可跑，3 项需注意」，session_start 却说未就绪，两者自相矛盾。
    """
    return token == "ok" and pre_rc in (0, 2)


def step_version_check() -> str:
    """v88：本地 vs Gitee main 的版本一致性（不依赖 git）。

    用户要求「必须和 Gitee 最新版保持一致」——这一步把它显式化：
    落后就报警并尝试自更新（安装副本），不再让「读着旧版却没人知道」发生。
    """
    local = "?"
    try:
        local = (BASE / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        pass
    import urllib.request
    url = ("https://gitee.com/rising-of-the-dragon/"
           "index-investment-analysis/raw/main/VERSION")
    try:
        with urllib.request.urlopen(url, timeout=8) as r:
            remote = r.read().decode("utf-8", "replace").strip()
    except Exception:  # noqa: BLE001
        _out(f"版本检查：⚠️ 取不到远端 VERSION（本地 v{local}；离线/网络受限）")
        return "unknown"
    try:
        cmp = int(remote) - int(local)
    except ValueError:
        cmp = 0
    if cmp <= 0:
        _out(f"版本检查：✓ 本地 v{local} 与远端 v{remote} 一致"
             if cmp == 0 else f"版本检查：本地 v{local} 领先远端 v{remote}（未发布）")
        return "ok" if cmp == 0 else "ahead"
    _out(f"版本检查：❌ 本地 v{local} 落后远端 v{remote}")
    if (BASE / ".iia_sync.json").is_file():
        try:
            import remote_sync
            remote_sync.main(["pull", "--quiet", "--ref", "main"])
            after = (BASE / "VERSION").read_text(encoding="utf-8").strip()
            if after != local:
                _out(f"  ✓ 已自动对齐到 v{after}（入口自更新）")
                return "ok"
        except Exception:  # noqa: BLE001
            pass
    _out("  请运行：python remote_sync.py pull（或重新安装）")
    return "behind"


def step_token(token_file: str | None) -> str:
    import config
    try:
        config.read_token()
        _out("② token：本机已有配置（预检会做真实探活）")
        return "ok"
    except config.TokenMissing:
        pass
    if token_file:
        try:
            import token_restore
            tok = token_restore.parse_token(
                pathlib.Path(token_file).read_text(encoding="utf-8", errors="replace"))
            if tok:
                p = token_restore.install(tok)
                _out(f"② token：✓ 已从 {token_file} 导入（{token_restore.mask(tok)}）→ {p}")
                return "ok"
            _out(f"② token：✗ {token_file} 里解析不出 token")
        except OSError as e:
            _out(f"② token：✗ 读不到 {token_file}：{e}")
        return "missing"
    try:
        import token_restore
        ok, msg = token_restore.auto_restore()
        _out(("② token：✓ " if ok else "② token：⚠️ ") + msg)
        return "ok" if ok else "missing"
    except Exception as e:  # noqa: BLE001
        try:
            import token_restore
            detail = token_restore._scrub(
                f"{type(e).__name__}: {e}",
                os.environ.get(token_restore.ENV_URL, ""),
                os.environ.get(token_restore.ENV_HEADER, ""),
            )
        except Exception:  # noqa: BLE001
            detail = type(e).__name__
        _out(f"② token：✗ 私有渠道恢复异常：{detail}")
        return "missing"


def step_preflight(enabled: bool) -> int:
    if not enabled:
        return 0
    _out("③ 预检：")
    try:
        r = subprocess.run([sys.executable, str(BASE / "preflight.py")],
                           cwd=str(BASE))
        return r.returncode
    except Exception as e:  # noqa: BLE001
        _out(f"   ✗ 预检无法启动：{type(e).__name__}: {e}")
        return 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="session_start.py",
        description="会话开场一条命令：程序对齐 + token 自恢复 + 预检（v83）")
    ap.add_argument("--no-update", action="store_true", help="跳过程序对齐")
    ap.add_argument("--no-preflight", action="store_true", help="跳过 preflight")
    ap.add_argument("--no-version-check", action="store_true",
                    help="跳过本地 vs Gitee main 的版本一致性检查")
    ap.add_argument("--token-file", help="平台已下载的私有 token 文件路径")
    ap.add_argument("--json", action="store_true", help="输出机器可读汇总")
    ap.add_argument("--no-cleanup", action="store_true", help="兼容旧参数；会话开场默认不清理")
    ap.add_argument("--cleanup", action="store_true",
                    help="显式执行一次本地维护清理（默认不清理；分析入口也从不清理）")
    args = ap.parse_args(argv)

    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass

    ver = "?"
    try:
        ver = (BASE / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        pass
    _out(f"指数投资分析技能 · 会话开场（v{ver}）")
    update = step_update(not args.no_update)
    version = "skipped" if args.no_version_check else step_version_check()
    token = step_token(args.token_file)
    pre_rc = step_preflight(not args.no_preflight)
    # 只读检查点对账：有漂移只告警，不在会话启动时自动改远端。
    try:
        subprocess.run([sys.executable, str(BASE / "sync_checkpoint.py"), "--check", "--quiet"],
                       cwd=str(BASE), timeout=30, check=False)
    except Exception:
        pass
    # 事件触发：只读卫生检查；不删除、不改变任何文件。
    try:
        import hygiene
        _h = hygiene.check(quiet=True)
        if _h.errors:
            _out("⚠️ 仓库卫生检查发现安全风险：" + "；".join(_h.errors[:3]))
    except Exception:
        pass

    # v487 职责收口：会话开场默认只做只读 hygiene；清理必须显式 --cleanup，
    # 或由维护者运行 python iia_cleanup.py --apply。失败不改变就绪判定/返回码。
    cleanup_status = "skipped"
    cleanup_ok = True
    if args.cleanup and not args.no_cleanup:
        try:
            import iia_cleanup
            _cr = iia_cleanup.auto_cleanup("session_start")
            if not _cr.get("skipped"):
                iia_cleanup.report_auto(_cr, _out)
                cleanup_ok = bool(_cr.get("ok"))
                cleanup_status = "ok" if cleanup_ok else "failed"
        except Exception as e:  # noqa: BLE001
            cleanup_ok = False
            cleanup_status = "failed"
            _out(f"  ✗ 本地清理异常：{type(e).__name__}: {e}")

    ready = ready_state(token, pre_rc)
    _out("")
    if ready:
        if pre_rc == 2:
            _out("✓ 就绪（有提示但无硬缺口）：可以直接跑指数名，AI 请直接开跑。")
            _out("  提示项按 preflight 输出处理（常见：B1 非 git / C1 未装 hooks / E2 池空）。")
        else:
            _out("✓ 就绪：可以直接跑指数名（AI 请直接开跑，不要反问用户）。")
        if not cleanup_ok:
            _out("  ⚠ 本地清理未完成：已写审计并保留失败记录，但不影响上面的就绪判定与主功能。")
    else:
        _out("⚠️ 未就绪。缺什么：")
        if version == "behind":
            _out("  · 版本：本地落后 Gitee main —— 文档/代码都可能不是最新，先 remote_sync pull。")
        if token != "ok":
            _out("  · token：本机没有可用 token。")
            _out("    平台有项目网盘/文件下载工具时（WorkBuddy 等）：把私有的 "
                 "`lixinger_token.txt`（一行纯 token）放到项目网盘，会话开场下载到临时路径后跑：")
            _out("      python token_restore.py --from-file <下载路径>")
            _out("    平台支持环境变量/secret 时：设 IIA_TOKEN_URL（私有 https）或 LIXINGER_TOKEN。")
            _out("    都没有才让用户贴一次 token（写入 ~/.lixinger_tokens，一行纯 token）。")
        if pre_rc != 0:
            _out("  · 预检未过：按上面 preflight 输出的 ❌/⚠️ 项处理。")
        if not cleanup_ok:
            _out("  · 本地清理未完成：按上面 ✗ 项处理后重跑，不能视为清理完成。")
    if args.json:
        pre_status = "blocked" if pre_rc == 1 else ("warn" if pre_rc == 2 else "clean")
        print(json.dumps({"version": ver, "update": update, "version_check": version,
                          "token": token, "preflight_rc": pre_rc,
                          "preflight_status": pre_status, "cleanup": cleanup_status,
                          "ready": ready},
                         ensure_ascii=False))
    return 0 if ready else 1


if __name__ == "__main__":
    sys.exit(main())
