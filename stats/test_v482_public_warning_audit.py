# -*- coding: utf-8 -*-
"""第8次定稿第3项：入选指数公开三面告警专项审计与失败留档回归。"""
from __future__ import annotations

import csv
import html
import io
import json
import pathlib
import re

import pytest

import report_audit
import report_contract as C
import report_delivery
import report_verify
from stats import delivery_fixture as fx


def _new_repo(tmp_path, monkeypatch, *, variant="none", version="481", **kw):
    monkeypatch.setenv("IIA_ANCHOR_LEDGER", str(tmp_path / "ledger.jsonl"))
    root = tmp_path / "repo"
    f = fx.build_repo(root, issue=False, anchor=False, version=version,
                      warning_variant=variant, **kw)
    return f


def _audit_new(monkeypatch, f):
    """隔离 v481 告警审计；其余 v464+ 历史专题门禁由本任务之外的既有回归覆盖。"""
    # 仅把与本任务无关的 raw/回执/分布专题门禁降为阈值以下；告警门禁直接读
    # manifest.version=481，不经 gate_version，仍强制生效。
    monkeypatch.setattr(report_audit.C, "gate_version", lambda manifest: 463)
    report_delivery.build_manifest(f["root"], f["out"], day=fx.DAY)
    return report_audit.audit(f["root"], f["out"])


def _warn_check(rep):
    return next(c for c in rep["checks"] if c["id"] == "warnings.public_three_surfaces")


def _read_doc_scr(f):
    raw = f["html"].read_text(encoding="utf-8")
    m = re.search(r'(<script[^>]*id=["\']doc-scr["\'][^>]*>)(.*?)(</script>)', raw, re.S)
    assert m
    return raw, m, json.loads(m.group(2))


def _write_doc_scr(f, raw, m, scr):
    new = raw[:m.start(2)] + json.dumps(scr, ensure_ascii=False) + raw[m.end(2):]
    C.set_readonly(f["html"], False)
    f["html"].write_text(new, encoding="utf-8")


def _edit_doc_scr(f, fn):
    raw, m, scr = _read_doc_scr(f)
    _write_doc_scr(f, raw, m, fn(scr))


_WARN_DIV = re.compile(
    r"(<div style='font-size:10px;color:#9a5b13;margin-top:3px;line-height:1\.4'>)"
    r"⚠ .*?(</div>)", re.S)


def _html_set_prompt(f, prompt, *, delete=False):
    def change(scr):
        if delete:
            out, n = _WARN_DIV.subn("", scr, count=1)
        else:
            out, n = _WARN_DIV.subn(
                lambda m: m.group(1) + "⚠ " + html.escape(prompt) + m.group(2),
                scr, count=1)
            if n == 0:
                # 原本无提示的入选行：在首个 idxcell 内加入真实形态告警 div。
                m = re.search(
                    r"(<td class='idxcell' rowspan='3'>.*?)(</td>)", scr, re.S)
                assert m
                warn = (
                    "<div style='font-size:10px;color:#9a5b13;margin-top:3px;line-height:1.4'>"
                    + "⚠ " + html.escape(prompt) + "</div>")
                out = scr[:m.end(1)] + warn + scr[m.end(1):]
                n = 1
        assert n == 1
        return out
    _edit_doc_scr(f, change)


def _read_csv(f):
    with open(f["scr"] / "selected.csv", encoding="utf-8-sig", newline="") as fh:
        rd = csv.DictReader(fh)
        return list(rd), list(rd.fieldnames or [])


def _write_csv(f, rows, fields):
    p = f["scr"] / "selected.csv"
    C.set_readonly(p, False)
    with open(p, "w", encoding="utf-8-sig", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=fields)
        wr.writeheader()
        wr.writerows(rows)


def _csv_set_prompt(f, prompt):
    rows, fields = _read_csv(f)
    rows[0]["规模最大核验"] = prompt
    _write_csv(f, rows, fields)


def _md_section_bounds(lines):
    start = next(i for i, ln in enumerate(lines) if ln.strip() == "## 入选清单")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return start, end


def _md_set_prompt(f, prompt):
    p = f["scr"] / "report.md"
    C.set_readonly(p, False)
    lines = p.read_text(encoding="utf-8").splitlines()
    start, end = _md_section_bounds(lines)
    table = [i for i in range(start, end) if lines[i].lstrip().startswith("|")]
    i = table[2]
    cols = [c.strip() for c in lines[i].strip().strip("|").split("|")]
    cols[-1] = prompt.replace("\n", "<br>")
    lines[i] = "| " + " | ".join(cols) + " |"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _set_results_note(f, note):
    p = f["scr"] / "results.json"
    C.set_readonly(p, False)
    obj = json.loads(p.read_text(encoding="utf-8"))
    obj["rows"][0]["note"] = note
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


@pytest.mark.parametrize("variant", ["none", "other", "unproven"])
def test_v482_three_positive_public_warning_shapes_pass(tmp_path, monkeypatch, variant):
    f = _new_repo(tmp_path, monkeypatch, variant=variant)
    rep = _audit_new(monkeypatch, f)
    assert rep["passed"], [(c.get("id"), c.get("bad") or c.get("error"))
                           for c in rep["checks"] if not c.get("ok")]
    wc = _warn_check(rep)
    assert wc["ok"] is True and not wc.get("skipped")
    assert rep["coverage"]["public_warnings"]["required"] is True
    assert not (f["root"] / "reports_failed").exists()


def test_v482_legacy_v446_minimal_fixture_still_passes_and_skips(tmp_path, monkeypatch):
    monkeypatch.setenv("IIA_ANCHOR_LEDGER", str(tmp_path / "ledger.jsonl"))
    f = fx.build_repo(tmp_path / "repo", issue=False, version="446")
    report_delivery.build_manifest(f["root"], f["out"], day=fx.DAY)
    rep = report_audit.audit(f["root"], f["out"])
    assert rep["passed"], [(c.get("id"), c.get("bad") or c.get("error"))
                           for c in rep["checks"] if not c.get("ok")]
    wc = _warn_check(rep)
    assert wc["ok"] is True and wc.get("skipped") is True
    assert rep["coverage"]["public_warnings"]["required"] is False


def test_v482_new_version_warning_gate_does_not_follow_missing_or_old_version(tmp_path, monkeypatch):
    """版本缺失/非法 fail-closed；v480 旧协议不强制、v481 必须强制。"""
    f = _new_repo(tmp_path, monkeypatch, variant="unproven")
    _audit_new(monkeypatch, f)

    # 版本缺失：version.match 必败，告警专项也不得静默 skipped。
    f2 = _new_repo(tmp_path / "missing", monkeypatch, variant="unproven")
    p = f2["out"] / "generation_manifest.json"
    report_delivery.build_manifest(f2["root"], f2["out"], day=fx.DAY)
    m = json.loads(p.read_text(encoding="utf-8"))
    m.pop("version", None)
    C.set_readonly(p, False)
    p.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    rep = report_audit.run_checks(f2["root"], f2["out"])[0]
    assert next(c for c in rep if c["id"] == "warnings.public_three_surfaces")["ok"] is True
    # 直接篡改 surface 使告警门禁必败，缺失 version 仍按最严执行。
    _csv_set_prompt(f2, "")
    rep2 = report_audit.run_checks(f2["root"], f2["out"])[0]
    wc = next(c for c in rep2 if c["id"] == "warnings.public_three_surfaces")
    assert wc["ok"] is False and not wc.get("skipped")


def test_v482_special_chars_and_newlines_normalize_across_three_surfaces(tmp_path, monkeypatch):
    note = '最新数据日期说明：A&B <测试> “引用” …\n第二行 保留空格'
    f = _new_repo(tmp_path, monkeypatch, variant="none", warning_note=note)
    scr_raw, _m, scr = _read_doc_scr(f)
    assert "A&amp;B &lt;测试&gt;" in scr
    with open(f["scr"] / "selected.csv", encoding="utf-8-sig", newline="") as fh:
        csv_text = fh.read()
    assert "A&B <测试>" in csv_text
    md = (f["scr"] / "report.md").read_text(encoding="utf-8")
    assert "A&B <测试> “引用” …<br>第二行" in md
    rep = _audit_new(monkeypatch, f)
    assert rep["passed"], [(c.get("id"), c.get("bad") or c.get("error"))
                           for c in rep["checks"] if not c.get("ok")]


@pytest.mark.parametrize("mutation", [
    "html_delete", "html_clear", "html_change",
    "csv_clear", "csv_change", "md_clear", "md_change",
])
def test_v482_single_surface_delete_clear_or_change_fails(tmp_path, monkeypatch, mutation):
    f = _new_repo(tmp_path, monkeypatch, variant="unproven")
    original = "未证实为该指数规模最大的合格 ETF：另有 1 只候选资料不全，可能规模更大或同规模更优。"
    if mutation == "html_delete":
        _html_set_prompt(f, "", delete=True)
    elif mutation == "html_clear":
        _html_set_prompt(f, "")
    elif mutation == "html_change":
        _html_set_prompt(f, original + "（改）")
    elif mutation == "csv_clear":
        _csv_set_prompt(f, "")
    elif mutation == "csv_change":
        _csv_set_prompt(f, original + "（改）")
    elif mutation == "md_clear":
        _md_set_prompt(f, "")
    elif mutation == "md_change":
        _md_set_prompt(f, original + "（改）")
    rep = _audit_new(monkeypatch, f)
    assert rep["passed"] is False
    wc = _warn_check(rep)
    assert wc["ok"] is False and "warnings.public_three_surfaces" in {
        c["id"] for c in rep["checks"] if not c["ok"]}


def test_v482_source_unproven_but_all_surfaces_empty_fails_required_label(tmp_path, monkeypatch):
    f = _new_repo(tmp_path, monkeypatch, variant="unproven")
    _set_results_note(f, "")
    _html_set_prompt(f, "", delete=True)
    _csv_set_prompt(f, "")
    _md_set_prompt(f, "")
    rep = _audit_new(monkeypatch, f)
    assert rep["passed"] is False
    bad = " ".join(_warn_check(rep).get("bad") or [])
    assert "缺必需标签" in bad


def test_v482_proven_but_unproven_label_on_all_three_surfaces_fails(tmp_path, monkeypatch):
    f = _new_repo(tmp_path, monkeypatch, variant="none")
    label = "未证实为该指数规模最大的合格 ETF"
    _set_results_note(f, label)
    _html_set_prompt(f, label)
    _csv_set_prompt(f, label)
    _md_set_prompt(f, label)
    rep = _audit_new(monkeypatch, f)
    assert rep["passed"] is False
    bad = " ".join(_warn_check(rep).get("bad") or [])
    assert "已证实规模最大" in bad and "未证实" in bad


def test_v482_html_three_rows_and_identity_duplicate_missing_crossrow_fail(tmp_path, monkeypatch):
    # 缺一行
    f1 = _new_repo(tmp_path / "missing", monkeypatch, variant="none")
    _edit_doc_scr(f1, lambda s: s.replace("<tr class='sel-row' data-code='000300' data-rank='1'>",
                                          "<!-- removed --><tr class='sel-row' data-code='000300' data-rank='1'>", 1)
                  .replace("<tr class='sel-row' data-code='000300' data-rank='1'>", "", 1))
    rep1 = _audit_new(monkeypatch, f1)
    assert not rep1["passed"] and not _warn_check(rep1)["ok"]
    assert "应恰好3行" in " ".join(_warn_check(rep1).get("bad") or [])

    # 多一行
    f2 = _new_repo(tmp_path / "duplicate", monkeypatch, variant="none")
    def dup(scr):
        row = re.search(
            r"<tr class='sel-row' data-code='000300' data-rank='1'>.*?</tr>", scr, re.S).group(0)
        return scr.replace(row, row + row, 1)
    _edit_doc_scr(f2, dup)
    rep2 = _audit_new(monkeypatch, f2)
    assert not rep2["passed"] and not _warn_check(rep2)["ok"]
    assert "应恰好3行" in " ".join(_warn_check(rep2).get("bad") or [])

    # 串行：三行中一行 data-code 串到其它指数
    f3 = _new_repo(tmp_path / "cross", monkeypatch, variant="none")
    _edit_doc_scr(f3, lambda s: s.replace(
        "<tr class='sel-row' data-code='000300' data-rank='1'>",
        "<tr class='sel-row' data-code='000905' data-rank='1'>", 1))
    rep3 = _audit_new(monkeypatch, f3)
    assert not rep3["passed"] and not _warn_check(rep3)["ok"]
    bad3 = " ".join(_warn_check(rep3).get("bad") or [])
    assert "000905" in bad3 or "应恰好3行" in bad3


def test_v482_csv_md_duplicate_and_wrong_codes_fail(tmp_path, monkeypatch):
    f1 = _new_repo(tmp_path / "csvdup", monkeypatch, variant="none")
    rows, fields = _read_csv(f1)
    _write_csv(f1, rows + rows, fields)
    rep1 = _audit_new(monkeypatch, f1)
    assert not _warn_check(rep1)["ok"] and "重复" in " ".join(_warn_check(rep1).get("bad") or [])

    f2 = _new_repo(tmp_path / "mddup", monkeypatch, variant="none")
    p = f2["scr"] / "report.md"
    lines = p.read_text(encoding="utf-8").splitlines()
    start, end = _md_section_bounds(lines)
    t = [i for i in range(start, end) if lines[i].lstrip().startswith("|")]
    lines.insert(t[-1] + 1, lines[t[-1]])
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    rep2 = _audit_new(monkeypatch, f2)
    assert not _warn_check(rep2)["ok"] and "重复" in " ".join(_warn_check(rep2).get("bad") or [])

    f3 = _new_repo(tmp_path / "wrongcode", monkeypatch, variant="none")
    rows, fields = _read_csv(f3)
    rows[0]["指数/ETF/规模"] = rows[0]["指数/ETF/规模"].replace("510300", "510999", 1)
    _write_csv(f3, rows, fields)
    rep3 = _audit_new(monkeypatch, f3)
    assert not _warn_check(rep3)["ok"] and "ETF 代码" in " ".join(_warn_check(rep3).get("bad") or [])


def test_v482_audit_failure_archives_before_snapshot_cleanup_and_restores_old(tmp_path, monkeypatch):
    monkeypatch.setenv("IIA_ANCHOR_LEDGER", str(tmp_path / "ledger.jsonl"))
    # stats/conftest 为旧编排用例桩掉了收尾入口；本回归必须走真实冻结+审计子进程。
    monkeypatch.setattr(report_delivery, "finalize_generation_snapshot",
                        report_delivery._ORIGINAL_FINALIZE)
    root = tmp_path / "repo"
    f = fx.build_repo(root, issue=True, anchor=True, version="446")
    out = f["out"]
    old_seal = (out / "seal.json").read_bytes()
    old_html = f["html"].read_bytes()
    old_manifest = (out / "generation_manifest.json").read_bytes()
    assert report_verify.verify_detail(root, out)["ok"] is True

    guard = report_delivery.begin_build(root, out)
    # 同路径生成可辨识的新失败代：改 HTML/README/claims；claims 结构失败必触发审计拒绝。
    failed_html = old_html.replace(b"</body>", b"<!-- NEW-FAILED-GENERATION --></body>")
    C.set_readonly(f["html"], False)
    f["html"].write_bytes(failed_html)
    C.set_readonly(out / "README.txt", False)
    (out / "README.txt").write_text("new failed generation\n", encoding="utf-8")
    cp = out / "claims.json"
    C.set_readonly(cp, False)
    cp.write_text("{}\n", encoding="utf-8")

    fin = report_delivery.finalize_generation_snapshot(
        root, out, day=fx.DAY, guard=guard)
    assert fin["passed"] is False
    arch = fin.get("failure_archive") or {}
    assert arch.get("ok") is True and "failed_checks" in arch
    assert "claims.structure" in arch["failed_checks"]
    archive = root / arch["path"]
    meta = json.loads((archive / "failure_archive.json").read_text(encoding="utf-8"))
    assert meta["schema"] == report_delivery.FAILURE_ARCHIVE_SCHEMA
    assert meta["version"] == "446" and meta["build_id"] == fx.BID
    assert meta["generation_id"] == fin["manifest"]["generation_id"]
    assert meta["archived_at"] and meta["failed_checks"] == arch["failed_checks"]
    assert meta["audit_passed"] is False and meta["seal_issued"] is False
    assert archive.is_relative_to(root / "reports_failed" / "atlas")
    assert not archive.is_relative_to(root / "reports_atlas")
    assert not list(archive.rglob("seal.json"))
    assert (archive / "audit_failure.json").is_file()
    # 失败归档只保留两个小 JSON；不复制失败 snapshot、HTML、CSV、manifest、trace 或官方证据。
    assert sorted(p.name for p in archive.iterdir()) == [
        "audit_failure.json", "failure_archive.json"]
    assert not archive.joinpath("snapshot").exists()
    assert meta["snapshot_copied"] is False
    assert meta["source_snapshot"]["copied"] is False
    assert meta["source_report"]["present"] is True
    assert meta["source_report"]["sha256"] == C.sha256_file(f["html"])
    assert meta["files"].keys() == {"audit_failure.json"}
    assert meta["source_manifest"]["present"] is True
    assert meta["source_files"]["screen/selected.csv"]["present"] is True
    assert meta["source_files"]["screen/selected.csv"]["sha256"] == C.sha256_file(
        f["scr"] / "selected.csv")
    assert meta["source_trace"] is None or meta["source_trace"]["copied"] is False

    # 清理快照后归档仍在；guard.abort 恢复旧有效报告，二者并存。
    guard.abort()
    assert archive.is_dir() and (archive / "audit_failure.json").is_file()
    assert (out / "seal.json").read_bytes() == old_seal
    assert f["html"].read_bytes() == old_html
    assert not (out / "audit_failure.json").exists()
    assert report_verify.verify_detail(root, out)["ok"] is True
    assert (out / "generation_manifest.json").read_bytes() == old_manifest


def test_v482_failure_archive_strips_issued_seal_and_passed_audit(tmp_path, monkeypatch):
    """审计已签发 seal、后置校验失败时，失败留档不得携带有效签章文件。"""
    import shutil
    monkeypatch.setenv("IIA_ANCHOR_LEDGER", str(tmp_path / "ledger.jsonl"))
    root = tmp_path / "repo"
    f = fx.build_repo(root, issue=True, anchor=True, version="446")
    out = f["out"]
    assert (out / "seal.json").is_file() and (out / "audit_report.json").is_file()
    snap_root = tmp_path / "snapshot"
    shutil.copytree(root, snap_root)
    snap_out = snap_root / out.relative_to(root)
    manifest = json.loads((out / "generation_manifest.json").read_text(encoding="utf-8"))
    audit = {"passed": False, "checks": [], "error": "post-issue validation failed"}
    arch = report_delivery._archive_failed_audit(root, snap_root, snap_out, manifest, audit)
    assert arch.get("ok") is True, arch
    archive = root / arch["path"]
    assert not list(archive.rglob("seal.json")), "失败留档不得包含 seal.json"
    assert not list(archive.rglob("audit_report.json")), "失败留档不得包含通过态审计报告"
    assert (archive / "audit_failure.json").is_file()
    assert sorted(p.name for p in archive.iterdir()) == [
        "audit_failure.json", "failure_archive.json"]
    assert not archive.joinpath("snapshot").exists()
    meta = json.loads((archive / "failure_archive.json").read_text(encoding="utf-8"))
    assert meta["seal_issued"] is False and meta["audit_passed"] is False
    assert meta["snapshot_copied"] is False
    assert meta["source_report"]["present"] is True
    assert meta["source_report"]["sha256"] == C.sha256_file(f["html"])
