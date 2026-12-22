# -*- coding: utf-8 -*-
"""v480 发布治理硬闸门回归：人工审阅签字、行为改动的文档与新报告证据。"""
from __future__ import annotations

import hashlib
import json
import pathlib
import sys

import pytest

BASE = pathlib.Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import release
import release_gates as rg


def _fake_report(root: pathlib.Path, version: int = 480, state: str = "sealed_anchored",
                 audit: bool = True) -> pathlib.Path:
    d = root / "reports_atlas" / "20261222"
    d.mkdir(parents=True, exist_ok=True)
    rp = d / "估值分布与选指报告_2026-12-22.html"
    rp.write_bytes(b"<html>new report</html>")
    seal = {
        "version": version,
        "status": "sealed",
        "audit_passed": audit,
        "report": {"path": rp.relative_to(root).as_posix(),
                   "sha256": hashlib.sha256(rp.read_bytes()).hexdigest()},
    }
    (d / "seal.json").write_text(json.dumps(seal), encoding="utf-8")
    if state is not None:
        (d / "delivery_state.json").write_text(
            json.dumps({"delivery_state": state}), encoding="utf-8")
    return rp


def test_gate_behavior_classification():
    for p in ("atlas.py", "screen.py", "stats/attribution.py", "triggers.py"):
        assert rg.is_behavior_change(p), p
    for p in ("README.md", "stats/test_platform.py", "release.py", "release_gates.py",
              "ci_check.py", "docs/release_reviews.jsonl", rg.PLAN_REL, "SKILL.md",
              "指数投资分析口径规约：定义-判定-应用-验证.md"):
        assert not rg.is_behavior_change(p), p


def test_gate_substantive_diff_ignores_version_lines_only():
    txt = ("--- a/x\n+++ b/x\n"
           "-**版本 479**（2026-12-22）\n+**版本 480**（2026-12-22）\n"
           "-*版本 **479**（2026-12-22）。规则*\n+*版本 **480**（2026-12-22）。规则*\n")
    assert rg._substantive_diff_lines(txt) == []
    txt2 = txt + "+## 6. 新增内容\n"
    assert rg._substantive_diff_lines(txt2) == ["## 6. 新增内容"]


def test_gate_report_evidence_requires_version_audit_and_hash(tmp_path):
    rp = _fake_report(tmp_path, version=480)
    assert rg.find_new_report_evidence(tmp_path, 480) == [rp.relative_to(tmp_path).as_posix()]
    assert rg.find_new_report_evidence(tmp_path, 479) == []
    rp.write_bytes(b"tampered")
    assert rg.find_new_report_evidence(tmp_path, 480) == []
    rp.write_bytes(b"<html>new report</html>")
    seal_path = tmp_path / "reports_atlas/20261222/seal.json"
    s = json.loads(seal_path.read_text(encoding="utf-8"))
    s["audit_passed"] = False
    seal_path.write_text(json.dumps(s), encoding="utf-8")
    assert rg.find_new_report_evidence(tmp_path, 480) == []


def test_gate_plain_tool_or_readme_change_needs_no_plan_review(tmp_path, monkeypatch):
    monkeypatch.setattr(rg, "_author", lambda root: "作者甲")
    ok, info = rg.preflight(tmp_path, ["README.md"], 479, 480, "", "")
    assert ok and info["behavior_change"] is False and info["review"] is None


def test_gate_plan_change_requires_review(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(rg, "_author", lambda root: "作者甲")
    monkeypatch.setattr(rg, "substantive_plan_change", lambda root: (True, ""))
    ok, info = rg.preflight(tmp_path, [rg.PLAN_REL], 479, 480, "", "")
    assert not ok and "缺少人工审阅签字" in capsys.readouterr().out
    ok, info = rg.preflight(tmp_path, [rg.PLAN_REL], 479, 480, "作者甲", "核对")
    assert not ok and "审阅人必须是" in capsys.readouterr().out
    monkeypatch.setattr(rg, "_author", lambda root: rg.DEFAULT_REVIEWER)
    ok, info = rg.preflight(tmp_path, [rg.PLAN_REL], 479, 480, rg.DEFAULT_REVIEWER, "核对")
    assert not ok and "不能与 git 作者同名" in capsys.readouterr().out
    monkeypatch.setattr(rg, "_author", lambda root: "作者甲")
    ok, info = rg.preflight(tmp_path, [rg.PLAN_REL], 479, 480, rg.DEFAULT_REVIEWER, "已核对文字")
    assert ok and info["behavior_change"] is False
    assert info["review"]["reviewed_by"] == rg.DEFAULT_REVIEWER


def test_gate_rule_doc_version_line_only_is_not_rule_change(tmp_path, monkeypatch):
    monkeypatch.setattr(rg, "_author", lambda root: "作者甲")
    monkeypatch.setattr(rg, "substantive_doc_change", lambda root, rel: (False, "只有版本行"))
    ok, info = rg.preflight(tmp_path, ["指数投资分析口径规约：定义-判定-应用-验证.md"],
                            479, 480, rg.DEFAULT_REVIEWER, "已核对")
    assert ok and info["behavior_change"] is False


def test_gate_preflight_behavior_requires_docs_and_new_report(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(rg, "_author", lambda root: "作者甲")
    monkeypatch.setattr(rg, "substantive_plan_change", lambda root: (False, "只有版本行"))
    monkeypatch.setattr(rg, "find_new_report_evidence", lambda root, ver: [])
    ok, _ = rg.preflight(tmp_path, ["atlas.py"], 479, 480, rg.DEFAULT_REVIEWER, "核对")
    out = capsys.readouterr().out
    assert not ok and "必须同次实质修改" in out and "必须带版本v480的新报告证据" in out

    monkeypatch.setattr(rg, "substantive_plan_change", lambda root: (True, ""))
    monkeypatch.setattr(rg, "find_new_report_evidence",
                        lambda root, ver: ["reports_atlas/x/seal.json"])
    ok, info = rg.preflight(tmp_path, ["atlas.py", rg.PLAN_REL], 479, 480, rg.DEFAULT_REVIEWER, "核对")
    assert ok and info["behavior_change"] is True
    assert info["reports"] == ["reports_atlas/x/seal.json"]


def test_gate_record_review_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(rg, "_author", lambda root: "作者甲")
    info = {"behavior_change": False, "reports": [],
            "review": {"reviewed_by": rg.DEFAULT_REVIEWER, "reviewed_at": "2026-12-22",
                       "note": "核对无误", "author": "作者甲"}}
    assert rg.record_review(tmp_path, 480, info)
    assert rg.record_review(tmp_path, 480, info)
    rows = rg.read_reviews(tmp_path)
    assert len(rows) == 1 and rows[0]["version"] == 480 and rows[0]["reviewed_by"] == rg.DEFAULT_REVIEWER
    assert rows[0]["note"] == "核对无误"


def test_gate_main_blocks_before_writes_when_governance_fails(tmp_path, monkeypatch):
    """真实 release.main 调用先过治理闸门；签字缺失/行为改动无证据时不进入写阶段。"""
    monkeypatch.setattr(release, "BASE", tmp_path)
    monkeypatch.setattr(release, "changed_files", lambda: ["atlas.py"])
    monkeypatch.setattr(release, "read_ver", lambda: 479)
    wrote = []
    monkeypatch.setattr(release, "_snapshot_version_files", lambda: wrote.append("backup") or {})
    monkeypatch.setattr(sys, "argv", ["release.py", "治理闸门测试", "--no-push"])
    monkeypatch.setattr(rg, "_author", lambda root: "")
    monkeypatch.setattr(rg, "substantive_plan_change", lambda root: (False, "只有版本行"))
    monkeypatch.setattr(rg, "find_new_report_evidence", lambda root, ver: [])
    rc = release.main()
    assert rc == 5
    assert wrote == [], "治理闸门失败必须发生在备份/任何写操作之前"
