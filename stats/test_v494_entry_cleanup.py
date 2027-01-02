# -*- coding: utf-8 -*-
"""v494：补齐第六版清单的 token 自动恢复与入口收敛回归。"""
from __future__ import annotations

import pathlib
import types

import pytest

BASE = pathlib.Path(__file__).resolve().parent.parent


def _isolate_tokens(tmp_path, monkeypatch):
    import config
    import token_pool
    import token_restore

    monkeypatch.delenv(config.TOKEN_ENV, raising=False)
    monkeypatch.delenv(token_restore.ENV_FILE, raising=False)
    monkeypatch.delenv(token_restore.ENV_URL, raising=False)
    monkeypatch.setattr(config, "TOKEN_FILE_CANDIDATES", ())
    monkeypatch.setattr(config, "TOKEN_JSON_CANDIDATES", ())
    monkeypatch.setattr(token_pool, "MAIN", tmp_path / "missing_main")
    monkeypatch.setattr(token_restore, "_RESTORE_ATTEMPTED", False)
    return config, token_restore


def test_v494_missing_token_restores_once_then_directly_errors(tmp_path, monkeypatch):
    config, tr = _isolate_tokens(tmp_path, monkeypatch)
    calls: list[int] = []
    fake = "a" * 36

    def restore():
        calls.append(1)
        monkeypatch.setenv(config.TOKEN_ENV, fake)
        return True, "restored"

    monkeypatch.setattr(tr, "auto_restore", restore)
    assert config.read_token() == fake
    assert calls == [1]

    monkeypatch.delenv(config.TOKEN_ENV, raising=False)
    with pytest.raises(config.TokenMissing) as ei:
        config.read_token()
    assert "自动恢复未成功" in str(ei.value)
    assert calls == [1], "一次分析运行中自动恢复最多尝试一次"


def test_v494_missing_token_reports_restore_failure_directly(tmp_path, monkeypatch):
    config, tr = _isolate_tokens(tmp_path, monkeypatch)
    calls: list[int] = []

    def restore():
        calls.append(1)
        return False, "未设置私有来源"

    monkeypatch.setattr(tr, "auto_restore", restore)
    with pytest.raises(config.TokenMissing) as ei:
        config.read_token()
    msg = str(ei.value)
    assert "未找到理杏仁 token" in msg and "自动恢复未成功" in msg
    assert "未设置私有来源" in msg
    assert calls == [1]


def test_v494_non_analysis_security_scan_never_triggers_token_restore(tmp_path, monkeypatch):
    config, tr = _isolate_tokens(tmp_path, monkeypatch)
    calls: list[int] = []

    def restore():
        calls.append(1)
        return False, "未设置私有来源"

    monkeypatch.setattr(tr, "auto_restore", restore)
    with pytest.raises(config.TokenMissing):
        config.read_token(allow_restore=False)
    assert calls == [], "只读凭据扫描不得触发分析入口的自动恢复"

    with pytest.raises(config.TokenMissing):
        config.read_token()
    assert calls == [1], "分析入口路径仍最多尝试一次"

    import check_no_secret

    seen: list[bool] = []

    def fake_read_token(*, allow_restore=True):
        seen.append(allow_restore)
        return "f" * 36

    monkeypatch.setattr(config, "read_token", fake_read_token)
    assert check_no_secret._load_forbidden_fragments() == ["f" * 8]
    assert seen == [False], "check_no_secret 只能只读 token，不得触发恢复"


def test_v494_remote_sync_has_no_autosync_entry_and_skill_marks_it_internal():
    rs = (BASE / "remote_sync.py").read_text(encoding="utf-8")
    assert "cmd_autosync" not in rs
    assert "autosync-install" not in rs
    assert "sync_now" not in rs
    skill = (BASE / "SKILL.md").read_text(encoding="utf-8")
    assert "remote_sync.py push" not in skill
    assert "`remote_sync.py`" in skill and "不是用户入口" in skill


def test_v494_removed_entrypoints_are_absent_and_token_restore_has_no_cli():
    removed = (
        "iia", "serve.py", "docs_sync.py", "token_probe.py", "install_probe.py",
        "token_pool_cli.py", "onboarding_check.py", "install_shell.py",
        "_shellhook.py", "shellhook.rc", "publish.py", "gsync.py",
        "bump_version.py",
    )
    assert not [name for name in removed if (BASE / name).exists()]
    import token_restore

    assert not hasattr(token_restore, "main")
    assert not hasattr(token_restore, "argparse")
    manifest = (BASE / "manifest.json").read_text(encoding="utf-8")
    assert "install_shell.py" not in manifest and "shellhook.rc" not in manifest
    setup = (BASE / "setup.ps1").read_text(encoding="utf-8")
    assert "onboarding_check.py" not in setup and "--from-file" not in setup


def test_v494_run_removes_unsealed_auto_trace_but_keeps_sealed(tmp_path, monkeypatch):
    import run as run_mod

    trace = tmp_path / "auto-trace"
    trace.mkdir()
    (trace / "p1a_transactions.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(run_mod, "_ensure_single_data_trace", lambda **kw: trace)

    def boom(*a, **k):
        raise RuntimeError("取数失败")

    monkeypatch.setattr(run_mod, "_run_impl", boom)
    with pytest.raises(RuntimeError, match="取数失败"):
        run_mod.run("沪深300")
    assert not trace.exists(), "失败/未封存的自动 trace 同轮清理"

    trace.mkdir()
    seal = tmp_path / "seal.json"
    seal.write_text("{}", encoding="utf-8")
    out = types.SimpleNamespace(single_seal=str(seal))
    monkeypatch.setattr(run_mod, "_run_impl", lambda *a, **k: out)
    assert run_mod.run("沪深300") is out
    assert trace.exists(), "已封存报告引用的自动 trace 保留"


def test_v494_atlas_auto_trace_cleanup_is_reported_not_silent(tmp_path, monkeypatch):
    import atlas

    trace = tmp_path / "auto-atlas"
    trace.mkdir()
    (trace / "raw").mkdir()
    (trace / "raw" / "x.bin").write_bytes(b"x")
    monkeypatch.setattr(atlas, "_AUTO_ATTEMPT_TRACE_DIR", trace)
    monkeypatch.setenv("IIA_P1A_TRACE_DIR", str(trace))
    # 不引用它的报告目录：清理应直接生效并清掉环境变量。
    monkeypatch.setattr(atlas, "BASE", tmp_path)
    atlas._finish_auto_attempt_trace()
    assert not trace.exists()
    assert "IIA_P1A_TRACE_DIR" not in __import__("os").environ
