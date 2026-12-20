# -*- coding: utf-8 -*-
"""v447：受管 CI 签名回执外部锚——真实验签/回放/回滚/撤销/替代/在线复核。"""
from __future__ import annotations

import json
import pathlib
import shutil
import subprocess

import pytest

import external_anchor as ea
import report_contract as C
from stats import delivery_fixture


@pytest.fixture(autouse=True)
def _v461_default_offline_for_unit_fixtures(monkeypatch):
    # 单元测试夹具无 GitHub 网络；在线路径由专门用例显式覆盖。
    monkeypatch.setenv("IIA_ANCHOR_OFFLINE_OK", "1")


def _make_key(tmp_path):
    if not shutil.which("ssh-keygen"):
        pytest.skip("ssh-keygen 不可用")
    key = tmp_path / "ci_anchor_key"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C",
                    ea.DEFAULT_SIGNER, "-f", str(key)], check=True, capture_output=True, timeout=30)
    allowed = tmp_path / "allowed_signers"
    pub = (tmp_path / "ci_anchor_key.pub").read_text(encoding="utf-8").strip()
    allowed.write_text(f"{ea.DEFAULT_SIGNER} {pub}\n", encoding="utf-8")
    return key, allowed


def _record(seal, seq, *, generation=None, seal_sha=None, replaces=None, state="issued"):
    return {
        "schema": "iia-anchor-record/1", "anchor_seq": seq,
        "release_id": f"release-{seq:08d}-test",
        "report_key": seal["report_key"],
        "generation_id": generation or seal["generation_id"],
        "seal_sha256": seal_sha or "0" * 64,
        "state": state, "replaces_seal_sha256": replaces,
        "at": "2026-12-20T10:00:00+00:00", "reason": "test", "anchor_level": "ci_signed",
    }


def _receipt(key, record, *, ci=True):
    sig = ea.sign_record(key, record)
    meta = {}
    if ci:
        meta = {"provider": "github_actions", "repo": "owner/repo", "run_id": 123,
                "head_sha": "a" * 40, "run_url": "https://github.com/owner/repo/actions/runs/123",
                "workflow": "anchor.yml", "generation_id": record["generation_id"],
                "report_key": record["report_key"], "seal_sha256": record["seal_sha256"]}
    return ea.build_receipt(record, sig, ci=meta)


def test_v447_signature_verify_and_unsigned_tamper(tmp_path, monkeypatch):
    key, allowed = _make_key(tmp_path)
    monkeypatch.setenv("IIA_ANCHOR_ALLOWED_SIGNERS", str(allowed))
    rec = _record({"report_key": "atlas/20261219", "generation_id": "g1"}, 1, seal_sha="a" * 64)
    receipt = _receipt(key, rec, ci=False)
    ok, why = ea.verify_record_signature(receipt["record"], receipt["signature"], allowed)
    assert ok, why
    receipt["record"]["seal_sha256"] = "b" * 64
    ok2, _ = ea.verify_record_signature(receipt["record"], receipt["signature"], allowed)
    assert not ok2
    receipt["record"]["seal_sha256"] = "a" * 64
    receipt["signature"]["signature"] = receipt["signature"]["signature"].replace("A", "B", 1)
    ok3, _ = ea.verify_record_signature(receipt["record"], receipt["signature"], allowed)
    assert not ok3


def test_v447_full_anchor_verify_and_rollback_revocation(tmp_path, monkeypatch):
    key, allowed = _make_key(tmp_path)
    monkeypatch.setenv("IIA_ANCHOR_ALLOWED_SIGNERS", str(allowed))
    monkeypatch.setenv("IIA_ANCHOR_SIGNED_LEDGER", str(tmp_path / "signed.jsonl"))
    fx = delivery_fixture.build_repo(tmp_path / "repo", anchor=False)
    root, out = fx["root"], fx["out"]
    seal = json.loads((out / "seal.json").read_text(encoding="utf-8"))
    seal_sha = C.sha256_file(out / "seal.json")
    r1 = _record(seal, 1, seal_sha=seal_sha)
    rc1 = _receipt(key, r1)
    ea.append_signed_ledger(root, rc1, trusted=allowed)
    (out / "anchor_receipt.json").write_text(json.dumps(rc1, ensure_ascii=False), encoding="utf-8")
    import report_verify
    detail = report_verify.verify_detail(root, out)
    assert detail["ok"] is True and detail["delivery_state"] == "sealed_anchored", detail
    assert detail["anchor_state"] == "anchored" and detail["anchored"] is True
    # 新代替代旧代：旧 receipt 仍自洽，但当前指针已前进 → 回滚检测
    r2 = _record(seal, 2, generation="g2-new", seal_sha="2" * 64, replaces=seal_sha)
    rc2 = _receipt(key, r2)
    ea.append_signed_ledger(root, rc2, trusted=allowed)
    vr_old = ea.verify_receipt(root, out, seal, rc1)
    assert vr_old["ok"] is False and vr_old["anchor_state"] == "rollback_suspected"
    seal2 = {**seal, "generation_id": "g2-new"}
    seal_path = out / "seal.json"
    C.set_readonly(seal_path, False)
    seal_path.write_text(json.dumps(seal2), encoding="utf-8")
    # seal 字节已变，rc2 hash 不再匹配，先重签 rc2 绑新字节
    r2["seal_sha256"] = C.sha256_file(seal_path)
    rc2b = _receipt(key, r2)
    # 账本已有 rc2 旧哈希（同 seq），直接新建独立仓库测试撤销避免冲突
    led = tmp_path / "signed2.jsonl"
    monkeypatch.setenv("IIA_ANCHOR_SIGNED_LEDGER", str(led))
    r2b = _record({**seal, "generation_id": "g2-new"}, 1, generation="g2-new",
                  seal_sha=C.sha256_file(seal_path), replaces=None)
    rc2c = _receipt(key, r2b)
    ea.append_signed_ledger(root, rc2c, trusted=allowed)
    (out / "anchor_receipt.json").write_text(json.dumps(rc2c, ensure_ascii=False), encoding="utf-8")
    assert ea.verify_receipt(root, out, json.loads(seal_path.read_text(encoding="utf-8")), rc2c)["ok"] is True
    rev = _record({**seal, "generation_id": "g2-new"}, 2, generation="g2-new",
                  seal_sha=C.sha256_file(seal_path), state="revoked")
    rcr = _receipt(key, rev, ci=False)
    ea.append_signed_ledger(root, rcr, trusted=allowed)
    got = ea.verify_receipt(root, out, json.loads(seal_path.read_text(encoding="utf-8")), rc2c)
    assert got["ok"] is False and got["anchor_state"] in ("revoked", "rollback_suspected")


def test_v447_ci_anchor_orchestration_offline_mock(tmp_path, monkeypatch):
    key, allowed = _make_key(tmp_path)
    monkeypatch.setenv("IIA_ANCHOR_ALLOWED_SIGNERS", str(allowed))
    monkeypatch.setenv("IIA_ANCHOR_SIGNED_LEDGER", str(tmp_path / "signed.jsonl"))
    fx = delivery_fixture.build_repo(tmp_path / "repo", anchor=False)
    root, out = fx["root"], fx["out"]
    seal = json.loads((out / "seal.json").read_text(encoding="utf-8"))
    state = {"receipt": None, "dispatched": None, "list_calls": 0, "downloaded": False}

    def fake_gh(args, *, timeout=60):
        class P:
            returncode = 0
            stdout = ""
            stderr = ""
        p = P()
        if args[:2] == ["run", "list"]:
            state["list_calls"] += 1
            if state["receipt"] is None:
                p.stdout = "[]"
            else:
                p.stdout = json.dumps([{"databaseId": 987, "status": "completed", "conclusion": "success",
                                        "headSha": "a" * 40, "url": "https://github.com/o/r/actions/runs/987",
                                        "displayTitle": "iia-anchor " + seal["report_key"] + " " +
                                        seal["generation_id"] + " " + state["receipt"]["record"]["seal_sha256"]}])
            return p
        if args[:2] == ["workflow", "run"]:
            fields = {}
            for i, x in enumerate(args):
                if x == "-f":
                    k, v = args[i + 1].split("=", 1)
                    fields[k] = v
            state["dispatched"] = fields
            rec = {"schema": "iia-anchor-record/1", "anchor_seq": int(fields["anchor_seq"]),
                   "release_id": fields["release_id"], "report_key": fields["report_key"],
                   "generation_id": fields["generation_id"], "seal_sha256": fields["seal_sha256"],
                   "state": "issued", "replaces_seal_sha256": fields["replaces_seal_sha256"] or None,
                   "at": "2026-12-20T10:00:00+00:00", "reason": fields["reason"],
                   "anchor_level": "ci_signed"}
            sig = ea.sign_record(key, rec)
            state["receipt"] = {"schema": "iia-anchor-receipt/1", "anchor_type": "github_ci_signed",
                                "record": rec, "signature": sig,
                                "ci": {"provider": "github_actions", "repo": "o/r", "run_id": 987,
                                           "head_sha": "a" * 40, "run_url": "https://github.com/o/r/actions/runs/987",
                                           "workflow": "anchor.yml", "generation_id": fields["generation_id"],
                                           "report_key": fields["report_key"], "seal_sha256": fields["seal_sha256"]}}
            return p
        if args[:2] == ["run", "download"]:
            # gh run download <id> --repo ... --name ... --dir <dir>
            d = args[args.index("--dir") + 1]
            pathlib.Path(d, "anchor_receipt.json").write_text(json.dumps(state["receipt"]), encoding="utf-8")
            state["downloaded"] = True
            return p
        raise AssertionError(f"unexpected gh args {args}")

    monkeypatch.setattr(ea, "_gh", fake_gh)
    monkeypatch.setattr(ea.time, "sleep", lambda *_a: None)
    cfg = {"provider": "github_actions", "repo": "o/r", "workflow": "anchor.yml",
           "ref": "release/v3.0-audit", "wait_seconds": 10}
    res = ea.anchor_via_github(root, out, seal, cfg)
    assert res["ok"] and res["anchored"] and res["delivery_state"] == "sealed_anchored"
    assert state["dispatched"]["seal_sha256"] == C.sha256_file(out / "seal.json")
    assert state["downloaded"] is True
    import report_verify
    detail = report_verify.verify_detail(root, out)
    assert detail["ok"] is True and detail["delivery_state"] == "sealed_anchored", detail
    assert detail["anchor_state"] == "anchored"


def test_v447_workflow_contains_external_secret_and_artifact_upload():
    root = pathlib.Path(__file__).resolve().parents[1]
    wf = (root / ".github" / "workflows" / "anchor.yml").read_text(encoding="utf-8")
    assert "secrets.IIA_ANCHOR_SIGNING_KEY" in wf
    assert "ssh-keygen -Y sign" in wf
    assert "actions/upload-artifact" in wf
    assert "run-name: iia-anchor" in wf
    ci = (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in ci


def test_v456_signed_receipt_fallback_with_external_key_file(tmp_path, monkeypatch):
    """CI 不可用时：仓外独立 Ed25519 私钥签 signed_receipt，公钥信任根验签并回放账本。"""
    key, allowed = _make_key(tmp_path)
    monkeypatch.setenv("IIA_ANCHOR_ALLOWED_SIGNERS", str(allowed))
    monkeypatch.setenv("IIA_ANCHOR_SIGNED_LEDGER", str(tmp_path / "signed.jsonl"))
    fx = delivery_fixture.build_repo(tmp_path / "repo", anchor=False)
    root, out = fx["root"], fx["out"]
    seal = json.loads((out / "seal.json").read_text(encoding="utf-8"))
    res = ea.anchor_via_local_key(root, out, seal, {"fallback_signing_key": str(key)})
    assert res["ok"] and res["anchored"] and res["anchor_level"] == "signed_external_key"
    raw = json.loads((out / "anchor_receipt.json").read_text(encoding="utf-8"))
    assert raw["anchor_type"] == "signed_receipt" and raw["record"]["anchor_seq"] == 1
    import report_verify
    d = report_verify.verify_detail(root, out)
    assert d["ok"] is True and d["delivery_state"] == "sealed_anchored", d
    assert d["anchor_state"] == "anchored" and d["anchored"] is True
    # 篡改签名/回执后拒绝
    raw["record"]["seal_sha256"] = "0" * 64
    got = ea.verify_receipt(root, out, seal, raw)
    assert got["ok"] is False


def test_v461_external_current_run_blocks_ledger_truncation_and_envelope_escalation(tmp_path, monkeypatch):
    key, allowed = _make_key(tmp_path)
    monkeypatch.setenv("IIA_ANCHOR_ALLOWED_SIGNERS", str(allowed))
    monkeypatch.setenv("IIA_ANCHOR_SIGNED_LEDGER", str(tmp_path / "signed.jsonl"))
    monkeypatch.delenv("IIA_ANCHOR_OFFLINE_OK", raising=False)
    fx = delivery_fixture.build_repo(tmp_path / "repo", anchor=False)
    root, out = fx["root"], fx["out"]
    seal = json.loads((out / "seal.json").read_text(encoding="utf-8"))
    seal_sha = C.sha256_file(out / "seal.json")
    rec = _record(seal, 1, seal_sha=seal_sha)
    rc = _receipt(key, rec)
    ea.append_signed_ledger(root, rc, trusted=allowed)
    (out / "anchor_receipt.json").write_text(json.dumps(rc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(ea, "_verify_github_run", lambda ci: (True, "ok"))
    class P:
        returncode = 0
        stderr = ""
        stdout = "[]"
    def fake_gh(args, *, timeout=60):
        p = P()
        if args[:2] == ["run", "list"]:
            title = f"iia-anchor {seal['report_key']} g-new {seal_sha[:12]}"
            p.stdout = json.dumps([{"databaseId": 99, "status": "completed",
                                    "conclusion": "success", "displayTitle": title}])
            return p
        raise AssertionError(args)
    monkeypatch.setattr(ea, "_gh", fake_gh)
    got = ea.verify_receipt(root, out, seal, rc)
    assert got["ok"] is False and got["anchor_state"] == "rollback_suspected"
    # 外部最新 run 正是本回执代 → 在线通过
    def fake_gh_match(args, *, timeout=60):
        p = P()
        title = f"iia-anchor {seal['report_key']} {seal['generation_id']} {seal_sha[:12]}"
        p.stdout = json.dumps([{"databaseId": 100, "status": "completed",
                                "conclusion": "success", "displayTitle": title}])
        return p
    monkeypatch.setattr(ea, "_gh", fake_gh_match)
    ok = ea.verify_receipt(root, out, seal, rc)
    assert ok["ok"] is True and ok["anchor_state"] == "anchored"
    assert ok["verification"] == "github_run_online_verified+external_current_checked"
    # 降级签名回执外层未签名 anchor_type/ci 不能升级为 CI 签名
    fx2 = delivery_fixture.build_repo(tmp_path / "repo2", anchor=False)
    root2, out2 = fx2["root"], fx2["out"]
    seal2 = json.loads((out2 / "seal.json").read_text(encoding="utf-8"))
    res = ea.anchor_via_local_key(root2, out2, seal2, {"fallback_signing_key": str(key)})
    assert res["anchor_type"] == "signed_receipt"
    raw_local = json.loads((out2 / "anchor_receipt.json").read_text(encoding="utf-8"))
    raw_local["anchor_type"] = "github_ci_signed"
    raw_local["ci"] = {"provider": "github_actions", "repo": "o/r", "run_id": 1,
                       "head_sha": "a" * 40, "run_url": "https://github.com/o/r/actions/runs/1",
                       "workflow": "anchor.yml", "generation_id": seal2["generation_id"],
                       "report_key": seal2["report_key"], "seal_sha256": C.sha256_file(out2 / "seal.json")}
    esc = ea.verify_receipt(root2, out2, seal2, raw_local)
    assert esc["ok"] is False and esc["anchor_state"] == "invalid"
