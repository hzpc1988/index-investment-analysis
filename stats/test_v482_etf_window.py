# -*- coding: utf-8 -*-
"""v482：候选 B 快照与 ETF 价格按 T/T-1/T-2 回退；对外原因写清缺什么/哪日/来源。"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest


def _weekdays(start: dt.date, end: dt.date) -> list[dt.date]:
    out, cur = [], start
    while cur <= end:
        if cur.weekday() < 5:
            out.append(cur)
        cur += dt.timedelta(days=1)
    return out


def _pin(monkeypatch, calendar: list[dt.date]) -> None:
    import etf_data
    monkeypatch.setenv("IIA_OFFICIAL_CALENDAR",
                       str(Path(__file__).with_name("_no_official_calendar.json")))
    monkeypatch.setattr(etf_data, "market_trading_dates",
                        lambda area, end=None, code=None: [
                            d for d in calendar if end is None or d <= end])
    etf_data.clear_market_calendar_cache()


# ---------------------------------------------------------------- candidate B
def _snap_obj(as_of: str, *, by_index: dict | None = None,
              queried: list[str] | None = None, offset_min: int = 0) -> dict:
    import candidate_b
    obj = {
        "schema": candidate_b.SCHEMA, "source": "test-independent",
        "fetched_at": (dt.datetime.now().astimezone() - dt.timedelta(hours=offset_min)).isoformat(timespec="seconds"),
        "coverage": {"cn": {"as_of": as_of, "sse_rows": 1, "szse_rows": 1}},
        "by_index": by_index or {"000300": []}, "queried_indices": queried or [],
        "exchange_master": [], "unmapped": [],
    }
    obj["canonical_payload_sha256"] = candidate_b._canonical_hash(obj)
    return obj


def _write_pair(candidate_b, snap_path: Path, gate_path: Path, obj: dict) -> None:
    gate = candidate_b.build_feasibility_gate(obj)
    gate_path.parent.mkdir(parents=True, exist_ok=True)
    gate_path.write_text(json.dumps(gate, ensure_ascii=False), encoding="utf-8")
    snap_path.parent.mkdir(parents=True, exist_ok=True)
    snap_path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def _row(code: str, name: str = "测试ETF", listing: str = "2020-01-01") -> dict:
    return {"stockCode": code, "name": name, "shortName": name, "exchange": "sh",
            "listing_date": listing}


def test_candidate_b_window_fallback_per_index_and_labels(monkeypatch, tmp_path):
    import candidate_b
    import valuation_window as vw
    monkeypatch.setattr(candidate_b, "CACHE_DIR", tmp_path / "candidate_b")
    monkeypatch.setattr(candidate_b, "GATE_PATH", tmp_path / "gate.json")
    monkeypatch.setattr(vw, "trading_window", lambda area, target, code=None: [
        dt.date(2026, 12, 23), dt.date(2026, 12, 22), dt.date(2026, 12, 21)])
    hd = candidate_b._history_dir()
    # T：只覆盖 000300（显式空结果）；000905 不在 T 快照中
    snap_t = _snap_obj("2026-12-23", queried=["000300"])
    _write_pair(candidate_b, candidate_b._path("cn"), candidate_b.GATE_PATH, snap_t)
    # T-1：000905 有候选行
    snap_t1 = _snap_obj("2026-12-22", by_index={"000905": [_row("510500", "中证500ETF")]},
                        queried=["000905"], offset_min=30)
    _write_pair(candidate_b, hd / "cn_2026-12-22.json",
                hd / "cn_2026-12-22.gate.json", snap_t1)
    # T-2：000852 有候选行
    snap_t2 = _snap_obj("2026-12-21", by_index={"000852": [_row("512100", "中证1000ETF")]},
                        queried=["000852"], offset_min=50)
    _write_pair(candidate_b, hd / "cn_2026-12-21.json",
                hd / "cn_2026-12-21.gate.json", snap_t2)

    t = candidate_b.candidates("cn", "000300", as_of="2026-12-23")
    assert t["available"] is True and t["rows"] == [] and t["confirmed_empty"] is True
    assert t["snapshot_as_of"] == "2026-12-23" and t["fallback"] is False and t["fallback_label"] == "T"

    t1 = candidate_b.candidates("cn", "000905", as_of="2026-12-23")
    assert [x["stockCode"] for x in t1["rows"]] == ["510500"]
    assert t1["snapshot_as_of"] == "2026-12-22" and t1["fallback"] is True
    assert t1["fallback_label"] == "T-1" and t1["historical_complete"] is True

    t2 = candidate_b.candidates("cn", "000852", as_of="2026-12-23")
    assert [x["stockCode"] for x in t2["rows"]] == ["512100"]
    assert t2["snapshot_as_of"] == "2026-12-21" and t2["fallback_label"] == "T-2"

    # T/T-1/T-2 都没有该指数覆盖：不可确认空，也不借用窗口外快照。
    none = candidate_b.candidates("cn", "000016", as_of="2026-12-23")
    assert none["available"] is True and none["rows"] == []
    assert none["confirmed_empty"] is False and none["snapshot_as_of"] == ""
    assert none["checked_snapshots"] == ["2026-12-23", "2026-12-22", "2026-12-21"]


def test_candidate_b_archives_previous_snapshot_with_gate(monkeypatch, tmp_path):
    import candidate_b
    monkeypatch.setattr(candidate_b, "CACHE_DIR", tmp_path / "candidate_b")
    monkeypatch.setattr(candidate_b, "GATE_PATH", tmp_path / "gate.json")
    old = _snap_obj("2026-12-22", queried=["000300"], offset_min=30)
    _write_pair(candidate_b, candidate_b._path("cn"), candidate_b.GATE_PATH, old)
    candidate_b._archive_current_snapshot("cn")
    hd = candidate_b._history_dir()
    assert (hd / "cn_2026-12-22.json").is_file()
    gate = json.loads((hd / "cn_2026-12-22.gate.json").read_text(encoding="utf-8"))
    assert gate["canonical_payload_sha256"] == old["canonical_payload_sha256"]
    # 新的一天：当前快照已是 2026-12-23，2026-12-22 只能从历史归档读取。
    new = _snap_obj("2026-12-23", queried=["000300"])
    _write_pair(candidate_b, candidate_b._path("cn"), candidate_b.GATE_PATH, new)
    # 被篡改的历史快照不能参与 T-1 回退。
    bad = dict(old)
    bad["queried_indices"] = ["000905"]
    (hd / "cn_2026-12-22.json").write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(candidate_b, "GATE_PATH", tmp_path / "missing-gate.json")
    assert candidate_b._snapshot_for_day("cn", "2026-12-22") is None


# ---------------------------------------------------------------- ETF 价格窗口
def _v2_cache(path: Path, data: dict) -> None:
    import etf_data
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"saved": dt.datetime.now().astimezone().isoformat(),
               "saved_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
               "ttl_hours": etf_data.TTL_HOURS,
               "canonicalization_version": "iia-etf-metrics/2",
               "canonical_payload_sha256": etf_data._canonical_hash(data),
               "raw_response_sha256": "a" * 64, "evidence_grade": "normalized_snapshot",
               "data": data}
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _prev_price_data(day: str, close: float, volume: float, source: str = "exchange-eod-sse") -> dict:
    return {"code": "510300", "trade_date": day, "close": close, "volume": volume,
            "amount": close * volume, "trade_source": source, "price_authority_ok": True,
            "price_sources": ["exchange_eod"], "price_conflict": False, "volume_conflict": False,
            "price_check_status": "single_source_exchange_eod", "volume_check_calibration": "x",
            "price_observations": {"exchange_eod": {"date": day, "close": close, "state": "ok",
                                                     "source": source},
                                   "lixinger_price": {"date": day, "close": close, "state": "ok"},
                                   "tencent_price": {"date": day, "close": close, "state": "ok"}}}


def _live_env(monkeypatch, tmp_path, bars_t: list, nav_t: list):
    import etf_data
    monkeypatch.setattr(etf_data, "CACHE", tmp_path / "etf_metrics")
    monkeypatch.setattr(etf_data, "_SHARES_MAP_CACHE", {})
    calls = {"n": 0}

    def fake_post(path, payload):
        calls["n"] += 1
        if path == "/cn/fund/fees":
            return [{"date": "2026-12-23", "m_f_r": 0.005, "c_f_r": 0.001}]
        if path == "/cn/fund/candlestick":
            return bars_t
        if path == "/cn/fund/net-value":
            return nav_t
        raise AssertionError(path)

    monkeypatch.setattr(etf_data, "_post", fake_post)
    monkeypatch.setattr(etf_data, "_official_shares_map", lambda target: {
        "510300": {"shares": 150000000.0, "shares_date": "2026-12-23", "shares_source": "SSE",
                   "raw_value": 15000.0, "raw_text": "15000.00"}})
    monkeypatch.setattr(etf_data, "_exchange_eod_daily", lambda *a, **k: {})
    monkeypatch.setattr(etf_data, "_tencent_daily", lambda *a, **k: {
        "trade_date": "2026-12-23", "close": 2.2, "volume": 120000.0,
        "volume_unit": "share", "trade_source": "tencent-day"})

    class _Resp:
        def __init__(self, obj):
            self._b = json.dumps(obj).encode()

        def read(self):
            return self._b

    monkeypatch.setattr(etf_data.urllib.request, "urlopen", lambda req, timeout=None: _Resp(
        {"Data": {"LSJZList": [{"FSRQ": "2026-12-23", "DWJZ": "2.05"}]}}))
    return calls


def test_etf_fetch_t1_t2_authoritative_price_fallback_and_no_fake_t(monkeypatch, tmp_path):
    import etf_data
    cal = _weekdays(dt.date(2026, 11, 2), dt.date(2026, 12, 23))
    _pin(monkeypatch, cal)
    _live_env(monkeypatch, tmp_path, bars_t=[], nav_t=[{"date": "2026-12-23", "netValue": 2.05}])
    _v2_cache(tmp_path / "etf_metrics" / "510300_2026-12-22.json",
              _prev_price_data("2026-12-22", 2.0, 100000.0))
    out = etf_data.fetch("510300", force=True, as_of="2026-12-23")
    assert out["data_fresh"] is True, out.get("fresh_detail")
    assert out["trade_date"] == "2026-12-22"
    assert out["price_actual_date"] == "2026-12-22"
    assert out["price_target_date"] == "2026-12-23"
    assert out["price_fallback"] is True and out["price_fallback_label"] == "T-1"
    assert out["price_fallback_source"] == "exchange-eod-sse"
    assert out["trade_source"] == "exchange-eod-sse" and out["price_authority_ok"] is True
    assert out["shares_date"] == "2026-12-23" and out["nav_date"] == "2026-12-23"
    assert out["size_yi"] == pytest.approx(15000.0 * 2.05 / 100000000.0 * 10000, rel=1e-9)
    assert out["tier"] == "L4"
    # 快照哈希校验失败不能当回退价格。
    raw = json.loads((tmp_path / "etf_metrics" / "510300_2026-12-22.json").read_text(encoding="utf-8"))
    raw["data"]["close"] = 9.9
    (tmp_path / "etf_metrics" / "510300_2026-12-22.json").write_text(json.dumps(raw), encoding="utf-8")
    out2 = etf_data.fetch("510300", force=True, as_of="2026-12-23")
    assert out2["data_fresh"] is False and out2["price_fallback"] is False
    assert "T-1/T-2" in out2["fresh_detail"] or "T-1/T-2" in out2["fresh_detail"].replace(" ", "")
    assert "腾讯" in out2["fresh_detail"] and "来源状态" in out2["fresh_detail"]

    # T-1 缺失时可以用 T-2；仍取最近可用（有 T-1 就不会用 T-2）。
    _v2_cache(tmp_path / "etf_metrics" / "510300_2026-12-21.json",
              _prev_price_data("2026-12-21", 1.9, 90000.0))
    out3 = etf_data.fetch("510300", force=True, as_of="2026-12-23")
    assert out3["trade_date"] == "2026-12-21"
    assert out3["price_fallback_label"] == "T-2" and out3["data_fresh"] is True
    # T-2 也缺：资料不全，不拿 T-3 或腾讯单源冒充。
    (tmp_path / "etf_metrics" / "510300_2026-12-21.json").unlink()
    out4 = etf_data.fetch("510300", force=True, as_of="2026-12-23")
    assert out4["data_fresh"] is False and out4["price_fallback"] is False
    assert out4["price_fallback_label"] == "未取得"
    assert out4["trade_date"] == "2026-12-23" and out4["trade_source"] == "tencent-day"
    assert "trade_date" not in out4["fresh_detail"] and "price_source=" not in out4["fresh_detail"]


# ---------------------------------------------------------------- 原因与审计
def test_etf_human_reason_and_oracle_audit_compatibility(monkeypatch, tmp_path):
    import audit_oracle_ext as AX
    import screen
    etfs = [{
        "code": "512970", "shares": 11987600.0, "shares_date": "2026-12-22",
        "shares_raw_value": 1198.76, "shares_raw_text": "1198.76", "shares_raw_unit": "万份",
        "nav": None, "nav_raw_value": None, "nav_date": None,
        "trade_date": "2026-12-23", "data_fresh": False,
        "fresh_reason": "ETF数据不完整或日期不符：nav_date=缺失",
        "fresh_detail": ("缺少目标 T=2026-12-23 及之前的官方单位净值日期；来源状态："
                         "理杏仁净值请求失败；东方财富净值无返回"),
        "tier": "L4-unverified",
    }]
    dec = screen._decide_etf(etfs)
    assert dec["reason"] == "etf_price_stale"
    assert dec["reason_text"].startswith("资料不全：")
    assert "etf_price_stale" not in dec["reason_text"] and "trade_date=" not in dec["reason_text"]
    assert "512970" in dec["reason_text"] and "2026-12-23" in dec["reason_text"]
    assert "东方财富净值无返回" in dec["reason_text"]
    row = {
        "area": "cn", "code": "931000", "name": "测试", "status": "unjudged",
        "fail_reason": dec["reason_text"], "fail_reason_code": dec["reason"],
        "etfs": etfs, "etf": etfs[0],
        "etf_decision": {
            "status": "unjudged", "reason": dec["reason"], "reason_text": dec["reason_text"],
            "qualified_candidates": [], "unknown_candidates": ["512970"],
            "unknown_count": 1, "size_max_proven": False, "selected_code": None,
            "oracle": dec["oracle"],
        },
    }
    ok = AX.evaluate_etf_full({"rows": [row], "params": {"etf_size_min_yi": 2.0}}, {})
    assert ok["ok"] is True, ok.get("bad")


def test_etf_stale_size_window_candidate_is_unknown_not_disqualified():
    """规模窗口失效的候选不得按规模否决：生产状态必须与 oracle 的 unknown 一致。"""
    import screen
    etfs = [{
        "code": "159508", "shares": 10000000.0, "shares_date": "2026-12-25",
        "shares_raw_value": 1000.0, "shares_raw_text": "1000", "shares_raw_unit": "万份",
        "nav": 1.0, "nav_raw_value": "1.0", "nav_date": "2026-12-23",
        "trade_date": "2026-12-25", "data_fresh": False,
        "fresh_reason": "ETF数据不完整或日期不符", "tier": "L4-unverified",
        "size_window_valid": False,
    }]
    dec = screen._decide_etf(etfs, list_confirmed=True)
    assert etfs[0]["verification_state"] == "unknown"
    assert dec["status"] == "unjudged" and dec["unknown_candidates"] == ["159508"]

    # 其它硬条件已核实通过、仅规模窗口失效：不能拿旧日期规模当硬否决，oracle 判合格。
    ok_etfs = [{
        "code": "513210", "shares": 36942000.0, "shares_date": "2026-12-25",
        "shares_raw_value": 3694.2, "shares_raw_text": "3694.2", "shares_raw_unit": "万份",
        "nav": 1.3311, "nav_raw_value": "1.3311", "nav_date": "2026-12-28",
        "trade_date": "2026-12-28", "data_fresh": True, "fresh_reason": "",
        "tier": "L3", "size_window_valid": False,
    }]
    dec2 = screen._decide_etf(ok_etfs, list_confirmed=True)
    assert ok_etfs[0]["verification_state"] == "qualified"
    assert dec2["status"] == "pass" and dec2["etf"]["code"] == "513210"


def test_etf_list_unconfirmed_without_unknown_passes_full_oracle():
    """已有候选全部明确不达标但名单未确认：应 unjudged，不是 oracle 审计错误。"""
    import audit_oracle_ext as AX
    import screen
    etfs = [{
        "code": "159861", "shares": 50000000.0, "shares_date": "2026-12-25",
        "shares_raw_value": 5000.0, "shares_raw_text": "5000", "shares_raw_unit": "万份",
        "nav": 1.0, "nav_raw_value": "1.0", "nav_date": "2026-12-25",
        "trade_date": "2026-12-25", "data_fresh": True, "fresh_reason": "",
        "tier": "L4", "size_window_valid": True,
    }]
    dec = screen._decide_etf(etfs, list_confirmed=False)
    assert dec["status"] == "unjudged" and dec["reason"] == "list_unconfirmed"
    assert dec["unknown_candidates"] == [] and dec["qualified_candidates"] == []
    dec["list_confirmed"] = False
    etfs[0].update({"size_yuan": "50000000.00000", "size_exact_yi": 0.5,
                    "size_i": 0.5, "size": 0.5, "size_yi": 0.5})
    row = {
        "area": "cn", "code": "930614", "name": "测试", "status": "unjudged",
        "fail_reason": dec["reason_text"], "fail_reason_code": dec["reason"],
        "etfs": etfs, "etf": None, "etf_decision": dec,
    }
    ok = AX.evaluate_etf_full({"rows": [row], "params": {"etf_size_min_yi": 2.0}}, {})
    assert ok["ok"] is True, ok.get("bad")
    # 把对外原因改回内部码 / 删掉细节：审计必须拒绝。
    bad = json.loads(json.dumps(row))
    bad["fail_reason"] = "etf_price_stale"
    out = AX.evaluate_etf_full({"rows": [bad], "params": {"etf_size_min_yi": 2.0}}, {})
    assert out["ok"] is False
    bad2 = json.loads(json.dumps(row))
    bad2["fail_reason"] = ""
    out2 = AX.evaluate_etf_full({"rows": [bad2], "params": {"etf_size_min_yi": 2.0}}, {})
    assert out2["ok"] is False


def test_row_cache_requires_price_fallback_metadata(monkeypatch):
    import screen
    from index_universe import IndexInfo
    target = dt.date(2026, 12, 23)
    monkeypatch.setattr(screen._vw, "trading_window", lambda area, t, code=None: [
        dt.date(2026, 12, 23), dt.date(2026, 12, 22), dt.date(2026, 12, 21)])
    info = IndexInfo(area="cn", code="000300", name="沪深300")
    etf = {"code": "510300", "data_fresh": True, "trade_date": "2026-12-22",
           "shares_date": "2026-12-22", "nav_date": "2026-12-22",
           "expected_trade_date": "2026-12-23", "price_authority_ok": True,
           "price_fallback": True, "price_fallback_label": "T-1",
           "price_actual_date": "2026-12-22"}
    row = screen.Row(area="cn", code="000300", name="沪深300", status="selected",
                     data_end="2026-12-22", etf=etf).as_dict()
    assert screen._row_cache_fresh(info, row, target) is False  # data_end 回退但缺每指标元数据
    row["metric_dates"] = {m: "2026-12-22" for m in ("PE", "PB", "PS")}
    row["metric_detail"] = {m: {"date": "2026-12-22", "fallback": True, "label": "T-1",
                                "reason": "T-1"} for m in ("PE", "PB", "PS")}
    assert screen._row_cache_fresh(info, row, target) is True
    row["etf"]["price_fallback_label"] = "T-2"
    assert screen._row_cache_fresh(info, row, target) is False
    row["etf"]["price_fallback_label"] = "T-1"
    row["etf"]["price_authority_ok"] = False
    assert screen._row_cache_fresh(info, row, target) is False


def test_candidate_b_snapshot_archive_whitelist_entries_verified():
    """20:26 真实成功刷新的 candidate_b raw 归档：93 条逐条 SHA/字节/事务与授权白名单一致。"""
    import historical_archive_reuse as har
    repo = Path(__file__).resolve().parent.parent
    auth = json.loads((repo / "historical_archive_reuse_authorization.json").read_text(encoding="utf-8"))
    prov = json.loads((repo / "docs" / "candidate_b_20261223_202646_archive_provenance.json").read_text(
        encoding="utf-8"))
    rel = ".iia_traces/candidate-b-refresh-20261223-202646"
    entries = [e for e in auth["entries"]
               if e.get("domain") == "candidate_b" and e.get("original_trace_rel") == rel]
    assert prov["added_entry_count"] == 93 and len(entries) == 93
    assert {e["raw_sha256"] for e in entries} == {x["raw_sha256"] for x in prov["entries"]}
    assert {e["source"] for e in entries} == {"candidate_b_csindex", "candidate_b_sse"}
    assert rel in auth["scope"]["original_trace_rels"]
    har._validate_auth_static(auth, repo)
    archive = repo / rel
    if not archive.is_dir():
        pytest.skip("本工作区无本地历史 raw 归档目录（.iia_traces 不入库）")
    txns = har._read_trace_transactions(archive)
    for e in entries:
        tx, raw = har._validate_original_entry(archive, txns, e, {})
        assert tx["source"] == e["source"]
        assert len(raw) == e["raw_bytes"]
