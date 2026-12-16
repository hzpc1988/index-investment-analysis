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
        ".git", "cache", "reports", "reports_*", "reports_server", "__pycache__",
        ".pytest_tmp", ".test_tmp", ".pytest_cache", "*.pyc")
    _shutil.copytree(BASE, copy_dir, ignore=ignore)
    assert not (copy_dir / ".git").exists()
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(worktmp),
           "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    probe = subprocess.run(
        ["git", "-C", str(copy_dir), "rev-parse", "--is-inside-work-tree"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=30, env=env)
    assert probe.returncode != 0, "隔离副本仍被 git 发现父仓库，未形成无-git 环境"
    r = subprocess.run(
        [sys.executable, "-B", str(copy_dir / "ci_check.py"), "--quick"],
        cwd=str(copy_dir), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=240)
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
