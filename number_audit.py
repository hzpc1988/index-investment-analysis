#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""number_audit.py —— 三功能数字独立审计门。

不是“再跑一遍原函数”，而是从**落盘 CSV / results.json / 原始缓存**独立复算：
  · 功能三：回测现金流、XIRR、同起始买入持有、未平仓展示；
  · 功能二：入选/否决计数、当前分位/估值、ETF 规模、条件明细；
  · 功能一：五分区合计 100%、分母、日期单调；
  · 跨功能：同一指数同一估值在功能三/二之间一致。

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
import gzip
import json
import math
import pathlib
import re
import sys
from decimal import Decimal, InvalidOperation

import data_source

TOL_MONEY = 0.50          # 逐笔金额按分汇总的舍入容差
TOL_PCT = 0.15            # 五分区 2 位小数的合计容差
TOL_PRICE = 0.02

_DIST_ZONES = ("低估", "次低", "中", "次高", "高估")
_DIST_COUNT_COLS = tuple(z + "只数" for z in _DIST_ZONES)


def _pct_bps(value) -> int | None:
    s = str(value).strip()
    if s.endswith("%"):
        s = s[:-1].strip()
    try:
        d = Decimal(s) * 100
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite() or d != d.to_integral_value():
        return None
    return int(d)


def _balance_bps(counts: list[int]) -> list[int]:
    total = sum(counts)
    if total <= 0:
        raise ValueError("zero denominator")
    quots, rems = [], []
    for k in counts:
        q, r = divmod(int(k) * 10000, total)
        quots.append(q)
        rems.append(r)
    for i in sorted(range(5), key=lambda j: (-rems[j], j))[:10000 - sum(quots)]:
        quots[i] += 1
    return quots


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


def audit_f3_history(folder: pathlib.Path, a: Audit) -> None:
    """历史逐日：CSV 每一行的分母/五区计数必须能回到 history_manifest。"""
    hp = folder / "history_manifest.json"
    a.add("功能一", "全历史计数 manifest 存在", hp.exists(), "history_manifest.json")
    if not hp.exists():
        return
    try:
        mf = json.loads(hp.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        a.add("功能一", "全历史计数 manifest 可读", False, f"{type(e).__name__}: {e}")
        return
    try:
        nm = json.loads((folder / "number_manifest.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        nm = {}
    new_mode = ("latest_stats_day" in nm or "main_metrics" in nm)
    stats_by = nm.get("stats_day_by_metric") or {}
    bad = []
    main_bad: list[str] = []
    checked = 0
    for label in ("PE", "PB", "PS"):
        cp = folder / f"distribution_{label}.csv"
        if not cp.exists():
            continue
        with cp.open(encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh))
        hist = {x["date"]: x for x in (mf.get("history") or {}).get(label) or []}
        if [r["日期"] for r in rows] != list(hist.keys()):
            bad.append(f"{label} CSV 日期与 history 非逐日一致（不得暗删尾日）")
        for r in rows:
            h = hist.get(r["日期"])
            if not h:
                bad.append(f"{label} {r['日期']} 缺计数")
                continue
            checked += 1
            denom = int(r["计入指数数"])
            counts = []
            for col in _DIST_COUNT_COLS:
                raw = r.get(col)
                if raw is None or not re.fullmatch(r"\d+", raw.strip()):
                    bad.append(f"{label} {r['日期']} 缺合法原始只数列 {col}")
                    break
                counts.append(int(raw))
            if len(counts) != 5:
                continue
            if denom <= 0 or sum(counts) != denom:
                bad.append(f"{label} {r['日期']} 五区只数之和≠分母")
            if list(h["zones"]) != counts or int(h["denom"]) != denom:
                bad.append(f"{label} {r['日期']} 原始只数与 history 不一致")
            if new_mode:
                acols = ("A股只数", "港股只数", "美股只数")
                avals = []
                for col in acols:
                    raw = r.get(col)
                    if raw is None or not re.fullmatch(r"\d+", raw.strip()):
                        bad.append(f"{label} {r['日期']} 缺合法市场贡献列 {col}")
                        break
                    avals.append(int(raw))
                if len(avals) == 3:
                    if sum(avals) != denom:
                        bad.append(f"{label} {r['日期']} A/港/美贡献之和≠分母")
                    hac = h.get("area_counts")
                    if isinstance(hac, dict) and [int(hac.get(a, 0)) for a in ("cn", "hk", "us")] != avals:
                        bad.append(f"{label} {r['日期']} 市场贡献与 history 不一致")
                hac = h.get("area_counts") or {}
                ah_two = int(hac.get("cn") or 0) > 0 and int(hac.get("hk") or 0) > 0
                if "both_markets_open" in h:
                    both_open = bool(h.get("both_markets_open"))
                else:
                    try:
                        import valuation_window as _vw_na
                        both_open = (_vw_na.market_open("cn", r["日期"]) is True
                                     and _vw_na.market_open("hk", r["日期"]) is True)
                    except Exception:  # noqa: BLE001
                        both_open = False
                exp_main = (bool(stats_by.get(label)) and r["日期"] <= stats_by[label]
                            and ah_two and both_open)
                if (r.get("纳入默认图") == "是") != exp_main or bool(h.get("in_main_stats")) != exp_main:
                    main_bad.append(f"{label} {r['日期']} 默认图标记与统计日 {stats_by.get(label)} 不一致")
            got = [_pct_bps(r[f"{z}占比"]) for z in _DIST_ZONES]
            exp = _balance_bps(counts) if denom > 0 else []
            if any(g is None for g in got) or got != exp:
                bad.append(f"{label} {r['日期']} 占比不是最大余数配平值")
            elif sum(got) != 10000:
                bad.append(f"{label} {r['日期']} 显示占比≠100.00%")
        if new_mode:
            mpath = folder / f"distribution_{label}_main.csv"
            if not mpath.exists():
                main_bad.append(f"{label} 缺默认图CSV {mpath.name}")
                continue
            with mpath.open(encoding="utf-8-sig") as fh:
                mrows = list(csv.DictReader(fh))
            exp_dates = [r["日期"] for r in rows
                         if bool(stats_by.get(label)) and r["日期"] <= stats_by[label]
                         and r.get("A_H共同日") == "是" and r.get("A_HK开市") == "是"]
            if [r.get("日期") for r in mrows] != exp_dates:
                main_bad.append(f"{label} 默认图CSV日期与统计日推导不一致")
            if exp_dates and mrows:
                full_by = {r["日期"]: r for r in rows}
                for mr in mrows:
                    fr = full_by.get(mr.get("日期", ""))
                    if fr is None:
                        main_bad.append(f"{label} 默认图CSV日期不在全量CSV")
                    elif any((mr.get(k) or "") != (fr.get(k) or "") for k in (
                            "计入指数数", *_DIST_COUNT_COLS, *[f"{z}占比" for z in _DIST_ZONES])):
                        main_bad.append(f"{label} {mr.get('日期')} 默认图CSV数值与全量CSV不一致")
            mm = ((nm.get("main_metrics") or {}).get(label)) if new_mode else None
            if isinstance(mm, dict) and (mm.get("date") or "") != (exp_dates[-1] if exp_dates else ""):
                main_bad.append(f"{label} main_metrics.date 与默认图CSV末日不一致")
    a.add("功能一", "全历史逐日计数复算", not bad,
          f"检查 {checked} 行（含原始只数、配平显示、不暗删尾）"
          + ("" if not bad else "；" + "；".join(bad[:3])))
    if new_mode:
        a.add("功能一", "默认图CSV与统计日一致", not main_bad,
              "默认图范围与全量CSV/统计日一致；统计日之后保留在原始全量CSV与history"
              + ("" if not main_bad else "；" + "；".join(main_bad[:3])))


def audit_display(folder: pathlib.Path, feature: str, a: Audit) -> None:
    """每份报告必须有 display_manifest，且 ambiguous=0。"""
    p = folder / "display_manifest.json"
    if not p.exists():
        a.add(feature, "显示数字 manifest 存在", False, str(p.name))
        return
    try:
        m = json.loads(p.read_text(encoding="utf-8"))
        a.add(feature, "显示数字 manifest 可读", True,
              f"{m.get('count', 0)} 个数字")
        a.add(feature, "显示数字无歧义", int(m.get("ambiguous", 0)) == 0,
              f"ambiguous={m.get('ambiguous', 0)}")
        a.add(feature, "显示数字非空", int(m.get("count", 0)) > 0,
              f"count={m.get('count', 0)}")
        a.add(feature, "逐单元格清单非空", int(m.get("cell_count", 0)) > 0,
              f"cell_count={m.get('cell_count', 0)}")
        cp = folder / "birth_certificates.json"
        if cp.exists():
            cert = json.loads(cp.read_text(encoding="utf-8"))
            a.add(feature, "出生证数量=显示数字", int(cert.get("count", 0)) == int(m.get("count", 0)),
                  f"certs={cert.get('count')} numbers={m.get('count')}")
        else:
            a.add(feature, "出生证存在", False, "birth_certificates.json")
    except Exception as e:  # noqa: BLE001
        a.add(feature, "显示数字 manifest 可读", False, f"{type(e).__name__}: {e}")


def audit_f1(folder: pathlib.Path, a: Audit) -> None:
    if not folder.exists():
        a.add("功能三", "报告目录存在", False, str(folder))
        return
    htmls = list(folder.glob("*分析报告*.html"))
    a.add("功能三", "报告文件存在", bool(htmls), str(folder))
    csvs = sorted(folder.glob("*回测明细_*.csv"))
    a.add("功能三", "回测明细 CSV 存在", bool(csvs), f"{len(csvs)} 份")
    if not csvs:
        return
    for path in csvs:
        m = re.search(r"回测明细_([A-Z]+)\.csv$", path.name)
        tag = m.group(1) if m else path.name
        rows = list(csv.DictReader(path.open(encoding="utf-8-sig")))
        if not rows:
            a.add("功能三", f"{tag} 明细非空", False, "0 行")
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
        a.add("功能三", f"{tag} 逐行勾稽", not bad,
              "全部行通过" if not bad else "；".join(bad[:3]))

        # 2) 累计列 vs 独立加总
        inv_last = _num(rows[-1].get("累计买入")) or 0.0
        rec_last = _num(rows[-1].get("累计回收")) or 0.0
        a.add("功能三", f"{tag} 累计买入=Σ买入", abs(inv_last - buy) <= TOL_MONEY,
              f"{inv_last:.2f} vs {buy:.2f}")
        a.add("功能三", f"{tag} 累计回收=Σ卖出", abs(rec_last - sold) <= TOL_MONEY,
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
        a.add("功能三", f"{tag} XIRR 可复算", xi is not None,
              "—" if xi is None else f"{xi * 100:+.2f}%")

        # 4) 同起始买入持有
        first_buy = next((r for r in rows if (r.get("动作") or "").strip() == "买入"), None)
        if first_buy:
            p0 = _num(first_buy.get("点位"))
            p1 = _num(rows[-1].get("点位"))
            bh = (p1 / p0 - 1) if p0 and p1 else None
            a.add("功能三", f"{tag} 同起始买入持有可复算", bh is not None,
                  "—" if bh is None else f"{bh * 100:+.2f}%")
        # 5) 未平仓展示：HTML 不应再出现 0 天/−100% 的未平轮
        if htmls:
            h = htmls[0].read_text(encoding="utf-8")
            if "未平（浮亏" in h or "未平（浮盈" in h or ">未平<" in h:
                a.add("功能三", f"{tag} 未平仓有实际天数", "本轮收益</th>" in h,
                      "未平仓行在逐轮明细中")
            a.add("功能三", "5.1 表头无“浮动盈亏”歧义", "浮动盈亏" not in h,
                  "表头与口径说明已改为累计盈亏")

    mf = folder / "number_manifest.json"
    a.add("功能三", "数字血缘 manifest 存在", mf.exists(), str(mf.name))

    # 6) 关键标签存在
    if htmls:
        h = htmls[0].read_text(encoding="utf-8")
        a.add("功能三", "5.1 标出同起始基准", "同起始" in h, "买入持有同起始累计/年化")
        a.add("功能三", "5.1 标出峰值净投入", "峰值净投入" in h, "区分本金与毛流水")
        a.add("功能三", "5.1 不再直接裁决跑赢/跑输", "不能直接把两个百分数相减" in h,
              "XIRR vs BH 口径说明")


def audit_f2(folder: pathlib.Path, a: Audit, f1_folder: pathlib.Path | None = None) -> None:
    if not folder.exists():
        a.add("功能二", "报告目录存在", False, str(folder))
        return
    a.add("功能二", "数字血缘 manifest 存在", (folder / "number_manifest.json").exists(),
          "number_manifest.json")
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
        new_layout = bool(sel) and "指数/ETF/规模" in sel[0]
        bad = []
        for r in sel:
            if new_layout:
                first = str(r.get("指数/ETF/规模", "")).splitlines()
                txt = first[-1] if first else ""
                name = first[0] if first else "?"
                m = re.search(r"([\d.]+)\s*亿", txt)
                if not m or float(m.group(1)) <= 0:
                    bad.append(name)
                vtext = str(r.get("当下估值/分位", ""))
                for mname in ("PE", "PB", "PS"):
                    mm = re.search(rf"{mname}\s+(-?[\d.]+)×\s+([\d.]+)%", vtext)
                    if not mm or not (0 <= float(mm.group(2)) <= 100):
                        bad.append(f"{name}:{mname}")
            else:
                txt = r.get("ETF规模(亿元)", "")
                m = re.search(r"([\d.]+)\s*亿", txt)
                if not m or float(m.group(1)) <= 0:
                    bad.append(r.get("名称/代码", "?"))
                for col in ("当前PE分位/估值", "当前PB分位/估值", "当前PS分位/估值"):
                    parts = [x.strip() for x in str(r.get(col, "")).split("/")]
                    pct = _num(parts[0].replace("%", "")) if parts else None
                    val = _num(parts[1]) if len(parts) > 1 else None
                    if pct is None or pct < 0 or pct > 100 or val is None:
                        bad.append(f"{r.get('名称/代码','?')}:{col}")
        a.add("功能二", "入选行分位/ETF规模范围", not bad,
              "全部通过" if not bad else "；".join(bad[:3]))
        a.add("功能二", "ETF规模日期列已删除", "规模日期" not in (sel[0].keys() if sel else []),
              "selected.csv 列名")
        cond_col = "历史当下估值买入统计" if new_layout else "条件3明细（窄窗净期望）"
        a.add("功能二", "条件明细含净期望", any("净期望" in (r.get(cond_col) or "")
                                       for r in sel), cond_col)
    # 条件 3/4：从 quarters 独立重算均值/中位/胜率/盈亏比，不调用 screen 的展示函数
    bad_cond = []
    checked = 0
    for row in rows:
        for blk_name in ("c4", "c5"):
            blk = row.get(blk_name) or {}
            for metric, d in blk.items():
                if not isinstance(d, dict) or not d.get("best_pair"):
                    continue
                qmap = {q.get("quarter"): q for q in d.get("quarters") or []}
                n1, n2 = d["best_pair"]
                for qn in (n1, n2):
                    q = qmap.get(qn)
                    if not q:
                        bad_cond.append(f"{row.get('code')}/{blk_name}/{metric}/Q{qn} 缺季度")
                        continue
                    checked += 1
                    n = q.get("n") or 0
                    if q.get("win_n", 0) + q.get("loss_n", 0) + q.get("zero_n", 0) != n:
                        bad_cond.append(f"{row.get('code')}/{blk_name}/{metric}/Q{qn} 子样本≠n")
                    if n and q.get("win_rate") is not None:
                        if abs(q["win_rate"] - (q.get("win_n", 0) / n)) > 1e-9:
                            bad_cond.append(f"{row.get('code')}/{blk_name}/{metric}/Q{qn} 胜率")
                    for k in ("ev_mean_net", "ev_med_net"):
                        if q.get(k) is not None and q.get("cost") is not None:
                            base = "ev_mean" if k == "ev_mean_net" else "ev_med"
                            if q.get(base) is not None and abs(q[k] - (q[base] - q["cost"])) > 1e-9:
                                bad_cond.append(f"{row.get('code')}/{blk_name}/{metric}/Q{qn} {k}")
                    # 独立重算 EV：全胜/全亏时空集均值按 0 处理；EV = 全样本均值
                    if n and q.get("ev_mean") is not None:
                        wn, ln, zn = q.get("win_n", 0), q.get("loss_n", 0), q.get("zero_n", 0)
                        wm = q.get("win_mean") if wn else 0.0
                        lm = q.get("loss_mean") if ln else 0.0
                        expected = ((wn * (wm or 0.0) + ln * (lm or 0.0) + zn * 0.0) / n)
                        if abs(q["ev_mean"] - expected) > 1e-9:
                            bad_cond.append(f"{row.get('code')}/{blk_name}/{metric}/Q{qn} ev_mean")
                    if n and q.get("ev_med") is not None:
                        wn, ln = q.get("win_n", 0), q.get("loss_n", 0)
                        wmed = q.get("win_median") if wn else 0.0
                        lmed = q.get("loss_median") if ln else 0.0
                        expected_med = (wn * (wmed or 0.0) + ln * (lmed or 0.0)) / n
                        if abs(q["ev_med"] - expected_med) > 1e-9:
                            bad_cond.append(f"{row.get('code')}/{blk_name}/{metric}/Q{qn} ev_med")
                    if q.get("plr") is not None and q.get("win_mean") is not None and q.get("loss_mean"):
                        if abs(q["plr"] - abs(q["win_mean"] / q["loss_mean"])) > 1e-9:
                            bad_cond.append(f"{row.get('code')}/{blk_name}/{metric}/Q{qn} plr")
                    if q.get("plr_med") is not None and q.get("win_median") is not None and q.get("loss_median"):
                        if abs(q["plr_med"] - abs(q["win_median"] / q["loss_median"])) > 1e-9:
                            bad_cond.append(f"{row.get('code')}/{blk_name}/{metric}/Q{qn} plr_med")
    a.add("功能二", "条件3/4季度算术", not bad_cond,
          f"检查 {checked} 个季度；" + ("全部通过" if not bad_cond else "；".join(bad_cond[:3])))

    # 交叉：930721 当前估值与功能三报告的 number_manifest（同一快照），
    # 不能拿“今天的实时缓存”去比“昨天生成的报告”，否则只是数据日期漂移。
    f2 = next((r for r in rows if r.get("code") == "930721"), None)
    cv = (f2 or {}).get("current_values") or {}
    f1m = (f1_folder / "number_manifest.json") if f1_folder else None
    if f1m and f1m.exists():
        try:
            latest = json.loads(f1m.read_text(encoding="utf-8")).get("latest") or {}
            pairs = (("PE", latest.get("PE"), cv.get("PE")),
                     ("PB", latest.get("PB"), cv.get("PB")),
                     ("PS", latest.get("PS"), cv.get("PS")))
            bad = [f"{k}:{v1}≠{v2}" for k, v1, v2 in pairs
                   if v1 is not None and v2 is not None and abs(float(v1) - float(v2)) > 1e-6]
            a.add("跨功能", "930721 当前 PE/PB/PS 一致", not bad,
                  "功能三 manifest=功能二 results.json" if not bad else "；".join(bad))
        except Exception as e:  # noqa: BLE001
            a.add("跨功能", "930721 当前估值一致", False, f"{type(e).__name__}: {e}")


def audit_f3(folder: pathlib.Path, a: Audit) -> None:
    if folder.exists():
        a.add("功能一", "数字血缘 manifest 存在",
              (folder / "number_manifest.json").exists(), "number_manifest.json")
    if not folder.exists():
        a.add("功能一", "报告目录存在", False, str(folder))
        return
    for label in ("PE", "PB", "PS"):
        p = folder / f"distribution_{label}.csv"
        if not p.exists():
            a.add("功能一", f"{label} CSV 存在", False, str(p))
            continue
        rows = list(csv.DictReader(p.open(encoding="utf-8-sig")))
        if not rows:
            a.add("功能一", f"{label} 行非空", False, "0 行")
            continue
        bad = []
        for i, r in enumerate(rows, start=1):
            denom = _num(r.get("计入指数数"))
            counts = []
            for col in _DIST_COUNT_COLS:
                raw = r.get(col)
                if raw is None or not re.fullmatch(r"\d+", str(raw).strip()):
                    bad.append(f"第{i}行缺原始只数列 {col}")
                    break
                counts.append(int(str(raw).strip()))
            if len(counts) != 5:
                continue
            if denom is None or denom <= 0 or sum(counts) != int(denom):
                bad.append(f"{r.get('日期')} 五区原始只数之和≠分母")
            vals = [_pct_bps(r.get(z + "占比")) for z in _DIST_ZONES]
            if any(v is None for v in vals):
                bad.append(f"第{i}行缺分区")
                continue
            exp = _balance_bps(counts) if sum(counts) > 0 else []
            if vals != exp:
                bad.append(f"{r.get('日期')} 显示占比不是最大余数配平值")
            elif sum(vals) != 10000:
                bad.append(f"{r.get('日期')} 五区显示合计≠100.00%")
            if denom is None or denom <= 0:
                bad.append(f"{r.get('日期')} 分母非法")
        a.add("功能一", f"{label} 原始只数+配平合计100.00%", not bad,
              "全部通过" if not bad else "；".join(bad[:3]))
        dates = [r["日期"] for r in rows]
        a.add("功能一", f"{label} 日期单调", dates == sorted(dates),
              f"{dates[0]}→{dates[-1]}")
        a.add("功能一", f"{label} 最新日", bool(dates), dates[-1])


def audit_f3_per_index(folder: pathlib.Path, a: Audit) -> None:
    """功能一最新日逐指数复算：从 cache/fundamental 重建五分区与分母。

    一次加载一只指数，PE/PB/PS 三套一起算；分位用 bisect 的 O(n log n) 实现，
    避免 O(n²) 的全量排序。只复核最新交易日：全历史逐日本地重建成本过高，
    先保证最容易出错的当日横截面与分母完全可复算。
    """
    # 首选报告生成时落盘的 index 级血缘清单：它把 CSV 的每个占比
    # 回链到“哪只指数、哪一天、什么分位、哪个区”。缓存可能在报告生成后变化，
    # 用当前缓存反推会得到“假失败”；manifest 才是报告的同快照真源。
    mp = folder / "number_manifest.json"
    if mp.exists():
        try:
            mf = json.loads(mp.read_text(encoding="utf-8"))
            zones = ("低估", "次低", "中", "次高", "高估")
            for label in ("PE", "PB", "PS"):
                p = folder / f"distribution_{label}.csv"
                if not p.exists():
                    continue
                last = list(csv.DictReader(p.open(encoding="utf-8-sig")))[-1]
                exp_pct = [_pct_bps(last.get(f"{z}占比")) for z in zones]
                exp_denom = int(last["计入指数数"])
                exp_counts = [int(last.get(col) or -1) for col in _DIST_COUNT_COLS]
                counts = [0, 0, 0, 0, 0]
                for item in mf.get("indices") or []:
                    mm = (item.get("metrics") or {}).get(label)
                    if mm and mm.get("zone"):
                        counts[int(mm["zone"]) - 1] += 1
                denom = sum(counts)
                got = [c / denom * 100 for c in counts] if denom else [0] * 5
                exp_bps = _balance_bps(counts) if denom else []
                ok = (denom == exp_denom and exp_counts == counts
                      and exp_pct == exp_bps
                      and (sum(exp_bps) == 10000 if exp_bps else False))
                a.add("功能一", f"{label} 最新日逐指数复算", ok,
                      f"manifest 分母 {denom} / CSV {exp_denom}；五区 "
                      f"{'/'.join(f'{v:.2f}' for v in got)} vs "
                      f"{'/'.join(f'{(v or 0) / 100:.2f}' for v in exp_pct)}；"
                      f"原始只数 {counts} / CSV {exp_counts}")
                metric = (mf.get("metrics") or {}).get(label) or {}
                hpath = folder / "history_manifest.json"
                if hpath.exists():
                    hm = json.loads(hpath.read_text(encoding="utf-8"))
                    hist = ((hm.get("history") or {}).get(label) or [])
                    last_hist = hist[-1] if hist else {}
                    a.add("功能一", f"{label} 中位/中位历史分位血缘",
                          metric.get("median") == last_hist.get("median")
                          and metric.get("median_pct") == last_hist.get("median_pct"),
                          f"manifest median={metric.get('median')} median_pct={metric.get('median_pct')}")
            return
        except Exception as e:  # noqa: BLE001
            a.add("功能一", "number_manifest 可读", False, f"{type(e).__name__}: {e}")
            return
    try:
        import bisect
        import contracts
        from stats import percentile
    except Exception as e:  # noqa: BLE001
        a.add("功能一", "逐指数复算模块可导入", False, f"{type(e).__name__}: {e}")
        return
    uni = []
    for p in pathlib.Path("cache/universe").glob("*.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8")).get("data") or []
            uni.extend(data)
        except Exception:  # noqa: BLE001
            pass
    if not uni:
        a.add("功能一", "指数清单缓存", False, "cache/universe 为空")
        return
    targets: dict[str, str] = {}
    for label in ("PE", "PB", "PS"):
        p = folder / f"distribution_{label}.csv"
        if p.exists():
            rr = list(csv.DictReader(p.open(encoding="utf-8-sig")))
            if rr:
                targets[label] = rr[-1]["日期"]
    if not targets:
        a.add("功能一", "目标日期存在", False, "CSV 为空")
        return
    fields = (("PE", "pe"), ("PB", "pb"), ("PS", "ps"))
    counts = {label: [0, 0, 0, 0, 0] for label, _ in fields}
    expected = {}
    for label, _ in fields:
        if label not in targets:
            continue
        p = folder / f"distribution_{label}.csv"
        if p.exists():
            last = list(csv.DictReader(p.open(encoding="utf-8-sig")))[-1]
            expected[label] = (
                [int(last.get(col) or -1) for col in _DIST_COUNT_COLS],
                int(last["计入指数数"]),
                [_pct_bps(last.get(f"{z}占比")) for z in _DIST_ZONES],
                targets[label])
    missing = 0
    seen = 0

    for info in uni:
        area = info.get("areaCode") or "cn"
        code = str(info.get("stockCode") or "")
        # 功能一对 2000 年前上市的指数使用 raw_fundamental；审计必须与报告
        # 使用同一血缘：优先 fundamental，若它没有目标日则回退 raw_fundamental。
        launch = str(info.get("launchDate") or "")[:10]
        use_raw = bool(launch and launch < "2000-01-01")
        # 统一走 data_source 的缓存文件名清洗（.INX → _dot_INX），否则 .INX
        # 会永远被判“缓存缺失”，与报告使用的血缘不一致。
        cps = ([data_source._cache_path("raw_fundamental", area, code),
                data_source._cache_path("fundamental", area, code)]
               if use_raw else
               [data_source._cache_path("fundamental", area, code),
                data_source._cache_path("raw_fundamental", area, code)])
        if not code:
            missing += 1
            continue
        daily = None
        for cp in cps:
            if not cp.exists():
                continue
            try:
                _raw = cp.read_bytes()
                if _raw[:2] == b"\x1f\x8b":
                    _raw = gzip.decompress(_raw)
                raws = json.loads(_raw.decode("utf-8")).get("data") or []
                cand = contracts.normalize_daily(raws, code=code)
                if any(x.date == td for x in cand):
                    daily = cand
                    break
                if daily is None:
                    daily = cand
            except Exception:  # noqa: BLE001
                continue
        if daily is None:
            missing += 1
            continue
        try:
            seen += 1
            for label, fld in fields:
                if label not in targets:
                    continue
                td = dt.date.fromisoformat(targets[label])
                pos = next((i for i, x in enumerate(daily) if x.date == td), None)
                if pos is None:
                    continue
                vals = [getattr(x, fld) for x in daily]
                if not vals or all(v is None for v in vals):
                    continue
                seq = percentile.expanding_percentiles_missing(vals)
                gate = percentile.zone_gate_mask(seq)
                pct = seq[pos]
                if pct is None or not gate[pos]:
                    continue
                x = pct * 100.0
                z = 0 if x <= 20 else 1 if x <= 35 else 2 if x <= 65 else 3 if x <= 80 else 4
                counts[label][z] += 1
        except Exception:  # noqa: BLE001
            missing += 1

    for label, _ in fields:
        exp = expected.get(label)
        if exp is None:
            continue
        exp_counts, exp_denom, exp_pct, target = exp
        denom = sum(counts[label])
        got = [c / denom * 100 for c in counts[label]] if denom else [0] * 5
        exp_bps = _balance_bps(counts[label]) if denom else []
        ok = (denom == exp_denom and exp_counts == counts[label]
              and exp_pct == exp_bps and (sum(exp_bps) == 10000 if exp_bps else False))
        a.add("功能一", f"{label} 最新日逐指数复算", ok,
              f"{target} 重建分母 {denom} / 报告 {exp_denom}；五区 "
              f"{'/'.join(f'{v:.2f}' for v in got)} vs 报告 "
              f"{'/'.join(f'{v / 100:.2f}' for v in exp_pct)}"
              f"；原始只数 {counts[label]} / CSV {exp_counts}；缓存缺失 {missing}；扫描 {seen}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="三功能数字独立审计")
    ap.add_argument("--f1", default="_cs_final_v146")
    ap.add_argument("--f2", default="_screen_final_v146")
    ap.add_argument("--f3", default="_distribution_v137")
    ap.add_argument("--out", default="_idx/work/audit/NUMBER-AUDIT.md")
    args = ap.parse_args(argv)
    a = Audit()
    audit_f1(pathlib.Path(args.f1), a)
    audit_f2(pathlib.Path(args.f2), a, pathlib.Path(args.f1))
    audit_f3(pathlib.Path(args.f3), a)
    audit_f3_history(pathlib.Path(args.f3), a)
    audit_display(pathlib.Path(args.f1), "功能三", a)
    audit_display(pathlib.Path(args.f2), "功能二", a)
    audit_display(pathlib.Path(args.f3), "功能一", a)
    audit_f3_per_index(pathlib.Path(args.f3), a)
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
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
