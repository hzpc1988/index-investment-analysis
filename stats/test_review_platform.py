#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v393 评审平台/发布/同步/缓存修复回归（R-01/R-02/M-01/M-02/M-03/L-03/L-04/L-05/L-08）。

全部离线、隔离在仓库内临时目录；不真实联网、不调用 Gitee/网盘/发布、不读取真实凭据。
"""
from __future__ import annotations

import base64
import datetime as _real_dt
import json
import os
import pathlib
import shutil
import subprocess
import sys
import types
import uuid

import pytest

BASE = pathlib.Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))


@pytest.fixture()
def tmp():
    root = BASE / ".test_tmp"
    root.mkdir(exist_ok=True)
    d = root / ("review_" + uuid.uuid4().hex)
    d.mkdir()
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _copy_repo(tmp: pathlib.Path) -> pathlib.Path:
    """隔离副本：带上源码/文档/锁，不带 .git/缓存/报告/临时目录。"""
    root = tmp / "repo"

    def ignore(_dir, names):
        bad = {".git", "cache", ".test_tmp", ".pytest_tmp", "__pycache__",
               ".pytest_cache", "_snapshots", "_sync_conflicts", ".iia_traces"}
        return {n for n in names
                if n in bad or n.startswith("reports") or n.endswith((".pyc", ".log"))}

    shutil.copytree(BASE, root, ignore=ignore)
    return root


def _bind_release(root: pathlib.Path, monkeypatch):
    import docs_current
    import install
    import precommit_check
    import release
    import version_consistency

    monkeypatch.setattr(release, "BASE", root)
    monkeypatch.setattr(release, "VERSION_FILE", root / "VERSION")
    monkeypatch.setattr(release, "MANIFEST", root / "manifest.json")
    monkeypatch.setattr(release, "PLAN", root / "指数投资分析Skill方案.md")
    monkeypatch.setattr(release, "RECORD", root / "论证过程记录.md")
    monkeypatch.setattr(release, "CHANGELOG", root / "CHANGELOG.md")
    monkeypatch.setattr(docs_current, "BASE", root)
    monkeypatch.setattr(version_consistency, "BASE", root)
    monkeypatch.setattr(version_consistency, "LOCK", root / "version_lock.json")
    monkeypatch.setattr(precommit_check, "BASE", root)
    # 测试绝不触碰真实用户目录的注册副本：把 install.SKILLS_HOME 指到隔离临时目录
    monkeypatch.setattr(install, "SKILLS_HOME", root.parent / "codebuddy_skills")
    return release, docs_current, version_consistency


def _freeze_release_date(monkeypatch, year: int, month: int, day: int):
    import release

    class _FrozenDate(_real_dt.date):
        @classmethod
        def today(cls):
            return cls(year, month, day)

    monkeypatch.setattr(release, "dt", types.SimpleNamespace(date=_FrozenDate))


def _snapshot(root: pathlib.Path, paths) -> dict:
    return {p: (p.read_bytes() if p.is_file() else None) for p in paths}


def _git(root: pathlib.Path, *args, check: bool = False):
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise AssertionError(f"git {args} failed rc={r.returncode}: {r.stdout}\n{r.stderr}")
    return r


def _init_git_repo(root: pathlib.Path) -> str:
    """把隔离副本变成真实临时 git 仓库并提交 baseline；返回 baseline HEAD。"""
    if not shutil.which("git"):
        pytest.skip("git 不可用")
    r = _git(root, "init", "-q")
    if r.returncode != 0:
        pytest.skip("git init 不可用")
    _git(root, "config", "user.email", "tester@example.invalid", check=True)
    _git(root, "config", "user.name", "tester", check=True)
    _git(root, "add", "-A", check=True)
    _git(root, "commit", "-qm", "baseline", check=True)
    return _git(root, "rev-parse", "HEAD", check=True).stdout.strip()


def _stub_release_gates(monkeypatch, release, *, stale=None):
    monkeypatch.setattr(release, "gate_selfcheck",
                        lambda *, allow_version_drift=False: True)
    monkeypatch.setattr(release, "gate_docs", lambda **kw: True)
    monkeypatch.setattr(release, "stale_tickets", lambda: list(stale or []))


# ---------------------------------------------------------------- M-01 token 解析
def test_m01_token_from_file_multiline_comment_single_mirror_json(tmp, monkeypatch):
    import config
    import token_pool

    first = "a" * 36
    second = "b" * 36
    pool = tmp / "tokens"
    pool.write_text("# my two tokens\n\n" + first + "\n" + second + "\n", encoding="utf-8")
    assert config._token_from_file(pool) == first
    monkeypatch.setattr(token_pool, "POOL", pool)
    assert token_pool._read_lines(pool)[0] == first
    assert config._token_from_file(pool) == token_pool._read_lines(pool)[0]

    single = tmp / "single"
    single.write_text(first + "\n", encoding="utf-8")
    assert config._token_from_file(single) == first

    commented = tmp / "commented"
    commented.write_text("# header\n\n# second\n" + second + "\n" + first + "\n",
                         encoding="utf-8")
    assert config._token_from_file(commented) == second

    mirror = tmp / ".lixinger_secrets"
    mirror.write_text("# v67 mirror\nlixinger_saved_at=2026-01-01\n"
                      "lixinger_tokens = " + first + ", " + second + "\n",
                      encoding="utf-8")
    assert config._token_from_file(mirror) == first
    monkeypatch.setattr(token_pool, "SECRETS", mirror)
    assert token_pool.shadow_tokens() == [first, second]

    empty_mirror = tmp / "empty_mirror"
    empty_mirror.write_text("# c\nlixinger_tokens=\nlixinger_saved_at=2026-01-01\n",
                            encoding="utf-8")
    assert config._token_from_file(empty_mirror) == ""

    js = tmp / "token.json"
    js.write_text(json.dumps({"token": second}), encoding="utf-8")
    assert config._token_from_file(js) == second


def test_m01_read_token_matches_token_pool_first_candidate(tmp, monkeypatch):
    import config
    import token_pool

    first = "1" * 36
    second = "2" * 36
    pool = tmp / ".lixinger_tokens"
    pool.write_text("# comments are not tokens\n\n" + first + "\n" + second + "\n",
                    encoding="utf-8")
    monkeypatch.delenv(config.TOKEN_ENV, raising=False)
    monkeypatch.delenv("LIXINGER_TOKEN", raising=False)
    monkeypatch.setattr(config, "TOKEN_FILE_CANDIDATES", (pool,))
    monkeypatch.setattr(config, "TOKEN_JSON_CANDIDATES", ())
    monkeypatch.setattr(token_pool, "MAIN", tmp / "missing_main")
    monkeypatch.setattr(token_pool, "POOL", pool)
    monkeypatch.setattr(token_pool, "SECRETS", tmp / "missing_secrets")
    monkeypatch.setattr(token_pool, "DEAD", tmp / "missing_dead")
    monkeypatch.setattr(token_pool, "HIST", tmp / "missing_hist")
    assert config.read_token() == first
    assert config.read_token() == token_pool.candidates()[0]


def test_l04_bom_bare_token_json_and_onboarding(tmp, monkeypatch):
    """L-04/BOM 回归：UTF-8 BOM 不得进入 token 前缀，也不得让 JSON 解析失败。"""
    import config
    import onboarding_check
    import token_pool
    import token_probe

    tok = "5" * 36
    other = "6" * 36
    bom = b"\xef\xbb\xbf"

    bare = tmp / "bom_bare"
    bare.write_bytes(bom + tok.encode("utf-8") + b"\n")
    assert config._token_from_file(bare) == tok
    assert not config._token_from_file(bare).startswith("\ufeff")

    pool = tmp / "bom_pool"
    pool.write_bytes(bom + ("# comment\n\n" + tok + "\n" + other + "\n").encode("utf-8"))
    assert config._token_from_file(pool) == tok
    monkeypatch.setattr(token_pool, "POOL", pool)
    assert token_pool._read_lines(pool)[0] == tok

    js = tmp / "bom.json"
    js.write_bytes(bom + json.dumps({"token": tok}).encode("utf-8"))
    assert config._token_from_file(js) == tok

    # token_pool.candidates 的 MAIN 读取也需兼容 BOM
    main_bom = tmp / "bom_main"
    main_bom.write_bytes(bom + tok.encode("utf-8") + b"\n")
    monkeypatch.delenv("LIXINGER_TOKEN", raising=False)
    monkeypatch.setattr(token_pool, "MAIN", main_bom)
    monkeypatch.setattr(token_pool, "SECRETS", tmp / "missing_secrets")
    monkeypatch.setattr(token_pool, "DEAD", tmp / "missing_dead")
    assert token_pool.candidates()[0] == tok

    # onboarding：BOM 裸 token 文件与 BOM JSON 都存在时都能正确探测
    for kind in ("bare_bom", "json_bom"):
        home = tmp / ("home_" + kind)
        home.mkdir()
        monkeypatch.delenv("LIXINGER_TOKEN", raising=False)
        if kind == "bare_bom":
            p = home / ".lixinger_tokens"
            p.write_bytes(bom + ("# c\n" + tok + "\n" + other + "\n").encode("utf-8"))
        else:
            p = home / ".lixinger" / "token.json"
            p.parent.mkdir()
            p.write_bytes(bom + json.dumps({"token": tok}).encode("utf-8"))
        seen: list[str] = []
        monkeypatch.setattr(token_probe, "probe_one",
                            lambda t: (seen.append(t) or (True, "ok")))
        res = onboarding_check._lixinger(home)
        assert res["state"] == "valid", res
        assert seen == [tok], seen


# ---------------------------------------------------------------- L-04 onboarding 解析
@pytest.mark.parametrize("kind", ["secrets_mirror", "pool_multiline", "json"])
def test_l04_onboarding_lixinger_matches_config_parser(tmp, monkeypatch, kind):
    import config
    import onboarding_check
    import token_pool
    import token_probe

    home = tmp / kind
    home.mkdir()
    first = "3" * 36
    second = "4" * 36
    if kind == "secrets_mirror":
        p = home / ".lixinger_secrets"
        p.write_text("# mirror\nlixinger_tokens=" + first + "," + second
                     + "\nlixinger_saved_at=2026-01-01\n", encoding="utf-8")
    elif kind == "pool_multiline":
        p = home / ".lixinger_tokens"
        p.write_text("# first non-comment line is the token\n\n" + first + "\n"
                     + second + "\n", encoding="utf-8")
    else:
        p = home / ".lixinger" / "token.json"
        p.parent.mkdir()
        p.write_text(json.dumps({"token": first}), encoding="utf-8")

    monkeypatch.delenv("LIXINGER_TOKEN", raising=False)
    seen: list[str] = []

    def fake_probe(tok):
        seen.append(tok)
        return True, "ok"

    monkeypatch.setattr(token_probe, "probe_one", fake_probe)
    result = onboarding_check._lixinger(home)
    assert result["state"] == "valid", result
    assert seen == [first]

    monkeypatch.delenv(config.TOKEN_ENV, raising=False)
    monkeypatch.setattr(config, "TOKEN_FILE_CANDIDATES",
                        (home / ".lixinger_token", home / ".lixinger_tokens",
                         home / ".lixinger_secrets"))
    monkeypatch.setattr(config, "TOKEN_JSON_CANDIDATES",
                        (home / ".lixinger" / "token.json",))
    monkeypatch.setattr(token_pool, "MAIN", home / ".lixinger_token")
    assert config.read_token() == seen[0]


# ---------------------------------------------------------------- remote_sync 测试桩
def _rs_base(monkeypatch, root):
    import remote_sync as rs

    monkeypatch.setattr(rs, "BASE", root)
    monkeypatch.setattr(rs, "STATE_FILE", root / ".iia_sync.json")
    monkeypatch.setattr(rs, "read_token", lambda: "")
    monkeypatch.setattr(rs.time, "sleep", lambda _s: None)
    return rs


def _remote_meta(rs, mapping):
    return {rel: {"sha": rs.git_blob_sha(data), "size": len(data)}
            for rel, data in mapping.items()}


# ---------------------------------------------------------------- M-02 pull fail-closed
def test_m02_pull_missing_state_fails_closed_and_force_recovers(tmp, monkeypatch, capsys):
    rs = _rs_base(monkeypatch, tmp)
    a = tmp / "a.py"
    a.write_text("local old", encoding="utf-8")
    new_data = b"new remote"
    sha = "e" * 40
    remote = _remote_meta(rs, {"a.py": new_data})
    monkeypatch.setattr(rs, "remote_snapshot", lambda *a, **k: (sha, remote))
    calls: list[str] = []

    def fake_get(url, **_kw):
        calls.append(url)
        return new_data

    monkeypatch.setattr(rs, "_get", fake_get)
    rc = rs.cmd_pull(types.SimpleNamespace(ref="main", force=False))
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert rc != 0, "缺少 .iia_sync.json 不能把既有文件当本地改动后返回 0"
    assert a.read_text(encoding="utf-8") == "local old", "未知基线不得覆盖本地文件"
    assert not calls, "未知基线不应发起覆盖性下载"
    assert not (tmp / ".iia_sync.json").exists()
    assert "基线" in text and "pull --force" in text, text

    # --force 是用户显式覆盖：可恢复，并写入规范的 {path: sha} 状态
    rc2 = rs.cmd_pull(types.SimpleNamespace(ref="main", force=True))
    assert rc2 == 0, capsys.readouterr()
    assert a.read_text(encoding="utf-8") == "new remote"
    state = json.loads((tmp / ".iia_sync.json").read_text(encoding="utf-8"))
    assert state["files"]["a.py"] == remote["a.py"]["sha"]


def test_m02_pull_sha_mismatch_is_failure_not_kept_success(tmp, monkeypatch, capsys):
    rs = _rs_base(monkeypatch, tmp)
    a = tmp / "a.py"
    a.write_text("old", encoding="utf-8")
    state_file = tmp / ".iia_sync.json"
    old_state = {"ref_sha": "old", "files": {"a.py": rs.git_blob_sha(b"old")}}
    state_file.write_text(json.dumps(old_state), encoding="utf-8")
    sha = "f" * 40
    remote = _remote_meta(rs, {"a.py": b"new remote"})
    monkeypatch.setattr(rs, "remote_snapshot", lambda *a, **k: (sha, remote))
    monkeypatch.setattr(rs, "_get", lambda *_a, **_k: b"CORRUPTED")
    rc = rs.cmd_pull(types.SimpleNamespace(ref="main", force=False))
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert rc != 0, "SHA 校验失败不能返回 0"
    assert a.read_text(encoding="utf-8") == "old", "校验失败不得写入损坏内容"
    assert json.loads(state_file.read_text(encoding="utf-8")) == old_state, "失败时不得洗白状态"
    assert "保留" not in text and "本地改动" not in text, text
    assert "校验" in text or "不符" in text, text


def test_m02_pull_mixed_partial_update_and_sha_failure(tmp, monkeypatch, capsys):
    rs = _rs_base(monkeypatch, tmp)
    (tmp / "a.py").write_text("oldA", encoding="utf-8")
    (tmp / "b.py").write_text("oldB", encoding="utf-8")
    state_file = tmp / ".iia_sync.json"
    old_state = {"ref_sha": "old", "files": {
        "a.py": rs.git_blob_sha(b"oldA"), "b.py": rs.git_blob_sha(b"oldB")}}
    state_file.write_text(json.dumps(old_state), encoding="utf-8")
    sha = "a" * 40
    remote = _remote_meta(rs, {"a.py": b"newA", "b.py": b"newB"})
    monkeypatch.setattr(rs, "remote_snapshot", lambda *a, **k: (sha, remote))
    monkeypatch.setattr(rs, "_get", lambda url, **_k: b"newA" if "a.py" in url else b"bad")
    rc = rs.cmd_pull(types.SimpleNamespace(ref="main", force=False))
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert rc != 0
    assert (tmp / "a.py").read_text(encoding="utf-8") == "newA", "可验证文件应已更新"
    assert (tmp / "b.py").read_text(encoding="utf-8") == "oldB", "校验失败文件不得覆盖"
    assert "已更新 1 个文件" in text and "校验/下载失败 1 个" in text, text
    assert "本地改动" not in text
    # 部分失败也保存合并后的基线：成功 a 记远端新 sha，失败 b 保留旧基线
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved["files"]["a.py"] == remote["a.py"]["sha"]
    assert saved["files"]["b.py"] == old_state["files"]["b.py"]


def test_m02_pull_partial_failure_baseline_prevents_next_round_false_kept(
        tmp, monkeypatch, capsys):
    """3 轮回归：部分失败保存合并基线，下一轮上游更新 a 时不得把 a 误判本地改动。"""
    rs = _rs_base(monkeypatch, tmp)
    (tmp / "a.py").write_text("oldA", encoding="utf-8")
    (tmp / "b.py").write_text("oldB", encoding="utf-8")
    state_file = tmp / ".iia_sync.json"
    state_file.write_text(json.dumps({"ref_sha": "old", "files": {
        "a.py": rs.git_blob_sha(b"oldA"), "b.py": rs.git_blob_sha(b"oldB")}}),
        encoding="utf-8")

    # 第 1 轮：a 成功、b 校验失败 → rc 非零，但合并状态应记录 a 的新基线
    remote1 = _remote_meta(rs, {"a.py": b"newA", "b.py": b"newB"})
    monkeypatch.setattr(rs, "remote_snapshot", lambda *a, **k: ("1" * 40, remote1))
    monkeypatch.setattr(rs, "_get",
                        lambda url, **_k: b"newA" if "a.py" in url else b"corrupt")
    rc1 = rs.cmd_pull(types.SimpleNamespace(ref="main", force=False))
    capsys.readouterr()
    assert rc1 != 0
    assert (tmp / "a.py").read_text(encoding="utf-8") == "newA"
    assert (tmp / "b.py").read_text(encoding="utf-8") == "oldB"
    state1 = json.loads(state_file.read_text(encoding="utf-8"))
    assert state1["files"]["a.py"] == remote1["a.py"]["sha"]
    assert state1["files"]["b.py"] == rs.git_blob_sha(b"oldB")

    # 第 2 轮：上游再更新 a（newA2），b 仍是 newB；这次两者都可下载。
    # 旧实现因状态没保存 a 的基线，会把 a=newA 当“本地改动”保留并 rc=0，a 停在旧值。
    remote2 = _remote_meta(rs, {"a.py": b"newA2", "b.py": b"newB"})
    monkeypatch.setattr(rs, "remote_snapshot", lambda *a, **k: ("2" * 40, remote2))
    monkeypatch.setattr(rs, "_get", lambda url, **_k: b"newA2" if "a.py" in url else b"newB")
    rc2 = rs.cmd_pull(types.SimpleNamespace(ref="main", force=False))
    text2 = capsys.readouterr()
    assert rc2 == 0, text2.out + text2.err
    assert (tmp / "a.py").read_text(encoding="utf-8") == "newA2", "a 被误判本地改动而未更新"
    assert (tmp / "b.py").read_text(encoding="utf-8") == "newB"
    state2 = json.loads(state_file.read_text(encoding="utf-8"))
    assert state2["files"]["a.py"] == remote2["a.py"]["sha"]
    assert state2["files"]["b.py"] == remote2["b.py"]["sha"]

    # 第 3 轮：无差异应稳定 rc0
    rc3 = rs.cmd_pull(types.SimpleNamespace(ref="main", force=False))
    capsys.readouterr()
    assert rc3 == 0


def test_m02_pull_real_local_modification_is_distinct_and_preserved(tmp, monkeypatch, capsys):
    rs = _rs_base(monkeypatch, tmp)
    (tmp / "a.py").write_text("oldA", encoding="utf-8")
    (tmp / "b.py").write_text("my local edit", encoding="utf-8")
    state_file = tmp / ".iia_sync.json"
    # 兼容旧版 cmd_pull 写进 files 的 {sha,size} 字典形态
    old_state = {"ref_sha": "old", "files": {
        "a.py": {"sha": rs.git_blob_sha(b"oldA"), "size": 4},
        "b.py": {"sha": rs.git_blob_sha(b"oldB"), "size": 4}}}
    state_file.write_text(json.dumps(old_state), encoding="utf-8")
    sha = "b" * 40
    remote = _remote_meta(rs, {"a.py": b"newA", "b.py": b"newB"})
    monkeypatch.setattr(rs, "remote_snapshot", lambda *a, **k: (sha, remote))
    monkeypatch.setattr(rs, "_get", lambda url, **_k: b"newA" if "a.py" in url else b"newB")
    rc = rs.cmd_pull(types.SimpleNamespace(ref="main", force=False))
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert rc == 0, text
    assert (tmp / "a.py").read_text(encoding="utf-8") == "newA"
    assert (tmp / "b.py").read_text(encoding="utf-8") == "my local edit", "真实本地修改必须保留"
    assert "保留 1 个本地改动" in text, text
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert isinstance(saved["files"]["b.py"], str), "状态必须存 {path: sha} 而非字典"

    # 下一次 pull 仍应识别 b.py 为真实本地改动（不能被字典/字符串错配误判成全部文件）
    rc2 = rs.cmd_pull(types.SimpleNamespace(ref="main", force=False))
    cap2 = capsys.readouterr()
    text2 = cap2.out + cap2.err
    assert rc2 == 0
    assert "保留 1 个本地改动" in text2


# ---------------------------------------------------------------- L-05 traversal / 路径安全
def test_l05_remote_snapshot_rejects_unsafe_fake_tree(tmp, monkeypatch, capsys):
    rs = _rs_base(monkeypatch, tmp)
    good = b"ok"
    bad_paths = [
        "../escaped.txt", "/abs.txt", "C:/drive.txt", "C:\\back\\slash.txt",
        "sub/../../esc.txt", "%2e%2e/enc.txt", "%252e%252e/double.txt",
        "a//b.txt", "./dot.txt", "..\\win.txt", "con.txt", "trailing.",
    ]
    items = [{"type": "blob", "path": "ok.txt", "sha": rs.git_blob_sha(good),
              "size": len(good)}]
    for bad in bad_paths:
        items.append({"type": "blob", "path": bad, "sha": rs.git_blob_sha(b"x"),
                      "size": 1})
    monkeypatch.setattr(rs, "_get", lambda url, *_a, **_k: (
        {"commit": {"sha": "c" * 40}} if "/branches/" in url
        else {"tree": items, "truncated": False}))
    _sha, snapshot = rs.remote_snapshot("main")
    err = capsys.readouterr().err
    assert list(snapshot) == ["ok.txt"]
    assert "非法路径" in err
    assert "../escaped.txt" in err


def test_l05_download_to_and_cmd_pull_never_escape_target(tmp, monkeypatch, capsys):
    rs = _rs_base(monkeypatch, tmp)
    dest = tmp / "dest"
    dest.mkdir()
    good = b"hello"
    evil_name = "escaped_" + uuid.uuid4().hex + ".txt"
    remote = _remote_meta(rs, {
        "ok.txt": good,
        "../" + evil_name: b"evil",
        "C:/drive_escape.txt": b"evil",
        "%2e%2e/enc_escape.txt": b"evil",
    })
    monkeypatch.setattr(rs, "remote_snapshot", lambda *a, **k: ("d" * 40, remote))
    monkeypatch.setattr(rs, "_get", lambda url, **_k: good if "ok.txt" in url else b"evil")
    n, _total, _sha = rs.download_to(dest)
    text = capsys.readouterr()
    assert n == 1
    assert (dest / "ok.txt").read_bytes() == good
    assert not (tmp / evil_name).exists(), "download_to 不能被 ../ 写出目标目录"
    assert not (tmp / "enc_escape.txt").exists()
    assert not pathlib.Path("C:/drive_escape.txt").exists()
    assert "非法路径" in text.err

    # cmd_pull 独立防线：即使 remote_snapshot 被绕过直接返回恶意映射，也不能写出 BASE
    sha = "9" * 40
    remote2 = _remote_meta(rs, {"ok.txt": good, "../" + evil_name: b"evil"})
    monkeypatch.setattr(rs, "remote_snapshot", lambda *a, **k: (sha, remote2))
    rc = rs.cmd_pull(types.SimpleNamespace(ref="main", force=True))
    text2 = capsys.readouterr()
    assert rc != 0, "非法远端路径必须报告并非零"
    assert (tmp / "ok.txt").read_bytes() == good
    assert not (tmp / evil_name).exists()
    assert "非法" in text2.err


def test_l05_malicious_tree_makes_pull_and_download_to_fail_closed(tmp, monkeypatch, capsys):
    """L-05 残余：真实 remote_snapshot 过滤后的非法条目仍要汇总并让 pull/download_to 失败。"""
    rs = _rs_base(monkeypatch, tmp)
    good = b"ok"
    evil = "evil_" + uuid.uuid4().hex + ".txt"
    items = [
        {"type": "blob", "path": "ok.txt", "sha": rs.git_blob_sha(good), "size": len(good)},
        {"type": "blob", "path": "../" + evil, "sha": rs.git_blob_sha(b"x"), "size": 1},
    ]

    def fake_get(url, token=None, raw=False, **_k):
        if "/branches/" in url:
            return {"commit": {"sha": "7" * 40}}
        if "/git/trees/" in url:
            return {"tree": items, "truncated": False}
        return good

    monkeypatch.setattr(rs, "_get", fake_get)
    # 本地 ok.txt 已与远端一致，唯一问题是恶意额外路径：旧实现只告警后 rc=0
    (tmp / "ok.txt").write_bytes(good)
    rc = rs.cmd_pull(types.SimpleNamespace(ref="main", force=False))
    cap = capsys.readouterr()
    text = cap.out + cap.err
    assert rc != 0, "恶意远端 tree 必须让 cmd_pull 非零，不能只告警后成功"
    assert "非法" in text
    assert not (tmp.parent / evil).exists()
    assert not (tmp / ".iia_sync.json").exists(), "遇非法条目不得更新同步状态"

    # download_to 也必须拒绝恶意 tree 且不写目标状态
    dest = tmp / "dest2"
    with pytest.raises(RuntimeError):
        rs.download_to(dest)
    cap2 = capsys.readouterr()
    assert "非法路径" in (cap2.out + cap2.err)
    assert not (dest / "ok.txt").exists()
    assert not (dest / ".iia_sync.json").exists()
    assert not (tmp.parent / evil).exists()


def test_l05_safe_target_rejects_symlink_component_when_supported(tmp):
    import remote_sync as rs

    dest = tmp / "dest"
    outside = tmp / "outside"
    dest.mkdir()
    outside.mkdir()
    (outside / "victim.txt").write_text("victim", encoding="utf-8")
    try:
        (dest / "link").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("当前环境不允许创建符号链接")
    assert rs._safe_target(dest, "link/victim.txt") is None
    assert rs._safe_target(dest, "link/new.txt") is None


# ---------------------------------------------------------------- R-02 凭据上传防护
def test_r02_local_files_excludes_credentials_even_without_gitignore(tmp, monkeypatch):
    rs = _rs_base(monkeypatch, tmp)
    (tmp / "README.md").write_text("normal", encoding="utf-8")
    (tmp / "app.py").write_text("print('ok')\n", encoding="utf-8")
    sensitive = [
        ".env", ".env.local", "_secrets/gitee_credential.txt",
        ".secrets/token.txt", "lixinger_token.txt", "my_token.txt",
        "gitee_credential.txt", "anything.token", "foo_credential.txt",
        "token.txt",
    ]
    for name in sensitive:
        p = tmp / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("placeholder\n", encoding="utf-8")
    files = rs.local_files(tmp)
    assert {"README.md", "app.py"} <= set(files)
    for name in sensitive:
        assert name not in files, f"敏感文件进入上传集合：{name}"


def test_r02_local_files_honors_gitignore_fallback(tmp, monkeypatch):
    rs = _rs_base(monkeypatch, tmp)
    (tmp / ".gitignore").write_text("ignored.txt\nignored_dir/\n*.ignored\n!keep.ignored\n",
                                    encoding="utf-8")
    (tmp / "README.md").write_text("normal", encoding="utf-8")
    (tmp / "ignored.txt").write_text("x", encoding="utf-8")
    (tmp / "ignored_dir").mkdir()
    (tmp / "ignored_dir" / "x.txt").write_text("x", encoding="utf-8")
    (tmp / "a.ignored").write_text("x", encoding="utf-8")
    (tmp / "keep.ignored").write_text("x", encoding="utf-8")
    (tmp / ".env").write_text("placeholder\n", encoding="utf-8")
    files = rs.local_files(tmp)
    assert "README.md" in files
    assert "ignored.txt" not in files
    assert "ignored_dir/x.txt" not in files
    assert "a.ignored" not in files
    assert "keep.ignored" in files
    assert ".env" not in files


def test_r02_local_files_uses_git_ls_files_in_git_repo(tmp, monkeypatch):
    if not shutil.which("git"):
        pytest.skip("git 不可用")
    rs = _rs_base(monkeypatch, tmp)
    init = subprocess.run(["git", "init", "-q"], cwd=str(tmp), capture_output=True)
    if init.returncode != 0:
        pytest.skip("git init 不可用")
    (tmp / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    (tmp / "README.md").write_text("normal", encoding="utf-8")
    (tmp / "ignored.txt").write_text("x", encoding="utf-8")
    (tmp / "gitee_credential.txt").write_text("placeholder\n", encoding="utf-8")
    (tmp / "_secrets").mkdir()
    (tmp / "_secrets" / "gitee_credential.txt").write_text("placeholder\n", encoding="utf-8")
    files = rs.local_files(tmp)
    assert "README.md" in files and ".gitignore" in files
    assert "ignored.txt" not in files, "git 仓库必须遵守 .gitignore"
    assert "gitee_credential.txt" not in files
    assert "_secrets/gitee_credential.txt" not in files


def test_remote_sync_crlf_text_hashes_as_lf_and_preserves_frozen_bytes(tmp, monkeypatch):
    rs = _rs_base(monkeypatch, tmp)
    (tmp / "README.md").write_bytes(b"hello\r\nworld\r\n")
    evidence = tmp / "official_evidence" / "calendar_history" / "raw.html"
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_bytes(b"line1\r\nline2\r\n")
    binary = tmp / "pic.png"
    binary.write_bytes(b"\x89PNG\r\n\x1a\n\x00data")
    files = rs.local_files(tmp)
    assert files["README.md"] == rs.git_blob_sha(b"hello\nworld\n")
    assert files["official_evidence/calendar_history/raw.html"] == rs.git_blob_sha(
        b"line1\r\nline2\r\n")
    assert files["pic.png"] == rs.git_blob_sha(binary.read_bytes())


def test_remote_sync_cmd_push_skips_crlf_only_and_uploads_lf(tmp, monkeypatch):
    rs = _rs_base(monkeypatch, tmp)
    monkeypatch.setattr(rs, "read_token", lambda: "fake-token")
    (tmp / "README.md").write_bytes(b"hello\r\nworld\r\n")
    (tmp / "new.md").write_bytes(b"new\r\nfile\r\n")
    remote = _remote_meta(rs, {"README.md": b"hello\nworld\n"})
    monkeypatch.setattr(rs, "remote_snapshot", lambda *a, **k: ("c" * 40, remote))
    posted: list[tuple[str, dict]] = []

    def fake_post(url, payload=None, token=None):
        posted.append((url, payload))
        return b"{}"

    monkeypatch.setattr(rs, "_post", fake_post)
    monkeypatch.setattr(rs, "_put", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("CRLF-only 文件不得触发 PUT")))
    args = types.SimpleNamespace(ref="main", branch="main", message="m",
                                 forward=False, dry_run=False)
    rc = rs.cmd_push(args)
    assert rc == 0
    assert len(posted) == 1 and posted[0][0].endswith("/contents/new.md")
    assert base64.b64decode(posted[0][1]["content"]) == b"new\nfile\n"


def test_sync_checkpoint_crlf_only_reports_no_change(tmp, monkeypatch):
    import remote_sync as rs
    import sync_checkpoint as sc

    _rs_base(monkeypatch, tmp)
    (tmp / "README.md").write_bytes(b"hello\r\nworld\r\n")
    (tmp / "changed.md").write_bytes(b"new\r\ncontent\r\n")
    remote = _remote_meta(rs, {"README.md": b"hello\nworld\n",
                               "changed.md": b"old\ncontent\n"})
    monkeypatch.setattr(rs, "remote_snapshot", lambda *a, **k: ("c" * 40, remote))
    assert sc._sets() == (["changed.md"], [], [])


def test_r02_cmd_push_aborts_before_upload_on_secret_content(tmp, monkeypatch, capsys):
    rs = _rs_base(monkeypatch, tmp)
    monkeypatch.setattr(rs, "read_token", lambda: "fake-token")
    (tmp / "README.md").write_text("hello", encoding="utf-8")
    key_name = "api" + "_key"
    fake_value = "FAKE" + "_PRIVATE_" + "0123456789"
    (tmp / "leak.py").write_text(f"{key_name} = '{fake_value}'\n", encoding="utf-8")
    monkeypatch.setattr(rs, "remote_snapshot", lambda *a, **k: ("c" * 40, {}))
    posted: list[str] = []

    def fake_post(url, payload=None, token=None):
        posted.append(url)
        return b"{}"

    monkeypatch.setattr(rs, "_post", fake_post)
    monkeypatch.setattr(rs, "_put", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("凭据扫描命中后不得调用 PUT")))
    args = types.SimpleNamespace(ref="main", branch="main", message="m",
                                 forward=False, dry_run=False)
    rc = rs.cmd_push(args)
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert rc == 3, text
    assert not posted, "命中凭据内容必须整次中止，不能上传任何文件"
    assert "凭据扫描" in text and "leak.py" in text, text
    assert fake_value not in text, "日志不得回显命中凭据"


def test_r02_cmd_push_never_uploads_sensitive_placeholder_paths(tmp, monkeypatch):
    rs = _rs_base(monkeypatch, tmp)
    monkeypatch.setattr(rs, "read_token", lambda: "fake-token")
    (tmp / "README.md").write_text("hello", encoding="utf-8")
    for name in (".env", "_secrets/gitee_credential.txt", "my_token.txt",
                 "gitee_credential.txt", "anything.token"):
        p = tmp / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("placeholder\n", encoding="utf-8")
    monkeypatch.setattr(rs, "remote_snapshot", lambda *a, **k: ("c" * 40, {}))
    posted: list[str] = []

    def fake_post(url, payload=None, token=None):
        posted.append(url)
        return b"{}"

    monkeypatch.setattr(rs, "_post", fake_post)
    monkeypatch.setattr(rs, "_put", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("新增文件不应走 PUT")))
    args = types.SimpleNamespace(ref="main", branch="main", message="m",
                                 forward=False, dry_run=False)
    rc = rs.cmd_push(args)
    assert rc == 0, posted
    assert len(posted) == 1 and "README.md" in posted[0], posted
    joined = "\n".join(posted)
    for name in (".env", "_secrets", "gitee_credential", "my_token", "anything.token"):
        assert name not in joined, f"敏感占位文件被上传：{name}"


# ---------------------------------------------------------------- M-03 覆盖校验数据完整性
def _pc(monkeypatch, tmp):
    import config
    import precompute

    monkeypatch.setattr(config, "CACHE_DIR", tmp / "cache")
    # 隔离测试固定 JSON 后端且强制开启镜像：集成机若装了 pyarrow 或全局
    # IIA_CACHE_MIRROR=0，镜像落盘扩展名/是否写入会不同，测试不应依赖环境。
    monkeypatch.setattr(precompute, "_HAS_PARQUET", False)
    monkeypatch.setenv("IIA_CACHE_MIRROR", "1")
    return precompute


def test_m03_normal_save_is_present_and_done(tmp, monkeypatch):
    pc = _pc(monkeypatch, tmp)
    rows = [{"date": "2026-01-01", "cp": 1}, {"date": "2026-01-02", "cp": 2}]
    res = pc.save("cn", "000300", "fundamental", rows)
    assert res.ok and res.rows == 2
    assert pc.is_done("cn", "000300", "fundamental") is True
    cov = pc.verify_coverage([("cn", "000300")], "fundamental")
    assert cov.present == 1 and cov.complete and not cov.invalid, cov


def test_m03_done_only_or_corrupt_or_tampered_is_not_present(tmp, monkeypatch):
    pc = _pc(monkeypatch, tmp)
    # 1) 只有 .done，没有任何数据文件
    pc.mark_done("cn", "000301", "fundamental", 5)
    assert pc.is_done("cn", "000301", "fundamental") is False
    cov = pc.verify_coverage([("cn", "000301")], "fundamental")
    assert cov.present == 0 and not cov.complete
    assert "cn/000301" in cov.invalid

    # 2) 正常落盘后把 JSON 截断
    pc.save("cn", "000302", "fundamental",
            [{"date": "2026-01-01", "cp": 1}, {"date": "2026-01-02", "cp": 2}])
    data_file = pc.partition_dir("cn", "000302") / "fundamental.json"
    data_file.write_text('[{"date": "2026-01', encoding="utf-8")
    assert pc.is_done("cn", "000302", "fundamental") is False
    cov = pc.verify_coverage([("cn", "000302")], "fundamental")
    assert cov.present == 0 and "cn/000302" in cov.invalid

    # 3) sidecar sha256 与文件不一致
    pc.save("cn", "000303", "fundamental",
            [{"date": "2026-01-01", "cp": 1}, {"date": "2026-01-02", "cp": 2}])
    data_file = pc.partition_dir("cn", "000303") / "fundamental.json"
    rows = json.loads(data_file.read_text(encoding="utf-8"))
    rows[0]["cp"] = 999
    data_file.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    assert pc.is_done("cn", "000303", "fundamental") is False
    cov = pc.verify_coverage([("cn", "000303")], "fundamental")
    assert cov.present == 0 and "cn/000303" in cov.invalid
    assert "哈希" in cov.invalid_reasons["cn/000303"] or "sha256" in cov.invalid_reasons["cn/000303"]

    # 4) .done.rows 与实际行数不一致
    pc.save("cn", "000304", "fundamental",
            [{"date": "2026-01-01", "cp": 1}, {"date": "2026-01-02", "cp": 2}])
    done_file = pc.partition_dir("cn", "000304") / "fundamental.done"
    mark = json.loads(done_file.read_text(encoding="utf-8"))
    mark["rows"] = 5
    done_file.write_text(json.dumps(mark, ensure_ascii=False), encoding="utf-8")
    assert pc.is_done("cn", "000304", "fundamental") is False
    cov = pc.verify_coverage([("cn", "000304")], "fundamental")
    assert cov.present == 0 and "cn/000304" in cov.invalid
    assert "不一致" in cov.invalid_reasons["cn/000304"]

    # 5) 缺 .done 仍是 missing
    cov = pc.verify_coverage([("cn", "000399")], "fundamental")
    assert cov.missing == ["cn/000399"] and not cov.complete


def test_m03_warmup_does_not_skip_corrupt_done_partition(tmp, monkeypatch):
    pc = _pc(monkeypatch, tmp)
    pc.save("cn", "000305", "fundamental",
            [{"date": "2026-01-01", "cp": 1}, {"date": "2026-01-02", "cp": 2}])
    data_file = pc.partition_dir("cn", "000305") / "fundamental.json"
    data_file.write_text("corrupted", encoding="utf-8")
    assert pc.is_done("cn", "000305", "fundamental") is False
    calls: list[tuple] = []

    def fetcher(area, code, kind):
        calls.append((area, code, kind))
        return [{"date": "2026-01-03", "cp": 3}]

    rep = pc.warmup_batch([("cn", "000305")], fetcher, kind="fundamental")
    assert calls == [("cn", "000305", "fundamental")], "损坏缓存不能被 warmup 跳过"
    assert rep.newly_ok == 1 and rep.failed == [], rep
    assert pc.is_done("cn", "000305", "fundamental") is True


def test_m03_main_cache_fallback_is_validated_when_mirror_absent(tmp, monkeypatch):
    pc = _pc(monkeypatch, tmp)
    rows = [{"date": "2026-01-01", "cp": 1}, {"date": "2026-01-02", "cp": 2}]
    main = pc.main_cache_path("cn", "000306", "fundamental")
    main.parent.mkdir(parents=True, exist_ok=True)
    main.write_text(json.dumps({"data": rows}, ensure_ascii=False), encoding="utf-8")
    (main.with_name(main.name + ".meta.json")).write_text(
        json.dumps({"rows": 2, "content_sha256": pc.rows_content_hash(rows),
                    "rows_hash": pc._main_rows_hash(rows)}), encoding="utf-8")
    pc.mark_done("cn", "000306", "fundamental", 2)
    assert pc.is_done("cn", "000306", "fundamental") is True
    cov = pc.verify_coverage([("cn", "000306")], "fundamental")
    assert cov.present == 1 and cov.complete, cov
    # 主缓存损坏后不能再报有数据
    main.write_text("{broken", encoding="utf-8")
    assert pc.is_done("cn", "000306", "fundamental") is False
    cov2 = pc.verify_coverage([("cn", "000306")], "fundamental")
    assert cov2.present == 0 and not cov2.complete


@pytest.mark.parametrize("with_git", [False, True])
def test_r01_code_hash_ignores_ignored_local_files_and_detects_changes(
        tmp, monkeypatch, with_git):
    """锁可复现性：holdings/根目录 parquet/测试临时目录不进锁；代码改动仍会失败。"""
    root = _copy_repo(tmp)
    release, _docs_current, vc = _bind_release(root, monkeypatch)
    if with_git:
        if not shutil.which("git"):
            pytest.skip("git 不可用")
        init = subprocess.run(["git", "init", "-q"], cwd=str(root), capture_output=True)
        if init.returncode != 0:
            pytest.skip("git init 不可用")
    (root / "holdings.json").write_text('{"holdings": []}\n', encoding="utf-8")
    (root / "junk.parquet").write_bytes(b"PAR1junk")
    (root / ".test_tmp").mkdir(exist_ok=True)
    (root / ".test_tmp" / "scratch.txt").write_text("local temp", encoding="utf-8")
    # 隔离副本来自并行编辑中的工作树；先把 manifest 文档指纹对齐副本当前 docs。
    release._refresh_manifest_docs_sha()
    vc.write_lock()
    ok, msgs, _info = vc.check()
    assert ok, msgs
    # 删除所有被忽略的本地文件后，锁必须仍然通过（锁不能依赖这些本地文件）
    (root / "holdings.json").unlink()
    (root / "junk.parquet").unlink()
    shutil.rmtree(root / ".test_tmp", ignore_errors=True)
    ok2, msgs2, _info = vc.check()
    assert ok2, f"删除被忽略的本地文件后锁不应失效：{msgs2}"
    # 未忽略文件改动必须使锁失效
    target = root / "release.py"
    target.write_text(target.read_text(encoding="utf-8") + "\n# lock probe\n",
                      encoding="utf-8")
    ok3, msgs3, _info = vc.check()
    assert not ok3, "未忽略的代码改动必须使 version_lock 校验失败"
    assert any("version_lock" in m or "代码" in m for m in msgs3), msgs3


# ---------------------------------------------------------------- R-01 发布锁/事务
_REQUIRED_VERSION_FILES = {
    "VERSION", "manifest.json", "SKILL.md", "指数投资分析Skill方案.md", "论证过程记录.md",
    "CHANGELOG.md", "README.md", "AGENTS.md", "AUTO.md", "WORKBUDDY.md",
    "TOKEN-恢复指引.md", "version_lock.json", "指数投资分析Skill方案.html", "论证过程记录.html",
}


def test_r01_final_lock_matches_final_tree_after_all_writes(tmp, monkeypatch):
    root = _copy_repo(tmp)
    release, _docs_current, vc = _bind_release(root, monkeypatch)
    names = {p.name for p in release._version_files()}
    assert _REQUIRED_VERSION_FILES <= names, _REQUIRED_VERSION_FILES - names
    old = release.read_ver()
    new = old + 1
    release.sync_version(new)
    release.append_record(new, "评审回归记录")
    release.append_changelog(new, "评审回归记录", ["release.py"])
    ok_mid, _msgs, _info = vc.check()
    assert not ok_mid, "前提：收尾前锁应已被 record/CHANGELOG/指纹写脏，必须靠最终重写"
    assert release.record_docs_fingerprint() is True
    ok_after_fp, msgs_after_fp, _info = vc.check()
    assert ok_after_fp, "record_docs_fingerprint 写完指纹后必须已按最终树重写锁：" + str(msgs_after_fp)
    assert release.finalize_version_lock() is True
    ok, msgs, info = vc.check()
    assert ok, msgs
    assert info["lock"]["version"] == new
    assert info["lock"]["code_sha256"] == info["code_sha256"]
    assert info["lock"]["docs_sha256"] == vc.docs_hash()


@pytest.mark.parametrize("which", ["write_lock", "docs_current"])
def test_r01_sync_version_failure_raises_and_rolls_back_everything(tmp, monkeypatch, which):
    root = _copy_repo(tmp)
    release, docs_current, vc = _bind_release(root, monkeypatch)
    before = _snapshot(root, release._version_files())
    old = release.read_ver()
    new = old + 1
    if which == "write_lock":
        def boom():
            raise OSError("disk full while writing lock")

        monkeypatch.setattr(vc, "write_lock", boom)
    else:
        def boom():
            (root / "README.md").write_text("PARTIAL SCRIBBLE", encoding="utf-8")
            raise OSError("docs write failed midway")

        monkeypatch.setattr(docs_current, "write_all", boom)
    with pytest.raises(OSError):
        release.sync_version(new)
    after = _snapshot(root, release._version_files())
    assert after == before, "失败后 SKILL/生成文档/方案/记录/锁等必须逐字节恢复"
    assert release.read_ver() == old
    assert json.loads((root / "manifest.json").read_text(encoding="utf-8"))["version"] == old


def test_r01_sync_version_systemexit_from_write_lock_still_rolls_back(tmp, monkeypatch):
    """write_lock 的载体不一致失败用 SystemExit；也必须先回滚再抛出。"""
    root = _copy_repo(tmp)
    release, _docs_current, vc = _bind_release(root, monkeypatch)
    before = _snapshot(root, release._version_files())
    old = release.read_ver()

    def boom():
        raise SystemExit("版本载体不一致，拒绝写锁")

    monkeypatch.setattr(vc, "write_lock", boom)
    with pytest.raises(SystemExit):
        release.sync_version(old + 1)
    assert _snapshot(root, release._version_files()) == before
    assert release.read_ver() == old


def test_r01_main_register_failure_rolls_back_everything(tmp, monkeypatch):
    root = _copy_repo(tmp)
    release, _docs_current, _vc = _bind_release(root, monkeypatch)
    import install

    before = _snapshot(root, release._version_files())
    old = release.read_ver()
    monkeypatch.setattr(release, "changed_files", lambda: ["release.py"])
    monkeypatch.setattr(release, "gate_selfcheck", lambda *, allow_version_drift=False: True)
    monkeypatch.setattr(release, "gate_docs", lambda **kw: True)
    monkeypatch.setattr(release, "stale_tickets", lambda: [])

    def bad_register(_root):
        raise RuntimeError("register denied")

    monkeypatch.setattr(install, "step_register", bad_register)
    monkeypatch.setattr(sys, "argv", ["release.py", "登记失败回归",
                                      "--ver", str(old + 1), "--no-push"])
    assert release.main() != 0
    assert _snapshot(root, release._version_files()) == before
    assert release.read_ver() == old


def test_r01_main_post_sync_selfcheck_failure_rolls_back_everything(tmp, monkeypatch):
    root = _copy_repo(tmp)
    release, _docs_current, _vc = _bind_release(root, monkeypatch)
    import install

    before = _snapshot(root, release._version_files())
    old = release.read_ver()
    monkeypatch.setattr(release, "changed_files", lambda: ["release.py"])
    monkeypatch.setattr(release, "gate_docs", lambda **kw: True)
    monkeypatch.setattr(release, "stale_tickets", lambda: [])
    monkeypatch.setattr(install, "step_register", lambda _root: None)
    monkeypatch.setattr(release, "gate_selfcheck",
                        lambda *, allow_version_drift=False: bool(allow_version_drift))
    monkeypatch.setattr(sys, "argv", ["release.py", "自检失败回归",
                                      "--ver", str(old + 1), "--no-push"])
    assert release.main() != 0
    assert _snapshot(root, release._version_files()) == before
    assert release.read_ver() == old


def test_r01_main_final_lock_failure_rolls_back_html_and_changelog(tmp, monkeypatch):
    root = _copy_repo(tmp)
    release, _docs_current, vc = _bind_release(root, monkeypatch)
    import install

    plan_html = root / "指数投资分析Skill方案.html"
    record_html = root / "论证过程记录.html"
    plan_html.write_text("<html>old plan</html>", encoding="utf-8")
    record_html.write_text("<html>old record</html>", encoding="utf-8")
    old = release.read_ver()
    before = _snapshot(root, release._version_files())
    target = install.SKILLS_HOME / install.SKILL_ID
    target.mkdir(parents=True, exist_ok=True)
    old_skill = ("---\nname: index-investment-analysis\nversion: " + str(old)
                 + "\n---\nold registration\n").encode("utf-8")
    (target / "SKILL.md").write_bytes(old_skill)
    (target / ".points_to").write_bytes(b"old-points-to\n")
    reg_before = {p.name: p.read_bytes() for p in target.rglob("*") if p.is_file()}
    monkeypatch.setattr(release, "changed_files", lambda: ["release.py", "README.md"])
    monkeypatch.setattr(release, "gate_selfcheck", lambda *, allow_version_drift=False: True)
    monkeypatch.setattr(release, "stale_tickets", lambda: [])

    def fake_gate_docs(publish=False, dry_run=False, already_uploaded=False):
        if not dry_run:
            plan_html.write_text("<html>NEW plan built by gate</html>", encoding="utf-8")
            record_html.write_text("<html>NEW record built by gate</html>", encoding="utf-8")
        return True

    monkeypatch.setattr(release, "gate_docs", fake_gate_docs)
    real_write = vc.write_lock
    calls: list[int] = []

    def flaky_write():
        calls.append(1)
        # 第 1 次 sync_version、第 2 次 record_docs_fingerprint 均成功；
        # 第 3 次是收尾最终写锁，注入失败。
        if len(calls) >= 3:
            raise OSError("disk full on final lock")
        return real_write()

    monkeypatch.setattr(vc, "write_lock", flaky_write)
    monkeypatch.setattr(sys, "argv", ["release.py", "最终写锁失败回归",
                                      "--ver", str(old + 1), "--no-push"])
    rc = release.main()
    assert rc != 0
    assert len(calls) >= 3, "必须走到收尾重写锁这一步"
    assert _snapshot(root, release._version_files()) == before, (
        "最终写锁失败必须回滚 VERSION/SKILL/生成文档/CHANGELOG/指纹/HTML/锁")
    assert release.read_ver() == old
    assert plan_html.read_text(encoding="utf-8") == "<html>old plan</html>"
    assert record_html.read_text(encoding="utf-8") == "<html>old record</html>"
    reg_after = {p.name: p.read_bytes() for p in target.rglob("*") if p.is_file()}
    assert reg_after == reg_before, "最终写锁失败也必须回滚外部注册副本"


def test_r01_stale_ticket_rolls_back_repo_and_external_registration(tmp, monkeypatch):
    """R-01 新回归：stale_tickets rc=3 时仓库与外部注册副本必须一起回滚。"""
    root = _copy_repo(tmp)
    release, _docs_current, _vc = _bind_release(root, monkeypatch)
    import install

    old = release.read_ver()
    before = _snapshot(root, release._version_files())
    target = install.SKILLS_HOME / install.SKILL_ID
    target.mkdir(parents=True, exist_ok=True)
    old_skill = ("---\nname: index-investment-analysis\nversion: " + str(old)
                 + "\n---\nold registration\n").encode("utf-8")
    (target / "SKILL.md").write_bytes(old_skill)
    (target / ".points_to").write_bytes(b"old-points-to\n")
    (target / "extra_old.txt").write_bytes(b"old extra\n")
    reg_before = {p.name: p.read_bytes() for p in target.rglob("*") if p.is_file()}
    monkeypatch.setattr(release, "changed_files", lambda: ["release.py"])
    monkeypatch.setattr(release, "gate_selfcheck", lambda *, allow_version_drift=False: True)
    monkeypatch.setattr(release, "gate_docs", lambda **kw: True)
    monkeypatch.setattr(release, "stale_tickets", lambda: ["指数投资分析Skill方案.md（模拟票据过期）"])
    monkeypatch.setattr(sys, "argv", ["release.py", "票券失败回滚回归",
                                      "--ver", str(old + 1), "--no-push"])
    rc = release.main()
    assert rc == 3
    assert _snapshot(root, release._version_files()) == before, "仓库版本载体必须回滚"
    assert release.read_ver() == old
    reg_after = {p.name: p.read_bytes() for p in target.rglob("*") if p.is_file()}
    assert reg_after == reg_before, "外部注册副本必须随仓库一起回滚（不能停在新版）"
    assert b"version: " + str(old).encode("utf-8") in (target / "SKILL.md").read_bytes()


def test_r01_stale_ticket_removes_newly_created_registration(tmp, monkeypatch):
    """注册目录原先不存在时，回滚后不应留下新写入的 SKILL.md/.points_to。"""
    root = _copy_repo(tmp)
    release, _docs_current, _vc = _bind_release(root, monkeypatch)
    import install

    old = release.read_ver()
    before = _snapshot(root, release._version_files())
    target = install.SKILLS_HOME / install.SKILL_ID
    assert not target.exists()
    monkeypatch.setattr(release, "changed_files", lambda: ["release.py"])
    monkeypatch.setattr(release, "gate_selfcheck", lambda *, allow_version_drift=False: True)
    monkeypatch.setattr(release, "gate_docs", lambda **kw: True)
    monkeypatch.setattr(release, "stale_tickets", lambda: ["模拟票据过期"])
    monkeypatch.setattr(sys, "argv", ["release.py", "新注册目录回滚回归",
                                      "--ver", str(old + 1), "--no-push"])
    assert release.main() == 3
    assert _snapshot(root, release._version_files()) == before
    assert not target.exists(), "原先不存在的注册目录不应残留新版文件"


def test_r01_record_fingerprint_exceptions_restore_manifest_and_lock(tmp, monkeypatch):
    """manifest 写异常 / lock_before 之外异常必须返回 False 且不留下半状态。"""
    root = _copy_repo(tmp)
    release, _docs_current, vc = _bind_release(root, monkeypatch)
    plan = root / "指数投资分析Skill方案.md"
    plan.write_text(plan.read_text(encoding="utf-8") + "\n<!-- fingerprint change -->\n",
                    encoding="utf-8")
    man_before = (root / "manifest.json").read_bytes()
    lock_before = (root / "version_lock.json").read_bytes()

    real_write = pathlib.Path.write_text

    def fail_manifest_write(self, data, *a, **kw):
        if self.resolve() == (root / "manifest.json").resolve():
            raise OSError("disk full writing manifest")
        return real_write(self, data, *a, **kw)

    monkeypatch.setattr(pathlib.Path, "write_text", fail_manifest_write)
    assert release.record_docs_fingerprint() is False
    assert (root / "manifest.json").read_bytes() == man_before
    assert (root / "version_lock.json").read_bytes() == lock_before
    monkeypatch.setattr(pathlib.Path, "write_text", real_write)

    def fail_lock():
        raise OSError("disk full writing lock")

    monkeypatch.setattr(vc, "write_lock", fail_lock)
    assert release.record_docs_fingerprint() is False
    assert (root / "manifest.json").read_bytes() == man_before
    assert (root / "version_lock.json").read_bytes() == lock_before


def test_r01_main_record_fingerprint_manifest_write_error_rolls_back_all(
        tmp, monkeypatch):
    """R-01 残余：注入 manifest write OSError 后 main 必须回滚全部 12+ 版本文件。"""
    root = _copy_repo(tmp)
    release, _docs_current, _vc = _bind_release(root, monkeypatch)
    import install

    before = _snapshot(root, release._version_files())
    old = release.read_ver()
    monkeypatch.setattr(release, "changed_files", lambda: ["release.py"])
    monkeypatch.setattr(release, "gate_selfcheck", lambda *, allow_version_drift=False: True)
    monkeypatch.setattr(release, "gate_docs", lambda **kw: True)
    monkeypatch.setattr(release, "stale_tickets", lambda: [])
    monkeypatch.setattr(install, "step_register", lambda _root: None)
    real_write = pathlib.Path.write_text
    manifest = (root / "manifest.json").resolve()
    manifest_writes: list[int] = []

    def flaky_write(self, data, *a, **kw):
        try:
            same = self.resolve() == manifest
        except OSError:
            same = False
        if same:
            manifest_writes.append(1)
            # 第 1 次是 sync_version 写 manifest；第 2 次是 record_docs_fingerprint
            if len(manifest_writes) >= 2:
                raise OSError("disk full writing manifest in fingerprint")
        return real_write(self, data, *a, **kw)

    monkeypatch.setattr(pathlib.Path, "write_text", flaky_write)
    monkeypatch.setattr(sys, "argv", ["release.py", "指纹写入异常回归",
                                      "--ver", str(old + 1), "--no-push"])
    rc = release.main()
    assert rc != 0, "manifest 写失败不能让 main 异常逃出或返回成功"
    assert len(manifest_writes) >= 2
    assert _snapshot(root, release._version_files()) == before
    assert release.read_ver() == old


def test_r01_main_no_publish_finalizes_consistent_lock_and_returns_zero(tmp, monkeypatch):
    root = _copy_repo(tmp)
    release, _docs_current, vc = _bind_release(root, monkeypatch)
    import install

    old = release.read_ver()
    new = old + 1
    monkeypatch.setattr(release, "changed_files", lambda: ["release.py"])
    monkeypatch.setattr(release, "gate_selfcheck", lambda *, allow_version_drift=False: True)
    monkeypatch.setattr(release, "gate_docs", lambda **kw: True)
    monkeypatch.setattr(release, "stale_tickets", lambda: [])
    monkeypatch.setattr(install, "step_register", lambda _root: None)
    monkeypatch.setattr(sys, "argv", ["release.py", "no-publish 收尾回归",
                                      "--ver", str(new), "--no-publish"])
    assert release.main() == 0
    ok, msgs, info = vc.check()
    assert ok, msgs
    assert info["lock"]["version"] == new
    assert release.read_ver() == new


# ---------------------------------------------------------------- L-03 跨日幂等/升版日期
def test_l03_same_version_cross_day_idempotent_and_upgrade_refreshes_dates(tmp, monkeypatch):
    root = _copy_repo(tmp)
    release, docs_current, vc = _bind_release(root, monkeypatch)
    old = release.read_ver()
    manifest0 = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    old_date = manifest0["date"]
    tracked = [root / n for n in (
        "VERSION", "manifest.json", "SKILL.md", "指数投资分析Skill方案.md", "论证过程记录.md",
        "README.md", "AGENTS.md", "AUTO.md", "WORKBUDDY.md", "TOKEN-恢复指引.md",
        "version_lock.json")]

    _freeze_release_date(monkeypatch, 2026, 12, 30)
    release.sync_version(old)
    assert json.loads((root / "manifest.json").read_text(encoding="utf-8"))["date"] == old_date
    assert docs_current.critical_doc_errors() == []
    snap = _snapshot(root, tracked)

    _freeze_release_date(monkeypatch, 2027, 1, 2)
    release.sync_version(old)
    assert _snapshot(root, tracked) == snap, "同版本跨日重复同步必须逐字节幂等"
    assert json.loads((root / "manifest.json").read_text(encoding="utf-8"))["date"] == old_date
    assert docs_current.critical_doc_errors() == []

    _freeze_release_date(monkeypatch, 2027, 1, 5)
    release.sync_version(old + 1)
    assert json.loads((root / "manifest.json").read_text(encoding="utf-8"))["date"] == "2027-01-05"
    plan = (root / "指数投资分析Skill方案.md").read_text(encoding="utf-8")
    record = (root / "论证过程记录.md").read_text(encoding="utf-8")
    assert f"**版本 {old + 1}**（2027-01-05）" in plan
    assert f"*版本 **{old + 1}**（2027-01-05）。" in plan
    assert f"> **版本 {old + 1}**（2027-01-05）" in record
    assert docs_current.critical_doc_errors() == []
    assert vc.carriers() and all(v == old + 1 for v in vc.carriers().values())


# ---------------------------------------------------------------- L-08 CHANGELOG 首条位置
def test_l08_append_changelog_new_file_keeps_title_first(tmp, monkeypatch):
    import release

    changelog = tmp / "CHANGELOG.md"
    monkeypatch.setattr(release, "CHANGELOG", changelog)
    assert not changelog.exists()
    release.append_changelog(1, "初始版本", ["a.py"])
    text = changelog.read_text(encoding="utf-8")
    assert text.startswith("# 变更日志\n\n## v1 · "), text[:80]
    assert text.index("# 变更日志") < text.index("## v1 · ")
    assert "初始版本" in text and "`a.py`" in text
    assert text.count("# 变更日志") == 1


@pytest.mark.parametrize("original", ["# 变更日志\n\n", "# 变更日志\n", "# 变更日志\n\n\n"])
def test_l08_append_changelog_title_only_inserts_after_title(tmp, monkeypatch, original):
    import release

    changelog = tmp / "CHANGELOG.md"
    monkeypatch.setattr(release, "CHANGELOG", changelog)
    changelog.write_text(original, encoding="utf-8")
    release.append_changelog(2, "第二条", ["b.py"])
    text = changelog.read_text(encoding="utf-8")
    assert text.startswith(original), "原有前导标题/空行顺序必须保留"
    assert text.index("# 变更日志") < text.index("## v2 · ")
    assert text.index("## v2 · ") > 0
    assert "第二条" in text and "`b.py`" in text


# ---------------------------------------------------------------- PR1 复审：M-11 token MAIN
def test_m11_token_pool_main_multiline_comments_rotate_and_probe(tmp, monkeypatch):
    import config
    import token_pool
    import token_probe

    first = "7" * 36
    second = "8" * 36
    main = tmp / ".lixinger_token"
    main.write_text("# comment line\n\n" + first + "\n" + second + "\n", encoding="utf-8")
    monkeypatch.delenv("LIXINGER_TOKEN", raising=False)
    monkeypatch.setattr(token_pool, "MAIN", main)
    monkeypatch.setattr(token_pool, "POOL", tmp / "missing_pool")
    monkeypatch.setattr(token_pool, "SECRETS", tmp / "missing_secrets")
    monkeypatch.setattr(token_pool, "DEAD", tmp / "missing_dead")
    monkeypatch.setattr(token_pool, "HIST", tmp / "missing_hist")
    monkeypatch.setattr(config, "TOKEN_FILE_CANDIDATES", (main,))
    monkeypatch.setattr(config, "TOKEN_JSON_CANDIDATES", ())

    cands = token_pool.candidates()
    assert cands[:2] == [first, second], cands
    assert all("\n" not in t and "\r" not in t and "#" not in t for t in cands)
    assert config.read_token() == cands[0] == first
    assert token_pool.rotate(first) == second

    # 带 BOM 的 MAIN 也不得把 BOM 带进 token
    bom_main = tmp / ".lixinger_token_bom"
    bom_main.write_bytes(b"\xef\xbb\xbf" + ("# c\n" + first + "\n").encode("utf-8"))
    monkeypatch.setattr(token_pool, "MAIN", bom_main)
    cands_bom = token_pool.candidates()
    assert cands_bom[0] == first and "\ufeff" not in cands_bom[0]

    # 探活（scan）拿到的候选不得含换行/注释
    monkeypatch.setattr(token_pool, "MAIN", main)
    probed: list[str] = []

    def fake_probe(tok, code="000300", area="cn"):
        probed.append(tok)
        return False, "skip"

    monkeypatch.setattr(token_probe, "probe_one", fake_probe)
    token_probe.scan()
    assert probed == [first, second], probed
    assert all("\n" not in t and "#" not in t for t in probed)


# ---------------------------------------------------------------- PR1 复审：M-13 内容哈希
def test_m13_sidecar_missing_and_fs_main_fallback_content_hash(tmp, monkeypatch):
    import data_source
    import precompute as pc

    pc = _pc(monkeypatch, tmp)
    rows = [{"reportDate": "2025-01-01", "q": 10},
            {"reportDate": "2025-02-01", "q": 20}]

    # 1) 正常 save fs：done 绑定 content_sha256，sidecar 带 content_sha256
    res = pc.save("cn", "000320", "fs", rows)
    assert res.ok
    d = pc.partition_dir("cn", "000320")
    mirror = d / "fs.json"
    sidecar = mirror.with_name(mirror.name + ".meta.json")
    done = json.loads((d / "fs.done").read_text(encoding="utf-8"))
    assert done["content_sha256"] == pc.rows_content_hash(rows)
    assert json.loads(sidecar.read_text(encoding="utf-8"))["content_sha256"] == done["content_sha256"]
    assert pc.is_done("cn", "000320", "fs") is True
    assert pc.load("cn", "000320", "fs") == rows
    cov = pc.verify_coverage([("cn", "000320")], "fs")
    assert cov.present == 1 and cov.complete, cov

    # 同长度篡改镜像：即使 sidecar 仍在（sha/content 均不符）也必须 invalid + load 拒绝
    tampered = '[{"reportDate": "2025-01-01", "q": 99}, {"reportDate": "2025-02-01", "q": 88}]'
    assert len(tampered.encode("utf-8")) == len(mirror.read_bytes())
    mirror.write_text(tampered, encoding="utf-8")
    assert pc.is_done("cn", "000320", "fs") is False
    assert pc.verify_coverage([("cn", "000320")], "fs").present == 0
    with pytest.raises(RuntimeError):
        pc.load("cn", "000320", "fs")

    # 删除镜像 sidecar（数据可能未改）也不得算完成
    pc.save("cn", "000320", "fs", rows)
    sidecar.unlink()
    assert pc.verify_cache("cn", "000320", "fs")[0] is False
    assert pc.is_done("cn", "000320", "fs") is False
    cov_missing = pc.verify_coverage([("cn", "000320")], "fs")
    assert cov_missing.present == 0 and not cov_missing.complete
    assert "cn/000320" in cov_missing.invalid
    with pytest.raises(RuntimeError):
        pc.load("cn", "000320", "fs")
    # warmup 不得跳过，必须重抓并恢复有效缓存
    calls: list[tuple] = []

    def fetcher(area, code, kind):
        calls.append((area, code, kind))
        return rows

    rep = pc.warmup_batch([("cn", "000320")], fetcher, kind="fs")
    assert calls == [("cn", "000320", "fs")]
    assert rep.newly_ok == 1 and rep.failed == [], rep
    assert pc.is_done("cn", "000320", "fs") is True


def test_m13_fs_main_cache_fallback_requires_meta_and_content_hash(tmp, monkeypatch):
    import data_source
    import precompute as pc

    pc = _pc(monkeypatch, tmp)
    rows = [{"reportDate": "2025-01-01", "q": 10},
            {"reportDate": "2025-02-01", "q": 20}]
    # 数据层真实链路：主缓存 + fs sidecar（content_sha256）+ 镜像
    data_source._write_cache("fs", "cn", "000321", {"saved": "now", "data": rows})
    main = pc.main_cache_path("cn", "000321", "fs")
    meta = json.loads(main.with_name(main.name + ".meta.json").read_text(encoding="utf-8"))
    assert meta["rows"] == 2
    assert meta["content_sha256"] == pc.rows_content_hash(rows)
    # 标记完成（mark_done 自动从现有缓存绑定内容哈希）
    pc.mark_done("cn", "000321", "fs", len(rows))
    assert pc.is_done("cn", "000321", "fs") is True

    # 模拟 cache_gc 回收镜像与镜像 sidecar，只留主缓存/meta/.done
    d = pc.partition_dir("cn", "000321")
    (d / "fs.json").unlink()
    (d / "fs.json.meta.json").unlink()
    assert pc.is_done("cn", "000321", "fs") is True
    assert pc.load("cn", "000321", "fs") == rows
    cov = pc.verify_coverage([("cn", "000321")], "fs")
    assert cov.present == 1 and cov.complete, cov
    # verify_cache 针对镜像不存在时返回 None（走主缓存 status），但回退校验必须通过
    # 同长度篡改主缓存内容：即使 rows 数不变也必须 invalid + load 拒绝
    tampered = [{"reportDate": "2025-01-01", "q": 99},
                {"reportDate": "2025-02-01", "q": 88}]
    main.write_text(json.dumps({"saved": "now", "data": tampered},
                               ensure_ascii=False), encoding="utf-8")
    assert pc.is_done("cn", "000321", "fs") is False
    cov_bad = pc.verify_coverage([("cn", "000321")], "fs")
    assert cov_bad.present == 0 and not cov_bad.complete
    with pytest.raises(RuntimeError):
        pc.load("cn", "000321", "fs")
    # 删除主缓存 sidecar 也不得通过
    data_source._write_cache("fs", "cn", "000322", {"saved": "now", "data": rows})
    pc.mark_done("cn", "000322", "fs", len(rows))
    d2 = pc.partition_dir("cn", "000322")
    (d2 / "fs.json").unlink()
    (d2 / "fs.json.meta.json").unlink()
    main2 = pc.main_cache_path("cn", "000322", "fs")
    main2.with_name(main2.name + ".meta.json").unlink()
    assert pc.is_done("cn", "000322", "fs") is False


# ---------------------------------------------------------------- PR1 复审：M-16 版本载体 fail-closed
@pytest.mark.parametrize("mutation", [
    "missing_version_file", "manifest_version", "skill_version",
    "plan_version", "record_version", "manifest_docs_sha", "manifest_docs_sha_mismatch",
])
def test_m16_missing_carrier_or_docs_sha_fails_write_and_check(tmp, monkeypatch, mutation):
    import re as _re

    root = _copy_repo(tmp)
    release, _docs_current, vc = _bind_release(root, monkeypatch)
    release._refresh_manifest_docs_sha()
    vc.write_lock()
    ok, msgs, _info = vc.check()
    assert ok, msgs

    if mutation == "missing_version_file":
        (root / "VERSION").unlink()
    elif mutation == "manifest_version":
        m = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        m.pop("version", None)
        (root / "manifest.json").write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n",
                                            encoding="utf-8")
    elif mutation == "skill_version":
        p = root / "SKILL.md"
        p.write_text(_re.sub(r"(?m)^version:\s*\d+\s*$\n?", "", p.read_text(encoding="utf-8"),
                             count=1), encoding="utf-8")
    elif mutation == "plan_version":
        p = root / "指数投资分析Skill方案.md"
        p.write_text(_re.sub(r"\*\*版本\s*\d+\*\*", "**版本**",
                             p.read_text(encoding="utf-8")), encoding="utf-8")
    elif mutation == "record_version":
        p = root / "论证过程记录.md"
        p.write_text(_re.sub(r"\*\*版本\s*\d+\*\*", "**版本**",
                             p.read_text(encoding="utf-8")), encoding="utf-8")
    elif mutation == "manifest_docs_sha":
        m = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        m.pop("docs_sha256", None)
        (root / "manifest.json").write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n",
                                            encoding="utf-8")
    else:
        m = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        m["docs_sha256"] = "0" * 64
        (root / "manifest.json").write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n",
                                            encoding="utf-8")

    with pytest.raises(SystemExit):
        vc.write_lock()
    ok2, msgs2, _info2 = vc.check()
    assert not ok2, msgs2
    if mutation in ("manifest_docs_sha", "manifest_docs_sha_mismatch"):
        assert any("docs_sha" in m or "文档指纹" in m for m in msgs2), msgs2
    else:
        assert any("缺失" in m or "不一致" in m for m in msgs2), msgs2


def test_m16_live_docs_hash_missing_fails_check_and_write(tmp, monkeypatch):
    root = _copy_repo(tmp)
    release, _docs_current, vc = _bind_release(root, monkeypatch)
    release._refresh_manifest_docs_sha()
    vc.write_lock()
    monkeypatch.setattr(vc, "docs_hash", lambda: None)
    ok, msgs, _info = vc.check()
    assert not ok and any("文档指纹" in m for m in msgs), msgs
    with pytest.raises(SystemExit):
        vc.write_lock()


# ---------------------------------------------------------------- PR1 复审：H-05 路径/暂存/提交校验
def test_h05_whitespace_path_committed_and_clean_clone_lock_passes(tmp, monkeypatch):
    root = _copy_repo(tmp)
    release, _docs_current, _vc = _bind_release(root, monkeypatch)
    base_head = _init_git_repo(root)
    old = release.read_ver()
    note = root / "notes" / "release note.md"
    note.parent.mkdir()
    note.write_text("content with spaces\n", encoding="utf-8")
    _stub_release_gates(monkeypatch, release)
    monkeypatch.setattr(sys, "argv", ["release.py", "空格路径回归", "--no-push"])
    rc = release.main()
    assert rc == 0, "含空格文件名必须能正常发布提交"
    assert release.read_ver() == old + 1
    assert _git(root, "rev-parse", "HEAD").stdout.strip() != base_head
    show = _git(root, "show", "HEAD:notes/release note.md")
    assert show.returncode == 0 and "content with spaces" in show.stdout
    assert _git(root, "show", "HEAD:VERSION").stdout.strip() == str(old + 1)
    assert _git(root, "status", "--porcelain").stdout.strip() == "", "提交后不应残留未提交改动"
    assert _git(root, "diff", "--cached", "--name-only").stdout.strip() == ""

    assert shutil.which("git")
    clone = tmp / "clean clone"
    clone.mkdir()
    # 用 checkout-index 导出 HEAD 的干净检出（等价干净 clone 文件树；沙箱里
    # git clone 本地路径会额外起 sh 服务进程，受 Win32 沙箱限制）。
    r = subprocess.run(["git", "-C", str(root), "checkout-index", "-a", "-f",
                        f"--prefix={str(clone)}/"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    assert r.returncode == 0, r.stderr
    assert (clone / "notes" / "release note.md").is_file()
    assert (clone / "version_lock.json").is_file()
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    chk = subprocess.run([sys.executable, "-B", str(clone / "version_consistency.py"), "--check"],
                         cwd=str(clone), env=env, capture_output=True, text=True,
                         encoding="utf-8", errors="replace")
    assert chk.returncode == 0, (chk.stdout + chk.stderr)


def test_h05_git_add_failure_rolls_back_index_and_reports_nonzero(tmp, monkeypatch):
    root = _copy_repo(tmp)
    release, _docs_current, _vc = _bind_release(root, monkeypatch)
    base_head = _init_git_repo(root)
    old = release.read_ver()
    note = root / "notes" / "release note.md"
    note.parent.mkdir()
    note.write_text("will not be committed\n", encoding="utf-8")
    before = _snapshot(root, release._version_files())
    before_lock = (root / "version_lock.json").read_bytes()
    _stub_release_gates(monkeypatch, release)
    real_git = release.git
    target = "notes/release note.md"

    def fake_git(*a, **kw):
        if a and a[0] == "add" and any(str(x) == target for x in a):
            return subprocess.CompletedProcess(args=["git", *a], returncode=1,
                                               stdout="", stderr="simulated add failure")
        return real_git(*a, **kw)

    monkeypatch.setattr(release, "git", fake_git)
    monkeypatch.setattr(sys, "argv", ["release.py", "add 失败注入",
                                      "--ver", str(old + 1), "--no-push"])
    rc = release.main()
    assert rc != 0, "git add 失败必须使发布失败，不能继续提交并返回 0"
    assert _git(root, "rev-parse", "HEAD").stdout.strip() == base_head, "不得产生新 commit"
    assert _git(root, "diff", "--cached", "--name-only").stdout.strip() == "", (
        "add 失败后必须恢复索引/暂存状态，不能留下半暂存")
    status = _git(root, "status", "--porcelain").stdout
    assert "version_lock.json" not in status and "VERSION" not in status
    assert _snapshot(root, release._version_files()) == before
    assert (root / "version_lock.json").read_bytes() == before_lock
    assert release.read_ver() == old


# ---------------------------------------------------------------- PR1 复审：H-06 提交失败事务/幂等
@pytest.mark.parametrize("retry_with_ver", [True, False])
def test_h06_commit_failure_rolls_back_then_retry_no_duplicate_or_skip(
        tmp, monkeypatch, retry_with_ver):
    root = _copy_repo(tmp)
    release, _docs_current, _vc = _bind_release(root, monkeypatch)
    base_head = _init_git_repo(root)
    import install

    old = release.read_ver()
    before = _snapshot(root, release._version_files())
    target = install.SKILLS_HOME / install.SKILL_ID
    target.mkdir(parents=True, exist_ok=True)
    old_skill = ("---\nname: index-investment-analysis\nversion: " + str(old)
                 + "\n---\nold registration\n").encode("utf-8")
    (target / "SKILL.md").write_bytes(old_skill)
    (target / ".points_to").write_bytes(b"old-points\n")
    reg_before = {p.name: p.read_bytes() for p in target.rglob("*") if p.is_file()}
    (root / "probe_commit_fail.txt").write_text("new change\n", encoding="utf-8")
    _stub_release_gates(monkeypatch, release)
    real_git = release.git
    state = {"fail": True}

    def flaky_git(*a, **kw):
        if state["fail"] and a and a[0] == "commit":
            return subprocess.CompletedProcess(args=["git", *a], returncode=1,
                                               stdout="", stderr="fatal: simulated pre-commit rejection")
        return real_git(*a, **kw)

    monkeypatch.setattr(release, "git", flaky_git)
    monkeypatch.setattr(sys, "argv", ["release.py", "提交失败回滚回归", "--no-push"])
    rc = release.main()
    assert rc == 4
    assert release.read_ver() == old, "commit 失败后 VERSION 必须回滚"
    assert _snapshot(root, release._version_files()) == before, "版本载体/CHANGELOG/锁必须完整回滚"
    reg_after = {p.name: p.read_bytes() for p in target.rglob("*") if p.is_file()}
    assert reg_after == reg_before, "外部注册副本必须随 commit 失败回滚"
    assert _git(root, "rev-parse", "HEAD").stdout.strip() == base_head, "HEAD 不得前进"
    assert _git(root, "diff", "--cached", "--name-only").stdout.strip() == "", "不得留下半提交暂存"
    status = _git(root, "status", "--porcelain").stdout
    assert "VERSION" not in status and "version_lock.json" not in status
    assert "probe_commit_fail.txt" in status
    assert ("## v" + str(old + 1)) not in (root / "CHANGELOG.md").read_text(encoding="utf-8")

    # 修复失败原因后重跑：--ver N / 不带 --ver 都不得重复 CHANGELOG 或跳号
    state["fail"] = False
    argv = ["release.py", "提交失败重跑回归"]
    if retry_with_ver:
        argv += ["--ver", str(old + 1)]
    argv += ["--no-push"]
    monkeypatch.setattr(sys, "argv", argv)
    rc2 = release.main()
    assert rc2 == 0
    new = old + 1
    assert release.read_ver() == new, "不带 --ver 重跑不得从已回滚的旧版跳号"
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert changelog.count(f"## v{new} ·") == 1, "重跑不得出现重复的 vN CHANGELOG 条目"
    assert changelog.count(f"## v{new + 1} ·") == 0
    head_changelog = _git(root, "show", "HEAD:CHANGELOG.md").stdout
    assert head_changelog.count(f"## v{new} ·") == 1
    assert _git(root, "show", "HEAD:VERSION").stdout.strip() == str(new)
    assert _git(root, "status", "--porcelain").stdout.strip() == ""


def test_l08_append_changelog_idempotent_same_version(tmp, monkeypatch):
    import release

    changelog = tmp / "CHANGELOG.md"
    monkeypatch.setattr(release, "CHANGELOG", changelog)
    release.append_changelog(5, "首次写入", ["a.py"])
    first = changelog.read_text(encoding="utf-8")
    assert first.count("## v5 ·") == 1
    release.append_changelog(5, "重复写入应跳过", ["b.py"])
    assert changelog.read_text(encoding="utf-8") == first


def test_h06_real_git_identity_failure_rolls_back_without_staging(tmp, monkeypatch):
    """真实 git commit 因身份缺失失败（非 mock returncode）也必须回滚干净。"""
    root = _copy_repo(tmp)
    release, _docs_current, _vc = _bind_release(root, monkeypatch)
    base_head = _init_git_repo(root)
    old = release.read_ver()
    before = _snapshot(root, release._version_files())
    (root / "probe_identity_fail.txt").write_text("new change\n", encoding="utf-8")
    _git(root, "config", "--unset", "user.name")
    _git(root, "config", "--unset", "user.email")
    # Git 在 macOS 等平台可能从系统用户名/主机名自动推导身份；useConfigOnly
    # 关闭自动推导，确保“缺身份”测试在 Linux/macOS/Windows 一致地提交失败。
    _git(root, "config", "user.useConfigOnly", "true")
    empty_cfg = tmp / "empty_gitconfig"
    empty_cfg.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty_cfg))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
              "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(k, raising=False)
    _stub_release_gates(monkeypatch, release)
    monkeypatch.setattr(sys, "argv", ["release.py", "身份失败回滚回归",
                                      "--ver", str(old + 1), "--no-push"])
    rc = release.main()
    assert rc == 4
    assert release.read_ver() == old
    assert _snapshot(root, release._version_files()) == before
    assert _git(root, "rev-parse", "HEAD").stdout.strip() == base_head
    assert _git(root, "diff", "--cached", "--name-only").stdout.strip() == ""
    status = _git(root, "status", "--porcelain").stdout
    assert "VERSION" not in status and "probe_identity_fail.txt" in status


# ---------------------------------------------------------------- PR1 复审：M-10 push 凭据不落 argv
def test_m10_push_token_not_in_argv_or_output_and_timeout_redacted(monkeypatch):
    import base64 as _b64
    import release

    fake = "FAKE" + "_REVIEW_" + "TOKEN_DO_NOT_USE"
    monkeypatch.setenv("GITEE_TOKEN", fake)
    monkeypatch.setattr(release, "_git_out",
                        lambda *a: "https://gitee.com/example-owner/example-repo.git")
    assert release.push_url() == "https://gitee.com/example-owner/example-repo.git"
    assert fake not in (release.push_url() or "")
    calls: list[tuple] = []

    def fake_run(argv, **kw):
        calls.append((list(argv), dict(kw.get("env") or {})))
        return subprocess.CompletedProcess(argv, 0, stdout=f"ok {fake}\n",
                                           stderr=f"fatal: {fake} rejected\n")

    monkeypatch.setattr(release.subprocess, "run", fake_run)
    ok, detail = release.push_to_origin()
    assert ok is True
    assert fake not in detail, "stdout/stderr 必须对 token 脱敏"
    assert len(calls) == 1
    argv, env = calls[0]
    assert argv[:3] == ["git", "push", "https://gitee.com/example-owner/example-repo.git"]
    assert fake not in " ".join(argv), "token 不得进入 git argv"
    assert "@" not in argv[2] and "origin" not in argv
    values = [v for k, v in env.items() if k.startswith("GIT_CONFIG_VALUE_")]
    assert values and all(v.startswith("Authorization: Basic ") for v in values)
    assert any(_b64.b64decode(v.split(" ", 2)[2]).decode("utf-8").endswith(":" + fake)
               for v in values)
    assert fake not in {v for k, v in env.items()}  # 原始 token 不进 env（只放 base64 头）
    assert not any(k.startswith("GIT_CONFIG_VALUE_") or k == "GIT_CONFIG_COUNT"
                   for k in os.environ), "不得污染父进程环境"
    assert all(fake not in str(v) for v in env.values()), "子进程 env 不得再传原始 token"

    def timeout_run(argv, **kw):
        raise subprocess.TimeoutExpired(cmd=argv, timeout=1,
                                        output=f"leak {fake}".encode("utf-8"))

    monkeypatch.setattr(release.subprocess, "run", timeout_run)
    ok2, detail2 = release.push_to_origin()
    assert ok2 is False and fake not in detail2, "超时异常也必须脱敏"


# ---------------------------------------------------------------- PR1 复审：precompute CLI 校验全量池
def test_precompute_cli_rejects_incomplete_universe(tmp, monkeypatch, capsys):
    import config
    import index_universe as iu
    import precompute as pc

    monkeypatch.setattr(config, "CACHE_DIR", tmp / "cache")
    bad_uni = types.SimpleNamespace(
        source="fallback",
        items=[types.SimpleNamespace(area="cn", code="000300", fs_table_type=None)],
        area_status={}, area_errors={})
    monkeypatch.setattr(iu, "get_universe", lambda *a, **k: bad_uni)
    rc = pc.main(["coverage", "--kind", "fs"])
    cap = capsys.readouterr()
    text = cap.out + cap.err
    assert rc != 0, text
    assert ("不完整" in text or "全市场" in text or "fallback" in text or "兜底" in text)
    assert "complete=True" not in text
    rc2 = pc.main(["warmup", "--kind", "fs"])
    cap2 = capsys.readouterr()
    text2 = cap2.out + cap2.err
    assert rc2 != 0, text2
    assert ("不完整" in text2 or "未开始" in text2 or "全市场" in text2)
    assert "✓ 批量完成" not in cap2.out

    # 完整池路径仍可用（mock validate 通过）
    valid_uni = types.SimpleNamespace(
        source="live",
        items=[types.SimpleNamespace(area="cn", code="000300", fs_table_type=None)],
        area_status={}, area_errors={})
    monkeypatch.setattr(iu, "get_universe", lambda *a, **k: valid_uni)
    monkeypatch.setattr(iu, "validate_full_universe", lambda u: [])
    assert pc._cli_expected(1) == [("cn", "000300")]
    monkeypatch.setattr(iu, "validate_full_universe", lambda u: ["模拟不完整"])
    with pytest.raises(RuntimeError):
        pc._cli_expected()


# ---------------------------------------------------------------- probe F: gate_selfcheck 崩溃不放行
def test_gate_selfcheck_version_drift_nonzero_without_x_line_fails(monkeypatch, capsys):
    import release

    def killed_run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, -9, stdout="",
                                           stderr="fatal: selfcheck killed before summary\n")

    monkeypatch.setattr(release.subprocess, "run", killed_run)
    assert release.gate_selfcheck(allow_version_drift=True) is False
    out = capsys.readouterr().out
    assert ("非零" in out or "失败" in out) and "fatal: selfcheck killed" in out

    # 非零且带非版本 ✗ 行也失败
    def fail_run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, stdout="✗ 架构完整性失败\n", stderr="")

    monkeypatch.setattr(release.subprocess, "run", fail_run)
    assert release.gate_selfcheck(allow_version_drift=True) is False

    # 仅版本类 ✗ 行且 rc=0 仍按预检模式放行
    def drift_run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 0, stdout="✗ 版本三方不一致\n通过 1 / 失败 1\n",
                                           stderr="")

    monkeypatch.setattr(release.subprocess, "run", drift_run)
    assert release.gate_selfcheck(allow_version_drift=True) is True

    # 超时/异常不得抛穿或误放行
    def timeout_run(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 600)

    monkeypatch.setattr(release.subprocess, "run", timeout_run)
    assert release.gate_selfcheck(allow_version_drift=True) is False

    def boom_run(cmd, **kw):
        raise OSError("cannot exec selfcheck")

    monkeypatch.setattr(release.subprocess, "run", boom_run)
    assert release.gate_selfcheck(allow_version_drift=True) is False


# ---------------------------------------------------------------- PR1 终验 R-1：版本漂移预检放行
def test_gate_selfcheck_rc1_only_version_drift_allows(monkeypatch, capsys):
    import release

    def run_with(out: str):
        def fake(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 1, stdout=out, stderr="")
        monkeypatch.setattr(release.subprocess, "run", fake)

    run_with(
        "  ✗ 版本三方不一致：VERSION=396 / manifest=395 / 方案正文=395（跑 release.py 自动同步）\n"
        "  ✗ 论证过程记录版本 v395 ≠ VERSION 396\n\n"
        "自检未通过：2 项错误\n"
    )
    assert release.gate_selfcheck(allow_version_drift=True) is True
    out = capsys.readouterr().out
    assert "仅发现版本类失败" in out

    # 典型 bump_version 后：仓库四载体已到新版，注册副本仍是旧版
    run_with(
        "  ✓ 版本三方一致 v396（VERSION / manifest / 方案 / 记录），2 份文档，30 条不变量\n"
        "  ✗ 注册副本 version=395，而仓库是 v396——路标说错了版本，跑一次 python3 install.py 即可同步\n\n"
        "自检未通过：1 项错误\n"
    )
    assert release.gate_selfcheck(allow_version_drift=True) is True
    # 严格模式（同步后自检）绝不允许版本漂移
    assert release.gate_selfcheck(allow_version_drift=False) is False


def test_r1_bump_version_then_release_preflight_syncs_registration(tmp, monkeypatch):
    root = _copy_repo(tmp)
    release, _docs_current, _vc = _bind_release(root, monkeypatch)
    import install

    old = release.read_ver()
    new = old + 1
    target = install.SKILLS_HOME / install.SKILL_ID
    target.mkdir(parents=True, exist_ok=True)
    (target / "SKILL.md").write_text(
        "---\nname: index-investment-analysis\nversion: " + str(old)
        + "\n---\nold registration\n", encoding="utf-8")
    (target / ".points_to").write_text(str(root) + "\n", encoding="utf-8")
    # bump_version 路径：仓库四载体同步到新版，注册副本仍旧版
    release.sync_version(new)
    selfcheck_out = (
        f"  ✓ 版本三方一致 v{new}（VERSION / manifest / 方案 / 记录），2 份文档，30 条不变量\n"
        f"  ✗ 注册副本 version={old}，而仓库是 v{new}——路标说错了版本，跑一次 python3 install.py 即可同步\n\n"
        "自检未通过：1 项错误\n"
    )
    monkeypatch.setattr(release.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(
                            cmd, 1, stdout=selfcheck_out, stderr=""))
    assert release.gate_selfcheck(allow_version_drift=True) is True
    # release ④b 同步注册副本后，注册副本与仓库一致
    install.step_register(root)
    assert f"version: {new}" in (target / "SKILL.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("rc,out", [
    (1, ""),
    (1, "Traceback (most recent call last):\n  File x.py, line 1\nRuntimeError: boom\n"),
    (1, "✗ 自检异常终止：RuntimeError: 版本读取失败\nTraceback (most recent call last):\n"
        "RuntimeError: 版本读取失败\n自检未通过：1 项错误\n"),
    (1, "  ✗ 版本三方不一致：VERSION=396 / manifest=395 / 方案正文=395\n"
        "  ✗ 架构完整性失败\n\n自检未通过：2 项错误\n"),
    (1, "  ✗ 版本三方不一致：VERSION=396 / manifest=395 / 方案正文=395\n\n"
        "自检未通过：2 项错误\n"),
    (1, "  ✗ 版本三方不一致：VERSION=396 / manifest=395 / 方案正文=395\n"),
    (-9, "  ✗ 版本三方不一致：VERSION=396 / manifest=395 / 方案正文=395\n\n"
         "自检未通过：1 项错误\n"),
    (2, "  ✗ 版本三方不一致：VERSION=396 / manifest=395 / 方案正文=395\n\n"
        "自检未通过：1 项错误\n"),
])
def test_gate_selfcheck_nonversion_or_crash_or_malformed_fails(monkeypatch, rc, out):
    import release

    monkeypatch.setattr(release.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(
                            cmd, rc, stdout=out, stderr=""))
    assert release.gate_selfcheck(allow_version_drift=True) is False


# ---------------------------------------------------------------- PR1 终验 R-2：CRLF-only 已跟踪文件
def test_r2_crlf_only_tracked_file_does_not_undo_successful_release(tmp, monkeypatch):
    root = _copy_repo(tmp)
    release, _docs_current, vc = _bind_release(root, monkeypatch)
    base_head = _init_git_repo(root)
    old = release.read_ver()
    tracked = root / "release_verify.py"
    lf = tracked.read_bytes().replace(b"\r\n", b"\n")
    tracked.write_bytes(lf.replace(b"\n", b"\r\n"))
    (root / "real_change.txt").write_text("real content\n", encoding="utf-8")
    assert "release_verify.py" in _git(root, "status", "--porcelain").stdout
    assert _git(root, "diff", "--name-only").stdout.strip() == ""
    _stub_release_gates(monkeypatch, release)
    monkeypatch.setattr(sys, "argv", ["release.py", "CRLF-only 回归", "--no-push"])
    rc = release.main()
    assert rc == 0, "仅 CRLF 变化的已跟踪文件不得让成功提交被撤销"
    assert release.read_ver() == old + 1
    assert _git(root, "rev-parse", "HEAD").stdout.strip() != base_head
    assert _git(root, "show", "HEAD:real_change.txt").stdout == "real content\n"
    assert _git(root, "status", "--porcelain").stdout.strip() == "", (
        "提交后工作区应干净（EOL-only 路径已刷新索引）")
    assert _git(root, "diff", "--cached", "--name-only").stdout.strip() == ""
    ok, msgs, _info = vc.check()
    assert ok, msgs


def test_r2_verify_committed_ignores_crlf_only_but_rejects_real_uncommitted(tmp, monkeypatch):
    root = _copy_repo(tmp)
    release, _docs_current, _vc = _bind_release(root, monkeypatch)
    base_head = _init_git_repo(root)
    (root / "real_committed.txt").write_text("good\n", encoding="utf-8")
    _git(root, "add", "--", "real_committed.txt", check=True)
    _git(root, "commit", "-qm", "add real", check=True)
    tracked = root / "release_verify.py"
    lf = tracked.read_bytes().replace(b"\r\n", b"\n")
    tracked.write_bytes(lf.replace(b"\n", b"\r\n"))
    ok, problems = release._verify_committed({"real_committed.txt"}, base_head)
    assert ok, problems

    # 真正未提交的内容改动必须被拦截
    (root / "real_committed.txt").write_text("changed but uncommitted\n", encoding="utf-8")
    ok2, problems2 = release._verify_committed({"real_committed.txt"}, base_head)
    assert not ok2 and any("真实内容" in p or "未提交" in p for p in problems2), problems2

    # 暂存但未提交的改动同样拦截
    (root / "real_committed.txt").write_text("staged content\n", encoding="utf-8")
    _git(root, "add", "--", "real_committed.txt", check=True)
    ok3, problems3 = release._verify_committed({"real_committed.txt"}, base_head)
    assert not ok3 and any("暂存" in p for p in problems3), problems3


# ---------------------------------------------------------------- v395 复审 M-06：正常镜像刷新协议
def test_m06_normal_mirror_refresh_updates_done_and_tamper_still_fails(tmp, monkeypatch):
    import data_source
    import precompute as pc

    pc = _pc(monkeypatch, tmp)
    rows1 = [{"date": "2026-01-01", "cp": 2}, {"date": "2026-01-02", "cp": 3}]
    rows2 = [{"date": "2026-01-01", "cp": 9}, {"date": "2026-01-02", "cp": 8}]
    assert pc.save("cn", "000330", "fundamental", rows1).ok
    assert pc.load("cn", "000330", "fundamental") == rows1

    # 同长度/同值域合法刷新：write_rows_for 同步更新 .done，load/离线读通过
    assert pc.write_rows_for("cn", "000330", "fundamental", rows2) == 2
    assert pc.is_done("cn", "000330", "fundamental") is True
    assert pc.load("cn", "000330", "fundamental") == rows2
    assert pc.verify_coverage([("cn", "000330")], "fundamental").complete

    # 行数变化合法刷新
    rows3 = rows2 + [{"date": "2026-01-03", "cp": 7}]
    assert pc.write_rows_for("cn", "000330", "fundamental", rows3) == 3
    assert pc.load("cn", "000330", "fundamental") == rows3
    assert pc.is_done("cn", "000330", "fundamental") is True

    # 未授权直接改镜像文件（同长度）：仍必须 fail-closed，不得当正常刷新
    mirror = pc._paths("cn", "000330", "fundamental")[0]
    tampered = rows3[:]
    tampered[0] = {"date": "2026-01-01", "cp": 1}
    mirror.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    assert pc.is_done("cn", "000330", "fundamental") is False
    assert not pc.verify_coverage([("cn", "000330")], "fundamental").complete
    with pytest.raises(RuntimeError):
        pc.load("cn", "000330", "fundamental")

    # fs：data_source._write_cache 正常刷新（走 write_rows_for）后 load 通过
    fs_rows1 = [{"reportDate": "2025-01-01", "q": 11},
                {"reportDate": "2025-02-01", "q": 22}]
    fs_rows2 = [{"reportDate": "2025-01-01", "q": 99},
                {"reportDate": "2025-02-01", "q": 88}]
    assert pc.save("cn", "000331", "fs", fs_rows1).ok
    assert pc.load("cn", "000331", "fs") == fs_rows1
    data_source._write_cache("fs", "cn", "000331", {"saved": "now", "data": fs_rows2})
    assert pc.is_done("cn", "000331", "fs") is True
    assert pc.load("cn", "000331", "fs") == fs_rows2
    assert pc.verify_coverage([("cn", "000331")], "fs").complete

    # 镜像开关关闭但旧镜像/旧 .done 已存在：刷新主缓存也不能让旧镜像遮蔽
    assert pc.save("cn", "000334", "fs", fs_rows1).ok
    monkeypatch.setenv("IIA_CACHE_MIRROR", "0")
    data_source._write_cache("fs", "cn", "000334", {"saved": "now", "data": fs_rows2})
    assert pc.load("cn", "000334", "fs") == fs_rows2
    assert pc.is_done("cn", "000334", "fs") is True
    monkeypatch.setenv("IIA_CACHE_MIRROR", "1")

    # fundamental 主缓存（gzip）重新联网写入 + 镜像回退仍校验内容哈希
    main_rows = [{"date": "2025-03-01", "cp": 10}, {"date": "2025-03-02", "cp": 20}]
    data_source._write_cache("fundamental", "cn", "000332",
                             {"saved": "now", "data": main_rows})
    # fresh 局部主缓存写入没有 .done（必须由 warmup 建立完成标记）
    assert pc.is_done("cn", "000332", "fundamental") is False
    d = pc.partition_dir("cn", "000332")
    (d / "fundamental.json").unlink()
    (d / "fundamental.json.meta.json").unlink()
    assert pc.load("cn", "000332", "fundamental") == main_rows
    assert pc.is_done("cn", "000332", "fundamental") is False
    main = pc.main_cache_path("cn", "000332", "fundamental")
    bad_main = [{"date": "2025-03-01", "cp": 99}, {"date": "2025-03-02", "cp": 88}]
    main.write_text(json.dumps({"saved": "now", "data": bad_main},
                               ensure_ascii=False), encoding="utf-8")
    assert pc.is_done("cn", "000332", "fundamental") is False
    with pytest.raises(RuntimeError):
        pc.load("cn", "000332", "fundamental")

    # 旧 v394 .done 无 content_sha256：sidecar 校验完整时可迁移 --offline 读，
    # 但 is_done 仍为 False（触发 warmup 重写新格式标记），不是放宽篡改检测。
    legacy_rows = [{"date": "2025-04-01", "cp": 5}]
    assert pc.save("cn", "000333", "fundamental", legacy_rows).ok
    done_path = pc._paths("cn", "000333", "fundamental")[1]
    obj = json.loads(done_path.read_text(encoding="utf-8"))
    obj.pop("content_sha256", None)
    done_path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    assert pc.is_done("cn", "000333", "fundamental") is False
    assert pc.load("cn", "000333", "fundamental") == legacy_rows
    assert not pc.verify_coverage([("cn", "000333")], "fundamental").complete
    legacy_mirror = pc._paths("cn", "000333", "fundamental")[0]
    legacy_mirror.write_text(json.dumps([{"date": "2025-04-01", "cp": 9}],
                                        ensure_ascii=False), encoding="utf-8")
    with pytest.raises(RuntimeError):
        pc.load("cn", "000333", "fundamental")


# ---------------------------------------------------------------- v395 复审 低09/低10/低12/低13
def test_low09_gate_selfcheck_noemoji_real_subprocess_and_parser(tmp, monkeypatch, capsys):
    import release

    # 1) 父环境 IIA_NO_EMOJI=1：内部 selfcheck 子进程 env 被固定清空；解析也兼容 [X]
    monkeypatch.setenv("IIA_NO_EMOJI", "1")
    seen: dict = {}

    def fake_noemoji(cmd, **kw):
        seen.update(kw)
        return subprocess.CompletedProcess(
            cmd, 1,
            stdout="  [X] 注册副本 version=395，而仓库是 v396——路标说错了版本\n\n"
                   "自检未通过：1 项错误\n",
            stderr="")

    monkeypatch.setattr(release.subprocess, "run", fake_noemoji)
    assert release.gate_selfcheck(allow_version_drift=True) is True
    assert (seen.get("env") or {}).get("IIA_NO_EMOJI") == ""
    assert os.environ.get("IIA_NO_EMOJI") == "1"
    monkeypatch.setattr(
        release.subprocess, "run",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 1, stdout="  [X] 架构完整性失败\n\n自检未通过：1 项错误\n", stderr=""))
    assert release.gate_selfcheck(allow_version_drift=True) is False
    capsys.readouterr()
    # 还原真实的 subprocess.run，下面用真实子进程；IIA_NO_EMOJI 父环境保持为 1
    monkeypatch.setattr(release.subprocess, "run", release._ORIGINAL_SUBPROCESS_RUN)

    # 2) 真实子进程：fake selfcheck 按 config 语义在 IIA_NO_EMOJI=1 时输出 [X]；
    #    gate 传入清空后的 env，所以输出 ✗；非版本失败仍必须 False。
    fake_base = tmp / "fake_selfcheck"
    fake_base.mkdir()
    script = fake_base / "selfcheck.py"
    script.write_text(
        "import os, pathlib, sys\n"
        "here = pathlib.Path(__file__).resolve().parent\n"
        "(here / 'seen_env.txt').write_text(repr(os.environ.get('IIA_NO_EMOJI', '')), encoding='utf-8')\n"
        "noemoji = os.environ.get('IIA_NO_EMOJI', '').strip().lower() in ('1', 'true', 'yes', 'on')\n"
        "mark = '[X]' if noemoji else '✗'\n"
        "mode = (here / 'mode.txt').read_text(encoding='utf-8').strip()\n"
        "if mode == 'nonversion':\n"
        "    print('  ' + mark + ' 架构完整性失败')\n"
        "else:\n"
        "    print('  ' + mark + ' 注册副本 version=395，而仓库是 v396——路标说错了版本')\n"
        "print()\n"
        "print('自检未通过：1 项错误')\n"
        "sys.exit(1)\n",
        encoding="utf-8")
    monkeypatch.setattr(release, "BASE", fake_base)
    (fake_base / "mode.txt").write_text("version", encoding="utf-8")
    assert release.gate_selfcheck(allow_version_drift=True) is True
    assert (fake_base / "seen_env.txt").read_text(encoding="utf-8") == "''"
    (fake_base / "mode.txt").write_text("nonversion", encoding="utf-8")
    assert release.gate_selfcheck(allow_version_drift=True) is False


def test_low10_version_lock_includes_tracked_dotfiles(tmp, monkeypatch):
    root = _copy_repo(tmp)
    release, _docs_current, vc = _bind_release(root, monkeypatch)
    assert vc._excluded_name(".pre-commit-config.yaml") is False
    assert vc._excluded_name(".tdrive.json") is False
    assert vc._excluded_name(".gitignore") is False
    assert vc._excluded_name(".gitee_credential") is True
    assert vc._excluded_name(".env") is True
    assert vc._excluded_dir(".git") is True
    assert vc._excluded_dir("cache") is True

    release._refresh_manifest_docs_sha()
    vc.write_lock()
    ok, msgs, _info = vc.check()
    assert ok, msgs

    pre = root / ".pre-commit-config.yaml"
    td = root / ".tdrive.json"
    pre_orig = pre.read_bytes()
    td_orig = td.read_bytes()
    pre.write_bytes(pre_orig + b"\n# lock must include tracked dotfiles\n")
    ok, msgs, _info = vc.check()
    assert not ok and any("code" in m or "代码" in m or "锁" in m for m in msgs), msgs
    pre.write_bytes(pre_orig)
    assert vc.check()[0] is True

    td.write_bytes(td_orig + b"\n")
    ok2, msgs2, _info = vc.check()
    assert not ok2 and any("代码" in m or "锁" in m for m in msgs2), msgs2
    td.write_bytes(td_orig)
    assert vc.check()[0] is True


def test_low12_token_pool_mirror_lines_match_config(tmp, monkeypatch):
    import config
    import token_pool

    a, b, c = "a" * 36, "b" * 36, "c" * 36
    monkeypatch.delenv("LIXINGER_TOKEN", raising=False)
    monkeypatch.delenv("GITEE_TOKEN", raising=False)
    main = tmp / ".lixinger_token"
    pool = tmp / ".lixinger_tokens"
    monkeypatch.setattr(token_pool, "MAIN", main)
    monkeypatch.setattr(token_pool, "POOL", pool)
    monkeypatch.setattr(token_pool, "SECRETS", tmp / "missing_secrets")
    monkeypatch.setattr(token_pool, "DEAD", tmp / "missing_dead")
    monkeypatch.setattr(token_pool, "HIST", tmp / "missing_hist")
    monkeypatch.setattr(config, "TOKEN_FILE_CANDIDATES", (main, pool))
    monkeypatch.setattr(config, "TOKEN_JSON_CANDIDATES", ())

    main.write_text(f"# mirror\nlixinger_saved_at=2026-01-01\nlixinger_tokens={a},{b}\n",
                    encoding="utf-8")
    pool.write_bytes(b"\xef\xbb\xbf" + f"# pool mirror\nlixinger_tokens = {c},{a}\n".encode())
    cands = token_pool.candidates()
    assert cands[:3] == [a, b, c], cands
    assert all("=" not in t and not t.startswith("lixinger_") for t in cands)
    assert config.read_token() == cands[0] == a
    assert token_pool.rotate(a) == b

    # MAIN 裸 token + POOL 镜像行：rotate(A) 必须得到镜像中的下一颗 B，不是整行畸形串
    main.write_text(a + "\n", encoding="utf-8")
    pool.write_text(f"lixinger_tokens={b},{c}\n", encoding="utf-8")
    assert config.read_token() == a
    cands2 = token_pool.candidates()
    assert cands2[:3] == [a, b, c], cands2
    assert token_pool.rotate(a) == b
    assert all("=" not in t and not t.startswith("lixinger_") for t in cands2)


def test_low13_push_tree_timeout_hard_bound_with_grandchild(tmp, monkeypatch):
    import time
    import release

    monkeypatch.delenv("GITEE_TOKEN", raising=False)
    script = tmp / "hang_git.py"
    script.write_text(
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)'])\n"
        "print('spawned', flush=True)\n"
        "time.sleep(8)\n",
        encoding="utf-8")
    started = time.monotonic()
    rc, out, timed_out = release._run_git_push_tree(
        [sys.executable, str(script)], dict(os.environ), 0.6)
    elapsed = time.monotonic() - started
    assert timed_out and rc is None
    assert elapsed < 5.0, f"超时被孙进程继承句柄拖长：{elapsed:.2f}s"
    assert "spawned" in out

    # push_to_origin(短超时) 传短 timeout 且仍对输出脱敏
    fake = "secret" + "-" + "push-" + "token"
    monkeypatch.setenv("GITEE_TOKEN", fake)
    monkeypatch.setattr(release, "push_url", lambda: "https://gitee.com/o/r.git")
    seen_timeout: dict = {}

    def fake_tree(argv, env, timeout):
        seen_timeout["v"] = timeout
        seen_timeout["env"] = dict(env)
        return None, "leak " + fake + "\n", True

    monkeypatch.setattr(release, "_run_git_push_tree", fake_tree)
    ok, detail = release.push_to_origin(timeout=0.5)
    assert ok is False and seen_timeout["v"] == 0.5
    assert "超时" in detail and fake not in detail and "***" in detail
    assert "GITEE_TOKEN" not in seen_timeout["env"]


# ---------------------------------------------------------------- v395 复审 M-15：push 认证/URL 边界
def test_m15_push_url_protocol_port_and_credential_availability(monkeypatch):
    import release

    fake = "fake" + "-" + "gitee-" + "token"
    monkeypatch.setenv("GITEE_TOKEN", fake)
    monkeypatch.setattr(release, "_gitee_credentials",
                        lambda: ("rising-of-the-dragon", fake))
    cases = [
        ("https://gitee.com:443/example-owner/example-repo.git",
         "https://gitee.com/example-owner/example-repo.git"),
        ("https://gitee.com/example-owner/example-repo",
         "https://gitee.com/example-owner/example-repo.git"),
        ("https://gitee.com:8443/example-owner/example-repo.git",
         "https://gitee.com:8443/example-owner/example-repo.git"),
        ("ssh://git@gitee.com:22/example-owner/example-repo.git", None),
        ("git@gitee.com:example-owner/example-repo.git", None),
        ("https://gitlab.com/example-owner/example-repo.git", None),
    ]
    for origin, expected in cases:
        monkeypatch.setattr(release, "_git_out", lambda *a, _o=origin: _o)
        assert release.push_url() == expected, (origin, release.push_url())

    # 无任何 env/file token：Gitee HTTPS 也不重写，回落 origin 自身认证
    monkeypatch.delenv("GITEE_TOKEN", raising=False)
    monkeypatch.setattr(release, "_gitee_credentials", lambda: None)
    for origin in ("https://gitee.com/example-owner/example-repo.git",
                   "https://user:embedded@example.com/example-owner/example-repo.git",
                   "ssh://git@gitee.com:22/example-owner/example-repo.git"):
        monkeypatch.setattr(release, "_git_out", lambda *a, _o=origin: _o)
        assert release.push_url() is None, origin


def test_m15_push_to_origin_auth_env_fallback_and_file_token(tmp, monkeypatch):
    import base64
    import release

    fake = "fake" + "-" + "push-" + "token"
    calls: list[tuple[list[str], dict]] = []
    orig_creds = release._gitee_credentials

    def fake_run(cmd, **kw):
        calls.append((list(cmd), dict(kw.get("env") or {})))
        return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")

    monkeypatch.setattr(release.subprocess, "run", fake_run)
    monkeypatch.setenv("GITEE_TOKEN", fake)
    monkeypatch.setattr(release, "_gitee_credentials",
                        lambda: ("alice", fake))
    monkeypatch.setattr(release, "_git_out",
                        lambda *a: "https://gitee.com:443/example-owner/example-repo.git")
    ok, detail = release.push_to_origin()
    assert ok, detail
    cmd, env = calls[-1]
    assert cmd == ["git", "push", "https://gitee.com/example-owner/example-repo.git", "HEAD"]
    assert fake not in " ".join(cmd)
    assert "GITEE_TOKEN" not in env
    assert all(fake not in str(v) for v in env.values())
    hdr = env["GIT_CONFIG_VALUE_0"]
    assert hdr.startswith("Authorization: Basic ")
    assert base64.b64decode(hdr.split(" ", 2)[2]).decode() == "alice:" + fake
    # 父进程 env 不被注入 GIT_CONFIG，GITEE_TOKEN 保留
    assert os.environ.get("GITEE_TOKEN") == fake
    assert "GIT_CONFIG_VALUE_0" not in os.environ

    # 无 token + URL 内嵌凭据：回落 origin，保留 URL 内嵌认证，不注入 Basic 头
    calls.clear()
    monkeypatch.delenv("GITEE_TOKEN", raising=False)
    monkeypatch.setattr(release, "_gitee_credentials", lambda: None)
    embedded = "https://alice:embedded-pass@gitee.com/example-owner/example-repo.git"
    monkeypatch.setattr(release, "_git_out", lambda *a: embedded)
    assert release.push_url() is None
    assert release.push_to_origin()[0] is True
    cmd, env = calls[-1]
    assert cmd == ["git", "push", "origin", "HEAD"]
    assert "GIT_CONFIG_VALUE_0" not in env and "GITEE_TOKEN" not in env

    # 有 token 但 origin 是 SSH / scp 式 / 非 Gitee：全部回落 origin 且 child 无 token
    monkeypatch.setenv("GITEE_TOKEN", fake)
    monkeypatch.setattr(release, "_gitee_credentials", lambda: ("alice", fake))
    for origin in ("ssh://git@gitee.com:22/example-owner/example-repo.git",
                   "git@gitee.com:example-owner/example-repo.git",
                   "https://gitlab.com/example-owner/example-repo.git"):
        calls.clear()
        monkeypatch.setattr(release, "_git_out", lambda *a, _o=origin: _o)
        assert release.push_url() is None, origin
        assert release.push_to_origin()[0] is True
        cmd, env = calls[-1]
        assert cmd == ["git", "push", "origin", "HEAD"], (origin, cmd)
        assert "GITEE_TOKEN" not in env, origin
        assert "GIT_CONFIG_VALUE_0" not in env, origin
        assert os.environ.get("GITEE_TOKEN") == fake

    # 带非默认端口的 Gitee HTTPS：保留端口、owner 不误成端口，仍 env 认证
    calls.clear()
    origin = "https://gitee.com:8443/example-owner/example-repo.git"
    monkeypatch.setattr(release, "_git_out", lambda *a: origin)
    assert release.push_url() == origin
    assert release.push_to_origin()[0] is True
    cmd, env = calls[-1]
    assert cmd == ["git", "push", origin, "HEAD"]
    assert "GIT_CONFIG_VALUE_0" in env

    # 文件凭据 ~/.gitee_credential（无 env token）
    calls.clear()
    monkeypatch.setattr(release, "_gitee_credentials", orig_creds)
    monkeypatch.delenv("GITEE_TOKEN", raising=False)
    home = tmp / "fake_home"
    home.mkdir()
    file_tok = "file" + "-" + "gitee-" + "token"
    (home / ".gitee_credential").write_text(
        "https://fileuser:" + file_tok + "@gitee.com/example-owner/example-repo.git\n",
        encoding="utf-8")
    monkeypatch.setattr(pathlib.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(release, "_git_out",
                        lambda *a: "https://gitee.com/example-owner/example-repo.git")
    assert release.push_url() == "https://gitee.com/example-owner/example-repo.git"
    assert release.push_to_origin()[0] is True
    cmd, env = calls[-1]
    assert cmd[2] == "https://gitee.com/example-owner/example-repo.git"
    assert file_tok not in " ".join(cmd)
    assert all(file_tok not in str(v) for v in env.values())
    hdr = env["GIT_CONFIG_VALUE_0"]
    assert base64.b64decode(hdr.split(" ", 2)[2]).decode() == "fileuser:" + file_tok


# ---------------------------------------------------------------- v395 复审 M-13：已暂存删除/重命名
@pytest.mark.parametrize("scenario", [
    "staged_rm", "staged_mv", "worktree_rename", "similar_delete_add",
])
def test_m13_git_deletion_and_rename_release_succeeds(tmp, monkeypatch, scenario):
    root = _copy_repo(tmp)
    release, _docs_current, _vc = _bind_release(root, monkeypatch)
    old = release.read_ver()
    _init_git_repo(root)
    src = root / "release_verify.py"
    renamed = root / "release_verify_renamed.py"
    if scenario == "staged_rm":
        _git(root, "rm", "-q", "release_verify.py", check=True)
    elif scenario == "staged_mv":
        _git(root, "mv", "release_verify.py", "release_verify_renamed.py", check=True)
    elif scenario == "worktree_rename":
        src.rename(renamed)
    else:
        content = src.read_bytes()
        src.unlink()
        renamed.write_bytes(content)
    _stub_release_gates(monkeypatch, release)
    monkeypatch.setattr(sys, "argv", ["release.py", f"M13 {scenario}", "--no-push"])
    rc = release.main()
    assert rc == 0, f"{scenario}: release rc={rc}"
    assert release.read_ver() == old + 1
    status = _git(root, "status", "--porcelain").stdout.strip()
    assert status == "", f"{scenario}: status 未清理：{status}"
    head = _git(root, "ls-tree", "-r", "--name-only", "HEAD").stdout.splitlines()
    assert "release_verify.py" not in head
    if scenario != "staged_rm":
        assert "release_verify_renamed.py" in head
    assert _git(root, "show", "HEAD:VERSION").stdout.strip() == str(old + 1)
    assert _git(root, "diff", "--cached", "--name-only").stdout.strip() == ""


# ---------------------------------------------------------------- v395 复审 M-14：bump_version→release 闭环
def test_m14_bump_version_then_real_release_end_to_end(tmp, monkeypatch, capsys):
    import re as _re
    import install

    root = _copy_repo(tmp)
    release, _docs_current, _vc = _bind_release(root, monkeypatch)
    old = release.read_ver()
    new = old + 1
    _init_git_repo(root)
    target = install.SKILLS_HOME / install.SKILL_ID
    target.mkdir(parents=True, exist_ok=True)
    (target / "SKILL.md").write_text(
        "---\nname: index-investment-analysis\nversion: " + str(old)
        + "\n---\nold registration\n", encoding="utf-8")
    (target / ".points_to").write_text(str(root) + "\n", encoding="utf-8")

    # bump_version.py --next 等价路径：只调用 release.sync_version(new)
    release.sync_version(new)
    rec = (root / "论证过程记录.md").read_text(encoding="utf-8")
    assert f"| **{new}** |" in rec
    assert release._RECORD_PLACEHOLDER in rec

    def local_check_docs() -> bool:
        # 真实 sync.py 的 Checker（覆盖“记录版本表缺少第 N 行”）；本沙箱读
        # .tools 里 markdown 受 ACL 限制，故只跑 --check 不跑 HTML 构建。
        r = subprocess.run([sys.executable, str(root / "sync.py"), "--check"],
                           cwd=root, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if r.returncode != 0:
            print(r.stdout)
            print(r.stderr)
        return r.returncode == 0

    # 预检 docs 闸门必须能在占位行存在时通过（真实 sync.py Checker）
    assert local_check_docs() is True

    calls: list[tuple[bool, int | None, int, bool]] = []

    def fake_selfcheck(*, allow_version_drift=False):
        ver = release.read_ver()
        text = (target / "SKILL.md").read_text(encoding="utf-8")
        m = _re.search(r"(?m)^version:\s*(\d+)\s*$", text)
        reg = int(m.group(1)) if m else None
        rec_text = (root / "论证过程记录.md").read_text(encoding="utf-8")
        ok = reg == ver and f"| **{ver}** |" in rec_text
        calls.append((allow_version_drift, reg, ver, ok))
        return True if allow_version_drift else ok

    monkeypatch.setattr(release, "gate_selfcheck", fake_selfcheck)
    def local_gate_docs(publish, dry_run=False, already_uploaded=False):
        return local_check_docs()

    monkeypatch.setattr(release, "gate_docs", local_gate_docs)
    monkeypatch.setattr(release, "stale_tickets", lambda: [])
    monkeypatch.setattr(sys, "argv",
                        ["release.py", "bump 后发布", "--ver", str(new), "--no-push"])
    rc = release.main()
    assert rc == 0
    assert release.read_ver() == new
    assert f"version: {new}" in (target / "SKILL.md").read_text(encoding="utf-8")
    rec_after = (root / "论证过程记录.md").read_text(encoding="utf-8")
    rows = [ln for ln in rec_after.splitlines() if f"| **{new}** |" in ln]
    assert len(rows) == 1 and "bump 后发布" in rows[0], rows
    assert release._RECORD_PLACEHOLDER not in rows[0]
    assert any(c[0] is True for c in calls), calls
    assert any(c[0] is False and c[3] for c in calls), calls
    assert _git(root, "show", "HEAD:VERSION").stdout.strip() == str(new)
    assert _git(root, "status", "--porcelain").stdout.strip() == ""


# ---------------------------------------------------------------- v396 残响：M06 fresh 局部缓存不得造 .done
def test_n_medium_fresh_partial_cache_not_done_and_warmup_fetches(tmp, monkeypatch):
    import data_source
    import precompute as pc

    pc = _pc(monkeypatch, tmp)
    base_date = _real_dt.date(2026, 1, 1)
    rows20 = [{
        "date": (base_date + _real_dt.timedelta(days=i)).isoformat(),
        "cp": 10.0 + i, "pe_ttm.mcw": 10.0 + i,
        "pb.mcw": 1.0 + i / 100.0, "ps_ttm.mcw": 2.0,
    } for i in range(20)]

    # 普通 data_source 局部/短窗写入：镜像/sidecar 可读，但绝不能创建 .done
    data_source._write_cache("fundamental", "cn", "000336",
                             {"saved": "now", "data": rows20})
    assert pc.is_done("cn", "000336", "fundamental") is False
    cov = pc.verify_coverage([("cn", "000336")], "fundamental")
    assert cov.present == 0 and not cov.complete
    assert "cn/000336" in cov.missing
    assert pc.load("cn", "000336", "fundamental") == rows20

    # 已有局部缓存但无完成标记：warmup 必须抓取，不能 done_before=1 跳过
    data_source._write_cache("fundamental", "cn", "000337",
                             {"saved": "now", "data": rows20})
    calls: list[tuple[str, str, str]] = []

    def fetcher(area, code, kind):
        calls.append((area, code, kind))
        return rows20

    rep = pc.warmup_batch([("cn", "000337")], fetcher, kind="fundamental")
    assert calls == [("cn", "000337", "fundamental")], calls
    assert rep.done_before == 0 and rep.newly_ok == 1
    assert pc.is_done("cn", "000337", "fundamental") is True
    assert pc.verify_coverage([("cn", "000337")], "fundamental").complete

    # 真实 fetch_fundamental 短窗（20 天）只写局部缓存，不应建立全量 .done
    ds = data_source.DataSource(token="fake" + "-" + "token",
                                use_cache=True, allow_degraded=False)

    def fake_call(url, body_of):
        body_of("fake-token")
        return {"data": rows20}

    monkeypatch.setattr(ds, "_call", fake_call)
    res = ds.fetch_fundamental("000338", base_date, base_date + _real_dt.timedelta(days=19),
                               area="cn")
    assert res.ok
    assert len(pc.load("cn", "000338", "fundamental")) == 20
    assert pc.is_done("cn", "000338", "fundamental") is False
    assert not pc.verify_coverage([("cn", "000338")], "fundamental").complete


# ---------------------------------------------------------------- v396 残响：M13 Windows 仅大小写改名
def test_n_low_case_only_git_mv_release_succeeds(tmp, monkeypatch):
    root = _copy_repo(tmp)
    release, _docs_current, _vc = _bind_release(root, monkeypatch)
    old = release.read_ver()
    _init_git_repo(root)
    _git(root, "mv", "-f", "release_verify.py", "Release_Verify.py", check=True)
    _stub_release_gates(monkeypatch, release)
    monkeypatch.setattr(sys, "argv", ["release.py", "case-only rename", "--no-push"])
    rc = release.main()
    assert rc == 0, f"仅大小写改名发布失败 rc={rc}"
    assert release.read_ver() == old + 1
    assert _git(root, "status", "--porcelain").stdout.strip() == ""
    head = _git(root, "ls-tree", "-r", "--name-only", "HEAD").stdout.splitlines()
    assert "Release_Verify.py" in head
    assert "release_verify.py" not in head
    assert _git(root, "show", "HEAD:VERSION").stdout.strip() == str(old + 1)
    assert _git(root, "diff", "--cached", "--name-only").stdout.strip() == ""
