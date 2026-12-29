# -*- coding: utf-8 -*-
"""v464 独立 oracle 测试：C4/C5 收益明细 + C6 规划财务 C5。

包含：
* 分位/门控独立口径的手算断言；
* 合成收益行与生产 stats.criteria 的差分（同一合成日频，两边各自算）；
* 真实 v463 冻结缓存 -> return_oracle_inputs/c6_oracle_inputs -> 与 results 全量对照
  （缺报告/缓存时自动 skip，便于纯代码 checkout 的 CI）；
* 合成/真实通过 + 篡改（c4/c5 任一明细、best_pair/flags、a_speed、C6 状态/parts/
  evidence_id/metric_pairs/verification 等）必须报 bad；
* 未冻结可选输入 fin_points/r_cp 时必须进 unsupported（不误判 bad）。
"""
from __future__ import annotations

import bisect
import copy
import datetime as dt
import hashlib
import json
import math
import os
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import audit_oracle_returns as AO  # noqa: E402  (独立 oracle；不导入生产计算)

REPORT_DIR = ROOT / "reports_screen" / "20261220"
#: 真实缓存目录的根（其下应有 cache/fundamental、cache/screen...）；默认仓库根。
#: 本地做净化/清理后仍可用备份缓存验证：IIA_ORACLE_CACHE_ROOT=<含 cache/ 的目录>。
CACHE_ROOT = pathlib.Path(os.environ.get("IIA_ORACLE_CACHE_ROOT") or ROOT)


def _weekdays(start: dt.date, count: int) -> list[dt.date]:
    out: list[dt.date] = []
    d = start
    while len(out) < count:
        if d.weekday() < 5:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


def _tri(i: int, period: int, lo: float, hi: float, phase: int = 0) -> float:
    x = ((i + phase) % period) / (period - 1)
    return lo + (hi - lo) * (2 * x if x < 0.5 else 2 * (1 - x))


def _fin_point(period: str, report_date: str, *, np_ttm=None, equity=None,
               revenue_ttm=None, report_type: str = "interim_report") -> dict:
    return {
        "period": period, "reportDate": report_date, "visible_from": report_date,
        "reportType": report_type, "np_ttm": np_ttm, "equity": equity,
        "revenue_ttm": revenue_ttm,
    }


def _gap_request() -> dict:
    return {
        "fs_table_type": "non_financial",
        "metrics": list(AO.GAP_QUERY_METRICS),
        "url": "https://open.lixinger.com/api/cn/index/fs/non_financial",
    }


def _c6_entry(fin_points: list[dict], **extra) -> dict:
    entry = {
        "area": "cn", "code": "930604", "as_of": "2026-12-18",
        "low_metrics": ["PE", "PB", "PS"], "fin_points": fin_points,
    }
    entry.update(extra)
    return entry


def _lookup(points: list[dict], field: str):
    by_period: dict[str, dict] = {}
    for point in points:
        cur = by_period.get(point["period"])
        if cur is None or point["visible_from"] < cur["visible_from"]:
            by_period[point["period"]] = point
    pairs = sorted((dt.date.fromisoformat(p["visible_from"]), p[field])
                   for p in by_period.values() if p.get(field) is not None)
    dates = [x[0] for x in pairs]
    values = [x[1] for x in pairs]

    def lookup(d: dt.date):
        i = bisect.bisect_right(dates, d) - 1
        return values[i] if i >= 0 else None

    return lookup


def _production_a_speed(low_metrics: list[str], c4: dict) -> float:
    """与 screen._a_speed 同式（测试侧独立小实现，给合成 production 行用）。"""
    cmeans: list[float] = []
    tmeds: list[float] = []
    for m in low_metrics:
        c = c4.get(m) or {}
        qs = {q.get("quarter"): q for q in (c.get("quarters") or [])}
        for n in (c.get("best_pair") or []):
            q = qs.get(n)
            if not q:
                continue
            ev = q.get("ev_mean_net")
            tm = q.get("true_median_net")
            if ev is not None and 1.0 + float(ev) > 0:
                cmeans.append((1.0 + float(ev)) ** (1.0 / n) - 1.0)
            if tm is not None and 1.0 + float(tm) > 0:
                tmeds.append((1.0 + float(tm)) ** (1.0 / n) - 1.0)
    cmean = sum(cmeans) / len(cmeans) if cmeans else 0.0
    tmed = sum(tmeds) / len(tmeds) if tmeds else 0.0
    return (cmean + tmed) / 2.0


def _make_synthetic_returns_case():
    """合成日频：三条估值序列都在末日在低位；cp 双向波动；含全收益与财报点。"""
    dates = _weekdays(dt.date(2018, 1, 1), 820)
    n = len(dates)
    pe = [_tri(i, 160, 5.0, 50.0, 0) for i in range(n)]
    pb = [_tri(i, 170, 1.0, 8.0, 30) for i in range(n)]
    ps = [_tri(i, 150, 0.8, 6.0, 60) for i in range(n)]
    for arr, lo in ((pe, 5.0), (pb, 1.0), (ps, 0.8)):
        arr[-1] = lo
    cp = [1000.0 + 0.05 * i + 25.0 * math.sin(i / 9.0) + 8.0 * math.sin(i / 2.3)
          for i in range(n)]
    r_cp = [c * (1.0 + 0.00015 * i) for i, c in enumerate(cp)]
    fin_points = []
    k = 0
    for y in range(2016, 2025):
        for md in ((3, 31), (6, 30), (9, 30), (12, 31)):
            k += 1
            period = dt.date(y, md[0], md[1])
            report_date = period + dt.timedelta(days=35)
            fin_points.append({
                "period": period.isoformat(), "reportDate": report_date.isoformat(),
                "visible_from": report_date.isoformat(), "reportType": "interim_report",
                "np_ttm": 100.0 * k, "equity": 1000.0 * k, "revenue_ttm": 200.0 * k,
            })
    # 2018-03-31 初版在 2018-05-05 已可见；2018-12-01 又出现同报告期重述，
    # 且数值放大 100 倍。按新口径不得用 12 月的重述覆盖 5 月初版或更新报告期。
    restated = dict(fin_points[8])
    restated["reportDate"] = "2018-12-01"
    restated["visible_from"] = restated["reportDate"]
    restated["np_ttm"] *= 100.0
    restated["equity"] *= 100.0
    restated["revenue_ttm"] *= 100.0
    fin_points.append(restated)
    entry = {
        "area": "cn", "code": "SYN", "dates": [d.isoformat() for d in dates],
        "cp": cp, "r_cp": r_cp, "pe": pe, "pb": pb, "ps": ps,
        "annual_fee": 0.006, "etf_fee_pct": 0.6, "fin_points": fin_points,
    }
    params = dict(AO.DEFAULT_RETURN_PARAMS)
    expected = AO.recompute_returns_index(entry, params=params)

    # 用生产 stats.criteria 在同一合成日频上独立算一份「production 行」
    from types import SimpleNamespace
    from stats import criteria, percentile

    daily = [SimpleNamespace(
        date=dates[i], cp=cp[i], r_cp=r_cp[i],
        pe=pe[i], pb=pb[i], ps=ps[i]) for i in range(n)]
    raw_series = {"PE": pe, "PB": pb, "PS": ps}
    pcts = {m: percentile.expanding_percentiles_missing(raw_series[m])
            for m in ("PE", "PB", "PS")}
    masks = {m: percentile.zone_gate_mask(pcts[m]) for m in ("PE", "PB", "PS")}
    current = {m: pcts[m][-1] for m in ("PE", "PB", "PS")}
    lookups = {
        "PE": _lookup(fin_points, "np_ttm"),
        "PB": _lookup(fin_points, "equity"),
        "PS": _lookup(fin_points, "revenue_ttm"),
    }
    tests = criteria.summary_for_screen(
        daily, pcts, masks, current,
        max_quarters=params["max_quarters"], annual_fee=0.006,
        trade_cost=params["trade_cost"], fundamental_lookup=lookups)
    low_metrics = [m for m in ("PE", "PB", "PS")
                   if current[m] is not None and current[m] <= 0.20]
    c4 = {m: tests[m]["c4"] for m in ("PE", "PB", "PS")}
    c5 = {m: tests[m]["c5"] for m in ("PE", "PB", "PS")}
    row = {
        "area": "cn", "code": "SYN", "status": "selected",
        "low_metrics": low_metrics, "c4": c4, "c5": c5,
        "c4_metrics": list(low_metrics), "c5_metrics": ["PE", "PB", "PS"],
        "a_speed": _production_a_speed(low_metrics, c4),
    }
    # 合成行也带一个最小的合法 c6（selected 行在生产里必有 c6），便于聚合全绿
    c6_entry = _c6_entry([
        _fin_point("2026-03-31", "2026-04-30", np_ttm=100.0, equity=1000.0,
                   revenue_ttm=200.0, report_type="first_quarterly_report"),
        _fin_point("2026-06-30", "2026-08-25", np_ttm=120.0, equity=1100.0,
                   revenue_ttm=220.0),
    ], code="SYN")
    row["c6"] = AO.recompute_c6_index(c6_entry)
    inputs = {
        "return_oracle_inputs": {
            "schema": AO.RETURN_INPUT_SCHEMA, "params": params,
            "indices": {"cn:SYN": entry},
        },
        "c6_oracle_inputs": {
            "schema": AO.C6_INPUT_SCHEMA,
            "indices": {"cn:SYN": c6_entry},
        },
    }
    return entry, row, expected, inputs


class TestIndependentPrimitives(unittest.TestCase):
    def test_percentile_warmup_ties_missing_and_valuation_order(self):
        # 前 99 个点没有分位；第 100 个才有
        vals = [10.0] * 99 + [20.0]
        out = AO.expanding_percentiles_missing(vals)
        self.assertTrue(all(v is None for v in out[:99]))
        self.assertAlmostEqual(out[99], 1.0, places=15)
        out = AO.expanding_percentiles_missing([10.0] * 99 + [5.0])
        self.assertAlmostEqual(out[99], 0.0, places=15)
        # 并列取平均秩：50 个 1 + 50 个 2，最后一个 2 的秩 = (50+1+100)/2
        out = AO.expanding_percentiles_missing([1.0] * 50 + [2.0] * 50)
        self.assertAlmostEqual(out[99], (75.5 - 1.0) / 99.0, places=15)
        # 缺失日不进入排序、不填充：累计第 100 个有效观测才出分位
        vals = [1.0] * 120
        vals[50] = None
        out = AO.expanding_percentiles_missing(vals)
        self.assertIsNone(out[50])
        self.assertIsNone(out[98])
        self.assertIsNone(out[99])      # 99 个有效观测，仍不足 100
        self.assertAlmostEqual(out[100], 0.5, places=15)  # 第 100 个有效观测
        self.assertIsNone(out[49])
        out = AO.expanding_percentiles_missing([1.0] * 99 + [None] + [2.0])
        self.assertIsNone(out[99])
        # 第 101 个交易日补足 100 个有效观测后出分位；最后一个是最大值
        self.assertAlmostEqual(out[100], 1.0, places=15)
        # 第 101 个有效观测按 n=101 重算
        out = AO.expanding_percentiles_missing([1.0] * 100 + [2.0])
        self.assertAlmostEqual(out[99], 0.5, places=15)
        self.assertAlmostEqual(out[100], 1.0, places=15)
    # PC估值排序：非负在前、负值在后；-20 比 -5 更低（估值更便宜）
        seq = [5.0, 10.0, -20.0, -5.0]
        series = (seq * 25)  # 100 个点，最后一个是 -5
        out = AO.expanding_percentiles_missing(series)
        # 排序键序列：(F,5),(F,10),(T,-20),(T,-5) 循环；-5 的秩在非负之后
        self.assertGreater(out[99], 0.5)

    def test_zone_gate_mask_boundaries(self):
        pcts = [0.5] * 100
        self.assertFalse(any(AO.zone_gate_mask(pcts)))
        pcts[10] = 0.90   # 曾 >0.80
        pcts[20] = 0.10   # 曾 <=0.20
        mask = AO.zone_gate_mask(pcts)
        self.assertFalse(any(mask[:99]))
        self.assertTrue(mask[99])
        # 严格 > high：0.80 不算高区；low 用 <=
        pcts = [0.5] * 100
        pcts[10] = 0.80
        pcts[20] = 0.20
        self.assertFalse(any(AO.zone_gate_mask(pcts)))
        pcts[10] = 0.8000000001
        self.assertTrue(AO.zone_gate_mask(pcts)[99])

    def test_add_months_clamps_to_month_end(self):
        self.assertEqual(AO._add_months(dt.date(2024, 1, 31), 1), dt.date(2024, 2, 29))
        self.assertEqual(AO._add_months(dt.date(2023, 1, 31), 1), dt.date(2023, 2, 28))
        self.assertEqual(AO._add_months(dt.date(2024, 11, 30), 3), dt.date(2025, 2, 28))


class TestSyntheticReturnsOracle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (cls.entry, cls.row, cls.expected, cls.inputs) = _make_synthetic_returns_case()

    def test_synthetic_oracle_matches_production_criteria(self):
        self.assertGreaterEqual(len(self.expected["low_metrics"]), 2)
        bad = AO.compare_return_index(self.row, self.expected)
        self.assertEqual(bad, [], "\n".join(bad[:20]))
        # 有全收益与基本面归因覆盖
        q1 = self.expected["c5"]["PE"]["quarters"][0]
        self.assertIsNotNone(q1["avg_total_ret"])
        self.assertIsNotNone(q1["avg_div"])
        self.assertIsNotNone(q1["val_contrib_mean"])
        self.assertTrue(any(
            q["fund_contrib_mean"] is not None
            for m in self.expected["low_metrics"]
            for q in (self.expected["c4"].get(m) or {}).get("quarters", [])))

    def test_restatement_never_overrides_earliest_original_in_attribution(self):
        parsed = AO._parse_return_entry(self.entry)
        after_restatement = dt.date(2018, 12, 31)
        # 正确值来自 2018-09-30 原版（k=11），不是 12-01 重述的旧报告期值×100。
        assert parsed["lookups"]["PE"](after_restatement) == 1100.0
        assert parsed["lookups"]["PB"](after_restatement) == 11000.0
        assert parsed["lookups"]["PS"](after_restatement) == 2200.0

    def test_aggregate_passes_synthetic_then_tamper_fails(self):
        out = AO.evaluate_returns_fin_oracles({"rows": [self.row]}, self.inputs)
        for c in out["checks"]:
            self.assertTrue(c["ok"], f"{c['id']} 应通过：{c['bad'][:5]} / {c['detail']}")
        cov = out["coverage"]["returns"]
        self.assertEqual((cov["required"], cov["covered"]), (1, 1))
        self.assertEqual(cov["uncovered"], [])
        self.assertEqual(cov["a_speed"], {"required": 1, "covered": 1,
                                         "uncovered": [], "uncovered_count": 0})
        self.assertEqual(out["unsupported"], [])

        def bump(row, metric, kind, qidx, field, delta):
            row[kind][metric]["quarters"][qidx][field] += delta

        mutations = {
            "c5.ev_mean_net": lambda r: bump(r, "PE", "c5", 0, "ev_mean_net", 1e-5),
            "c5.true_median_net": lambda r: bump(r, "PB", "c5", 0, "true_median_net", 1e-5),
            "c5.ev_med_net": lambda r: bump(r, "PS", "c5", 1, "ev_med_net", 1e-5),
            "c4.ev_mean": lambda r: bump(r, "PE", "c4", 0, "ev_mean", 1e-5),
            "c4.cost": lambda r: bump(r, "PB", "c4", 0, "cost", 1e-5),
            "c4.avg_ret": lambda r: bump(r, "PS", "c4", 0, "avg_ret", 1e-5),
            "c4.val_contrib": lambda r: bump(r, "PE", "c4", 0, "val_contrib_mean", 1e-5),
            "c4.fund_contrib": lambda r: bump(r, "PE", "c4", 0, "fund_contrib_mean", 1e-5),
            "c5.best_pair": lambda r: r["c5"]["PE"].__setitem__("best_pair", [1, 1]),
            "c5.passed": lambda r: r["c5"]["PB"].__setitem__("passed", False),
            "c5.reason": lambda r: r["c5"]["PS"].__setitem__("reason", "x"),
            "c4.flags": lambda r: r["c4"]["PE"]["flags"].append("bogus"),
            "c5.quarter_n": lambda r: bump(r, "PE", "c5", 0, "quarter", 1),
            "c5.window": lambda r: r["c5"]["PS"].__setitem__("window", [0.0, 0.1]),
        }
        for label, mutate in mutations.items():
            with self.subTest(label=label):
                row = copy.deepcopy(self.row)
                mutate(row)
                bad = AO.compare_return_index(row, self.expected)
                self.assertTrue(bad, f"{label} 未被发现")
                out = AO.evaluate_returns_fin_oracles({"rows": [row]}, self.inputs)
                c4c5 = next(c for c in out["checks"] if c["id"] == "returns.c4c5")
                self.assertFalse(c4c5["ok"])
                self.assertTrue(c4c5["bad"])

        # a_speed / low_metrics / c4_metrics / c5_metrics 篡改
        for field, value, check_id in (
            ("a_speed", self.row["a_speed"] + 1e-5, "returns.a_speed"),
            ("low_metrics", ["PE", "PB"], "returns.metrics"),
            ("c4_metrics", ["PE", "PB"], "returns.metrics"),
            ("c5_metrics", ["PE", "PB", "PS"], "returns.metrics"),
        ):
            with self.subTest(field=field):
                row = copy.deepcopy(self.row)
                row[field] = value
                out = AO.evaluate_returns_fin_oracles({"rows": [row]}, self.inputs)
                check = next(c for c in out["checks"] if c["id"] == check_id)
                if field == "c5_metrics":
                    # 原值就是 PE/PB/PS，改成别的才有意义
                    row[field] = ["PE", "PB"]
                    out = AO.evaluate_returns_fin_oracles({"rows": [row]}, self.inputs)
                    check = next(c for c in out["checks"] if c["id"] == check_id)
                self.assertFalse(check["ok"])
                self.assertTrue(check["bad"])

        # 输入侧篡改：年费率变化 -> 成本/净期望全变，必须报 bad
        entry_bad = copy.deepcopy(self.entry)
        entry_bad["annual_fee"] = 0.03
        entry_bad["etf_fee_pct"] = 3.0
        bad_inputs = {"return_oracle_inputs": {
            "schema": AO.RETURN_INPUT_SCHEMA,
            "params": dict(AO.DEFAULT_RETURN_PARAMS),
            "indices": {"cn:SYN": entry_bad},
        }}
        out = AO.evaluate_returns_fin_oracles({"rows": [self.row]}, bad_inputs)
        c4c5 = next(c for c in out["checks"] if c["id"] == "returns.c4c5")
        self.assertFalse(c4c5["ok"])
        self.assertTrue(any("cost" in msg for msg in c4c5["bad"]))

    def test_unfrozen_optional_inputs_are_unsupported_not_bad(self):
        # 去掉 fin_points：生产 fundamental_lookup 归因字段无法独立复算
        entry = copy.deepcopy(self.entry)
        entry.pop("fin_points")
        inputs = {"return_oracle_inputs": {
            "schema": AO.RETURN_INPUT_SCHEMA,
            "params": dict(AO.DEFAULT_RETURN_PARAMS),
            "indices": {"cn:SYN": entry},
        }}
        out = AO.evaluate_returns_fin_oracles({"rows": [self.row]}, inputs)
        self.assertTrue(out["unsupported"])
        u = out["unsupported"][0]
        self.assertEqual(u["scope"], "returns.c4c5")
        self.assertIn("fin_points", u["reason"])
        self.assertIn("fund_contrib_mean", u["fields"])
        c4c5 = next(c for c in out["checks"] if c["id"] == "returns.c4c5")
        self.assertFalse(c4c5["ok"])       # 覆盖不全 -> 不通过
        self.assertEqual(c4c5["bad"], [])  # 但不误报篡改
        self.assertEqual(out["coverage"]["returns"]["partial_count"], 1)

        # 去掉 r_cp：avg_total_ret/avg_div 无法独立复算
        entry2 = copy.deepcopy(self.entry)
        entry2.pop("r_cp")
        inputs2 = {"return_oracle_inputs": {
            "schema": AO.RETURN_INPUT_SCHEMA,
            "params": dict(AO.DEFAULT_RETURN_PARAMS),
            "indices": {"cn:SYN": entry2},
        }}
        out2 = AO.evaluate_returns_fin_oracles({"rows": [self.row]}, inputs2)
        u2 = [x for x in out2["unsupported"] if x["scope"] == "returns.c4c5"]
        self.assertTrue(any("r_cp" in x["reason"] for x in u2))
        c4c5_2 = next(c for c in out2["checks"] if c["id"] == "returns.c4c5")
        self.assertFalse(c4c5_2["ok"])
        self.assertEqual(c4c5_2["bad"], [])

    def test_missing_input_is_uncovered(self):
        out = AO.evaluate_returns_fin_oracles(
            {"rows": [self.row]},
            {"return_oracle_inputs": {
                "schema": AO.RETURN_INPUT_SCHEMA,
                "params": dict(AO.DEFAULT_RETURN_PARAMS), "indices": {}}})
        cov = out["coverage"]["returns"]
        self.assertEqual(cov["required"], 1)
        self.assertEqual(cov["covered"], 0)
        self.assertEqual(cov["uncovered"], ["cn:SYN"])
        check = next(c for c in out["checks"] if c["id"] == "returns.c4c5")
        self.assertFalse(check["ok"])


class TestSyntheticFinancialOracle(unittest.TestCase):
    Q1 = _fin_point("2026-03-31", "2026-04-30", np_ttm=100.0, equity=1000.0,
                    revenue_ttm=200.0, report_type="first_quarterly_report")
    Q2 = _fin_point("2026-06-30", "2026-08-25", np_ttm=120.0, equity=1100.0,
                    revenue_ttm=220.0, report_type="interim_report")

    def test_pass_two_adjacent_quarters(self):
        r = AO.recompute_c6_index(_c6_entry([self.Q1, self.Q2]))
        self.assertTrue(r["passed"])
        self.assertEqual((r["status"], r["reason"]), ("pass", ""))
        self.assertEqual(r["parts"], {
            "PE": "净利润TTM：+20.00%", "PB": "净资产：+10.00%",
            "PS": "营业总收入TTM：+10.00%"})
        self.assertEqual(r["streaks"], {"PE": 1, "PB": 1, "PS": 1})
        self.assertEqual(r["metric_pairs"]["PE"], {"prev": 100.0, "current": 120.0})
        self.assertEqual(r["periods"], ["2026-03-31", "2026-06-30"])
        self.assertEqual(r["interval_quarters"], 1)
        self.assertEqual(r["missing_quarters"], [])
        self.assertEqual(r["marker"], "")
        self.assertEqual(r["oracle_inputs"], {
            "g_anomaly": False, "insufficient_periods": False,
            "gap_pending": False, "period_gap": 1, "gap_states": [],
            "confirmed_decline": False, "missing_fields": False})
        self.assertEqual(r["oracle_expected"], {"status": "pass", "reason": ""})
        # 独立判定：没有 gap_states / verification 字段
        self.assertNotIn("gap_states", r)
        self.assertNotIn("verification", r)

    def test_decline_rejected(self):
        q2 = dict(self.Q2, np_ttm=90.0, revenue_ttm=220.0)
        r = AO.recompute_c6_index(_c6_entry([self.Q1, q2]))
        self.assertFalse(r["passed"])
        self.assertEqual((r["status"], r["reason"]),
                         ("rejected", "条件5_财务未上升"))
        self.assertTrue(r["oracle_inputs"]["confirmed_decline"])
        self.assertEqual(r["parts"]["PE"], "净利润TTM：-10.00%")
        self.assertIn("净利润TTM：-10.00%（连涨0季）", r["detail"])

    def test_missing_field(self):
        q2 = dict(self.Q2, revenue_ttm=None)
        r = AO.recompute_c6_index(_c6_entry([self.Q1, q2]))
        self.assertEqual((r["status"], r["reason"]), ("unjudged", "财务字段缺失"))
        self.assertTrue(r["oracle_inputs"]["missing_fields"])
        self.assertEqual(r["parts"]["PS"], "营业总收入TTM：缺数据")
        self.assertEqual(r["streaks"]["PS"], 0)
        self.assertIsNone(r["metric_pairs"]["PS"]["current"])

    def test_insufficient_periods(self):
        r = AO.recompute_c6_index(_c6_entry([self.Q1]))
        self.assertEqual((r["status"], r["reason"]),
                         ("unjudged", "财务报告不足两期"))
        self.assertTrue(r["oracle_inputs"]["insufficient_periods"])
        self.assertEqual(r["parts"], {})
        self.assertEqual(r["streaks"], {})
        self.assertNotIn("periods", r)

    def test_gap_E_and_evidence_id(self):
        prev = _fin_point("2025-12-31", "2026-04-30", np_ttm=100.0, equity=1000.0,
                          revenue_ttm=200.0, report_type="annual_report")
        raw_sha = "ab" * 32
        entry = _c6_entry(
            [prev, self.Q2],
            gap_observations={"2026-03-31": {
                "outcome": "empty", "raw_rows": 0, "raw_sha256": raw_sha}},
            gap_request=_gap_request())
        r = AO.recompute_c6_index(entry)
        self.assertTrue(r["passed"])
        self.assertEqual(r["gap_states"], ["E"])
        self.assertEqual(r["marker"], AO.GAP_MARKER)
        self.assertEqual(r["verification"]["verified"], ["2026-03-31"])
        vr = r["verification"]["results"]["2026-03-31"]
        self.assertEqual(vr["state"], "E")
        self.assertEqual(vr["detail"], "理杏仁该季度查询无记录")
        self.assertEqual(vr["raw_rows"], 0)
        self.assertEqual(vr["usable_rows"], [])
        self.assertEqual(vr["url"], _gap_request()["url"])
        key = ("930604", "cn", "non_financial", "2026-03-31",
               tuple(AO.GAP_QUERY_METRICS), "2026-12-18")
        want_id = hashlib.sha256(f"{key}|E|{raw_sha}".encode()).hexdigest()[:16]
        self.assertEqual(vr["evidence_id"], want_id)
        self.assertIn(AO.GAP_MARKER + "（最新报告期 2026-06-30", r["detail"])
        self.assertEqual(r["oracle_inputs"]["gap_states"], ["E"])
        self.assertEqual(r["oracle_inputs"]["period_gap"], 2)

    def test_gap_H_core_period(self):
        prev = _fin_point("2025-06-30", "2025-08-30", np_ttm=100.0, equity=1000.0,
                          revenue_ttm=200.0, report_type="interim_report")
        latest = _fin_point("2026-06-30", "2026-08-25", np_ttm=150.0, equity=1200.0,
                            revenue_ttm=260.0, report_type="interim_report")
        obs = {p: {"outcome": "empty", "raw_rows": 0, "raw_sha256": s * 64}
               for p, s in (("2025-09-30", "ab"), ("2025-12-31", "cd"),
                            ("2026-03-31", "ef"))}
        r = AO.recompute_c6_index(_c6_entry(
            [prev, latest], gap_observations=obs, gap_request=_gap_request()))
        self.assertEqual((r["status"], r["reason"]),
                         ("unjudged", "核心定期报告期不可得"))
        self.assertEqual(r["gap_states"], ["E", "H", "E"])
        self.assertEqual(r["interval_quarters"], 4)
        self.assertIn("半年报/年报等核心报告期缺失", r["detail"])
        self.assertNotIn("parts", r)
        self.assertNotIn("verification", r)

    def test_gap_more_than_12_months(self):
        prev = _fin_point("2024-12-31", "2025-04-30", np_ttm=100.0, equity=1000.0,
                          revenue_ttm=200.0, report_type="annual_report")
        latest = _fin_point("2026-12-31", "2027-03-01", np_ttm=200.0, equity=2000.0,
                            revenue_ttm=400.0, report_type="annual_report")
        r = AO.recompute_c6_index(_c6_entry(
            [prev, latest], as_of="2027-06-30",
            gap_observations={}, gap_request=_gap_request()))
        self.assertEqual((r["status"], r["reason"]),
                         ("unjudged", "跨报告期超过12个月"))
        self.assertEqual(r["interval_quarters"], 8)
        self.assertEqual(len(r["gap_states"]), 7)
        self.assertEqual(set(r["gap_states"]), {"D"})
        self.assertEqual(r["oracle_inputs"]["period_gap"], 8)

    def test_gap_D_error_is_not_disclosed(self):
        prev = _fin_point("2025-12-31", "2026-04-30", np_ttm=100.0, equity=1000.0,
                          revenue_ttm=200.0, report_type="annual_report")
        r = AO.recompute_c6_index(_c6_entry(
            [prev, self.Q2],
            gap_observations={"2026-03-31": {
                "outcome": "error", "error_detail": "TimeoutError:boom"}},
            gap_request=_gap_request()))
        self.assertEqual((r["status"], r["reason"]),
                         ("unjudged", "季度数据缺失未核实"))
        self.assertEqual(r["gap_states"], ["D"])
        self.assertIn("定向核查未确认", r["detail"])
        # 未核实分支不附 verification（与生产 c5_financial_growth 同形）
        self.assertNotIn("verification", r)
        # 历史 D 观测进入 verification.results 时，state/detail/evidence_id 可独立复算
        prev = _fin_point("2025-12-31", "2026-04-30", np_ttm=100.0, equity=1000.0,
                          revenue_ttm=200.0, report_type="annual_report")
        r2 = AO.recompute_c6_index(_c6_entry(
            [prev, self.Q2],
            gap_observations={
                "2026-03-31": {"outcome": "empty", "raw_rows": 0,
                               "raw_sha256": "ab" * 32},
                "2025-09-30": {"outcome": "error", "error_detail": "TimeoutError:boom"},
            },
            gap_request=_gap_request()))
        self.assertTrue(r2["passed"])
        vrs = r2["verification"]["results"]["2025-09-30"]
        self.assertEqual(vrs["state"], "D")
        self.assertEqual(vrs["detail"], "TimeoutError:boom")
        key = ("930604", "cn", "non_financial", "2025-09-30",
               tuple(AO.GAP_QUERY_METRICS), "2026-12-18")
        self.assertEqual(
            vrs["evidence_id"],
            hashlib.sha256(f"{key}|D|".encode()).hexdigest()[:16])

    def test_gap_C_record_exists_but_unusable(self):
        prev = _fin_point("2025-12-31", "2026-04-30", np_ttm=100.0, equity=1000.0,
                          revenue_ttm=200.0, report_type="annual_report")
        bad_row = {"period": "2026-03-31", "reportDate": "2026-04-30",
                   "reportType": "annual_report", "np_ttm": 1.0, "equity": 2.0,
                   "revenue_ttm": 3.0}
        r = AO.recompute_c6_index(_c6_entry(
            [prev, self.Q2],
            gap_observations={"2026-03-31": {
                "outcome": "rows", "raw_sha256": "12" * 32, "rows": [bad_row]}},
            gap_request=_gap_request()))
        self.assertEqual((r["status"], r["reason"]),
                         ("unjudged", "理杏仁季度记录字段缺失/不可用"))
        self.assertEqual(r["gap_states"], ["C"])
        self.assertEqual(r["verification"]["verified"], [])
        self.assertIn("不计算跨期：2026-03-31", r["detail"])
        vrs = r["verification"]["results"]["2026-03-31"]
        self.assertEqual(vrs["state"], "C")
        self.assertEqual(vrs["detail"], "报告类型不匹配:annual_report")
        self.assertEqual(vrs["usable_rows"], [])

    def test_gap_rows_earliest_version_B(self):
        prev = _fin_point("2025-12-31", "2026-04-30", np_ttm=100.0, equity=1000.0,
                          revenue_ttm=200.0, report_type="annual_report")
        rows = [
            {"period": "2025-09-30", "reportDate": "2025-10-25",
             "reportType": "third_quarterly_report", "np_ttm": 1.0,
             "equity": 1.0, "revenue_ttm": 1.0},
            {"period": "2025-09-30", "reportDate": "2025-10-20",
             "reportType": "third_quarterly_report", "np_ttm": 2.0,
             "equity": 2.0, "revenue_ttm": 2.0},
        ]
        obs = {
            "2026-03-31": {"outcome": "empty", "raw_rows": 0,
                           "raw_sha256": "ab" * 32},
            "2025-09-30": {"outcome": "rows", "raw_sha256": "cd" * 32,
                           "rows": rows},
        }
        r = AO.recompute_c6_index(_c6_entry(
            [prev, self.Q2], gap_observations=obs, gap_request=_gap_request()))
        self.assertTrue(r["passed"])
        v = r["verification"]["results"]["2025-09-30"]
        self.assertEqual(v["state"], "B")
        self.assertEqual(v["detail"], "有效定期报告原版")
        self.assertEqual(v["report_date"], "2025-10-20")
        self.assertEqual(v["report_type"], "third_quarterly_report")
        self.assertEqual(len(v["usable_rows"]), 1)
        self.assertEqual(v["usable_rows"][0]["np_ttm"], 2.0)
        # B 的 raw_rows 是整次响应行数（2），不是可用行数
        self.assertEqual(v["raw_rows"], 2)

    def test_gap_pending_when_no_observations_key(self):
        prev = _fin_point("2025-12-31", "2026-04-30", np_ttm=100.0, equity=1000.0,
                          revenue_ttm=200.0, report_type="annual_report")
        r = AO.recompute_c6_index(_c6_entry([prev, self.Q2]))
        self.assertEqual((r["status"], r["reason"]),
                         ("unjudged", "季度缺口待核查"))
        self.assertTrue(r["oracle_inputs"]["gap_pending"])
        self.assertEqual(r["oracle_inputs"]["gap_states"], ["D"])

    def test_anomaly_detection_and_forward_propagation(self):
        p0 = _fin_point("2024-12-31", "2025-03-01", np_ttm=100.0, equity=100.0,
                        revenue_ttm=100.0, report_type="annual_report")
        p1 = _fin_point("2025-03-31", "2025-04-30", np_ttm=40.0, equity=40.0,
                        revenue_ttm=40.0, report_type="first_quarterly_report")
        p2 = _fin_point("2025-06-30", "2025-08-30", np_ttm=200.0, equity=200.0,
                        revenue_ttm=200.0)
        p3 = _fin_point("2025-09-30", "2025-10-30", np_ttm=300.0, equity=300.0,
                        revenue_ttm=300.0)
        r = AO.recompute_c6_index(_c6_entry([p0, p1, p2, p3]))
        self.assertEqual((r["status"], r["reason"]),
                         ("unjudged", "财务数据异常待核"))
        self.assertTrue(r["oracle_inputs"]["g_anomaly"])
        # 首次异常在 2025-03-31，之后 2025-06-30 与 2025-09-30 也传播打标
        self.assertEqual(r["anomaly_periods"], ["2025-09-30", "2025-06-30"])
        self.assertEqual(r["periods"], ["2025-06-30", "2025-09-30"])
        self.assertIn(AO.ANOMALY_REASON, r["detail"])
        self.assertEqual(r["parts"], {})
        self.assertEqual(r["streaks"], {})

    def test_missing_parent_equity_is_marked_not_backfilled(self):
        q1 = _fin_point("2026-03-31", "2026-04-30", np_ttm=100.0, equity=None,
                        revenue_ttm=200.0, report_type="first_quarterly_report")
        q2 = _fin_point("2026-06-30", "2026-08-25", np_ttm=120.0, equity=None,
                        revenue_ttm=220.0)
        daily = [{"date": "2026-04-30", "mc": 1000.0, "pb": 2.0},
                 {"date": "2026-08-25", "mc": 1200.0, "pb": 2.0}]
        r = AO.recompute_c6_index(_c6_entry([q1, q2], daily=daily))
        self.assertFalse(r["passed"])
        self.assertEqual((r["status"], r["reason"]), ("unjudged", "缺财报权益字段"))
        self.assertEqual(r["parts"], {"PB": "缺财报权益字段"})
        self.assertEqual(r["metric_pairs"], {"PB": {"prev": None, "current": None}})

    def test_aggregate_c6_pass_tamper_and_unsupported(self):
        expected = AO.recompute_c6_index(_c6_entry([self.Q1, self.Q2]))
        row = {"area": "cn", "code": "930604", "low_metrics": ["PE", "PB", "PS"],
               "c6": expected}
        inputs = {"c6_oracle_inputs": {
            "schema": AO.C6_INPUT_SCHEMA,
            "indices": {"cn:930604": _c6_entry([self.Q1, self.Q2])}}}
        out = AO.evaluate_returns_fin_oracles({"rows": [row]}, inputs)
        c6c = next(c for c in out["checks"] if c["id"] == "c6.financial")
        self.assertTrue(c6c["ok"], c6c["bad"])
        self.assertEqual(out["coverage"]["c6"]["covered"], 1)
        self.assertEqual(out["unsupported"], [])

        tampered_fields = [
            ("parts", lambda t: t["parts"].__setitem__("PE", "净利润TTM：+999.00%")),
            ("status", lambda t: t.__setitem__("status", "rejected")),
            ("passed", lambda t: t.__setitem__("passed", False)),
            ("metric_pairs", lambda t: t["metric_pairs"]["PE"].__setitem__("current", 120.01)),
            ("oracle_inputs", lambda t: t["oracle_inputs"].__setitem__("confirmed_decline", True)),
            ("oracle_expected", lambda t: t["oracle_expected"].__setitem__("status", "rejected")),
            ("streaks", lambda t: t["streaks"].__setitem__("PE", 9)),
            ("detail", lambda t: t.__setitem__("detail", "篡改")),
        ]
        for label, mutate in tampered_fields:
            with self.subTest(tamper=label):
                t = copy.deepcopy(expected)
                mutate(t)
                bad = AO.compare_c6_index({"c6": t}, expected)
                self.assertTrue(bad, f"{label} 未被发现")
                out2 = AO.evaluate_returns_fin_oracles(
                    {"rows": [dict(row, c6=t)]}, inputs)
                c = next(x for x in out2["checks"] if x["id"] == "c6.financial")
                self.assertFalse(c["ok"])
                self.assertTrue(c["bad"])

        # verification.evidence_id / raw hash 篡改
        prev = _fin_point("2025-12-31", "2026-04-30", np_ttm=100.0, equity=1000.0,
                          revenue_ttm=200.0, report_type="annual_report")
        gap_entry = _c6_entry(
            [prev, self.Q2],
            gap_observations={"2026-03-31": {
                "outcome": "empty", "raw_rows": 0, "raw_sha256": "ab" * 32}},
            gap_request=_gap_request())
        exp_e = AO.recompute_c6_index(gap_entry)
        t = copy.deepcopy(exp_e)
        t["verification"]["results"]["2026-03-31"]["evidence_id"] = "0" * 16
        bad = AO.compare_c6_index({"c6": t}, exp_e)
        self.assertTrue(any("evidence_id" in m for m in bad), bad)
        self.assertEqual(
            AO.compare_c6_index({"c6": exp_e}, exp_e), [])
        # row.c6_metrics（若未来生产写入）必须等于 c6.metrics
        bad = AO.compare_c6_index(
            {"c6": exp_e, "c6_metrics": ["PE"]}, exp_e)
        self.assertTrue(any("c6_metrics" in m for m in bad), bad)

        # 只有 reported_state 的缺口观测 -> unsupported（不是 bad）
        rs_entry = _c6_entry(
            [prev, self.Q2],
            gap_observations={"2026-03-31": {
                "outcome": "reported_state", "reported_state": "E"}},
            gap_request=_gap_request())
        out3 = AO.evaluate_returns_fin_oracles(
            {"rows": [{"area": "cn", "code": "930604",
                       "low_metrics": ["PE", "PB", "PS"], "c6": exp_e}]},
            {"c6_oracle_inputs": {
                "schema": AO.C6_INPUT_SCHEMA,
                "indices": {"cn:930604": rs_entry}}})
        c = next(x for x in out3["checks"] if x["id"] == "c6.financial")
        self.assertFalse(c["ok"])
        self.assertEqual(c["bad"], [])
        self.assertTrue(out3["unsupported"])
        self.assertEqual(out3["unsupported"][0]["scope"], "c6.financial")

    def test_visible_from_must_equal_report_date(self):
        q = dict(self.Q1, visible_from="2026-05-01")  # reportDate 是 2026-04-30
        with self.assertRaises(AO.OracleInputError):
            AO.recompute_c6_index(_c6_entry([q, self.Q2]))


class TestRealV463Data(unittest.TestCase):
    """真实冻结缓存/报告组全量对照；纯代码 checkout 缺报告或缓存时跳过。"""

    @classmethod
    def setUpClass(cls):
        results_path = REPORT_DIR / "results.json"
        cache_ok = (CACHE_ROOT / "cache" / "fundamental").is_dir() \
            and (CACHE_ROOT / "cache" / "screen").is_dir() \
            and (CACHE_ROOT / "cache" / "fs").is_dir() \
            and (CACHE_ROOT / "cache" / "etf").is_dir()
        if not results_path.is_file() or not cache_ok:
            raise unittest.SkipTest(
                "缺 reports_screen/20261220/results.json 或冻结缓存"
                "（可设 IIA_ORACLE_CACHE_ROOT 指向含 cache/ 的备份根）")
        cls.results = json.loads(results_path.read_text(encoding="utf-8"))
        cls.inputs = AO.build_oracle_inputs_from_cache(CACHE_ROOT)
        cls.out = AO.evaluate_returns_fin_oracles(cls.results, cls.inputs)

    def test_real_v463_full_coverage_and_all_checks_pass(self):
        out = self.out
        for c in out["checks"]:
            self.assertTrue(c["ok"], f"{c['id']}: {c['detail']} / {c['bad'][:5]}")
        cov = out["coverage"]
        self.assertEqual(cov["returns"]["required"], 84)
        self.assertEqual(cov["returns"]["covered"], 84)
        self.assertEqual(cov["returns"]["uncovered_count"], 0)
        self.assertEqual(cov["returns"]["partial_count"], 0)
        self.assertEqual(cov["returns"]["a_speed"]["required"], 26)
        self.assertEqual(cov["returns"]["a_speed"]["covered"], 26)
        self.assertEqual(cov["c6"]["required"], 31)
        self.assertEqual(cov["c6"]["covered"], 31)
        self.assertEqual(cov["c6"]["uncovered_count"], 0)
        self.assertEqual(cov["c6"]["unsupported_count"], 0)
        self.assertEqual(out["unsupported"], [])
        # 实际覆盖到的字段样例：C4/C5 最佳持有期、样本数、成本/净期望/真实中位
        row = next(r for r in self.results["rows"] if r["code"] == "930604")
        self.assertEqual(row["c4"]["PE"]["best_pair"], [1, 2])
        self.assertIsNotNone(row["c4"]["PE"]["quarters"][0]["ev_mean_net"])
        self.assertIsNotNone(row["c4"]["PE"]["quarters"][0]["true_median_net"])
        # 4 个 c6 缺口行（3 个有 verification + 1 个 anomaly）真实复算
        self.assertEqual(
            sum(1 for r in self.results["rows"]
                if r.get("c6") and r["c6"].get("gap_states")), 4)

    def test_builders_do_not_embed_production_outputs(self):
        for key, entry in self.inputs["return_oracle_inputs"]["indices"].items():
            self.assertNotIn("c4", entry, key)
            self.assertNotIn("c5", entry, key)
            self.assertNotIn("a_speed", entry, key)
            self.assertIn("dates", entry)
            self.assertIn("cp", entry)
            self.assertIn("pe", entry)
            self.assertIn("annual_fee", entry)
            self.assertEqual(entry["annual_fee"], entry["etf_fee_pct"] / 100.0)
        for key, entry in self.inputs["c6_oracle_inputs"]["indices"].items():
            self.assertNotIn("c6", entry, key)
            self.assertIn("fin_points", entry)
            self.assertIn("low_metrics", entry)
            self.assertIn("as_of", entry)
        # 有缺口 E 的三行都带上了 gap_observations，且都是可独立复算的 empty 回执
        gap_keys = [k for k, e in self.inputs["c6_oracle_inputs"]["indices"].items()
                    if e.get("gap_observations")]
        self.assertTrue(gap_keys)
        for k in gap_keys:
            for obs in self.inputs["c6_oracle_inputs"]["indices"][k]["gap_observations"].values():
                self.assertIn(obs["outcome"], ("empty", "no_data"))

    def test_real_tamper_fails(self):
        tampered = copy.deepcopy(self.results)
        # 篡改一个入选行 c4 的净期望均值
        r_ret = next(r for r in tampered["rows"]
                     if r["status"] == "selected" and r["c4"].get("PE"))
        r_ret["c4"]["PE"]["quarters"][0]["ev_mean_net"] += 1e-6
        # 篡改一个 c6 行的 metric_pairs
        r_c6 = next(r for r in tampered["rows"]
                    if r.get("c6") and r["c6"].get("metric_pairs"))
        m = next(iter(r_c6["c6"]["metric_pairs"]))
        r_c6["c6"]["metric_pairs"][m]["current"] += 1.0
        out = AO.evaluate_returns_fin_oracles(tampered, self.inputs)
        c4c5 = next(c for c in out["checks"] if c["id"] == "returns.c4c5")
        c6c = next(c for c in out["checks"] if c["id"] == "c6.financial")
        self.assertFalse(c4c5["ok"])
        self.assertTrue(any("ev_mean_net" in b for b in c4c5["bad"]), c4c5["bad"][:5])
        self.assertFalse(c6c["ok"])
        self.assertTrue(any("metric_pairs" in b for b in c6c["bad"]), c6c["bad"][:5])
        # 其余行仍完全通过：bad 只来自被篡改的两行
        self.assertEqual(out["coverage"]["returns"]["covered"], 83)
        self.assertEqual(out["coverage"]["c6"]["covered"], 30)


if __name__ == "__main__":
    unittest.main()
