#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fault_injection.py —— 故障注入：证明审计确实能抓到错。

不修改真实报告：复制到临时目录，注入已知错误，再调用 number_audit 的审计函数。
输出 FAULT-INJECTION.md / .json，列出每个注入错误是否被抓住。

用法：
  python fault_injection.py --out _idx/work/audit/FAULT-INJECTION.md
"""
from __future__ import annotations

import argparse
import csv
import json
import pathlib
import shutil

import number_audit as na

WORK = pathlib.Path("_fault_tmp")


def _copy_dirs():
    src = pathlib.Path("..").resolve()
    # 由调用方传入真实目录；此函数只建临时目录
    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)


def _load_csv(path: pathlib.Path):
    with path.open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f)), list(csv.DictReader(path.open(encoding="utf-8-sig")).fieldnames)


def _write_csv(path: pathlib.Path, rows, cols):
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def _failed(fn, *args) -> tuple[bool, list[str]]:
    a = na.Audit()
    fn(*args, a)
    return bool(a.failed), [r["check"] for r in a.failed]


def _failed_f2(folder, f1_folder) -> tuple[bool, list[str]]:
    a = na.Audit()
    na.audit_f2(folder, a, f1_folder)
    return bool(a.failed), [r["check"] for r in a.failed]


def run(f1: pathlib.Path, f2: pathlib.Path, f3: pathlib.Path) -> list[dict]:
    _copy_dirs()
    # 复制最小审计产物
    f1c, f2c, f3c = WORK / "f1", WORK / "f2", WORK / "f3"
    shutil.copytree(f1, f1c)
    shutil.copytree(f2, f2c)
    shutil.copytree(f3, f3c)
    results = []

    def add(name, expected, failed, caught):
        fails = list(failed) if isinstance(failed, (list, tuple)) else [str(failed)]
        results.append({"injection": name, "expected_catch": expected,
                        "caught": caught, "audit_failures": fails if caught else []})

    # 1 功能三历史分母 +1
    p = f3c / "history_manifest.json"
    obj = json.loads(p.read_text(encoding="utf-8"))
    obj["history"]["PE"][0]["denom"] += 1
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    failed, caught = _failed(na.audit_f3_history, f3c)
    add("功能三历史分母 +1", "被 history 审计抓住", failed, caught)
    obj["history"]["PE"][0]["denom"] -= 1
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")

    # 2 功能三 CSV 低估占比 +1pp
    p = f3c / "distribution_PE.csv"
    rows, cols = _load_csv(p)
    old = rows[-1]["低估占比"]
    v = float(old.rstrip("%")) + 1.0
    rows[-1]["低估占比"] = f"{v:.2f}%"
    _write_csv(p, rows, cols)
    failed, caught = _failed(na.audit_f3_history, f3c)
    add("功能三五区占比 +1pp", "被 history 审计抓住", failed, caught)
    rows[-1]["低估占比"] = old
    _write_csv(p, rows, cols)

    # 3 功能一净投入 +1 元
    p = next(f1c.glob("*回测明细_PE.csv"))
    rows, cols = _load_csv(p)
    rows[-1]["净投入"] = f"{float(rows[-1]['净投入']) + 1:.2f}"
    _write_csv(p, rows, cols)
    failed, caught = _failed(na.audit_f1, f1c)
    add("功能一净投入 +1 元", "被逐行勾稽抓住", failed, caught)

    # 4 功能一某笔卖出现金流 +100 元（累计列不动）
    rows, cols = _load_csv(p)
    sell = next((r for r in rows if r["动作"] == "卖出"), None)
    if sell:
        sell["发生金额"] = f"{float(sell['发生金额']) + 100:.2f}"
    _write_csv(p, rows, cols)
    failed, caught = _failed(na.audit_f1, f1c)
    add("功能一现金流 +100 元", "被 Σ卖出/累计列交叉抓住", failed, caught)

    # 5 功能二 selected 计数 +1
    p = f2c / "results.json"
    obj = json.loads(p.read_text(encoding="utf-8"))
    obj["counts"]["selected"] += 1
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    failed, caught = _failed_f2(f2c, f1c)
    add("功能二入选计数 +1", "被行数一致性抓住", failed, caught)
    obj["counts"]["selected"] -= 1
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")

    # 6 功能二 ETF 规模改为 0
    p = f2c / "selected.csv"
    rows, cols = _load_csv(p)
    old_size = rows[0]["ETF规模(亿元)"]
    rows[0]["ETF规模(亿元)"] = "0.00 亿"
    _write_csv(p, rows, cols)
    failed, caught = _failed_f2(f2c, f1c)
    add("功能二 ETF 规模=0", "被规模范围抓住", failed, caught)
    rows[0]["ETF规模(亿元)"] = old_size
    _write_csv(p, rows, cols)

    # 7 功能二条件 EV 改动 1e-3
    p = f2c / "results.json"
    obj = json.loads(p.read_text(encoding="utf-8"))
    hit = None
    for r in obj.get("rows") or []:
        c4 = r.get("c4") or {}
        for metric, d in c4.items():
            if isinstance(d, dict) and d.get("best_pair") and d.get("quarters"):
                hit = d["quarters"][0]
                break
        if hit:
            break
    if hit and hit.get("ev_mean_net") is not None:
        hit["ev_mean_net"] += 0.001
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    failed, caught = _failed_f2(f2c, f1c)
    add("功能二条件 EV +0.001", "被条件算术抓住", failed, caught)

    # 8 display manifest 人为标 ambiguous=1
    p = f2c / "display_manifest.json"
    obj = json.loads(p.read_text(encoding="utf-8"))
    obj["ambiguous"] = 1
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    failed, caught = _failed(na.audit_display, f2c, "功能二")
    add("显示清单歧义=1", "被显示审计抓住", failed, caught)

    # 9 出生证数量 -1
    p = f2c / "birth_certificates.json"
    obj = json.loads(p.read_text(encoding="utf-8"))
    obj["count"] = max(0, int(obj.get("count", 0)) - 1)
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    failed, caught = _failed(na.audit_display, f2c, "功能二")
    add("出生证数量 -1", "被出生证数量检查抓住", failed, caught)

    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--f1", default=r"_cs_final_v148")
    ap.add_argument("--f2", default=r"_screen_final_v148")
    ap.add_argument("--f3", default=r"_distribution_v156")
    ap.add_argument("--out", default="_idx/work/audit/FAULT-INJECTION.md")
    a = ap.parse_args(argv)
    res = run(pathlib.Path(a.f1), pathlib.Path(a.f2), pathlib.Path(a.f3))
    out = pathlib.Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# 故障注入报告", "", "| 注入错误 | 预期 | 是否抓住 | 审计失败项 |", "|---|---|---|---|"]
    for r in res:
        lines.append(f"| {r['injection']} | {r['expected_catch']} | "
                     f"{'✅' if r['caught'] else '❌'} | {', '.join(r['audit_failures'])} |")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    out.with_suffix(".json").write_text(json.dumps(res, ensure_ascii=False, indent=1),
                                        encoding="utf-8", newline="\n")
    caught = sum(1 for r in res if r["caught"])
    print(f"故障注入：{caught}/{len(res)} 被抓住；报告 {out}")
    shutil.rmtree(WORK, ignore_errors=True)
    return 0 if caught == len(res) else 1


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
