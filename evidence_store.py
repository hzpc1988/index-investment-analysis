# -*- coding: utf-8 -*-
"""内容寻址证据仓（v498）：证据按内容 SHA-256 只存一份，报告只引用。

- 用户交付报告目录保留 HTML/CSV/MD/claims/manifest/seal/audit 摘要；
- 大型审计输入（全量 oracle 输入、历史分位等）写入仓库根 ``.iia_evidence``，
  路径为 ``.iia_evidence/<sha[:2]>/<sha>``；跨报告相同内容天然复用；
- manifest/seal 记录证据路径与 SHA-256，验封逐字节核对；报告之间不再复制。
"""
from __future__ import annotations

import hashlib
import os
import pathlib
import shutil
from typing import Any

import report_contract as C

STORE_DIR = ".iia_evidence"

#: 仅这些大型内部审计输入进入证据仓；控制文件、回执、用户文件留在报告目录。
EXTERNALIZABLE_ROLES = frozenset({
    "screen/oracle_inputs.json.gz",
    "screen/history_percentiles_full.json.gz",
    "screen/results.json",
    "screen/return_oracle_inputs.json.gz",
    "distribution/distribution_oracle_inputs.json.gz",
    "distribution/history_manifest.json",
    "atlas/p1a_raw_receipts.json",
    "atlas/p1a_raw_archive_manifest.json",
})

#: 支持证据仓布局的最低版本；旧报告继续按原路径只读验封。
STORE_MIN_VERSION = 498
P1A_STORE_MIN_VERSION = 503


def should_externalize(role: str, version: int | None) -> bool:
    if version is None or role not in EXTERNALIZABLE_ROLES:
        return False
    if role in ("atlas/p1a_raw_receipts.json", "atlas/p1a_raw_archive_manifest.json"):
        return version >= P1A_STORE_MIN_VERSION
    return version >= STORE_MIN_VERSION


def is_store_path(rel: str) -> bool:
    return str(rel).startswith(STORE_DIR + "/")


def store_file(root: pathlib.Path, src: pathlib.Path) -> dict[str, Any]:
    """把文件写入内容寻址仓；同一内容只存一份。"""
    root = pathlib.Path(root).resolve()
    data = pathlib.Path(src).read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    rel = f"{STORE_DIR}/{sha[:2]}/{sha}"
    dest = C.safe_relpath(root, rel)
    if dest is None:
        raise RuntimeError(f"证据仓路径非法：{rel}")
    if dest.is_file():
        if dest.stat().st_size != len(data) or C.sha256_file(dest) != sha:
            raise RuntimeError(f"证据仓对象哈希不符：{rel}")
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if C.is_link_like(dest.parent):
            raise RuntimeError(f"证据仓父路径含链接：{rel}")
        tmp = dest.with_suffix(dest.suffix + f".tmp-{os.getpid()}")
        tmp.write_bytes(data)
        try:
            os.replace(tmp, dest)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        try:
            C.set_readonly(dest, True)
        except OSError:
            pass
    return {"path": rel, "bytes": len(data), "sha256": sha}


def local_path_for_role(root: pathlib.Path, day: str, role: str) -> pathlib.Path | None:
    """把报告目录里的原始角色路径映射回 live 文件路径。"""
    root = pathlib.Path(root)
    if role.startswith("screen/"):
        return root / "reports_screen" / day / role[len("screen/"):]
    if role.startswith("distribution/"):
        return root / "reports_distribution" / day / role[len("distribution/"):]
    if role.startswith("atlas/"):
        return root / "reports_atlas" / day / role[len("atlas/"):]
    return None


def prepare_snapshot_store(root: pathlib.Path, snapshot_root: pathlib.Path,
                           out_dir: pathlib.Path, manifest: dict[str, Any]) -> None:
    """冻结快照：外部化证据从仓复制进快照；报告目录不再带重复副本。"""
    root = pathlib.Path(root).resolve()
    snapshot_root = pathlib.Path(snapshot_root).resolve()
    day = pathlib.Path(out_dir).name
    for a in manifest.get("artifacts") or []:
        if not isinstance(a, dict):
            continue
        rel = str(a.get("path") or "")
        role = str(a.get("role") or "")
        if role == "screen/history_percentiles_full.ref.json":
            # v501：派生历史分位只留哈希引用；快照也不复制完整派生文件。
            day = pathlib.Path(out_dir).name
            original = C.safe_relpath(
                snapshot_root,
                f"reports_screen/{day}/history_percentiles_full.json.gz")
            if original is not None and original.is_file():
                try:
                    C.set_readonly(original, False)
                except OSError:
                    pass
                original.unlink()
            continue
        if (role == "distribution/history_manifest.json"
                and rel.endswith("history_manifest.meta.json")):
            # v502：派生分布 history 只留元数据+哈希引用；快照不复制完整行。
            day = pathlib.Path(out_dir).name
            original = C.safe_relpath(
                snapshot_root,
                f"reports_distribution/{day}/history_manifest.json")
            if original is not None and original.is_file():
                try:
                    C.set_readonly(original, False)
                except OSError:
                    pass
                original.unlink()
            continue
        if not is_store_path(rel):
            continue
        local_rel = local_path_for_role(root, day, role)
        if local_rel is not None:
            try:
                snap_local = C.safe_relpath(snapshot_root,
                                            local_rel.resolve().relative_to(root).as_posix())
            except ValueError:
                snap_local = None
            if snap_local is not None and snap_local.is_file() and not C.is_link_like(snap_local):
                try:
                    C.set_readonly(snap_local, False)
                except OSError:
                    pass
                snap_local.unlink()
        src = C.safe_relpath(root, rel)
        dst = C.safe_relpath(snapshot_root, rel)
        if src is None or dst is None or not src.is_file() or C.is_link_like(src):
            raise RuntimeError(f"证据仓对象缺失或路径非法：{rel}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        if C.is_link_like(dst.parent):
            raise RuntimeError(f"快照证据仓父路径含链接：{rel}")
        shutil.copy2(src, dst)
