# -*- coding: utf-8 -*-
"""独立 Python stdlib/unittest 测试：calc_oracle（v3.0 P0 冻结真值表）。"""
from __future__ import annotations

import sys
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import calc_oracle as co  # noqa: E402  (独立 oracle 不导入任何生产模块)

D = Decimal


def _candidate(code: str, raw_wan, nav="1", other_checks="pass", **kw) -> co.EtfCandidate:
    return co.EtfCandidate(code=code, raw_wan=raw_wan, nav=nav,
                           other_checks=other_checks, **kw)


class TestEtfSizeAndThreshold(unittest.TestCase):
    def test_formula_uses_raw_wan_times_10000_times_nav(self):
        self.assertEqual(co.etf_size_yuan("20000.0004", "1"), D("200000004"))
        self.assertEqual(
            co.etf_size_yuan(D("123.45"), D("2.3456")),
            D("123.45") * D("10000") * D("2.3456"),
        )
        self.assertEqual(co.etf_size_yuan(" 20,000.0004 ", "1"), D("200000004"))

    def test_missing_invalid_or_nonpositive_size_is_unknown_not_zero(self):
        for bad in (None, "", "   ", "NaN", "Infinity", "-Infinity",
                    "-1", "0", "not-a-number"):
            with self.subTest(raw_wan=bad):
                self.assertIsNone(co.etf_size_yuan(bad, "1"))
        for bad_nav in (None, "", "NaN", "abc", "-1", "0"):
            with self.subTest(nav=bad_nav):
                self.assertIsNone(co.etf_size_yuan("20000", bad_nav))

    def test_binary_float_is_not_accepted(self):
        with self.assertRaises(TypeError):
            co.etf_size_yuan(20000.0004, "1")
        with self.assertRaises(TypeError):
            co.etf_size_yuan("20000", 1.0)

    def test_threshold_is_strictly_greater_than_two_yi(self):
        cases = (
            (D("1.9999999") * co._ONE_YI, False),
            (D("2.0") * co._ONE_YI, False),
            (D("2.00000004") * co._ONE_YI, True),
        )
        for size, expected in cases:
            with self.subTest(size=size):
                self.assertIs(co.etf_size_passes_min(size), expected)
        with self.assertRaises(co.OracleInputError):
            co.etf_size_passes_min(None)
        with self.assertRaises(TypeError):
            co.etf_size_passes_min(200000000.0)

    def test_exact_boundary_candidates(self):
        # raw_wan * 10000 * nav / 1e8 = 1.9999999 / 2.0 / 2.00000004 亿元
        cases = (
            ("19999.999", "reject"),
            ("20000", "reject"),
            ("20000.0004", "pass"),
        )
        for raw_wan, expected in cases:
            with self.subTest(raw_wan=raw_wan):
                got = co.decide_etf([_candidate("510300", raw_wan)])
                self.assertEqual(got.status, expected)
                if expected == "pass":
                    self.assertEqual(got.selected_code, "510300")
                    self.assertEqual(got.size_yuan, D("200000004"))
                    self.assertEqual(got.size_yuan / co._ONE_YI, D("2.00000004"))
                else:
                    self.assertEqual(got.reason, co.ETF_REJECT_ALL)
                    self.assertIsNone(got.selected_code)

    def test_classification_uses_other_checks_and_exact_size(self):
        self.assertEqual(
            co.classify_etf_candidate("20000.0004", "1", other_checks="pass"),
            ("qualified", D("200000004")),
        )
        self.assertEqual(
            co.classify_etf_candidate("20000", "1", other_checks="pass")[0],
            "disqualified",
        )
        self.assertEqual(
            co.classify_etf_candidate("20000.0004", "1", other_checks="unknown")[0],
            "unknown",
        )
        self.assertEqual(
            co.classify_etf_candidate("20000.0004", "1", other_checks="fail")[0],
            "disqualified",
        )
        # pass 但规模原始值缺失：资料不全，不能判成 0 或否决。
        self.assertEqual(
            co.classify_etf_candidate(None, "1", other_checks="pass"),
            ("unknown", None),
        )


class TestEtfDecision(unittest.TestCase):
    def assert_pass(self, got, code):
        self.assertEqual(got.status, co.STATUS_PASS)
        self.assertEqual(got.selected_code, code)

    def test_max_qualified_uses_exact_size_then_code(self):
        got = co.decide_etf([
            _candidate("510500", "50000"),
            _candidate("159500", "50000"),
            _candidate("000001", "70000"),  # 数量/规模更大，必须由 size 决定而非 code
            _candidate("399001", "30000"),
        ])
        self.assert_pass(got, "000001")
        self.assertEqual(got.qualified_codes,
                         ("000001", "159500", "510500", "399001"))
        self.assertTrue(got.size_max_proven)
        self.assertEqual(got.threats, ())
        self.assertEqual(got.reason, co.ETF_PASS_PROVEN)

    def test_equal_size_qualified_tie_breaks_by_code(self):
        got = co.decide_etf([
            _candidate("510500", "50000"),
            _candidate("159500", "50000"),
        ])
        self.assert_pass(got, "159500")
        self.assertTrue(got.size_max_proven)
        self.assertEqual(got.unknown_codes + got.disqualified_codes, ())

    def test_unknown_equal_size_with_lower_code_is_a_threat(self):
        got = co.decide_etf([
            _candidate("510300", "50000"),
            _candidate("159915", "50000", other_checks="unknown"),
        ])
        self.assert_pass(got, "510300")
        self.assertFalse(got.size_max_proven)
        self.assertEqual(got.threats, ("159915",))
        self.assertEqual(got.reason, co.ETF_PASS_UNPROVEN)

    def test_unknown_equal_size_with_later_code_is_still_a_threat(self):
        got = co.decide_etf([
            _candidate("159915", "50000"),
            _candidate("510300", "50000", other_checks="unknown"),
        ])
        self.assert_pass(got, "159915")
        # 新同规模规则：同规模未知候选可能靠更低费率/更小折溢价/更大成交额翻盘，
        # 不能再按代码直接排除威胁。
        self.assertFalse(got.size_max_proven)
        self.assertEqual(got.threats, ("510300",))

    def test_unknown_larger_or_missing_size_is_a_threat(self):
        cases = (
            _candidate("159915", "60000", other_checks="unknown"),
            _candidate("159915", None, other_checks="unknown"),
        )
        for unknown in cases:
            with self.subTest(unknown=unknown):
                got = co.decide_etf([_candidate("510300", "50000"), unknown])
                self.assert_pass(got, "510300")
                self.assertFalse(got.size_max_proven)
                self.assertEqual(got.threats, ("159915",))

    def test_unknown_strictly_smaller_size_is_not_a_threat(self):
        same = dict(shares_date="2026-12-22", nav_date="2026-12-23",
                    trade_date="2026-12-23")
        got = co.decide_etf([
            _candidate("510300", "50000", **same),
            _candidate("159915", "40000", other_checks="unknown", **same),
        ])
        self.assert_pass(got, "510300")
        self.assertTrue(got.size_max_proven)
        self.assertEqual(got.threats, ())

    def test_unknown_strictly_smaller_on_different_dates_is_still_a_threat(self):
        got = co.decide_etf([
            _candidate("510300", "50000", shares_date="2026-12-22",
                       nav_date="2026-12-23", trade_date="2026-12-23"),
            _candidate("159915", "40000", other_checks="unknown",
                       shares_date="2026-12-21", nav_date="2026-12-22",
                       trade_date="2026-12-22"),
        ])
        self.assert_pass(got, "510300")
        self.assertFalse(got.size_max_proven)
        self.assertEqual(got.threats, ("159915",))

    def test_unconfirmed_list_can_pass_unproven_but_never_absolutely_reject(self):
        got = co.decide_etf([
            _candidate("510300", "50000"),
            _candidate("159915", "40000", other_checks="unknown"),
        ], list_confirmed=False)
        self.assert_pass(got, "510300")
        self.assertFalse(got.size_max_proven)
        self.assertEqual(got.reason, co.ETF_PASS_UNPROVEN)
        rej = co.decide_etf([_candidate("510300", "20000")], list_confirmed=False)
        self.assertEqual(rej.status, co.STATUS_UNJUDGED)
        self.assertEqual(rej.reason, co.ETF_UNJUDGED_LIST_UNCONFIRMED)

    def test_multiple_threats_are_sorted_by_code(self):
        got = co.decide_etf([
            _candidate("510300", "50000"),
            _candidate("600000", "70000", other_checks="unknown"),
            _candidate("159915", "50000", other_checks="unknown"),
        ])
        self.assert_pass(got, "510300")
        self.assertEqual(got.threats, ("159915", "600000"))
        self.assertEqual(got.reason, co.ETF_PASS_UNPROVEN)

    def test_qualified_wins_even_when_unknown_threat_exists(self):
        # v427 产品规则：有合格候选仍可入选，但必须标未证实最大。
        got = co.decide_etf([
            _candidate("510300", "50000"),
            _candidate("159915", None, other_checks="unknown"),
        ])
        self.assert_pass(got, "510300")
        self.assertFalse(got.size_max_proven)
        self.assertEqual(got.reason, co.ETF_PASS_UNPROVEN)

    def test_no_qualified_with_unknown_is_unjudged(self):
        got = co.decide_etf([
            _candidate("510300", "20000", other_checks="fail"),
            _candidate("159915", "200000", other_checks="unknown"),  # 大但未核实
        ])
        self.assertEqual(got.status, co.STATUS_UNJUDGED)
        self.assertEqual(got.reason, co.ETF_UNJUDGED_UNKNOWN)
        self.assertIsNone(got.selected_code)
        self.assertFalse(got.size_max_proven)
        self.assertEqual(got.unknown_codes, ("159915",))

    def test_all_explicitly_disqualified_is_reject(self):
        got = co.decide_etf([
            _candidate("510300", "90000", other_checks="fail"),
            _candidate("159915", "10000"),
            _candidate("510500", "20000"),
        ])
        self.assertEqual(got.status, co.STATUS_REJECT)
        self.assertEqual(got.reason, co.ETF_REJECT_ALL)
        self.assertIsNone(got.selected_code)
        self.assertFalse(got.size_max_proven)
        self.assertEqual(got.disqualified_codes, ("159915", "510300", "510500"))

    def test_explicitly_disqualified_candidate_never_displaces_qualified(self):
        got = co.decide_etf([
            _candidate("510300", "90000", other_checks="fail"),
            _candidate("159915", "50000"),
        ])
        self.assert_pass(got, "159915")
        self.assertEqual(got.disqualified_codes, ("510300",))

    def test_empty_candidates_are_unjudged_not_vacuous_reject(self):
        got = co.decide_etf([])
        self.assertEqual(got.status, co.STATUS_UNJUDGED)
        self.assertEqual(got.reason, co.ETF_UNJUDGED_EMPTY)
        self.assertFalse(got.size_max_proven)

    def test_mapping_input_and_duplicate_or_bad_input_rejected(self):
        got = co.decide_etf([
            {"code": "510300", "raw_wan": "20000.0004", "nav": "1"},
        ])
        self.assert_pass(got, "510300")
        with self.assertRaises(co.OracleInputError):
            co.decide_etf([
                _candidate("510300", "20000"),
                _candidate("510300", "30000"),
            ])
        with self.assertRaises(co.OracleInputError):
            co.decide_etf([_candidate("510300", "20000", other_checks="maybe")])
        with self.assertRaises(TypeError):
            co.decide_etf([{"code": "510300", "raw_wan": 20000.0, "nav": "1"}])


class TestC5TruthTable(unittest.TestCase):
    def assert_c5(self, got, status, reason):
        self.assertEqual((got.status, got.reason), (status, reason))

    def test_g_anomaly_beats_everything(self):
        got = co.c5_expectation(
            g_anomaly=True,
            gap_states=("C", "H", "D", "E"),  # >4 季度、H、C、未核实同时存在
            confirmed_decline=True,
            missing_fields=True,
        )
        self.assert_c5(got, co.STATUS_UNJUDGED, co.C5_REASON_ANOMALY)

    def test_over_12_months_precedes_c_decline_and_h(self):
        got = co.c5_expectation(
            gap_states=("C", "C", "C", "C"),  # gap=5
            confirmed_decline=True,
            missing_fields=True,
        )
        self.assert_c5(got, co.STATUS_UNJUDGED, co.C5_REASON_GAP_OVER_12M)
        got_h = co.c5_expectation(
            gap_states=("H", "C", "E", "E"),  # gap=5，H 也不能覆盖 >12 月
            confirmed_decline=True,
        )
        self.assert_c5(got_h, co.STATUS_UNJUDGED, co.C5_REASON_GAP_OVER_12M)

    def test_four_quarter_distance_is_allowed_five_is_over_12_months(self):
        allowed = co.c5_expectation(gap_states=("E", "E", "E"))  # gap=4
        self.assert_c5(allowed, co.STATUS_PASS, "")
        exceeded = co.c5_expectation(gap_states=("E", "E", "E", "E"))  # gap=5
        self.assert_c5(exceeded, co.STATUS_UNJUDGED, co.C5_REASON_GAP_OVER_12M)

    def test_h_beats_c_and_non_c_e_unknown(self):
        for states in (("H",), ("C", "H", "E"), ("D", "H")):
            with self.subTest(states=states):
                got = co.c5_expectation(
                    gap_states=states, confirmed_decline=True, missing_fields=True)
                self.assert_c5(got, co.STATUS_UNJUDGED,
                               co.C5_REASON_CORE_UNAVAILABLE)

    def test_non_c_e_unknown_beats_c_and_decline(self):
        for states in (("D",), ("C", "D"), ("B",), ("E", "weird")):
            with self.subTest(states=states):
                got = co.c5_expectation(
                    gap_states=states, confirmed_decline=True, missing_fields=True)
                self.assert_c5(got, co.STATUS_UNJUDGED,
                               co.C5_REASON_GAP_UNVERIFIED)

    def test_c_gap_decline_is_rejected_before_c_unjudged(self):
        for states in (("C",), ("C", "E")):
            with self.subTest(states=states):
                got = co.c5_expectation(
                    gap_states=states, confirmed_decline=True, missing_fields=True)
                self.assert_c5(got, co.STATUS_REJECTED, co.C5_REASON_DECLINE)

    def test_c_gap_without_decline_is_unjudged_before_field_missing(self):
        for missing in (False, True):
            with self.subTest(missing=missing):
                got = co.c5_expectation(gap_states=("C",), missing_fields=missing)
                self.assert_c5(got, co.STATUS_UNJUDGED,
                               co.C5_REASON_RECORD_UNUSABLE)

    def test_e_gap_decline_is_rejected(self):
        got = co.c5_expectation(
            gap_states=("E",), confirmed_decline=True, missing_fields=True)
        self.assert_c5(got, co.STATUS_REJECTED, co.C5_REASON_DECLINE)

    def test_e_gap_without_decline_passes_or_reports_missing_fields(self):
        passed = co.c5_expectation(gap_states=("E", "E"))
        self.assert_c5(passed, co.STATUS_PASS, "")
        missing = co.c5_expectation(gap_states=("E",), missing_fields=True)
        self.assert_c5(missing, co.STATUS_UNJUDGED, co.C5_REASON_FIELD_MISSING)

    def test_normal_quarter_decline_precedes_missing_field(self):
        got = co.c5_expectation(confirmed_decline=True, missing_fields=True)
        self.assert_c5(got, co.STATUS_REJECTED, co.C5_REASON_DECLINE)
        missing = co.c5_expectation(missing_fields=True)
        self.assert_c5(missing, co.STATUS_UNJUDGED, co.C5_REASON_FIELD_MISSING)
        passed = co.c5_expectation()
        self.assert_c5(passed, co.STATUS_PASS, "")

    def test_explicit_quarter_gap_is_validated(self):
        state = co.C5State(quarter_gap=4, gap_states=("E", "E", "E"))
        self.assert_c5(co.evaluate_c5(state), co.STATUS_PASS, "")
        with self.assertRaises(co.OracleInputError):
            co.C5State(quarter_gap=3, gap_states=("E",))
        with self.assertRaises(co.OracleInputError):
            co.C5State(quarter_gap=0)
        with self.assertRaises(co.OracleInputError):
            co.c5_expectation(gap_states="E")
        with self.assertRaises(co.OracleInputError):
            co.C5State(gap_states=("",))


if __name__ == "__main__":
    unittest.main(verbosity=2)
