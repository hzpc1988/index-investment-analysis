# -*- coding: utf-8 -*-
"""测试桩：单元测试里的 atlas 子任务多是 mock，不产出真实完整证据包。

真实交付审计在 atlas 生成后由 report_audit.py 强制执行；本桩只避免旧编排测试
因为 mock 缺少 CSV/账本被真实审计误伤。注意：这里仅桩 `finalize_generation`
（编排收尾），不桩 `report_audit.audit`，新的审计签发测试才能测真实逻辑；
需要真实收尾的测试可恢复 `report_delivery._ORIGINAL_FINALIZE`。"""
from __future__ import annotations

import os

import pytest


@pytest.fixture
def tmp_path():
    """ci_check 以 ``-p no:tmpdir`` 运行，不能依赖 pytest 内置临时目录插件。

    为 stats/ 下所有使用 ``tmp_path`` 的测试提供等价的自清理目录；模块内自带
    同名 fixture 的测试仍优先使用模块实现。
    """
    import pathlib
    import shutil
    import tempfile
    d = pathlib.Path(tempfile.mkdtemp(prefix="iia-test-"))
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


@pytest.fixture(autouse=True)
def _stub_delivery_audit_for_mocked_atlas(monkeypatch, request):
    import report_delivery
    import report_contract as C

    # 这些模块直接测试真实的冻结/独立审计/发布路径，不能桩掉 finalize。
    _real_finalize_modules = {
        "test_v460_protocol_closure.py",
        "test_v461_review_fixes.py",
        "test_v465_archive_seal.py",
        "test_v480_atlas_delivery_isolation.py",
    }
    try:
        if request.node.path.name in _real_finalize_modules:
            return
    except AttributeError:
        pass

    def _fake_finalize(*a, **k):
        # 旧编排测试未产出完整 v3 证据包；为保持"第二次运行复用"语义，写一个
        # legacy v2 seal（仅测试夹具；真实生产路径永不调用此桩）。
        import json
        import pathlib
        import re
        root, out = pathlib.Path(a[0]).resolve(), pathlib.Path(a[1]).resolve()
        reports = sorted(out.glob("估值分布与选指报告_*.html"))
        if reports:
            import datetime as dt
            report = reports[0]
            raw = report.read_bytes()
            day = out.name
            _mday = re.search(r"_(\d{4})-(\d{2})-(\d{2})\.html$", report.name)
            if _mday:
                day = "".join(_mday.groups())
            artifacts = []
            try:
                for p in report_delivery.artifact_paths(root, out, day):
                    if p.name in (C.KEY_VALUES_NAME, C.CLAIMS_NAME, "oracle_inputs.json.gz"):
                        continue
                    artifacts.append({"role": p.name, "path": p.resolve().relative_to(root).as_posix(),
                                      "bytes": p.stat().st_size, "sha256": C.sha256_file(p)})
            except Exception:
                artifacts = []
            try:
                counts = json.loads((out / "build_info.json").read_text(encoding="utf-8"))
                bid = counts.get("build_id", "")
                ver = (root / "VERSION").read_text(encoding="utf-8").strip()
            except Exception:
                bid, ver = "", ""
            counts = {}
            try:
                rj = root / "reports_screen" / day / "results.json"
                counts = json.loads(rj.read_text(encoding="utf-8")).get("counts") or {}
            except Exception:
                pass
            import re
            emb = {}
            text = raw.decode("utf-8", errors="replace")
            for role, sid in C.EMBED_SCRIPTS.items():
                m = re.search(r'<script[^>]*id=["\']' + re.escape(sid) + r'["\'][^>]*>(.*?)</script>', text, re.S)
                if m:
                    try:
                        sub = json.loads(m.group(1))
                        if isinstance(sub, str):
                            emb[role] = C.sha256_text(sub)
                    except Exception:
                        pass
            seal = {"schema": C.SCHEMA_SEAL_LEGACY, "status": "complete", "hash_alg": "sha256",
                    "build_id": bid, "version": ver, "issued_at": dt.datetime.now().astimezone().isoformat(),
                    "report": {"path": report.resolve().relative_to(root).as_posix(),
                               "bytes": len(raw), "sha256": C.sha256_bytes(raw)},
                    "embedded": emb, "artifacts": artifacts, "counts": counts, "audit_passed": True}
            (out / C.SEAL_NAME).write_text(json.dumps(seal, ensure_ascii=False, indent=1) + "\n",
                                           encoding="utf-8")
            bp = out / C.BUILDING_NAME
            if bp.exists():
                try:
                    bp.unlink()
                except OSError:
                    pass
        return {"passed": True, "audit": {"passed": True, "checks": []},
                "delivery_state": "sealed_unanchored"}

    monkeypatch.setattr(report_delivery, "finalize_generation", _fake_finalize)
    monkeypatch.setattr(report_delivery, "finalize_generation_snapshot", _fake_finalize)


@pytest.fixture(autouse=True)
def _restore_p1a_trace_env():
    """v470 起 atlas._cli 会直接改写 os.environ['IIA_P1A_TRACE_DIR'] 并创建真实 trace。

    入口守卫类测试只桩 main，却会经 `_cli` 泄漏该环境变量到后续测试；后续
    `atlas.main` 因而误触发候选 B 在线刷新（写真实 docs/p1b0...json）与 trace 采集。
    这里在每个测试后恢复调用前值，隔离测试间环境；不改变 CLI 自身行为。
    """
    prior = os.environ.get("IIA_P1A_TRACE_DIR")
    yield
    if prior is None:
        os.environ.pop("IIA_P1A_TRACE_DIR", None)
    else:
        os.environ["IIA_P1A_TRACE_DIR"] = prior


@pytest.fixture(autouse=True)
def _stub_release_governance_for_legacy_tests(monkeypatch, request):
    """v480 测试桩：旧的发布编排测试不准备人工签字与真实新报告。

    只替换两道治理闸门的编排桩；专门的 test_release_governance_gate.py
    会恢复真实实现并完整测试，生产代码路径不受影响。
    """
    if "test_release_governance_gate" in request.node.nodeid:
        return
    import release
    monkeypatch.setattr(release, "gate_release_governance",
                        lambda *a, **k: (True, {"behavior_change": False,
                                                "reports": [],
                                                "review": {"reviewed_by": "测试审阅人",
                                                           "note": "旧发布编排测试桩"}}))
    monkeypatch.setattr(release, "record_release_review", lambda *a, **k: True)
