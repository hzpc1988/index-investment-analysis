# -*- coding: utf-8 -*-
"""v485：补齐第8次定稿四项的审计硬约束负例。

只补审计层：
* HTML 公开提示除文字一致外，必须仅出现在首行的 td.idxcell 内；
* 公开 HTML/MD/CSV 不得出现内部日期字段名或“完整性”旧字样。
"""
from __future__ import annotations

import json
import re

import pytest

import report_audit
import report_contract as C
import report_delivery
from stats import delivery_fixture as fx


def _new_repo(tmp_path, monkeypatch, *, variant="unproven"):
    monkeypatch.setenv("IIA_ANCHOR_LEDGER", str(tmp_path / "ledger.jsonl"))
    root = tmp_path / "repo"
    return fx.build_repo(root, issue=False, anchor=False, version="481",
                         warning_variant=variant)


def _audit(monkeypatch, f):
    # 隔离与本任务无关的 v464+ 专题门禁；dates.subreports 与三面告警不受影响。
    monkeypatch.setattr(report_audit.C, "gate_version", lambda manifest: 463)
    report_delivery.build_manifest(f["root"], f["out"], day=fx.DAY)
    return report_audit.audit(f["root"], f["out"])


def _read_doc_scr(f):
    raw = f["html"].read_text(encoding="utf-8")
    m = re.search(r'(<script[^>]*id=["\']doc-scr["\'][^>]*>)(.*?)(</script>)', raw, re.S)
    assert m
    return raw, m, json.loads(m.group(2))


def _write_doc_scr(f, raw, m, scr):
    new = raw[:m.start(2)] + json.dumps(scr, ensure_ascii=False) + raw[m.end(2):]
    C.set_readonly(f["html"], False)
    f["html"].write_text(new, encoding="utf-8")


_WARN_DIV = re.compile(
    r"<div style='font-size:10px;color:#9a5b13;margin-top:3px;line-height:1\.4'>"
    r"⚠.*?</div>", re.S)


def _move_first_warning(f, target):
    raw, m, scr = _read_doc_scr(f)
    rows = list(re.finditer(
        r"<tr class='sel-row' data-code='([^']*)' data-rank='([^']*)'>.*?</tr>",
        scr, re.S))
    assert rows
    code = rows[0].group(1)
    group = [r for r in rows if r.group(1) == code][:3]
    assert len(group) == 3
    row0, row1 = group[0], group[1]
    mw = _WARN_DIV.search(row0.group(0))
    assert mw
    div = mw.group(0)
    row0_text = row0.group(0)
    new0 = row0_text[:mw.start()] + row0_text[mw.end():]
    edits = []
    if target == "second_row":
        new1 = row1.group(0).replace("<td>", "<td>" + div, 1)
        edits = [(row0.start(), row0.end(), new0),
                 (row1.start(), row1.end(), new1)]
    elif target == "plain_cell":
        new0 = new0.replace("<td>", "<td>" + div, 1)
        edits = [(row0.start(), row0.end(), new0)]
    else:
        raise AssertionError(target)
    for a, b, txt in sorted(edits, reverse=True):
        scr = scr[:a] + txt + scr[b:]
    _write_doc_scr(f, raw, m, scr)


@pytest.mark.parametrize("target", ["second_row", "plain_cell"])
def test_v485_warning_must_be_in_first_row_idxcell(tmp_path, monkeypatch, target):
    f = _new_repo(tmp_path, monkeypatch, variant="unproven")
    _move_first_warning(f, target)
    rep = _audit(monkeypatch, f)
    wc = next(c for c in rep["checks"]
              if c["id"] == "warnings.public_three_surfaces")
    assert wc["ok"] is False
    bad = " ".join(wc.get("bad") or [])
    assert "首行" in bad and "idxcell" in bad


@pytest.mark.parametrize(("surface", "token"), [
    ("parent", "conservative_data_end_by_area"),
    ("parent", "完整性"),
    ("screen_html", "raw_data_end_by_area"),
    ("screen_md", "data_end_by_area"),
    ("selected_csv", "data_end_max_by_area"),
])
def test_v485_public_internal_date_fields_are_rejected(surface, token):
    header = "A股（1）最新交易日 2026-12-29"
    stats_day = "全市场估值分布最新统计日：2026-12-29"
    parent = f"<html><body>{header}；{stats_day}</body></html>"
    screen_html = "<html><body>screen</body></html>"
    dist_html = "<html><body>distribution</body></html>"
    screen_md = header + "\n"
    dist_md = header + "\n" + stats_day + "\n"
    blobs = {
        "reports_screen/20261229/report.md": screen_md.encode("utf-8"),
        "reports_distribution/20261229/report.md": dist_md.encode("utf-8"),
    }
    artifacts = [
        {"role": "screen/report.md", "path": "reports_screen/20261229/report.md"},
        {"role": "distribution/report.md", "path": "reports_distribution/20261229/report.md"},
    ]
    if surface == "parent":
        parent = parent.replace("</body>", f"<!-- {token} --></body>")
    elif surface == "screen_html":
        screen_html += f"<div>{token}</div>"
    elif surface == "screen_md":
        blobs["reports_screen/20261229/report.md"] += f"\n{token}\n".encode("utf-8")
    elif surface == "selected_csv":
        blobs["reports_screen/20261229/selected.csv"] = (
            "列\n" + token + "\n").encode("utf-8")
        artifacts.append({
            "role": "screen/selected.csv",
            "path": "reports_screen/20261229/selected.csv",
        })
    else:
        raise AssertionError(surface)
    results = {"counts": {
        "latest_trading_day_by_area": {"cn": "2026-12-29"},
        "target_unconfirmed": [],
    }}
    dist_manifest = {
        "latest_trading_day_by_area": {"cn": "2026-12-29"},
        "target_unconfirmed": [], "date_mode": "latest",
        "latest_stats_day": "2026-12-29",
        "stats_day_by_metric": {"PE": "2026-12-29", "PB": "2026-12-29",
                                "PS": "2026-12-29"},
    }
    manifest = {"targets": {}, "artifacts": artifacts}
    issues = report_audit._date_consistency_issues(
        results, dist_manifest, {"screen": screen_html, "distribution": dist_html},
        parent, blobs, manifest)
    assert any(token in x and "内部日期字段/完整性字样" in x for x in issues), issues
