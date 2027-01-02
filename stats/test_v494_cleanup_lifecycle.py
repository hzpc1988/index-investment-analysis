# -*- coding: utf-8 -*-
"""v494 `.iia_traces` 生命周期回归（第六版清单）。

覆盖：
- 报告清理后再按剩余引用扫描 trace：旧报告删除后，其独占引用的 trace 在同一
  `_collect(..., apply=True)` 流程内删除；最新报告仍引用的 trace（含 atlas-live）保留。
- 不再有 atlas-live 永久豁免与基于 mtime 的 24 小时宽限。
- 自动 trace 名内嵌 PID：存活进程的 trace 跳过并记录 active_skipped；已退出 PID
  的未引用 trace 按普通候选清理。
- `.building` 仍整批拒绝并失败；`IIA_P1A_TRACE_DIR` 当前指向的 trace 仍受保护；
  顶层链接与候选树内链接均拒绝且不越界删除指向物。
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

import pytest


def _write_trace(root: pathlib.Path, name: str,
                 *, body: bytes = b"trace-fixture") -> pathlib.Path:
    td = root / ".iia_traces" / name
    (td / "raw").mkdir(parents=True, exist_ok=True)
    (td / "raw" / "receipt.bin").write_bytes(body)
    return td


def _stub_official(monkeypatch) -> None:
    import iia_cleanup

    monkeypatch.setattr(iia_cleanup, "_run_official", lambda repo, args: (0, "stub"))


def _hygiene(latest: str, old: list[str]) -> dict:
    return {
        "cleanup_allowed": True, "cleanup_blockers": [],
        "latest_group": latest, "complete_groups": [*old, latest],
        "old_groups": list(old), "obsolete_groups": [],
        "single_groups": [], "single_latest": {}, "single_obsolete_groups": [],
        "warnings": [], "errors": [],
    }


def _make_reports_atlas(root: pathlib.Path, day: str, trace_rel: str) -> pathlib.Path:
    out = root / "reports_atlas" / day
    out.mkdir(parents=True, exist_ok=True)
    (out / "seal.json").write_text("{}", encoding="utf-8")
    (out / "build_info.json").write_text(
        json.dumps({"trace_dir": trace_rel}, ensure_ascii=False), encoding="utf-8")
    return out


def _stub_light_verify(monkeypatch) -> list[str]:
    """离线替换删前轻量复验（不读真实签名/锚账本），返回被验旧组列表。"""
    import report_verify

    verified: list[str] = []

    def _verify(root, out, **kwargs):
        verified.append(pathlib.Path(out).name)
        return {"ok": True, "integrity_ok": True, "anchor_state": "unanchored"}

    monkeypatch.setattr(report_verify, "verify_sealed_light", _verify)
    return verified


def _make_dir_link(link: pathlib.Path, target: pathlib.Path) -> bool:
    """Windows 用真实 junction，其他平台用目录 symlink；失败返回 False。"""
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        try:
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
            return os.path.lexists(link)
        except Exception:  # noqa: BLE001
            try:
                r = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(link), str(target)],
                    capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=30)
                return r.returncode == 0 and os.path.lexists(link)
            except Exception:  # noqa: BLE001
                return False
    try:
        os.symlink(str(target), str(link), target_is_directory=True)
        return True
    except OSError:
        return False


def _remove_link(link: pathlib.Path) -> None:
    try:
        if link.is_symlink():
            link.unlink()
        elif link.exists():
            link.rmdir()
    except OSError:
        pass


def _exited_pid() -> int:
    """启动一个短命子进程并等它退出，返回已退出（当前不存活）的真实 PID。"""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        pid = proc.pid
        proc.wait(timeout=30)
        return pid
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=30)


def test_v494_old_report_trace_deleted_same_round_latest_reference_kept(
        tmp_path, monkeypatch):
    import iia_cleanup

    root = tmp_path / "repo"
    old_day, latest_day = "20261218", "20261219"
    old_trace = _write_trace(root, "old-report-shared")
    atlas_live = _write_trace(root, "atlas-live")
    _make_reports_atlas(root, old_day, ".iia_traces/old-report-shared")
    _make_reports_atlas(root, latest_day, ".iia_traces/atlas-live")
    monkeypatch.delenv("IIA_P1A_TRACE_DIR", raising=False)
    _stub_official(monkeypatch)
    verified = _stub_light_verify(monkeypatch)

    trace_report: dict = {}
    actions, failures, *_ = iia_cleanup._collect(
        root, _hygiene(latest_day, [old_day]), True, False, trace_report=trace_report)

    assert failures == []
    assert verified == [old_day], "旧报告必须先通过删前轻量复验"
    assert not (root / "reports_atlas" / old_day).exists()
    assert (root / "reports_atlas" / latest_day).is_dir()
    assert not old_trace.exists(), "本轮删除的旧报告引用 trace 未同轮回收"
    assert atlas_live.is_dir(), "仍被最新报告引用的 atlas-live 必须保留"

    old_report_idx = next(i for i, a in enumerate(actions)
                          if a[0] == "旧报告组" and a[1] == f"reports_atlas/{old_day}")
    old_trace_idx = next(i for i, a in enumerate(actions)
                         if a[0] == "未引用trace" and a[1] == ".iia_traces/old-report-shared")
    assert old_report_idx < old_trace_idx, "trace 清理必须发生在报告清理之后"
    assert not any(a[1] == ".iia_traces/atlas-live" for a in actions)

    assert trace_report["mode"] == "apply" and trace_report["checked"] is True
    assert trace_report["referenced_names"] == ["atlas-live"]
    assert trace_report["kept_referenced"] == ["atlas-live"]
    assert trace_report["deleted"] == ["old-report-shared"]
    assert trace_report["active_skipped"] == []
    assert trace_report["errors"] == []
    assert trace_report["pre_delete_recheck"] is True
    assert trace_report["post_delete_recheck"] is True
    assert trace_report["post_delete_recheck_ok"] is True


def test_v494_report_kept_by_failed_light_verify_still_protects_trace(
        tmp_path, monkeypatch):
    import iia_cleanup
    import report_verify

    root = tmp_path / "repo"
    old_day, latest_day = "20261218", "20261219"
    old_trace = _write_trace(root, "failed-verify-trace")
    _make_reports_atlas(root, old_day, ".iia_traces/failed-verify-trace")
    _make_reports_atlas(root, latest_day, ".iia_traces/other")
    monkeypatch.delenv("IIA_P1A_TRACE_DIR", raising=False)
    _stub_official(monkeypatch)
    monkeypatch.setattr(
        report_verify, "verify_sealed_light",
        lambda *a, **k: {"ok": False, "integrity_ok": False, "anchor_state": "invalid"})

    trace_report: dict = {}
    actions, failures, *_ = iia_cleanup._collect(
        root, _hygiene(latest_day, [old_day]), True, False, trace_report=trace_report)

    assert (root / "reports_atlas" / old_day).is_dir(), "删前复验失败的旧报告必须保留"
    assert old_trace.is_dir(), "复验失败而保留的报告仍引用该 trace，必须继续保护"
    assert any("删前轻量复验未通过" in f for f in failures)
    assert not any(a[0] == "未引用trace" for a in actions)
    assert "failed-verify-trace" in trace_report["referenced_names"]
    assert trace_report["kept_referenced"] == ["failed-verify-trace"]
    assert trace_report["deleted"] == []


def test_v494_recent_mtime_and_unreferenced_atlas_live_are_cleaned(tmp_path, monkeypatch):
    import iia_cleanup

    root = tmp_path / "repo"
    recent = _write_trace(root, "just-written")
    atlas_live = _write_trace(root, "atlas-live")
    for p in (recent, atlas_live):
        os.utime(p, None)  # mtime = 现在：旧实现会因 24h 宽限跳过
    monkeypatch.delenv("IIA_P1A_TRACE_DIR", raising=False)
    _stub_official(monkeypatch)

    assert not hasattr(iia_cleanup, "TRACE_PROTECTED_NAMES")
    assert not hasattr(iia_cleanup, "TRACE_ACTIVE_GRACE_SECONDS")

    trace_report: dict = {}
    actions, failures, *_ = iia_cleanup._collect(
        root, None, True, False, trace_report=trace_report)

    assert failures == []
    assert not recent.exists(), "mtime 很新的未引用 trace 也必须清理"
    assert not atlas_live.exists(), "未再被引用的 atlas-live 按普通未引用项清理"
    # apply 成功删除后 candidates 会逐个清空；用 deleted 记录本轮回收项。
    assert trace_report["candidates"] == []
    assert trace_report["deleted"] == ["atlas-live", "just-written"]
    assert trace_report["active_skipped"] == []
    assert "recent_skipped" not in trace_report
    assert trace_report["post_delete_recheck"] is True
    assert trace_report["post_delete_recheck_ok"] is True
    assert {a[1] for a in actions} == {".iia_traces/atlas-live", ".iia_traces/just-written"}


def test_v494_live_pid_auto_traces_skipped_and_exited_pid_cleaned(tmp_path, monkeypatch):
    import iia_cleanup

    own_pid = os.getpid()
    dead_pid = _exited_pid()
    assert iia_cleanup._trace_pid_from_name(
        f"atlas-attempt-20261230-120000-{own_pid}") == own_pid
    assert iia_cleanup._trace_pid_from_name(
        f"single-20261230-120001-{dead_pid}-abcd1234") == dead_pid
    assert iia_cleanup._trace_pid_from_name("atlas-live") is None
    assert iia_cleanup._trace_pid_from_name("atlas-attempt-reuse5") is None
    assert iia_cleanup._trace_pid_from_name(
        "atlas-attempt-20261230-120000-123-extra") is None
    assert iia_cleanup._trace_pid_alive(own_pid) is True
    assert iia_cleanup._trace_pid_alive(dead_pid) is False

    root = tmp_path / "repo"
    live_atlas = f"atlas-attempt-20261230-120000-{own_pid}"
    live_single = f"single-20261230-120001-{own_pid}-abcd1234"
    dead_atlas = f"atlas-attempt-20261230-120002-{dead_pid}"
    dead_single = f"single-20261230-120003-{dead_pid}-wxyz5678"
    live_paths = [_write_trace(root, live_atlas), _write_trace(root, live_single)]
    dead_paths = [_write_trace(root, dead_atlas), _write_trace(root, dead_single)]
    monkeypatch.delenv("IIA_P1A_TRACE_DIR", raising=False)
    _stub_official(monkeypatch)

    trace_report: dict = {}
    actions, failures, *_ = iia_cleanup._collect(
        root, None, True, False, trace_report=trace_report)

    assert failures == []
    assert all(p.is_dir() for p in live_paths), "存活 PID 的未引用自动 trace 必须跳过"
    assert all(not p.exists() for p in dead_paths), "已退出 PID 的未引用自动 trace 必须清理"
    assert trace_report["active_skipped"] == sorted([live_atlas, live_single])
    assert trace_report["active_skipped_pids"] == {live_atlas: own_pid, live_single: own_pid}
    assert trace_report["deleted"] == sorted([dead_atlas, dead_single])
    assert trace_report["unsafe_skipped"] == []
    assert trace_report["errors"] == []
    assert {a[1] for a in actions} == {
        f".iia_traces/{dead_atlas}", f".iia_traces/{dead_single}"}


def test_v494_building_marker_still_refuses_whole_trace_batch(tmp_path, monkeypatch):
    import iia_cleanup

    root = tmp_path / "repo"
    trace = _write_trace(root, "unreferenced-under-build")
    building = root / "reports_atlas" / "20261219"
    building.mkdir(parents=True)
    (building / ".building").write_text("building", encoding="utf-8")
    monkeypatch.delenv("IIA_P1A_TRACE_DIR", raising=False)
    _stub_official(monkeypatch)

    trace_report: dict = {}
    actions, failures, *_ = iia_cleanup._collect(
        root, None, True, False, trace_report=trace_report)

    assert trace.exists(), ".building 存在时必须整批保留 trace"
    assert any(".building" in f for f in failures)
    assert any("活动保护" in f for f in failures)
    assert trace_report["aborted"]
    assert trace_report["active_markers"] == ["reports_atlas/20261219/.building"]
    assert trace_report["candidates"] == [] and trace_report["deleted"] == []
    assert not any(a[0] == "未引用trace" for a in actions)


def test_v494_env_trace_dir_is_still_protected(tmp_path, monkeypatch):
    import iia_cleanup

    root = tmp_path / "repo"
    protected = _write_trace(root, "env-active")
    monkeypatch.setenv("IIA_P1A_TRACE_DIR", str(protected))
    _stub_official(monkeypatch)

    trace_report: dict = {}
    _actions, failures, *_ = iia_cleanup._collect(
        root, None, True, False, trace_report=trace_report)

    assert failures == []
    assert protected.is_dir(), "IIA_P1A_TRACE_DIR 当前指向的 trace 必须保留"
    assert trace_report["protected_names"] == ["env-active"]
    assert trace_report["deleted"] == []
    assert "env-active" not in trace_report["candidates"]


def test_v494_top_level_link_and_nested_escape_are_refused(tmp_path, monkeypatch):
    import iia_cleanup

    root = tmp_path / "repo"
    base = root / ".iia_traces"
    base.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "keep.txt"
    victim.write_text("outside", encoding="utf-8")

    top_link = base / "top-link"
    nested = _write_trace(root, "nested-trace")
    nested_link = nested / "escape-link"
    if not _make_dir_link(top_link, outside):
        pytest.skip("当前环境无法创建 junction/symlink")
    if not _make_dir_link(nested_link, outside):
        _remove_link(top_link)
        pytest.skip("当前环境无法创建 junction/symlink")
    try:
        monkeypatch.delenv("IIA_P1A_TRACE_DIR", raising=False)
        _stub_official(monkeypatch)
        trace_report: dict = {}
        actions, failures, *_ = iia_cleanup._collect(
            root, None, True, False, trace_report=trace_report)

        assert victim.is_file() and victim.read_text(encoding="utf-8") == "outside"
        assert os.path.lexists(top_link), "拒绝项不得删除链接本身"
        assert nested.is_dir()
        assert trace_report["unsafe_skipped"] == ["nested-trace", "top-link"]
        assert trace_report["deleted"] == []
        assert trace_report["candidates"] == []
        refused = [f for f in failures if f.startswith("未引用trace: 拒绝")]
        assert len(refused) == 2, failures
        assert all("链接/重解析点" in f for f in refused)
        assert not any(a[0] == "未引用trace" for a in actions)
    finally:
        _remove_link(nested_link)
        _remove_link(top_link)
