#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v393 评审安全/可靠性修复的回归测试（R-03/R-10/R-11/M-11/M-12/M-13/L-06/L-07）。

全部在仓库内 `.test_tmp/<uuid>` 的临时目录或本地回环中运行：不联网、不读取
真实凭据、不删除工作区真实文件。假 token 都在运行时拼接，避免扫描器自噪声。
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import threading
import time
import types
import uuid

import pytest

BASE = pathlib.Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))


def _fake_gitee_token() -> str:
    return "FAKEGITEE" + "PAT" + "0123456789" + "abcdefABCDEF"


def _fake_serve_token() -> str:
    return "FAKESERVE" + "SECRET" + "0123456789abcdef"


def _fake_bearer_token() -> str:
    return "FAKEBearer" + "Token" + "AbCdEfGhIjKlMnOpQrStUvWxYz012345"


#: 仅用于 127.0.0.1 回环 TLS 探针的自签名证书/私钥（base64 存放，避免测试文件
#: 自身出现 PEM 私钥头触发凭据扫描）。不是任何真实服务的凭据。
_TLS_CERT_B64 = "LS0tLS1CRUdJTiBDRVJUSUZJQ0FURS0tLS0tDQpNSUlDK1RDQ0FlR2dBd0lCQWdJVU9mYlFkWFRlTjlMNThqeGJ4ZG8yMmNCVFJTOHdEUVlKS29aSWh2Y05BUUVMDQpCUUF3RkRFU01CQUdBMVVFQXd3Sk1USTNMakF1TUM0eE1CNFhEVEkyTVRJeE56QXhNemd6TVZvWERUSTNNREV4DQpOakF4TXpnek1Wb3dGREVTTUJBR0ExVUVBd3dKTVRJM0xqQXVNQzR4TUlJQklqQU5CZ2txaGtpRzl3MEJBUUVGDQpBQU9DQVE4QU1JSUJDZ0tDQVFFQXRxdS9iVlltZzRKQ1JlRFhHazF0Y0tVeE5nT05aTHBqcUZLVHA3U2xWNGdzDQpaU2xlb3I4K0hvK3NJZHJ1c2Npb00reGk0aHZva1FHRnI3UVc2VzU3NFBJNVZ4dEx0dVVoM1BWcCt0UldRbDZPDQpTQnl5TzBvVnVZVEVPV0FHN3hhcDl5UjlDUkhGVlJaSk05ZDIyQ2Q5SGlVQTNsbi8yZitrSVhHRGZldW5qTWNwDQpkamNzMmtSeHd0MmtTRWVBZlBlcVBIU0VhejdxUzJkUVVtakcyT1ZOY0RzdDZTa3VhWDZaQ1JlVXBNWm0rRUZNDQpWMk9helpVcnhSM2dyc09Mak04Qm9DU2FCT1JSZnppOVk2a2xoeWNUTU5hVjBLZUhaYkxwemY0V1JEUHMzRzFHDQp1NzJ1c0dkcTNPei8wU1ZBYmRGWDNKVDNOdjBETnUrZGJFc2dXcGh4cHdJREFRQUJvME13UVRBZEJnTlZIUTRFDQpGZ1FVMnM3S2NhdHJpd0xxM1J6WCtwalJHZWdVRXVRd0R3WURWUjBUQVFIL0JBVXdBd0VCL3pBUEJnTlZIUkVFDQpDREFHaHdSL0FBQUJNQTBHQ1NxR1NJYjNEUUVCQ3dVQUE0SUJBUUFJdFdPYnRlck1UU2hQUFk0RnVneW5MbnlzDQo5L2ZqNDNzSUhyYkFRU1JtQ0p4SEpEMitIb0ZTa1VQUHVrc1RtUWEvSnNCaTBDZmQ3TUtMZkdVUHRHN1Y1clcrDQpQOGFHcmpOd3VTUS9NV25ZQ01OY3E4RXhnRUUwZUMydGxDQVpMNUQxUUljM1ZDZlkzRm9BakdmZGJ4Z0srbkpwDQpZYmtuSmJLMDV1cHJMUFNjUHJqdWxWT3Z0VFlBTzJnUGl0d2hBZ1ZoTFE5S3ZGU0p0QVJYRFJEWEkyczBIQmJjDQpyVzJPeEs1VWVIdElnMFE4UlNocUNuaXNNT1JPVndEOFBkVzNqeXF6aDNpMUFKd0lYMlRCOGFvbWpWdnp0V2g2DQpvbzJqOFBPZXhuSWpwMFJydkhiK1lIZ3lkOU0rdEhMYjVLMWRkZ3Zibm41WFlOUHlEK0YwaStLZVdXZ3ANCi0tLS0tRU5EIENFUlRJRklDQVRFLS0tLS0NCg=="
_TLS_KEY_B64 = "LS0tLS1CRUdJTiBQUklWQVRFIEtFWS0tLS0tDQpNSUlFdlFJQkFEQU5CZ2txaGtpRzl3MEJBUUVGQUFTQ0JLY3dnZ1NqQWdFQUFvSUJBUUMycTc5dFZpYURna0pGDQo0TmNhVFcxd3BURTJBNDFrdW1Pb1VwT250S1ZYaUN4bEtWNml2ejRlajZ3aDJ1Nnh5S2d6N0dMaUcraVJBWVd2DQp0QmJwYm52ZzhqbFhHMHUyNVNIYzlXbjYxRlpDWG81SUhMSTdTaFc1aE1RNVlBYnZGcW4zSkgwSkVjVlZGa2t6DQoxM2JZSjMwZUpRRGVXZi9aLzZRaGNZTjk2NmVNeHlsMk55emFSSEhDM2FSSVI0Qjg5Nm84ZElSclB1cExaMUJTDQphTWJZNVUxd095M3BLUzVwZnBrSkY1U2t4bWI0UVV4WFk1ck5sU3ZGSGVDdXc0dU16d0dnSkpvRTVGRi9PTDFqDQpxU1dISnhNdzFwWFFwNGRsc3VuTi9oWkVNK3pjYlVhN3ZhNndaMnJjN1AvUkpVQnQwVmZjbFBjMi9RTTI3NTFzDQpTeUJhbUhHbkFnTUJBQUVDZ2dFQVFSTFUya3ZXNDRGYlA0NTF3bEp6MnEyV1p0SUVKQzU4QXdJTHhMSUhOclAxDQpjTUk0aXN5TEFoTVhkR1lNSXp4Q28yQ2g1eitlN1UwNEJSd29EMWRDL1NMOUIwbGJneGVFSlRVdDRHT1ZLUWFMDQpOQ2c0M0FNcjB3OTNZYU1TUlVqekdtNGV0c1RrWWNmVEl3c3VOSmw0cW16dkxzYXI3TXB6ZTFCM1Vidkp6ODJtDQpNUjdiVityYi9JREN6ZEFqNlRHbGJXRHY0Zy9kUFVJWGRXaE84cWcvbXdFeUtDZE5PZVoxSHRzNjk5dWFwMjlEDQpCakJnWUtCOUIyazV2RkZtMytiT1E0K2djblBNeHdnVWJtd29sb3IxQTJha3VFWnZ2blhIRFhLK2ZkbzVWSjhsDQpSajhQRXhOUFZBR2dKb2RLaE9POGFZS1NGYUlzeFNYNThMNFQvNkEwMVFLQmdRRHh2eEVuakpURUx2Uk81TXlSDQpjaHlIRjZTMHlMazZrSnJJdjVEWnE2ajVmQ050TnNjNEpsZXN3MFFWcjJkZFVEYWVaYTBEQnlIZzJRb0ptb0cyDQoybmdPSEFOenNEbEU5ZWZDT3JRK1NLVkdLY0tIc0dNRGlGOFZhWnF0dnFNSVZKQ3IvTmRkUDl0eDh0ZjJxNnV6DQplY3FmK0hoV2tac2UydDByTVYvdVozNlZhd0tCZ1FEQmNQNE1IWWU0eFBIL2lua2syeXhMa1I5V3p4SS9IdXltDQpYcGRXV2FYeE9EMExNa0VZVUFvbnlIMVdwamZGWkZKQmFvL3dqaVBNWnAza0UvUS82VlFQWVZsVWZsZ21NOCthDQpSV1pGMXM3cDBCNXI1dFI2UDhvamxLU2hWT09RS1EwUkJnRnY1N09xNUtwMUZMOTdIRjFVVnlYNjFwL2JqOTZBDQp2WURxMStDbnRRS0JnUURGK1BqdGNIMHNKRi9DZEREck00NFZPOUdRazRqTll6cS9COUp4ejloelo2d0Rkb2F6DQpmd0x4NG45Uld2SEZRemxYZ21DclNCNEFhdjJEVzlxNmlqTWpLdUhRemhJNFhVRk1tSktmSnhMaVlMU0VObmovDQpuYUJ3Z3FrL2ZBMDdkelY3QTNiRFVOWS9mT1pMaGM3NURkWllKejAxZDh5VytobUJrOC9DQjFOc3ZRS0JnQm5KDQpGaFJIVzNBbDBKeGZ1UVpRc1BiaHdXdXc3cDI3WVpCTHk2Q1hFcWUwOTI0bXBNYTQ1S0dvK0F3MDIvcFVCU0x6DQpNWHkvZGNZcFo2S2ZoazkrcXRYaUJDWmZNU0RtaHlYcFdsaTA2YUFCUGd6a0dDNnpraDVzRWdYdmF1WXNrckZTDQpPNTdQSkFRRHR6VWtMdUlhUmRhWVIxZkloRWFnUnVpaVdpenoyZDZCQW9HQU9UMTR4Q2plWXFaYjdlZXZVc29aDQpTTHhtMmdPNnNWSU9qOXJKMW9yenQ3NC9TUDhkRk5ucFVrb0hsUkZhNW4zN1R3MytyY05qVHRpMW0wU2lTRXdmDQp2aFEyR0d1Qmtkamo2RnYxWERJUGlGRnpZSXF1TjNKWkZsRVBNYVFPZWJ5KzNYWVBtemljMjhPNmhaNUVTZ3JUDQpsNzlYbTlBMytPaUV0MjZ6TytiemkrND0NCi0tLS0tRU5EIFBSSVZBVEUgS0VZLS0tLS0NCg=="


@pytest.fixture()
def worktmp():
    """仓库内可写临时目录（不用 tempfile.mkdtemp：DSH 沙箱下权限受限）。"""
    root = BASE / ".test_tmp"
    root.mkdir(exist_ok=True)
    d = root / ("review_" + uuid.uuid4().hex)
    d.mkdir()
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


@pytest.fixture(autouse=True)
def _clear_publish_secrets():
    import publish
    publish._SECRETS.clear()
    yield
    publish._SECRETS.clear()


def _old_file(path: pathlib.Path, text: str = "external-placeholder") -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    old = time.time() - 30 * 86400
    os.utime(path, (old, old))
    return path


def _make_dir_link(link: pathlib.Path, target: pathlib.Path) -> bool:
    """在 Windows 用真实 junction；其他平台用目录 symlink。失败返回 False。"""
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        try:
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
            return os.path.lexists(link)
        except Exception:                                   # noqa: BLE001
            try:
                r = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(link), str(target)],
                    capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=30)
                return r.returncode == 0 and os.path.lexists(link)
            except Exception:                               # noqa: BLE001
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


# ================================================================ R-03 junction
def test_cache_gc_skips_junction_and_never_deletes_outside_cache(worktmp, capsys):
    """cache_gc 的遍历/候选/删除/空目录裁剪都不得穿过 junction（真 junction）。"""
    import cache_gc

    cache = worktmp / "cache"
    outside = worktmp / "outside"
    outside.mkdir(parents=True)
    v1 = _old_file(outside / "important.txt", "outside-important")
    v2 = _old_file(outside / "credential.txt", "outside-credential")
    empty_outside = worktmp / "outside_empty"
    empty_outside.mkdir()
    j1 = cache / "derived" / "evil"
    j2 = cache / "derived" / "emptylink"
    if not _make_dir_link(j1, outside) or not _make_dir_link(j2, empty_outside):
        _remove_link(j1)
        _remove_link(j2)
        pytest.skip("当前环境无法创建 junction/symlink")
    try:
        rc = cache_gc.main(["--cache-dir", str(cache), "--apply", "--target-mb", "0"])
        out = capsys.readouterr().out
        assert rc == 0
        assert v1.is_file() and v1.read_text(encoding="utf-8") == "outside-important"
        assert v2.is_file() and v2.read_text(encoding="utf-8") == "outside-credential"
        assert empty_outside.is_dir(), "空目录裁剪沿 junction 删除了外部目录"
        assert "[!]" in out and ("链接" in out or "重解析点" in out)
        manifests = sorted((cache / ".gc").glob("manifest-*.json"))
        assert len(manifests) == 1, manifests
        rec = json.loads(manifests[0].read_text(encoding="utf-8"))
        assert rec["items"] == [], f"链接目标被当成已回收项：{rec['items']}"
        assert rec["reclaimed_bytes"] == 0
        assert any("链接" in w or "重解析点" in w for w in rec["warnings"]), rec["warnings"]
    finally:
        _remove_link(j1)
        _remove_link(j2)


def test_cache_gc_skips_junction_in_mirror_area(worktmp, capsys):
    import cache_gc

    cache = worktmp / "cache"
    outside = worktmp / "outside"
    outside.mkdir(parents=True)
    victim = _old_file(outside / "000300" / "fundamental.json", "[]")
    (cache / "cn").mkdir(parents=True)
    j = cache / "cn" / "evil"
    if not _make_dir_link(j, outside):
        pytest.skip("当前环境无法创建 junction/symlink")
    try:
        rc = cache_gc.main(["--cache-dir", str(cache), "--apply", "--target-mb", "0"])
        out = capsys.readouterr().out
        assert rc == 0
        assert victim.is_file(), "镜像区 junction 指向的外部文件被删除"
        assert "[!]" in out and ("链接" in out or "重解析点" in out)
    finally:
        _remove_link(j)


def _make_mini_repo(repo: pathlib.Path) -> None:
    repo.mkdir(parents=True)
    for name in ("cache_gc.py", "config.py", "hygiene.py"):
        shutil.copy2(BASE / name, repo / name)
    shutil.copy2(BASE / "VERSION", repo / "VERSION")


def test_iia_cleanup_auto_chain_refuses_junction_and_reports_failure(worktmp):
    """iia_cleanup 自动调用真实 cache_gc --apply 的链路：目标文件保留且不算清理完成。"""
    import iia_cleanup

    repo = worktmp / "repo"
    _make_mini_repo(repo)
    outside = worktmp / "outside"
    outside.mkdir()
    victim = _old_file(outside / "important.txt", "outside-victim")
    j = repo / "cache" / "derived" / "evil"
    if not _make_dir_link(j, outside):
        pytest.skip("当前环境无法创建 junction/symlink")
    try:
        res = iia_cleanup.auto_cleanup("review", repo=repo, force=True)
        assert res["ok"] is False, res
        assert victim.is_file(), "auto_cleanup 调用链删除了缓存外真实文件"
        assert victim.read_text(encoding="utf-8") == "outside-victim"
        assert any("cache_gc" in s and ("警告" in s or "链接" in s or "重解析点" in s)
                   for s in res["summary"]), res["summary"]
        assert "结果：有" in res["output"] and "不能视为清理完成" in res["output"]
    finally:
        _remove_link(j)


# ================================================================ R-10 listing
def test_publish_verify_remote_listing_missing_success_failure(worktmp, monkeypatch, capsys):
    import publish

    monkeypatch.setattr(publish, "LISTING", worktmp / "missing_listing.json")
    assert publish.step_verify_remote() is False, "缺 listing 不得放行成通过"
    out = capsys.readouterr().out
    assert "未核对" in out and "缺 listing 不算通过" in out

    listing = worktmp / "listing.json"
    listing.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(publish, "LISTING", listing)
    state = {"rc": 0}
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(
            cmd, state["rc"], "核对通过\n" if state["rc"] == 0 else "正文不一致\n", "")

    monkeypatch.setattr(publish.subprocess, "run", fake_run)
    assert publish.step_verify_remote() is True
    assert calls and "verify_remote.py" in " ".join(calls[-1])
    state["rc"] = 1
    assert publish.step_verify_remote() is False


def test_publish_main_missing_listing_is_nonzero_and_not_complete(worktmp, monkeypatch, capsys):
    import publish

    monkeypatch.setattr(publish, "LISTING", worktmp / "no_listing.json")
    monkeypatch.setattr(publish, "step_check",
                        lambda: (True, "https://user:fake@gitee.com/x.git"))
    monkeypatch.setattr(publish, "step_verify", lambda: True)
    monkeypatch.setattr(publish, "git_state", lambda: {
        "ok": True, "branch": "main", "ahead": 1, "behind": 0,
        "dirty": False, "head": "abc1234", "subject": "msg", "error": ""})
    monkeypatch.setattr(publish, "step_push", lambda url, st: True)
    monkeypatch.setattr(sys, "argv", ["publish.py"])

    rc = publish.main()
    cap = capsys.readouterr()
    assert rc != 0
    assert "全部完成" not in cap.out + cap.err
    assert "未核对" in cap.out or "落库核对未通过" in cap.out


# ================================================================ R-11 git state
_GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1"}


def _git(cwd: pathlib.Path, *args: str) -> str:
    env = {**os.environ, **_GIT_ENV,
           "GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
           "GIT_COMMITTER_NAME": "test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60, env=env)
    if r.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed ({r.returncode}): {r.stderr}")
    return (r.stdout or "").strip()


def _init_repo(path: pathlib.Path) -> None:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", str(path)], capture_output=True, text=True,
                   encoding="utf-8", errors="replace", timeout=60,
                   env={**os.environ, **_GIT_ENV}, check=True)
    _git(path, "config", "user.email", "test@example.invalid")
    _git(path, "config", "user.name", "test")
    _git(path, "symbolic-ref", "HEAD", "refs/heads/main")
    (path / "a.txt").write_text("a\n", encoding="utf-8")
    _git(path, "add", "a.txt")
    _git(path, "commit", "-m", "init")


def test_publish_git_state_no_origin_is_unknown_and_step_check_fails_closed(
        worktmp, monkeypatch, capsys):
    import publish

    repo = worktmp / "repo"
    _init_repo(repo)
    monkeypatch.setattr(publish, "BASE", repo)
    st = publish.git_state()
    assert st["ok"] is False
    assert st["ahead"] is None and st["behind"] is None
    assert st["error"], "unknown 状态必须带失败原因"
    ok, url = publish.step_check()
    out = capsys.readouterr().out
    assert ok is False and url is None
    assert "本地与远端一致" not in out and "没有待推送" not in out
    assert "无法确认" in out


def test_publish_git_state_origin_without_upstream_is_unknown(
        worktmp, monkeypatch, capsys):
    import publish

    repo = worktmp / "repo"
    _init_repo(repo)
    bare = worktmp / "empty-remote.git"
    bare.mkdir()
    _git(bare, "init", "--bare")
    _git(repo, "remote", "add", "origin", str(bare))
    # 即使 origin/main 引用碰巧等于 HEAD，没设 upstream 也不能冒充已同步。
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.setattr(publish, "BASE", repo)
    st = publish.git_state()
    assert st["ok"] is False, st
    assert st["ahead"] is None and st["behind"] is None
    assert "upstream" in st["error"], st["error"]


def test_publish_git_state_ok_in_sync_and_ahead(worktmp, monkeypatch, capsys):
    import publish

    repo = worktmp / "repo"
    _init_repo(repo)
    # 不启动本地 git 传输子进程（沙箱下 sh.exe 可能拿不到信号管道）；
    # 直接构造与 HEAD 相同的远端跟踪引用，等价于「远端已同步」的本地 git 状态。
    _git(repo, "remote", "add", "origin", "https://example.invalid/x.git")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "branch", "--set-upstream-to=origin/main", "main")
    monkeypatch.setattr(publish, "BASE", repo)
    st = publish.git_state()
    assert st["ok"] is True, st
    assert st["branch"] == "main" and st["ahead"] == 0 and st["behind"] == 0
    ok, url = publish.step_check()
    out = capsys.readouterr().out
    assert ok is True and url == "nothing-to-push"
    assert "本地与远端一致" in out
    (repo / "a.txt").write_text("b\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-m", "second")
    st2 = publish.git_state()
    assert st2["ok"] is True and st2["ahead"] == 1 and st2["behind"] == 0, st2


def test_publish_git_state_detached_head_is_unknown(worktmp, monkeypatch):
    import publish

    repo = worktmp / "repo"
    _init_repo(repo)
    _git(repo, "checkout", "--detach", "HEAD")
    monkeypatch.setattr(publish, "BASE", repo)
    st = publish.git_state()
    assert st["ok"] is False, st
    assert st["ahead"] is None and st["behind"] is None
    assert "detached" in st["error"].lower()


def test_publish_main_unknown_git_state_does_not_skip_or_claim_latest(monkeypatch, capsys):
    import publish

    called = {"verify": False, "push": False}

    def fake_verify():
        called["verify"] = True
        return True

    def fake_push(url, st):
        called["push"] = True
        return True

    monkeypatch.setattr(publish, "git_state", lambda: {
        "ok": False, "branch": "?", "ahead": None, "behind": None,
        "dirty": False, "head": "", "subject": "", "error": "没有 origin/main"})
    monkeypatch.setattr(publish, "step_verify", fake_verify)
    monkeypatch.setattr(publish, "step_push", fake_push)
    monkeypatch.setattr(sys, "argv", ["publish.py"])
    rc = publish.main()
    out = capsys.readouterr().out
    assert rc != 0
    assert called == {"verify": False, "push": False}
    assert "本地与远端一致" not in out and "无需推送" not in out
    assert "全部完成" not in out


# ================================================================ M-11 publish timeout redaction
def test_publish_check_auth_timeout_never_echoes_token(monkeypatch):
    import publish

    tok = _fake_gitee_token()
    monkeypatch.setenv("GITEE_TOKEN", tok)
    monkeypatch.setenv("GITEE_USER", "alice")
    url, _why = publish.credential()
    assert tok in url
    monkeypatch.setattr(publish, "_probe_gitee_auth",
                        lambda username, token, timeout=20.0: "200")
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        # 模拟最坏情况：异常消息里带完整旧式 token URL
        raise subprocess.TimeoutExpired(["git", "ls-remote", "--heads", url], 60)

    monkeypatch.setattr(publish.subprocess, "run", fake_run)
    ok, msg = publish.check_auth(url)
    assert ok is False
    assert tok not in msg
    assert "<已脱敏凭证>" in msg
    assert "Traceback" not in msg
    git_calls = [cmd for cmd in calls if cmd and cmd[0] == "git"]
    assert git_calls, "应当执行过 git ls-remote"
    assert all(tok not in " ".join(cmd) for cmd in git_calls), \
        "token 不应再出现在 git 命令行 argv（会进超时异常文本）"


def test_publish_check_auth_probe_has_no_credentials_in_any_subprocess_argv(monkeypatch):
    """M-09：curl 已改为内存 HTTPS 客户端；所有子进程 argv 都不含 token/Basic。"""
    import base64
    import publish

    tok = _fake_gitee_token()
    url = "https://alice:" + tok + "@gitee.com/rising-of-the-dragon/x.git"
    basic = base64.b64encode(("alice:" + tok).encode("utf-8")).decode("ascii")
    probe_calls: list[tuple[str, str]] = []

    def fake_probe(username, token, timeout=20.0):
        probe_calls.append((username, token))
        return "200"

    monkeypatch.setattr(publish, "_probe_gitee_auth", fake_probe)
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "refs/heads/main\tdeadbeef\n", "")

    monkeypatch.setattr(publish.subprocess, "run", fake_run)
    ok, msg = publish.check_auth(url)
    assert ok is True, msg
    assert probe_calls == [("alice", tok)]
    assert calls and all(cmd[0] == "git" for cmd in calls)
    for cmd in calls:
        joined = " ".join(cmd)
        assert tok not in joined
        assert basic not in joined
        assert "Authorization" not in joined


def test_publish_probe_uses_in_memory_header_not_subprocess(monkeypatch):
    import publish

    tok = _fake_gitee_token()
    basic = __import__("base64").b64encode(
        ("alice:" + tok).encode("utf-8")).decode("ascii")
    seen = []

    class Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        seen.append(req)
        return Resp()

    monkeypatch.setattr(publish, "_auth_urlopen", fake_urlopen)
    monkeypatch.setattr(publish.subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("认证探测不得起子进程")))
    assert publish._probe_gitee_auth("alice", tok) == "200"
    assert seen and seen[0].get_header("Authorization") == "Basic " + basic


def test_git_credential_probe_has_no_curl_argv(monkeypatch):
    import git_credential as gc

    tok = _fake_gitee_token()
    basic = __import__("base64").b64encode(
        ("alice:" + tok).encode("utf-8")).decode("ascii")
    seen = []

    class Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        seen.append(req)
        return Resp()

    monkeypatch.setattr(gc, "_auth_urlopen", fake_urlopen)
    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("probe 不得再调用 curl 子进程")))
    assert gc.probe("alice", tok) is True
    assert seen and seen[0].get_header("Authorization") == "Basic " + basic


def test_publish_step_push_timeout_never_echoes_token(monkeypatch, capsys):
    import publish

    tok = _fake_gitee_token()
    monkeypatch.setenv("GITEE_TOKEN", tok)
    monkeypatch.setenv("GITEE_USER", "alice")
    url, _why = publish.credential()
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        raise subprocess.TimeoutExpired(["git", "push", url, "HEAD:main"], 300)

    monkeypatch.setattr(publish.subprocess, "run", fake_run)
    ok = publish.step_push(url, {"ok": True, "branch": "main"})
    cap = capsys.readouterr()
    out = cap.out + cap.err
    assert ok is False
    assert tok not in out
    assert "<已脱敏凭证>" in cap.out
    assert "Traceback" not in out
    assert calls and all(tok not in " ".join(cmd) for cmd in calls)


def test_publish_main_captures_unexpected_timeout_without_traceback(
        monkeypatch, capsys):
    import publish

    tok = _fake_gitee_token()
    publish._SECRETS.append(tok)

    def boom():
        raise subprocess.TimeoutExpired(
            ["git", "ls-remote", "--heads",
             f"https://alice:{tok}@gitee.com/rising-of-the-dragon/x.git"], 60)

    monkeypatch.setattr(publish, "step_check", boom)
    monkeypatch.setattr(sys, "argv", ["publish.py"])
    rc = publish.main()
    cap = capsys.readouterr()
    out = cap.out + cap.err
    assert rc != 0
    assert tok not in out
    assert "Traceback" not in out
    assert "异常终止" in out


# ================================================================ M-12 token_restore
def test_token_restore_redirect_policy_rejects_cross_origin_and_downgrade():
    import email.message
    import urllib.error
    import urllib.request
    import token_restore as tr

    handler = tr._SameOriginHTTPSRedirectHandler()
    custom_val = "custom-secret-value"
    req = urllib.request.Request(
        "https://private.example/token.txt",
        headers={"Authorization": "Bearer FAKE_HEADER_SECRET",
                 "X-Custom-Token": custom_val})
    headers = email.message.Message()
    for target in (
        "http://private.example/token.txt",          # https -> http 降级
        "https://attacker.example/token.txt",         # 跨域
        "https://private.example:8443/token.txt",     # 换端口=跨源
    ):
        with pytest.raises(urllib.error.HTTPError):
            handler.redirect_request(req, None, 302, "Found", headers, target)
    ok_req = handler.redirect_request(
        req, None, 302, "Found", headers, "https://private.example/other.txt")
    assert ok_req.full_url == "https://private.example/other.txt"
    assert ok_req.get_header("Authorization") == "Bearer FAKE_HEADER_SECRET"


def test_token_restore_local_redirect_probe_does_not_forward_headers():
    import http.server
    import urllib.error
    import urllib.request
    import token_restore as tr

    hits_b: list[str] = []
    hits_a: list[str] = []

    class HandlerB(http.server.BaseHTTPRequestHandler):
        def do_GET(self):                                  # noqa: N802
            hits_b.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"stolen")

        def log_message(self, fmt, *args):
            pass

    server_b = http.server.ThreadingHTTPServer(("127.0.0.1", 0), HandlerB)
    port_b = server_b.server_port
    thread_b = threading.Thread(target=server_b.serve_forever, daemon=True)
    thread_b.start()

    class HandlerA(http.server.BaseHTTPRequestHandler):
        def do_GET(self):                                  # noqa: N802
            hits_a.append(self.path)
            self.send_response(302)
            self.send_header(
                "Location", f"http://127.0.0.1:{port_b}/token.txt?leak=1")
            self.end_headers()

        def log_message(self, fmt, *args):
            pass

    server_a = http.server.ThreadingHTTPServer(("127.0.0.1", 0), HandlerA)
    port_a = server_a.server_port
    thread_a = threading.Thread(target=server_a.serve_forever, daemon=True)
    thread_a.start()
    try:
        time.sleep(0.1)
        opener = urllib.request.build_opener(tr._SameOriginHTTPSRedirectHandler())
        custom_val = "probe-custom-secret"
        req = urllib.request.Request(
            f"http://127.0.0.1:{port_a}/token.txt",
            headers={"Authorization": "Bearer FAKE_PROBE_SECRET",
                     "X-Custom-Token": custom_val})
        with pytest.raises(urllib.error.HTTPError) as probe_err:
            opener.open(req, timeout=10)
        probe_err.value.close()
        assert hits_a, "本地探测服务应收到初始请求"
        assert hits_b == [], "跨源/降级重定向目标不应收到任何请求或敏感头"
    finally:
        server_a.shutdown()
        server_a.server_close()
        server_b.shutdown()
        server_b.server_close()
        thread_a.join(timeout=5)
        thread_b.join(timeout=5)


def test_token_restore_cli_error_log_redacts_url_query_and_header(
        worktmp, monkeypatch, capsys):
    import token_restore as tr

    url_val = "FAKEURL" + "SECRET" + "0123456789"
    hdr_val = "FAKEHEADER" + "SECRET" + "0123456789"
    path_val = "FAKEPATH" + "SECRET" + "0123456789"
    # 非 https：_fetch 在本地直接拒绝，不发起任何网络请求
    rc = tr.main(["--url", "http://private.example/token.txt?sig=" + url_val,
                  "--header", "Authorization: Bearer " + hdr_val,
                  "--dest", str(worktmp / "out.txt")])
    cap = capsys.readouterr()
    out = cap.out + cap.err
    assert rc == 2
    assert "private.example" in out
    assert "/token.txt" not in out, "日志不应再输出 URL path"
    assert url_val not in out and hdr_val not in out
    assert "sig=" not in out

    def boom(url, header="", timeout=15.0):
        raise RuntimeError(f"boom {url} header={header}")

    monkeypatch.setattr(tr, "_fetch", boom)
    url2 = "https://private.example/" + path_val + "?sig=" + url_val
    rc2 = tr.main(["--url", url2,
                   "--header", "Authorization: Bearer " + hdr_val,
                   "--dest", str(worktmp / "out2.txt")])
    cap2 = capsys.readouterr()
    out2 = cap2.out + cap2.err
    assert rc2 == 2
    assert "private.example" in out2
    assert path_val not in out2, "路径里的密钥不得进入错误日志"
    assert url_val not in out2 and hdr_val not in out2
    assert tr._safe_url(
        "https://user:pass@private.example/" + path_val + "?token=SECRET#frag"
    ) == "https://private.example"


# ================================================================ M-13 secret scan
def test_check_no_secret_detects_gitee_credential_forms(worktmp):
    import check_no_secret as cns

    pat = _fake_gitee_token()
    cases = {
        "url.txt": "https://" + "alice:" + pat + "@gitee.com/rising-of-the-dragon/x.git\n",
        "env_quoted.txt": "GITEE_" + "TOKEN=\"" + pat + "\"\n",
        "json.txt": json.dumps({"gitee_token": pat}) + "\n",
        "prefixed.txt": "MY_GITEE_" + "TOKEN_PROD = \"" + pat + "\"\n",
        "env_unquoted.txt": "GITEE_" + "TOKEN=" + pat + "\n",
        "yaml.txt": "gitee_" + "token: " + pat + "\n",
    }
    for name, text in cases.items():
        p = worktmp / name
        p.write_text(text, encoding="utf-8")
        hits = cns.scan_file(p)
        assert hits, f"{name} 的假凭据未被扫描器命中：{text!r}"
    labels = {lbl for _, lbl, _ in cns.scan_file(worktmp / "url.txt")}
    assert "URL 内嵌凭据" in labels


def test_check_no_secret_does_not_flag_obvious_non_credentials(worktmp):
    import check_no_secret as cns

    text = "\n".join([
        'token_url = "https://private.example/token.txt?sig=example"',
        'TOKEN_ENV = "LIXINGER_TOKEN"',
        'token_file = "/home/user/.lixinger_tokens"',
        'max_tokens = 4096',
        'token_count = 2',
        'token_hint = "请到理杏仁后台申请 token"',
        'token_placeholder = "${LIXINGER_TOKEN}"',
        'tokenizer = "cl100k_base"',
        'tokens = 100',
        'https://<用户名>:<令牌>@gitee.com/rising-of-the-dragon/x.git',
        'https://user:PAT@gitee.com/x.git',
        'token = os.environ["LIXINGER_TOKEN"]',
        'api_key = get_api_key()',
    ]) + "\n"
    p = worktmp / "benign.txt"
    p.write_text(text, encoding="utf-8")
    hits = cns.scan_file(p)
    assert hits == [], f"明显非凭据被误报：{hits}"


def test_check_no_secret_allows_exact_documented_fake_value_and_escaped_placeholder(worktmp):
    """历史文档明确标注的假示例值按精确值放行；HTML 转义占位符不误报；fake* 不通配。"""
    import check_no_secret as cns

    fake_placeholder = "fake_bad_" + "token_12345"
    doc = worktmp / "doc.md"
    doc.write_text("`GITEE_" + "TOKEN=" + fake_placeholder + "` 实测——畅通无阻。\n",
                   encoding="utf-8")
    assert cns.scan_file(doc) == []
    html_doc = worktmp / "doc.html"
    html_doc.write_text(
        '<pre><code>git remote set-url origin '
        'https://&lt;user&gt;:&lt;token&gt;@gitee.com/rising-of-the-dragon/x.git'
        '</code></pre>\n', encoding="utf-8")
    assert cns.scan_file(html_doc) == []
    near_val = fake_placeholder + "6"
    near = worktmp / "near.txt"
    near.write_text("GITEE_" + "TOKEN=" + near_val + "\n", encoding="utf-8")
    assert cns.scan_file(near), "精确占位值白名单不得变成 fake* 通配"


def test_check_no_secret_scans_chinese_tracked_path_and_rename(worktmp, monkeypatch):
    """git ls-files -z 必须保留中文 tracked 路径；staged rename 的新路径也要被扫描。"""
    import check_no_secret as cns

    repo = worktmp / "repo"
    _init_repo(repo)
    (repo / "old.txt").write_text("safe\n", encoding="utf-8")
    _git(repo, "add", "old.txt")
    _git(repo, "commit", "-m", "add old")
    _git(repo, "mv", "old.txt", "中文记录.txt")
    pat = _fake_gitee_token()
    (repo / "中文记录.txt").write_text("GITEE_" + "TOKEN=" + pat + "\n", encoding="utf-8")
    _git(repo, "add", "中文记录.txt")
    monkeypatch.setattr(cns, "BASE", repo)
    files = [p.relative_to(repo).as_posix() for p in cns.tracked_files()]
    assert "中文记录.txt" in files, f"中文 tracked 路径被 git 引号转义丢弃：{files}"
    assert "old.txt" not in files
    problems = cns.check()
    assert any("中文记录.txt" in p and "[token 赋值（未加引号）]" in p
               for p in problems), problems


def test_check_no_secret_scans_untracked_dotenv(worktmp, monkeypatch):
    """未跟踪但未被忽略的 .env 也必须进入清单（CI 检出之外的本地新文件）。"""
    import check_no_secret as cns

    repo = worktmp / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], capture_output=True, text=True,
                   encoding="utf-8", errors="replace", timeout=60,
                   env={**os.environ, **_GIT_ENV}, check=True)
    pat = _fake_gitee_token()
    (repo / ".env").write_text("GITEE_" + "TOKEN=" + pat + "\n", encoding="utf-8")
    monkeypatch.setattr(cns, "BASE", repo)
    files = cns.tracked_files()
    assert (repo / ".env") in files, f".env 未被扫描范围覆盖：{files}"
    problems = cns.check()
    assert any(".env" in p for p in problems), problems


def test_remote_sync_scan_upload_secrets_clean_for_review_docs():
    """论证过程记录 md/html 的历史假示例与 HTML 转义占位符不得再被上传扫描拦截。"""
    import remote_sync

    assert remote_sync.scan_upload_secrets(
        ["论证过程记录.md", "论证过程记录.html"]) == []


def test_ci_check_quick_passes_in_isolated_no_git_copy(worktmp):
    """隔离副本（无 .git，父仓库被 git ceiling 挡住）真实运行 ci_check.py --quick 必须通过。"""
    import shutil as _shutil

    copy_dir = worktmp / "copy"
    ignore = _shutil.ignore_patterns(
        ".git", "cache", "reports", "reports_*", "reports_server", "official_evidence",
        "__pycache__", ".pytest_tmp", ".test_tmp", ".pytest_cache", ".iia_traces", "*.pyc",
        "指数投资分析Skill方案.html", "论证过程记录.html", "架构论证方案.html", "口径规约.html")
    _shutil.copytree(BASE, copy_dir, ignore=ignore)
    assert not (copy_dir / ".git").exists()
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(worktmp),
           "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    probe = subprocess.run(
        ["git", "-C", str(copy_dir), "rev-parse", "--is-inside-work-tree"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=30, env=env)
    assert probe.returncode != 0, "隔离副本仍被 git 发现父仓库，未形成无-git 环境"
    # 副本不含 184MB 静态证据包；按门禁测试同一口径在副本内重算文档指纹与版本锁，
    # 使 ci_check --quick 在自洽副本上验证闸门行为（真实仓库自检仍全量扫描证据）。
    refresh = (
        "import json, pathlib, sys; root=pathlib.Path(sys.argv[1]); sys.path.insert(0, str(root)); "
        "import precommit_check as pcc, version_consistency as vc; pcc.BASE=root; vc.BASE=root; "
        "vc.LOCK=root/'version_lock.json'; live=pcc.docs_fingerprint(list(pcc.DOC_FILES)); "
        "mp=root/'manifest.json'; mf=json.loads(mp.read_text(encoding='utf-8')); "
        "mf['docs_sha256']=live; mp.write_text(json.dumps(mf, ensure_ascii=False, indent=2)+'\\n', "
        "encoding='utf-8', newline=''); vc.write_lock()"
    )
    rr = subprocess.run([sys.executable, "-B", "-c", refresh, str(copy_dir)],
                        cwd=str(copy_dir), env=env, capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=120)
    assert rr.returncode == 0, (rr.stdout + rr.stderr)[-1200:]
    r = subprocess.run(
        [sys.executable, "-B", str(copy_dir / "ci_check.py"), "--quick"],
        cwd=str(copy_dir), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=900)
    out = (r.stdout or "") + (r.stderr or "")
    assert r.returncode == 0, out[-2500:]
    assert "凭据明文扫描" in out and "CI 通过" in out


def test_ci_and_precommit_quick_gate_runs_secret_scan(monkeypatch):
    import ci_check

    wf = (BASE / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "python check_no_secret.py" in wf
    # v395（M-18）：CI 与本地同源，跑完整 ci_check.py（内部自动发现整个 stats/，
    # 并含版本/文档指纹与 version_lock）；不再单独列 pytest 命令。
    assert "python ci_check.py" in wf
    pc = (BASE / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    assert "ci_check.py --quick" in pc and "凭据" in pc
    called: list[str] = []
    for name in ("step_compile", "step_version", "step_docs_current", "step_secrets",
                 "step_version_lock", "step_tests"):
        monkeypatch.setattr(ci_check, name,
                            lambda n=name: (called.append(n) or True))
    assert ci_check.main(["--quick"]) == 0
    assert "step_secrets" in called, "quick/pre-commit 闸门跳过了凭据扫描"
    assert "step_version_lock" in called, "quick/pre-commit 闸门跳过了版本锁"
    assert "step_tests" not in called


# ================================================================ L-06 serve logs
def test_serve_query_token_works_and_logs_never_contain_token(monkeypatch, capsys):
    import urllib.error
    import urllib.request
    import serve

    token = _fake_serve_token()
    monkeypatch.setattr(serve, "_AUTH_TOKEN", token)
    safe = serve._safe_log_target("/analyze?q=x&token=" + token + "&force=1")
    assert token not in safe and "/analyze" in safe and "q=x" in safe
    assert serve._constant_time_equals("abc", "abc") is True
    assert serve._constant_time_equals("abc", "abd") is False

    httpd = serve.ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    port = httpd.server_port
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        time.sleep(0.1)
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/healthz?token={token}&x=1", timeout=10) as r:
            assert r.status == 200
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/version",
            headers={"X-Auth-Token": token})
        with urllib.request.urlopen(req, timeout=10) as r:
            assert r.status == 200 and r.read().decode("utf-8").strip()
        bad_val = "wrong" + "-token"
        bad = urllib.request.Request(
            f"http://127.0.0.1:{port}/version",
            headers={"X-Auth-Token": bad_val})
        with pytest.raises(urllib.error.HTTPError) as ei:
            urllib.request.urlopen(bad, timeout=10)
        ei.value.close()
        assert ei.value.code == 401
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
    cap = capsys.readouterr()
    out = cap.out + cap.err
    assert token not in out
    assert "[serve]" in cap.err
    assert "token=<redacted>" in cap.err or "%3Credacted%3E" in cap.err
    assert "GET /version" in cap.err


# ================================================================ L-07 keystore
def test_keystore_docs_no_old_key_in_box_claims():
    src = (BASE / "keystore.py").read_text(encoding="utf-8")
    for bad in ("钥匙在箱子里", "不需要额外搬", "钥匙和箱子一起上",
                "箱子里带着钥匙", "密钥已装箱", "换机器才不用再粘"):
        assert bad not in src, f"keystore.py 仍保留过时说明：{bad}"
    assert "不参与解密" in src
    assert "IIA_BOOT_KEY" in src


def _isolated_home_env(home: pathlib.Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if k not in ("IIA_BOOT_KEY", "LIXINGER_TOKEN", "IIA_TOKEN_FILE",
                        "IIA_TOKEN_URL", "IIA_TOKEN_HEADER")}
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def test_keystore_status_and_load_missing_boot_key_fail_cleanly(worktmp):
    home = worktmp / "home"
    home.mkdir()
    env = _isolated_home_env(home)
    r = subprocess.run([sys.executable, "-B", str(BASE / "keystore.py"), "--status"],
                       cwd=str(BASE), env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    out = (r.stdout or "") + (r.stderr or "")
    assert r.returncode != 0, out
    assert "Traceback" not in out
    assert "缺引导密钥" in out and "IIA_BOOT_KEY" in out
    assert "KEY_FILE" in out or "不参与解密" in out

    fake_box = worktmp / "fake_box.enc"
    fake_box.write_bytes(b"not-a-real-ciphertext")
    r2 = subprocess.run([sys.executable, "-B", str(BASE / "keystore.py"),
                         "--load", "--file", str(fake_box)],
                        cwd=str(BASE), env=env, capture_output=True, text=True,
                        encoding="utf-8", errors="replace", timeout=60)
    out2 = (r2.stdout or "") + (r2.stderr or "")
    assert r2.returncode != 0, out2
    assert "Traceback" not in out2
    assert "引导密钥" in out2 and ("无法解密" in out2 or "缺" in out2)
    assert (home / ".lixinger_key").exists() is False


def test_keystore_status_with_local_token_and_no_boot_key_exits_zero(worktmp):
    """--status 的旧契约是「本机是否有可用 token」；缺引导密钥只告警密文不可恢复。"""
    home = worktmp / "home_with_token"
    home.mkdir()
    tok = "local" + "TOKEN" + "0123456789abcdef0123456789"
    (home / ".lixinger_tokens").write_text(tok + "\n", encoding="utf-8")
    env = _isolated_home_env(home)
    r = subprocess.run([sys.executable, "-B", str(BASE / "keystore.py"), "--status"],
                       cwd=str(BASE), env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    out = (r.stdout or "") + (r.stderr or "")
    assert r.returncode == 0, out
    assert "Traceback" not in out
    assert "本机可候选 token：1 颗" in out
    assert "缺引导密钥" in out and "密文不能恢复" in out


# ================================================================ v394 复审残余 H-01/M-09
def test_check_no_secret_h01_common_credential_forms_all_hit(worktmp):
    import base64
    import check_no_secret as cns

    bearer = _fake_bearer_token()
    pat = _fake_gitee_token()
    basic = base64.b64encode(("alice:" + pat).encode("utf-8")).decode("ascii")
    cases = {
        "auth_bearer.txt": "Authorization: " + "Bearer " + bearer + "\n",
        "auth_basic.txt": "Authorization: " + "Basic " + basic + "\n",
        "auth_token.txt": "Authorization: " + "token " + pat + "\n",
        "auth_token_cap.txt": "Authorization: " + "Token " + pat + "\n",
        "auth_apikey.txt": "Authorization: " + "ApiKey " + bearer + "\n",
        "auth_digest.txt": "Authorization: " + "Digest username=\"alice\", response=\""
                           + bearer + "\"\n",
        "proxy_auth_token.txt": "Proxy-Authorization: " + "token " + pat + "\n",
        "curl_h.txt": "curl -H " + repr("Authorization: Bearer " + bearer)
                      + " https://example.invalid/x\n",
        "curl_h_token.txt": "curl -H " + repr("Authorization: token " + pat)
                            + " https://example.invalid/x\n",
        "curl_u.txt": "curl -u alice:" + pat + " https://gitee.com/example/x.git\n",
        "curl_u_glued.txt": "curl -ualice:" + pat + " https://gitee.com/x\n",
        "curl_user_sp.txt": "curl --user alice:" + pat + " https://gitee.com/x\n",
        "curl_user_eq.txt": "curl --user=alice:" + pat + " https://gitee.com/x\n",
        "netrc.txt": "machine gitee.com login alice " + "password " + pat + "\n",
        "netrc_bare.txt": "password " + pat + "\n",
    }
    for name, text in cases.items():
        p = worktmp / name
        p.write_text(text, encoding="utf-8")
        hits = cns.scan_file(p)
        assert hits, f"H-01 形态漏检：{name}: {text!r}"
    # token/header 变量值：引号与未加引号、Authorization/Bearer、纯 token 都要命中
    hdr_keys = {
        "iia_token_header.txt": ("IIA_" + "TOKEN_HEADER", "Authorization: Bearer " + bearer),
        "api_key_header.txt": ("API_" + "KEY_HEADER", bearer),
        "auth_header_bearer.txt": ("AUTH_" + "HEADER", "Bearer " + bearer),
        "auth_header_token.txt": ("AUTH_" + "HEADER", "token " + pat),
        "auth_header_raw_pat.txt": ("AUTH_" + "HEADER", pat),
    }
    for name, (key, value) in hdr_keys.items():
        p = worktmp / name
        p.write_text(key + "=" + json.dumps(value) + "\n", encoding="utf-8")
        assert cns.scan_file(p), f"H-01 头变量漏检：{name}"
    # 真正未加引号的 *_HEADER 裸变量值（至少 IIA_TOKEN_HEADER/AUTH_HEADER/API_KEY_HEADER）
    raw_cases = {
        "iia_token_header_unquoted.txt": "IIA_" + "TOKEN_HEADER=" + "Bearer " + bearer + "\n",
        "iia_token_header_unquoted_auth.txt":
            "IIA_" + "TOKEN_HEADER=" + "Authorization: Bearer " + bearer + "\n",
        "auth_header_unquoted.txt": "AUTH_" + "HEADER=" + "Bearer " + bearer + "\n",
        "auth_header_unquoted_pat.txt": "AUTH_" + "HEADER=" + pat + "\n",
        "api_key_header_unquoted.txt": "API_" + "KEY_HEADER=" + bearer + "\n",
        "api_key_header_unquoted_bearer.txt":
            "API_" + "KEY_HEADER=" + "Bearer " + bearer + "\n",
    }
    for name, text in raw_cases.items():
        p = worktmp / name
        p.write_text(text, encoding="utf-8")
        assert cns.scan_file(p), f"H-01 裸头变量漏检：{name}: {text!r}"
    # 真实假 PAT 正例仍然命中，历史精确假值与头名称不误报
    pat_file = worktmp / "real_fake_pat.txt"
    pat_file.write_text("GITEE_" + "TOKEN=" + pat + "\n", encoding="utf-8")
    assert cns.scan_file(pat_file)
    benign = worktmp / "benign_header_name.txt"
    benign.write_text("API_" + "KEY_HEADER=" + json.dumps("X-Api-Key") + "\n",
                      encoding="utf-8")
    assert cns.scan_file(benign) == []
    benign2 = worktmp / "benign_header_values.txt"
    benign2.write_text("\n".join([
        "AUTH_" + "HEADER=" + json.dumps("X-Api-Key"),
        "AUTH_" + "HEADER=" + json.dumps("Authorization"),
        "CONTENT_" + "HEADER=" + json.dumps("application/json"),
        "AUTH_" + "HEADER=" + json.dumps("Bearer <token>"),
        "curl --user-agent " + bearer + " https://example.invalid/x",
        "GITEE_" + "TOKEN=fake_bad_token_12345",
    ]) + "\n", encoding="utf-8")
    assert cns.scan_file(benign2) == []


def test_remote_sync_cmd_push_aborts_on_notes_curl_user_forms(
        worktmp, monkeypatch, capsys):
    """H-01 残余：普通 notes.md 中的 curl --user=/-u 粘连、Authorization: token、AUTH_HEADER 都须拦截。"""
    import remote_sync as rs

    bearer = _fake_bearer_token()
    pat = _fake_gitee_token()
    variants = {
        "curl_user_eq": "curl --user=alice:" + pat + " https://gitee.com/x\n",
        "curl_u_glued": "curl -ualice:" + pat + " https://gitee.com/x\n",
        "auth_token": "Authorization: " + "token " + pat + "\n",
        "auth_header": "AUTH_" + "HEADER=" + json.dumps("Bearer " + bearer) + "\n",
    }
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(worktmp))
    for with_git in (False, True):
        case = worktmp / ("resid_git" if with_git else "resid_nogit")
        case.mkdir()
        if with_git:
            r = subprocess.run(["git", "init", str(case)], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=60)
            assert r.returncode == 0, r.stderr
        (case / "README.txt").write_text("safe\n", encoding="utf-8")
        monkeypatch.setattr(rs, "BASE", case)
        monkeypatch.setattr(rs, "STATE_FILE", case / ".iia_sync.json")
        monkeypatch.setattr(rs, "read_token", lambda: "fake-token")
        posted: list[str] = []
        monkeypatch.setattr(rs, "_post", lambda url, *a, **k: posted.append(url) or b"{}")
        monkeypatch.setattr(rs, "_put", lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("H-01 残余命中后不得调用 PUT")))
        monkeypatch.setattr(rs, "remote_snapshot",
                            lambda *a, **k: ("c" * 40, {}))
        args = types.SimpleNamespace(ref="main", branch="main", message="m",
                                     forward=False, dry_run=False)
        for label, text in variants.items():
            (case / "notes.md").write_text(text, encoding="utf-8")
            posted.clear()
            capsys.readouterr()
            rc = rs.cmd_push(args)
            cap = capsys.readouterr()
            out = cap.out + cap.err
            assert rc != 0, f"with_git={with_git} {label}: rc={rc} out={out}"
            assert posted == [], f"with_git={with_git} {label}: 命中后仍上传 {posted}"
            assert pat not in out and bearer not in out, "日志不得回显假凭据"


def test_remote_sync_rejects_env_variants_and_aborts_push_before_upload(
        worktmp, monkeypatch, capsys):
    import remote_sync as rs

    for rel in (".env", ".env.local", ".env-production", ".envrc",
                ".envrc.local", "sub/.env.production", "x.env"):
        assert rs._is_secret_rel(rel) is True, f"环境文件未硬拒绝：{rel}"
    assert rs._is_secret_rel("README.md") is False
    assert rs._is_secret_rel("environment.py") is False

    bearer = _fake_bearer_token()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(worktmp))
    for with_git in (False, True):
        case = worktmp / ("h01_git" if with_git else "h01_nogit")
        case.mkdir()
        if with_git:
            r = subprocess.run(["git", "init", str(case)], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=60)
            assert r.returncode == 0, r.stderr
        (case / "README.txt").write_text("safe\n", encoding="utf-8")
        leak = ("IIA_" + "TOKEN_HEADER="
                + json.dumps("Authorization: Bearer " + bearer) + "\n")
        (case / ".env-production").write_text(leak, encoding="utf-8")
        monkeypatch.setattr(rs, "BASE", case)
        monkeypatch.setattr(rs, "STATE_FILE", case / ".iia_sync.json")
        monkeypatch.setattr(rs, "read_token", lambda: "fake-token")
        posted: list[str] = []
        monkeypatch.setattr(rs, "_post", lambda url, *a, **k: posted.append(url) or b"{}")
        monkeypatch.setattr(rs, "_put", lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("H-01 命中后不得调用 PUT")))
        monkeypatch.setattr(rs, "remote_snapshot",
                            lambda *a, **k: ("c" * 40, {}))
        files = rs.local_files(case)
        assert ".env-production" not in files, files
        assert rs.scan_upload_secrets([".env-production"]), "路径级应拒绝 .env-production"
        assert rs.scan_upload_secrets([]), "即使上传集合为空，也须扫描本地 .env* 内容"
        args = types.SimpleNamespace(ref="main", branch="main", message="m",
                                     forward=False, dry_run=False)
        rc = rs.cmd_push(args)
        cap = capsys.readouterr()
        out = cap.out + cap.err
        assert rc != 0, f"with_git={with_git}: cmd_push 应非零，实际 {rc}"
        assert posted == [], f"with_git={with_git}: 命中后不得上传任何文件"
        assert bearer not in out, "日志不得回显假 Bearer"


# ================================================================ v394 复审残余 H-02/M-07
def _snapshot_tree(root: pathlib.Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob("*") if p.is_file()}


def test_cache_gc_rejects_root_junction_default_explicit_and_api(
        worktmp, monkeypatch, capsys):
    import cache_gc
    import iia_cleanup

    outside = worktmp / "outside"
    outside.mkdir()
    cold = _old_file(outside / "derived" / "cold-user-data.txt", "outside-cold")
    link = worktmp / "cache_link"
    if not _make_dir_link(link, outside):
        pytest.skip("当前环境无法创建 junction/symlink")
    before = _snapshot_tree(outside)
    repo = worktmp / "repo"
    _make_mini_repo(repo)
    repo_cache = repo / "cache"
    try:
        rc = cache_gc.main(["--cache-dir", str(link), "--apply", "--target-mb", "0"])
        out = capsys.readouterr().out
        assert rc != 0, out
        assert "清扫完成" not in out and "cache 根不安全" in out
        assert cold.is_file() and not (outside / ".gc").exists()
        plan = cache_gc.build_plan(link, target_mb=0)
        assert plan.root_error and plan.ok is False and plan.reclaim_items == []
        assert any("cache 根不安全" in w for w in plan.link_warnings)
        rep = cache_gc.apply_plan(plan)
        assert rep.fatal and rep.ok is False and rep.items == []
        assert "清扫完成" not in "\n".join(cache_gc.render_result(rep))
        assert cold.is_file() and not (outside / ".gc").exists()

        # 默认 root（不传 --cache-dir）：mini repo/cache 本身为 junction
        if not _make_dir_link(repo_cache, outside):
            pytest.skip("当前环境无法创建 junction/symlink")
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        r = subprocess.run(
            [sys.executable, "-B", "cache_gc.py", "--apply", "--target-mb", "0"],
            cwd=str(repo), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=60)
        out2 = (r.stdout or "") + (r.stderr or "")
        assert r.returncode != 0, out2
        assert "清扫完成" not in out2 and "cache 根不安全" in out2
        assert cold.is_file() and not (outside / ".gc").exists()
        assert _snapshot_tree(outside) == before
        # iia_cleanup 自动清理链路同样拒绝
        res = iia_cleanup.auto_cleanup("review", repo=repo, force=True)
        assert res["ok"] is False, res
        assert cold.is_file() and not (outside / ".gc").exists()
        assert _snapshot_tree(outside) == before
    finally:
        _remove_link(link)
        _remove_link(repo_cache)


def test_cache_gc_gc_junction_and_iia_cleanup_lock_audit_are_rejected(
        worktmp, monkeypatch, capsys):
    import cache_gc
    import iia_cleanup

    cache = worktmp / "cache"
    outside = worktmp / "outside"
    outside.mkdir()
    for i in range(12):
        (outside / f"manifest-user-{i:02d}.json").write_text(
            json.dumps({"user": i}), encoding="utf-8")
    (outside / "important.txt").write_text("keep", encoding="utf-8")
    before = _snapshot_tree(outside)
    gc_link = cache / ".gc"
    if not _make_dir_link(gc_link, outside):
        pytest.skip("当前环境无法创建 junction/symlink")
    repo = worktmp / "repo"
    repo_gc = None
    try:
        rc = cache_gc.main(["--cache-dir", str(cache), "--apply", "--target-mb", "0",
                            "--keep-derived"])
        out = capsys.readouterr().out
        assert rc != 0, out
        assert "清扫完成" not in out and "不安全" in out
        assert _snapshot_tree(outside) == before
        with pytest.raises(OSError):
            cache_gc._write_manifest(cache, {"x": 1})
        assert _snapshot_tree(outside) == before
        plan = cache_gc.build_plan(cache, target_mb=0)
        assert plan.root_error and plan.ok is False, "unsafe .gc 计划阶段也必须失败"
        assert any("审计目录不安全" in w for w in plan.link_warnings)
        rep = cache_gc.apply_plan(plan)
        assert rep.fatal and rep.ok is False and rep.items == []
        assert "清扫完成" not in "\n".join(cache_gc.render_result(rep))
        assert _snapshot_tree(outside) == before

        _make_mini_repo(repo)
        repo_gc = repo / "cache" / ".gc"
        if not _make_dir_link(repo_gc, outside):
            pytest.skip("当前环境无法创建 junction/symlink")
        res = iia_cleanup.auto_cleanup("review", repo=repo, force=True)
        assert res["ok"] is False and res["rc"] != 0, res
        assert iia_cleanup._acquire_lock(repo) is None
        assert _snapshot_tree(outside) == before
        (repo / "stale.log").write_text("must survive unsafe-gc refusal", encoding="utf-8")
        monkeypatch.setattr(iia_cleanup, "DEFAULT_REPO", repo)
        rc2 = iia_cleanup.main(["--apply", "--repo", str(repo), "--trigger", "test"])
        out2 = capsys.readouterr().out
        assert rc2 != 0 and "不能视为清理完成" in out2
        assert "拒绝清理" in out2
        assert (repo / "stale.log").is_file(), "unsafe .gc 时手工 main 也必须入口级拒绝，不删其它残留"
        assert _snapshot_tree(outside) == before
    finally:
        _remove_link(gc_link)
        if repo_gc is not None:
            _remove_link(repo_gc)


# ================================================================ v394 复审残余 M-08
def test_token_restore_and_session_start_never_print_signed_url_secret(
        worktmp, monkeypatch, capsys):
    import config
    import session_start
    import token_restore as tr

    signed_val = "FAKESIGNED" + "SECRET" + "9f3a"
    url = "https://127.0.0.1:1/token file.txt?sig=" + signed_val
    header = "Authorization: Bearer " + ("FAKEHDR" + signed_val)
    monkeypatch.setenv(tr.ENV_URL, url)
    monkeypatch.setenv(tr.ENV_HEADER, header)
    monkeypatch.delenv(tr.ENV_FILE, raising=False)
    monkeypatch.delenv("LIXINGER_TOKEN", raising=False)
    monkeypatch.setattr(tr, "TOKEN_FILE", worktmp / "tokens_restore")
    ok, msg = tr.auto_restore()
    assert ok is False
    assert signed_val not in msg and "token file.txt" not in msg
    assert "IIA_TOKEN_URL" in msg

    def _missing():
        raise config.TokenMissing("no local token")

    monkeypatch.setattr(config, "read_token", _missing)
    assert session_start.step_token(None) == "missing"
    cap = capsys.readouterr()
    text = cap.out + cap.err
    assert signed_val not in text and "token file.txt" not in text

    def boom():
        raise RuntimeError(f"boom {url} hdr={header}")

    monkeypatch.setattr(tr, "auto_restore", boom)
    assert session_start.step_token(None) == "missing"
    cap2 = capsys.readouterr()
    text2 = cap2.out + cap2.err
    assert signed_val not in text2 and "token file.txt" not in text2


# ================================================================ v394 复审残余 M-12/M-15
def test_remote_sync_download_to_rejects_target_junction_and_no_state(
        worktmp, monkeypatch, capsys):
    import remote_sync as rs

    dest = worktmp / "dest"
    outside = worktmp / "outside"
    dest.mkdir()
    outside.mkdir()
    linked = dest / "linked"
    if not _make_dir_link(linked, outside):
        pytest.skip("当前环境无法创建 junction/symlink")
    if os.name == "nt":
        # Python 3.11 没有 os.path.isjunction；必须仍用 lstat 重解析点属性识别。
        monkeypatch.setattr(os.path, "isjunction", None, raising=False)
        assert rs._is_linkish(linked), "Windows junction 在无 isjunction 环境被漏检"
    good = b"good"
    install = b"installed"
    mapping = {"ok.txt": good, "linked/install.py": install}
    remote = {p: {"sha": rs.git_blob_sha(data), "size": len(data)}
              for p, data in mapping.items()}
    monkeypatch.setattr(rs, "remote_snapshot", lambda *a, **k: ("e" * 40, remote))
    monkeypatch.setattr(rs, "_get", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("目标侧不安全时不应发起任何下载")))
    try:
        with pytest.raises(RuntimeError):
            rs.download_to(dest)
        assert not (dest / ".iia_sync.json").exists()
        assert not (dest / "ok.txt").exists()
        assert not (outside / "install.py").exists()
        monkeypatch.setattr(rs, "read_token", lambda: "")
        args = types.SimpleNamespace(dest=str(dest), ref="main")
        rc = rs.cmd_install(args)
        cap = capsys.readouterr()
        assert rc != 0
        assert "安装完成" not in cap.out + cap.err
        assert not (dest / ".iia_sync.json").exists()
        assert not (outside / "install.py").exists()
    finally:
        _remove_link(linked)

    # 目标目录本身是 junction/symlink 也整次拒绝
    real_dest = worktmp / "real_dest"
    real_dest.mkdir()
    link_dest = worktmp / "link_dest"
    if not _make_dir_link(link_dest, real_dest):
        pytest.skip("当前环境无法创建 junction/symlink")
    try:
        monkeypatch.setattr(rs, "remote_snapshot",
                            lambda *a, **k: ("f" * 40, {"ok.txt": remote["ok.txt"]}))
        with pytest.raises(RuntimeError):
            rs.download_to(link_dest)
        assert not (real_dest / ".iia_sync.json").exists()
        monkeypatch.setattr(rs, "read_token", lambda: "")
        rc2 = rs.cmd_install(types.SimpleNamespace(dest=str(link_dest), ref="main"))
        assert rc2 != 0
        assert not (real_dest / ".iia_sync.json").exists()
    finally:
        _remove_link(link_dest)


# ================================================================ v395 复审 H-05/06/07 M-07/08/09/10/11/12 M-20
def _start_https_server(handler_cls, cert: pathlib.Path, key: pathlib.Path):
    import http.server
    import ssl

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    return server


def _start_plain_server(handler_cls):
    import http.server

    return http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)


def test_remote_sync_get_same_origin_redirect_and_rejects_unsafe(worktmp, monkeypatch):
    """H-05：真实回环 HTTPS 双服务；跨源/换端口/降级第二源零请求，同源可跟随。"""
    import base64
    import http.server
    import ssl
    import urllib.error
    import remote_sync as rs

    cert = worktmp / "cert.pem"
    key = worktmp / "key.pem"
    cert.write_bytes(base64.b64decode(_TLS_CERT_B64))
    key.write_bytes(base64.b64decode(_TLS_KEY_B64))
    orig_ctx = ssl.create_default_context
    monkeypatch.setattr(ssl, "create_default_context",
                        lambda *a, **k: orig_ctx(cafile=str(cert)))
    events = {"a": [], "b": [], "d": []}
    tok = _fake_gitee_token()
    expected_auth = "Basic " + base64.b64encode(
        ("rising-of-the-dragon:" + tok).encode()).decode()

    class B(http.server.BaseHTTPRequestHandler):
        def do_GET(self):                                       # noqa: N802
            events["b"].append((self.path, self.headers.get("Authorization")))
            body = b'{"source":"b"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass

    class D(http.server.BaseHTTPRequestHandler):
        def do_GET(self):                                       # noqa: N802
            events["d"].append((self.path, self.headers.get("Authorization")))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"plain")

        def log_message(self, fmt, *args):
            pass

    class A(http.server.BaseHTTPRequestHandler):
        def do_GET(self):                                       # noqa: N802
            events["a"].append((self.path, self.headers.get("Authorization")))
            if self.path == "/same":
                self.send_response(302)
                self.send_header("Location", "/final")
                self.end_headers()
            elif self.path == "/cross":
                self.send_response(302)
                self.send_header("Location", f"https://localhost:{port_b}/captured")
                self.end_headers()
            elif self.path == "/port":
                self.send_response(302)
                self.send_header("Location", f"https://127.0.0.1:{port_b}/port-captured")
                self.end_headers()
            elif self.path == "/downgrade":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{port_d}/plain-leak")
                self.end_headers()
            elif self.path == "/final":
                body = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, fmt, *args):
            pass

    server_b = _start_https_server(B, cert, key)
    port_b = server_b.server_port
    server_d = _start_plain_server(D)
    port_d = server_d.server_port
    server_a = _start_https_server(A, cert, key)
    port_a = server_a.server_port
    threads = []
    for srv in (server_a, server_b, server_d):
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        threads.append(t)
    try:
        data = rs._get(f"https://127.0.0.1:{port_a}/same", token=tok, retries=1)
        assert data == {"ok": True}
        same = [auth for path, auth in events["a"] if path == "/final"]
        assert same and same[0] == expected_auth, "同源 https 重定向应允许并保留认证"

        for path in ("/cross", "/port", "/downgrade"):
            with pytest.raises(urllib.error.HTTPError) as ei:
                rs._get(f"https://127.0.0.1:{port_a}{path}", token=tok, retries=1)
            ei.value.close()
            assert ei.value.code == 302
        assert events["b"] == [], f"跨源/换端口目标收到请求：{events['b']}"
        assert events["d"] == [], f"HTTPS→HTTP 降级目标收到请求：{events['d']}"
        # 初始非 https 直接拒绝，第二源仍零请求
        with pytest.raises(RuntimeError):
            rs._get(f"http://127.0.0.1:{port_d}/plain", token=tok, retries=1)
        assert events["d"] == []
        # 非 token 调用同样走安全 opener
        assert rs._get(f"https://127.0.0.1:{port_a}/final", retries=1) == {"ok": True}

        # N-01：只复制 remote_sync.py 单文件到隔离目录（无仓库模块/PYTHONPATH），
        # 仍能使用同一自包含安全 opener 访问本地 HTTPS 桩，并拒绝跨源重定向。
        iso = worktmp / "isolated_single"
        iso.mkdir()
        shutil.copy2(BASE / "remote_sync.py", iso / "remote_sync.py")
        driver = worktmp / "single_driver.py"
        driver.write_text("\n".join([
            "import os, pathlib, ssl, sys, urllib.error",
            "iso = sys.argv[1]",
            "sys.path.insert(0, iso)",
            "import remote_sync as rs",
            "assert pathlib.Path(rs.__file__).resolve().parent == pathlib.Path(iso).resolve()",
            "orig = ssl.create_default_context",
            "rs.ssl.create_default_context = lambda *a, **k: orig(cafile=sys.argv[3])",
            "tok = os.environ['IIA_TEST_FAKE_TOKEN']",
            "assert rs._get(f'https://127.0.0.1:{sys.argv[2]}/same', token=tok, retries=1) == {'ok': True}",
            "try:",
            "    rs._get(f'https://127.0.0.1:{sys.argv[2]}/cross', token=tok, retries=1)",
            "except urllib.error.HTTPError as e:",
            "    assert e.code == 302",
            "    e.close()",
            "else:",
            "    raise SystemExit(2)",
            "print('SINGLE_FILE_HTTPS_OK')",
        ]) + "\n", encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
                    "IIA_TEST_FAKE_TOKEN": tok})
        child = subprocess.run(
            [sys.executable, "-B", str(driver), str(iso), str(port_a), str(cert)],
            cwd=str(iso), env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=60)
        assert child.returncode == 0, (child.stdout or "") + (child.stderr or "")
        assert "SINGLE_FILE_HTTPS_OK" in child.stdout
        assert events["b"] == [] and events["d"] == [], "单文件隔离副本不得转发到第二源"
    finally:
        for srv in (server_a, server_b, server_d):
            srv.shutdown()
            srv.server_close()
        for t in threads:
            t.join(timeout=5)


def test_check_no_secret_utf16_gbk_invalid_and_large_file_fail_closed(
        worktmp, monkeypatch):
    """H-06：UTF-16/GBK/无效字节/2.1MiB 在 check 与 upload 扫描语义一致。"""
    import check_no_secret as cns
    import remote_sync as rs

    pat = _fake_gitee_token()
    tree = worktmp / "tree"
    tree.mkdir()
    cases = {
        "u16.txt": f"GITEE_TOKEN={pat}\n".encode("utf-16"),
        "u16_nobom.txt": f"GITEE_TOKEN={pat}\n".encode("utf-16-le"),
        "gbk.txt": f"GITEE_TOKEN={pat}\n".encode("gbk"),
        "bad.txt": b"\xff\xff\xffGITEE_TOKEN=" + pat.encode(),
        "big.txt": (("x" * 1024 + "\n") * 2100 + f"GITEE_TOKEN={pat}\n").encode("utf-8"),
    }
    for name, data in cases.items():
        (tree / name).write_bytes(data)
        hits = cns.scan_file(tree / name)
        assert hits, f"H-06 文件未被拦截：{name}"
        assert pat not in repr(hits), "scan_file 返回的 snippet 不得含假 token"
    monkeypatch.setattr(cns, "BASE", tree)
    monkeypatch.setattr(rs, "BASE", tree)
    problems = cns.check()
    joined = "\n".join(problems)
    upload_problems = rs.scan_upload_secrets(list(cases))
    for name in cases:
        assert name in joined, f"check() 未覆盖 {name}: {problems}"
        assert any(name in p for p in upload_problems), f"上传扫描未覆盖 {name}: {upload_problems}"


def test_remote_sync_cmd_push_blocks_utf16_secret_without_post(
        worktmp, monkeypatch, capsys):
    import remote_sync as rs

    pat = _fake_gitee_token()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(worktmp))
    for with_git in (False, True):
        case = worktmp / ("u16_git" if with_git else "u16_nogit")
        case.mkdir()
        if with_git:
            r = subprocess.run(["git", "init", str(case)], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=60)
            assert r.returncode == 0, r.stderr
        (case / "README.txt").write_text("safe\n", encoding="utf-8")
        (case / "notes.txt").write_bytes(f"GITEE_TOKEN={pat}\n".encode("utf-16"))
        monkeypatch.setattr(rs, "BASE", case)
        monkeypatch.setattr(rs, "STATE_FILE", case / ".iia_sync.json")
        monkeypatch.setattr(rs, "read_token", lambda: "fake-token")
        posted: list[str] = []
        monkeypatch.setattr(rs, "_post", lambda url, *a, **k: posted.append(url) or b"{}")
        monkeypatch.setattr(rs, "_put", lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("UTF-16 命中后不得 PUT")))
        monkeypatch.setattr(rs, "remote_snapshot",
                            lambda *a, **k: ("c" * 40, {}))
        capsys.readouterr()
        rc = rs.cmd_push(types.SimpleNamespace(
            ref="main", branch="main", message="m", forward=False, dry_run=False))
        cap = capsys.readouterr()
        assert rc != 0 and posted == [], f"with_git={with_git}: rc={rc} posted={posted}"
        assert pat not in cap.out + cap.err


def test_check_no_secret_whole_file_basename_negation_exemptions_removed(
        worktmp, monkeypatch, capsys):
    """H-07：测试文件整文件/.tdrive basename/否定词整行都不再豁免真实 PAT。"""
    import check_no_secret as cns
    import remote_sync as rs

    pat = _fake_gitee_token()
    tree = worktmp / "tree"
    files = {
        "stats/test_platform.py": "GITEE_" + "TOKEN=" + pat + "\n",
        "stats/test_stats.py": "GITEE_" + "TOKEN=" + pat + "\n",
        "stats/test_backtest.py": "GITEE_" + "TOKEN=" + pat + "\n",
        "nested/.tdrive.json": json.dumps({"gitee_token": pat}) + "\n",
        "CHANGELOG.md": "- 已删除 GITEE_" + "TOKEN=" + pat + "\n",
        "docs/note.md": "- 不再使用 token = \"" + pat + "\"\n",
        "README.txt": "safe\n",
    }
    for rel, text in files.items():
        p = tree / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    monkeypatch.setattr(cns, "BASE", tree)
    monkeypatch.setattr(rs, "BASE", tree)
    problems = cns.check()
    joined = "\n".join(problems)
    upload = rs.scan_upload_secrets(list(files))
    for rel in files:
        if rel == "README.txt":
            continue
        assert rel.replace("/", os.sep) in joined or rel in joined, (rel, problems)
        assert any(rel in p for p in upload), (rel, upload)
    # 注：upload 问题里路径统一为 forward slash；check 的 rel 平台相关，两者都在上面断言。
    posted: list[str] = []
    monkeypatch.setattr(rs, "read_token", lambda: "fake-token")
    monkeypatch.setattr(rs, "_post", lambda url, *a, **k: posted.append(url) or b"{}")
    monkeypatch.setattr(rs, "_put", lambda *a, **k: posted.append("PUT") or b"{}")
    monkeypatch.setattr(rs, "remote_snapshot", lambda *a, **k: ("c" * 40, {}))
    rc = rs.cmd_push(types.SimpleNamespace(
        ref="main", branch="main", message="m", forward=False, dry_run=False))
    assert rc != 0 and posted == [], f"H-07 载体应拒绝上传：rc={rc} posted={posted}"


def test_token_restore_scrub_handles_repr_escaped_and_cli_no_secret(
        worktmp, monkeypatch, capsys):
    """M-07：异常 repr 把 \\n/\\r\\n/\\t 转义时仍脱敏；CLI 只回安全类别。"""
    import token_restore as tr

    q_val = "FAKEQSECRET" + "0123456789"
    h_val = "FAKEHSECRET" + "0123456789"
    p_val = "FAKEPSECRET" + "0123456789"
    for sep in ("\n", "\r\n", "\t"):
        header = "Authorization: Bearer " + h_val + sep + "X-Other: injected"
        url = "https://private.example/" + p_val + sep + "/?sig=" + q_val
        texts = [
            f"boom {header!r} {url!r}",
            "boom " + json.dumps(header) + " " + json.dumps(url),
            "boom " + repr(header.encode("utf-8")) + " " + repr(url.encode("utf-8")),
            "boom " + header + " " + url,
        ]
        for text in texts:
            out = tr._scrub(text, url, header)
            for secret in (q_val, h_val, p_val, "injected"):
                assert secret not in out, f"{secret!r} 泄漏于 sep={sep!r}: {out!r}"
            assert "Bearer " not in out or h_val not in out

    # CLI 真实验证：header 含换行/CRLF/制表时只输出异常类别，不回显 header/token
    for sep in ("\n", "\r\n", "\t"):
        rc = tr.main([
            "--url", "https://private.example/token.txt?sig=" + q_val,
            "--header", "Authorization: Bearer " + h_val + sep + "X-Other: injected",
            "--dest", str(worktmp / "out.txt"),
        ])
        cap = capsys.readouterr()
        out = cap.out + cap.err
        assert rc == 2
        assert h_val not in out and q_val not in out
        assert "取不到" in out and "private.example" in out


def test_check_no_secret_output_snippet_is_redacted(worktmp, monkeypatch, capsys):
    """M-08：scan_file/check/CLI 输出只留路径:行:类型，不含假凭据。"""
    import check_no_secret as cns

    pat = _fake_gitee_token()
    tree = worktmp / "tree"
    tree.mkdir()
    p = tree / "leak.txt"
    p.write_text("GITEE_" + "TOKEN=" + pat + "\n", encoding="utf-8")
    hits = cns.scan_file(p)
    assert hits and pat not in repr(hits)
    monkeypatch.setattr(cns, "BASE", tree)
    problems = cns.check()
    assert problems and pat not in "\n".join(problems)
    rc = cns.main()
    cap = capsys.readouterr()
    out = cap.out + cap.err
    assert rc == 1
    assert pat not in out, f"CLI 输出泄漏凭据：{out!r}"
    assert "leak.txt" in out and "命中内容已脱敏" in out


def test_check_no_secret_m09_variants_hit_and_cmd_push_blocks(
        worktmp, monkeypatch, capsys):
    """M-09/低17：常见变体逐条 scan_file/scan_upload/真实 cmd_push 均拒绝。"""
    import check_no_secret as cns
    import remote_sync as rs

    bearer = _fake_bearer_token()
    pat = _fake_gitee_token()
    high = "ABCDEF0123456789" + "abcdef0123456789"
    variants = {
        "http_auth": "HTTP_" + "AUTHORIZATION=Bearer " + bearer + "\n",
        "my_auth": "MY_" + "AUTHORIZATION: token " + pat + "\n",
        "subscript": "os.environ[\"GITEE_" + "TOKEN\"] = \"" + pat + "\"\n",
        "annotation": "GITEE_" + "TOKEN: str = \"" + pat + "\"\n",
        "curl_proxy_eq": "curl --proxy-user=alice:" + pat + " https://gitee.com/x\n",
        "curl_proxy_sp": "curl --proxy-user alice:" + pat + " https://gitee.com/x\n",
        "curl_cont": "curl \\\\\n  --user alice:" + pat + " https://gitee.com/x\n",
        "url_bare": "https://" + pat + "@gitee.com/x.git\n",
        "ssh_key": "-----BEGIN OPENSSH " + "PRIVATE KEY-----\nAAAA\n",
        "my_header": "MY_" + "HEADER=X-Custom-Auth: " + high + "\n",
        "netrc": "machine gitee.com login alice password " + pat + "\n",
    }
    tree = worktmp / "tree"
    tree.mkdir()
    (tree / "README.txt").write_text("safe\n", encoding="utf-8")
    monkeypatch.setattr(cns, "BASE", tree)
    monkeypatch.setattr(rs, "BASE", tree)
    monkeypatch.setattr(rs, "STATE_FILE", tree / ".iia_sync.json")
    monkeypatch.setattr(rs, "read_token", lambda: "fake-token")
    posted: list[str] = []
    monkeypatch.setattr(rs, "_post", lambda url, *a, **k: posted.append(url) or b"{}")
    monkeypatch.setattr(rs, "_put", lambda url, *a, **k: posted.append("PUT") or b"{}")
    monkeypatch.setattr(rs, "remote_snapshot", lambda *a, **k: ("c" * 40, {}))
    for label, text in variants.items():
        p = tree / "notes.md"
        p.write_text(text, encoding="utf-8")
        hits = cns.scan_file(p)
        assert hits, f"M-09 变体漏检 {label}: {text!r}"
        assert pat not in repr(hits) and bearer not in repr(hits) and high not in repr(hits)
        up = rs.scan_upload_secrets(["notes.md"])
        assert up, f"upload 扫描漏检 {label}: {up}"
        posted.clear()
        capsys.readouterr()
        rc = rs.cmd_push(types.SimpleNamespace(
            ref="main", branch="main", message="m", forward=False, dry_run=False))
        assert rc != 0 and posted == [], f"{label}: rc={rc} posted={posted}"
        assert pat not in posted and bearer not in posted
    # 私钥文件名/file 路径硬拒绝与 .gitignore 同步
    for rel in ("id_rsa", "id_rsa.pub", "id_ed25519", "sub/id_ed25519-host",
                ".netrc", "id_ecdsa", "id_dsa"):
        assert rs._is_secret_rel(rel) is True, f"敏感文件名未拒绝：{rel}"
    for name in ("id_rsa", "id_ed25519", ".netrc"):
        p = tree / name
        p.write_text("placeholder\n", encoding="utf-8")
        assert cns.scan_file(p), f"敏感文件名 scan_file 应命中：{name}"
        assert rs.scan_upload_secrets([name]), f"敏感文件名 upload 扫描应命中：{name}"
    gitignore = (BASE / ".gitignore").read_text(encoding="utf-8")
    for pat_name in ("id_rsa*", "id_ed25519*", ".netrc", "*.ppk"):
        assert pat_name in gitignore, f".gitignore 缺少 {pat_name}"


def test_remote_sync_forward_scans_before_branch_and_dry_run_has_zero_writes(
        worktmp, monkeypatch, capsys):
    """M-10：forward 在扫描之后才建分支；dry-run 零 _post/_put。"""
    import remote_sync as rs

    pat = _fake_gitee_token()
    tree = worktmp / "tree"
    tree.mkdir()
    (tree / "README.txt").write_text("safe\n", encoding="utf-8")
    monkeypatch.setattr(rs, "BASE", tree)
    monkeypatch.setattr(rs, "STATE_FILE", tree / ".iia_sync.json")
    monkeypatch.setattr(rs, "read_token", lambda: "fake-token")
    posted: list[str] = []
    monkeypatch.setattr(rs, "_post", lambda url, *a, **k: posted.append(url) or b"{}")
    monkeypatch.setattr(rs, "_put", lambda url, *a, **k: posted.append("PUT") or b"{}")
    monkeypatch.setattr(rs, "remote_snapshot", lambda *a, **k: ("c" * 40, {}))

    (tree / "notes.md").write_text("GITEE_" + "TOKEN=" + pat + "\n", encoding="utf-8")
    rc = rs.cmd_push(types.SimpleNamespace(
        ref="main", branch="review-side-effect", message="m", forward=True, dry_run=True))
    assert rc != 0 and posted == [], f"forward+dry-run 命中前产生了远端写：{posted}"
    assert "已创建分支" not in capsys.readouterr().out

    (tree / "notes.md").write_text("clean\n", encoding="utf-8")
    rc2 = rs.cmd_push(types.SimpleNamespace(
        ref="main", branch="review-side-effect", message="m", forward=True, dry_run=True))
    assert rc2 == 0 and posted == [], f"dry-run 不得有 _post/_put：{posted}"
    assert "已创建分支" not in capsys.readouterr().out

    # 非 dry-run forward 只有在扫描通过后才创建分支
    rc3 = rs.cmd_push(types.SimpleNamespace(
        ref="main", branch="review-side-effect", message="m", forward=True, dry_run=False))
    assert rc3 == 0 and posted and "/branches" in posted[0], posted


def test_cache_gc_manifest_rejects_file_level_hardlinks(worktmp, monkeypatch, capsys):
    """M-11：可预测 tmp/目标硬链接不得截断外部 victim；失败非零且不写外部。"""
    import datetime as dt
    import cache_gc

    class Frozen(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 2, 3, 4, 5)

    monkeypatch.setattr(cache_gc, "dt", types.SimpleNamespace(datetime=Frozen))
    cache = worktmp / "cache"
    gc_dir = cache / ".gc"
    gc_dir.mkdir(parents=True)
    victim = worktmp / "victim.txt"
    victim_bytes = b"EXTERNAL-VICTIM-MUST-NOT-CHANGE"
    victim.write_bytes(victim_bytes)
    stamp = "20260102-030405"
    try:
        os.link(victim, gc_dir / f"manifest-{stamp}.json.tmp")
    except OSError:
        pytest.skip("当前文件系统不支持硬链接")
    with pytest.raises(OSError):
        cache_gc._write_manifest(cache, {"x": 1})
    assert victim.read_bytes() == victim_bytes
    (gc_dir / f"manifest-{stamp}.json.tmp").unlink()

    # 目标名硬链接也不得覆盖
    os.link(victim, gc_dir / f"manifest-{stamp}.json")
    with pytest.raises(OSError):
        cache_gc._write_manifest(cache, {"x": 2})
    assert victim.read_bytes() == victim_bytes
    (gc_dir / f"manifest-{stamp}.json").unlink()

    # 通过 CLI apply 触发审计写入失败：必须非零且不称“清扫完成”
    old = _old_file(cache / "derived" / "daily" / "old.pkl", "old")
    os.link(victim, gc_dir / f"manifest-{stamp}.json.tmp")
    try:
        rc = cache_gc.main(["--cache-dir", str(cache), "--apply", "--target-mb", "0",
                            "--json"])
        cap = capsys.readouterr()
        out = cap.out + cap.err
        assert rc != 0, out
        assert "清扫完成" not in out
        assert victim.read_bytes() == victim_bytes
        json_lines = [line for line in out.splitlines() if line.strip().startswith("{")]
        if json_lines:
            assert json.loads(json_lines[-1])["ok"] is False
        # 正常路径仍可写单链接新 manifest，且不再使用可预测 tmp
        (gc_dir / f"manifest-{stamp}.json.tmp").unlink()
        m = cache_gc._write_manifest(cache, {"ok": True})
        assert m.is_file() and m.stat().st_nlink == 1
        assert victim.read_bytes() == victim_bytes
    finally:
        for leftover in gc_dir.glob("manifest-*.json.tmp"):
            try:
                leftover.unlink()
            except OSError:
                pass


def test_iia_cleanup_audit_and_lock_hardlinks_rejected(
        worktmp, monkeypatch, capsys):
    """M-11/低16：外部审计/锁硬链接不得追加/锁定；拒绝且不发“已写审计”。"""
    import iia_cleanup

    repo = worktmp / "repo"
    _make_mini_repo(repo)
    gc_dir = repo / "cache" / ".gc"
    gc_dir.mkdir(parents=True)
    victim = worktmp / "victim.txt"
    vbytes = b"EXTERNAL-AUDIT-VICTIM"
    victim.write_bytes(vbytes)
    try:
        os.link(victim, gc_dir / "cleanup_audit.jsonl")
    except OSError:
        pytest.skip("当前文件系统不支持硬链接")
    monkeypatch.setattr(iia_cleanup, "DEFAULT_REPO", repo)
    (repo / "stale.log").write_text("stale", encoding="utf-8")
    rc = iia_cleanup.main(["--apply", "--repo", str(repo), "--trigger", "test"])
    out = capsys.readouterr().out
    assert rc != 0 and "不能视为清理完成" in out
    assert victim.read_bytes() == vbytes
    assert (repo / "stale.log").is_file(), "固定审计文件不安全时应在入口整次拒绝"
    (gc_dir / "cleanup_audit.jsonl").unlink()

    # cleanup.lock 硬链接：auto_cleanup 必须失败、不写外部、不声称已写审计
    os.link(victim, gc_dir / "cleanup.lock")
    res = iia_cleanup.auto_cleanup("review", repo=repo, force=True)
    assert res["ok"] is False and res["rc"] != 0, res
    assert res.get("audit_written") is False
    assert victim.read_bytes() == vbytes
    assert iia_cleanup._acquire_lock(repo) is None
    assert victim.read_bytes() == vbytes
    lines: list[str] = []
    iia_cleanup.report_auto(res, print_fn=lines.append)
    report = "\n".join(lines)
    assert "已写审计" not in report and "未写审计" in report
    assert victim.read_bytes() == vbytes


def test_cache_gc_readonly_delete_failure_is_nonzero(worktmp, monkeypatch, capsys):
    """M-12：删除失败记录 failed，ApplyReport/CLI/JSON 均非成功且不称完成。"""
    import cache_gc

    cache = worktmp / "cache"
    target = _old_file(cache / "derived" / "daily" / "readonly-old.pkl", "readonly")
    if os.name == "nt":
        os.chmod(target, 0o444)
        orig_unlink = None
    else:
        orig_unlink = os.unlink

        def fail_unlink(path, *a, **k):
            if pathlib.Path(path) == target:
                raise PermissionError("simulated read-only delete failure")
            return orig_unlink(path, *a, **k)

        monkeypatch.setattr(cache_gc.os, "unlink", fail_unlink)
    try:
        rc = cache_gc.main(["--cache-dir", str(cache), "--apply", "--target-mb", "0",
                            "--json"])
        cap = capsys.readouterr()
        out = cap.out + cap.err
        assert target.is_file(), "只读/失败文件不应从磁盘消失"
        assert rc != 0, out
        assert "清扫完成" not in out
        assert "清扫未完成" in out and "回收失败" in out
        json_lines = [line for line in out.splitlines() if line.strip().startswith("{")]
        assert json_lines and json.loads(json_lines[-1])["ok"] is False
    finally:
        if os.name == "nt":
            try:
                os.chmod(target, 0o666)
            except OSError:
                pass


def test_check_no_secret_low14_uuid_context_and_placeholder(worktmp):
    import check_no_secret as cns

    fake_uuid = "-".join(["aaaaaaaa", "bbbb", "4ccc", "8ddd", "eeeeeeeeeeee"])
    ctx = worktmp / "ctx.txt"
    ctx.write_text(f'request_id = "{fake_uuid}"\n', encoding="utf-8")
    assert cns.scan_file(ctx) == []
    # L-01：普通 id / 标识符字段不因值恰为 UUID 而误报
    plain_id = worktmp / "plain_id.txt"
    plain_id.write_text(f'id = "{fake_uuid}"\n', encoding="utf-8")
    assert cns.scan_file(plain_id) == []
    json_id = worktmp / "json_id.txt"
    json_id.write_text(f'{{"request_id": "{fake_uuid}"}}\n', encoding="utf-8")
    assert cns.scan_file(json_id) == []
    tok = worktmp / "tok.txt"
    tok.write_text(f'token = "{fake_uuid}"\n', encoding="utf-8")
    assert cns.scan_file(tok), "凭据字段里的 UUID 形态 token 仍须命中"
    compat = worktmp / "compat.txt"
    compat.write_text(f'T = "{fake_uuid}"\n', encoding="utf-8")
    assert cns.scan_file(compat), "无字段上下文的普通赋值保持既有兼容命中"
    ph = worktmp / "ph.txt"
    ph.write_text('GITEE_' + 'TOKEN="your_personal_access_token"\n', encoding="utf-8")
    assert cns.scan_file(ph) == []
    standard = worktmp / "standard.txt"
    standard.write_text('id = "123e4567-e89b-42d3-a456-426614174000"\n', encoding="utf-8")
    assert cns.scan_file(standard) == []


def test_check_no_secret_official_html_data_value_uuid_is_identifier(worktmp):
    """官方公开网页 raw 里的 data-value GUID 是页面控件标识，不是凭据。

    仅限 HTML 属性语境；普通赋值与 token 字段里的 UUID 仍必须命中。
    """
    import check_no_secret as cns

    fake_uuid = "-".join(["aaaaaaaa", "bbbb", "4ccc", "8ddd", "eeeeeeeeeeee"])
    page = worktmp / "page.html"
    page.write_text(
        '<div class="select-item" data-value="{' + fake_uuid + '}" '
        'data-target="true"><a href="#">All</a></div>\n',
        encoding="utf-8")
    assert cns.scan_file(page) == []
    plain = worktmp / "plain.html"
    plain.write_text(f'<div value="{fake_uuid}"></div>\n', encoding="utf-8")
    assert cns.scan_file(plain), "无标识语境的普通 value 仍须命中"
    tok = worktmp / "tok_html_ctx.txt"
    tok.write_text(f'token = "{fake_uuid}"\n', encoding="utf-8")
    assert cns.scan_file(tok), "凭据字段里的 UUID 形态 token 仍须命中"


def test_python39_future_annotations_in_publish_and_verify_remote():
    import ast

    for name in ("publish.py", "verify_remote.py"):
        src = (BASE / name).read_text(encoding="utf-8")
        tree = ast.parse(src, filename=name, feature_version=(3, 9))
        assert any(
            isinstance(n, ast.ImportFrom) and n.module == "__future__"
            and any(alias.name == "annotations" for alias in n.names)
            for n in tree.body
        ), f"{name} 缺少 from __future__ import annotations"


def test_remote_sync_single_file_isolated_status_and_retry_mock(worktmp):
    """N-01：只复制 remote_sync.py 到隔离目录（无仓库模块）仍可启动、status、重试。"""
    iso = worktmp / "isolated_status"
    iso.mkdir()
    shutil.copy2(BASE / "remote_sync.py", iso / "remote_sync.py")
    driver = worktmp / "status_driver.py"
    driver.write_text("\n".join([
        "import contextlib, io, pathlib, sys, urllib.error",
        "iso = sys.argv[1]",
        "sys.path.insert(0, iso)",
        "import remote_sync as rs",
        "assert pathlib.Path(rs.__file__).resolve().parent == pathlib.Path(iso).resolve()",
        "rs.read_token = lambda: ''",
        "rs.remote_snapshot = lambda *a, **k: ('a' * 40, {'README.md': {'sha': rs.git_blob_sha(b'safe'), 'size': 4}})",
        "out = io.StringIO()",
        "with contextlib.redirect_stdout(out):",
        "    rc = rs.main(['status'])",
        "assert rc == 0, out.getvalue()",
        "calls = []",
        "class Resp:",
        "    def __enter__(self): return self",
        "    def __exit__(self, *a): return False",
        "    def read(self): return b'{\"ok\": true}'",
        "def fake_open(req, timeout=0):",
        "    calls.append(req.full_url)",
        "    if len(calls) == 1: raise urllib.error.URLError('transient')",
        "    return Resp()",
        "orig_open = rs._open_safe",
        "rs._open_safe = fake_open",
        "try:",
        "    data = rs._get('https://example.invalid/x', retries=3)",
        "finally:",
        "    rs._open_safe = orig_open",
        "assert data == {'ok': True} and len(calls) == 2, (data, calls)",
        "try:",
        "    rs._get('http://127.0.0.1:1/x', retries=1)",
        "except RuntimeError:",
        "    pass",
        "else:",
        "    raise AssertionError('http initial must be rejected')",
        "print('SINGLE_STATUS_RETRY_OK')",
    ]) + "\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"})
    h = subprocess.run([sys.executable, "-B", "remote_sync.py", "--help"],
                       cwd=str(iso), env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    assert h.returncode == 0, h.stderr
    r = subprocess.run([sys.executable, "-B", str(driver), str(iso)],
                       cwd=str(iso), env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 0, (r.stdout or "") + (r.stderr or "")
    assert "SINGLE_STATUS_RETRY_OK" in r.stdout


def test_check_no_secret_self_source_is_not_exempt(worktmp, monkeypatch):
    """N-02：check_no_secret.py 自身不再整文件豁免；追加的假 PAT 两门都命中并阻止上传。"""
    import check_no_secret as cns
    import remote_sync as rs

    pat = _fake_gitee_token()
    tree = worktmp / "tree"
    tree.mkdir()
    copied = tree / "check_no_secret.py"
    shutil.copy2(BASE / "check_no_secret.py", copied)
    # 原始自源文件必须保持零自噪声（不靠文件名/整文件豁免）
    assert cns.scan_file(BASE / "check_no_secret.py") == []
    with copied.open("a", encoding="utf-8") as fh:
        fh.write("\nGITEE_" + "TOKEN=" + pat + "\n")
    hits = cns.scan_file(copied)
    assert hits
    monkeypatch.setattr(cns, "BASE", tree)
    monkeypatch.setattr(rs, "BASE", tree)
    problems = cns.check()
    assert any("check_no_secret.py" in p for p in problems), problems
    upload = rs.scan_upload_secrets(["check_no_secret.py"])
    assert any("check_no_secret.py" in p for p in upload), upload
    posted: list[str] = []
    monkeypatch.setattr(rs, "read_token", lambda: "fake-token")
    monkeypatch.setattr(rs, "_post", lambda url, *a, **k: posted.append(url) or b"{}")
    monkeypatch.setattr(rs, "_put", lambda *a, **k: posted.append("PUT") or b"{}")
    monkeypatch.setattr(rs, "remote_snapshot", lambda *a, **k: ("c" * 40, {}))
    rc = rs.cmd_push(types.SimpleNamespace(
        ref="main", branch="main", message="m", forward=False, dry_run=False))
    assert rc != 0 and posted == [], f"自源文件追加凭据后仍上传：rc={rc} posted={posted}"


def test_check_no_secret_curl_custom_header_forms_and_benign(worktmp, monkeypatch):
    """N-03：curl -H/--header 任意 key:value 复用值级判定；Accept/User-Agent 不误报。"""
    import check_no_secret as cns
    import remote_sync as rs

    high = "ABCDEF0123456789" + "abcdef0123456789"
    key = "X-Custom-Auth: "
    variants = {
        "double": "curl -H \"" + key + high + "\" https://example.invalid/x\n",
        "single": "curl -H '" + key + high + "' https://example.invalid/x\n",
        "long_eq": "curl --header=\"" + key + high + "\" https://example.invalid/x\n",
        "long_sp": "curl --header '" + key + high + "' https://example.invalid/x\n",
        "unquoted": "curl -H " + key + high + " https://example.invalid/x\n",
        "glued": "curl -H\"" + key + high + "\" https://example.invalid/x\n",
    }
    tree = worktmp / "tree"
    tree.mkdir()
    (tree / "README.txt").write_text("safe\n", encoding="utf-8")
    monkeypatch.setattr(cns, "BASE", tree)
    monkeypatch.setattr(rs, "BASE", tree)
    monkeypatch.setattr(rs, "STATE_FILE", tree / ".iia_sync.json")
    monkeypatch.setattr(rs, "read_token", lambda: "fake-token")
    posted: list[str] = []
    monkeypatch.setattr(rs, "_post", lambda url, *a, **k: posted.append(url) or b"{}")
    monkeypatch.setattr(rs, "_put", lambda url, *a, **k: posted.append("PUT") or b"{}")
    monkeypatch.setattr(rs, "remote_snapshot", lambda *a, **k: ("c" * 40, {}))
    for name, text in variants.items():
        p = tree / "notes.md"
        p.write_text(text, encoding="utf-8")
        hits = cns.scan_file(p)
        assert hits and high not in repr(hits), f"N-03 漏检 {name}: {hits}"
        posted.clear()
        rc = rs.cmd_push(types.SimpleNamespace(
            ref="main", branch="main", message="m", forward=False, dry_run=False))
        assert rc != 0 and posted == [], f"{name}: rc={rc} posted={posted}"
    benign = tree / "benign_curl.md"
    benign.write_text("\n".join([
        "curl -H 'Accept: application/json' https://example.invalid/x",
        "curl -H \"User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64)\" https://example.invalid/x",
        "curl --header 'Cache-Control: no-cache' https://example.invalid/x",
    ]) + "\n", encoding="utf-8")
    assert cns.scan_file(benign) == []
    assert rs.scan_upload_secrets(["benign_curl.md"]) == []


def test_check_no_secret_r02_r2_benign_ua_and_alpha_hyphen_header(
        worktmp, monkeypatch, capsys):
    """R-02/R2：常见 product/version UA 不误报；敏感头名纯字母连字符高熵仍拦截。"""
    import check_no_secret as cns
    import remote_sync as rs

    alpha = "-".join(["abcd", "efgh", "ijkl", "mnop", "qrst"])
    benign_lines = [
        'curl -H "User-Agent: Python-urllib/3.12" https://example.invalid/x',
        'curl -H "User-Agent: python-requests/2.32.3" https://example.invalid/x',
        "curl -H 'User-Agent: PostmanRuntime/7.43.0' https://example.invalid/x",
        'curl --header "User-Agent: Go-http-client/2.0" https://example.invalid/x',
        'curl -H "User-Agent: MyApp/2024.12.31" https://example.invalid/x',
        "curl -H 'Accept: application/json' https://example.invalid/x",
        'curl --header \'Content-Type: application/json; charset=utf-8\' https://example.invalid/x',
        "curl -H 'Cache-Control: no-cache' https://example.invalid/x",
        "USER_AGENT_" + "HEADER=User-Agent: Python-urllib/3.12",
    ]
    benign = worktmp / "benign_ua.md"
    benign.write_text("\n".join(benign_lines) + "\n", encoding="utf-8")
    assert cns.scan_file(benign) == []
    malicious = {
        "r2_var_unquoted": "AUTH_" + "HEADER=X-Api-Key: " + alpha + "\n",
        "r2_var_quoted": "AUTH_" + "HEADER=\"X-Api-Key: " + alpha + "\"\n",
        "r2_curl": 'curl -H "X-Api-Key: ' + alpha + '" https://example.invalid/x\n',
        "r2_curl_glued": "curl -H" + "X-Api-Key:" + alpha
                         + " https://example.invalid/x\n",
        "r2_curl_glued_space": "curl -H" + "X-Api-Key: " + alpha
                               + " https://example.invalid/x\n",
        "r2_curl_eq_glued": "curl -H=" + "X-Api-Key:" + alpha
                            + " https://example.invalid/x\n",
        "custom_auth_glued": "curl -H" + "X-Custom-Auth:" + alpha
                             + " https://example.invalid/x\n",
        "custom_auth": 'curl -H "X-Custom-Auth: ' + alpha + '" https://example.invalid/x\n',
        "bearer": 'curl -H "' + "X-Custom-Auth: " + "Bearer " + alpha
                  + '" https://example.invalid/x\n',
        "authorization": 'curl -H "' + "Authorization: " + "Bearer " + alpha
                         + '" https://example.invalid/x\n',
    }
    tree = worktmp / "tree"
    tree.mkdir()
    (tree / "README.txt").write_text("safe\n", encoding="utf-8")
    monkeypatch.setattr(cns, "BASE", tree)
    monkeypatch.setattr(rs, "BASE", tree)
    monkeypatch.setattr(rs, "STATE_FILE", tree / ".iia_sync.json")
    monkeypatch.setattr(rs, "read_token", lambda: "fake-token")
    posted: list[str] = []
    monkeypatch.setattr(rs, "_post", lambda url, *a, **k: posted.append(url) or b"{}")
    monkeypatch.setattr(rs, "_put", lambda url, *a, **k: posted.append("PUT") or b"{}")
    monkeypatch.setattr(rs, "remote_snapshot", lambda *a, **k: ("c" * 40, {}))
    benign_repo = tree / "benign_ua.md"
    benign_repo.write_text("\n".join(benign_lines) + "\n", encoding="utf-8")
    assert rs.scan_upload_secrets([benign_repo.name]) == []
    for name, text in malicious.items():
        p = tree / "notes.md"
        p.write_text(text, encoding="utf-8")
        hits = cns.scan_file(p)
        assert hits and alpha not in repr(hits), f"R2/N-03 漏检 {name}: {hits}"
        posted.clear()
        rc = rs.cmd_push(types.SimpleNamespace(
            ref="main", branch="main", message="m", forward=False, dry_run=False))
        assert rc != 0 and posted == [], f"{name}: rc={rc} posted={posted}"
    # 良性 UA/头文件不应阻止上传（单独干净树验证）
    only_tree = worktmp / "tree_benign_only"
    only_tree.mkdir()
    (only_tree / "README.txt").write_text("safe\n", encoding="utf-8")
    (only_tree / "benign_ua.md").write_text("\n".join(benign_lines) + "\n",
                                            encoding="utf-8")
    monkeypatch.setattr(cns, "BASE", only_tree)
    monkeypatch.setattr(rs, "BASE", only_tree)
    posted.clear()
    rc_benign = rs.cmd_push(types.SimpleNamespace(
        ref="main", branch="main", message="m", forward=False, dry_run=False))
    assert rc_benign == 0 and posted, f"良性 UA 被误拦或未上传：rc={rc_benign} posted={posted}"


def test_remote_sync_http_errors_retry_close_and_body_readable(
        worktmp, monkeypatch):
    """R-01：真实 HTTPS 503 重试/最终403/写重试/404 body 均关闭响应且无 ResourceWarning。"""
    import base64
    import gc
    import http.server
    import ssl
    import urllib.error
    import warnings
    import remote_sync as rs

    cert = worktmp / "cert.pem"
    key = worktmp / "key.pem"
    cert.write_bytes(base64.b64decode(_TLS_CERT_B64))
    key.write_bytes(base64.b64decode(_TLS_KEY_B64))
    orig_ctx = ssl.create_default_context
    monkeypatch.setattr(ssl, "create_default_context",
                        lambda *a, **k: orig_ctx(cafile=str(cert)))
    counts = {"flaky": 0, "write_flaky": 0}

    class H(http.server.BaseHTTPRequestHandler):
        def _send(self, code, body, ctype="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.close_connection = True
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):                                       # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/flaky":
                counts["flaky"] += 1
                if counts["flaky"] <= 2:
                    self._send(503, b"upstream-down", "text/plain")
                else:
                    self._send(200, b'{"ok": true}')
            elif path == "/forbid":
                self._send(403, b"forbidden-body", "text/plain")
            elif path.startswith("/contents/"):
                self._send(404, b"contents-not-found", "text/plain")
            elif path.startswith("/raw/"):
                self._send(404, b"download-missing-body", "text/plain")
            else:
                self._send(404, b"not-found")

        def do_POST(self):                                      # noqa: N802
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length:
                self.rfile.read(length)
            path = self.path.split("?", 1)[0]
            if path == "/write-flaky":
                counts["write_flaky"] += 1
                if counts["write_flaky"] <= 2:
                    self._send(503, b"write-down", "text/plain")
                else:
                    self._send(200, b'{"ok": true}')
            elif path == "/write-forbid":
                self._send(403, b"write-forbidden-body", "text/plain")
            elif path == "/branches":
                self._send(409, b'{"message":"already exists"}')
            elif path.startswith("/contents/"):
                self._send(200, b'{"content":{}}')
            else:
                self._send(404, b"not-found")

        def do_PUT(self):                                       # noqa: N802
            self.do_POST()

        def log_message(self, fmt, *args):
            pass

    server = _start_https_server(H, cert, key)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"https://127.0.0.1:{port}"
    monkeypatch.setattr(rs.time, "sleep", lambda *_: None)
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            data = rs._get(base + "/flaky", retries=5)
            assert data == {"ok": True} and counts["flaky"] == 3

            with pytest.raises(urllib.error.HTTPError) as ei:
                rs._get(base + "/forbid", retries=1)
            err = ei.value
            assert err.code == 403
            assert getattr(err.fp, "closed", False) is True
            assert err.read() == b"forbidden-body"
            err.close()

            wdata = rs._write_with_retry(
                lambda u, d: rs._post(u, d), base + "/write-flaky", {"x": 1})
            assert wdata == b'{"ok": true}' and counts["write_flaky"] == 3
            with pytest.raises(urllib.error.HTTPError) as ei2:
                rs._post(base + "/write-forbid", {"x": 1})
            err2 = ei2.value
            assert err2.code == 403 and getattr(err2.fp, "closed", False) is True
            assert err2.read() == b"write-forbidden-body"
            err2.close()

            # _contents_get 404 返回 None 且关闭；download_to 404 body 可读且关闭
            monkeypatch.setattr(rs, "API", base)
            assert rs._contents_get("missing.txt", "main", "fake-token") is None
            dest = worktmp / "download_missing"
            monkeypatch.setattr(rs, "RAW", base + "/raw")
            monkeypatch.setattr(rs, "remote_snapshot",
                                lambda *a, **k: ("d" * 40, {
                                    "missing.txt": {
                                        "sha": rs.git_blob_sha(b"expected"), "size": 8}}))
            with pytest.raises(urllib.error.HTTPError) as ei3:
                rs.download_to(dest, token=None)
            err3 = ei3.value
            assert err3.code == 404 and getattr(err3.fp, "closed", False) is True
            assert err3.read() == b"download-missing-body"
            err3.close()

            # 分支创建 409 错误体路径：读取 body 后 finally 关闭，无 ResourceWarning
            branch_repo = worktmp / "branch_repo"
            branch_repo.mkdir()
            (branch_repo / "README.txt").write_text("safe\n", encoding="utf-8")
            monkeypatch.setattr(rs, "BASE", branch_repo)
            monkeypatch.setattr(rs, "STATE_FILE", branch_repo / ".iia_sync.json")
            monkeypatch.setattr(rs, "read_token", lambda: "fake-token")
            monkeypatch.setattr(rs, "API", base)
            monkeypatch.setattr(rs, "remote_snapshot",
                                lambda *a, **k: ("c" * 40, {}))
            rc = rs.cmd_push(types.SimpleNamespace(
                ref="main", branch="r01-branch", message="m", forward=True, dry_run=False))
            assert rc == 0
            del data, err, err2, err3, wdata
            gc.collect()
            leaked = [w for w in caught if issubclass(w.category, ResourceWarning)]
            assert leaked == [], [str(w.message) for w in leaked]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
