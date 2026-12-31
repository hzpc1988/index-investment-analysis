# -*- coding: utf-8 -*-
"""v470 lifecycle/raw/display 修复回归：链接拒删、清理信任、完整显示绑定。"""
from __future__ import annotations

import copy
import json
import os
import pathlib
import subprocess

import pytest

import hygiene
import iia_cleanup
import number_display as ND
import report_verify
import single_delivery as SD


def _mk(root, area, code, day, *, sealed=True):
    d = root / "reports_single" / area / code / day
    d.mkdir(parents=True, exist_ok=True)
    (d / "keep.txt").write_text("keep", encoding="utf-8")
    if sealed:
        (d / "seal.json").write_text("{}", encoding="utf-8")
    return d


def _vd(day, *, ok=True, drift=False, astate="anchored"):
    return {
        "ok": ok, "integrity_ok": ok, "version_drift_only": drift,
        "content_integrity_ok": ok or drift, "anchor_state": astate,
        "delivery_state": (("sealed_anchored" if astate == "anchored" else "sealed_unanchored")
                           if ok else "invalid"),
        "report_date": day,
    }


def _hd(h=None):
    if h is not None:
        return {
            "cleanup_allowed": h.cleanup_allowed, "cleanup_blockers": h.cleanup_blockers,
            "latest_group": h.latest_group, "complete_groups": h.complete_groups,
            "old_groups": h.old_groups, "obsolete_groups": h.obsolete_groups,
            "single_groups": h.single_groups, "single_latest": h.single_latest,
            "single_obsolete_groups": h.single_obsolete_groups,
            "legacy_groups": h.legacy_groups, "warnings": h.warnings, "errors": h.errors,
        }
    return {}


def _make_dir_link(link: pathlib.Path, target: pathlib.Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=True)
        return
    except OSError:
        if os.name != "nt":
            raise
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                   check=True, capture_output=True, text=True)


def _unlink_dir_link(link: pathlib.Path) -> None:
    if not os.path.lexists(link):
        return
    if os.name == "nt":
        try:
            os.rmdir(link)
            return
        except OSError:
            pass
    try:
        os.unlink(link)
    except OSError:
        pass


def test_v47x_junction_cannot_delete_latest_or_enter_obsolete(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    real = _mk(root, "cn", "000300", "20261221")
    link = real.parent / "20261220"
    _make_dir_link(link, real)
    try:
        monkeypatch.setattr(report_verify, "verify_single_report_light",
                            lambda _root, out, **k: _vd(pathlib.Path(out).resolve().name))
        monkeypatch.setattr(iia_cleanup, "_run_official", lambda repo, args: (0, "stub"))
        h = hygiene.check(root, quiet=True)
        assert h.cleanup_allowed is False
        assert "single:cn/000300/20261220:link" in h.cleanup_blockers
        assert "cn/000300/20261220" not in h.single_groups
        assert h.single_obsolete_groups == []
        assert iia_cleanup._single_target_checked(root, "cn/000300/20261220")[0] is None
        assert "链接" in iia_cleanup._single_target_checked(root, "cn/000300/20261220")[1]

        actions, _failures, *_ = iia_cleanup._collect(root, _hd(h), True, False)
        assert (real / "keep.txt").is_file()
        assert not any("单指数" in str(a[0]) for a in actions)
    finally:
        _unlink_dir_link(link)


def test_v47x_nested_link_inside_day_is_fail_closed(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    day = _mk(root, "cn", "000300", "20261221", sealed=False)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.txt").write_text("x", encoding="utf-8")
    link = day / "linked-dir"
    _make_dir_link(link, outside)
    try:
        monkeypatch.setattr(report_verify, "verify_single_report_light",
                            lambda *a, **k: {"ok": True})
        h = hygiene.check(root, quiet=True)
        assert h.cleanup_allowed is False
        assert "single:cn/000300/20261221:link" in h.cleanup_blockers
        assert h.single_groups == []
    finally:
        _unlink_dir_link(link)


def test_v47x_hygiene_json_contract_requires_new_fields(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    base = {
        "latest_group": "", "complete_groups": [], "old_groups": [],
        "warnings": [], "errors": [],
        "single_groups": [], "single_latest": {}, "single_obsolete_groups": [],
        "cleanup_allowed": True, "cleanup_blockers": [],
    }
    monkeypatch.setattr(iia_cleanup, "_run_official",
                        lambda repo, args: (0, json.dumps(base, ensure_ascii=False)))
    assert iia_cleanup._hygiene(root)[0] is not None
    for key in ("cleanup_allowed", "single_groups", "single_latest",
                "single_obsolete_groups", "cleanup_blockers"):
        bad = copy.deepcopy(base)
        bad.pop(key)
        monkeypatch.setattr(iia_cleanup, "_run_official",
                            lambda repo, args, _bad=bad: (0, json.dumps(_bad, ensure_ascii=False)))
        data, err = iia_cleanup._hygiene(root)
        assert data is None and err, key
    bad = {**base, "cleanup_allowed": "true"}
    monkeypatch.setattr(iia_cleanup, "_run_official",
                        lambda repo, args: (0, json.dumps(bad, ensure_ascii=False)))
    assert iia_cleanup._hygiene(root)[0] is None
    bad2 = {**base, "cleanup_blockers": ["single:boom"]}
    monkeypatch.setattr(iia_cleanup, "_run_official",
                        lambda repo, args: (0, json.dumps(bad2, ensure_ascii=False)))
    assert iia_cleanup._hygiene(root)[0] is None


def test_v47x_blocked_cleanup_deletes_no_group_at_all(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    old_atlas = root / "reports_atlas" / "20261220"
    old_atlas.mkdir(parents=True)
    (old_atlas / "keep.html").write_text("old", encoding="utf-8")
    old_single = _mk(root, "cn", "000300", "20261218")
    latest_single = _mk(root, "cn", "000300", "20261221")
    hd = {
        "cleanup_allowed": False,
        "cleanup_blockers": ["single:cn/000300/20261219:anchor_mismatch"],
        "latest_group": "20261221", "complete_groups": ["20261221"],
        "old_groups": ["20261220"], "obsolete_groups": ["20261220"],
        "single_groups": ["cn/000300/20261218", "cn/000300/20261221"],
        "single_latest": {"cn/000300": "20261221"},
        "single_obsolete_groups": ["cn/000300/20261218"],
        "legacy_groups": [], "warnings": [], "errors": [],
    }
    monkeypatch.setattr(iia_cleanup, "_run_official", lambda repo, args: (0, "stub"))
    actions, failures, *_ = iia_cleanup._collect(root, hd, True, False)
    assert old_atlas.is_dir() and old_single.is_dir() and latest_single.is_dir()
    assert not any(a[1].startswith("reports_") for a in actions)
    assert any("清理已阻止" in f for f in failures)


def test_v47x_forged_json_missing_cleanup_allowed_deletes_nothing(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    old_atlas = root / "reports_atlas" / "20261220"
    old_atlas.mkdir(parents=True)
    (old_atlas / "keep.html").write_text("old", encoding="utf-8")
    single = _mk(root, "cn", "000300", "20261221")
    forged = {
        "latest_group": "20261221", "complete_groups": ["20261221"],
        "old_groups": ["20261220"], "obsolete_groups": ["20261220"],
        "single_groups": ["cn/000300/20261221"],
        "single_latest": {"cn/000300": "20261221"},
        "single_obsolete_groups": ["cn/000300/20261221"],
        "warnings": [], "errors": [],
    }  # 故意缺 cleanup_allowed / cleanup_blockers
    monkeypatch.setattr(iia_cleanup, "_run_official",
                        lambda repo, args: (0, json.dumps(forged, ensure_ascii=False)))
    hd, err = iia_cleanup._hygiene(root)
    assert hd is None and "hygiene JSON" in err
    actions, failures, *_ = iia_cleanup._collect(root, hd, True, False)
    assert old_atlas.is_dir() and single.is_dir()
    assert not any(a[1].startswith("reports_") for a in actions)


def test_v47x_cleanup_revalidates_and_forged_latest_candidate_rejected(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    old = _mk(root, "cn", "000300", "20261218")
    new = _mk(root, "cn", "000300", "20261219")
    monkeypatch.setattr(report_verify, "verify_single_report_light",
                        lambda _root, out, **k: _vd(pathlib.Path(out).resolve().name))
    monkeypatch.setattr(iia_cleanup, "_run_official", lambda repo, args: (0, "stub"))
    good = {
        "cleanup_allowed": True, "cleanup_blockers": [],
        "latest_group": "", "complete_groups": [], "old_groups": [], "obsolete_groups": [],
        "single_groups": ["cn/000300/20261218", "cn/000300/20261219"],
        "single_latest": {"cn/000300": "20261219"},
        "single_obsolete_groups": ["cn/000300/20261218"],
        "legacy_groups": [], "warnings": [], "errors": [],
    }
    actions, failures, *_ = iia_cleanup._collect(root, good, True, False)
    assert not old.exists() and new.exists()
    assert any(a[1] == "reports_single/cn/000300/20261218" for a in actions)
    assert failures == []

    old.mkdir(parents=True)
    (old / "seal.json").write_text("{}", encoding="utf-8")
    forged = {**good, "single_obsolete_groups": ["cn/000300/20261219"]}
    actions2, failures2, *_ = iia_cleanup._collect(root, forged, True, False)
    assert new.exists() and old.exists()
    assert not any("单指数" in str(a[0]) for a in actions2)
    assert any("不是早于最新" in f for f in failures2)


def test_v47x_display_binding_compares_full_manifest_and_default_stays_table_only():
    html = ("<html><body><table><tr><th>PE分位</th></tr><tr><td>0.0%</td></tr></table>"
            "<p>裸数字 42</p></body></html>")
    old = ND.manifest_html(html, "功能三", "x.html", strict_text=False)
    assert old["scan_mode"] == ND.SCAN_MODE_TABLE
    assert old["text_numbers"] == [] and old["ambiguous"] == 0

    strict = ND.manifest_html(html, "功能三", "x.html", strict_text=True)
    assert strict["ambiguous"] == 1 and strict["text_numbers"][0]["raw"] == "42"
    moved = copy.deepcopy(strict)
    moved["generated_at"] = "another-time"
    assert ND.binding_errors(strict, moved) == []
    assert ND.same_display_binding(strict, moved) is True

    for field, value in (("cells", copy.deepcopy(strict["cells"])),
                         ("ambiguous_items", []),
                         ("text_numbers", []),
                         ("scan_mode", ND.SCAN_MODE_TABLE)):
        other = copy.deepcopy(strict)
        if field == "cells":
            value[0]["raw"] = "tampered"
        other[field] = value
        errs = ND.binding_errors(strict, other)
        assert field in errs, (field, errs)
    legacy = copy.deepcopy(old)
    legacy.pop("scan_mode")
    legacy.pop("text_numbers")
    assert ND.binding_errors(legacy, old) == []


def test_v47x_display_strict_text_context_classification():
    html = (
        "<html><head><title>沪深300</title></head><body>"
        "<h1>沪深300 000300 指数投资分析</h1><h3>2.1 统计</h3>"
        "<table><tr><th>PE分位</th></tr><tr><td>0.0%</td></tr></table>"
        "<summary>低区4 档持有期10 段行情样本 1153–1206 天</summary>"
        "<p>2005年4月8日发布，沪深300指数，PE=13.18，点位 3990.70，"
        "区间 12.85–24.11 倍，空仓 768 / 5273 个交易日。</p>"
        "<div>PE 平均绝对贡献幅度 17.0，相关系数 0.68。</div>"
        "</body></html>"
    )
    m = ND.manifest_html(html, "功能三", "x.html", strict_text=True)
    assert m["ambiguous"] == 0, m["ambiguous_items"][:10]
    by_raw = {}
    for x in m["text_numbers"]:
        by_raw.setdefault(x["raw"], x)
    assert by_raw["4"]["kind"] == "count" and by_raw["4"]["unit"] == "档"
    assert by_raw["13.18"]["unit"] == "倍"
    assert by_raw["3990.70"]["unit"] == "点"
    assert by_raw["12.85"]["unit"] == "倍"
    assert by_raw["768"]["unit"] == "个"
    assert by_raw["17.0"]["unit"] == "百分点"
    assert by_raw["0.68"]["kind"] == "dimensionless"
    assert not any(x["raw"] in ("2005", "300") for x in m["text_numbers"])


def test_v47x_display_correlation_interval_bounds_are_dimensionless():
    html = (
        "<html><body><table><tr><th>PE分位</th></tr><tr><td>12.3%</td></tr></table>"
        "<p>再对 r 作 Fisher 变换取区间并映回 [-1, 1]。这是启发式参考区间，不作统计推断。"
        "这里的自相关指标准化乘积序列自身的滞后相关，不是持有期收益样本之间的自相关；"
        "区间跨 0 仅表示未显示稳定方向。</p>"
        "<p>普通阈值 2 未标单位。</p></body></html>"
    )
    m = ND.manifest_html(html, "功能三", "x.html", strict_text=True)
    by_raw = {}
    for x in m["text_numbers"]:
        by_raw.setdefault(x["raw"], []).append(x)
    for raw in ("-1,", "1", "0"):
        assert raw in by_raw, (raw, m["text_numbers"])
        assert all(x["kind"] == "dimensionless" and x["problem"] is None for x in by_raw[raw])
    # 规则只限相关系数区间语句：无关的普通裸数字仍保持 ambiguous。
    assert [x["raw"] for x in m["ambiguous_items"]] == ["2"]
    assert m["ambiguous"] == 1


def test_v47x_real_display_rescan_keeps_zero_ambiguous():
    root = pathlib.Path(__file__).resolve().parents[1]
    out = root / "reports_single" / "cn" / "000300" / "20261218"
    htmls = list(out.glob("*分析报告*.html"))
    if not htmls:
        pytest.skip("real single report HTML not present")
    html = htmls[0]
    m = ND.manifest_html(html.read_text(encoding="utf-8"), "功能三", html.name)
    assert m["ambiguous"] == 0, m["ambiguous_items"][:5]
    assert m["scan_mode"] == ND.SCAN_MODE_TABLE and m["text_numbers"] == []
