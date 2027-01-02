# -*- coding: utf-8 -*-
"""v470 回归：单指数统一交付强制证据、锚降级、子进程签发与完整回滚。"""
from __future__ import annotations

import contextlib
import json
import os
import pathlib
import threading
import urllib.parse
import urllib.request

import pytest

import anchor_manager
import contracts
import p1a_trace
import report_contract as C
import single_delivery as SD
from stats import test_v465_calendar_provenance as cal_fx
from stats import test_v466_single_delivery as fx
from stats import test_v466_single_oracle as oracle_fx

AREA, CODE, DAY = fx.AREA, fx.CODE, fx.DAY


def _ledger_env(monkeypatch, tmp_path):
    path = tmp_path / "anchor_ledger.jsonl"
    monkeypatch.setenv("IIA_ANCHOR_LEDGER", str(path))
    return path


def test_v469_new_version_missing_evidence_is_not_skippable(tmp_path):
    """v469 夹具含完整 P0，但缺 display/birth/P1a/calendar 必须失败，不得 skip。"""
    root, out, _ = fx._make_repo(tmp_path, version="469", display=False)
    SD.build_single_manifest(root, out, AREA, CODE, DAY)
    rep = SD.single_audit(root, out)
    assert rep["passed"] is False and rep["seal_issued"] is False
    by_id = {c["id"]: c for c in rep["checks"]}
    for cid in ("single.p0.oracle_audit", "single.frozen_inputs"):
        assert by_id[cid]["ok"] is True and not by_id[cid].get("skipped"), (cid, by_id[cid])
    for cid in ("single.display_manifest", "single.birth_certificates",
                "p1a.raw_receipts", "p1a.raw_archive_manifest",
                "calendar.provenance"):
        assert by_id[cid]["ok"] is False, (cid, by_id[cid])
        assert not by_id[cid].get("skipped", False), (cid, by_id[cid])
    assert not (out / "seal.json").exists()

    # 新版本缺 P0 冻结输入/独立 oracle 审计也不得降级为 skip。
    root2, out2, _ = fx._make_repo(tmp_path / "no-p0", version="469", display=False)
    C.set_readonly(out2 / "single_oracle_audit.json", False)
    (out2 / "single_oracle_audit.json").unlink()
    C.set_readonly(out2 / f"single_oracle_inputs_000300_{DAY}.json.gz", False)
    (out2 / f"single_oracle_inputs_000300_{DAY}.json.gz").unlink()
    nm_path = out2 / "number_manifest.json"
    nm = json.loads(nm_path.read_text(encoding="utf-8"))
    nm.pop("oracle_audit", None)
    nm.pop("oracle_inputs", None)
    nm_path.write_text(json.dumps(nm, ensure_ascii=False), encoding="utf-8")
    ar_path = out2 / f"single_audit_report_000300_{DAY}.json"
    ar = json.loads(ar_path.read_text(encoding="utf-8"))
    ar["manifest_sha256"] = C.sha256_file(nm_path)
    ar_path.write_text(json.dumps(ar, ensure_ascii=False), encoding="utf-8")
    SD.build_single_manifest(root2, out2, AREA, CODE, DAY)
    rep2 = SD.single_audit(root2, out2)
    assert rep2["passed"] is False and rep2["seal_issued"] is False
    by2 = {c["id"]: c for c in rep2["checks"]}
    for cid in ("single.p0.oracle_audit", "single.frozen_inputs"):
        assert by2[cid]["ok"] is False, (cid, by2[cid])
        assert not by2[cid].get("skipped", False), (cid, by2[cid])
    assert not (out2 / "seal.json").exists()


def test_v469_legacy_465_complete_p0_is_validated_not_skipped(tmp_path, monkeypatch):
    _ledger_env(monkeypatch, tmp_path)
    root, out, _ = fx._make_repo(tmp_path, version="465")
    assert (root / "VERSION").read_text(encoding="utf-8").strip() == "465"
    res = SD.finalize_single_report(root, out, AREA, CODE, DAY)
    assert res["passed"] is True, res.get("audit")
    by_id = {c["id"]: c for c in res["audit"]["checks"]}
    # 旧 v449 evidence-only 审计已删除：即使 manifest.version=465，只要提供了
    # P0 冻结输入/oracle 审计就必须真实校验通过，不能再走 skip。
    assert by_id["single.p0.oracle_audit"]["ok"] is True
    assert not by_id["single.p0.oracle_audit"].get("skipped")
    assert by_id["single.frozen_inputs"]["ok"] is True
    assert not by_id["single.frozen_inputs"].get("skipped")
    assert by_id["p1a.raw_receipts"].get("skipped") is True
    assert SD.verify_single_report(root, out)["ok"] is True


def test_v469_missing_anchor_receipt_is_not_accepted(tmp_path, monkeypatch):
    _ledger_env(monkeypatch, tmp_path)
    root, out, _ = fx._make_repo(tmp_path, version="465")
    assert SD.finalize_single_report(root, out, AREA, CODE, DAY)["passed"] is True
    seal = json.loads((out / C.SEAL_NAME).read_text(encoding="utf-8"))
    receipt = out / C.ANCHOR_RECEIPT_NAME
    C.set_readonly(receipt, False)
    receipt.unlink()
    ds_path = out / C.DELIVERY_STATE_NAME
    C.set_readonly(ds_path, False)
    ds = json.loads(ds_path.read_text(encoding="utf-8"))
    ds.update({"anchored": False, "external_trusted": False, "anchor_level": "none",
               "anchor_state": "unanchored", "delivery_state": "sealed_unanchored"})
    ds_path.write_text(json.dumps(ds, ensure_ascii=False), encoding="utf-8")
    # 最终 verify 不得接受删回执后的初始 unanchored 伪态。
    d = SD.verify_single_report(root, out)
    assert d["ok"] is False and d["anchored"] is False, d
    assert d["anchor_state"] == "unavailable", d
    assert any("缺少" in str(e) and "回执" in str(e) for e in d["errors"]), d["errors"]
    # 显式初始签发阶段模拟仍可识别该形状（但最终 verify 默认不打开）。
    init = anchor_manager.verify_current(root, out, seal,
                                         allow_unregistered_initial=True)
    assert init["ok"] is True and init.get("initial_unregistered") is True, init


def test_v469_subprocess_crash_after_passed_report_not_published(tmp_path, monkeypatch):
    """子进程写 passed 报告后、seal 前崩溃：父进程必须拒绝发布（rc/seal_issued/seal）。"""
    _ledger_env(monkeypatch, tmp_path)
    root, out, _ = fx._make_repo(tmp_path, version="465")
    sd_copy = root / "single_delivery.py"
    src = sd_copy.read_text(encoding="utf-8")
    needle = "    audit_sha = C.sha256_bytes(audit_bytes)\n"
    assert src.count(needle) == 1
    inject = (
        "    if os.environ.get('REPRO_CRASH_BEFORE_SEAL') == '1':\n"
        "        raise RuntimeError('crash after passed audit_report before seal')\n"
    )
    sd_copy.write_text(src.replace(needle, inject + needle, 1), encoding="utf-8")
    monkeypatch.setenv("REPRO_CRASH_BEFORE_SEAL", "1")
    # 仅给旧 IIA_AUDIT_INPROCESS 不允许绕过生产子进程。
    monkeypatch.setenv("IIA_AUDIT_INPROCESS", "1")
    monkeypatch.delenv(SD.TEST_INPROCESS_ENV, raising=False)
    res = SD.finalize_single_report(root, out, AREA, CODE, DAY)
    assert res["passed"] is False, res.get("audit")
    assert res["audit"].get("seal_issued") is False, res["audit"]
    assert not (out / C.SEAL_NAME).exists()
    assert any(c["id"] == "single.delivery.issued" and not c["ok"]
               for c in res["audit"].get("checks", [])), res["audit"]
    assert SD.verify_single_report(root, out)["ok"] is False


def test_v469_guard_abort_restores_full_dir_and_commit_cleans_backup(tmp_path, monkeypatch):
    _ledger_env(monkeypatch, tmp_path)
    monkeypatch.setenv("IIA_AUDIT_INPROCESS", "1")
    monkeypatch.setenv(SD.TEST_INPROCESS_ENV, "1")
    root, out, _ = fx._make_repo(tmp_path, version="465")
    old = SD.finalize_single_report(root, out, AREA, CODE, DAY)
    assert old["passed"] is True, old.get("audit")
    old_seal = (out / C.SEAL_NAME).read_bytes()

    guard = SD.begin_single_build(root, out)
    (out / "new_extra.txt").write_text("new generation only\n", encoding="utf-8")
    dm = out / "display_manifest.json"
    C.set_readonly(dm, False)
    dm_obj = json.loads(dm.read_text(encoding="utf-8"))
    dm_obj["html_sha256"] = "0" * 64
    dm.write_text(json.dumps(dm_obj, ensure_ascii=False), encoding="utf-8")
    failed = SD.finalize_single_report(root, out, AREA, CODE, DAY, guard=guard)
    assert failed["passed"] is False, failed.get("audit")
    SD.abort_single_build(guard)
    assert (out / C.SEAL_NAME).read_bytes() == old_seal
    assert not (out / "new_extra.txt").exists()
    assert SD.verify_single_report(root, out)["ok"] is True

    # 异常路径：build_single_manifest 抛错也必须由 finalize 自身回滚旧包。
    guard2 = SD.begin_single_build(root, out)
    ev = next(out.glob("single_oracle_evidence_*.json"))
    C.set_readonly(ev, False)
    ev.unlink()
    with pytest.raises(RuntimeError):
        SD.finalize_single_report(root, out, AREA, CODE, DAY, guard=guard2)
    assert (out / C.SEAL_NAME).read_bytes() == old_seal
    assert ev.is_file()
    assert SD.verify_single_report(root, out)["ok"] is True

    # 成功路径：调用方 commit 后两份 guard 备份都清理。
    guard3 = SD.begin_single_build(root, out)
    ws_backup = getattr(guard3, "_single_backup", None)
    wb_backup = getattr(guard3, "backup_dir", None)
    assert ws_backup is not None and ws_backup.is_dir()
    res3 = SD.finalize_single_report(root, out, AREA, CODE, DAY, guard=guard3)
    assert res3["passed"] is True, res3.get("audit")
    SD.commit_single_build(guard3)
    assert not ws_backup.exists()
    assert wb_backup is None or not pathlib.Path(wb_backup).exists()
    assert not (out / C.BUILDING_NAME).exists()
    assert SD.verify_single_report(root, out)["ok"] is True


@contextlib.contextmanager
def _local_calendar_and_data_site():
    """同一 localhost server 提供官方日历页面形状 + 4 个 P1a 数据端点。"""
    class Handler(cal_fx._Handler):
        def do_POST(self):  # noqa: N802
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                self.rfile.read(n)
            self.path = urllib.parse.urlsplit(self.path).path
            self.do_GET()

    srv = cal_fx._Server(("127.0.0.1", 0), Handler)
    srv.routes = dict(cal_fx.default_pages())
    ok_headers = {"Content-Type": "application/json; charset=utf-8"}
    ok_body = json.dumps({"ok": True, "data": []}).encode("utf-8")
    for path in ("/cn/index/fundamental", "/cn/index/fs", "/cn/index/fs/non_financial",
                 "/cn/tracking-fund", "/cn/index",
                 "/csindex-home/indexInfo/index-basic-info/000300"):
        srv.routes[path] = (200, ok_headers, ok_body)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        yield srv, f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        try:
            srv.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            srv.server_close()
        except Exception:  # noqa: BLE001
            pass


def test_v469_default_run_auto_trace_and_full_sealed_evidence(tmp_path, monkeypatch):
    """正式默认无 --out、无 env：取数前自动 trace；最终 seal 必须含全部新证据。"""
    import run as run_mod
    import index_universe

    run_mod.config.ensure_utf8_stdio()
    root = tmp_path / "repo"
    fx._copy_modules(root)  # 当前 VERSION（469）
    daily_rows, fin_rows, cutoff = oracle_fx._offline_fixture(300)
    daily = contracts.normalize_daily(daily_rows, code=CODE)
    fin, fin_stats = contracts.normalize_fin(fin_rows, code=CODE, area=AREA)

    with _local_calendar_and_data_site() as (srv, base):
        cal_fx._make_calendar(root, base)  # root/market_calendar.json -> local URLs

        class FakeDS:
            rotate_log: list[str] = []

            def __init__(self, *a, **k):
                pass

            def _tap(self, path, payload=None):
                url = base + path
                if payload is None:
                    req = urllib.request.Request(url, method="GET")
                else:
                    req = urllib.request.Request(
                        url, data=json.dumps(payload).encode("utf-8"),
                        headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=5) as r:
                    r.read()

            def fetch_fundamental(self, code, s, e, area=None, **kw):
                for i in range(3):
                    self._tap("/cn/index/fundamental", {
                        "stockCodes": ["000300"], "metricsList": ["pe_ttm"],
                        "startDate": f"2024-0{i + 1}-01",
                        "endDate": f"2024-0{i + 1}-28",
                    })
                return run_mod.data_source.FetchResult(
                    ok=True, daily=list(daily), data_through=cutoff)

            def fetch_fs(self, code, s, e, **kw):
                for i in range(3):
                    self._tap("/cn/index/fs/non_financial", {
                        "stockCodes": ["000300"], "metricsList": ["q.ps.toi.ttm"],
                        "startDate": f"2024-0{i + 1}-01",
                        "endDate": f"2024-0{i + 1}-28",
                    })
                return run_mod.data_source.FetchResult(
                    ok=True, fin=list(fin), fin_stats=dict(fin_stats),
                    fs_table_type="non_financial")

            def fetch_index_meta(self, code, area=None):
                self._tap("/cn/index", {"pageIndex": 1, "pageSize": 100})
                self._tap("/cn/index", {"stockCodes": ["000300"]})
                self._tap("/csindex-home/indexInfo/index-basic-info/000300")
                return run_mod.data_source.FetchResult(ok=False, reason="fixture")

            def fetch_tracking_funds(self, code, area=None):
                self._tap("/cn/tracking-fund", {"stockCodes": ["000300"]})
                return run_mod.data_source.FetchResult(ok=False, reason="fixture")

        info = index_universe.IndexInfo(
            area=AREA, code=CODE, name="沪深300", fs_table_type="non_financial")
        monkeypatch.setattr(run_mod.data_source, "DataSource", FakeDS)
        monkeypatch.setattr(run_mod.scheme_enrich, "fetch", lambda *a, **k: {})
        monkeypatch.setattr(run_mod.config, "token_status", lambda: {})
        monkeypatch.setattr(run_mod.precompute, "cache_status", lambda a, c: [])
        monkeypatch.setattr(run_mod.precompute, "backend", lambda: "json")
        monkeypatch.setattr(run_mod, "resolve_detail",
                            lambda q: (AREA, CODE, info, "test-fixture"))
        orig_infer = p1a_trace.infer_source

        def fake_infer(url):
            full = url.full_url if isinstance(url, urllib.request.Request) else str(url)
            if "/index/fundamental" in full:
                return "lixinger_index"
            if "/index/fs" in full:
                return "lixinger_fs"
            if "tracking-fund" in full:
                return "lixinger_tracking"
            if "/index" in full and "csindex" not in full:
                return "lixinger_meta"
            return orig_infer(url)

        monkeypatch.setattr(p1a_trace, "infer_source", fake_infer)
        monkeypatch.setattr(run_mod.config, "BASE_DIR", root)
        monkeypatch.setattr(run_mod.config, "REPORTS_DIR", root / "reports")
        ledger = tmp_path / "anchor_ledger.jsonl"
        monkeypatch.setenv("IIA_ANCHOR_LEDGER", str(ledger))
        monkeypatch.delenv("IIA_P1A_TRACE_DIR", raising=False)
        monkeypatch.delenv("IIA_SINGLE_SEALED", raising=False)
        monkeypatch.delenv("IIA_AUDIT_INPROCESS", raising=False)
        monkeypatch.delenv(SD.TEST_INPROCESS_ENV, raising=False)
        orig_uninstall = p1a_trace.uninstall
        try:
            res = run_mod.run("000300", bootstrap_rounds=5, max_quarters=4,
                              backtest=True)
        finally:
            orig_uninstall()

        assert res.ok is True, res.reason
        trace_env = os.environ.get("IIA_P1A_TRACE_DIR", "")
        assert trace_env and pathlib.Path(trace_env).is_dir(), trace_env
        assert pathlib.Path(trace_env).resolve().is_relative_to(
            (root / ".iia_traces").resolve()), trace_env
        day = cutoff.strftime("%Y%m%d")
        target = root / "reports_single" / AREA / CODE / day
        assert res.single_seal == str(target / "seal.json")
        for name in ("single_oracle_audit.json", "single_oracle_inputs_000300_%s.json.gz" % day,
                     "display_manifest.json", "birth_certificates.json",
                     "p1a_raw_receipts.json", "p1a_raw_archive_manifest.json",
                     "calendar_provenance_report.json", "calendar_sources/capture.json"):
            assert (target / name).is_file(), name
        detail = SD.verify_single_report(root, target)
        assert detail["ok"] is True, detail["errors"]
        audit = json.loads((target / "audit_report.json").read_text(encoding="utf-8"))
        by_id = {c["id"]: c for c in audit["checks"]}
        for cid in ("single.p0.oracle_audit", "single.frozen_inputs",
                    "single.display_manifest", "single.birth_certificates",
                    "p1a.raw_receipts", "p1a.raw_archive_manifest",
                    "calendar.provenance"):
            assert by_id[cid]["ok"] is True and not by_id[cid].get("skipped"), (cid, by_id[cid])


def test_v469_main_help_documents_out_and_trace(capsys):
    import run as run_mod
    with pytest.raises(SystemExit):
        run_mod.main(["--help"])
    out = capsys.readouterr().out
    assert "IIA_SINGLE_SEALED=1" in out and "reports_single" in out
    assert "IIA_P1A_TRACE_DIR" in out and "自动创建 P1a trace" in out
    assert "默认回测参数" in out


def test_v469_formal_seal_rejects_nondefault_backtest_params(tmp_path, monkeypatch):
    import run as run_mod
    import index_universe
    info = index_universe.IndexInfo(
        area=AREA, code=CODE, name="沪深300", fs_table_type="non_financial")
    monkeypatch.setattr(run_mod, "resolve_detail",
                        lambda q: (AREA, CODE, info, "test-fixture"))
    monkeypatch.setattr(run_mod.config, "BASE_DIR", tmp_path)
    monkeypatch.delenv("IIA_P1A_TRACE_DIR", raising=False)
    monkeypatch.delenv("IIA_SINGLE_SEALED", raising=False)
    with pytest.raises(ValueError, match="默认回测参数"):
        run_mod.run("000300", backtest=False)
    with pytest.raises(ValueError, match="默认回测参数"):
        run_mod.run("000300", bt_bounds=(10, 20, 30, 40))
    # 显式未封存/离线/合成不受 B4 限制（不会进入这里的参数拒绝）。
    assert run_mod._formal_single_seal_requested(
        synthetic=False, offline=True, out_dir=None) is False
    assert run_mod._formal_single_seal_requested(
        synthetic=True, offline=False, out_dir=None) is False
    assert run_mod._formal_single_seal_requested(
        synthetic=False, offline=False, out_dir=tmp_path / "custom") is False
    monkeypatch.setenv("IIA_SINGLE_SEALED", "1")
    with pytest.raises(ValueError, match="默认回测参数"):
        run_mod.run("000300", backtest=False, out_dir=tmp_path / "out-custom")
