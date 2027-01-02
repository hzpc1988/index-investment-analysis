# -*- coding: utf-8 -*-
"""v487 三批落地回归：止血/职责重构/性能观测。"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib

import pytest

import report_contract as C


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _minimal_atlas_sealed(root: pathlib.Path, day: str = "20261219"):
    out = root / "reports_atlas" / day
    out.mkdir(parents=True, exist_ok=True)
    iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    rel_report = f"reports_atlas/{day}/估值分布与选指报告_{iso}.html"
    raw = b"<html><body>v487 sealed fixture " + b"x" * 160 + b"</body></html>"
    (root / rel_report).write_bytes(raw)
    rep = {"path": rel_report, "bytes": len(raw), "sha256": _sha_bytes(raw)}
    gen_id = f"{day}-test-generation"
    report_key = f"atlas/{day}"
    artifacts: list[dict] = []
    for role in C.REQUIRED_ROLES:
        if role == "atlas/generation_manifest.json":
            continue
        rel = "fixtures/" + role.replace("/", "_")
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        data = ("fixture:" + role).encode("utf-8")
        p.write_bytes(data)
        artifacts.append({"role": role, "path": rel, "bytes": len(data),
                          "sha256": _sha_bytes(data)})
    artifacts.sort(key=lambda a: a["role"])
    input_sha = C.snapshot_root_sha256(rep, {}, artifacts)
    manifest = {
        "schema": C.SCHEMA_MANIFEST, "generation_id": gen_id, "report_key": report_key,
        "build_id": "bid-light", "version": "486", "report_date": day,
        "input_snapshot_root_sha256": input_sha, "report": rep, "embedded": {},
        "counts": {}, "artifacts": artifacts,
    }
    rel_manifest = f"reports_atlas/{day}/generation_manifest.json"
    mb = json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=1).encode("utf-8")
    (root / rel_manifest).write_bytes(mb)
    man_entry = {"role": "atlas/generation_manifest.json", "path": rel_manifest,
                 "bytes": len(mb), "sha256": _sha_bytes(mb)}
    seal = {
        "schema": C.SCHEMA_SEAL, "status": "complete", "audit_passed": True,
        "hash_alg": "sha256", "bundle_root": ".", "generation_id": gen_id,
        "report_key": report_key, "build_id": "bid-light", "version": "486",
        "report_date": day, "checker_sha256": "0" * 64, "plan_sha256": "1" * 64,
        "input_snapshot_root_sha256": input_sha,
        "report": rep, "embedded": {}, "counts": {},
        "artifacts": sorted(artifacts + [man_entry], key=lambda a: a["role"]),
    }
    audit = {
        "schema": C.SCHEMA_AUDIT, "auditor": C.AUDITOR_ID, "passed": True,
        "checks": [{"id": "stub.light", "ok": True}],
        "checker_sha256": seal["checker_sha256"], "plan_sha256": seal["plan_sha256"],
        "inputs": {"generation_id": gen_id, "build_id": "bid-light",
                   "manifest_sha256": man_entry["sha256"]},
        "counts": {},
    }
    ab = json.dumps(audit, ensure_ascii=False, sort_keys=True).encode("utf-8")
    (out / "audit_report.json").write_bytes(ab)
    seal["audit_report_sha256"] = _sha_bytes(ab)
    (out / "seal.json").write_text(json.dumps(seal, ensure_ascii=False, indent=1),
                                   encoding="utf-8")
    return root, out, seal


def test_v487_identity_ignores_trigger_docs_version_and_tracks_semantics(tmp_path, monkeypatch):
    import report_identity

    # 触发词只决定 focus；同义触发词全部映射为 all。
    for t in ("选基", "选指", "选基金", "选指数", "可投ETF"):
        assert report_identity.focus_for_trigger(t) == "all"
    assert report_identity.focus_for_trigger("低估指数") == "low"
    assert report_identity.focus_for_trigger("高估低估指数占比") == "both"

    # v489：口径规约已删除，复用身份不再包含任何规约摘要。
    root = tmp_path / "repo"
    root.mkdir()
    assert not hasattr(report_identity, "PLAN_REL")
    assert not hasattr(report_identity, "normalized_plan_sha256")

    # 身份字段只含语义项，不含 version / docs / code 全量哈希 / trigger 原词。
    ident = report_identity.build_identity(root, {"cn": "2026-12-30"}, "fp-1")
    for banned in ("version", "docs", "code", "docs_hash", "trigger", "VERSION",
                   "plan_rules_sha256", "plan_sha256"):
        assert banned not in ident
    # 旧报告的 plan 身份字段不会命中新身份。
    legacy = {**ident, "plan_rules_sha256": "old-plan"}
    assert not report_identity.identities_match(legacy, ident)
    same = report_identity.build_identity(root, {"cn": "2026-12-30"}, "fp-1")
    assert report_identity.identities_match(ident, same)
    assert not report_identity.identities_match(
        ident, report_identity.build_identity(root, {"cn": "2026-12-30"}, "fp-2"))
    assert not report_identity.identities_match(
        ident, report_identity.build_identity(root, {"cn": "2026-12-30"}, "fp-1", focus="low"))
    assert not report_identity.identities_match(
        ident, report_identity.build_identity(root, {"cn": "2026-12-29"}, "fp-1"))
    assert not report_identity.identities_match(
        ident, report_identity.build_identity(root, {"cn": "2026-12-30"}, "fp-1",
                                              target_confirmed=False))
    # 版本文件变化不影响身份。
    (root / "VERSION").write_text("999", encoding="utf-8")
    assert report_identity.identities_match(ident, report_identity.build_identity(
        root, {"cn": "2026-12-30"}, "fp-1"))


def _candidate_b_snapshot_bytes(sha: str) -> bytes:
    return (b'{"result": []}' if sha == "sse" else b"candidate-b-fixture-" + sha.encode())


def _mk_candidate_b_root(root: pathlib.Path, *, as_of: str = "2026-12-30",
                         fetched_at: str = "2026-12-30T13:50:53+08:00") -> dict:
    raws = {
        "sse": _sha_bytes(b"candidate-b-sse-raw"),
        "szse": _sha_bytes(b"candidate-b-szse-raw"),
        "cs": _sha_bytes(b"candidate-b-cs-raw"),
    }
    obj = {
        "schema": "iia-candidate-b/1", "source": "fixture",
        "fetched_at": fetched_at,
        "coverage": {"cn": {"as_of": as_of}},
        "by_index": {"000300": []}, "queried_indices": [], "exchange_master": [], "unmapped": [],
        "raw_sha256": {"sse_fund_list": raws["sse"],
                       "szse_fund_etf_pages": [raws["szse"]],
                       "csindex_query_by_index_code": {"000300": raws["cs"]}},
    }
    body = {k: v for k, v in obj.items() if k != "canonical_payload_sha256"}
    obj["canonical_payload_sha256"] = hashlib.sha256(
        json.dumps(body, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode()).hexdigest()
    cdir = root / "cache" / "candidate_b"
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "cn.json").write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    gate = {"schema": "iia-p1b0-candidate-b-feasibility/1", "market": "cn",
            "status": "approved", "canonical_payload_sha256": obj["canonical_payload_sha256"],
            "snapshot_fetched_at": fetched_at}
    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / "docs" / "p1b0_candidate_b_feasibility.json").write_text(
        json.dumps(gate, ensure_ascii=False), encoding="utf-8")
    return {"raws": raws, "obj": obj}


def _write_trace(root: pathlib.Path, name: str, day: str, raw_sha: str, *,
                 source: str = "candidate_b_sse", raw_path: str = "raw/cb.bin",
                 raw: bytes = b"candidate-b-sse-raw") -> pathlib.Path:
    td = root / ".iia_traces" / name
    (td / "raw").mkdir(parents=True, exist_ok=True)
    (td / raw_path).write_bytes(raw)
    txn = {"txn_id": "txn-1", "source": source,
           "endpoint": "https://query.sse.com.cn/commonSoaQuery.do",
           "raw_response_sha256": raw_sha, "raw_path": raw_path,
           "raw_response_bytes": len(raw), "http_status": 200,
           "business_status": "ok", "started_at": f"{day}T05:50:53.231Z",
           "input_key": "commonSoaQuery.do"}
    (td / f"transactions-{day}.jsonl").write_text(
        json.dumps(txn, ensure_ascii=False) + "\n", encoding="utf-8")
    return td


def test_v487_candidate_b_same_day_verified_and_deadline(tmp_path, monkeypatch):
    import candidate_b

    root = tmp_path / "repo"
    _mk_candidate_b_root(root)
    monkeypatch.setattr(candidate_b, "CACHE_DIR", root / "cache" / "candidate_b")
    monkeypatch.setattr(candidate_b, "GATE_PATH",
                        root / "docs" / "p1b0_candidate_b_feasibility.json")
    now = dt.datetime.fromisoformat("2026-12-30T21:00:00+08:00")
    assert candidate_b.same_day_verified("cn", "2026-12-30", now=now) is True
    assert candidate_b.same_day_verified("cn", "2026-12-29", now=now) is False
    assert candidate_b.same_day_verified(
        "cn", "2026-12-30", now=dt.datetime.fromisoformat("2026-12-31T14:00:00+08:00")) is False
    # 快照内容被改但哈希/gate 不匹配 → 不可视为已验证。
    p = root / "cache" / "candidate_b" / "cn.json"
    obj = json.loads(p.read_text(encoding="utf-8"))
    obj["by_index"] = {"tamper": []}
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    assert candidate_b.same_day_verified("cn", "2026-12-30", now=now) is False

    # 截止时间已到：_fetch_bytes 不再发起网络请求，立即失败。
    import time
    monkeypatch.setattr(candidate_b.urllib.request, "urlopen",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("deadline 已过不应联网")))
    with pytest.raises(candidate_b.CandidateBFetchError):
        candidate_b._fetch_bytes("https://example.invalid", {}, timeout=5,
                                 deadline=time.monotonic() - 1)


def test_v487_same_snapshot_raw_reuse_preflight(tmp_path, monkeypatch):
    import candidate_b
    import historical_archive_reuse as HAR

    root = tmp_path / "repo"
    info = _mk_candidate_b_root(root)
    monkeypatch.setattr(candidate_b, "CACHE_DIR", root / "cache" / "candidate_b")
    monkeypatch.setattr(candidate_b, "GATE_PATH",
                        root / "docs" / "p1b0_candidate_b_feasibility.json")
    # 复制当前授权并启用 same_snapshot 策略块；preflight 只读条目 raw SHA。
    repo = pathlib.Path(__file__).resolve().parents[1]
    auth = json.loads((repo / HAR.AUTH_FILENAME).read_text(encoding="utf-8"))
    (root / HAR.AUTH_FILENAME).write_text(json.dumps(auth, ensure_ascii=False),
                                         encoding="utf-8")
    # 同日另一 trace 命中 1 条；当前 trace 缺失；其余 2 条为白名单覆盖亦可。
    _write_trace(root, "atlas-attempt-20261230-135040-1", "2026-12-30",
                 info["raws"]["sse"], raw=b"candidate-b-sse-raw")
    _write_trace(root, "atlas-attempt-20261229-100000-1", "2026-12-29",
                 info["raws"]["szse"], source="candidate_b_szse",
                 raw=b"candidate-b-szse-raw")
    cur = root / ".iia_traces" / "atlas-attempt-20261230-220000-2"
    (cur / "raw").mkdir(parents=True, exist_ok=True)
    missing, cov = HAR.preflight_candidate_b_raw_coverage(root, cur, "20261230")
    assert cov["same_snapshot_matched"] == 1
    assert info["raws"]["sse"] not in missing
    # 早一天 trace 的 raw 不得被同日策略复用；白名单未覆盖则仍在 missing。
    assert info["raws"]["szse"] in missing
    assert info["raws"]["cs"] in missing
    # _find_same_day_candidate_txns 只接受报告日本地日期。
    found = HAR._find_same_day_candidate_txns(root, "20261230", {info["raws"]["sse"]}, cur)
    assert info["raws"]["sse"] in found
    found_old = HAR._find_same_day_candidate_txns(
        root, "20261230", {info["raws"]["szse"]}, cur)
    assert info["raws"]["szse"] not in found_old


def test_v487_candidate_b_failure_fast_exits_before_warm(tmp_path, monkeypatch):
    import atlas, candidate_b, snapshot

    root = tmp_path / "repo"
    root.mkdir()
    (root / "VERSION").write_text("487", encoding="utf-8")
    monkeypatch.setattr(atlas, "BASE", root)
    monkeypatch.setattr(snapshot, "detect_targets",
                        lambda *a, **k: {"cn": dt.date(2026, 12, 30)})
    monkeypatch.setattr(atlas, "_cache_can_reuse", lambda *a, **k: False)
    monkeypatch.setattr(candidate_b, "same_day_verified", lambda *a, **k: False)
    monkeypatch.setattr(candidate_b, "refresh_cn",
                        lambda *a, **k: (_ for _ in ()).throw(
                            candidate_b.CandidateBFetchError("network down")))
    monkeypatch.setattr(snapshot, "warm_daily",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("候选B失败不得进入快照预取")))
    monkeypatch.setenv("IIA_P1A_TRACE_DIR", str(tmp_path / "trace"))
    out = tmp_path / "out"
    assert atlas._main_impl(["选基", "--out", str(out)]) == 4
    assert not out.exists(), "失败快速退出前不得创建/改写报告目录"


def test_v487_entry_never_calls_auto_cleanup(monkeypatch):
    import iia_cleanup

    called = {"n": 0}

    def _boom(*a, **k):
        called["n"] += 1
        raise AssertionError("分析入口不得自动清理")

    monkeypatch.setattr(iia_cleanup, "auto_cleanup", _boom)
    for trigger in ("atlas", "analyze", "screen", "distribution", "run"):
        assert iia_cleanup.run_guarded_cli(trigger, lambda: 7) == 7
    assert called["n"] == 0


def test_v487_light_verify_skips_business_audit_and_detects_tamper(tmp_path, monkeypatch):
    import anchor_manager, report_audit, report_verify

    root, out, _seal = _minimal_atlas_sealed(tmp_path / "repo")
    monkeypatch.setattr(anchor_manager, "verify_current",
                        lambda *a, **k: {"ok": True, "anchor_state": "unanchored",
                                         "anchored": False,
                                         "delivery_state": "sealed_unanchored"})
    monkeypatch.setattr(report_audit, "run_checks",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("轻量验封不得重放 73 项业务审计")))
    v = report_verify.verify_sealed_light(root, out)
    assert v["ok"] is True and v["integrity_ok"] is True
    assert v["version_drift_only"] is True and v["checks"] == []
    # 篡改报告字节：轻量验封必须发现。
    rp = root / "reports_atlas" / "20261219" / "估值分布与选指报告_2026-12-19.html"
    rp.write_bytes(rp.read_bytes() + b"tamper")
    v2 = report_verify.verify_sealed_light(root, out)
    assert v2["ok"] is False and v2["integrity_ok"] is False
    assert any("哈希" in e or "hash" in e.lower() for e in v2["errors"])


def test_v487_hygiene_uses_light_verify_and_old_drift_group_becomes_cleanup_candidate(
        tmp_path, monkeypatch):
    import anchor_manager, hygiene, report_audit

    root = tmp_path / "repo"
    _minimal_atlas_sealed(root, "20261218")
    _minimal_atlas_sealed(root, "20261219")
    monkeypatch.setattr(anchor_manager, "verify_current",
                        lambda *a, **k: {"ok": True, "anchor_state": "unanchored",
                                         "anchored": False,
                                         "delivery_state": "sealed_unanchored"})
    monkeypatch.setattr(report_audit, "run_checks",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("hygiene 不得重放旧报告业务审计")))
    import iia_cleanup
    monkeypatch.setattr(iia_cleanup, "_run_official", lambda repo, args: (0, "stub"))
    h = hygiene.check(root, quiet=True)
    assert h.errors == [] and h.cleanup_allowed is True
    assert h.latest_group == "20261219"
    assert "20261218" in h.old_groups
    assert h.complete_groups == ["20261218", "20261219"]
    # 旧组是清理候选，但最新组永远受保护。
    actions, failures, *_ = iia_cleanup._collect(root, {
        "cleanup_allowed": h.cleanup_allowed, "cleanup_blockers": h.cleanup_blockers,
        "latest_group": h.latest_group, "complete_groups": h.complete_groups,
        "old_groups": h.old_groups, "obsolete_groups": h.obsolete_groups,
        "single_groups": [], "single_latest": {}, "single_obsolete_groups": [],
        "warnings": [], "errors": [],
    }, True, False)
    assert any(a[1] == "reports_atlas/20261218" for a in actions)
    assert not any(a[1] == "reports_atlas/20261219" for a in actions)
    assert (root / "reports_atlas" / "20261219").is_dir()
    assert not (root / "reports_atlas" / "20261218").exists()
    assert not any("删前轻量复验未通过" in f for f in failures)


def test_v487_conftest_session_tmp_lifecycle(tmp_path, monkeypatch):
    import os
    import stat
    import time

    import conftest

    base = tmp_path / "session-base"
    base.mkdir()
    active = base / f"{conftest._SESSION_PREFIX}{os.getpid()}-1"
    dead = base / f"{conftest._SESSION_PREFIX}999999-2"
    malformed = base / f"{conftest._SESSION_PREFIX}not-a-session"
    (active / "keep").mkdir(parents=True)
    (dead / "ro").mkdir(parents=True)
    (malformed / "old").mkdir(parents=True)
    ro = dead / "ro" / "f.txt"
    ro.write_text("x", encoding="utf-8")
    try:
        os.chmod(ro, stat.S_IREAD)
    except OSError:
        pass
    old_ns = time.time_ns() - 7200 * 10**9
    os.utime(active, ns=(old_ns, old_ns))
    os.utime(malformed, ns=(old_ns, old_ns))

    monkeypatch.setattr(conftest, "_pid_alive", lambda pid: pid == os.getpid())
    assert conftest._cleanup_stale_sessions(base) == []
    assert not dead.exists(), "已退出进程的会话目录应被回收（含只读文件）"
    assert active.exists(), "活动会话目录不能被删除"
    assert not malformed.exists(), "过期的本前缀异常目录应被回收"

    # 回收失败不能静默：返回失败列表，由启动流程上报。
    force_rmtree = conftest._force_rmtree

    def _boom(_path):
        raise OSError("locked")

    blocked_dir = base / f"{conftest._SESSION_PREFIX}999998-3"
    blocked_dir.mkdir()
    monkeypatch.setattr(conftest, "_force_rmtree", _boom)
    failures = conftest._cleanup_stale_sessions(base)
    assert failures and "locked" in failures[0]
    monkeypatch.setattr(conftest, "_force_rmtree", force_rmtree)

    # 基目录可用环境变量覆盖，但绝不允许落在仓库内。
    other = tmp_path / "override-base"
    monkeypatch.setenv(conftest._TMP_ROOT_ENV, str(other))
    assert conftest._resolve_base_root() == other.resolve()
    monkeypatch.setenv(conftest._TMP_ROOT_ENV, str(conftest._REPO_ROOT / "bad"))
    with pytest.raises(RuntimeError):
        conftest._resolve_base_root()

    # 会话结束强制删除会话目录（Windows 只读文件也要删掉）。
    session_dir = conftest._create_session_dir(other)
    (session_dir / "ro").mkdir()
    ro2 = session_dir / "ro" / "x.txt"
    ro2.write_text("y", encoding="utf-8")
    try:
        os.chmod(ro2, stat.S_IREAD)
    except OSError:
        pass

    class _FakeSession:
        exitstatus = 0

    fake = _FakeSession()
    monkeypatch.setattr(conftest, "_SESSION_DIR", session_dir)
    conftest.pytest_sessionfinish(fake, 0)
    assert not session_dir.exists()
    assert conftest._SESSION_DIR is None
    assert fake.exitstatus == 0

    # 删除失败必须报告并让原本成功的会话返回非零，不能静默吞掉。
    monkeypatch.setattr(conftest, "_force_rmtree", _boom)
    monkeypatch.setattr(conftest, "_SESSION_DIR", tmp_path / "blocked")
    fake2 = _FakeSession()
    conftest.pytest_sessionfinish(fake2, 0)
    assert fake2.exitstatus != 0


def test_v487_etf_metrics_expired_handles_aware_and_naive_saved(tmp_path, monkeypatch):
    """子进程写入的 aware saved 不能让 _etf_metrics_expired 抛 TypeError 并卡死复用。"""
    import atlas
    import etf_data

    monkeypatch.setattr(atlas, "BASE", tmp_path)
    d = tmp_path / "cache" / "etf_metrics" / etf_data.CACHE.name
    d.mkdir(parents=True)
    today = dt.date.today()
    now_aware = dt.datetime.now().astimezone()
    (d / f"510300_{today.isoformat()}.json").write_text(json.dumps({
        "saved": now_aware.isoformat(), "data": {"tier": "L4"}}), encoding="utf-8")
    (d / f"510301_{today.isoformat()}.json").write_text(json.dumps({
        "saved": dt.datetime.now().isoformat(), "data": {"tier": "L4"}}), encoding="utf-8")
    assert atlas._etf_metrics_expired({"cn": today}) is False
    # 旧的过期文件（aware saved 超过 12h）仍要判过期。
    old = now_aware - dt.timedelta(hours=13)
    (d / f"510302_{today.isoformat()}.json").write_text(json.dumps({
        "saved": old.isoformat(), "data": {"tier": "L4"}}), encoding="utf-8")
    assert atlas._etf_metrics_expired({"cn": today}) is True
    # 指纹计算对 aware/naive 混合也不得抛异常。
    assert isinstance(atlas._cache_fingerprint(), str)
