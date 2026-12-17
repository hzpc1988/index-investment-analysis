#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P1-b 缓存治理测试：分层判定 / 安全规则 / 目标容量 / 离线回落。

这些测试只动仓库内 `.test_tmp/<uuid>`（DSH/Windows 沙箱可写），**不碰真实 cache/**。
重点锁三件事：

1. 默认只读：不加 `--apply` 一个文件都不删；
2. 安全边界：raw 主缓存永不删；无主缓存的镜像、比主缓存新的镜像都保留；
3. 删镜像后 `precompute.load()` 回落主缓存，`--offline` 不读空。
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
import uuid

import pytest

BASE = pathlib.Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import cache_gc          # noqa: E402  先 import，缓存根在每次调用时读 config
import config            # noqa: E402
import precompute        # noqa: E402


@pytest.fixture()
def tmp():
    """不用 pytest 的 tmp_path：DSH/Windows 沙箱会拒绝 mkdtemp 出来的目录。"""
    root = BASE / ".test_tmp"
    root.mkdir(exist_ok=True)
    d = root / uuid.uuid4().hex
    d.mkdir()
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _write(path: pathlib.Path, payload, mtime: float | None = None) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def _make_cache(root: pathlib.Path) -> dict[str, pathlib.Path]:
    """最小缓存：raw 主缓存 + 镜像(+meta) + 派生 + 一旧一新两个 .tmp。"""
    now = time.time()
    root.mkdir(parents=True, exist_ok=True)
    main = _write(root / "fundamental" / "cn" / "000300.json",
                  {"saved": "now",
                   "data": [{"date": "2026-01-05", "cp": 1.0},
                            {"date": "2026-01-06", "cp": 2.0}]},
                  now - 10)
    mirror = _write(root / "cn" / "000300" / "fundamental.json",
                    [{"date": "2026-01-05", "cp": 1.0},
                     {"date": "2026-01-06", "cp": 2.0}], now - 9)
    meta = _write(root / "cn" / "000300" / "fundamental.json.meta.json",
                  {"rows": 2}, now - 9)

    old_tmp = root / "derived" / "daily" / "cn_000300.pkl.123.tmp"
    old_tmp.parent.mkdir(parents=True, exist_ok=True)
    old_tmp.write_bytes(b"x" * 1024)
    os.utime(old_tmp, (now - 7200, now - 7200))

    fresh_tmp = root / "derived" / "daily" / "cn_000301.pkl.456.tmp"
    fresh_tmp.write_bytes(b"y" * 512)
    os.utime(fresh_tmp, (now - 10, now - 10))

    derived_old = root / "derived" / "daily" / "cn_000300.pkl"
    derived_old.write_bytes(b"d" * 4096)
    os.utime(derived_old, (now - 3600, now - 3600))

    return {"main": main, "mirror": mirror, "meta": meta,
            "old_tmp": old_tmp, "fresh_tmp": fresh_tmp, "derived": derived_old}


# ---------------------------------------------------------------- 1. 默认只读
def test_default_is_read_only_dry_run(tmp, capsys):
    """不加 --apply：只打印计划，一个文件都不删、不写审计清单。"""
    root = tmp / "cache"
    files = _make_cache(root)

    rc = cache_gc.main(["--cache-dir", str(root), "--target-mb", "1000"])
    out = capsys.readouterr().out

    assert rc == 0
    assert "只读" in out and "未改动" in out
    for name, p in files.items():
        assert p.exists(), f"{name} 在只读巡检里被删了"
    assert not (root / ".gc").exists(), "只读巡检不该写审计清单"


# ---------------------------------------------------------------- 2. 安全清扫
def test_apply_reclaims_mirror_and_tmp_but_never_raw(tmp, capsys):
    """--apply：删可安全回收的镜像/旧 tmp，raw 主缓存与新鲜 tmp 保留，并留审计清单。"""
    root = tmp / "cache"
    files = _make_cache(root)

    rc = cache_gc.main(["--cache-dir", str(root), "--apply", "--target-mb", "1000"])
    out = capsys.readouterr().out

    assert rc == 0
    assert "清扫完成" in out
    assert files["main"].is_file(), "raw 主缓存被误删（红线）"
    assert not files["mirror"].exists(), "可安全回收的镜像没被回收"
    assert not files["meta"].exists(), "镜像 meta sidecar 没随镜像回收"
    assert not files["old_tmp"].exists(), "旧 tmp 残留没清"
    assert files["fresh_tmp"].is_file(), "新鲜 tmp 可能正在写，不该清"
    assert files["derived"].is_file(), "目标 1000MB 时不该清派生缓存"

    manifests = sorted((root / ".gc").glob("manifest-*.json"))
    assert len(manifests) == 1, manifests
    rec = json.loads(manifests[0].read_text(encoding="utf-8"))
    assert rec["after_bytes"] < rec["before_bytes"]
    assert rec["items"] and any(i["action"] == "deleted" for i in rec["items"])

    # 镜像目录清空后应被收掉（不留空壳）
    assert not (root / "cn").exists(), "空镜像目录没清理"


def test_prune_mirror_compat_flag_keeps_derived(tmp):
    """旧参数 --prune-mirror 仍可用，且只清镜像/残留、不碰派生缓存。"""
    root = tmp / "cache"
    files = _make_cache(root)

    rc = cache_gc.main(["--cache-dir", str(root), "--prune-mirror"])

    assert rc == 0
    assert not files["mirror"].exists()
    assert files["derived"].is_file(), "--prune-mirror 不该清派生缓存"


# ---------------------------------------------------------------- 3. 安全边界
def test_mirror_newer_same_content_within_grace_is_reclaimed(tmp):
    """镜像只比主缓存晚几毫秒（数据层先写主缓存再镜像）且内容相同 → 可回收。"""
    root = tmp / "cache"
    now = time.time()
    rows = [{"date": "2026-01-05", "cp": 1.0}]
    main = _write(root / "fundamental" / "cn" / "000300.json",
                  {"data": rows}, now - 11)
    mirror = _write(root / "cn" / "000300" / "fundamental.json", rows, now - 10)

    rc = cache_gc.main(["--cache-dir", str(root), "--apply", "--target-mb", "0"])

    assert rc == 0
    assert main.is_file() and not mirror.exists(), "内容相同的镜像应可回收"


def test_mirror_newer_diff_content_is_kept(tmp, capsys):
    """镜像较新且内容不同（可能是并发写入的最新副本）→ --apply 必须保留。"""
    root = tmp / "cache"
    now = time.time()
    main = _write(root / "fundamental" / "cn" / "000300.json",
                  {"data": [{"cp": 1.0}]}, now - 11)
    mirror = _write(root / "cn" / "000300" / "fundamental.json",
                    [{"cp": 1.0}, {"cp": 2.0}], now - 10)

    rc = cache_gc.main(["--cache-dir", str(root), "--apply", "--target-mb", "0"])
    out = capsys.readouterr().out

    assert rc == 0
    assert main.is_file() and mirror.is_file(), "较新且内容不同的镜像被误删（可能丢最新数据）"
    assert "内容不同" in out


def test_mirror_without_main_is_kept(tmp):
    """没有主缓存的镜像是唯一副本，绝不能删。"""
    root = tmp / "cache"
    mirror = _write(root / "cn" / "000300" / "fundamental.json",
                    [{"cp": 1}], time.time() - 3600)

    rc = cache_gc.main(["--cache-dir", str(root), "--apply", "--target-mb", "0"])

    assert rc == 0
    assert mirror.is_file(), "无主缓存的镜像被删了（会丢唯一数据）"


def test_mirror_newer_than_main_is_kept(tmp, capsys):
    """镜像比主缓存新（可能是后来补抓的最新数据）→ 保留，不能按「主缓存存在」就删。"""
    root = tmp / "cache"
    now = time.time()
    main = _write(root / "fundamental" / "cn" / "000300.json",
                  {"data": [{"cp": 1}]}, now - 3600)
    mirror = _write(root / "cn" / "000300" / "fundamental.json",
                    [{"cp": 9}], now - 10)

    rc = cache_gc.main(["--cache-dir", str(root), "--apply", "--target-mb", "0"])
    out = capsys.readouterr().out

    assert rc == 0
    assert main.is_file() and mirror.is_file(), "镜像比主缓存新时必须两个都保留"
    assert "镜像更新" in out or "保留" in out


def test_bad_structure_is_never_touched(tmp):
    """不符合 `cache/{area}/{code}/{kind}.json` 约定的文件只报告、不处理。"""
    root = tmp / "cache"
    weird = _write(root / "cn" / "flat.json", [{"cp": 1}], time.time() - 3600)

    rc = cache_gc.main(["--cache-dir", str(root), "--apply", "--target-mb", "0"])

    assert rc == 0
    assert weird.is_file(), "结构异常文件被误删"


# ---------------------------------------------------------------- 4. 目标容量
def test_derived_lru_evicts_oldest_until_target(tmp):
    """派生缓存超目标时按 LRU（最旧先删）清到目标；raw 主缓存不动。"""
    root = tmp / "cache"
    now = time.time()
    main = _write(root / "fundamental" / "cn" / "000300.json",
                  {"data": [{"cp": 1}]}, now - 100)
    ddir = root / "derived" / "daily"
    ddir.mkdir(parents=True)
    for i, name in enumerate(("a.pkl", "b.pkl", "c.pkl")):
        p = ddir / name
        p.write_bytes(b"x" * 100_000)
        os.utime(p, (now - 300 + i * 10, now - 300 + i * 10))

    # 主缓存很小；目标 0.15MB，需清掉最旧两个 100KB 才能达标（300KB -> 100KB）
    rc = cache_gc.main(["--cache-dir", str(root), "--apply",
                        "--target-mb", "0.15", "--tmp-age-hours", "1000"])

    assert rc == 0
    assert not (ddir / "a.pkl").exists(), "LRU 没从最旧的开始删"
    assert not (ddir / "b.pkl").exists()
    assert (ddir / "c.pkl").is_file(), "达标后还继续删（应留下最新的）"
    assert main.is_file(), "raw 主缓存被误删"


# ---------------------------------------------------------------- 5. 离线回落
def test_offline_load_falls_back_to_main_after_mirror_gc(tmp, monkeypatch, capsys):
    """真实链路：数据层写主缓存+镜像 → cache_gc 回收镜像 → precompute.load 仍读得到。"""
    root = tmp / "cache"
    monkeypatch.setattr(config, "CACHE_DIR", root)
    monkeypatch.setenv("IIA_CACHE_MIRROR", "1")

    rows = [{"date": "2026-01-05", "cp": 1.0, "pe_ttm.mcw": 10.0},
            {"date": "2026-01-06", "cp": 2.0, "pe_ttm.mcw": 11.0}]
    import data_source
    data_source._write_cache("fundamental", "cn", "000300",
                             {"saved": "now", "data": rows})

    # 后端可能是 Parquet（真实安装 pyarrow 时）或 JSON 回落；路径由 precompute 唯一决定。
    mirror = precompute._paths("cn", "000300", "fundamental")[0]
    assert mirror.is_file(), "写入方应镜像一份到预计算层路径"
    assert precompute.load("cn", "000300", "fundamental") == rows

    rc = cache_gc.main(["--cache-dir", str(root), "--apply", "--target-mb", "0"])
    assert rc == 0
    assert not mirror.exists(), "镜像没被回收"
    assert precompute.main_cache_path("cn", "000300", "fundamental").is_file()

    got = precompute.load("cn", "000300", "fundamental")
    assert got == rows, f"镜像回收后离线读空/读错：{got!r}"

    notes = precompute.cache_status("cn", "000300")
    assert any("离线读主缓存" in n for n in notes), notes


# ---------------------------------------------------------------- 6. 归档 / CLI
def test_apply_archive_moves_files_out_of_cache(tmp):
    """--archive-dir：回收=移走，cache 内消失、归档目录里保留原相对路径。"""
    root = tmp / "cache"
    files = _make_cache(root)
    archive = tmp / "archive"

    rc = cache_gc.main(["--cache-dir", str(root), "--apply", "--target-mb", "1000",
                        "--archive-dir", str(archive)])

    assert rc == 0
    assert not files["mirror"].exists()
    assert (archive / "cn" / "000300" / "fundamental.json").is_file()
    assert files["main"].is_file(), "归档不应动 raw 主缓存"


def test_archive_dir_inside_cache_is_rejected(tmp, capsys):
    """归档到 cache 内等于没回收，必须拒绝。"""
    root = tmp / "cache"
    _make_cache(root)

    rc = cache_gc.main(["--cache-dir", str(root), "--apply",
                        "--archive-dir", str(root / "archive")])
    out = capsys.readouterr().out

    assert rc == 2
    assert "不能位于 cache 内" in out


def test_cli_help_exits_zero():
    r = subprocess.run([sys.executable, str(BASE / "cache_gc.py"), "--help"],
                       cwd=str(BASE), capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    assert r.returncode == 0, r.stderr
    assert "--apply" in r.stdout and "--target-mb" in r.stdout
