# -*- coding: utf-8 -*-
"""选指正确性收敛：全市场排名、名单完整边界、同口径提前停止深查、日期与生命周期。"""
from __future__ import annotations

import csv
import datetime as dt
import gzip
import json
import pickle
import re
from decimal import Decimal
from types import SimpleNamespace

import pytest


def _selected_row(code: str, name: str, a_speed: float, *,
                  area: str = "cn", note: str = "",
                  size_max_proven: bool = True) -> object:
    import screen
    return screen.Row(
        area=area, code=code, name=name, status="selected",
        data_end="2026-12-24", target_date="2026-12-24",
        valuation_window=["2026-12-24", "2026-12-23", "2026-12-22"],
        current_pcts={"PE": 0.12, "PB": 0.13, "PS": 0.14},
        current_values={"PE": 10.0, "PB": 1.0, "PS": 2.0},
        low_metrics=["PE", "PB"], c4_metrics=["PE", "PB"],
        c5_metrics=["PE", "PB", "PS"], c4={}, c5={}, c6={},
        a_speed=a_speed, etf={"code": "510001", "name": "甲ETF",
                              "size": 5.0, "size_yi": 5.0,
                              "shares_date": "2026-12-24",
                              "nav_date": "2026-12-24",
                              "trade_date": "2026-12-24"},
        size_max_proven=size_max_proven,
        size_max_label="" if size_max_proven else screen.SIZE_MAX_UNPROVEN_LABEL,
        note=note,
    )


def _write_selected(monkeypatch, tmp_path, rows):
    import screen
    target = dt.date(2026, 12, 24)
    monkeypatch.setattr(screen, "RUN_END", target)
    monkeypatch.setattr(screen, "_a_speed", lambda r: float(r.a_speed))
    monkeypatch.setattr(screen, "_load_holdings", lambda: {})
    monkeypatch.setattr(screen.etf_data, "resolve_target_date",
                        lambda area, requested=None: requested or target)
    monkeypatch.setattr(screen._vw, "trading_window",
                        lambda area, t, code=None: [target, target - dt.timedelta(days=1),
                                                    target - dt.timedelta(days=2)])
    out = tmp_path / "reports_screen" / "20261225"
    screen.write_outputs(rows, out)
    return out


def test_a_rank_is_global_descending_with_continuous_numbers(monkeypatch, tmp_path):
    """入选表、排名表与 selected.csv 全部按全市场 A 降序；名次不再按区域重置。"""
    rows = [
        _selected_row("X1", "甲慢", 0.01, area="cn"),
        _selected_row("X2", "乙快", 0.09, area="us"),
        _selected_row("X3", "丙中", 0.05, area="hk"),
    ]
    out = _write_selected(monkeypatch, tmp_path, rows)
    html = next(out.glob("选指报告_*.html")).read_text(encoding="utf-8")
    md = (out / "report.md").read_text(encoding="utf-8")
    with (out / "selected.csv").open(encoding="utf-8-sig", newline="") as f:
        recs = list(csv.DictReader(f))
    assert [r["名次"] for r in recs] == ["1", "2", "3"]
    assert [r["指数/ETF/规模"].splitlines()[0] for r in recs] == [
        "乙快 X2", "丙中 X3", "甲慢 X1"]
    assert [r["名次"] for r in recs] == ["1", "2", "3"]
    # 排名表连续编号，不是每个区域各从 1 开始。
    assert re.findall(r"<td class='rk'>(\d+)</td>", html) == ["1", "2", "3"]
    main = html[html.index("<table class='selected'>"):]
    assert main.index("全市场 A 第 1 名") < main.index("乙快") < main.index("全市场 A 第 2 名") < main.index("丙中")
    assert md.index("| 1 | 乙快") < md.index("| 2 | 丙中") < md.index("| 3 | 甲慢")
    # 排序说明属于报告旁注，已从用户可见HTML/MD删除；排序事实由表格本身验证。
    assert "全市场入选清单按 A 值统一降序、连续编号" not in html
    assert "不再按区域先排或分区重置名次" not in html


def test_legacy_screen_copy_and_three_face_size_warning_are_consistent(monkeypatch, tmp_path):
    """旧话术清除；HTML/CSV/MD 对“未证实规模最大”告警一致。"""
    import screen
    label = screen.SIZE_MAX_UNPROVEN_LABEL
    note = f"{label}：另有 2 只候选资料不全，可能规模更大或同规模更优。"
    rows = [_selected_row("X9", "告警指数", 0.05, note=note,
                          size_max_proven=False)]
    out = _write_selected(monkeypatch, tmp_path, rows)
    html = next(out.glob("选指报告_*.html")).read_text(encoding="utf-8")
    md = (out / "report.md").read_text(encoding="utf-8")
    csv_text = (out / "selected.csv").read_text(encoding="utf-8-sig")
    assert "规模最大核验" in csv_text and label in csv_text and "另有 2 只候选资料不全" in csv_text
    assert label in md and "另有 2 只候选资料不全" in md and "规模最大核验" in md
    assert label in html and "另有 2 只候选资料不全" in html
    for text in (html, md):
        for old in ("只判定规模最大ETF", "只判定规模最大的ETF", "没有 ETF 一律否决",
                    "没有ETF一律否决", "未作资格判定", "剪枝"):
            assert old not in text, old


def test_unconfirmed_marker_is_short_and_normal_date_has_none(monkeypatch, tmp_path):
    import screen
    import valuation_window as vw
    assert vw.area_date_fact("A股", 1, "2026-12-24", ["2026-12-24"],
                             unconfirmed=True) == "A股（1）最新交易日 2026-12-24，交易日未核实"
    normal = vw.area_date_fact("A股", 1, "2026-12-24", ["2026-12-24"])
    assert normal == "A股（1）最新交易日 2026-12-24"
    assert "交易日未核实" not in normal

    monkeypatch.setenv("IIA_TARGETS_UNCONFIRMED", "cn")
    out = _write_selected(monkeypatch, tmp_path, [
        _selected_row("X7", "短标记", 0.05, area="cn")])
    md = (out / "report.md").read_text(encoding="utf-8")
    html = next(out.glob("选指报告_*.html")).read_text(encoding="utf-8")
    for text in (md, html):
        assert "A股（1）指定历史交易日 2026-12-24，交易日未核实" in text
        assert "目标日未确认最新" not in text and "不能视为已确认最新" not in text


def test_unknown_strict_smaller_only_stops_when_same_caliber_dates(monkeypatch):
    import calc_oracle as co
    import screen
    D = dict(shares_date="2026-12-22", nav_date="2026-12-23", trade_date="2026-12-23")
    good = co.decide_etf([
        co.EtfCandidate(code="510300", raw_wan="50000", nav="1", **D),
        co.EtfCandidate(code="159915", raw_wan="40000", nav="1",
                        other_checks="unknown", **D),
    ])
    assert good.size_max_proven is True and good.threats == ()
    diff = co.decide_etf([
        co.EtfCandidate(code="510300", raw_wan="50000", nav="1", **D),
        co.EtfCandidate(code="159915", raw_wan="40000", nav="1",
                        other_checks="unknown",
                        shares_date="2026-12-21", nav_date="2026-12-22",
                        trade_date="2026-12-22"),
    ])
    assert diff.size_max_proven is False and diff.threats == ("159915",)
    # 生产提前停止条件与 oracle 同口径：异日、同规模、未知规模都不允许跳过。
    best = {"shares_date": "2026-12-22", "nav_date": "2026-12-23", "size_yuan": "500000000"}
    smaller_same = {"shares_date": "2026-12-22", "nav_date": "2026-12-23", "size_yuan": "400000000"}
    smaller_other_day = {"shares_date": "2026-12-21", "nav_date": "2026-12-22", "size_yuan": "400000000"}
    same_size = {"shares_date": "2026-12-22", "nav_date": "2026-12-23", "size_yuan": "500000000"}
    no_size = {"shares_date": "2026-12-22", "nav_date": "2026-12-23", "size_yuan": None}
    assert screen._etf_size_can_stop_lookup(smaller_same, best) is True
    assert screen._etf_size_can_stop_lookup(smaller_other_day, best) is False
    assert screen._etf_size_can_stop_lookup(same_size, best) is False
    assert screen._etf_size_can_stop_lookup(no_size, best) is False
    assert co.decide_etf([
        co.EtfCandidate(code="510300", raw_wan="50000", nav="1", **D),
        co.EtfCandidate(code="159915", raw_wan="50000", nav="1",
                        other_checks="unknown", **D),
    ]).size_max_proven is False


def test_incomplete_list_downgrades_known_all_failed_to_unjudged_and_no_etf_requires_two_complete(
        monkeypatch, tmp_path):
    import calc_oracle as co
    import screen
    small = [{
        "code": "510001", "name": "小ETF", "size": 0.3, "tier": "L3",
        "data_fresh": True, "fresh_reason": "",
        "trade_date": "2026-12-23", "nav_date": "2026-12-23",
        "shares_date": "2026-12-23", "shares_raw_value": 3000.0,
        "shares_raw_text": "3000", "nav": 1.0, "nav_raw_value": "1.0",
        "size_yuan": "30000000", "size_exact_yi": "0.3", "size_yi": 0.3,
    }]
    # 仅已知候选全部明确不达标，但名单未确认：不得 reject，统一资料不全。
    dec = screen._decide_etf(small, list_confirmed=False)
    assert dec["status"] == "unjudged" and dec["reason"] == "list_unconfirmed"
    assert dec["oracle"]["decision"] == "unjudged"
    dec2 = screen._decide_etf(small, list_confirmed=True)
    assert dec2["status"] == "reject" and dec2["reason"] == "size_below_2yi"
    # 有合格候选但名单未确认：仍可入选，但只能算未证实规模最大。
    good = [{"code": "510002", "name": "大ETF", "size": 5.0, "tier": "L4",
             "data_fresh": True, "fresh_reason": "",
             "trade_date": "2026-12-23", "nav_date": "2026-12-23",
             "shares_date": "2026-12-23", "shares_raw_value": 50000.0,
             "shares_raw_text": "50000", "nav": 1.0, "nav_raw_value": "1.0",
             "size_yuan": "500000000", "size_exact_yi": "5", "size_yi": 5.0}]
    p = screen._decide_etf(good, list_confirmed=False)
    assert p["status"] == "pass" and p["size_max_proven"] is False
    assert "未证实" in p["note"] and "名单未完全确认" in p["note"]
    assert len(p["note"]) < 120  # 简短威胁提示，不展开候选流水账。
    # 双源均空但不是完整 B 快照（回退/未确认）时，不可写“无 ETF”。
    import candidate_b
    monkeypatch.setattr(candidate_b, "candidates", lambda *a, **k: {
        "available": True, "rows": [], "confirmed_empty": True,
        "historical_complete": True, "fallback": True})
    class DS:
        def fetch_tracking_funds(self, code, area=None):
            return SimpleNamespace(ok=True, degraded=False, reason="", data=[])
    info = SimpleNamespace(area="cn", code="000300", name="沪深300")
    assert screen._tracking_has_etf(info, DS()) == "candidate_unverified"
    monkeypatch.setattr(candidate_b, "candidates", lambda *a, **k: {
        "available": True, "rows": [], "confirmed_empty": True,
        "historical_complete": True, "fallback": False})
    assert screen._tracking_has_etf(info, DS()) is False
    # 港股相关指数：A 空且仅境外账户ETF/接口未覆盖，沿用“港股范围外”归类，
    # 不等于无ETF、也不因 B 未覆盖被误升为资料不全（anchor59 分层）。
    hk_info = SimpleNamespace(area="hk", code="HSTECH", name="恒生科技")
    monkeypatch.setattr(candidate_b, "candidates", lambda *a, **k: {
        "available": True, "rows": [], "confirmed_empty": False,
        "historical_complete": True, "fallback": False})
    assert screen._tracking_has_etf(hk_info, DS()) is False
    monkeypatch.setattr(candidate_b, "candidates", lambda *a, **k: {
        "available": False, "rows": [], "confirmed_empty": False})
    assert screen._tracking_has_etf(hk_info, DS()) is False


def test_key_values_audit_uses_same_size_full_order_and_requires_same_date_prune_evidence():
    import report_audit as ra
    import screen
    D = {"shares_date": "2026-12-22", "nav_date": "2026-12-23", "trade_date": "2026-12-23"}

    def cand(code, fee, **kw):
        x = {"code": code, "size_yuan": "500000000", "shares_raw_value": 50000.0,
             "nav": 1.0, "data_fresh": True, "tier": "L4",
             "verification_state": "qualified", "verification_reason": "",
             "fee": fee, "fee_complete": True, "fee_missing_components": [],
             "premium_pct": 0.0, "premium_basis": "official_nav_same_day",
             "amount_avg_20d": 1000.0, **D}
        x.update(kw)
        return x

    alt = cand("159500", 0.20)  # 同规模同日：低费率胜，不能按代码把 159500 排后面。
    best = cand("510500", 0.60)
    pruned = cand("510400", 0.10, size_yuan="400000000", shares_raw_value=40000.0,
                  verification_state="not_evaluated", verification_reason=screen.ETF_PRUNED_TEXT,
                  verification_label=screen.ETF_PRUNED_TEXT, pruned=True, not_evaluated=True,
                  prune_basis={
                      "reason": "same_caliber_dates_size_strictly_smaller_than_qualified_best",
                      "best_code": "159500", "best_size_yuan": "500000000",
                      "candidate_size_yuan": "400000000",
                      "candidate_shares_date": D["shares_date"],
                      "best_shares_date": D["shares_date"],
                      "candidate_nav_date": D["nav_date"],
                      "best_nav_date": D["nav_date"],
                  })
    counts = {"total": 1, "selected": 1, "rejected": 0, "unjudged": 0,
              "judged": 1, "size_unknown": 0}
    row = {"row_key": "cn:X", "index_code": "X", "etf_code": "159500",
           "size_max_proven": True, "list_confirmed": True,
           "shares_raw_value": 50000.0, "nav": 1.0, "size_yuan": "500000000",
           "a_speed": 0.05, "current_pcts": {"PE": 0.1, "PB": 0.1, "PS": 0.1},
           "c5": {}, "etfs": [best, alt, pruned]}
    kv = {"counts": counts, "rows": [{"row_key": "cn:X", "status": "selected"}],
          "selected": [row]}
    ok, bad = ra._key_values_check(kv, counts, "", "", None)
    assert ok is True, bad
    row["etf_code"] = "510500"  # 代码较小但费率高，不是全序最优。
    ok2, bad2 = ra._key_values_check(kv, counts, "", "", None)
    assert ok2 is False and any("same-size order" in x for x in bad2)
    row["etf_code"] = "159500"
    # 提前停止深查必须有同口径同日证据；把被跳过的候选改到异日必须失败。
    pruned["shares_date"] = "2026-12-21"
    pruned["nav_date"] = "2026-12-22"
    ok3, bad3 = ra._key_values_check(kv, counts, "", "", None)
    assert ok3 is False and any("同口径同日" in x for x in bad3)


def test_lifecycle_tri_state_current_ledger_does_not_pretend_complete_coverage(monkeypatch):
    import etf_lifecycle as lc
    # 当前静态台账仅两条已核实硬事实且 coverage.complete=false：其他代码只能状态未核实。
    got = lc.lookup("510300", "2026-12-23")
    assert got["hard_disqualified"] is False
    assert got["state"] == "unverified" and got["status_text"] == "状态未核实"
    assert "未发现终止/清算公告记录" not in got["status_text"]
    monkeypatch.setattr(lc, "ledger", lambda: {
        "schema": lc.LIFECYCLE_SCHEMA, "records": {},
        "coverage": {"complete": True, "through": "2026-12-24"}})
    clean = lc.lookup("510300", "2026-12-23")
    assert clean["state"] == "no_adverse_record" and clean["hard_disqualified"] is False
    assert clean["status_text"] == "未发现终止/清算公告记录（不等于已确认正常存续）"
    assert "存续" in clean["status_text"] and "已确认正常存续" not in clean["status_text"].replace("不等于已确认正常存续", "")
    # 覆盖完整但目标日超出覆盖窗口：状态未核实，不改判。
    assert lc.lookup("510300", "2026-12-25")["state"] == "unverified"


def test_lifecycle_historical_t_only_shows_then_visible_facts():
    import etf_lifecycle as lc
    # 159895：公告 12-15 前为当时未发现；公告后生效前只写尚未生效；生效日起才硬性否决。
    before = lc.lookup("159895", "2026-12-14")
    assert before["hard_disqualified"] is False
    assert before["state"] == "unverified"
    assert "当时未发现终止记录" in before["status_text"]
    assert "已终止" not in before["status_text"] and "已清算" not in before["status_text"]
    pending = lc.lookup("159895", "2026-12-18")
    assert pending["hard_disqualified"] is False and pending["state"] == "announced_pending"
    assert "尚未生效" in pending["status_text"]
    assert "已终止上市并进入清算" not in pending["status_text"]
    after = lc.lookup("159895", "2026-12-22")
    assert after["hard_disqualified"] is True and after["state"] == "terminated_liquidated"
    assert after["reject_reason_text"].startswith("无合格ETF")
    # 512970：12-04 公告、12-07 生效；之前不能拿今天的清算事实倒灌历史 T。
    assert lc.lookup("512970", "2026-12-03")["hard_disqualified"] is False
    assert "当时未发现终止记录" in lc.lookup("512970", "2026-12-03")["status_text"]
    mid = lc.lookup("512970", "2026-12-05")
    assert mid["hard_disqualified"] is False and mid["state"] == "announced_pending"
    assert "尚未生效" in mid["status_text"] and "已进入清算" not in mid["status_text"]
    assert lc.lookup("512970", "2026-12-07")["hard_disqualified"] is True
    assert lc.verify_evidence() == []


def test_daily_cache_refuses_stale_tail_under_newer_target(tmp_path, monkeypatch):
    import config
    import data_source
    from stats import daily_cache
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "cache")
    raw = tmp_path / "cache" / "fundamental" / "us" / "_dot_INX.json"
    raw.parent.mkdir(parents=True)
    raw.write_text('{"saved":"2026-12-25T07:00:00","data":[]}', encoding="utf-8")
    raw.with_name(raw.name + ".meta.json").write_text(json.dumps(
        {"last_data_date": "2026-12-23", "rows": 1, "rows_hash": "h"}), encoding="utf-8")
    daily = [SimpleNamespace(date=dt.date(2026, 12, 23))]
    # save 拒绝把只到 T-1 的数据按 T 的请求签名落成可复用缓存。
    daily_cache.save("us", ".INX", dt.date(2026, 1, 1), dt.date(2026, 12, 24), raw, daily)
    assert not (tmp_path / "cache" / "derived" / "daily" / "us_.INX.pkl").exists()
    # 即使历史遗留了这种“签名是 T、数据只到 T-1”的派生缓存，load 也必须拒绝。
    p = tmp_path / "cache" / "derived" / "daily" / "us_.INX.pkl"
    p.parent.mkdir(parents=True, exist_ok=True)
    st = raw.stat()
    stale_obj = {"sig": (st.st_mtime_ns, st.st_size, "2026-01-01", "2026-12-24",
                         "2026-12-23", "h"), "daily": daily}
    with gzip.open(p, "wb") as f:
        pickle.dump(stale_obj, f)
    assert daily_cache.load("us", ".INX", dt.date(2026, 1, 1),
                            dt.date(2026, 12, 24), raw) is None


def test_parent_combined_header_and_audit_use_same_market_dates(tmp_path):
    import atlas
    day, iso = "20261225", "2026-12-25"
    scr = tmp_path / "reports_screen" / day
    dist = tmp_path / "reports_distribution" / day
    out = tmp_path / "reports_atlas" / day
    scr.mkdir(parents=True)
    dist.mkdir(parents=True)
    scr_child = ("<html><body><h1>选指报告</h1>"
                 "<p class='sub'>A股（1）最新交易日 2026-12-25 · 美股（1）最新交易日 2026-12-25。</p>"
                 "<div>child screen body</div></body></html>")
    dist_child = ("<html><body><div class='hero'><div class='hero-main'><h1>估值分布</h1>"
                  "<p>A股（1）最新交易日 2026-12-25 · 美股（1）最新交易日 2026-12-25；"
                  "全市场估值分布最新统计日：2026-12-24。</p></div></div>"
                  "<div>child distribution body</div></body></html>")
    (scr / f"选指报告_{iso}.html").write_text(scr_child, encoding="utf-8")
    (dist / f"估值分布_{iso}.html").write_text(dist_child, encoding="utf-8")
    counts = {"total": 1, "selected": 0, "rejected": 0, "unjudged": 1,
              "judged": 0, "data_cutoff": "2026-12-24",
              "conservative_data_end_by_area": {"cn": "2026-12-24", "us": "2026-12-24"},
              "latest_trading_day_by_area": {"cn": "2026-12-25", "us": "2026-12-25"},
              "counts_by_area": {"cn": 1, "us": 1}}
    (scr / "results.json").write_text(json.dumps(
        {"counts": counts, "target_unconfirmed": []}), encoding="utf-8")
    dm = {"date": "2026-12-24", "conservative_data_end_by_area": counts["conservative_data_end_by_area"],
          "latest_trading_day_by_area": {"cn": "2026-12-25", "us": "2026-12-25"},
          "latest_stats_day": "2026-12-24",
          "target_unconfirmed": [],
          "window_by_area": {"cn": ["2026-12-24", "2026-12-23", "2026-12-22"],
                             "us": ["2026-12-24", "2026-12-23", "2026-12-22"]}}
    (dist / "number_manifest.json").write_text(json.dumps(dm), encoding="utf-8")
    atlas._write_combined(out, "选指", scr, dist, build_id="b")
    html = next(out.glob("估值分布与选指报告_*.html")).read_text(encoding="utf-8")
    assert "A股（1）最新交易日 2026-12-25" in html
    assert "美股（1）最新交易日 2026-12-25" in html
    assert "全市场估值分布最新统计日：2026-12-24" in html
    # 父页只出现一次日期句；内嵌子报告去掉各自顶部重复日期行。
    assert html.count("全市场估值分布最新统计日：2026-12-24") == 1
    emb_scr = json.loads(re.search(
        r'<script[^>]*id="doc-scr"[^>]*>(.*?)</script>', html, re.S).group(1).replace("<\\/", "</"))
    emb_dist = json.loads(re.search(
        r'<script[^>]*id="doc-dist"[^>]*>(.*?)</script>', html, re.S).group(1).replace("<\\/", "</"))
    assert "最新交易日" not in emb_scr and "最新统计日" not in emb_scr
    assert "最新交易日" not in emb_dist and "最新统计日" not in emb_dist
    assert "child screen body" in emb_scr and "child distribution body" in emb_dist
    # 独立子报告文件仍保留自己的日期句。
    assert "最新交易日 2026-12-25" in (scr / f"选指报告_{iso}.html").read_text(encoding="utf-8")
    assert "最新统计日：2026-12-24" in (dist / f"估值分布_{iso}.html").read_text(encoding="utf-8")
    # 最新交易日与 screen/results 不一致时拒绝合并，不能用父页头掩盖差异。
    dm["latest_trading_day_by_area"] = {**counts["latest_trading_day_by_area"], "us": "2026-12-24"}
    (dist / "number_manifest.json").write_text(json.dumps(dm), encoding="utf-8")
    with pytest.raises(ValueError, match="最新交易日不一致"):
        atlas._write_combined(out, "选指", scr, dist, build_id="b")


def test_report_audit_detects_subreport_date_mismatch_in_frozen_blobs(monkeypatch, tmp_path):
    """分布清单/子报告/父页头任一最新交易日与 results 不同都产生审计问题。"""
    import report_audit as ra
    results = {"counts": {"latest_trading_day_by_area": {"cn": "2026-12-25", "us": "2026-12-24"}},
               "target_unconfirmed": []}
    dm = {"latest_trading_day_by_area": {"cn": "2026-12-25", "us": "2026-12-25"},
          "latest_stats_day": "2026-12-24", "target_unconfirmed": []}
    good = ("A股（1）最新交易日 2026-12-25 · 美股（1）最新交易日 2026-12-24；"
            "全市场估值分布最新统计日：2026-12-24")
    parent = ("A股（1）最新交易日 2026-12-25 · 美股（1）最新交易日 2026-12-25；"
              "全市场估值分布最新统计日：2026-12-24")
    artifacts = [
        {"role": "screen/report.md", "path": "reports_screen/20261225/report.md"},
        {"role": "distribution/report.md", "path": "reports_distribution/20261225/report.md"},
    ]
    issues = ra._date_consistency_issues(
        results, dm, {"screen": "<html>screen</html>", "distribution": "<html>dist</html>"}, good,
        {"reports_screen/20261225/report.md": good.encode("utf-8"),
         "reports_distribution/20261225/report.md": good.encode("utf-8")},
        {"artifacts": artifacts})
    assert any("分布清单最新交易日" in x for x in issues)
    # 分布清单修齐后，父级页头仍写错最新交易日也必须被抓到；子报告/MD正确不报。
    dm["latest_trading_day_by_area"] = {"cn": "2026-12-25", "us": "2026-12-24"}
    issues2 = ra._date_consistency_issues(
        results, dm, {"screen": "<html>screen</html>", "distribution": "<html>dist</html>"}, parent,
        {"reports_screen/20261225/report.md": good.encode("utf-8"),
         "reports_distribution/20261225/report.md": good.encode("utf-8")},
        {"artifacts": artifacts})
    assert any("parent_html 美股" in x for x in issues2)
    assert not any("distribution_html" in x or "screen" in x or "dist_md" in x for x in issues2)
    good_parent = ("A股（1）最新交易日 2026-12-25 · 美股（1）最新交易日 2026-12-24；"
                   "全市场估值分布最新统计日：2026-12-24")
    issues_dup = ra._date_consistency_issues(
        results, dm, {"screen": good, "distribution": good}, good_parent,
        {"reports_screen/20261225/report.md": good.encode("utf-8"),
         "reports_distribution/20261225/report.md": good.encode("utf-8")},
        {"artifacts": artifacts})
    assert sum("内嵌子报告仍重复" in x for x in issues_dup) >= 2


def _weekdays(start: dt.date, end: dt.date) -> list[dt.date]:
    out, cur = [], start
    while cur <= end:
        if cur.weekday() < 5:
            out.append(cur)
        cur += dt.timedelta(days=1)
    return out


def test_c3_precheck_only_runs_after_candidates_daily_and_three_valid_metrics(monkeypatch):
    import screen
    from index_universe import IndexInfo
    target = dt.date(2026, 12, 24)
    cal = _weekdays(dt.date(2026, 6, 1), target)
    last3 = cal[-3:]
    daily = [SimpleNamespace(date=d, pe=10.0 + i * 0.01, pb=1.0 + i * 0.001,
                             ps=2.0 + i * 0.002) for i, d in enumerate(cal[-180:], 1)]
    info = IndexInfo(area="cn", code="000300", name="沪深300")
    monkeypatch.setattr(screen, "RUN_END", target)
    monkeypatch.setattr(screen._vw, "trading_window",
                        lambda area, t, code=None: list(last3))
    monkeypatch.setattr(screen, "_tracking_has_etf", lambda info, ds: True)
    monkeypatch.setattr(screen, "_candidate_b_lookup", lambda *a, **k: {
        "available": True, "rows": [{}], "historical_complete": True})
    # 三项分位都高，当前低区指标 0 个：满足“候选已有、日频齐、三指标有效”，可预检否决。
    monkeypatch.setattr(screen, "_pcts", lambda ds, key: (
        {m: [0.9] * len(ds) for m in ("PE", "PB", "PS")},
        {m: [True] * len(ds) for m in ("PE", "PB", "PS")},
        {"PE": 0.9, "PB": 0.9, "PS": 0.9}))
    monkeypatch.setattr(screen, "_gate_info", lambda seq: {"ready": True})
    called = {"etf": 0, "deep": 0}

    def _should_not_judge(*a, **k):
        called["etf"] += 1
        raise AssertionError("条件3低区预检不通过时，不进入条件2及扣费净期望")

    monkeypatch.setattr(screen, "_etf_judge", _should_not_judge)
    monkeypatch.setattr(screen, "_etf_deep_fetch", lambda *a, **k: called.__setitem__("deep", 1))
    class DS:
        def __init__(self):
            self.fundamental = 0
        def fetch_fundamental(self, *a, **k):
            self.fundamental += 1
            return SimpleNamespace(ok=True, daily=daily, degraded=False, reason="", data=[])
    ds = DS()
    row = screen.screen_one(info, ds)
    assert row.status == "rejected" and row.fail_reason == "c3_not_low"
    assert row.low_metrics == []
    assert called == {"etf": 0, "deep": 0} and ds.fundamental == 1
    # 只是条件3的提前明确失败判断，不是第六条硬条件；预检未过时根本没有扣费净期望。
    assert not row.c4 and not row.c5 and not row.c6

    # A 空/B 未确认与跟踪失败：先资料不全，不做 c3_not_low 预检。
    for state in ("candidate_unverified", None):
        monkeypatch.setattr(screen, "_tracking_has_etf", lambda info, ds, s=state: s)
        class NoDaily:
            def fetch_fundamental(self, *a, **k):
                raise AssertionError("跟踪候选未确认/失败时，不应先取日频做预检")
        r = screen.screen_one(info, NoDaily())
        assert r.status == "unjudged", state
        assert r.fail_reason_code in ("candidate_unverified", "") or state is None


def test_c3_precheck_does_not_run_with_missing_metric_even_when_candidate_exists(monkeypatch):
    import screen
    from index_universe import IndexInfo
    target = dt.date(2026, 12, 24)
    cal = _weekdays(dt.date(2026, 6, 1), target)
    daily = [SimpleNamespace(date=d, pe=10.0, pb=1.0, ps=None)
             for d in cal[-180:]]
    info = IndexInfo(area="cn", code="000300", name="沪深300")
    monkeypatch.setattr(screen, "RUN_END", target)
    monkeypatch.setattr(screen._vw, "trading_window", lambda area, t, code=None: list(cal[-3:]))
    monkeypatch.setattr(screen, "_tracking_has_etf", lambda info, ds: True)
    monkeypatch.setattr(screen, "_candidate_b_lookup", lambda *a, **k: {
        "available": True, "rows": [{}], "historical_complete": True})
    monkeypatch.setattr(screen, "_pcts", lambda ds, key: (
        {m: [0.9] * len(ds) for m in ("PE", "PB", "PS")},
        {m: [True] * len(ds) for m in ("PE", "PB", "PS")},
        {"PE": 0.9, "PB": 0.9, "PS": 0.9}))
    monkeypatch.setattr(screen, "_gate_info", lambda seq: {"ready": True})
    monkeypatch.setattr(screen, "_etf_judge",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("缺指标不应预检")))
    class DS:
        def fetch_fundamental(self, *a, **k):
            return SimpleNamespace(ok=True, daily=daily, degraded=False, reason="", data=[])
    row = screen.screen_one(info, DS())
    assert row.status == "unjudged"
    assert "PS" in row.fail_reason and screen._vw.EMPTY_REASON in row.fail_reason
    assert row.fail_reason != "c3_not_low"


def test_etf_judge_incomplete_list_all_known_failed_is_unjudged_not_rejected(monkeypatch):
    import screen
    target = dt.date(2026, 12, 23)
    monkeypatch.setattr(screen, "_cached_end", lambda info: target)
    monkeypatch.setattr(screen, "_current_market_target", lambda area: target)
    monkeypatch.setattr(screen._vw, "trading_window",
                        lambda area, t, code=None: [target, target - dt.timedelta(days=1),
                                                    target - dt.timedelta(days=2)])
    monkeypatch.setattr(screen, "_call_fetch_fund_info", lambda *a, **k: {"fee_complete": False})
    monkeypatch.setattr(screen, "_write_etf_cache", lambda *a, **k: None)

    class DS:
        def fetch_tracking_funds(self, code, area=None):
            return SimpleNamespace(ok=True, degraded=False, reason="", data=[
                {"stockCode": "510001", "name": "小ETF", "shortName": "小ETF", "exchange": "sz"}])

    def _fetch(code, **kw):
        return {"code": code, "trade_date": "2026-12-23", "close": 1.0,
                "volume": 100000, "amount": 100000,
                "nav": 1.0, "nav_date": "2026-12-23", "nav_raw_value": "1.0",
                "nav_source": "eastmoney-lsjz", "shares": 3e7,
                "shares_date": "2026-12-23", "shares_source": "SZSE",
                "shares_raw_value": 3000.0, "shares_raw_text": "3000",
                "size_yuan": "30000000", "size_exact_yi": "0.3", "size_yi": 0.3,
                "size": 0.3, "data_fresh": True, "tier": "L3",
                "fee": 0.5, "fee_complete": True,
                "fee_parts": {"管理费率": 0.4, "托管费率": 0.1},
                "premium_pct": 0.0, "premium_basis": "official_nav_same_day"}

    monkeypatch.setattr(screen.etf_data, "fetch", _fetch)
    info = SimpleNamespace(code="TEST", area="cn", name="测试")
    for mode, cb in (
        ("unavailable", {"available": False, "rows": [], "confirmed_empty": False}),
        ("fallback", {"available": True, "rows": [], "confirmed_empty": True,
                      "historical_complete": True, "fallback": True}),
        ("unconfirmed", {"available": True, "rows": [], "confirmed_empty": False,
                         "historical_complete": True, "fallback": False}),
    ):
        monkeypatch.setattr(screen, "_candidate_b_lookup", lambda info, as_of=None, x=cb: x)
        out = screen._etf_judge(info, DS())
        assert out["status"] == "unjudged", mode
        assert out["reason"] == "list_unconfirmed", mode
        assert out["oracle"]["decision"] == "unjudged" and out["oracle"]["reason"] == "list_unconfirmed"
        assert out["etf"] is None and out["etfs"][0]["verification_state"] == "disqualified"
        assert out["list_confirmed"] is False


def test_etf_judge_incomplete_list_with_known_qualified_still_passes_unproven(monkeypatch):
    """撤销整只加严：A有候选、B不可用，但已知候选合格且无已知更大威胁→仍可入选但标未证实最大。"""
    import screen
    target = dt.date(2026, 12, 23)
    monkeypatch.setattr(screen, "_cached_end", lambda info: target)
    monkeypatch.setattr(screen, "_current_market_target", lambda area: target)
    monkeypatch.setattr(screen._vw, "trading_window",
                        lambda area, t, code=None: [target, target - dt.timedelta(days=1),
                                                    target - dt.timedelta(days=2)])
    monkeypatch.setattr(screen, "_call_fetch_fund_info", lambda *a, **k: {"fee_complete": False})
    monkeypatch.setattr(screen, "_write_etf_cache", lambda *a, **k: None)
    monkeypatch.setattr(screen, "_candidate_b_lookup",
                        lambda info, as_of=None: {"available": False, "rows": [],
                                                  "confirmed_empty": False})

    class DS:
        def fetch_tracking_funds(self, code, area=None):
            return SimpleNamespace(ok=True, degraded=False, reason="", data=[
                {"stockCode": "510002", "name": "合格ETF", "shortName": "合格ETF", "exchange": "sz"}])

    def _fetch(code, **kw):
        return {"code": code, "trade_date": "2026-12-23", "close": 1.0,
                "volume": 100000, "amount": 100000,
                "nav": 1.0, "nav_date": "2026-12-23", "nav_raw_value": "1.0",
                "nav_source": "eastmoney-lsjz", "shares": 5e8,
                "shares_date": "2026-12-23", "shares_source": "SZSE",
                "shares_raw_value": 50000.0, "shares_raw_text": "50000",
                "size_yuan": "500000000", "size_exact_yi": "5", "size_yi": 5.0,
                "size": 5.0, "data_fresh": True, "tier": "L4",
                "fee": 0.5, "fee_complete": True,
                "fee_parts": {"管理费率": 0.4, "托管费率": 0.1},
                "premium_pct": 0.0, "premium_basis": "official_nav_same_day"}

    monkeypatch.setattr(screen.etf_data, "fetch", _fetch)
    out = screen._etf_judge(SimpleNamespace(code="TEST", area="cn", name="测试"), DS())
    assert out["status"] == "pass" and out["etf"]["code"] == "510002"
    assert out["list_confirmed"] is False
    assert out["size_max_proven"] is False
    assert out["size_max_label"] == screen.SIZE_MAX_UNPROVEN_LABEL
    assert "未证实" in out["note"] and "名单未完全确认" in out["note"]
    assert not out["note"].startswith("资料不全")
    assert out["oracle"]["decision"] == "pass"
    assert out["oracle"]["reason"] == "qualified_max_unproven"


def test_etf_judge_b_only_candidate_is_added_and_same_code_deduplicated(monkeypatch):
    """B有A没有的候选必须补入；同基金代码只算一只（并先深查）。"""
    import screen
    target = dt.date(2026, 12, 23)
    monkeypatch.setattr(screen, "_cached_end", lambda info: target)
    monkeypatch.setattr(screen, "_current_market_target", lambda area: target)
    monkeypatch.setattr(screen._vw, "trading_window",
                        lambda area, t, code=None: [target, target - dt.timedelta(days=1),
                                                    target - dt.timedelta(days=2)])
    monkeypatch.setattr(screen, "_call_fetch_fund_info", lambda *a, **k: {"fee_complete": False})
    monkeypatch.setattr(screen, "_write_etf_cache", lambda *a, **k: None)
    monkeypatch.setattr(screen, "_etf_size_preflight", lambda *a, **k: None)
    monkeypatch.setattr(screen, "_candidate_b_lookup",
                        lambda info, as_of=None: {
                            "available": True, "historical_complete": True, "fallback": False,
                            "rows": [
                                {"stockCode": "510002", "name": "B独有ETF", "shortName": "B独有ETF",
                                 "exchange": "sh"},
                                {"stockCode": "510001", "name": "重复ETF", "shortName": "重复ETF",
                                 "exchange": "sz"},
                            ], "confirmed_empty": False})

    class DS:
        def fetch_tracking_funds(self, code, area=None):
            return SimpleNamespace(ok=True, degraded=False, reason="", data=[
                {"stockCode": "510001", "name": "重复ETF", "shortName": "重复ETF", "exchange": "sz"}])

    def _fetch(code, **kw):
        if code == "510001":
            raw, nav = 50000.0, "1.0"
        else:
            raw, nav = 40000.0, "1.0"
        return {"code": code, "trade_date": "2026-12-23", "close": 1.0,
                "volume": 100000, "amount": 100000,
                "nav": 1.0, "nav_date": "2026-12-23", "nav_raw_value": nav,
                "nav_source": "eastmoney-lsjz", "shares": raw * 10000,
                "shares_date": "2026-12-23", "shares_source": "SZSE",
                "shares_raw_value": raw, "shares_raw_text": str(int(raw)),
                "size_yuan": str(int(raw * 10000)), "size_exact_yi": "5" if code == "510001" else "4",
                "size_yi": 5.0 if code == "510001" else 4.0,
                "size": 5.0 if code == "510001" else 4.0,
                "data_fresh": True, "tier": "L4",
                "fee": 0.5, "fee_complete": True,
                "fee_parts": {"管理费率": 0.4, "托管费率": 0.1},
                "premium_pct": 0.0, "premium_basis": "official_nav_same_day"}

    monkeypatch.setattr(screen.etf_data, "fetch", _fetch)
    out = screen._etf_judge(SimpleNamespace(code="TEST", area="cn", name="测试"), DS())
    assert out["status"] == "pass" and out["etf"]["code"] == "510001"
    assert [x["code"] for x in out["etfs"]] == ["510001", "510002"]
    assert out["list_confirmed"] is True and out["size_max_proven"] is True
