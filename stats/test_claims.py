# -*- coding: utf-8 -*-
"""v3.0 状态/claims 唯一映射与 HTML/CSV/Markdown 计数对账测试。"""
from __future__ import annotations

import copy
import csv
import io

import pytest

import claims


PARAMS = {
    "low_zone": 0.20,
    "zone_gate_low": 0.20,
    "zone_gate_high": 0.80,
    "max_quarters": 8,
    "current_window": 0.025,
    "etf_size_min_yi": 2.0,
    "etf_exchanges": ["sh", "sz"],
    "min_low_metrics": 2,
    "trade_cost": 0.001,
    "require_c5_fin_growth": True,
    "rule_version": "src-test",
}


def _results():
    rows = (
        [{"code": f"S{i}", "status": "selected"} for i in range(2)]
        + [{"code": f"R{i}", "status": "rejected"} for i in range(4)]
        + [{"code": "U0", "status": "unjudged"}]
    )
    return {
        "version": 439,
        "report_date": "2026-12-19",
        "build_id": "0123456789ab",
        "params": copy.deepcopy(PARAMS),
        "params_hash": "params-hash",
        "counts": {
            "total": 7,
            "selected": 2,
            "rejected": 4,
            "unjudged": 1,
            "judged": 6,
            "size_unknown": 0,
            "data_cutoff": "2026-12-18",
        },
        "rows": rows,
    }


def _claims():
    return claims.claims_from_results(
        _results(), version="v439", report_date="2026-12-19"
    )


def _csv_text(rows):
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["代码", "名称"])
    w.writerows(rows)
    return "\ufeff" + buf.getvalue()


def test_v3_unique_status_mapping_and_explanatory_only():
    assert claims.STATUS_LABELS == {
        "selected": "入选",
        "rejected": "否决",
        "unjudged": "资料不全",
    }
    assert claims.status_key_from_label("入选") == "selected"
    assert claims.status_key_from_label("可投候选") == "selected"
    assert claims.status_key_from_label("否决") == "rejected"
    assert claims.status_key_from_label("资料不全") == "unjudged"
    assert claims.status_key_from_label("未判定") is None
    assert claims.is_explanatory_only("未判定")
    assert not claims.is_explanatory_only("资料不全")
    assert "未判定" not in claims.STATUS_LABELS.values()
    with pytest.raises(KeyError):
        claims.status_label("size_unknown")


def test_claims_from_results_is_canonical_and_complete():
    result = _results()
    before = copy.deepcopy(result)
    c = claims.claims_from_results(result, "v439", "20261219")
    assert result == before, "生成 claims 不应修改传入的 results"
    assert c["schema"] == claims.CLAIMS_SCHEMA
    assert c["version"] == "439"
    assert c["build_id"] == "0123456789ab"
    assert c["report_date"] == "2026-12-19"
    assert c["data_cutoff"] == "2026-12-18"
    assert c["counts"] == {
        "total": 7,
        "selected": 2,
        "rejected": 4,
        "unjudged": 1,
        "judged": 6,
    }
    assert c["thresholds"] == {
        key: PARAMS[key] for key in claims.THRESHOLD_KEYS
    }
    assert c["tags"] == claims.STATUS_LABELS
    assert c["tag_aliases"]["selected"] == ["可投候选"]
    assert c["explanatory_only"] == ["未判定"]
    assert claims.claims_issues(c) == []
    claims.validate_claims(c)
    assert claims.claims_sha256(c) == claims.claims_sha256(copy.deepcopy(c))


def test_claims_reject_inconsistent_or_unsupported_results():
    bad = _results()
    bad["counts"]["selected"] = 3
    with pytest.raises(claims.ClaimsError, match="selected"):
        claims.claims_from_results(bad, version="439", report_date="2026-12-19")

    legacy = _results()
    legacy["counts"]["size_unknown"] = 1
    with pytest.raises(claims.ClaimsError, match="size_unknown"):
        claims.claims_from_results(legacy, version="439", report_date="2026-12-19")

    unknown = _results()
    unknown["rows"].append({"code": "OLD", "status": "size_unknown"})
    with pytest.raises(claims.ClaimsError, match="size_unknown"):
        claims.counts_from_results(unknown)

    miss = _results()
    miss.pop("version")
    with pytest.raises(claims.ClaimsError, match="version"):
        claims.claims_from_results(miss, report_date="2026-12-19")

    miss = _results()
    miss["counts"].pop("data_cutoff")
    with pytest.raises(claims.ClaimsError, match="data_cutoff"):
        claims.claims_from_results(miss, version="439", report_date="2026-12-19")


def test_claims_validation_rejects_forbidden_status_and_bad_counts():
    c = _claims()
    bad = copy.deepcopy(c)
    bad["tags"]["unjudged"] = "未判定"
    issues = claims.claims_issues(bad)
    assert any("tags.unjudged" in x for x in issues)
    with pytest.raises(claims.ClaimsError):
        claims.validate_claims(bad)

    bad = copy.deepcopy(c)
    bad["counts"]["total"] = 8
    assert any("counts.total" in x for x in claims.claims_issues(bad))
    bad = copy.deepcopy(c)
    del bad["thresholds"]["etf_size_min_yi"]
    assert any("etf_size_min_yi" in x for x in claims.claims_issues(bad))
    bad = copy.deepcopy(c)
    bad["report_date"] = "2026/12/19"
    assert any("report_date" in x for x in claims.claims_issues(bad))
    bad = copy.deepcopy(c)
    bad["tag_aliases"]["selected"] = 123
    bad["explanatory_only"] = 123
    assert claims.claims_issues(bad), "畸形可选字段也应返回 issue，不能抛 TypeError"


def test_html_data_claim_summary_roundtrip_and_tamper_detection():
    c = _claims()
    fragment = claims.render_claim_summary_html(c)
    assert 'data-claim="counts.total"' in fragment
    assert 'data-claim-value="7"' in fragment
    extracted = claims.extract_html_claims(fragment)
    assert extracted["counts.total"] == "7"
    assert extracted["counts.selected"] == "2"
    assert extracted["counts.rejected"] == "4"
    assert extracted["counts.unjudged"] == "1"
    assert extracted["counts.judged"] == "6"
    assert claims.reconcile_html_claims(fragment, c) == []
    assert claims.reconcile_surfaces(c, html_text=fragment) == []

    # 原始 span 只带可见中文标签、没有 data-claim-value 也能读取。
    loose = (
        '<span data-claim="counts.total">总数 7</span>'
        '<span data-claim="counts.selected">入选 2</span>'
        '<span data-claim="counts.rejected">否决 4</span>'
        '<span data-claim="counts.unjudged">资料不全 1</span>'
    )
    assert claims.extract_html_claims(loose)["counts.total"] == "7"
    assert claims.reconcile_html_claims(loose, c) == []
    nested = (
        '<span data-claim="counts.total">总数 <b>7</b></span>'
        '<span data-claim="counts.selected"><span>入选</span> 2</span>'
        '<span data-claim="counts.rejected">否决 4</span>'
        '<span data-claim="counts.unjudged">资料不全 1</span>'
    )
    assert claims.reconcile_html_claims(nested, c) == []

    # 改值/删标记/可见文本与属性不一致都必须被发现。
    tampered = fragment.replace(
        'data-claim="counts.selected" data-claim-value="2">2<',
        'data-claim="counts.selected" data-claim-value="5">5<',
    )
    assert any("selected" in x for x in claims.reconcile_html_claims(tampered, c))
    missing = fragment.replace('data-claim="counts.unjudged"', 'data-other="x"')
    assert any("unjudged" in x for x in claims.reconcile_html_claims(missing, c))
    inconsistent = (
        '<span data-claim="counts.total" data-claim-value="99">7</span>'
    )
    assert claims.reconcile_html_claims(inconsistent, c), "attr 与可见值不一致应失败"

    duplicate = (
        '<span data-claim="counts.total">7</span>'
        '<span data-claim="counts.total">8</span>'
    )
    with pytest.raises(claims.ClaimsError):
        claims.extract_html_claims(duplicate)


def test_csv_counts_bom_header_quoted_newline_and_mismatch():
    c = _claims()
    texts = {
        "selected.csv": _csv_text([["A", "one"], ["B", "two"]]),
        "rejected.csv": _csv_text([["R1", "x"], ["R2", "x"], ["R3", "x"], ["R4", "x"]]),
        "unjudged.csv": _csv_text([["U1", "line1\nline2"]]),
    }
    assert claims.reconcile_csv_counts(c, texts) == []
    # 状态键和主标签也可作为输入键。
    by_status = {
        "selected": texts["selected.csv"],
        "否决": texts["rejected.csv"],
        "unjudged": texts["unjudged.csv"],
    }
    assert claims.reconcile_csv_counts(c, by_status) == []

    extra = dict(texts)
    extra["selected.csv"] = _csv_text([["A", "1"], ["B", "2"], ["C", "3"]])
    issues = claims.reconcile_csv_counts(c, extra)
    assert any("selected.csv" in x and "3" in x for x in issues)

    missing = {"selected.csv": texts["selected.csv"]}
    issues = claims.reconcile_csv_counts(c, missing)
    assert sum("缺少" in x for x in issues) == 2


def test_markdown_summary_render_parse_legacy_compat_and_mismatch():
    c = _claims()
    line = claims.render_markdown_summary(c)
    assert "入选 2" in line and "否决 4" in line and "资料不全 1" in line
    assert "未判定" not in line
    assert claims.parse_markdown_counts(line) == c["counts"]
    assert claims.reconcile_markdown_counts(line, c) == []

    legacy = (
        "# 选指报告\n\n"
        "- 本次 7 只：判定 6（可投候选 2 / 否决 4）、资料不全 1"
        "（其中规模未核实 0）。\n"
    )
    assert claims.reconcile_markdown_counts(legacy, c) == []
    bad = line.replace("入选 2", "入选 3")
    assert any("selected" in x for x in claims.reconcile_markdown_counts(bad, c))
    with pytest.raises(claims.ClaimsError, match="未找到"):
        claims.parse_markdown_counts("本次 7 只：未判定 1。")

    conflicting = line + "\n" + line.replace("入选 2", "入选 1")
    with pytest.raises(claims.ClaimsError, match="冲突"):
        claims.parse_markdown_counts(conflicting)


def test_reconcile_surfaces_and_require_consistent():
    c = _claims()
    html_text = claims.render_claim_summary_html(c)
    md = claims.render_markdown_summary(c)
    csv_texts = {
        "selected": _csv_text([["A", "1"], ["B", "2"]]),
        "rejected": _csv_text([["R1", "x"], ["R2", "x"], ["R3", "x"], ["R4", "x"]]),
        "unjudged": _csv_text([["U1", "x"]]),
    }
    assert claims.reconcile_surfaces(
        c, html_text=html_text, markdown=md, csv_texts=csv_texts
    ) == []
    claims.require_consistent([])
    with pytest.raises(claims.ClaimsConsistencyError) as excinfo:
        claims.require_consistent(
            claims.reconcile_surfaces(
                c, markdown=md.replace("入选 2", "入选 3"), csv_texts=csv_texts
            )
        )
    assert "selected" in str(excinfo.value)
