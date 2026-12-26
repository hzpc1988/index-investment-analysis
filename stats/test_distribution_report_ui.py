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
        r'<details class="gap-fold(?: kpi-fold)?" data-metric="([^"]+)" id="gaps-[^"]+">'
        r'(.*?)</details>', html, re.S)
    assert [label for label, _ in found] == ["PE", "PB", "PS"]
    return dict(found)


def _visible_lines(html: str) -> list[str]:
    raw = re.findall(r"<li[^>]*>(.*?)</li>", html, re.S)
    return [" ".join(html_lib.unescape(re.sub(r"<[^>]+>", "", x)).split()) for x in raw]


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
        "window_by_area": {"cn": ["2026-12-15", "2026-12-14", "2026-12-11"],
                           "us": ["2026-12-15", "2026-12-14", "2026-12-11"]},
        "fallback_indices": [{
            "area": "us", "code": ".INX", "name": "标普500",
            "target": "2026-12-15", "last_date": "2026-12-14",
            "offset": 1, "label": "T-1",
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
    assert html.count('<details class="gap-fold') == 3
    assert not re.search(r'<details class="gap-fold[^"]*"[^>]*\bopen\b', html)
    folds = _fold_bodies(html)
    assert "指标窗口缺口（不计入）" not in html
    assert "指标窗口缺口（不计入）" not in md
    assert "目标日未确认最新" not in html
    assert "目标日未确认最新" not in md
    assert "不能视为已确认最新" not in html and "不能视为已确认最新" not in md
    assert "A股（6）实际数据日 2026-12-15（T）" in html
    assert "美股（1）实际数据日 2026-12-14（T-1）" in html
    assert "美股（1）实际数据日 2026-12-14（T-1）" in md
    assert "无可用分位/未进入估值分区" not in html
    assert "无可用分位/未进入估值分区" not in md
    # v482：标题旁不再放箭头；箭头+浮层移到“计入指数 [▾] 539”的标签与数字之间。
    for label in ("PE", "PB", "PS"):
        assert f'<div class="panel-title"><h2>{label}-TTM 五分区占比</h2></div>' in html
        assert (f'<div class="kpi kpi--denom"><div class="kpi-label"><b>计入指数</b>'
                f'<details class="gap-fold kpi-fold" data-metric="{label}" '
                f'id="gaps-{label.lower()}">') in html
        assert f'</details></div><span data-kpi-denom="3">3</span></div>' in html
    assert (f'<div class="panel-title"><h2>PE-TTM 五分区占比</h2><details') not in html
    assert "justify-content:center;width:30px;height:30px;padding:0;border:0;border-radius:50%" in html
    assert ".gap-chevron{display:block;width:15px;height:15px;fill:none;stroke:currentColor" in html
    assert "details.gap-fold[open]>summary .gap-chevron{transform:rotate(90deg)}" in html
    # v484：六列 KPI 卡片化；小标签 + 大数字；等宽居中、轻底细边圆角；手机 3×2、打印六列。
    assert html.count('<div class="kpi kpi--denom">') == 3
    assert html.count('<div class="kpi"><b><i class="sw"') == 15
    assert ".kpis{display:grid!important;grid-template-columns:repeat(6,minmax(0,1fr))!important;gap:10px!important;" in html
    assert "background:transparent!important;border:0!important;border-radius:0!important;" in html
    assert "margin:14px 0 14px!important;overflow:visible!important;align-items:stretch!important}" in html
    assert ".kpis .kpi{display:flex!important;flex-direction:column!important;align-items:center!important;" in html
    assert "justify-content:center!important;gap:6px!important;padding:15px 10px 14px!important;" in html
    assert "background:linear-gradient(180deg,#fffefb 0%,#faf8f1 100%)!important;" in html
    assert "border:1px solid #e6e0d2!important;border-radius:14px!important;" in html
    assert "box-shadow:0 1px 2px rgba(45,55,35,.035)!important;" in html
    assert ".kpis .kpi b,.kpis .kpi .kpi-label{font-family:inherit!important;font-size:13px!important;" in html
    assert "font-weight:600!important;line-height:1.3!important;letter-spacing:.01em!important;" in html
    assert "color:#6b796e!important;margin:0!important;padding:0!important}" in html
    assert ".kpis .kpi b{display:inline-flex!important;align-items:center!important;justify-content:center!important;" in html
    assert "gap:6px!important;white-space:nowrap!important;overflow:visible!important;text-overflow:clip!important;" in html
    assert ".kpis .kpi>span{display:inline-block!important;font-family:inherit!important;" in html
    assert "font-size:23px!important;font-weight:650!important;line-height:1.18!important;" in html
    assert "color:#1b2e23!important;font-variant-numeric:tabular-nums!important;" in html
    assert ".kpis .kpi .sw{width:7px!important;height:7px!important;margin:0!important;border-radius:50%!important;" in html
    assert 'style="background:#5E9476"' in html and 'style="background:#C17C77"' in html
    assert 'style="background:#2E7D4F"' not in html
    assert ".kpis .kpi .kpi-label{display:inline-flex!important;align-items:center!important;" in html
    assert "min-height:24px!important;" in html
    assert "details.gap-fold.kpi-fold>summary{display:inline-flex!important;align-items:center!important;" in html
    assert "width:24px!important;height:24px!important;" in html
    assert "min-width:24px!important;padding:0!important;margin:0!important;border:0!important;" in html
    assert ".kpi-fold .gap-chevron{width:20px!important;height:20px!important;stroke-width:2.2}" in html
    assert ".kpi-fold .gap-body{left:auto!important;right:0!important;top:calc(100% + 10px)!important;" in html
    assert ".kpi-fold .gap-body{left:auto!important;right:0!important;" in html
    assert "@media(max-width:700px)" in html
    assert "grid-template-columns:repeat(3,minmax(0,1fr))!important;gap:8px!important}" in html
    assert ".kpis .kpi b,.kpis .kpi .kpi-label{font-size:11.5px!important}" in html
    assert ".kpis .kpi>span{font-size:20px!important}" in html
    assert "details.gap-fold.kpi-fold>summary{width:22px!important;height:22px!important;min-width:22px!important}" in html
    assert ".kpis{display:grid!important;grid-template-columns:repeat(6,minmax(0,1fr))!important;gap:8px!important;" in html
    assert "background:#fff!important;border:1px solid #cfd7cc!important;" in html
    assert "details.gap-fold.kpi-fold>summary{display:none!important}" in html
    assert ".kpis .kpi--denom{display:flex!important;flex-direction:column!important;align-items:center!important}" in html
    assert "font-size:clamp(11px,3.3vw,17px)!important" not in html
    assert "font-size:.8em!important;stroke-width:2.4" not in html
    assert 'summary::after{content:"▸"' not in html
    assert 'summary::after{content:"▾"' not in html
    summaries = re.findall(
        r'<summary aria-label="(PE|PB|PS) 未计入明细">(.*?)</summary>', html, re.S)
    assert [label for label, _ in summaries] == ["PE", "PB", "PS"]
    for _label, summary in summaries:
        assert '<svg class="gap-chevron"' in summary
        assert " ".join(re.sub(r"<[^>]+>", " ", summary).split()) == ""
        visible = " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", summary)).split())
        assert visible == "" and "条" not in summary and "未计入指数" not in summary

    # 展开卡：标题 + 仅面板头部的计数 badge，独立原因色块与弱化日期，非纯文本堆叠。
    for label, count in (("PE", 2), ("PB", 1), ("PS", 2)):
        body = folds[label]
        assert f'<div class="gap-popover" role="region" aria-label="{label}-TTM 未计入指数明细">' in body
        assert (f'<div class="gap-popover-head"><b>{label}-TTM 未计入指数</b>'
                f'<span class="gap-count">{count} 条</span></div>') in body
        assert body.count('<li class="gap-item">') == count
        assert body.count(f'<span class="gap-metric">{label}</span> 未计入') == count
    assert html.count('class="gap-count"') == 3
    assert ('<span class="gap-index"><span class="gap-area">A股</span>'
            '<span class="gap-code">.000300</span> <span class="gap-name">沪深300</span></span>') in folds["PE"]
    assert ('<span class="gap-reason gap-reason--pct">'
            '<span class="gap-reason-main">有有效值但无可用分位</span></span>') in folds["PE"]
    assert ('<span class="gap-reason gap-reason--zone">'
            '<span class="gap-reason-main">未进入估值分区</span></span>') in folds["PE"]
    assert ('<span class="gap-reason gap-reason--pct">'
            '<span class="gap-reason-main">无可用分位</span>'
            '<span class="gap-reason-detail">（T/T-1/T-2均无有效数据）</span></span>') in folds["PS"]
    assert folds["PE"].count("<time datetime=") == 2
    assert folds["PS"].count("<time datetime=") == 1
    assert '<time datetime="2026-12-15">2026-12-15</time>' in folds["PB"]

    # 浮层宽约 640px、限高约 420px、列表内部滚动；移动端与打印均有专门规则。
    assert "width:min(640px,calc(100vw - 44px))" in html
    assert "max-height:min(420px,calc(100vh - 96px))" in html
    assert "flex:1 1 auto;min-height:0;overflow-y:auto;overscroll-behavior:contain" in html
    assert "details.gap-fold>summary:focus-visible" in html
    assert "@media(max-width:1100px)" in html
    assert ".gap-body{left:0;width:100%;max-width:min(640px,100%)}" in html
    assert "@media(max-width:520px)" in html
    assert "@media print" in html
    assert ".gap-popover{max-height:none;overflow:visible" in html
    assert 'target.closest("details.gap-fold")' in html
    assert 'ev.key !== "Escape"' in html
    assert 'addEventListener("beforeprint"' in html
    assert not re.search(r"<link[^>]+href=|<script[^>]+src=", html)

    pe = _visible_lines(folds["PE"])
    pb = _visible_lines(folds["PB"])
    ps = _visible_lines(folds["PS"])
    assert pe == [
        "A股.000300 沪深300 PE 未计入 有有效值但无可用分位 最近有效值日 2026-12-15",
        "A股.000905 中证500 PE 未计入 未进入估值分区 最近有效值日 2026-12-14",
    ]
    assert pb == [
        "A股.000016 上证50 PB 未计入 未进入估值分区 最近有效值日 2026-12-15",
    ]
    assert ps == [
        "A股.000852 中证1000 PS 未计入 有有效值但无可用分位 最近有效值日 2026-12-11",
        "A股.000688 科创50 PS 未计入 无可用分位（T/T-1/T-2均无有效数据）",
    ]
    for label, body, others in (("PE", folds["PE"], ("PB", "PS")),
                                ("PB", folds["PB"], ("PE", "PS")),
                                ("PS", folds["PS"], ("PE", "PB"))):
        assert f"<b>{label}-TTM 未计入指数</b>" in body
        for other in others:
            assert f"<b>{other}-TTM 未计入指数</b>" not in body
            assert f'<span class="gap-metric">{other}</span>' not in body
    for body in folds.values():
        for line in _visible_lines(body):
            assert line.count("未计入") == 1
            assert not ("有有效值但无可用分位" in line and "未进入估值分区" in line)
            assert "无可用分位/未进入估值分区" not in line
            if "未进入估值分区" in line:
                assert "无可用分位" not in line
    # 最近有效值日逐条显示；无有效值的其它状态保留简短原因且没有空日期。
    for line in pe + pb + ps[:-1]:
        assert "最近有效值日 2026-12-" in line
    assert "最近有效值日" not in ps[-1]

    # v485：删除顶部独立“实际数据日取数”重复块；市场实际数据日页头事实与 Markdown 信息保留。
    assert "fallback-summary" not in html
    assert "实际数据日取数（按实际日期计入）" not in html
    assert "美股.INX 标普500：T-1（实际数据日 2026-12-14）" not in html
    assert "实际数据日取数指数（按实际日期计入）" in md
    assert "美股.INX 标普500：T-1（实际数据日 2026-12-14）" in md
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
        "A股.000300 沪深300 PE 未计入 有有效值但无可用分位 最近有效值日 2026-12-15"]
    assert _visible_lines(folds["PB"]) == [
        "A股.000905 中证500 PB 未计入 未进入估值分区 最近有效值日 2026-12-15"]
    assert _visible_lines(folds["PS"]) == [
        "A股.000906 中证800 PS 未计入 无可用分位（T/T-1/T-2均无有效数据）"]
    assert "指标窗口缺口（不计入）" not in html and "指标窗口缺口（不计入）" not in md
    assert "目标日未确认最新" not in html and "目标日未确认最新" not in md
    assert "无可用分位/未进入估值分区" not in html
    # T-1 回退只保留在 Markdown/页头市场事实中，不再输出 HTML 独立块，也不进入未计入卡。
    assert "实际数据日取数（按实际日期计入）" not in html
    assert "A股.000016 上证50：T-1（实际数据日 2026-12-14）" not in html
    assert "A股.000016 上证50：T-1（实际数据日 2026-12-14）" in md
    assert all("000016" not in body for body in folds.values())


def test_gap_fold_empty_state_and_escaping():
    empty = distribution._gap_fold_html("PE", [])
    assert '<span class="gap-count">0 条</span>' in empty
    assert '<p class="gap-empty">该指标没有未计入指数。</p>' in empty
    assert 'class="gap-list"' not in empty

    tricky = _gap("cn", "000001", '<script>alert("x")</script>', "PB",
                  "not_in_zone", "2026-12-15")
    fold = distribution._gap_fold_html("PB", [tricky])
    assert "<script>" not in fold
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in fold
    assert '<span class="gap-count">1 条</span>' in fold
