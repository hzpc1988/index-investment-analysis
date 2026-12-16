#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""nightly_audit.py —— 夜间全量审计入口（里程碑 3）。

一次执行：
  1. number_audit（67 项）；
  2. fault_injection（审计抓错能力）；
  3. formal_proofs（公式/边界）；
  4. snapshot verify（最新快照）；
  5. selfcheck。

CI 每次提交只跑快速测试；本脚本用于 nightly / 发版前全量验收。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent


def run(name: str, cmd: list[str]) -> dict:
    r = subprocess.run(cmd, cwd=BASE, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return {"step": name, "returncode": r.returncode,
            "tail": ((r.stdout or "") + (r.stderr or ""))[-1200:]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--f1", required=True)
    ap.add_argument("--f2", required=True)
    ap.add_argument("--f3", required=True)
    ap.add_argument("--snapshot", default="")
    ap.add_argument("--out", default="_idx/work/audit/NIGHTLY.md")
    a = ap.parse_args(argv)
    steps = []
    steps.append(run("number_audit", [sys.executable, "number_audit.py",
                                      "--f1", a.f1, "--f2", a.f2, "--f3", a.f3,
                                      "--out", "_idx/work/audit/NUMBER-AUDIT.md"]))
    steps.append(run("fault_injection", [sys.executable, "fault_injection.py",
                                          "--f1", a.f1, "--f2", a.f2, "--f3", a.f3,
                                          "--out", "_idx/work/audit/FAULT-INJECTION.md"]))
    steps.append(run("formal_proofs", [sys.executable, "formal_proofs.py",
                                        "--out", "_idx/work/audit/FORMAL-PROOFS.md"]))
    if a.snapshot:
        steps.append(run("snapshot_verify", [sys.executable, "snapshot.py",
                                              "verify", "--dir", a.snapshot]))
    steps.append(run("selfcheck", [sys.executable, "selfcheck.py"]))
    ok = all(s["returncode"] == 0 for s in steps)
    out = pathlib.Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# 夜间全量审计", "", f"时间：{dt.datetime.now():%Y-%m-%d %H:%M:%S}", "",
             "| 步骤 | 退出码 | 结果 |", "|---|---:|---|"]
    lines += [f"| {s['step']} | {s['returncode']} | {'✅' if s['returncode']==0 else '❌'} |"
              for s in steps]
    lines += ["", "各步骤末尾输出：", ""]
    for s in steps:
        lines += [f"## {s['step']}", "```text", s["tail"], "```", ""]
    out.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    out.with_suffix(".json").write_text(json.dumps(steps, ensure_ascii=False, indent=1),
                                        encoding="utf-8", newline="\n")
    print(f"夜间审计：{sum(1 for s in steps if s['returncode']==0)}/{len(steps)} 通过；{out}")
    return 0 if ok else 1


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
