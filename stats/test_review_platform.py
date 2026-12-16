#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v393 评审平台/发布/同步/缓存修复回归（R-01/R-02/M-01/M-02/M-03/L-03/L-04/L-05/L-08）。

全部离线、隔离在仓库内临时目录；不真实联网、不调用 Gitee/网盘/发布、不读取真实凭据。
"""
from __future__ import annotations

import datetime as _real_dt
import json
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
               ".pytest_cache", "_snapshots", "_sync_conflicts"}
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
    monkeypatch.setattr(release, "PLAN", root / "架构论证方案.md")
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
    assert "sha256" in cov.invalid_reasons["cn/000303"]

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
        json.dumps({"rows": 2, "rows_hash": pc._main_rows_hash(rows)}), encoding="utf-8")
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
    "VERSION", "manifest.json", "SKILL.md", "架构论证方案.md", "论证过程记录.md",
    "CHANGELOG.md", "README.md", "AGENTS.md", "AUTO.md", "WORKBUDDY.md",
    "TOKEN-恢复指引.md", "version_lock.json", "架构论证方案.html", "论证过程记录.html",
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

    plan_html = root / "架构论证方案.html"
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
    monkeypatch.setattr(release, "stale_tickets", lambda: ["架构论证方案.md（模拟票据过期）"])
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
    plan = root / "架构论证方案.md"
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
        "VERSION", "manifest.json", "SKILL.md", "架构论证方案.md", "论证过程记录.md",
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
    plan = (root / "架构论证方案.md").read_text(encoding="utf-8")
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
