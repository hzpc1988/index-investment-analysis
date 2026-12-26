# -*- coding: utf-8 -*-
"""v483 最终统一口径回归：生命周期硬筛、同口径同日提前停止深查、同规模新规与官方净值。"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from types import SimpleNamespace

import pytest


def _candidate(code: str, raw_wan, nav="1", **kw):
    import calc_oracle as co
    return co.EtfCandidate(code=code, raw_wan=raw_wan, nav=nav, **kw)


def test_lifecycle_evidence_is_archived_and_verified():
    import etf_lifecycle as lc
    assert lc.verify_evidence() == []
    a = lc.lookup("159895", "2026-12-23")
    assert a["hard_disqualified"] is True
    assert a["state"] == "terminated_liquidated"
    assert "无合格ETF" in a["reject_reason_text"]
    assert any(e["file"].endswith("termination_listing_20261217.pdf") for e in a["evidence"])
    b = lc.lookup("512970", "2026-12-23")
    assert b["hard_disqualified"] is True
    assert b["state"] == "liquidation"
    assert "无合格ETF" in b["reject_reason_text"]
    # 目标日早于生效日，不得用未来公告追溯否决。
    assert lc.lookup("159895", "2026-12-14")["hard_disqualified"] is False
    assert lc.lookup("512970", "2026-12-02")["hard_disqualified"] is False


def test_official_nav_archive_real_values_and_custodian_optional():
    import official_nav as on
    expected = {"159936": "1.8524", "159839": "0.3266",
                "159859": "0.3501", "159508": "0.7217"}
    for code, value in expected.items():
        got = on.fetch_official_nav(code, "2026-12-23", live=False)
        assert got["ok"] is True, (code, got.get("errors"))
        assert got["date"] == "2026-12-23"
        assert got["value"] == value
        assert got["access"] == "archived_official_snapshot"
        assert got["evidence_file"].startswith("official_evidence/etf_20261224/")
        assert got["evidence_sha256"]
        # 托管人官网仅为可选补充来源：不要求取得、不作为缺失/待办。
        assert got["custodian"]["optional"] is True
        assert got["custodian"]["state"] == "optional_not_required"
    # 159508 PCF 公告日 12-24 对应的内容日期是 12-23，不能把公告日当净值日。
    got = on.fetch_official_nav("159508", "2026-12-22", live=False)
    assert got["date"] == "2026-12-22" and got["value"] == "0.7296"
    # 不属于管理人适配范围的代码不得伪造官方值。
    assert on.fetch_official_nav("510300", "2026-12-23", live=False)["ok"] is False


def test_unified_t2_freshness_for_price_shares_and_nav(monkeypatch):
    """第6轮：价格/份额/官方净值（境内QDII统一）均接受到 T-2，T-3 才陈旧。"""
    import etf_data
    target = dt.date(2026, 12, 23)
    monkeypatch.setattr(etf_data, "expected_trade_date",
                        lambda area, t, code=None: target)
    monkeypatch.setattr(etf_data, "_price_window",
                        lambda area, expected, code: [expected,
                                                     expected - dt.timedelta(days=1),
                                                     expected - dt.timedelta(days=2)])

    def rec(day: str) -> dict:
        return {"trade_date": day, "close": 1.0, "price_authority_ok": True,
                "volume": 100.0, "amount": 100.0,
                "shares_date": day, "shares_source": "SSE",
                "shares_raw_value": 10000.0, "shares_raw_text": "10000",
                "nav_date": day, "nav": 1.0, "nav_raw_value": "1.0",
                "nav_source": "manager-official", "premium_pct": 0.0,
                "premium_basis": "official_nav_same_day", "fee_complete": True,
                "fee": 0.5, "nav_source_status": "official"}

    for day in ("2026-12-23", "2026-12-22", "2026-12-21"):
        out = etf_data._apply_freshness(rec(day), target, area="cn", code="510300")
        assert out["data_fresh"] is True, (day, out.get("fresh_reason"))
    stale = etf_data._apply_freshness(rec("2026-12-18"), target, area="cn", code="510300")
    assert stale["data_fresh"] is False
    assert "T/T-1/T-2" in stale["fresh_reason"] or "T/T-1/T-2" in stale["fresh_detail"]


def test_lifecycle_hard_screen_rejects_without_any_price_nav_shares_fetch(monkeypatch):
    import screen

    class DS:
        def fetch_tracking_funds(self, code, area=None):
            return SimpleNamespace(ok=True, degraded=False, reason="", data=[{
                "stockCode": "512970", "name": "平安粤港澳大湾区ETF",
                "shortName": "平安粤港澳大湾区ETF", "exchange": "sh"}])

    monkeypatch.setattr(screen, "_candidate_b_lookup",
                        lambda info, as_of=None: {"available": True, "rows": [],
                                                  "confirmed_empty": True,
                                                  "historical_complete": True,
                                                  "fallback": False})
    monkeypatch.setattr(screen, "_cached_end", lambda info: dt.date(2026, 12, 23))
    monkeypatch.setattr(screen.etf_data, "fetch",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应补价格/净值/份额")))
    monkeypatch.setattr(screen.etf_data, "fetch_size",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("生命周期先硬筛")))
    out = screen._etf_judge(SimpleNamespace(code="931000", area="cn", name="大湾区"), DS())
    assert out["status"] == "reject"
    assert out["reason"] == "etf_liquidated"
    assert "无合格ETF" in out["reason_text"]
    assert out["etf"]["code"] == "512970"
    assert out["etfs"][0]["lifecycle_disqualified"] is True
    assert out["etfs"][0]["verification_state"] == "disqualified"


def test_930712_mix_lifecycle_and_size_failures_rejects_no_qualified_etf():
    import screen
    life = {"code": "159895", "size": None, "tier": "LC",
            "lifecycle_disqualified": True,
            "lifecycle_reject_reason_code": "etf_terminated_liquidated",
            "lifecycle_reject_reason_text": "无合格ETF：候选ETF已终止上市并清算",
            "verification_reason": "无合格ETF：候选ETF已终止上市并清算",
            "verification_state": "disqualified"}
    small = [{"code": c, "size": 0.3, "tier": "L3", "data_fresh": True,
              "fresh_reason": "", "trade_date": "2026-12-23", "nav_date": "2026-12-23",
              "shares_date": "2026-12-22", "shares_raw_value": 3000.0,
              "shares_raw_text": "3000", "nav": 1.0, "nav_raw_value": "1.0",
              "size_yuan": "30000000", "size_exact_yi": "0.3", "size_yi": 0.3}
             for c in ("516330", "516260", "159896", "159701")]
    dec = screen._decide_etf([life] + small)
    assert dec["status"] == "reject"
    assert dec["reason"] == "etf_terminated_liquidated"
    assert "无合格ETF" in dec["reason_text"]
    assert dec["etf"]["code"] == "159895"


def test_tiebreak_fee_then_premium_then_amount_then_code():
    import calc_oracle as co
    D = {"shares_date": "2026-12-22", "nav_date": "2026-12-23",
         "trade_date": "2026-12-23"}
    # 规模严格最大者胜，不受更便宜的费率影响。
    got = co.decide_etf([
        _candidate("510500", "50000", nav="1", fee_pct="0.9", fee_comparable=True, **D),
        _candidate("159500", "45000", nav="1", fee_pct="0.1", fee_comparable=True, **D),
    ])
    assert got.selected_code == "510500"
    # 规模相同且同口径同日：双方费率完整可比时，低费率胜。
    got = co.decide_etf([
        _candidate("510500", "50000", nav="1", fee_pct="0.60", fee_comparable=True, **D),
        _candidate("159500", "50000", nav="1", fee_pct="0.20", fee_comparable=True, **D),
    ])
    assert got.selected_code == "159500"
    # 关键费率缺失 → 不得跳项用后项定胜负；只按代码确定性兜底。
    got = co.decide_etf([
        _candidate("510500", "50000", nav="1", fee_pct=None, fee_comparable=False,
                   premium_abs="0.01", premium_basis="same-day", **D),
        _candidate("159500", "50000", nav="1", fee_pct="0.10", fee_comparable=True,
                   premium_abs="0.03", premium_basis="same-day", **D),
    ])
    assert got.selected_code == "159500"
    # 双方费率相同 → 同口径同日折溢价绝对值更小者胜。
    got = co.decide_etf([
        _candidate("510500", "50000", nav="1", fee_pct="0.60", fee_comparable=True,
                   premium_abs="0.05", premium_basis="same-day", amount_avg_20d="100", **D),
        _candidate("159500", "50000", nav="1", fee_pct="0.60", fee_comparable=True,
                   premium_abs="0.02", premium_basis="same-day", amount_avg_20d="200", **D),
    ])
    assert got.selected_code == "159500"
    # 折溢价同口径同日且绝对值相同 → 同一固定20日区间日均成交额更大者胜。
    got = co.decide_etf([
        _candidate("510500", "50000", nav="1", fee_pct="0.60", fee_comparable=True,
                   premium_abs="0.02", premium_basis="same-day", amount_avg_20d="100", **D),
        _candidate("159500", "50000", nav="1", fee_pct="0.60", fee_comparable=True,
                   premium_abs="0.02", premium_basis="same-day", amount_avg_20d="200", **D),
    ])
    assert got.selected_code == "159500"
    # 全部相同 → 基金代码升序兜底（仅确定性，不表示小代码更好）。
    got = co.decide_etf([
        _candidate("510500", "50000", nav="1", fee_pct="0.60", fee_comparable=True,
                   premium_abs="0.02", premium_basis="same-day", amount_avg_20d="100", **D),
        _candidate("159500", "50000", nav="1", fee_pct="0.60", fee_comparable=True,
                   premium_abs="0.02", premium_basis="same-day", amount_avg_20d="100", **D),
    ])
    assert got.selected_code == "159500"
    # 异日数字相等不属经济同规模：不得启动全序，直接代码兜底。
    got = co.decide_etf([
        _candidate("159500", "50000", nav="1", fee_pct="0.90", fee_comparable=True,
                   premium_abs="0.09", premium_basis="same-day", amount_avg_20d="100",
                   shares_date="2026-12-21", nav_date="2026-12-22", trade_date="2026-12-22"),
        _candidate("510500", "50000", nav="1", fee_pct="0.10", fee_comparable=True,
                   premium_abs="0.01", premium_basis="same-day", amount_avg_20d="900", **D),
    ])
    assert got.selected_code == "159500"


def test_same_size_unknown_is_always_threat_but_strictly_smaller_is_not():
    import calc_oracle as co
    same = {"shares_date": "2026-12-22", "nav_date": "2026-12-23",
            "trade_date": "2026-12-23"}
    got = co.decide_etf([
        _candidate("159915", "50000"),
        _candidate("510300", "50000", other_checks="unknown"),
    ])
    assert got.size_max_proven is False
    assert got.threats == ("510300",)
    got2 = co.decide_etf([
        _candidate("510300", "50000", **same),
        _candidate("159915", "40000", other_checks="unknown", **same),
    ])
    assert got2.size_max_proven is True and got2.threats == ()
    # 异日数字更小不具同口径同日可比性，仍须作为威胁继续查。
    got3 = co.decide_etf([
        _candidate("510300", "50000", **same),
        _candidate("159915", "40000", other_checks="unknown",
                   shares_date="2026-12-21", nav_date="2026-12-22",
                   trade_date="2026-12-22"),
    ])
    assert got3.size_max_proven is False and got3.threats == ("159915",)


def test_smaller_same_date_skips_deep_fetch_and_records_plain_wording(monkeypatch):
    import screen
    target = dt.date(2026, 12, 23)
    monkeypatch.setattr(screen, "_cached_end", lambda info: target)
    monkeypatch.setattr(screen, "_current_market_target", lambda area: target)
    monkeypatch.setattr(screen._vw, "trading_window",
                        lambda area, t, code=None: [target, target - dt.timedelta(days=1),
                                                    target - dt.timedelta(days=2)])
    monkeypatch.setattr(screen, "_candidate_b_lookup",
                        lambda info, as_of=None: {"available": True, "rows": [],
                                                  "confirmed_empty": True,
                                                  "historical_complete": True,
                                                  "fallback": False})
    monkeypatch.setattr(screen, "_call_fetch_fund_info", lambda *a, **k: {"fee_complete": False})
    monkeypatch.setattr(screen, "_write_etf_cache", lambda *a, **k: None)

    class DS:
        def fetch_tracking_funds(self, code, area=None):
            return SimpleNamespace(ok=True, degraded=False, reason="", data=[
                {"stockCode": c, "name": n, "shortName": n, "exchange": "sz"}
                for c, n in (("510001", "甲ETF"), ("510002", "乙ETF"), ("510003", "丙ETF"))])

    def _probe(code, **kw):
        if code == "510001":
            return {"size_probe": {"nav_authority": "manager_official", "conflict": False},
                    "shares_source": "SZSE", "shares_date": "2026-12-22", "shares": 1e8,
                    "shares_raw_value": 10000.0, "shares_raw_text": "10000",
                    "nav": 5.0, "nav_date": "2026-12-23", "nav_raw_value": "5.0",
                    "nav_source": "manager-official", "size_yi": 5.0,
                    "size_exact_yi": "5", "size_yuan": "500000000"}
        if code == "510002":
            return {"size_probe": {"nav_authority": "manager_official", "conflict": False},
                    "shares_source": "SZSE", "shares_date": "2026-12-22", "shares": 6e7,
                    "shares_raw_value": 6000.0, "shares_raw_text": "6000",
                    "nav": 5.0, "nav_date": "2026-12-23", "nav_raw_value": "5.0",
                    "nav_source": "manager-official", "size_yi": 3.0,
                    "size_exact_yi": "3", "size_yuan": "300000000"}
        return {"size_probe": {"nav_authority": "missing", "conflict": False}}

    calls: list[str] = []

    def _fetch(code, **kw):
        calls.append(code)
        if code == "510001":
            return {"code": code, "trade_date": "2026-12-23", "close": 5.3,
                    "volume": 100000, "amount": 530000,
                    "amount_avg_20d": 12345678.0, "amount_window": "20_trading_days",
                    "nav": 5.0, "nav_date": "2026-12-23", "nav_raw_value": "5.0",
                    "nav_source": "manager-official", "shares": 1e8,
                    "shares_date": "2026-12-22", "shares_source": "SZSE",
                    "shares_raw_value": 10000.0, "shares_raw_text": "10000",
                    "size_yuan": "500000000", "size_exact_yi": "5", "size_yi": 5.0,
                    "size": 5.0, "data_fresh": True, "tier": "L4",
                    "fee": 0.5, "fee_complete": True,
                    "fee_parts": {"管理费率": 0.4, "托管费率": 0.1},
                    "premium_pct": 0.1, "premium_basis": "official_nav_same_day"}
        # 510003 未知规模、资料不全 → 必须作为可能更大的威胁深查。
        return {"code": code, "trade_date": "2026-12-23", "close": 1.0,
                "volume": 1000, "nav": None, "nav_date": None, "shares_date": None,
                "data_fresh": False, "fresh_reason": "nav_date=缺失", "tier": "L0",
                "nav_source_status": "missing"}

    monkeypatch.setattr(screen.etf_data, "fetch_size", _probe)
    monkeypatch.setattr(screen.etf_data, "fetch", _fetch)
    out = screen._etf_judge(SimpleNamespace(code="TEST", area="cn", name="测试"), DS())
    assert out["status"] == "pass"
    assert out["etf"]["code"] == "510001"
    assert out["size_max_proven"] is False
    assert "510002" in out["pruned_candidates"]
    assert "510002" not in out["qualified_candidates"] + out["unknown_candidates"]
    by_code = {x["code"]: x for x in out["etfs"]}
    assert by_code["510002"]["verification_state"] == "not_evaluated"
    assert by_code["510002"]["pruned"] is True
    assert by_code["510002"]["verification_reason"] == screen.ETF_PRUNED_TEXT
    assert by_code["510002"]["verification_label"] == screen.ETF_PRUNED_TEXT
    basis = by_code["510002"]["prune_basis"]
    assert basis["candidate_shares_date"] == basis["best_shares_date"]
    assert basis["candidate_nav_date"] == basis["best_nav_date"]
    assert Decimal(basis["candidate_size_yuan"]) < Decimal(basis["best_size_yuan"])
    assert screen.ETF_PRUNED_TEXT in out["note"]
    assert "510002" not in calls
    # 510003 规模未取到，按既有规则做至多 3 轮定向重取；首轮是 A→未知规模威胁。
    assert calls[:2] == ["510001", "510003"]
    assert "510003" in out["unknown_candidates"]
    assert "510002" not in out["unknown_candidates"]
    # 同规模/未知规模候选继续作为未证实绝对最大威胁；只有同口径同日严格更小才停止深查。
    assert out["oracle"]["threats"] == ["510003"]
