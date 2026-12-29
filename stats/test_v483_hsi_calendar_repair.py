# -*- coding: utf-8 -*-
"""v483：港股 2001–2019 生产开市日历改为官方历史日历依据（HSI 生产修复）。"""
from __future__ import annotations

import datetime as dt
import copy
import json
import pathlib

import official_calendar_history as och
import hk_official_calendar as hkc
import report_audit as ra
import valuation_window as vw

REPO = pathlib.Path(__file__).resolve().parents[1]
DATA = REPO / "market_calendar_hk.json"


def test_hk_official_calendar_data_covers_2001_2019_daily() -> None:
    prov = hkc.provenance()
    assert prov["complete_open_dates"] is True
    assert prov["coverage_start"] == "2001-01-01"
    assert prov["coverage_end"] == "2019-12-31"
    assert prov["official_verified_years"] == [2012, 2013, 2015, 2016, 2017, 2018, 2019]
    assert prov["evidence_partial_years"] == list(range(2001, 2012)) + [2014]
    obj = json.loads(DATA.read_text(encoding="utf-8"))
    assert obj["schema"] == "iia-official-hk-calendar/1"
    assert len(obj["sessions"]) == (dt.date(2019, 12, 31) - dt.date(2001, 1, 1)).days + 1
    # 与官方证据包逐日同源：抽查开市/休市与特殊全日休市
    assert hkc.is_open(dt.date(2001, 1, 2)) is True
    assert hkc.is_open(dt.date(2011, 9, 29)) is False
    assert hkc.is_open(dt.date(2014, 1, 30)) is True
    assert hkc.is_open(dt.date(2015, 9, 3)) is False
    assert hkc.is_open(dt.date(2019, 7, 31)) is True
    assert hkc.is_open(dt.date(2000, 12, 29)) is None


def test_hk_production_uses_official_history_before_exchange_calendar() -> None:
    # 2011-09-29 为官方全日台风休市；旧 HSI 代理误判开市，修复后必须为 official 休市
    assert vw.market_open_state("hk", dt.date(2011, 9, 29)) == (False, "hk_official_history")
    assert vw.market_open_state("hk", dt.date(2013, 8, 14)) == (False, "hk_official_history")
    assert vw.market_open_state("hk", dt.date(2014, 1, 30)) == (True, "hk_official_history")
    # 2001-2019 用官方历史日历；2020+ 仍用 exchange_calendars（且已核验 0 差异）
    assert vw.market_open_state("hk", dt.date(2019, 12, 31))[1] == "hk_official_history"
    assert vw.market_open_state("hk", dt.date(2020, 1, 2))[1].startswith("exchange_calendars:")
    # trading_window 在覆盖年份优先取官方前一交易日（2013-08-14 休市）
    win = vw.trading_window("hk", dt.date(2013, 8, 15))
    assert dt.date(2013, 8, 15) in win
    assert dt.date(2013, 8, 13) in win
    assert dt.date(2013, 8, 14) not in win


def test_trading_window_at_2001_coverage_start_does_not_use_sparse_2000_hsi() -> None:
    # 2001-01-02 的前一开市日在 2000 年，而 1997–2000 政策上 production_unavailable；
    # 不得回退到稀疏 HSI 缓存里 2000-02-03 之类的观测日冒充 T-1/T-2。
    assert vw.trading_window("hk", dt.date(2001, 1, 2)) == [dt.date(2001, 1, 2)]
    assert vw.trading_window("hk", dt.date(2001, 1, 3)) == [
        dt.date(2001, 1, 3), dt.date(2001, 1, 2),
    ]
    # 覆盖内正常回看，且 2013-08-14 全日休市被跳过
    assert vw.trading_window("hk", dt.date(2013, 8, 15)) == [
        dt.date(2013, 8, 15), dt.date(2013, 8, 13), dt.date(2013, 8, 12),
    ]


def test_verification_truthful_statuses_after_production_repair() -> None:
    res = och.verify_evidence()
    assert res["ok"] is True, res["errors"]
    rep = res["report"]
    hk = rep["markets"]["hk"]["years"]
    assert rep["pending_hsi_repair_years"] == {"cn": [], "hk": []}
    assert rep["official_verified_years"]["hk"] == [2012, 2013] + list(range(2015, 2028))
    assert rep["production_unavailable_years"]["hk"] == [1997, 1998, 1999, 2000]
    assert rep["totals"] == {"by_market": {"cn": 30, "hk": 15},
                             "official_verified_market_years": 45}
    for y in list(range(2001, 2012)) + [2014]:
        rec = hk[str(y)]
        assert rec["status"] == "evidence_partial"
        assert rec["production"]["comparable"] is True
        assert rec["production"]["diff_count"] == 0
        assert rec["production"]["source_counts"].get("hk_official_history", 0) >= 365
    issues, cov = ra.audit_official_calendar_history(REPO)
    assert issues == []
    assert cov["evidence_partial_years"] == {"cn": [], "hk": list(range(2001, 2012)) + [2014]}
    assert cov["pending_hsi_repair_years"] == {"cn": [], "hk": []}


def test_tampering_hk_production_calendar_is_detected(tmp_path, monkeypatch) -> None:
    obj = json.loads(DATA.read_text(encoding="utf-8"))
    # 把 2012-07-24（官方开市）篡改为休市，生产与官方证据出现差异
    hit = 0
    for s in obj["sessions"]:
        if s["date"] == "2012-07-24":
            assert s["is_open"] is True
            s["is_open"] = False
            s["session_type"] = "closed"
            hit += 1
    assert hit == 1
    bad = tmp_path / "market_calendar_hk.json"
    bad.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    monkeypatch.setenv("IIA_HK_OFFICIAL_CALENDAR", str(bad))
    res = och.verify_evidence(check_report=False)
    assert res["ok"] is True, res["errors"]  # 证据包本身仍完整；差异由生产比对暴露
    rep = res["report"]
    rec = rep["markets"]["hk"]["years"]["2012"]
    assert rec["production"]["diff_count"] >= 1
    assert rec["status"] == "production_differs"
    issues, _cov = ra.audit_official_calendar_history(REPO)
    assert any("hk:2012: production_differs" in x for x in issues)


def test_truncated_hk_calendar_uses_proxy_but_is_not_called_verified(tmp_path, monkeypatch) -> None:
    """把官方日历截断到 2018 后，2019 生产回退到观测代理：即使逐日恰好一致，也必须失败。"""
    obj = json.loads(DATA.read_text(encoding="utf-8"))
    obj["sessions"] = [s for s in obj["sessions"] if s["date"] <= "2018-12-31"]
    obj["coverage_end"] = "2018-12-31"
    bad = tmp_path / "market_calendar_hk_truncated.json"
    bad.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    monkeypatch.setenv("IIA_HK_OFFICIAL_CALENDAR", str(bad))
    res = och.verify_evidence(check_report=False)
    assert res["ok"] is True, res["errors"]
    rec = res["report"]["markets"]["hk"]["years"]["2019"]
    assert rec["status"] == "production_source_mismatch"
    assert "hk_official_history" not in rec["production"]["source_counts"]
    assert rec["production"]["diff_count"] == 0  # 代理恰好与官方一致也不能冒充已核验
    issues, _cov = ra.audit_official_calendar_history(REPO)
    assert any("hk:2019: production_source_mismatch" in x for x in issues)
    assert any("hk:2019: production must use hk_official_history" in x for x in issues)


def test_audit_rejects_metadata_only_status_lies(monkeypatch) -> None:
    """只改元数据：把缺口年/不可比年谎报为已核验，或把来源换成基准代理，审计必须拒绝。"""
    real = och.verify_evidence()
    fake = copy.deepcopy(real)
    hk = fake["report"]["markets"]["hk"]["years"]
    hk["2001"]["status"] = "official_verified"
    hk["2014"]["status"] = "official_verified"
    hk["1998"]["status"] = "official_verified"
    hk["2019"]["production"]["source_counts"] = {
        "benchmark_observation:HSI": hk["2019"]["production"]["days_compared"],
    }
    hk["2020"]["production"]["source_counts"] = {
        "benchmark_observation:HSI": hk["2020"]["production"]["days_compared"],
    }
    monkeypatch.setattr(och, "verify_evidence", lambda **kw: fake)
    issues, _cov = ra.audit_official_calendar_history(REPO)
    assert any("hk:2001: expected evidence_partial" in x for x in issues)
    assert any("hk:2014: expected evidence_partial" in x for x in issues)
    assert any("hk:1998: expected production_unavailable" in x for x in issues)
    assert any("hk:2019: production must use hk_official_history" in x for x in issues)
    assert any("hk:2020: production must use exchange_calendars/official calendar" in x
               for x in issues)


def test_audit_binds_hk_calendar_file_metadata_to_evidence(monkeypatch) -> None:
    """只改 market_calendar_hk.json 的年份元数据自报，不碰日期，也必须被审计拒绝。"""
    real = och.verify_evidence()
    fake = copy.deepcopy(real)
    monkeypatch.setattr(och, "verify_evidence", lambda **kw: fake)
    prov = dict(hkc.provenance())
    prov["official_verified_years"] = list(range(2001, 2020))
    prov["evidence_partial_years"] = []
    monkeypatch.setattr(hkc, "provenance", lambda: prov)
    issues, _cov = ra.audit_official_calendar_history(REPO)
    assert any("hk_calendar: official_verified_years metadata does not match" in x
               for x in issues)
    assert any("hk_calendar: evidence_partial_years metadata does not match" in x
               for x in issues)
