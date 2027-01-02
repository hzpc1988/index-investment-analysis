# -*- coding: utf-8 -*-
"""估值分布最终决定回归：全市场合一口径的显示配平、原始只数与审计门。"""
from __future__ import annotations

import csv
import datetime as dt
import html as html_lib
import json
import re

import distribution
import number_audit
import report_oracle_checks as ROC
import template_checks as TC


PB_524 = [215, 94, 136, 50, 29]   # 朴素四舍五入 41.03+17.94+25.95+9.54+5.53=99.99
OTHER_516 = [178, 89, 144, 64, 62]  # 朴素四舍五入合计 100.01
PB_DISPLAY = ["41.03%", "17.94%", "25.95%", "9.54%", "5.54%"]


def _fixture(tmp_path):
    d1, d2 = dt.date(2026, 12, 23), dt.date(2026, 12, 24)
    counts = {d1: OTHER_516, d2: PB_524}
    rows_by_metric = {
        label: distribution.build_rows(counts) for label, _ in distribution.METRICS
    }
    meta = {
        "total": 1, "loaded": 1, "failures": [],
        "start": d1.isoformat(), "end": d2.isoformat(),
        "end_by_metric": {m: d2.isoformat() for m in ("PE", "PB", "PS")},
        "params": {"window": 100}, "conservative_data_end_by_area": {}, "counts_by_area": {},
        "window_by_area": {}, "fallback_indices": [], "metric_gaps": [],
        "target_unconfirmed": [],
    }
    distribution.write_report(tmp_path, rows_by_metric, meta, "all")
    for label in ("PE", "PB", "PS"):
        distribution.write_csv(tmp_path / f"distribution_{label}.csv", rows_by_metric[label])
    hist = {}
    for label in ("PE", "PB", "PS"):
        hist[label] = [
            {"date": r["日期"], "denom": r["计入指数数"],
             "zones": [r[f"{z}只数"] for z in distribution.ZONES],
             "median": r.get("中位数"), "median_pct": r.get("中位分位")}
            for r in rows_by_metric[label]
        ]
    hm = {"feature": "功能一", "date": d2.isoformat(),
          "end_by_metric": meta["end_by_metric"], "history": hist}
    nm = {"feature": "功能一", "date": d2.isoformat(),
          "end_by_metric": meta["end_by_metric"]}
    (tmp_path / "history_manifest.json").write_text(
        json.dumps(hm, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "number_manifest.json").write_text(
        json.dumps(nm, ensure_ascii=False), encoding="utf-8")
    report = next(tmp_path.glob("估值分布_*.html"))
    roles = {"distribution/history_manifest.json": "history_manifest.json",
             "distribution/number_manifest.json": "number_manifest.json",
             "distribution/report.md": "report.md"}
    for label in ("PE", "PB", "PS"):
        roles[f"distribution/distribution_{label}.csv"] = f"distribution_{label}.csv"
    blobs = {role: (tmp_path / name).read_bytes() for role, name in roles.items()}
    manifest = {"artifacts": [{"role": role, "path": role} for role in roles]}
    return d1, d2, rows_by_metric, report, blobs, manifest


def _audit_bad(html, blobs, manifest):
    md_raw = blobs.get("distribution/report.md")
    md = md_raw.decode("utf-8", errors="replace") if md_raw is not None else ""
    checks = ROC._audit_distribution_formats(html, blobs, manifest)
    checks = list(checks) + TC.audit_distribution_presentation(html, md)
    return {c["id"]: c for c in checks if not c.get("ok")}, checks


def test_pb_9999_fixed_by_largest_remainder_in_html_md_csv(tmp_path):
    d1, d2, rows_by_metric, report, _blobs, _manifest = _fixture(tmp_path)
    pb_rows = rows_by_metric["PB"]
    assert [r["日期"] for r in pb_rows] == [d1.isoformat(), d2.isoformat()]
    last = pb_rows[-1]
    # 原始只数/原始占比不改；99.99 是未配平的朴素显示，不是原始数据错误。
    assert [last[f"{z}只数"] for z in distribution.ZONES] == PB_524
    assert sum(last[f"{z}只数"] for z in distribution.ZONES) == last["计入指数数"] == 524
    assert [last[z] for z in distribution.ZONES] == [k / 524 for k in PB_524]
    # Binary floats in Python 3.11 may sum to 0.9999999999999999;
    # this checks the mathematical identity of the unrounded shares.
    assert abs(sum(last[z] for z in distribution.ZONES) - 1.0) < 1e-12
    naive = [float(f"{k / 524 * 100:.2f}") for k in PB_524]
    assert round(sum(naive), 2) == 99.99
    assert distribution.display_zone_pcts(last) == PB_DISPLAY
    assert abs(sum(float(x.rstrip("%")) for x in PB_DISPLAY) - 100.0) < 1e-12

    # CSV：逐行原始只数、分母、同一配平值。
    with (tmp_path / "distribution_PB.csv").open(encoding="utf-8-sig") as f:
        csv_rows = list(csv.DictReader(f))
    got_last = csv_rows[-1]
    assert [got_last[f"{z}只数"] for z in distribution.ZONES] == [str(x) for x in PB_524]
    assert [got_last[f"{z}占比"] for z in distribution.ZONES] == PB_DISPLAY
    assert got_last["计入指数数"] == "524"
    assert sum(int(got_last[f"{z}只数"]) for z in distribution.ZONES) == 524
    assert [round(int(got_last[f"{z}只数"]) / 524 * 100, 2) for z in distribution.ZONES] == [
        41.03, 17.94, 25.95, 9.54, 5.53]

    html = report.read_text(encoding="utf-8")
    chart = json.loads(re.search(
        r'<script[^>]*id="chart-data"[^>]*>(.*?)</script>', html, re.S).group(1))
    pb_chart = chart["PB"]
    assert [b[-1] for b in pb_chart["bands"]] == [
        41.03, 17.94, 25.95, 9.54, 5.54]
    assert pb_chart["counts"][-1] == PB_524
    assert pb_chart["denom"][-1] == 524
    assert sum(round(b[-1] * 100) for b in pb_chart["bands"]) == 10000
    pb_section = re.search(r'<section[^>]*id="pb"[^>]*>(.*?)</section>', html, re.S).group(1)
    assert re.findall(r'data-kpi-zone="[^"]+"[^>]*>([^<]+)<', pb_section) == PB_DISPLAY
    assert re.search(r'data-kpi-denom="524">524<', pb_section)
    # 原始只数独立面板已删；但图下方的分母只数联动图/live标签是有效UI，必须保留。
    for no in ('data-raw-zone', 'data-raw-denom', 'class="raw-counts"',
               '五区原始只数'):
        assert no not in pb_section and no not in html
    assert 'id="den-live-PB"' in pb_section and '<canvas id="den-PB">' in pb_section
    assert 'class="canvas-box chart-denom"' in pb_section
    m_tip = re.search(r"function showTip\(.*?function axisLineX", html, re.S)
    tip = m_tip.group(0) if m_tip else ""
    assert "d.bands.map" in tip and "d.median" in tip and "d.median_pct" in tip
    # 用户最终决定：tooltip 保留并数（分母、五区占比后只数），只重做紧凑版式。
    for need in ("d.denom[i]", "const cnt=", "tip-n", "只</em>"):
        assert need in tip
    for no in ("area_counts", "市场只数"):
        assert no not in tip

    md = (tmp_path / "report.md").read_text(encoding="utf-8")
    pb_md = md.split("## PB-TTM", 1)[1].split("## PS-TTM", 1)[0]
    row = next(l for l in pb_md.splitlines() if l.startswith(f"| {d2.isoformat()} |"))
    cells = [x.strip() for x in row.strip().strip("|").split("|")]
    assert cells[1:6] == PB_DISPLAY
    assert cells[6:11] == [str(x) for x in PB_524]
    assert cells[11] == "524"
    # 口径/方法说明不再塞进用户可见 HTML/MD（保留代码内部）；报告必须不含该大段。
    assert len(distribution.METHOD_NOTES) == 13
    for note in distribution.METHOD_NOTES:
        assert note not in md
        assert note not in html
    assert "## 口径" not in md
    assert not re.search(r'<section[^>]*class="[^"]*method-note[^"]*"', html)
    assert "完整性：成功取数" not in html and "完整性：成功取数" not in md
    assert "生命周期口径" not in html and "生命周期口径" not in md


def test_zero_denominator_no_row_and_nonnegative_balance_guard():
    d = dt.date(2026, 12, 24)
    assert distribution.build_rows({d: [0, 0, 0, 0, 0]}) == []
    try:
        distribution._pct_row([0, 0, 0, 0, 0])
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("零分母必须拒绝配平")
    try:
        distribution.raw_zone_counts({
            "日期": d.isoformat(), "计入指数数": 0,
            "低估只数": 0, "次低只数": 0, "中只数": 0, "次高只数": 0, "高估只数": 0})
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("零分母行不得被当作有效原始只数")
    # 并列余数固定按低估→高估分，且不改原始占比。
    tie = distribution.build_rows({d: [0, 0, 1, 1, 4]})[0]
    assert distribution.display_zone_pcts(tie) == [
        "0.00%", "0.00%", "16.67%", "16.67%", "66.66%"]
    assert tie["计入指数数"] == 6 and tie["中"] == 1 / 6


def test_format_audit_passes_and_catches_counts_display_method_tamper(tmp_path):
    _d1, _d2, _rows, report, blobs, manifest = _fixture(tmp_path)
    html = report.read_text(encoding="utf-8")
    bad, checks = _audit_bad(html, blobs, manifest)
    assert not bad, bad
    ids = {c["id"] for c in checks}
    for needed in ("distribution.csv.raw_counts.PB", "distribution.html.display.PB",
                   "distribution.md.display.PB", "distribution.method.removed_from_report",
                   "distribution.tooltip.clean"):
        assert needed in ids and next(c for c in checks if c["id"] == needed)["ok"]

    # CSV 显示值被篡改 -> 配平/与 HTML/MD 对账失败。
    b2 = dict(blobs)
    b2["distribution/distribution_PB.csv"] = blobs[
        "distribution/distribution_PB.csv"].replace(b"41.03%", b"41.02%")
    bad2, _ = _audit_bad(html, b2, manifest)
    assert "distribution.csv.raw_counts.PB" in bad2

    # CSV 暗删尾日 -> 与 history 日期序列不一致。
    b3 = dict(blobs)
    lines = blobs["distribution/distribution_PE.csv"].splitlines(keepends=True)
    b3["distribution/distribution_PE.csv"] = b"".join(lines[:-1])
    bad3, _ = _audit_bad(html, b3, manifest)
    assert "distribution.csv.raw_counts.PE" in bad3

    # 用户可见 HTML 被塞回“口径”方法说明块 -> 用户报告删除要求检查失败。
    bad4, _ = _audit_bad(
        html + '<section class="method-note"><h2>口径</h2><p>不该出现的方法说明</p></section>',
        blobs, manifest)
    assert "distribution.method.removed_from_report" in bad4

    # HTML 被塞回原始只数/分母面板 -> 模板展示检查失败（数据封签不再包含 CSS/结构）。
    injected = html.replace(
        '<section class="panel" id="pe">',
        '<section class="panel" id="pe">'
        '<details class="raw-counts" data-metric="PE"><b data-raw-zone="低估">1</b>'
        '<b data-raw-denom="524">524</b>五区原始只数 计入指数（分母）</details>',
        1)
    bad5, _ = _audit_bad(injected, blobs, manifest)
    assert "distribution.presentation.denom_panel" in bad5


def test_legacy_number_audit_requires_raw_counts_and_balanced_display(tmp_path):
    _fixture(tmp_path)
    a = number_audit.Audit()
    number_audit.audit_f3_history(tmp_path, a)
    assert not a.failed, a.failed

    # PB 普通四舍五入的 5.53% 改成 5.53 而非配平 5.54 -> 必须抓住。
    p = tmp_path / "distribution_PB.csv"
    txt = p.read_text(encoding="utf-8-sig")
    p.write_text(txt.replace(",9.54%,5.54%,", ",9.54%,5.53%,"), encoding="utf-8-sig")
    a2 = number_audit.Audit()
    number_audit.audit_f3_history(tmp_path, a2)
    assert a2.failed

    # 原始只数缺失列也必须失败。
    p.write_text(txt.replace("低估只数", "错误列"), encoding="utf-8-sig")
    a3 = number_audit.Audit()
    number_audit.audit_f3_history(tmp_path, a3)
    assert a3.failed


def test_css_change_does_not_fail_data_seal_but_template_check_catches(tmp_path):
    """模板/展示检查已移出数据封签：换 CSS 数据检查仍通过，模板检查拦截。"""
    _d1, _d2, _rows, report, blobs, manifest = _fixture(tmp_path)
    html = report.read_text(encoding="utf-8")
    needle = ".kpis .kpi{display:flex!important;flex-direction:row!important;align-items:baseline!important;"
    assert needle in html
    changed = html.replace(needle, ".kpis .kpi{display:block;", 1)
    data_checks = ROC._audit_distribution_formats(changed, blobs, manifest)
    assert all(c["ok"] for c in data_checks), [c for c in data_checks if not c["ok"]]
    md = blobs["distribution/report.md"].decode("utf-8", errors="replace")
    tpl = {c["id"]: c for c in TC.audit_distribution_presentation(changed, md)}
    assert tpl["distribution.presentation.kpi_layout"]["ok"] is False
