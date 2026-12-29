# -*- coding: utf-8 -*-
"""v3.0 独立审计 oracle 纯函数测试。

audit_oracle 本身只用标准库 + calc_oracle；本测试里的 stats.backtest /
stats.percentile 仅作为差分基准（测试代码可以 import 生产实现）。
"""
from __future__ import annotations

import ast
import datetime as dt
import random
import sys
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import audit_oracle as ao  # noqa: E402
import calc_oracle as co  # noqa: E402
from stats import backtest as bt  # noqa: E402  （仅测试用：XIRR 差分基准）
from stats import percentile as sp  # noqa: E402  （仅测试用：分位差分基准）


# ---------------------------------------------------------------- 独立性与导入

_ALLOWED_AUDIT_IMPORTS = {
    "__future__",
    "bisect",
    "collections",
    "datetime",
    "math",
    "typing",
    "calc_oracle",
}


def _imported_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def test_audit_module_imports_only_stdlib_and_calc_oracle():
    roots = _imported_roots(Path(ao.__file__))
    assert roots <= _ALLOWED_AUDIT_IMPORTS
    assert not roots & {"stats", "report", "report_backtest", "report_audit",
                        "screen", "distribution", "etf_data", "fundamentals"}


# ---------------------------------------------------------------- 估值分位

class TestLatestValuationPercentile:
    def test_empty_and_short_series_return_none(self):
        assert ao.latest_valuation_percentile([]) is None
        assert ao.latest_valuation_percentile([1.0] * 99) is None
        assert ao.latest_valuation_percentile(list(range(1, 100))) is None
        assert ao.latest_valuation_percentile(range(1, 100)) is None

    def test_first_score_appears_at_the_100th_point(self):
        assert ao.latest_valuation_percentile(list(range(1, 100))) is None
        # 100 个点严格升序：最后一点 rank=100 -> (100-1)/(100-1)=1.0
        assert ao.latest_valuation_percentile(list(range(1, 101))) == pytest.approx(1.0)
        # 100 个点严格降序：最后一点最小 rank=1 -> 0.0
        assert ao.latest_valuation_percentile(list(range(100, 0, -1))) == pytest.approx(0.0)

    def test_ties_use_average_rank(self):
        # 1..49 互异，后面 51 个 50.0 并列：less=49, equal=51
        values = list(range(1, 51)) + [50.0] * 50
        expected = ((49 + (51 + 1) / 2.0) - 1.0) / 99.0
        assert ao.latest_valuation_percentile(values) == pytest.approx(expected)
        # 全部并列 -> 平均秩 (1+100)/2 = 50.5 -> 0.5
        assert ao.latest_valuation_percentile([7.0] * 100) == pytest.approx(0.5)
        # 0 是无效估值倍数（PE/PB/PS 分母为 0 无定义），稠密口径直接拒绝，
        # 不会排成最低；缺失感知口径才把它当缺失跳过。
        with pytest.raises(ValueError):
            ao.latest_valuation_percentile([0.0] * 50 + [-0.0] * 50)
        # 累计有效观测不足 100（0 不计数）→ 无分位；补足 100 个有效值后才有。
        assert ao.latest_valuation_percentile_missing(
            [0.0] * 50 + [5.0] * 50) is None
        assert ao.latest_valuation_percentile_missing(
            [0.0] * 50 + [5.0] * 100) == pytest.approx(0.5)

    def test_negative_values_sort_after_non_negative(self):
    # PC估值排序：1..95 在前，然后 -20 < -15 < -10 < -5 < -1
        values = list(range(1, 96)) + [-15.0, -10.0, -5.0, -1.0, -20.0]
        got = ao.latest_valuation_percentile(values)
    # 最后一点 -20 在PC估值排序里排第 96（自然升序会排第 1）
        assert got == pytest.approx((96 - 1) / 99.0)
        assert got > 0.9
    # 最后一点 -1 是PC估值排序最大 -> rank=100 -> 1.0
        values_max = list(range(1, 96)) + [-20.0, -15.0, -10.0, -5.0, -1.0]
        assert ao.latest_valuation_percentile(values_max) == pytest.approx(1.0)
        # 负值不删：全负序列也能出分位（-5 最大 -> 1.0）
        negatives = [-10.0, -9.0, -8.0, -7.0, -6.0] * 19 + [-5.0, -4.0, -3.0, -2.0, -1.0]
        assert len(negatives) == 100
        assert ao.latest_valuation_percentile(negatives) == pytest.approx(1.0)

    def test_after_warmup_it_is_expanding_not_rolling_100(self):
        # 150 个点：最后一点 1.0 与首个 1.0 并列；扩张窗口 rank=1.5 -> 0.5/149
        values = [1.0] + list(range(2, 150)) + [1.0]
        got = ao.latest_valuation_percentile(values)
        assert got == pytest.approx((1.5 - 1.0) / 149.0)
        # 若错误地只取最近 100 个滚动点，最后一点会是 rank=1 -> 0.0
        assert got != pytest.approx(0.0)
        assert got == pytest.approx(sp.expanding_percentiles(values)[-1], abs=1e-12)

    @pytest.mark.parametrize("bad_values", [
        [float("nan")],
        [1.0] * 99 + [float("nan")],
        [float("nan")] + [1.0] * 100,
        [1.0] * 98 + [float("nan"), 1.0],
    ])
    def test_nan_raises_value_error(self, bad_values):
        with pytest.raises(ValueError):
            ao.latest_valuation_percentile(bad_values)

    def test_none_inputs_raise_value_error(self):
        with pytest.raises(ValueError):
            ao.latest_valuation_percentile(None)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            ao.latest_valuation_percentile([None] * 100)  # type: ignore[list-item]
        with pytest.raises(ValueError):
            ao.latest_valuation_percentile([1.0] * 98 + [None, 1.0])  # type: ignore[list-item]

    def test_differential_against_production_expanding_percentiles(self):
        rng = random.Random(20261220)
        for _ in range(40):
            n = rng.choice([0, 1, 50, 98, 99, 100, 101, 137, 250])
            pool = [x if x else 0.01
                    for x in (round(rng.uniform(-30, 60), 2) for _ in range(rng.randint(1, 12)))]
            values = [
                rng.choice(pool) if rng.random() < 0.5 else round(rng.uniform(-30, 60), 3)
                for _ in range(n)
            ]
            values = [0.01 if v == 0 else v for v in values]   # 0 不是有效估值倍数
            got = ao.latest_valuation_percentile(values)
            want = sp.expanding_percentiles(values)[-1] if values else None
            if want is None:
                assert got is None
            else:
                assert got == pytest.approx(want, abs=1e-12)


# ---------------------------------------------------------------- XIRR

class TestXirr:
    def test_known_365_day_cashflow_is_ten_percent(self):
        flows = [(dt.date(2021, 1, 1), -1000.0), (dt.date(2022, 1, 1), 1100.0)]
        got = ao.xirr(flows)
        assert got is not None
        assert got == pytest.approx(0.10, abs=1e-6)
        assert got == bt._xirr(flows)

    def test_2020_leap_year_cashflow_uses_366_days(self):
        d0, d1 = dt.date(2020, 1, 1), dt.date(2021, 1, 1)
        assert (d1 - d0).days == 366
        flows = [(d0, -1000.0), (d1, 1100.0)]
        got = ao.xirr(flows)
        expected = 1.10 ** (365.0 / 366.0) - 1.0
        assert got == pytest.approx(expected, abs=1e-9)
        assert got == bt._xirr(flows)
        # 跨闰年不是精确 0.10（差约 2.8e-4）；按 366 天折算才与生产一致
        assert abs(got - 0.10) > 1e-4

    def test_cashflow_across_feb_29(self):
        d0, d1 = dt.date(2020, 2, 28), dt.date(2020, 3, 1)
        assert (d1 - d0).days == 2
        flows = [(d0, -100000.0), (d1, 101000.0)]
        expected = 1.01 ** (365.0 / 2.0) - 1.0
        got = ao.xirr(flows)
        assert got == pytest.approx(expected, abs=1e-9)
        assert got == bt._xirr(flows)

    def test_empty_and_all_same_sign_return_none(self):
        d0 = dt.date(2020, 1, 1)
        d1 = dt.date(2020, 6, 1)
        assert ao.xirr([]) is None
        assert ao.xirr(iter(())) is None
        for flows in (
            [(d0, 100.0), (d1, 200.0)],
            [(d0, -100.0), (d1, -200.0)],
            [(d0, 0.0), (d1, 0.0)],
            [(d0, 0.0), (d1, 100.0)],
            [(d0, 0.0), (d1, -100.0)],
            [(d0, 100.0)],
            [(d0, -100.0)],
        ):
            assert ao.xirr(flows) is None

    def test_no_root_in_bracket_returns_none(self):
        d0 = dt.date(2020, 1, 1)
        # 有正负号但 NPV 在两端都为负：区间内无根
        no_root = [
            (d0, -100.0),
            (dt.date(2021, 1, 1), 50.0),
            (dt.date(2022, 1, 1), 100.0),
            (dt.date(2023, 1, 1), -1000.0),
        ]
        assert ao.xirr(no_root) is None
        # 需要的年化收益率高于 1000%：NPV 在两端都为正
        above_band = [(d0, -100.0), (dt.date(2020, 1, 2), 2000.0)]
        assert ao.xirr(above_band) is None
        assert bt._xirr(no_root) is None
        assert bt._xirr(above_band) is None

    def test_generator_input_and_multi_flow_npv(self):
        base = dt.date(2020, 1, 1)
        flows = [
            (base, -1000.0),
            (dt.date(2020, 7, 1), 300.0),
            (dt.date(2021, 1, 1), 800.0),
            (dt.date(2021, 7, 1), 200.0),
        ]
        got = ao.xirr(flow for flow in flows)
        assert got is not None
        npv = sum(
            f / (1.0 + got) ** ((d - base).days / 365.0) for d, f in flows
        )
        assert abs(npv) < 1e-7
        assert got == bt._xirr(flows)

    def test_random_differential_against_production_xirr(self):
        rng = random.Random(20261220)
        base = dt.date(2016, 1, 1)
        mixed_found = 0
        for _ in range(300):
            n = rng.randint(1, 8)
            offsets = sorted(rng.randrange(0, 365 * 7) for _ in range(n))
            dates = [base + dt.timedelta(days=o) for o in offsets]
            amounts = []
            for _ in range(n):
                magnitude = 0.0 if rng.random() < 0.1 else round(rng.uniform(10.0, 5000.0), 2)
                amounts.append(magnitude * rng.choice((-1.0, 1.0)))
            flows = list(zip(dates, amounts))
            got = ao.xirr(flows)
            want = bt._xirr(flows)
            if want is None:
                assert got is None
            else:
                mixed_found += 1
                assert got == want
        assert mixed_found > 50


# ---------------------------------------------------------------- BH 与年化

class TestBuyAndHoldAndAnnualized:
    @pytest.mark.parametrize("last,first,expected", [
        (110.0, 100.0, 0.1),
        (100.0, 100.0, 0.0),
        (50.0, 200.0, -0.75),
        (123.45, 100.0, 0.2345),
        (1.0, 3.0, 1.0 / 3.0 - 1.0),
    ])
    def test_same_start_buy_hold(self, last, first, expected):
        assert ao.same_start_buy_hold(last, first) == pytest.approx(expected, abs=1e-12)
        assert ao.same_start_buy_hold(last, first) == last / first - 1.0

    @pytest.mark.parametrize("last,first", [
        (None, 100.0),
        (110.0, None),
        (None, None),
        (110.0, 0.0),
        (0.0, 100.0),
        (110.0, -1.0),
        (-1.0, 100.0),
        (float("nan"), 100.0),
        (110.0, float("nan")),
        (float("inf"), 100.0),
        (110.0, float("inf")),
        (float("-inf"), 100.0),
    ])
    def test_same_start_buy_hold_missing_or_nonpositive_returns_none(self, last, first):
        assert ao.same_start_buy_hold(last, first) is None

    def test_annualized_return_matches_report_backtest_formula(self):
        # 统一 365 日/年：report_backtest.annualized_return: (1+cum)**(365/days)-1
        # 1460 天 = 4 * 365 天，1.4641 = 1.1**4 -> 年化 10%
        assert ao.annualized_return(0.4641, 1460) == pytest.approx(0.10, abs=1e-12)
        assert ao.annualized_return(0.1, 365) == pytest.approx(
            1.1 ** (365.0 / 365.0) - 1.0, abs=1e-15)
        # 366 天闰年、731 天、730 天均按 365 日折算，而非旧 365.25。
        assert ao.annualized_return(0.1, 366) == pytest.approx(
            1.1 ** (365.0 / 366.0) - 1.0, abs=1e-15)
        assert ao.annualized_return(0.21, 731) == pytest.approx(
            1.21 ** (365.0 / 731.0) - 1.0, abs=1e-15)
        assert ao.annualized_return(0.0, 365) == 0.0
        assert ao.annualized_return(-0.5, 730) == pytest.approx(
            0.5 ** (365.0 / 730.0) - 1.0, abs=1e-15)

    @pytest.mark.parametrize("cum,days", [
        (None, 365),
        (0.1, 0),
        (0.1, -1),
        (-1.0, 365),
        (-1.5, 365),
        (None, 0),
    ])
    def test_annualized_return_none_cases(self, cum, days):
        assert ao.annualized_return(cum, days) is None


# ---------------------------------------------------------------- 容差

class TestCloseEnough:
    def test_none_semantics(self):
        assert ao.close_enough(None, None) is True
        assert ao.close_enough(None, 0.0) is False
        assert ao.close_enough(0.0, None) is False
        assert ao.close_enough(None, None, abs_tol=0.0, rel_tol=0.0) is True

    def test_default_absolute_tolerance_boundary(self):
        # |0 - 1e-6| == abs_tol -> True；略大 -> False
        assert ao.close_enough(0.0, 1e-6) is True
        assert ao.close_enough(0.0, 1.0000001e-6) is False
        assert ao.close_enough(0.0, -1e-6) is True
        assert ao.close_enough(1.0, 1.0) is True
        assert ao.close_enough(1.0, 1.0 + 1e-5) is False

    def test_default_relative_tolerance_wins_for_large_values(self):
        # rel 1e-6 * 1e6 = 1.0，远宽于 abs 1e-6
        assert ao.close_enough(1_000_000.0, 1_000_000.999) is True
        assert ao.close_enough(1_000_000.0, 1_000_002.0) is False

    def test_section_8_3_percentile_abs_tolerance(self):
        # 分位 abs <= 1e-9
        assert ao.close_enough(0.0, 1e-9, abs_tol=1e-9, rel_tol=0.0) is True
        assert ao.close_enough(0.0, 2e-9, abs_tol=1e-9, rel_tol=0.0) is False
        assert ao.close_enough(0.5, 0.5 + 1e-9, abs_tol=1e-9, rel_tol=0.0) is True
        assert ao.close_enough(0.5, 0.5 + 5e-9, abs_tol=1e-9, rel_tol=0.0) is False
        # 默认宽松参数会把 5e-9 的差判为接近；专用容差必须收紧
        assert ao.close_enough(0.5, 0.5 + 5e-9) is True

    def test_section_8_3_financial_ratio_rel_tolerance(self):
        # 财务比率 rel <= 1e-9
        assert ao.close_enough(2.0, 2.0 * (1 + 0.5e-9), abs_tol=0.0, rel_tol=1e-9) is True
        assert ao.close_enough(2.0, 2.0 * (1 + 1e-8), abs_tol=0.0, rel_tol=1e-9) is False
        assert ao.close_enough(100.0, 100.0 * (1 + 0.5e-9), abs_tol=0.0, rel_tol=1e-9) is True
        assert ao.close_enough(100.0, 100.0 * (1 + 1e-8), abs_tol=0.0, rel_tol=1e-9) is False

    @pytest.mark.parametrize("a,b", [
        (float("nan"), float("nan")),
        (float("nan"), 0.0),
        (0.0, float("nan")),
        (float("inf"), float("inf")),
        (float("-inf"), float("-inf")),
        (float("inf"), 1e308),
        (float("-inf"), -1e308),
        (None, float("nan")),
        (float("nan"), None),
    ])
    def test_nan_and_inf_are_never_close(self, a, b):
        assert ao.close_enough(a, b) is False


# ---------------------------------------------------------------- 季度序号

class TestQuarterIndex:
    @pytest.mark.parametrize("period,expected", [
        ("2024-01-01", 2024 * 4 + 0),
        ("2024-02-29", 2024 * 4 + 0),
        ("2024-03-31", 2024 * 4 + 0),
        ("2024-04-01", 2024 * 4 + 1),
        ("2024-06-30", 2024 * 4 + 1),
        ("2024-07-01", 2024 * 4 + 2),
        ("2024-09-30", 2024 * 4 + 2),
        ("2024-10-01", 2024 * 4 + 3),
        ("2024-12-31", 2024 * 4 + 3),
        ("2023-12-31", 2023 * 4 + 3),
        ("2000-02-29", 2000 * 4 + 0),
        ("1999-12-31", 1999 * 4 + 3),
    ])
    def test_quarter_boundaries(self, period, expected):
        assert ao.quarter_index(period) == expected

    def test_adjacent_quarters_differ_by_one_across_boundaries(self):
        assert ao.quarter_index("2024-04-01") - ao.quarter_index("2024-03-31") == 1
        assert ao.quarter_index("2024-07-01") - ao.quarter_index("2024-06-30") == 1
        assert ao.quarter_index("2024-10-01") - ao.quarter_index("2024-09-30") == 1
        assert ao.quarter_index("2025-01-01") - ao.quarter_index("2024-12-31") == 1
        assert ao.quarter_index("2024-03-31") - ao.quarter_index("2024-01-01") == 0

    @pytest.mark.parametrize("bad", [
        "",
        "not-a-date",
        "2024-13-01",
        "2024-00-10",
        "2024-03-32",
        "2024-02-30",
        "2024/03/31",
        "2024-3-31",
    ])
    def test_invalid_period_raises_value_error(self, bad):
        with pytest.raises(ValueError):
            ao.quarter_index(bad)

    @pytest.mark.parametrize("bad", [None, 20240331, dt.date(2024, 3, 31)])
    def test_non_string_period_raises_type_error(self, bad):
        with pytest.raises(TypeError):
            ao.quarter_index(bad)  # type: ignore[arg-type]


# ---------------------------------------------------------------- C5 evidence

def _c5_row(**overrides):
    evidence = {
        "g_anomaly": False,
        "insufficient_periods": False,
        "confirmed_decline": False,
        "missing_fields": False,
        "period_gap": 1,
        "gap_states": [],
    }
    evidence.update(overrides)
    return {"status": "pass", "reason": "", "oracle_inputs": evidence}


class TestC5Evidence:
    def test_derive_extracts_all_six_c5state_kwargs(self):
        row = _c5_row(
            g_anomaly=True,
            insufficient_periods=True,
            confirmed_decline=True,
            missing_fields=True,
            period_gap=3,
            gap_states=["E", "C"],
        )
        state_kwargs = ao.derive_c5_oracle_state(row)
        assert state_kwargs == {
            "g_anomaly": True,
            "insufficient_periods": True,
            "gap_pending": False,
            "quarter_gap": 3,
            "gap_states": ("E", "C"),
            "confirmed_decline": True,
            "missing_fields": True,
        }
        assert set(state_kwargs) == {
            "g_anomaly", "insufficient_periods", "quarter_gap",
            "gap_states", "confirmed_decline", "missing_fields", "gap_pending",
        }
        state = co.C5State(**state_kwargs)
        assert state.g_anomaly is True
        assert state.insufficient_periods is True
        assert state.quarter_gap == 3
        assert state.gap_states == ("E", "C")
        assert state.confirmed_decline is True
        assert state.missing_fields is True
        # 输入列表未被替换/污染
        assert row["oracle_inputs"]["gap_states"] == ["E", "C"]

    def test_gap_states_tuple_is_accepted(self):
        row = _c5_row(period_gap=2, gap_states=("E",))
        assert ao.derive_c5_oracle_state(row)["gap_states"] == ("E",)

    def test_derive_depends_only_on_oracle_inputs(self):
        row = {"oracle_inputs": _c5_row(
            period_gap=2, gap_states=["E"])["oracle_inputs"]}
        assert ao.derive_c5_oracle_state(row)["quarter_gap"] == 2
        got = ao.evaluate_c5_from_evidence(row)
        assert got == co.C5Expectation(co.STATUS_PASS, "")

    def test_missing_oracle_inputs_raises_value_error(self):
        for row in ({}, {"status": "pass", "reason": ""}):
            with pytest.raises(ValueError):
                ao.derive_c5_oracle_state(row)
            with pytest.raises(ValueError):
                ao.evaluate_c5_from_evidence(row)

    @pytest.mark.parametrize("bad", [None, [], "oracle_inputs", 1])
    def test_oracle_inputs_must_be_mapping(self, bad):
        with pytest.raises(ValueError):
            ao.derive_c5_oracle_state({"oracle_inputs": bad})
        with pytest.raises(ValueError):
            ao.evaluate_c5_from_evidence({"oracle_inputs": bad})

    @pytest.mark.parametrize("field", [
        "g_anomaly", "insufficient_periods", "confirmed_decline",
        "missing_fields", "period_gap", "gap_states",
    ])
    def test_missing_evidence_field_raises_value_error(self, field):
        row = _c5_row()
        del row["oracle_inputs"][field]
        with pytest.raises(ValueError):
            ao.derive_c5_oracle_state(row)
        with pytest.raises(ValueError):
            ao.evaluate_c5_from_evidence(row)

    @pytest.mark.parametrize("field", [
        "g_anomaly", "insufficient_periods", "confirmed_decline",
        "missing_fields",
    ])
    @pytest.mark.parametrize("bad", [0, 1, "false", "true", None, [], {}])
    def test_bool_fields_require_real_bool(self, field, bad):
        with pytest.raises(ValueError):
            ao.derive_c5_oracle_state(_c5_row(**{field: bad}))

    @pytest.mark.parametrize("bad", [True, False, "1", 1.0, None, [1]])
    def test_period_gap_requires_int_not_bool(self, bad):
        with pytest.raises(ValueError):
            ao.derive_c5_oracle_state(_c5_row(period_gap=bad))

    @pytest.mark.parametrize("bad", [
        "CE", "E", None, 1, ["E", 1], ["E", None], {"E": "C"},
    ])
    def test_gap_states_requires_string_list(self, bad):
        with pytest.raises(ValueError):
            ao.derive_c5_oracle_state(_c5_row(gap_states=bad))

    @pytest.mark.parametrize("extra", [
        {},
        {"g_anomaly": True},
        {"period_gap": 2, "gap_states": ["C"], "confirmed_decline": True,
         "missing_fields": True},
        {"period_gap": 5, "gap_states": ["H", "C", "E", "E"],
         "confirmed_decline": True, "missing_fields": True},
        {"period_gap": 4, "gap_states": ["D", "E", "E"]},
    ])
    def test_insufficient_periods_precedes_everything(self, extra):
        row = _c5_row(insufficient_periods=True, **extra)
        assert ao.derive_c5_oracle_state(row)["insufficient_periods"] is True
        got = ao.evaluate_c5_from_evidence(row)
        assert isinstance(got, co.C5Expectation)
        assert (got.status, got.reason) == (
            co.STATUS_UNJUDGED, co.C5_REASON_INSUFFICIENT_PERIODS)

    @pytest.mark.parametrize("evidence,expected", [
        ({}, (co.STATUS_PASS, "")),
        ({"g_anomaly": True}, (co.STATUS_UNJUDGED, co.C5_REASON_ANOMALY)),
        ({"period_gap": 5, "gap_states": ["E", "E", "E", "E"],
          "confirmed_decline": True},
         (co.STATUS_UNJUDGED, co.C5_REASON_GAP_OVER_12M)),
        ({"period_gap": 3, "gap_states": ["E", "H"],
          "confirmed_decline": True},
         (co.STATUS_UNJUDGED, co.C5_REASON_CORE_UNAVAILABLE)),
        ({"period_gap": 3, "gap_states": ["E", "D"],
          "confirmed_decline": True},
         (co.STATUS_UNJUDGED, co.C5_REASON_GAP_UNVERIFIED)),
        ({"confirmed_decline": True}, (co.STATUS_REJECTED, co.C5_REASON_DECLINE)),
        ({"period_gap": 2, "gap_states": ["C"]},
         (co.STATUS_UNJUDGED, co.C5_REASON_RECORD_UNUSABLE)),
        ({"period_gap": 2, "gap_states": ["C"], "confirmed_decline": True},
         (co.STATUS_REJECTED, co.C5_REASON_DECLINE)),
        ({"period_gap": 3, "gap_states": ["E", "E"]}, (co.STATUS_PASS, "")),
        ({"missing_fields": True},
         (co.STATUS_UNJUDGED, co.C5_REASON_FIELD_MISSING)),
        ({"missing_fields": True, "confirmed_decline": True},
         (co.STATUS_REJECTED, co.C5_REASON_DECLINE)),
        ({"g_anomaly": True, "period_gap": 2, "gap_states": ["C"],
          "confirmed_decline": True, "missing_fields": True},
         (co.STATUS_UNJUDGED, co.C5_REASON_ANOMALY)),
    ])
    def test_evaluate_c5_from_evidence_matches_frozen_truth_table(self, evidence, expected):
        got = ao.evaluate_c5_from_evidence(_c5_row(**evidence))
        assert isinstance(got, co.C5Expectation)
        assert (got.status, got.reason) == expected

    def test_evaluate_c5_from_evidence_delegates_to_calc_oracle(self, monkeypatch):
        seen = []
        real = co.evaluate_c5

        def spy(state):
            seen.append(state)
            return real(state)

        monkeypatch.setattr(co, "evaluate_c5", spy)
        row = _c5_row(period_gap=2, gap_states=["C"], confirmed_decline=True)
        got = ao.evaluate_c5_from_evidence(row)
        assert len(seen) == 1
        assert isinstance(seen[0], co.C5State)
        assert seen[0].gap_states == ("C",)
        assert (got.status, got.reason) == (co.STATUS_REJECTED, co.C5_REASON_DECLINE)

    @pytest.mark.parametrize("evidence", [
        {"period_gap": 0},
        {"period_gap": 3, "gap_states": ["E"]},
        {"period_gap": 2, "gap_states": []},
        {"period_gap": 2, "gap_states": [""]},
        # 即使不足两期，C5State 仍要求结构合法的占位
        {"insufficient_periods": True, "period_gap": 0},
    ])
    def test_invalid_c5state_structure_propagates_from_calc_oracle(self, evidence):
        with pytest.raises(co.OracleInputError):
            ao.evaluate_c5_from_evidence(_c5_row(**evidence))


# ---------------------------------------------------------------- ETF evidence

def _etf(code, raw_wan, nav="1", other_checks="pass", **extra):
    row = {
        "code": code,
        "raw_wan": raw_wan,
        "nav": nav,
        "other_checks": other_checks,
    }
    row.update(extra)
    return row


class TestEtfEvidence:
    def test_qualified_pass_selects_largest_size(self):
        rows = [
            _etf("510300", "20000.0004"),
            _etf("510500", "30000.0"),
        ]
        got = ao.evaluate_etf_from_evidence(rows)
        assert isinstance(got, co.EtfDecision)
        assert got.status == co.STATUS_PASS
        assert got.reason == co.ETF_PASS_PROVEN
        assert got.selected_code == "510500"
        assert got.size_yuan == Decimal("300000000")
        assert got.size_max_proven is True
        assert got.qualified_codes == ("510500", "510300")
        assert got.unknown_codes == ()
        assert got.disqualified_codes == ()
        assert got.threats == ()
        assert got == co.decide_etf(rows)

    def test_size_threshold_boundaries_are_exact(self):
        cases = (
            ("19999.999", co.STATUS_REJECT),
            ("20000", co.STATUS_REJECT),
            ("20000.0004", co.STATUS_PASS),
        )
        for raw_wan, expected_status in cases:
            got = ao.evaluate_etf_from_evidence([_etf("510300", raw_wan)])
            assert got.status == expected_status
            if expected_status == co.STATUS_PASS:
                assert got.selected_code == "510300"
                assert got.size_yuan == Decimal("200000004")
            else:
                assert got.reason == co.ETF_REJECT_ALL
                assert got.selected_code is None

    def test_equal_size_unknown_with_smaller_code_is_threat(self):
        same = {"shares_date": "2026-12-22", "nav_date": "2026-12-23",
                "trade_date": "2026-12-23"}
        rows = [
            _etf("B", "20001", **same),
            _etf("A", "20001", **same),
            _etf("000001", "20001", other_checks="unknown", **same),
            _etf("999999", "20000.5", other_checks="unknown", **same),
        ]
        got = ao.evaluate_etf_from_evidence(rows)
        assert got.status == co.STATUS_PASS
        assert got.reason == co.ETF_PASS_UNPROVEN
        assert got.selected_code == "A"
        assert got.size_yuan == Decimal("200010000")
        assert got.size_max_proven is False
        assert got.qualified_codes == ("A", "B")
        assert got.unknown_codes == ("000001", "999999")
        assert got.disqualified_codes == ()
        assert got.threats == ("000001",)
        assert got == co.decide_etf(rows)

    def test_unknown_with_missing_size_is_threat(self):
        rows = [
            _etf("510300", "20000.0004"),
            _etf("510500", None, other_checks="pass"),
        ]
        got = ao.evaluate_etf_from_evidence(rows)
        assert got.status == co.STATUS_PASS
        assert got.reason == co.ETF_PASS_UNPROVEN
        assert got.selected_code == "510300"
        assert got.size_max_proven is False
        assert got.threats == ("510500",)
        assert got.unknown_codes == ("510500",)
        assert got == co.decide_etf(rows)

    def test_no_qualified_with_unknown_is_unjudged(self):
        got = ao.evaluate_etf_from_evidence([
            _etf("A", None),
            _etf("B", "10000"),  # 1 亿元 < 2 亿元
        ])
        assert got.status == co.STATUS_UNJUDGED
        assert got.reason == co.ETF_UNJUDGED_UNKNOWN
        assert got.selected_code is None
        assert got.unknown_codes == ("A",)
        assert got.disqualified_codes == ("B",)

    def test_all_disqualified_is_reject(self):
        got = ao.evaluate_etf_from_evidence([
            _etf("A", "10000"),
            _etf("B", "30000", other_checks="fail"),
        ])
        assert got.status == co.STATUS_REJECT
        assert got.reason == co.ETF_REJECT_ALL
        assert got.selected_code is None
        assert got.qualified_codes == ()
        assert got.unknown_codes == ()
        assert got.disqualified_codes == ("A", "B")

    def test_empty_candidates_is_unjudged_no_candidates(self):
        got = ao.evaluate_etf_from_evidence([])
        assert got.status == co.STATUS_UNJUDGED
        assert got.reason == co.ETF_UNJUDGED_EMPTY
        assert got.selected_code is None

    @pytest.mark.parametrize("field", ["code", "raw_wan", "nav", "other_checks"])
    def test_missing_candidate_field_raises_value_error(self, field):
        row = _etf("510300", "20000.0004")
        del row[field]
        with pytest.raises(ValueError):
            ao.evaluate_etf_from_evidence([row])

    @pytest.mark.parametrize("bad", ["510300", None, 1, ["510300"]])
    def test_non_mapping_candidate_raises_value_error(self, bad):
        with pytest.raises(ValueError):
            ao.evaluate_etf_from_evidence([bad])

    def test_extra_candidate_fields_are_ignored(self):
        rows = [_etf("510300", "20000.0004", name="沪深300ETF", size_yuan=123.0)]
        got = ao.evaluate_etf_from_evidence(rows)
        assert got == co.decide_etf([_etf("510300", "20000.0004")])
        assert got.status == co.STATUS_PASS
        assert got.selected_code == "510300"

    def test_invalid_other_checks_propagates_oracle_error(self):
        with pytest.raises(co.OracleInputError):
            ao.evaluate_etf_from_evidence([
                _etf("510300", "20000.0004", other_checks="maybe"),
            ])

    def test_float_raw_values_are_rejected_by_calc_oracle(self):
        with pytest.raises(TypeError):
            ao.evaluate_etf_from_evidence([_etf("510300", 20000.0004)])
        with pytest.raises(TypeError):
            ao.evaluate_etf_from_evidence([_etf("510300", "20000.0004", nav=1.0)])

    def test_evaluate_etf_from_evidence_delegates_to_calc_oracle(self, monkeypatch):
        seen = []
        real = co.decide_etf

        def spy(candidates, **kw):
            rows = list(candidates)
            seen.append((rows, kw))
            return real(rows, **kw)

        monkeypatch.setattr(co, "decide_etf", spy)
        got = ao.evaluate_etf_from_evidence([_etf("510300", "20000.0004")],
                                            list_confirmed=False)
        assert len(seen) == 1
        assert seen[0][0] == [{
            "code": "510300",
            "raw_wan": "20000.0004",
            "nav": "1",
            "other_checks": "pass",
        }]
        assert seen[0][1] == {"list_confirmed": False}
        assert got.size_max_proven is False
        assert got.status == co.STATUS_PASS
