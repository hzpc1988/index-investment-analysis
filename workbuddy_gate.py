# -*- coding: utf-8 -*-
"""WorkBuddy 固定总开关：更新 → 刷新技能 → 发布校验 → 可选token恢复 → 预检。

任何一步不符合约定返回码，立即停止并返回非零；模型不需要自行拼接多步命令。
只负责门禁，不执行选指/单指数分析，不打印 token。
"""
from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent


def _default_runner(args: list[str]):
    """返回 (returncode, stdout, stderr)；独立函数便于测试替换。"""
    import os
    env = dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env["IIA_NO_AUTO_CLEANUP"] = "1"  # 子入口不叠加清理；由调用顶层负责
    cp = subprocess.run([sys.executable, *args], cwd=str(BASE), env=env,
                        capture_output=True, text=True, encoding="utf-8", errors="replace")
    return cp.returncode, cp.stdout or "", cp.stderr or ""


def build_steps(*, skip_update=False, skip_install=False,
                skip_release_verify=False, skip_preflight=False,
                token_file: str | None = None, hk: bool = False) -> list[dict]:
    steps: list[dict] = []
    if not skip_update:
        steps.append({"name": "update", "args": ["remote_sync.py", "pull", "--ref", "main"],
                      "allowed": (0,)})
    if not skip_install:
        steps.append({"name": "install", "args": ["install.py", "--register-only"], "allowed": (0,)})
    if not skip_release_verify:
        steps.append({"name": "release_verify", "args": ["release_verify.py"], "allowed": (0,)})
    if token_file:
        steps.append({"name": "token_restore",
                      "args": ["token_restore.py", "--from-file", str(token_file)],
                      "allowed": (0,)})
    if not skip_preflight:
        # preflight: 0 全绿；2 只有提示（可跑）；1 有硬缺口，必须停。
        steps.append({"name": "preflight", "args": ["preflight.py"], "allowed": (0, 2)})
    if hk:
        steps.append({"name": "hk_probe", "args": ["token_probe.py", "--area", "hk"],
                      "allowed": (0,)})
    return steps


def run_gate(*, skip_update=False, skip_install=False, skip_release_verify=False,
             skip_preflight=False, token_file: str | None = None, hk: bool = False,
             runner=None, quiet: bool = False) -> dict:
    """顺序执行门禁；返回 {"ok": bool, "steps": [...]}。绝不继续执行失败步骤后的项目。"""
    runner = runner or _default_runner
    if token_file:
        token_file = str(pathlib.Path(token_file).expanduser().resolve())
    steps = build_steps(skip_update=skip_update, skip_install=skip_install,
                        skip_release_verify=skip_release_verify,
                        skip_preflight=skip_preflight, token_file=token_file, hk=hk)
    records: list[dict] = []
    ok = True
    for step in steps:
        if not quiet:
            print(f"▶ {step['name']}", flush=True)
        rc, out, err = runner(step["args"])
        passed = rc in step["allowed"]
        rec = {"name": step["name"], "returncode": rc, "allowed": list(step["allowed"]),
               "ok": passed}
        records.append(rec)
        if passed:
            if rc != 0:
                rec["warnings"] = (out[-4000:] + "\n" + err[-4000:]).strip()
                if not quiet:
                    print(f"⚠ {step['name']} (rc={rc}，仅提示可继续)", flush=True)
                    if out.strip():
                        print(out.rstrip(), flush=True)
                    if err.strip():
                        print(err.rstrip(), file=sys.stderr, flush=True)
            elif not quiet:
                print(f"✓ {step['name']} (rc={rc})", flush=True)
        else:
            ok = False
            rec["stdout"] = out[-4000:]
            rec["stderr"] = err[-4000:]
            if not quiet:
                print(f"✗ {step['name']} 失败 (rc={rc}，允许 {step['allowed']})；已停止", flush=True)
                if out.strip():
                    print(out.rstrip(), flush=True)
                if err.strip():
                    print(err.rstrip(), file=sys.stderr, flush=True)
            break
    return {"ok": ok, "steps": records, "version": _version()}


def _version() -> str:
    try:
        return (BASE / "VERSION").read_text(encoding="utf-8").strip()
    except Exception:  # noqa: BLE001
        return ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="WorkBuddy 固定总开关（全部通过才返回0）")
    ap.add_argument("--token-file", default="", help="项目网盘下载的 lixinger_token.txt 私有临时路径")
    ap.add_argument("--hk", action="store_true", help="额外做一次港股日频额度探测")
    ap.add_argument("--json", action="store_true", help="机器可读结果")
    ap.add_argument("--skip-update", action="store_true", help="仅维护/测试使用")
    ap.add_argument("--skip-install", action="store_true", help="仅维护/测试使用")
    ap.add_argument("--skip-release-verify", action="store_true", help="仅维护/测试使用")
    ap.add_argument("--skip-preflight", action="store_true", help="仅维护/测试使用")
    args = ap.parse_args(argv)
    token_path = str(pathlib.Path(args.token_file).expanduser().resolve()) if args.token_file else ""
    if token_path and not pathlib.Path(token_path).is_file():
        print(f"✗ token 文件不存在：{token_path}（不得输出其内容）", file=sys.stderr)
        return 1
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    result = run_gate(skip_update=args.skip_update, skip_install=args.skip_install,
                      skip_release_verify=args.skip_release_verify,
                      skip_preflight=args.skip_preflight,
                      token_file=token_path or None, hk=args.hk,
                      quiet=args.json)
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif result["ok"]:
        print(f"✓ WorkBuddy 总开关全部通过（v{result['version']}）；现在可执行 atlas.py / analyze.py")
    else:
        print("✗ WorkBuddy 总开关未通过；不得运行分析。", file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
