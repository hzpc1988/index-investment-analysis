# -*- coding: utf-8 -*-
"""功能一报告 UI：按指标折叠未计入明细，原因互斥，回退摘要简短。"""
from __future__ import annotations

import datetime as dt
import html as html_lib
import json
import re

import distribution
import valuation_window as vw


def _row(day: str, denom: int = 3) -> dict:
    return {
        "日期": day,
        "低估": 0.401, "次低": 0.101, "中": 0.201, "次高": 0.101, "高估": 0.196,
        "计入指数数": denom, "中位数": 10.0, "中位分位": 0.35,
    }


def _gap(area: str, code: str, name: str, metric: str, category: str,
         latest: str | None, reason: str = "") -> dict:
    return {
        "area": area, "code": code, "name": name, "metric": metric,
        "target": "2026-12-15", "last_date": "2026-12-15",
        "reason_category": category, "reason": reason,
        "latest_valid_date": latest,
    }


def _fold_bodies(html: str) -> dict[str, str]:
    found = re.findall(
        r'<details class="gap-fold" data-metric="([^"]+)" id="gaps-[^"]+">'
        r'(.*?)</details>', html, re.S)
    assert [label for label, _ in found] == ["PE", "PB", "PS"]
    return dict(found)


def _visible_lines(html: str) -> list[str]:
    raw = re.findall(r"<li>(.*?)</li>", html, re.S)
    return [html_lib.unescape(re.sub(r"<[^>]+>", "", x)).strip() for x in raw]


def test_distribution_report_ui_uses_per_metric_gap_folds(tmp_path):
    rows = {
        label: [_row("2026-12-14", 3), _row("2026-12-15", 3)]
        for label in ("PE", "PB", "PS")
    }
    meta = {
        "total": 7, "loaded": 7, "start": "2026-12-14", "end": "2026-12-15",
        "failures": [], "params": {"window": 100}, "partial_dates": [],
        "data_end_by_area": {"cn": "2026-12-15", "us": "2026-12-14"},
        "counts_by_area": {"cn": 6, "us": 1},
        "fallback_indices": [{
            "area": "us", "code": ".INX", "name": "标普500",
            "target": "2026-12-15", "last_date": "2026-12-14",
            "offset": 1, "label": "T-1回退",
            "metric_dates": {"PE": "2026-12-14", "PB": "2026-12-14",
                             "PS": "2026-12-14"},
            "metrics_earlier": [], "metrics_missing": [],
        }],
        "metric_gaps": [
            _gap("cn", "000300", "沪深300", "PE", "no_percentile",
                 "2026-12-15", "旧版复合原因不应原样展示：无可用分位/未进入估值分区"),
            _gap("cn", "000905", "中证500", "PE", "not_in_zone",
                 "2026-12-14", "有有效值但无可用分位/未进入估值分区"),
            _gap("cn", "000016", "上证50", "PB", "not_in_zone",
                 "2026-12-15", "窗口内有有效值但无可用分位/未进入估值分区（最近有效值日 2026-12-15）"),
            _gap("cn", "000852", "中证1000", "PS", "no_percentile",
                 "2026-12-11", "窗口内有有效值但无可用分位/未进入估值分区"),
            _gap("cn", "000688", "科创50", "PS", "no_valid_value", None,
                 vw.EMPTY_REASON),
        ],
        "target_unconfirmed": ["us"],
    }
    distribution.write_report(tmp_path, rows, meta, "all")
    report = next(tmp_path.glob("估值分布_*.html"))
    html = report.read_text(encoding="utf-8")
    md = (tmp_path / "report.md").read_text(encoding="utf-8")

    # 每个指标一个独立折叠卡；旧顶部聚合列表与未确认警告不再出现。
    assert html.count('<details class="gap-fold"') == 3
    assert not re.search(r'<details class="gap-fold"[^>]*\bopen\b', html)
    folds = _fold_bodies(html)
    assert "指标窗口缺口（不计入）" not in html
    assert "指标窗口缺口（不计入）" not in md
    assert "目标日未确认最新" not in html
    assert "目标日未确认最新" not in md
    assert "无可用分位/未进入估值分区" not in html
    assert "无可用分位/未进入估值分区" not in md
    assert 'summary::after{content:"▸";color:#7cae89' in html
    assert 'details.gap-fold[open]>summary::after{content:"▾"}' in html

    pe = _visible_lines(folds["PE"])
    pb = _visible_lines(folds["PB"])
    ps = _visible_lines(folds["PS"])
    assert pe == [
        "A股.000300 沪深300 PE未计入：有有效值但无可用分位（最近有效值日 2026-12-15）",
        "A股.000905 中证500 PE未计入：未进入估值分区（最近有效值日 2026-12-14）",
    ]
    assert pb == [
        "A股.000016 上证50 PB未计入：未进入估值分区（最近有效值日 2026-12-15）",
    ]
    assert ps == [
        "A股.000852 中证1000 PS未计入：有有效值但无可用分位（最近有效值日 2026-12-11）",
        "A股.000688 科创50 PS未计入：无可用分位（T/T-1/T-2均无有效数据）",
    ]
    for label, body, others in (("PE", folds["PE"], ("PB", "PS")),
                                ("PB", folds["PB"], ("PE", "PS")),
                                ("PS", folds["PS"], ("PE", "PB"))):
        assert f"{label}未计入" in body
        for other in others:
            assert f"{other}未计入" not in body
    for body in folds.values():
        for line in _visible_lines(body):
            assert line.count("未计入") == 1
            assert not ("有有效值但无可用分位" in line and "未进入估值分区" in line)
            assert "无可用分位/未进入估值分区" not in line
            if "未进入估值分区" in line:
                assert "无可用分位" not in line
    # 最近有效值日逐条显示；无有效值的其它状态保留简短原因且没有空日期。
    for line in pe + pb + ps[:-1]:
        assert "（最近有效值日 2026-12-" in line
    assert "最近有效值日" not in ps[-1]

    # 回退取数摘要保留在顶部，简短、按实际日期计入，且不混入未计入卡。
    assert "美股.INX 标普500：T-1回退（实际日期 2026-12-14）" in html
    assert "回退取数（按实际日期计入）" in html
    assert "美股.INX" in md and "T-1回退" in md
    for body in folds.values():
        assert ".INX" not in body

    # Markdown 也按指标列出，不再回到顶部长列表。
    for label in ("PE", "PB", "PS"):
        assert f"### {label} 未计入" in md


def _weekdays(start: dt.date, end: dt.date) -> list[dt.date]:
    out: list[dt.date] = []
    cur = start
    while cur <= end:
        if cur.weekday() < 5:
            out.append(cur)
        cur += dt.timedelta(days=1)
    return out


def test_distribution_main_writes_mutually_exclusive_reason_categories(monkeypatch, tmp_path):
    import etf_data
    import index_universe as iu
    import official_calendar
    from stats import distribution_cache

    monkeypatch.setattr(distribution_cache, "load", lambda *a, **k: None)
    monkeypatch.setattr(distribution_cache, "save", lambda *a, **k: None)
    monkeypatch.setenv("IIA_ATLAS_CHILD", "1")
    monkeypatch.setenv("IIA_DATA_END_CN", "2026-12-15")
    monkeypatch.setenv("IIA_TARGETS_UNCONFIRMED", "cn")
    cal = _weekdays(dt.date(2026, 12, 1), dt.date(2026, 12, 18))
    monkeypatch.setattr(official_calendar, "previous_open", lambda area, day: None)
    monkeypatch.setattr(
        etf_data, "market_trading_dates",
        lambda area, end=None, code=None: [d for d in cal if end is None or d <= end])
    etf_data.clear_market_calendar_cache()
    items = [
        iu.IndexInfo(area="cn", code="000001", name="上证指数"),
        iu.IndexInfo(area="cn", code="000300", name="沪深300"),
        iu.IndexInfo(area="cn", code="000905", name="中证500"),
        iu.IndexInfo(area="cn", code="000906", name="中证800"),
        iu.IndexInfo(area="cn", code="000016", name="上证50"),
    ]
    monkeypatch.setattr(iu, "get_universe", lambda *a, **k: iu.Universe(
        items, "cache", area_status={"cn": "cache", "hk": "cache", "us": "cache"}))

    target = dt.date(2026, 12, 15)
    all_dates = [d for d in cal if d <= target]
    metric_fields = {"PE": "pe", "PB": "pb", "PS": "ps"}

    def fake_load(info, ds, raw_ds):
        dates = list(all_dates[:-1] if info.code == "000016" else all_dates)
        n = len(dates)
        values = {m: [10.0 + i * 0.01 for i in range(n)] for m in metric_fields}
        pcts = {m: [0.5] * n for m in metric_fields}
        masks = {m: [True] * n for m in metric_fields}
        if info.code == "000300":       # 有有效值、无可用分位（如未满 100 日）
            pcts["PE"] = [None] * n
            masks["PE"] = [False] * n
        elif info.code == "000905":     # 有分位但未进入估值分区
            masks["PB"] = [False] * n
        elif info.code == "000906":     # 窗口内完全无有效值
            values["PS"] = [None] * n
            pcts["PS"] = [None] * n
            masks["PS"] = [False] * n
        return dates, pcts, masks, values

    monkeypatch.setattr(distribution, "load_one", fake_load)
    out = tmp_path / "dist_ui"
    rc = distribution.main([
        "--distribution-only", "--codes", "000001,000300,000905,000906,000016",
        "--out", str(out), "--workers", "1",
    ])
    assert rc == 0, rc
    manifest = json.loads((out / "number_manifest.json").read_text(encoding="utf-8"))
    assert manifest["target_unconfirmed"] == ["cn"]
    assert manifest["target_confirmed"] is False
    gaps = {(g["code"], g["metric"]): g for g in manifest["metric_gaps"]}
    assert set(gaps) == {("000300", "PE"), ("000905", "PB"), ("000906", "PS")}
    assert gaps[("000300", "PE")]["reason_category"] == "no_percentile"
    assert gaps[("000300", "PE")]["reason"] == distribution.GAP_REASON_NO_PERCENTILE
    assert gaps[("000300", "PE")]["latest_valid_date"] == "2026-12-15"
    assert gaps[("000905", "PB")]["reason_category"] == "not_in_zone"
    assert gaps[("000905", "PB")]["reason"] == distribution.GAP_REASON_NOT_IN_ZONE
    assert gaps[("000905", "PB")]["latest_valid_date"] == "2026-12-15"
    assert gaps[("000906", "PS")]["reason_category"] == "no_valid_value"
    assert gaps[("000906", "PS")]["latest_valid_date"] is None
    assert "无可用分位" in gaps[("000906", "PS")]["reason"]
    assert "未进入估值分区" not in gaps[("000906", "PS")]["reason"]

    html = next(out.glob("估值分布_*.html")).read_text(encoding="utf-8")
    md = (out / "report.md").read_text(encoding="utf-8")
    folds = _fold_bodies(html)
    assert _visible_lines(folds["PE"]) == [
        "A股.000300 沪深300 PE未计入：有有效值但无可用分位（最近有效值日 2026-12-15）"]
    assert _visible_lines(folds["PB"]) == [
        "A股.000905 中证500 PB未计入：未进入估值分区（最近有效值日 2026-12-15）"]
    assert _visible_lines(folds["PS"]) == [
        "A股.000906 中证800 PS未计入：无可用分位（T/T-1/T-2均无有效数据）"]
    assert "指标窗口缺口（不计入）" not in html and "指标窗口缺口（不计入）" not in md
    assert "目标日未确认最新" not in html and "目标日未确认最新" not in md
    assert "无可用分位/未进入估值分区" not in html
    # T-1 回退只在顶部摘要出现，不属于任何指标的未计入卡。
    assert "A股.000016 上证50：T-1回退（实际日期 2026-12-14）" in html
    assert all("000016" not in body for body in folds.values())
