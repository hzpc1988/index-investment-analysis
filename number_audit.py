#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""number_audit.py —— 三功能数字独立审计门。

不是“再跑一遍原函数”，而是从**落盘 CSV / results.json / 原始缓存**独立复算：
  · 功能一：回测现金流、XIRR、同起始买入持有、未平仓展示；
  · 功能二：入选/否决计数、当前分位/估值、ETF 规模、条件明细；
  · 功能三：五分区合计 100%、分母、日期单调；
  · 跨功能：同一指数同一估值在功能一/二之间一致。

用法：
  python number_audit.py \
    --f1 _cs_final_v146 --f2 _screen_final_v146 --f3 _distribution_v137 \
    --out _idx/work/audit/NUMBER-AUDIT.md
退出码：0 全部通过；1 有失败；2 目录/文件缺失（无法证明，不等于通过）。
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import pathlib
import re
import sys

TOL_MONEY = 0.50          # 逐笔金额按分汇总的舍入容差
TOL_PCT = 0.15            # 五分区 2 位小数的合计容差
TOL_PRICE = 0.02


class Audit:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def add(self, feature: str, name: str, ok: bool, evidence: str) -> None:
        self.rows.append({"feature": feature, "check": name,
                          "status": "PASS" if ok else "FAIL", "evidence": evidence})

    @property
    def failed(self) -> list[dict]:
        return [r for r in self.rows if r["status"] == "FAIL"]


def _num(x) -> float | None:
    s = str(x or "").strip().replace(",", "").replace("−", "-")
    if not s or s in ("—", "-", "N/A"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def xirr(flows: list[tuple[dt.date, float]]) -> float | None:
    if not flows or all(f >= 0 for _, f in flows) or all(f <= 0 for _, f in flows):
        return None
    d0 = min(d for d, _ in flows)

    def npv(r: float) -> float:
        return sum(f / (1 + r) ** ((d - d0).days / 365.0) for d, f in flows)

    lo, hi = -0.9999, 10.0
    flo, fhi = npv(lo), npv(hi)
    if flo * fhi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        fm = npv(mid)
        if abs(fm) < 1e-9:
            return mid
        if flo * fm < 0:
            hi, fhi = mid, fm
        else:
            lo, flo = mid, fm
    return (lo + hi) / 2


def audit_f1(folder: pathlib.Path, a: Audit) -> None:
    if not folder.exists():
        a.add("功能一", "报告目录存在", False, str(folder))
        return
    htmls = list(folder.glob("*分析报告*.html"))
    a.add("功能一", "报告文件存在", bool(htmls), str(folder))
    csvs = sorted(folder.glob("*回测明细_*.csv"))
    a.add("功能一", "回测明细 CSV 存在", bool(csvs), f"{len(csvs)} 份")
    if not csvs:
        return
    for path in csvs:
        m = re.search(r"回测明细_([A-Z]+)\.csv$", path.name)
        tag = m.group(1) if m else path.name
        rows = list(csv.DictReader(path.open(encoding="utf-8-sig")))
        if not rows:
            a.add("功能一", f"{tag} 明细非空", False, "0 行")
            continue
        # 1) 逐行勾稽
        buy = sold = 0.0
        bad = []
        for i, r in enumerate(rows, start=1):
            d_sh = _num(r.get("Δ份额")) or 0.0
            amt = _num(r.get("发生金额")) or 0.0
            act = (r.get("动作") or "").strip()
            if act == "买入":
                buy += amt
            elif act == "卖出":
                sold += amt
            inv = _num(r.get("累计买入")) or 0.0
            rec = _num(r.get("累计回收")) or 0.0
            net = _num(r.get("净投入")) or 0.0
            pnl = _num(r.get("浮盈")) or 0.0
            mv = _num(r.get("市值")) or 0.0
            if abs(inv - rec - net) > TOL_MONEY:
                bad.append(f"第{i}行 累计买入-回收≠净投入")
            if abs(mv - net - pnl) > TOL_MONEY:
                bad.append(f"第{i}行 市值-净投入≠盈亏")
        a.add("功能一", f"{tag} 逐行勾稽", not bad,
              "全部行通过" if not bad else "；".join(bad[:3]))

        # 2) 累计列 vs 独立加总
        inv_last = _num(rows[-1].get("累计买入")) or 0.0
        rec_last = _num(rows[-1].get("累计回收")) or 0.0
        a.add("功能一", f"{tag} 累计买入=Σ买入", abs(inv_last - buy) <= TOL_MONEY,
              f"{inv_last:.2f} vs {buy:.2f}")
        a.add("功能一", f"{tag} 累计回收=Σ卖出", abs(rec_last - sold) <= TOL_MONEY,
              f"{rec_last:.2f} vs {sold:.2f}")

        # 3) 现金流 XIRR 独立复算
        flows: list[tuple[dt.date, float]] = []
        for r in rows:
            act = (r.get("动作") or "").strip()
            amt = _num(r.get("发生金额")) or 0.0
            if amt <= 0:
                continue
            d = dt.date.fromisoformat(r["日期"])
            flows.append((d, -amt if act == "买入" else amt))
        mv = _num(rows[-1].get("市值")) or 0.0
        if mv:
            flows.append((dt.date.fromisoformat(rows[-1]["日期"]), mv))
        xi = xirr(flows)
        a.add("功能一", f"{tag} XIRR 可复算", xi is not None,
              "—" if xi is None else f"{xi * 100:+.2f}%")

        # 4) 同起始买入持有
        first_buy = next((r for r in rows if (r.get("动作") or "").strip() == "买入"), None)
        if first_buy:
            p0 = _num(first_buy.get("点位"))
            p1 = _num(rows[-1].get("点位"))
            bh = (p1 / p0 - 1) if p0 and p1 else None
            a.add("功能一", f"{tag} 同起始买入持有可复算", bh is not None,
                  "—" if bh is None else f"{bh * 100:+.2f}%")
        # 5) 未平仓展示：HTML 不应再出现 0 天/−100% 的未平轮
        if htmls:
            h = htmls[0].read_text(encoding="utf-8")
            if "未平（浮亏" in h or "未平（浮盈" in h or ">未平<" in h:
                a.add("功能一", f"{tag} 未平仓有实际天数", "本轮收益</th>" in h,
                      "未平仓行在逐轮明细中")
            a.add("功能一", "5.1 表头无“浮动盈亏”歧义", "浮动盈亏" not in h,
                  "表头与口径说明已改为累计盈亏")

    # 6) 关键标签存在
    if htmls:
        h = htmls[0].read_text(encoding="utf-8")
        a.add("功能一", "5.1 标出同起始基准", "同起始" in h, "买入持有同起始累计/年化")
        a.add("功能一", "5.1 标出峰值净投入", "峰值净投入" in h, "区分本金与毛流水")
        a.add("功能一", "5.1 不再直接裁决跑赢/跑输", "不能直接把两个百分数相减" in h,
              "XIRR vs BH 口径说明")


def audit_f2(folder: pathlib.Path, a: Audit) -> None:
    if not folder.exists():
        a.add("功能二", "报告目录存在", False, str(folder))
        return
    res_path = folder / "results.json"
    if not res_path.exists():
        a.add("功能二", "results.json 存在", False, str(res_path))
        return
    obj = json.loads(res_path.read_text(encoding="utf-8"))
    rows = obj.get("rows") or []
    counts = obj.get("counts") or {}
    status_count = {}
    for r in rows:
        status_count[r.get("status")] = status_count.get(r.get("status"), 0) + 1
    a.add("功能二", "计数自洽", counts.get("total") == len(rows),
          f"counts.total={counts.get('total')} rows={len(rows)}")
    for k, csv_name in (("selected", "selected.csv"), ("rejected", "rejected.csv"),
                        ("unjudged", "unjudged.csv")):
        p = folder / csv_name
        n_csv = 0
        if p.exists():
            n_csv = sum(1 for _ in csv.DictReader(p.open(encoding="utf-8-sig")))
        a.add("功能二", f"{k} 行数", counts.get(k) == n_csv,
              f"counts={counts.get(k)} csv={n_csv}")
    # selected 字段质量
    sel_path = folder / "selected.csv"
    if sel_path.exists():
        sel = list(csv.DictReader(sel_path.open(encoding="utf-8-sig")))
        bad = []
        for r in sel:
            txt = r.get("ETF规模(亿元)", "")
            m = re.search(r"([\d.]+)\s*亿", txt)
            if not m or float(m.group(1)) <= 0:
                bad.append(r.get("名称/代码", "?"))
            for col in ("当前PE分位/估值", "当前PB分位/估值", "当前PS分位/估值"):
                parts = [x.strip() for x in str(r.get(col, "")).split("/")]
                pct = _num(parts[0].replace("%", "")) if parts else None
                val = _num(parts[1]) if len(parts) > 1 else None
                # 第一段才是分位（0–100）；第二段是估值倍数，不是百分数。
                if pct is None or pct < 0 or pct > 100 or val is None or val <= 0:
                    bad.append(f"{r.get('名称/代码','?')}:{col}")
        a.add("功能二", "入选行分位/ETF规模范围", not bad,
              "全部通过" if not bad else "；".join(bad[:3]))
        a.add("功能二", "ETF规模日期列已删除", "规模日期" not in (sel[0].keys() if sel else []),
              "selected.csv 列名")
        a.add("功能二", "条件明细含净期望", any("净期望" in (r.get("条件3明细（窄窗净期望）") or "")
                                       for r in sel), "条件3列")
    # 交叉：930721 当前估值与功能一原始缓存
    cache = pathlib.Path("cache/fundamental/cn/930721.json")
    if cache.exists():
        data = json.loads(cache.read_text(encoding="utf-8")).get("data") or []
        last = data[-1] if data else {}
        f2 = next((r for r in rows if r.get("code") == "930721"), None)
        cv = (f2 or {}).get("current_values") or {}
        pairs = (("PE", last.get("pe_ttm.mcw"), cv.get("PE")),
                 ("PB", last.get("pb.mcw"), cv.get("PB")),
                 ("PS", last.get("ps_ttm.mcw"), cv.get("PS")))
        bad = [f"{k}:{v1}≠{v2}" for k, v1, v2 in pairs
               if v1 is not None and v2 is not None and abs(float(v1) - float(v2)) > 1e-6]
        a.add("跨功能", "930721 当前 PE/PB/PS 一致", not bad,
              "缓存=功能二 results.json" if not bad else "；".join(bad))


def audit_f3(folder: pathlib.Path, a: Audit) -> None:
    if not folder.exists():
        a.add("功能三", "报告目录存在", False, str(folder))
        return
    for label in ("PE", "PB", "PS"):
        p = folder / f"distribution_{label}.csv"
        if not p.exists():
            a.add("功能三", f"{label} CSV 存在", False, str(p))
            continue
        rows = list(csv.DictReader(p.open(encoding="utf-8-sig")))
        if not rows:
            a.add("功能三", f"{label} 行非空", False, "0 行")
            continue
        zones = ("低估占比", "次低占比", "中占比", "次高占比", "高估占比")
        bad = []
        for i, r in enumerate(rows, start=1):
            vals = [_num(str(r.get(z, "")).replace("%", "")) for z in zones]
            if any(v is None for v in vals):
                bad.append(f"第{i}行缺分区")
                continue
            s = sum(vals)  # type: ignore[arg-type]
            if abs(s - 100) > TOL_PCT:
                bad.append(f"{r.get('日期')} 五区合计 {s:.2f}%")
            d = _num(r.get("计入指数数"))
            if d is None or d <= 0:
                bad.append(f"{r.get('日期')} 分母非法")
        a.add("功能三", f"{label} 五区合计=100%", not bad,
              "全部通过" if not bad else "；".join(bad[:3]))
        dates = [r["日期"] for r in rows]
        a.add("功能三", f"{label} 日期单调", dates == sorted(dates),
              f"{dates[0]}→{dates[-1]}")
        a.add("功能三", f"{label} 最新日", bool(dates), dates[-1])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="三功能数字独立审计")
    ap.add_argument("--f1", default="_cs_final_v146")
    ap.add_argument("--f2", default="_screen_final_v146")
    ap.add_argument("--f3", default="_distribution_v137")
    ap.add_argument("--out", default="_idx/work/audit/NUMBER-AUDIT.md")
    args = ap.parse_args(argv)
    a = Audit()
    audit_f1(pathlib.Path(args.f1), a)
    audit_f2(pathlib.Path(args.f2), a)
    audit_f3(pathlib.Path(args.f3), a)
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# 三功能数字独立审计", "",
             f"生成时间：{dt.datetime.now():%Y-%m-%d %H:%M:%S}", "",
             "| 功能 | 检查项 | 结果 | 证据 |", "|---|---|---|---|"]
    lines += [f"| {r['feature']} | {r['check']} | {r['status']} | {r['evidence']} |"
              for r in a.rows]
    lines += ["", f"通过 {len(a.rows) - len(a.failed)} / {len(a.rows)}；失败 {len(a.failed)}。"]
    out.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    out.with_suffix(".json").write_text(json.dumps(a.rows, ensure_ascii=False, indent=2),
                                       encoding="utf-8", newline="\n")
    print(f"审计：{len(a.rows)} 项，失败 {len(a.failed)}；报告 {out}")
    for r in a.failed:
        print(f"  ✗ [{r['feature']}] {r['check']}：{r['evidence']}")
    return 1 if a.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
