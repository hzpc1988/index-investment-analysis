# -*- coding: utf-8 -*-
"""v3.0 本地锚账本协议：签发、替代、撤销、回滚与不可重复回归。"""
from __future__ import annotations

import json
import pathlib

import pytest

import report_anchor as ra


KEY = "atlas/20261219"


def _seal(path: pathlib.Path, text: str) -> pathlib.Path:
    path.write_bytes(text.encode("utf-8"))
    return path


def _records(ledger: pathlib.Path) -> list[dict]:
    return ra.read_records(ledger)


def test_issue_verify_is_local_only_and_marks_unanchored(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    seal = _seal(tmp_path / "seal.json", '{"seal": 1}\n')
    receipt = tmp_path / "receipt.json"

    rec = ra.record_issue(
        ledger, KEY, "g1", seal_path=seal, record_path=receipt,
        release_id="rel-1", at="2026-12-19T23:00:00+08:00",
    )
    assert rec["anchor_seq"] == 1
    assert rec["release_id"] == "rel-1"
    assert rec["report_key"] == KEY and rec["generation_id"] == "g1"
    assert rec["state"] == "issued"
    assert rec["replaces_seal_sha256"] is None
    assert rec["seal_sha256"] == ra.sha256_file(seal)
    assert rec["anchor_level"] == "local_ledger"
    assert rec["at"] == "2026-12-19T23:00:00+08:00"

    cur = ra.current(KEY, ledger)
    assert cur == rec
    assert ra.current("atlas/other", ledger) is None
    # 兼容仅一个参数时使用默认本机账本：默认路径可通过属性确认，绝不伪造外部锚。
    assert ra.DEFAULT_LEDGER.name == "v3_ledger.jsonl"
    assert ra.DEFAULT_LEDGER.parent.name == "report_anchor"
    assert ra.LocalAnchorLedger.anchor_level == "local_ledger"
    assert ra.LocalAnchorLedger.anchored is False

    verdict = ra.verify_record(receipt, seal, ledger)
    assert bool(verdict) is True
    assert verdict["ok"] is True
    assert verdict["status"] == "ok"
    assert verdict["anchor_state"] == "unanchored"
    assert verdict["anchored"] is False
    assert verdict["external_trusted"] is False
    assert verdict["anchor_level"] == "local_ledger"
    assert verdict["locally_consistent"] is True
    assert verdict["hash_matches"] is True
    assert verdict["rollback_suspected"] is False
    assert verdict["revoked"] is False
    assert verdict["current"] == rec
    assert "不是合格外部可信锚" in verdict["limitation"]


def test_hash_mismatch_is_rejected(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    seal = _seal(tmp_path / "seal.json", "seal-original")
    receipt = tmp_path / "receipt.json"
    ra.record_issue(ledger, KEY, "g1", seal, record_path=receipt)
    assert ra.verify_record(receipt, seal, ledger)["ok"] is True

    # seal 字节被封存后变化：即使 receipt/账本都没改也必须拒绝。
    _seal(seal, "seal-tampered")
    bad = ra.verify_record(receipt, seal, ledger)
    assert not bad, "失败结果必须为假值，不能因非空 dict 被误判通过"
    assert bad["ok"] is False
    assert bad["status"] == "hash_mismatch"
    assert bad["anchor_state"] == "mismatch"
    assert bad["hash_matches"] is False
    assert bad["current"]["generation_id"] == "g1"
    bad2 = ra.verify_record(receipt, tmp_path / "missing-seal.json", ledger)
    assert bad2["ok"] is False and bad2["anchor_state"] == "unavailable"


def test_supersede_is_append_only_monotonic_and_rejects_old_rollback(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    seal1 = _seal(tmp_path / "seal1.json", "seal-one")
    seal2 = _seal(tmp_path / "seal2.json", "seal-two")
    rec1 = tmp_path / "rec1.json"
    rec2 = tmp_path / "rec2.json"
    original_seal1 = seal1.read_bytes()

    first = ra.record_issue(ledger, KEY, "g1", seal1, record_path=rec1, release_id="rel-1")
    before = ledger.read_bytes()
    second = ra.record_supersede(
        ledger, KEY, "g2", seal2, record_path=rec2, release_id="rel-2", reason="new build",
    )
    after = ledger.read_bytes()

    assert after.startswith(before), "append-only: 旧账本字节必须是新账本前缀"
    assert seal1.read_bytes() == original_seal1, "替代不得改写旧 seal 文件"
    assert first["seal_sha256"] == ra.sha256_file(seal1)
    assert second["state"] == "issued"
    assert second["anchor_seq"] == 2
    assert second["replaces_seal_sha256"] == first["seal_sha256"]
    assert second["replaces_generation_id"] == "g1"
    assert second["release_id"] == "rel-2"

    rows = _records(ledger)
    assert [r["anchor_seq"] for r in rows] == [1, 2, 3]
    assert [r["state"] for r in rows] == ["issued", "issued", "superseded"]
    old_ack = rows[2]
    assert old_ack["generation_id"] == "g1"
    assert old_ack["seal_sha256"] == ra.sha256_file(seal1)
    assert old_ack["release_id"] == second["release_id"]
    assert old_ack["superseded_by_generation_id"] == "g2"
    assert old_ack["superseded_by_seal_sha256"] == ra.sha256_file(seal2)
    # 旧行仍保持 issued 原样，不会被原地改成 superseded。
    assert rows[0] == first
    assert ra.current(KEY, ledger) == second

    good2 = ra.verify_record(rec2, seal2, ledger)
    assert good2["ok"] is True and good2["anchor_state"] == "unanchored"
    # 旧 generation 的 receipt + 旧 seal 是自洽的一整包；本地算法必须判回滚。
    old = ra.verify_record(rec1, seal1, ledger)
    assert old["ok"] is False
    assert old["status"] == "rollback_suspected"
    assert old["anchor_state"] == "rollback_suspected"
    assert old["rollback_suspected"] is True
    assert old["superseded"] is True
    assert old["hash_matches"] is True
    assert old["current"] == second
    # 把旧 receipt 配到新 seal 上也不能过。
    wrong_seal = ra.verify_record(rec1, seal2, ledger)
    assert wrong_seal["ok"] is False and wrong_seal["status"] == "hash_mismatch"


def test_revoke_only_appends_and_old_seal_untouched(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    seal = _seal(tmp_path / "seal.json", "seal-to-revoke")
    rec_path = tmp_path / "rec.json"
    rev_path = tmp_path / "rev.json"
    ra.record_issue(ledger, KEY, "g1", seal, record_path=rec_path)
    seal_before = seal.read_bytes()
    ledger_before = ledger.read_bytes()

    rev = ra.record_revoke(ledger, KEY, reason="人工撤回", record_path=rev_path)
    assert rev["state"] == "revoked"
    assert rev["anchor_seq"] == 2
    assert rev["generation_id"] == "g1"
    assert rev["seal_sha256"] == ra.sha256_file(seal)
    assert rev["replaces_seal_sha256"] is None
    assert rev["reason"] == "人工撤回"
    assert seal.read_bytes() == seal_before, "撤销只追加事件，旧 seal 不得改写"
    assert ledger.read_bytes().startswith(ledger_before)
    assert _records(ledger)[0]["state"] == "issued"
    assert ra.current(KEY, ledger) is None

    # 原 receipt 与 seal 仍字节自洽，但锚当前状态已撤销：不得再冒充有效。
    verdict = ra.verify_record(rec_path, seal, ledger)
    assert verdict["ok"] is False
    assert verdict["status"] == "revoked"
    assert verdict["anchor_state"] == "revoked"
    assert verdict["revoked"] is True
    assert verdict["hash_matches"] is True
    assert verdict["current"] is None
    rev_verdict = ra.verify_record(rev_path, seal, ledger)
    assert rev_verdict["ok"] is False and rev_verdict["revoked"] is True
    # 重复撤销必须拒绝，不产生第三条。
    with pytest.raises(ra.AnchorError):
        ra.record_revoke(ledger, KEY, reason="again")
    assert len(_records(ledger)) == 2


def test_new_generation_after_revoke_continues_sequence_and_old_stays_revoked(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    seal1 = _seal(tmp_path / "seal1.json", "one")
    seal2 = _seal(tmp_path / "seal2.json", "two")
    rec1 = tmp_path / "rec1.json"
    rec2 = tmp_path / "rec2.json"
    ra.record_issue(ledger, KEY, "g1", seal1, record_path=rec1)
    ra.record_revoke(ledger, KEY, generation_id="g1", reason="withdrawn")
    # 撤销后允许重新签发新 generation；seq 继续单调，旧撤销记录与 seal 不变。
    new = ra.record_issue(ledger, KEY, "g2", seal2, record_path=rec2)
    assert new["anchor_seq"] == 3
    assert [r["anchor_seq"] for r in _records(ledger)] == [1, 2, 3]
    assert [r["state"] for r in _records(ledger)] == ["issued", "revoked", "issued"]
    assert ra.current(KEY, ledger)["generation_id"] == "g2"
    assert ra.verify_record(rec2, seal2, ledger)["ok"] is True
    old = ra.verify_record(rec1, seal1, ledger)
    assert old["ok"] is False and old["revoked"] is True
    assert len(_records(ledger)) == 3


def test_duplicate_generation_seal_release_and_double_revoke_rejected(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    seal1 = _seal(tmp_path / "seal1.json", "s1")
    seal2 = _seal(tmp_path / "seal2.json", "s2")
    ra.record_issue(ledger, KEY, "g1", seal1, release_id="rel-1")
    baseline = ledger.read_bytes()

    with pytest.raises(ra.AnchorError):
        ra.record_issue(ledger, KEY, "g1", seal1)
    with pytest.raises(ra.AnchorError):
        ra.record_issue(ledger, KEY, "g2", seal1, release_id="rel-2")
    with pytest.raises(ra.AnchorError):
        ra.record_supersede(ledger, KEY, "g2", seal2, release_id="rel-1")
    assert ledger.read_bytes() == baseline, "被拒绝的重复操作不得写账本"

    ra.record_supersede(ledger, KEY, "g2", seal2, release_id="rel-2")
    after_supersede = ledger.read_bytes()
    # 历史 generation 即使已被替代也不得回收复用；已用 seal 不得复用。
    with pytest.raises(ra.AnchorError):
        ra.record_supersede(ledger, KEY, "g1", _seal(tmp_path / "seal3.json", "s3"))
    with pytest.raises(ra.AnchorError):
        ra.record_supersede(ledger, KEY, "g3", seal1)
    assert ledger.read_bytes() == after_supersede

    ra.record_revoke(ledger, KEY, reason="revoke once")
    after_revoke = ledger.read_bytes()
    with pytest.raises(ra.AnchorError):
        ra.record_revoke(ledger, KEY, reason="twice")
    assert ledger.read_bytes() == after_revoke


def test_wrong_replacement_and_no_current_are_rejected_without_append(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    seal1 = _seal(tmp_path / "seal1.json", "s1")
    seal2 = _seal(tmp_path / "seal2.json", "s2")
    with pytest.raises(ra.AnchorConflictError):
        ra.record_supersede(ledger, KEY, "g1", seal1)
    assert not ledger.exists() or ledger.read_bytes() == b""

    ra.record_issue(ledger, KEY, "g1", seal1)
    before = ledger.read_bytes()
    with pytest.raises(ra.AnchorConflictError):
        ra.record_supersede(
            ledger, KEY, "g2", seal2, replaces_seal_sha256="0" * 64,
        )
    with pytest.raises(ra.AnchorConflictError):
        ra.record_supersede(ledger, KEY, "g2", seal2, replaces_generation_id="wrong")
    with pytest.raises(ra.AnchorConflictError):
        ra.record_issue(ledger, KEY, "g2", seal2, replaces_seal_sha256="f" * 64)
    assert ledger.read_bytes() == before
    assert ra.current(KEY, ledger)["generation_id"] == "g1"


def test_corrupt_nonmonotonic_or_partial_ledger_fails_closed(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    seal = _seal(tmp_path / "seal.json", "s")
    receipt = tmp_path / "rec.json"
    rec = ra.record_issue(ledger, KEY, "g1", seal, record_path=receipt)
    good = ledger.read_text(encoding="utf-8")
    # 序号跳号/重复的账本不能悄悄修复或继续 append。
    bad_seq = tmp_path / "bad_seq.jsonl"
    bad_seq.write_text(good.replace('"anchor_seq":1', '"anchor_seq":2'), encoding="utf-8")
    with pytest.raises(ra.AnchorError):
        ra.read_records(bad_seq)
    with pytest.raises(ra.AnchorError):
        ra.record_supersede(bad_seq, KEY, "g2", _seal(tmp_path / "s2.json", "s2"))
    assert "anchor_seq" in bad_seq.read_text(encoding="utf-8")
    bad = ra.verify_record(receipt, seal, bad_seq)
    assert bad["ok"] is False and bad["anchor_state"] == "unavailable"
    assert bad["status"] == "ledger_invalid"

    # 半截替代（只有新 issued、缺旧 superseded 回执）也必须是无效账本。
    half = tmp_path / "half.jsonl"
    rows = _records(ledger)
    pending = {
        **rec, "anchor_seq": 2, "generation_id": "g2",
        "seal_sha256": ra.sha256_file(_seal(tmp_path / "s2b.json", "s2b")),
        "replaces_seal_sha256": rec["seal_sha256"], "replaces_generation_id": "g1",
        "release_id": "rel-half",
    }
    half.write_text(
        "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows + [pending]),
        encoding="utf-8",
    )
    with pytest.raises(ra.AnchorError):
        ra.read_records(half)
    # 非 JSON/截断尾行：fail closed，不能跳过坏行继续算 current。
    broken = tmp_path / "broken.jsonl"
    broken.write_text(good + '{"anchor_seq":2,', encoding="utf-8")
    with pytest.raises(ra.AnchorError):
        ra.current(KEY, broken)


def test_forged_or_record_from_other_key_is_not_in_ledger(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    seal = _seal(tmp_path / "seal.json", "s")
    receipt = tmp_path / "rec.json"
    rec = ra.record_issue(ledger, KEY, "g1", seal, record_path=receipt)

    forged = dict(rec)
    forged["release_id"] = "forged-release"
    forged_path = tmp_path / "forged.json"
    forged_path.write_text(json.dumps(forged, ensure_ascii=False), encoding="utf-8")
    res = ra.verify_record(forged_path, seal, ledger)
    assert res["ok"] is False
    assert res["status"] == "not_in_ledger"
    assert res["anchor_state"] == "mismatch"
    # mapping 入口同样拒绝伪造记录，不因 hash 匹配就放行。
    res2 = ra.verify_record(forged, seal, ledger)
    assert res2["ok"] is False and res2["status"] == "not_in_ledger"
    # 只有 seal、没有能对上的锚 receipt/账本，不能靠文件自证已锚定。
    no_ledger = tmp_path / "no-ledger.jsonl"
    res3 = ra.verify_record(receipt, seal, no_ledger)
    assert res3["ok"] is False and res3["status"] == "ledger_unavailable"
    assert res3["anchored"] is False


def test_adapter_bound_methods_and_validate_summary(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    seal1 = _seal(tmp_path / "seal1.json", "a")
    seal2 = _seal(tmp_path / "seal2.json", "b")
    adapter = ra.LocalAnchorLedger(ledger)
    r1 = adapter.record_issue(KEY, "g1", seal_path=seal1)
    r2 = adapter.record_supersede(KEY, "g2", seal_path=seal2)
    assert adapter.current(KEY) == r2
    assert r1["anchor_seq"] == 1 and r2["anchor_seq"] == 2
    summary = adapter.validate()
    assert summary["ok"] is True and summary["record_count"] == 3
    assert summary["last_seq"] == 3 and summary["anchor_state"] == "unanchored"
    assert summary["current"][KEY]["generation_id"] == "g2"
    # 别名只是同一本地适配器，不引入“已锚定”字段。
    assert ra.AnchorAdapter is ra.LocalAnchorLedger
