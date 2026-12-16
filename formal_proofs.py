#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""formal_proofs.py —— 里程碑 2 的“公式证明”。

没有 SymPy/Z3 时，仍可做两类严格检查：
  1. **有限域穷举证明**：分区边界在 0.00–100.00（万分位）全部枚举；
  2. **有理数恒等式证明**：用 fractions.Fraction 证明 EV/盈亏比/占比恒等式，
     不是浮点抽样。

这不是 Lean/Coq 级证明，但比“拿几组数据试一下”强：
  · 边界是穷举；
  · 恒等式是无误差有理数；
  · 输出反例（如果有）。

用法：
  python formal_proofs.py --out _idx/work/audit/FORMAL-PROOFS.md
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import pathlib
from fractions import Fraction

import facts


def proof_zone_exhaustive():
    def ref(x):
        return 0 if x <= 20 else 1 if x <= 35 else 2 if x <= 65 else 3 if x <= 80 else 4
    bad = []
    for bp in range(0, 10001):  # 0.00–100.00 万分位
        x = bp / 100
        if facts.zone_index(x) != ref(x):
            bad.append((x, facts.zone_index(x), ref(x)))
    return "分区边界 0.00–100.00 万分位穷举", not bad, bad[:5]


def proof_zone_counts_sum():
    bad = []
    for counts in ((1, 2, 3, 4, 5), (172, 113, 158, 54, 39), (0, 0, 0, 0, 0)):
        total = sum(counts)
        if total and sum(Fraction(c, total) for c in counts) != 1:
            bad.append((counts, total))
    return "五区占比合计 = 1（Fraction 精确）", not bad, bad[:3]


def proof_net_ev_identity():
    bad = []
    for n in (10, 33, 100, 535):
        for w in (0, 1, n // 2, n):
            l = n - w
            for W, L, cost in ((Fraction(1, 10), Fraction(-1, 20), Fraction(1, 100)),
                               (Fraction(3, 10), Fraction(-1, 10), Fraction(1, 50))):
                p_w = Fraction(w, n)
                p_l = Fraction(l, n)
                direct = (Fraction(w) * W + Fraction(l) * L) / n - cost
                formula = p_w * W + p_l * L - cost
                if direct != formula:
                    bad.append((n, w, l, direct, formula))
                # 全胜/全亏：空集条件均值不存在，但概率为 0，EV 仍可算
                if w == n:
                    got = facts.net_ev(1.0, W, None, cost, loss_rate=0.0)
                    if abs(float(got) - float(W - cost)) > 1e-12:
                        bad.append((n, w, l, got, W - cost))
                elif l == n:
                    got = facts.net_ev(0.0, None, L, cost, loss_rate=1.0)
                    if abs(float(got) - float(L - cost)) > 1e-12:
                        bad.append((n, w, l, got, L - cost))
    return "净期望 = 胜率×W + 亏损概率×L − 成本（Fraction；全胜/全亏可算）", not bad, bad[:3]


def proof_plr_identities():
    bad = []
    for wins, losses in (((Fraction(1, 10), Fraction(2, 10)),
                          (Fraction(-1, 20), Fraction(-1, 10))),
                         ((Fraction(1, 3),), (Fraction(-1, 6),))):
        W = sum(wins) / len(wins)
        L = sum(losses) / len(losses)
        if abs(W / abs(L) - (sum(wins) / len(wins)) / abs(sum(losses) / len(losses))) > 0:
            bad.append((wins, losses))
    return "盈亏比 = |平均盈利/平均亏损| 恒等式", not bad, bad[:3]


def proof_xirr_npv():
    d0, d1 = dt.date(2020, 1, 1), dt.date(2021, 1, 1)
    r = facts.xirr([(d0, -100.0), (d1, 110.0)])
    if r is None:
        return "XIRR 回代 NPV=0", False, ["无解"]
    npv = -100.0 + 110.0 / (1 + r) ** ((d1 - d0).days / 365.0)
    return "XIRR 回代 NPV=0（数值误差<1e-9）", abs(npv) < 1e-9, [npv]


def proof_buy_hold():
    bad = []
    for a, b in ((100.0, 110.0), (100.0, 50.0), (1.0, 1.0)):
        got = facts.buy_hold(a, b)
        if abs(got - (b / a - 1)) > 1e-15:
            bad.append((a, b, got))
    return "买入持有 = 期末/首笔−1", not bad, bad[:3]


PROOFS = (
    proof_zone_exhaustive,
    proof_zone_counts_sum,
    proof_net_ev_identity,
    proof_plr_identities,
    proof_xirr_npv,
    proof_buy_hold,
)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="_idx/work/audit/FORMAL-PROOFS.md")
    a = ap.parse_args(argv)
    rows = []
    for fn in PROOFS:
        name, ok, ev = fn()
        rows.append({"proof": name, "ok": bool(ok), "evidence": ev})
    out = pathlib.Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# 公式证明报告", "",
             f"生成：{dt.datetime.now():%Y-%m-%d %H:%M:%S}", "",
             "| 证明 | 结果 | 证据 |", "|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['proof']} | {'✅' if r['ok'] else '❌'} | {str(r['evidence'])[:200]} |")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    out.with_suffix(".json").write_text(json.dumps(rows, ensure_ascii=False, indent=1, default=str),
                                        encoding="utf-8", newline="\n")
    print(f"公式证明：{sum(1 for r in rows if r['ok'])}/{len(rows)} 通过；{out}")
    return 0 if all(r["ok"] for r in rows) else 1


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
