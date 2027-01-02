# -*- coding: utf-8 -*-
"""v470 runtime safety: explicit data-end parsing and refusal of rc=4 degraded atlas runs."""
from __future__ import annotations
import datetime as dt
import pathlib
import pytest
import atlas
import report_delivery
import report_seal
import snapshot


def test_v470_atlas_data_end_option_parsing():
    _t, _out, _w, _r, de = atlas._parse(["选指", "--data-end", "2026-12-18"])
    assert de == "2026-12-18"
    future = (dt.date.today() + dt.timedelta(days=1)).isoformat()
    with pytest.raises(SystemExit):
        atlas._parse(["选指", "--data-end", future])
    with pytest.raises(SystemExit):
        atlas._parse(["选指", "--data-end", "bad-date"])


def test_v471_atlas_publishes_complete_report_even_when_many_unjudged(tmp_path, monkeypatch):
    import candidate_b

    out = tmp_path / "atlas-out"
    trace = tmp_path / "trace"
    monkeypatch.setenv("IIA_P1A_TRACE_DIR", str(trace))
    # 本用例只测交付编排：官方日历采集与 raw 归档由各自回归覆盖。
    # 打桩后不发起真实网络请求，也不会把外部 trace 规范化复制进真实仓库 .iia_traces。
    import calendar_provenance
    import p1a_raw_receipts
    import p1a_trace

    monkeypatch.setattr(calendar_provenance, "capture_calendar_sources",
                        lambda *a, **k: {"sources": []})
    monkeypatch.setattr(calendar_provenance, "build_calendar_provenance",
                        lambda *a, **k: {"verified": True})
    monkeypatch.setattr(p1a_trace, "finalize_trace", lambda *a, **k: {})
    monkeypatch.setattr(p1a_raw_receipts, "build",
                        lambda *a, **k: {"success_receipts": 0, "failed_attempts": 0,
                                         "coverage": {"p1a_complete": False}})
    # 本用例只测 atlas 的交付编排（子任务/封存均被桩）；IIA_P1A_TRACE_DIR 在
    # 生产会触发候选 B 在线刷新，绝不能在此改真实 docs/p1b0...json/缓存。
    monkeypatch.setattr(candidate_b, "refresh_cn", lambda *a, **k: {"available": True})
    monkeypatch.setattr(snapshot, "detect_targets", lambda *a, **k: {"cn": dt.date(2026, 12, 18), "hk": dt.date(2026, 12, 18), "us": dt.date(2026, 12, 18)})
    snapshot.LAST_PROBE_UNCONFIRMED = set()
    monkeypatch.setattr(snapshot, "warm_daily", lambda *a, **k: None)
    monkeypatch.setattr(atlas, "_cache_fingerprint", lambda: "fp")
    monkeypatch.setattr(atlas.build_id, "compute", lambda *a, **k: "bid")
    monkeypatch.setattr(atlas, "_run_parallel", lambda *a, **k: (3, 0))
    monkeypatch.setattr(atlas, "_screen_run_problems", lambda *a, **k: [])
    monkeypatch.setattr(atlas, "_distribution_run_problems", lambda *a, **k: [])
    calls = {}

    class _Guard:
        backup_dir = None
        building = False

        def abort(self):
            calls["abort"] = calls.get("abort", 0) + 1

        def commit(self):
            calls["commit"] = calls.get("commit", 0) + 1

    monkeypatch.setattr(report_delivery, "begin_build", lambda root, out_: _Guard())
    monkeypatch.setattr(atlas, "_write_combined", lambda *a, **k: calls.setdefault("combined", True))
    # This is an orchestration-only test: children and the combined writer are
    # stubbed, so there are no real reports for the seal inputs or the snapshot
    # auditor.  Stub those two boundaries explicitly; the real snapshot audit
    # path is covered by test_v480_atlas_delivery_isolation.py.
    monkeypatch.setattr(report_seal, "build_key_values", lambda *a, **k: {})
    monkeypatch.setattr(report_delivery, "finalize_generation_snapshot",
                        lambda *a, **k: {"passed": True})
    rc = atlas._main_impl(["选指", "--out", str(out), "--refresh", "--workers", "1"])
    assert rc == 3
    assert calls.get("abort", 0) == 0
    assert "combined" in calls


def test_v471_atlas_auto_falls_back_previous_trading_day_then_succeeds(tmp_path, monkeypatch):
    seen = []

    def fake_impl(argv):
        seen.append(list(argv))
        if len(seen) == 1:
            atlas._LAST_ATTEMPT_TARGETS = {"cn": dt.date(2026, 12, 21),
                                           "hk": dt.date(2026, 12, 21),
                                           "us": dt.date(2026, 12, 18)}
            return 4
        return 0

    monkeypatch.setattr(atlas, "_main_impl", fake_impl)
    assert atlas.main(["选指", "--workers", "2", "--out", str(tmp_path / "no-old-report")]) == 0
    assert len(seen) == 2
    assert "--data-end" in seen[1] and "2026-12-18" in seen[1]
    assert "--workers" in seen[1] and "2" in seen[1]


def test_v471_atlas_reuses_recent_valid_report_when_new_day_incomplete(tmp_path, monkeypatch):
    seen = []

    def fake_impl(argv):
        seen.append(list(argv))
        atlas._LAST_ATTEMPT_TARGETS = {"cn": dt.date(2026, 12, 21)}
        return 4

    monkeypatch.setattr(atlas, "_main_impl", fake_impl)
    monkeypatch.setattr(atlas, "_existing_valid_report", lambda out: ("2026-12-18", 2, 38))
    rc = atlas.main(["选指", "--out", str(tmp_path / "out")])
    assert rc == 3 and len(seen) == 1


def test_v471_candidate_b_stale_snapshot_allowed_only_for_its_own_as_of(monkeypatch, tmp_path):
    import candidate_b
    import datetime as _dt
    now = _dt.datetime.now().astimezone()
    obj = {
        "schema": candidate_b.SCHEMA, "source": "test", "fetched_at": (now - _dt.timedelta(hours=25)).isoformat(timespec="seconds"),
        "by_index": {"000300": []}, "coverage": {"cn": {"as_of": "2026-12-18"}},
        "queried_indices": ["000300"], "exchange_master": [], "unmapped": [],
    }
    obj["canonical_payload_sha256"] = candidate_b._canonical_hash({k: v for k, v in obj.items() if k != "canonical_payload_sha256"})
    monkeypatch.setattr(candidate_b, "CACHE_DIR", tmp_path)
    (tmp_path / "cn.json").write_text(__import__("json").dumps(obj, ensure_ascii=False), encoding="utf-8")
    gate = candidate_b.build_feasibility_gate(obj)
    monkeypatch.setattr(candidate_b, "GATE_PATH", tmp_path / "gate.json")
    (tmp_path / "gate.json").write_text(__import__("json").dumps(gate, ensure_ascii=False), encoding="utf-8")
    assert candidate_b.load("cn") is None  # current-day TTL remains fail-closed
    assert candidate_b.load("cn", as_of="2026-12-18") is not None  # own as_of historical fallback allowed
    assert candidate_b.load("cn", as_of="2026-12-21") is None


def test_v471_combined_heading_has_no_report_date_but_filename_keeps_it(tmp_path):
    scr = tmp_path / "reports_screen" / "20261221"
    dist = tmp_path / "reports_distribution" / "20261221"
    out = tmp_path / "reports_atlas" / "20261221"
    scr.mkdir(parents=True)
    dist.mkdir(parents=True)
    (scr / "选指报告_2026-12-21.html").write_text("<html>screen</html>", encoding="utf-8")
    (dist / "估值分布_2026-12-21.html").write_text("<html>dist</html>", encoding="utf-8")
    (scr / "results.json").write_text('{"counts":{"total":1,"selected":0,"data_cutoff":"2026-12-21"}}', encoding="utf-8")
    atlas._write_combined(out, "选指", scr, dist, build_id="bid")
    f = out / "估值分布与选指报告_2026-12-21.html"
    assert f.is_file()  # file name unchanged
    html = f.read_text(encoding="utf-8")
    assert "<h1>估值分布与选指报告</h1>" in html
    assert "<h1>估值分布与选指报告 2026" not in html


def test_v471_financial_condition_missing_parent_equity_is_explicit_unjudged():
    import calc_oracle as co
    got = co.evaluate_c5(co.C5State(missing_parent_equity=True, g_anomaly=True,
                                     confirmed_decline=True))
    assert got == co.C5Expectation(co.STATUS_UNJUDGED, co.C5_REASON_MISSING_PARENT_EQUITY)
    assert got.reason == "缺财报权益字段"


def test_v471_total_equity_fallback_only_for_us_not_cn_hk():
    import contracts
    rows = [{"standardDate": "2025-12-31", "reportDate": "2026-04-01",
             "q": {"ps": {"npatoshopc": {"ttm": 1.0}, "toi": {"ttm": 2.0}},
                   "bs": {"toe": {"t": 10.0}}}}]
    cn, _ = contracts.normalize_fin(rows, code="000300", area="cn")
    hk, _ = contracts.normalize_fin(rows, code="HSI", area="hk")
    us, _ = contracts.normalize_fin(rows, code=".INX", area="us")
    assert cn[0].equity is None and hk[0].equity is None
    assert us[0].equity == 10.0


def test_v471_legacy_zone_action_removed():
    from stats import backtest as bt
    assert not hasattr(bt, "zone_action")
    assert bt.strategy_action(20.0) == "买入"
    assert bt.strategy_action(50.0) == "持有"
    assert bt.strategy_action(80.1) == "卖出"


def test_v471_atlas_explicit_data_end_never_silently_falls_back(monkeypatch):
    seen = []

    def fake_impl(argv):
        seen.append(list(argv))
        atlas._LAST_ATTEMPT_TARGETS = {"cn": dt.date(2026, 12, 21)}
        return 4

    monkeypatch.setattr(atlas, "_main_impl", fake_impl)
    assert atlas.main(["选指", "--data-end", "2026-12-18"]) == 4
    assert len(seen) == 1
