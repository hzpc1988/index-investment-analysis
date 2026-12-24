# -*- coding: utf-8 -*-
"""source_rules 的离线纯规则测试（仅标准库，不触网、不读生产缓存）。"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

import source_rules as rules


# ------------------------------------------------------------------ a) NAV


def test_nav_match_quantizes_to_common_precision_strictly():
    assert rules.nav_match("1.23450", "1.23449") is True  # both -> 1.2345
    assert rules.nav_match("2.0", "2.0000") is True
    # 绝对差 2e-5 < 5e-5，但 quantize 成 1.2345 / 1.2346：必须判不等。
    assert rules.nav_match("1.23454", "1.23456") is False
    assert rules.nav_match("1.23454", "1.23455") is False
    # precision 可调；3 位时二者都为 1.235。
    assert rules.nav_match("1.23454", "1.23455", precision=3) is True
    assert rules.nav_match(Decimal("1.765432"), Decimal("1.765431")) is True


@pytest.mark.parametrize("a,b", [
    (None, "1.0"), ("1.0", None), ("", "1.0"), ("1.0", "abc"),
    ("NaN", "1.0"), ("Infinity", "1.0"),
    ("0", "0"), ("-1.0", "-1.0"), (True, True),
])
def test_nav_match_invalid_or_nonpositive_never_matches(a, b):
    assert rules.nav_match(a, b) is False


@pytest.mark.parametrize("precision", [-1, 19, 1.5, True, "4"])
def test_nav_match_rejects_bad_precision(precision):
    with pytest.raises(ValueError):
        rules.nav_match("1.0", "1.0", precision=precision)


# ------------------------------------------------------------------ b) price


def test_price_match_quantizes_by_tick_and_requires_equality():
    assert rules.price_match("2.050", "2.0500") is True
    assert rules.price_match("2.0499", "2.050") is True  # both -> 2.050
    # 差一个 tick 仍是两源不一致，不是“容差内相等”。
    assert rules.price_match("2.050", "2.051") is False
    assert rules.price_match("2.05049", "2.0505") is False  # -> 2.050 / 2.051
    assert rules.price_match("10.001", "10.004", tick="0.01") is True
    assert rules.price_match("10.004", "10.009", tick="0.01") is False


@pytest.mark.parametrize("a,b,tick", [
    (None, "2.0", "0.001"), ("2.0", "not-a-price", "0.001"),
    ("0", "0", "0.001"), ("-2.0", "2.0", "0.001"),
    ("NaN", "2.0", "0.001"), ("2.0", "2.0", "0"),
    ("2.0", "2.0", "-0.001"), ("2.0", "2.0", "NaN"),
])
def test_price_match_bad_values_or_tick_return_or_raise(a, b, tick):
    if tick in ("0", "-0.001", "NaN"):
        with pytest.raises(ValueError):
            rules.price_match(a, b, tick=tick)
    else:
        assert rules.price_match(a, b, tick=tick) is False


# ------------------------------------------------------------------ c) volume


def test_volume_match_exact_and_one_minimum_unit():
    assert rules.volume_match("1000", "1000") is True
    assert rules.volume_match("1000", "1001") is True   # 最多 1 份额
    assert rules.volume_match("1000", "1002") is False
    assert rules.volume_match("1000", "1001", tolerance_min_units=0) is False
    # 手 -> 份，显式换算；10 手 = 1000 份。
    assert rules.volume_match("10", "1000", unit_a="lot", unit_b="share") is True
    assert rules.volume_match("10", "1001", unit_a="手", unit_b="份") is True
    assert rules.volume_match("10", "1002", unit_a="手", unit_b="份") is False
    assert rules.volume_match("10", "1000", unit_a="lot", unit_b="share",
                              lot_size=200) is False


def test_volume_match_one_lot_tolerance_is_configurable():
    assert rules.volume_match("1000", "1050", tolerance_min_units=1,
                              min_unit="lot") is True
    assert rules.volume_match("1000", "1101", tolerance_min_units=1,
                              min_unit="lot") is False
    assert rules.volume_match("1000", "1099", tolerance_min_units=0,
                              min_unit="lot") is False


def test_normalize_volume_and_invalid_inputs():
    assert rules.normalize_volume("2.5", "lot") == Decimal("250")
    assert rules.normalize_volume("0", "share") == Decimal("0")
    assert rules.normalize_volume("-1", "share") is None
    assert rules.normalize_volume(None, "share") is None
    with pytest.raises(ValueError):
        rules.normalize_volume("1", "万手")
    with pytest.raises(ValueError):
        rules.normalize_volume("1", "lot", lot_size=0)
    with pytest.raises(ValueError):
        rules.volume_match("1", "1", unit_a="bogus")
    with pytest.raises(ValueError):
        rules.volume_match("1", "1", tolerance_min_units=-1)
    with pytest.raises(ValueError):
        rules.volume_match("1", "1", min_unit="bogus")
    assert rules.volume_match(None, "1") is False
    assert rules.volume_match("1", "NaN") is False


# ------------------------------------------------- d) 字段状态/单源权限


def test_field_status_distinguishes_ok_conflict_single_and_source_error():
    assert rules.field_status([("a", Decimal("1")), ("b", Decimal("1.0"))]) == rules.OK
    assert rules.field_status([("a", "1.0"), ("b", "1.1")]) == rules.CONFLICT
    # 双源均到但量化后不同，用 NAV matcher 判 conflict。
    assert rules.field_status(
        [("a", "1.23454"), ("b", "1.23456")], matcher=rules.nav_match) == rules.CONFLICT

    one_missing = rules.diagnose_field([
        rules.SourceReading("lixinger_price", "2.05"),
        rules.SourceReading("tencent_price", None, "missing"),
    ])
    assert one_missing.status == rules.SINGLE_SOURCE
    assert one_missing.valid_sources == ("lixinger_price",)
    assert one_missing.missing_sources == ("tencent_price",)

    one_error = rules.diagnose_field([
        rules.SourceReading("lixinger_price", "2.05"),
        {"source": "tencent_price", "state": "error"},
    ])
    assert one_error.status == rules.SINGLE_SOURCE
    assert one_error.error_sources == ("tencent_price",)
    assert one_error.has_source_error is True

    all_error = rules.diagnose_field([
        {"source": "a", "state": "error"},
        {"source": "b", "state": "error"},
    ])
    assert all_error.status == rules.SOURCE_ERROR
    assert all_error.error_sources == ("a", "b")


def test_field_status_missing_invalid_stale_precedence_and_value_none():
    assert rules.field_status([{"source": "a", "state": "missing"},
                               {"source": "b", "state": "missing"}]) == rules.MISSING
    assert rules.field_status([{"source": "a", "state": "stale"},
                               {"source": "b", "state": "missing"}]) == rules.STALE
    assert rules.field_status([{"source": "a", "state": "invalid"},
                               {"source": "b", "state": "stale"}]) == rules.INVALID
    assert rules.field_status([{"source": "a", "state": "error"},
                               {"source": "b", "state": "invalid"}]) == rules.SOURCE_ERROR
    assert rules.field_status([]) == rules.MISSING
    # state=ok 但 value 缺失，归一为 missing。
    d = rules.diagnose_field([{"source": "a", "value": None}])
    assert d.status == rules.MISSING and d.missing_sources == ("a",)

    with pytest.raises(ValueError):
        rules.field_status([{"source": "a", "state": "typo"}])
    with pytest.raises(ValueError):
        rules.field_status([{"value": "1.0"}])


def test_single_source_permissions_for_official_and_mirrors():
    for source in ("exchange", "sse", "szse"):
        assert rules.single_source_allowed(
            "shares", source, decision="selected") is True
        assert rules.single_source_allowed(
            "shares", source, decision="rejected") is True

    for source in ("fund_manager", "eastmoney_lsjz", "lixinger_net_value"):
        assert rules.single_source_allowed(
            "nav", source, decision="selected") is True
        assert rules.single_source_allowed(
            "nav", source, decision="rejected") is True

    assert rules.single_source_allowed(
        "price", "lixinger_price", decision="selected") is True
    assert rules.single_source_allowed(
        "price", "lixinger_price", decision="rejected") is True
    assert rules.single_source_allowed(
        "price", "exchange_eod", decision="rejected") is True
    assert rules.single_source_allowed(
        "price", "tencent_price", decision="selected") is False
    assert rules.single_source_allowed(
        "price", "tencent_price", decision="rejected") is False
    assert rules.single_source_allowed(
        "volume", "tencent_price", decision="selected") is False
    # 腾讯可作为观测/展示的单源，但不能参与硬决策。
    assert rules.single_source_allowed("price", "tencent_price") is True


def test_single_source_permissions_fee_live_historical_and_candidate_no_etf():
    assert rules.single_source_allowed(
        "fee", "eastmoney_fee", decision="selected", live=True) is True
    assert rules.single_source_allowed(
        "fee", "eastmoney_fee", decision="selected", live=False) is False
    assert rules.single_source_allowed(
        "fee", "eastmoney_fee", decision="selected", live=False,
        has_effective_date=True) is True
    assert rules.single_source_allowed(
        "fee", "eastmoney_fee", decision="rejected", live=True) is False
    assert rules.single_source_allowed(
        "fee", "fund_contract", decision="selected") is True

    assert rules.single_source_allowed(
        "candidates", "lixinger_tracking", decision="no_etf") is False
    assert rules.single_source_allowed(
        "candidates", "lixinger_tracking", decision="selected") is True
    assert rules.single_source_allowed(
        "candidates", "independent_product_list", decision="no_etf") is False
    assert rules.no_etf_rejection_allowed(["lixinger_tracking"]) is False
    assert rules.no_etf_rejection_allowed(["independent_product_list"]) is False
    assert rules.no_etf_rejection_allowed(
        ["lixinger_tracking", "independent_product_list"]) is True
    assert rules.no_etf_rejection_allowed(
        ["candidate_a", "candidate_b", "exchange_master"]) is True
    assert rules.single_source_allowed("candidates", "no_such_source",
                                       decision="no_etf") is False
    with pytest.raises(ValueError):
        rules.single_source_allowed("price", "lixinger_price", decision="maybe")


# ------------------------------------------------ e) verified_empty / pending


def test_empty_status_is_field_specific():
    assert rules.empty_status("shares", publication_pending=True) == rules.EMPTY_PENDING
    assert rules.empty_status("shares") == rules.MISSING
    # 时序字段即使“确认过”也不能空=不存在。
    assert rules.empty_status("shares", confirmed=True) == rules.MISSING
    assert rules.empty_status("nav", publication_pending=True) == rules.EMPTY_PENDING
    assert rules.empty_status("price") == rules.MISSING
    assert rules.empty_status("volume") == rules.MISSING
    assert rules.empty_status("fee") == rules.MISSING
    assert rules.empty_status("shares", complete=False) == rules.MISSING

    # 枚举域只有完整且全部独立源确认才可 verified_empty。
    assert rules.empty_status("candidates", confirmed=False) == rules.EMPTY_PENDING
    assert rules.empty_status("candidates", confirmed=True) == rules.VERIFIED_EMPTY
    assert rules.empty_status("candidates", confirmed=True,
                              publication_pending=True) == rules.EMPTY_PENDING
    assert rules.empty_status("candidates", confirmed=True,
                              complete=False) == rules.MISSING
    assert rules.empty_status("listing", confirmed=True) == rules.VERIFIED_EMPTY
    assert rules.empty_status("listing", confirmed=False) == rules.EMPTY_PENDING
    with pytest.raises(ValueError):
        rules.empty_status("no_such_domain")


# ------------------------------------------------ f) 候选并集 / PIT / unmapped


def test_candidate_union_live_keeps_single_source_codes_and_marks_unverified():
    got = rules.candidate_union({"510300", "159915"}, {"510300", "588000"})
    assert got.codes == ("159915", "510300", "588000")
    assert got.both == ("510300",)
    assert got.a_only == ("159915",)
    assert got.b_only == ("588000",)
    assert got.candidate_unverified is True
    assert got.candidate_unverified_codes == ("159915", "588000")
    assert got.pit_unverified_codes == ()
    assert got.historical_candidate_unverified is False

    b_only = rules.candidate_union({}, {"159915"})
    assert b_only.codes == ("159915",)
    assert b_only.a_only == () and b_only.b_only == ("159915",)
    assert b_only.candidate_unverified is True
    assert rules.single_source_allowed(
        "candidates", "lixinger_tracking", decision="no_etf") is False

    same = rules.candidate_union({"510300"}, {"510300"})
    assert same.codes == ("510300",)
    assert same.candidate_unverified is False


def test_candidate_union_historical_pit_caps_and_does_not_guess_missing_evidence():
    a = {
        "000001": {"listing_date": "2020-01-02",
                   "tracking_valid_from": "2020-01-02"},
        "000002": {"listing_date": "2025-01-02",
                   "tracking_valid_from": "2025-01-02"},  # 尚未上市
        "000003": {"listing_date": "2020-01-02",
                   "tracking_valid_from": "2020-01-02",
                   "tracking_valid_to": "2024-01-02"},  # 跟踪已结束
        "000004": {"listing_date": "2020-01-02",
                   "delist_date": "2024-01-02",
                   "tracking_valid_from": "2020-01-02"},  # 已退市
        "000005": {},  # 无 PIT 字段：保留但不能称已证实
        "000006": {"listing_date": "2025-01-02",
                   "tracking_valid_from": "2025-01-02"},  # 与 B 冲突
    }
    b = {
        "000001": {"listing_date": "2020-01-02",
                   "tracking_valid_from": "2020-01-02"},
        "000006": {"listing_date": "2020-01-02",
                   "tracking_valid_from": "2020-01-02"},
        "000007": {"listing_date": "2020-01-02",
                   "tracking_valid_from": "2020-01-02"},
    }
    got = rules.candidate_union(a, b, as_of=dt.date(2024, 6, 30))
    assert got.raw_codes == (
        "000001", "000002", "000003", "000004", "000005", "000006", "000007")
    assert got.codes == ("000001", "000005", "000006", "000007")
    assert got.excluded_by_pit == ("000002", "000003", "000004")
    assert got.both == ("000001", "000006")
    assert got.a_only == ("000005",)
    assert got.b_only == ("000007",)
    # 000006 A 说尚未上市、B 说有效：不能静默采信任一边，保留并告警。
    assert got.pit_unverified_codes == ("000005", "000006")
    assert got.candidate_unverified_codes == ("000005", "000007")
    assert got.historical_candidate_unverified is True
    assert got.candidate_unverified is True


def test_candidate_union_historical_requires_dates_and_accepts_as_of_string():
    got = rules.candidate_union(
        [{"code": "000001"}],
        [{"code": "000002", "listing_date": "2020-01-01",
          "tracking_valid_from": "2020-01-01"}],
        as_of="2024-06-30")
    assert got.codes == ("000001", "000002")
    assert got.pit_unverified_codes == ("000001",)
    assert got.historical_candidate_unverified is True
    with pytest.raises(ValueError):
        rules.candidate_union({"000001"}, set(), as_of="not-a-date")


def test_unmapped_funds_and_candidate_record_inputs():
    def rec(code, listing=None, tracking=None):
        return rules.CandidateRecord(
            code, listing_date=listing, tracking_valid_from=tracking)

    a = {rec("510300", dt.date(2020, 1, 1), dt.date(2020, 1, 1))}
    b = [{"fund_code": "159915", "listed_from": "2020-01-01",
          "valid_from": "2020-01-01"}]
    got = rules.candidate_union(a, b, as_of="2024-01-02")
    assert got.codes == ("159915", "510300")
    assert got.pit_unverified_codes == ()
    assert got.candidate_unverified is True
    assert rules.unmapped_funds(
        ["510300", "159915", "999999", "588000"], got.codes
    ) == ("588000", "999999")
    # 映射侧也接受 CandidateRecord/mapping。
    assert rules.unmapped_funds(
        {"510300": {}, "159915": {}},
        [rec("510300"), {"code": "159915"}],
    ) == ()


# ------------------------------------------------ f) 官方日历 / lag / 新鲜度

_CAL = rules.OfficialCalendar(
    open_dates=frozenset({
        dt.date(2025, 1, 2), dt.date(2025, 1, 3), dt.date(2025, 1, 6),
        dt.date(2025, 1, 7), dt.date(2025, 1, 8), dt.date(2025, 1, 9),
        dt.date(2025, 1, 10),
    }),
    coverage_start=dt.date(2025, 1, 2),
    coverage_end=dt.date(2025, 1, 10),
    market="cn",
    source="exchange official notice",
)


def test_calendar_status_requires_official_coverage():
    assert rules.calendar_status(dt.date(2025, 1, 3), _CAL) == rules.CALENDAR_OPEN
    assert rules.calendar_status("2025-01-04", _CAL) == rules.CALENDAR_CLOSED
    assert rules.calendar_status(dt.date(2025, 1, 1), _CAL) == rules.CALENDAR_UNVERIFIED
    assert rules.calendar_status(dt.date(2025, 1, 11), _CAL) == rules.CALENDAR_UNVERIFIED
    # 覆盖外即使日期不在 open_dates 也不能猜成休市。
    assert rules.calendar_status("2025-01-12", _CAL) == rules.CALENDAR_UNVERIFIED
    with pytest.raises(ValueError):
        rules.OfficialCalendar(frozenset(), dt.date(2025, 1, 2),
                               dt.date(2025, 1, 1))
    with pytest.raises(ValueError):
        rules.calendar_status("not-a-date", _CAL)


def test_trading_day_lag_counts_open_days_not_calendar_days():
    assert rules.trading_day_lag("2025-01-03", "2025-01-06", _CAL) == 1  # 周五->周一
    assert rules.trading_day_lag("2025-01-02", "2025-01-06", _CAL) == 2
    assert rules.trading_day_lag("2025-01-06", "2025-01-06", _CAL) == 0
    assert rules.trading_day_lag("2025-01-06", "2025-01-03", _CAL) is None
    assert rules.trading_day_lag("2025-01-01", "2025-01-06", _CAL) is None
    assert rules.trading_day_lag("2025-01-03", "2025-01-04", _CAL) is None


def test_freshness_limits_all_daily_fields_unified_t2():
    # 第6轮最终理解：日频官方字段统一 T/T-1/T-2（境内/QDII、份额、价量均到 T-2）。
    assert rules.max_lag_for("shares") == 2
    assert rules.max_lag_for("nav") == 2
    assert rules.max_lag_for("nav", qdii=True) == 2
    assert rules.max_lag_for("price") == 2

    assert rules.freshness_status(
        "shares", "2025-01-03", "2025-01-06", _CAL) == rules.FRESH
    assert rules.freshness_status(
        "shares", "2025-01-02", "2025-01-06", _CAL) == rules.FRESH
    assert rules.freshness_status(
        "shares", "2025-01-02", "2025-01-07", _CAL) == rules.STALE
    assert rules.freshness_status(
        "nav", "2025-01-03", "2025-01-06", _CAL) == rules.FRESH
    assert rules.freshness_status(
        "nav", "2025-01-02", "2025-01-06", _CAL) == rules.FRESH
    assert rules.freshness_status(
        "nav", "2025-01-02", "2025-01-07", _CAL) == rules.STALE
    assert rules.freshness_status(
        "nav", "2025-01-02", "2025-01-06", _CAL, qdii=True) == rules.FRESH
    assert rules.freshness_status(
        "nav", "2025-01-02", "2025-01-07", _CAL, qdii=True) == rules.STALE

    assert rules.freshness_status(
        "price", "2025-01-03", "2025-01-06", _CAL) == rules.FRESH
    assert rules.freshness_status(
        "price", "2025-01-02", "2025-01-06", _CAL) == rules.FRESH
    assert rules.freshness_status(
        "price", "2025-01-02", "2025-01-07", _CAL) == rules.STALE
    assert rules.freshness_status(
        "price", "2025-01-06", "2025-01-06", _CAL) == rules.FRESH

    assert rules.freshness_status(
        "shares", None, "2025-01-06", _CAL) == rules.MISSING
    assert rules.freshness_status(
        "shares", "2025-01-07", "2025-01-06", _CAL) == rules.INVALID
    # 数据早于官方覆盖：不能按周末/工作日猜测 lag。
    assert rules.freshness_status(
        "shares", "2025-01-01", "2025-01-06", _CAL) == rules.CALENDAR_UNVERIFIED
    # 目标日不在官方覆盖或不是开市日。
    assert rules.freshness_status(
        "shares", "2025-01-08", "2025-01-11", _CAL) == rules.CALENDAR_UNVERIFIED
    assert rules.freshness_status(
        "shares", "2025-01-03", "2025-01-04", _CAL) == rules.CALENDAR_UNVERIFIED
