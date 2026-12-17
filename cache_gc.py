# -*- coding: utf-8 -*-
"""缓存分层治理：默认只读巡检；--apply 才按安全规则清扫。

缓存分层（`cache/` 下）
======================

========  ==================================  ==================================
分层      路径                                 处置
========  ==================================  ==================================
main      主缓存 `cache/{kind}/{area}/{code}.json`  数据层/业务层真源，**永不自动删**
mirror    镜像   `cache/{area}/{code}/{kind}.json`  预计算层 §四 分区副本，可安全回收
derived   派生   `cache/derived/**`                签名键纯缓存，可由 raw 重算
tmp       残留   `cache/**/*.tmp`                   中断的原子写（`*.tmp`），可清
========  ==================================  ==================================

安全规则（删任何文件之前都要满足）
----------------------------------

1. **不碰主缓存。** `cache/{kind}/...` 是数据层/业务层写的真源；本工具只回收
   镜像、派生缓存和中断残留，主缓存一个都不删。
2. **镜像要有替代。** 镜像只有在「同内容主缓存存在，且主缓存 mtime 不早于镜像
   （允许 `--mirror-grace-seconds` 的写入时差）」时才回收。没有主缓存的镜像是
   唯一副本，一律保留；镜像比主缓存新（可能是后来补抓的最新数据）也保留。
   数据层 `_write_cache()` 是「先写主缓存、再镜像」的，所以正常写入的镜像会比
   主缓存晚 0.1–2 秒——这就是需要 grace 的原因，不能拿 `mtime >=` 硬比。
   `--apply` 默认还会对「镜像比主缓存新」的候选逐对比对行内容：内容不同（可能
   是别的进程补写的最新副本）就保留；内容相同才删除，排除并发写入的极端情况。
3. **删镜像不伤离线读。** `precompute.load()` 在镜像缺失时回落数据层主缓存
   （`cache/{kind}/{area}/{code}.json` 的 `data` 行列表），`--offline` 仍读得到，
   不会读空。这一点由 `stats/test_cache_gc.py` 的真实链路测试锁住。
4. **派生缓存可重算。** `cache/derived/**` 只是「签名命中就复用」的纯缓存，
   删掉后由已落盘的 raw 重算，不需要联网；按 TTL + LRU 清到目标容量。
5. **默认不动手。** 不加 `--apply` 只做巡检并打印计划；`--apply --dry-run` 同样
   只报告。每次真正清扫都往 `cache/.gc/manifest-*.json` 落审计清单（删了哪些、
   多大、为什么、前后大小），事后可查、可复核。

用法
====

    python cache_gc.py                       # 只读巡检 + 清扫计划
    python cache_gc.py --apply               # 按默认目标 390MB 清扫（验收线 400）
    python cache_gc.py --apply --target-mb 300
    python cache_gc.py --apply --keep-derived      # 只清镜像/残留，保住派生缓存
    python cache_gc.py --apply --archive-dir ../_cache_archive   # 回收=移走而非删除
    python cache_gc.py --prune-mirror        # 兼容旧参数（只清镜像/残留，清派生）

退出码：0 = 已达标 / 只读巡检；2 = `--apply` 后仍高于目标（或参数/目录错误）。
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import os
import shutil
import stat
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

import config

#: 仓库根（保留给旧引用；实际缓存根以 ``config.CACHE_DIR`` 为准，便于测试替换）
BASE = Path(__file__).resolve().parent
#: 兼容旧版本的模块级常量；运行期用 :func:`default_cache_dir` 取当前值
CACHE = config.CACHE_DIR

#: 镜像区：`cache/{area}/...` 的第一层，预计算层 §四 分区路径
MIRROR_AREAS = ("cn", "hk", "us")
#: 派生缓存目录
DERIVED_DIR = "derived"
#: 本工具自己的审计目录（不算缓存分层、不参与清理）
GC_DIR = ".gc"
#: 默认目标容量（MB）。验收线是 400MB；这里默认 390，留 10MB 余量给审计清单
#: （`cache/.gc/`）与清扫期间的临时写入，避免「报 399.9、实际测 400.x」擦线。
DEFAULT_TARGET_MB = 390.0
#: 默认残留年龄（小时）
DEFAULT_TMP_AGE_HOURS = 1.0
#: 默认镜像写入时差容忍（秒）：主缓存 + grace >= 镜像 mtime 即可回收
DEFAULT_MIRROR_GRACE_SECONDS = 300.0
#: 默认派生缓存 TTL（天）
DEFAULT_DERIVED_TTL_DAYS = 7.0
#: 审计清单保留份数
KEEP_MANIFESTS = 10

LAYER_MAIN = "main"
LAYER_MIRROR = "mirror"
LAYER_DERIVED = "derived"
LAYER_TMP = "tmp"
LAYER_ORDER = (LAYER_MAIN, LAYER_MIRROR, LAYER_DERIVED, LAYER_TMP)
LAYER_LABELS = {
    LAYER_MAIN: "主缓存（数据层真源，永不自动删）",
    LAYER_MIRROR: "镜像（预计算分区副本，可回收）",
    LAYER_DERIVED: "派生缓存（签名键纯缓存，可重算）",
    LAYER_TMP: "写入残留（.tmp，中断的原子写）",
}


# ---------------------------------------------------------------- 基础工具

def default_cache_dir() -> Path:
    """当前缓存根。读 ``config.CACHE_DIR``，测试替换 config 即生效。"""
    return Path(config.CACHE_DIR)


def _mb(n: int | float) -> str:
    return f"{n / 1024 / 1024:.1f} MB"


def _is_relative_to(path: Path, parent: Path) -> bool:
    """Python 3.9 起有 Path.is_relative_to，这里显式实现一份，行为一致。"""
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _stat_size_mtime(p: Path) -> tuple[int, float] | None:
    try:
        st = p.stat()
    except OSError:
        return None
    return st.st_size, st.st_mtime


def _is_link(path: Path) -> bool:
    """是否为符号链接或 Windows junction/其他重解析点。

    Windows 上 ``Path.is_symlink()`` 对 junction 返回 False（Python 3.12
    实测），所以必须同时检查 ``os.path.isjunction`` 与 lstat 的重解析点属性。
    这些路径一律不跟随、不进入候选、不删除。
    """
    try:
        if path.is_symlink():
            return True
    except OSError:
        pass
    try:
        isjunction = getattr(os.path, "isjunction", None)
        if isjunction is not None and isjunction(path):
            return True
    except OSError:
        pass
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attrs & reparse)


def _note_link(warnings: list[str] | None, root: Path, path: Path) -> None:
    if warnings is None:
        return
    try:
        rel = str(path.relative_to(root))
    except ValueError:
        rel = str(path)
    warnings.append(f"跳过链接/重解析点 {rel}（不跟随、不回收）")


def _root_unsafe_reason(root: Path) -> str | None:
    """缓存根自身必须是真实普通目录，不能是 symlink/junction/重解析点。"""
    if _is_link(root):
        return "cache 根自身是链接/重解析点"
    try:
        st = os.lstat(root)
    except OSError:
        return "cache 根不存在或不可访问"
    if not stat.S_ISDIR(st.st_mode):
        return "cache 根不是普通目录"
    return None


def _gc_dir_unsafe_reason(root: Path) -> str | None:
    """审计目录 root/.gc 及其祖先不得为链接；解析后必须留在真实 root 内。"""
    root_reason = _root_unsafe_reason(root)
    if root_reason is not None:
        return root_reason
    gc_dir = root / GC_DIR
    if _is_link(gc_dir):
        return "cache/.gc 是链接/重解析点"
    if os.path.lexists(gc_dir):
        try:
            st = os.lstat(gc_dir)
        except OSError:
            return "cache/.gc 不可访问"
        if not stat.S_ISDIR(st.st_mode):
            return "cache/.gc 不是普通目录"
        reason = _unsafe_reason(root, gc_dir, kind="dir")
        if reason is not None:
            return f"cache/.gc 不安全（{reason}）"
    else:
        try:
            resolved_root = root.resolve()
            resolved_gc = gc_dir.resolve(strict=False)
        except OSError:
            return "cache/.gc 无法解析"
        if not _is_relative_to(resolved_gc, resolved_root):
            return "cache/.gc 解析后越界"
    return None


def _unsafe_reason(root: Path, p: Path, *, kind: str = "file") -> str | None:
    """检查路径是否可安全操作：普通路径、父段无链接、解析后仍在 cache 根内。

    返回 None 表示安全；否则返回人话原因（调用方记 warning 并跳过，不计入已回收）。
    """
    # H-02：root 自身也必须是非链接的真实目录；不能先用 root.resolve()
    # 沿 root 这条链接解析，再拿解析后的路径当边界（那会让越界判断整体失效）。
    root_reason = _root_unsafe_reason(root)
    if root_reason is not None:
        return root_reason
    try:
        rel = p.relative_to(root)
    except ValueError:
        return "不在 cache 根内（越界）"
    if p == root:
        return None
    if not rel.parts or ".." in rel.parts:
        return "路径为空或含 ..（越界）"
    cur = root
    for part in rel.parts[:-1]:
        cur = cur / part
        if _is_link(cur):
            return f"父路径含链接/重解析点（{part}）"
    if _is_link(p):
        return "是链接/重解析点"
    try:
        resolved_root = root.resolve()
        resolved = p.resolve(strict=False)
    except OSError:
        return "无法解析路径"
    if not _is_relative_to(resolved, resolved_root):
        return "解析后位于 cache 根之外（越界）"
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return "不存在"
    except OSError as e:
        return f"无法读取元数据（{type(e).__name__}）"
    if kind == "file" and not stat.S_ISREG(st.st_mode):
        return "不是普通文件"
    if kind == "dir" and not stat.S_ISDIR(st.st_mode):
        return "不是普通目录"
    return None


def _iter_files(root: Path, warnings: list[str] | None = None) -> Iterable[Path]:
    """遍历缓存文件；跳过 ``cache/.gc/``（本工具自己的审计清单）。

    使用 topdown ``os.walk`` 并在下降前剪掉 symlink/junction 目录——不能直接
    用 ``rglob``：它会在 Windows 上穿过 junction 进入缓存之外的真实目录。
    """
    if not os.path.lexists(root):
        return
    root_reason = _root_unsafe_reason(root)
    if root_reason is not None:
        if warnings is not None:
            warnings.append(f"cache 根不安全：{root_reason}（拒绝扫描/清理，不跟随）")
        return
    if not root.is_dir():
        return
    for dp, dns, fns in os.walk(root, topdown=True, followlinks=False):
        base = Path(dp)
        keep_dirs: list[str] = []
        for name in dns:
            child = base / name
            if _is_link(child):
                _note_link(warnings, root, child)
                continue
            if base == root and name == GC_DIR:
                continue
            keep_dirs.append(name)
        dns[:] = keep_dirs
        for name in fns:
            p = base / name
            try:
                rel = p.relative_to(root)
            except ValueError:
                continue
            if rel.parts and rel.parts[0] == GC_DIR:
                continue
            if _is_link(p):
                _note_link(warnings, root, p)
                continue
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            yield p


def layer_of(rel: Path) -> str:
    """按相对路径判断分层：tmp > mirror / derived > main。"""
    if rel.suffix == ".tmp":
        return LAYER_TMP
    first = rel.parts[0] if rel.parts else ""
    if first in MIRROR_AREAS:
        return LAYER_MIRROR
    if first == DERIVED_DIR:
        return LAYER_DERIVED
    return LAYER_MAIN


# ---------------------------------------------------------------- 快照

@dataclass
class CacheSnapshot:
    """某一时刻缓存的大小/文件数（按分层）。"""

    root: Path
    total: int = 0
    files: int = 0
    by_layer: dict[str, int] = field(default_factory=dict)
    by_layer_files: dict[str, int] = field(default_factory=dict)

    def layer_bytes(self, layer: str) -> int:
        return self.by_layer.get(layer, 0)

    def layer_files(self, layer: str) -> int:
        return self.by_layer_files.get(layer, 0)


def scan(root: Path | None = None, warnings: list[str] | None = None) -> CacheSnapshot:
    """只读扫描缓存，返回分层快照。"""
    root = Path(root) if root is not None else default_cache_dir()
    snap = CacheSnapshot(root=root)
    for p in _iter_files(root, warnings):
        got = _stat_size_mtime(p)
        if got is None:
            continue
        size, _mtime = got
        rel = p.relative_to(root)
        layer = layer_of(rel)
        snap.total += size
        snap.files += 1
        snap.by_layer[layer] = snap.by_layer.get(layer, 0) + size
        snap.by_layer_files[layer] = snap.by_layer_files.get(layer, 0) + 1
    return snap


# ---------------------------------------------------------------- 回收项

@dataclass(frozen=True)
class Reclaim:
    """一个可回收项（镜像 / 派生缓存 / tmp / 镜像元数据）。"""

    path: Path
    size: int
    layer: str
    reason: str


@dataclass
class MirrorScan:
    """镜像区的判定结果。"""

    candidates: list[Reclaim] = field(default_factory=list)   # 可安全回收
    no_main: list[Reclaim] = field(default_factory=list)      # 没有主缓存（唯一副本）
    newer: list[Reclaim] = field(default_factory=list)        # 镜像比主缓存新（可能是最新）
    meta: list[Reclaim] = field(default_factory=list)         # 随镜像回收的元数据 sidecar
    unexpected: list[Path] = field(default_factory=list)      # 结构不符合约定的文件（不碰）
    content_conflict: list[Reclaim] = field(default_factory=list)  # 较新且内容不同（保留）

    @property
    def candidate_bytes(self) -> int:
        return sum(r.size for r in self.candidates + self.meta)

    @property
    def candidate_files(self) -> int:
        return len(self.candidates) + len(self.meta)

    @property
    def kept_bytes(self) -> int:
        return sum(r.size for r in self.no_main + self.newer + self.content_conflict)


def _json_rows(path: Path) -> list | None:
    """把镜像/主缓存 JSON 读成行列表（仅内容校验用；读不出返回 None，保守保留）。"""
    try:
        raw = path.read_bytes()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        obj = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(obj, dict):
        rows = obj.get("data")
        return rows if isinstance(rows, list) else None
    return obj if isinstance(obj, list) else None


def _mirror_rows(path: Path) -> list | None:
    """读镜像行用于内容比对；Parquet 需本机 pyarrow，读不出则保守返回 None。"""
    if path.suffix == ".parquet":
        try:
            import precompute
            rows = precompute._read_rows(path)
        except Exception:  # noqa: BLE001
            return None
        return rows if isinstance(rows, list) else None
    return _json_rows(path)


def _mirror_main_path(root: Path, mirror: Path) -> Path | None:
    """镜像文件 -> 对应主缓存路径；结构不符合 `cache/{area}/{code}/{kind}.{json,parquet}` 返回 None。

    主缓存永远是数据层 JSON（真源）；预计算镜像在有 pyarrow 的机器上是
    ``{kind}.parquet``，缺 pyarrow 时是 ``{kind}.json``。两者都应可回收，
    不能把 Parquet 镜像误判为“结构异常”永久保留。
    """
    try:
        rel = mirror.relative_to(root)
    except ValueError:
        return None
    parts = rel.parts
    if len(parts) != 3:
        return None
    area, code_dir, name = parts
    if name.endswith(".json"):
        kind = name[:-len(".json")]
    elif name.endswith(".parquet"):
        kind = name[:-len(".parquet")]
    else:
        return None
    return root / kind / area / f"{code_dir}.json"


def scan_mirrors(root: Path, *, grace_seconds: float = DEFAULT_MIRROR_GRACE_SECONDS,
                 verify_content: bool = False,
                 warnings: list[str] | None = None) -> MirrorScan:
    """判定镜像能否安全回收。

    可回收 = 主缓存存在 且 ``主缓存 mtime + grace >= 镜像 mtime``。
    主缓存是数据层真源，镜像只是它的行列表副本；满足该条件时镜像里的数据
    主缓存都有（或更新），回收后 ``precompute.load`` 回落主缓存仍读得到。

    ``verify_content=True`` 时，对「镜像 mtime 比主缓存还新」的候选额外比对行内容：
    内容不同说明有并发/外部写入把镜像当成了最新副本，保留镜像更安全（--apply 默认）。
    """
    out = MirrorScan()
    if not os.path.lexists(root):
        return out
    root_reason = _root_unsafe_reason(root)
    if root_reason is not None:
        if warnings is not None:
            warnings.append(f"cache 根不安全：{root_reason}（拒绝扫描/清理，不跟随）")
        return out
    if not root.is_dir():
        return out

    data_files: list[Path] = []
    meta_files: dict[Path, Path] = {}       # data_path -> meta_path
    for area in MIRROR_AREAS:
        aroot = root / area
        if not aroot.is_dir():
            continue
        if _is_link(aroot):
            _note_link(warnings, root, aroot)
            continue
        for dp, dns, fns in os.walk(aroot, topdown=True, followlinks=False):
            base = Path(dp)
            keep_dirs: list[str] = []
            for name in dns:
                child = base / name
                if _is_link(child):
                    _note_link(warnings, root, child)
                    continue
                keep_dirs.append(name)
            dns[:] = keep_dirs
            for name in fns:
                p = base / name
                if _is_link(p):
                    _note_link(warnings, root, p)
                    continue
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                if p.name.endswith(".json.meta.json"):
                    data_path = p.with_name(p.name[:-len(".meta.json")])
                    meta_files[data_path] = p
                    continue
                if p.suffix not in (".json", ".parquet"):
                    out.unexpected.append(p)
                    continue
                data_files.append(p)

    for mirror in sorted(data_files):
        got = _stat_size_mtime(mirror)
        if got is None:
            out.unexpected.append(mirror)
            continue
        size, mirror_mtime = got
        main = _mirror_main_path(root, mirror)
        main_safe = main is not None and _unsafe_reason(root, main) is None
        if main is not None and _is_link(main):
            _note_link(warnings, root, main)
        if not main_safe:
            out.no_main.append(Reclaim(
                mirror, size, LAYER_MIRROR,
                "没有可用的主缓存副本（唯一数据或主缓存不安全，保留）"))
            continue
        main_st = _stat_size_mtime(main)
        if main_st is None:
            out.no_main.append(Reclaim(
                mirror, size, LAYER_MIRROR, "主缓存不可读（保守保留镜像）"))
            continue
        delta = main_st[1] - mirror_mtime
        if delta + grace_seconds >= 0:
            if verify_content and mirror_mtime > main_st[1]:
                mrows = _mirror_rows(mirror)
                drow = _json_rows(main)
                if mrows is None or drow is None or mrows != drow:
                    out.content_conflict.append(Reclaim(
                        mirror, size, LAYER_MIRROR,
                        "镜像比主缓存新且内容不同（可能是最新副本，保留）"))
                    continue
            out.candidates.append(Reclaim(
                mirror, size, LAYER_MIRROR,
                f"主缓存不早于镜像（差 {delta:+.1f}s，grace {grace_seconds:.0f}s）"))
        else:
            out.newer.append(Reclaim(
                mirror, size, LAYER_MIRROR,
                f"镜像比主缓存新 {-delta:.1f}s（可能是最新数据，保留）"))

    # 元数据 sidecar：镜像被回收 / 镜像已不存在 → 一并回收；否则保留
    candidate_paths = {r.path for r in out.candidates}
    for data_path, meta_path in sorted(meta_files.items()):
        got = _stat_size_mtime(meta_path)
        if got is None:
            continue
        if data_path in candidate_paths:
            out.meta.append(Reclaim(
                meta_path, got[0], LAYER_MIRROR, "随镜像回收的元数据 sidecar"))
        elif _is_link(data_path):
            _note_link(warnings, root, data_path)
        elif _unsafe_reason(root, data_path) == "不存在":
            out.meta.append(Reclaim(
                meta_path, got[0], LAYER_MIRROR, "镜像已不存在，元数据残留"))
    return out


def scan_tmp(root: Path, *, age_hours: float = DEFAULT_TMP_AGE_HOURS,
             now: float | None = None,
             warnings: list[str] | None = None) -> list[Reclaim]:
    """回收中断的 ``*.tmp``：只清「足够旧」的，避免误删正在写的文件。"""
    now = time.time() if now is None else now
    limit = max(0.0, age_hours) * 3600.0
    out: list[Reclaim] = []
    for p in _iter_files(root, warnings):
        if p.suffix != ".tmp":
            continue
        got = _stat_size_mtime(p)
        if got is None:
            continue
        if now - got[1] > limit:
            out.append(Reclaim(p, got[0], LAYER_TMP,
                               f"中断写入残留（>{age_hours:g}h）"))
    out.sort(key=lambda r: str(r.path))
    return out


def _derived_candidates(root: Path,
                        warnings: list[str] | None = None) -> list[tuple[float, int, Path]]:
    if not os.path.lexists(root):
        return []
    root_reason = _root_unsafe_reason(root)
    if root_reason is not None:
        if warnings is not None:
            warnings.append(f"cache 根不安全：{root_reason}（拒绝派生规划，不跟随）")
        return []
    droot = root / DERIVED_DIR
    if not droot.is_dir():
        return []
    if _is_link(droot):
        _note_link(warnings, root, droot)
        return []
    if _unsafe_reason(root, droot, kind="dir") is not None:
        return []
    out: list[tuple[float, int, Path]] = []
    for dp, dns, fns in os.walk(droot, topdown=True, followlinks=False):
        base = Path(dp)
        keep_dirs: list[str] = []
        for name in dns:
            child = base / name
            if _is_link(child):
                _note_link(warnings, root, child)
                continue
            keep_dirs.append(name)
        dns[:] = keep_dirs
        for name in fns:
            p = base / name
            if p.suffix == ".tmp":
                continue
            if _is_link(p):
                _note_link(warnings, root, p)
                continue
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            out.append((st.st_mtime, st.st_size, p))
    out.sort(key=lambda t: (t[0], str(t[2])))
    return out


def plan_derived(root: Path, *, base_total: int, target_bytes: int, ttl_days: float,
                 keep_derived: bool, now: float | None = None,
                 warnings: list[str] | None = None
                 ) -> tuple[list[Reclaim], int, int]:
    """为派生缓存生成回收计划：先按 TTL，再按 LRU 清到目标容量。

    返回 ``(回收项, 派生缓存总字节, 派生缓存文件数)``。
    """
    now = time.time() if now is None else now
    files = _derived_candidates(root, warnings)
    total = sum(size for _m, size, _p in files)
    if keep_derived or not files:
        return [], total, len(files)

    selected: list[Reclaim] = []
    chosen: set[Path] = set()
    projected = base_total
    if ttl_days and ttl_days > 0:
        cutoff = now - ttl_days * 86400.0
        for mtime, size, path in files:
            if mtime < cutoff:
                selected.append(Reclaim(
                    path, size, LAYER_DERIVED, f"派生缓存超过 TTL {ttl_days:g} 天"))
                chosen.add(path)
                projected -= size

    if target_bytes > 0 and projected > target_bytes:
        for _mtime, size, path in files:
            if projected <= target_bytes:
                break
            if path in chosen:
                continue
            selected.append(Reclaim(
                path, size, LAYER_DERIVED, "LRU：超过目标容量，可从 raw 重算"))
            chosen.add(path)
            projected -= size
    return selected, total, len(files)


# ---------------------------------------------------------------- 计划

@dataclass
class Plan:
    root: Path
    snapshot: CacheSnapshot
    tmp: list[Reclaim]
    mirrors: MirrorScan
    derived_selected: list[Reclaim]
    derived_total_bytes: int
    derived_total_files: int
    target_mb: float
    tmp_age_hours: float
    mirror_grace_seconds: float
    derived_ttl_days: float
    keep_derived: bool
    verify_content: bool
    projected_after: int
    created_at: float = field(default_factory=time.time)
    link_warnings: list[str] = field(default_factory=list)
    root_error: str | None = None

    @property
    def target_bytes(self) -> int:
        return max(0, int(self.target_mb * 1024 * 1024))

    @property
    def reclaim_items(self) -> list[Reclaim]:
        """主流程回收项（tmp + 镜像 + 元数据 + 派生）。"""
        return list(self.tmp) + list(self.mirrors.candidates) + list(self.mirrors.meta) \
            + list(self.derived_selected)

    @property
    def reclaim_bytes(self) -> int:
        return sum(r.size for r in self.reclaim_items)

    @property
    def ok(self) -> bool:
        if self.root_error is not None:
            return False
        return self.target_mb <= 0 or self.projected_after <= self.target_bytes


def build_plan(root: Path | None = None, *,
               target_mb: float = DEFAULT_TARGET_MB,
               tmp_age_hours: float = DEFAULT_TMP_AGE_HOURS,
               mirror_grace_seconds: float = DEFAULT_MIRROR_GRACE_SECONDS,
               derived_ttl_days: float = DEFAULT_DERIVED_TTL_DAYS,
               keep_derived: bool = False,
               verify_content: bool = False,
               now: float | None = None) -> Plan:
    """只读扫描 + 生成清扫计划（不修改任何文件）。"""
    root = Path(root) if root is not None else default_cache_dir()
    now = time.time() if now is None else now
    root_problem = _root_unsafe_reason(root)
    gc_problem = None if root_problem is not None else _gc_dir_unsafe_reason(root)
    root_error = root_problem or gc_problem
    if root_error is not None:
        label = "cache 根不安全" if root_problem is not None else "审计目录不安全"
        warn = f"{label}：{root_error}（拒绝清理，未做派生规划，不删除/不写审计）"
        return Plan(
            root=root, snapshot=CacheSnapshot(root=root), tmp=[], mirrors=MirrorScan(),
            derived_selected=[], derived_total_bytes=0, derived_total_files=0,
            target_mb=target_mb, tmp_age_hours=tmp_age_hours,
            mirror_grace_seconds=mirror_grace_seconds,
            derived_ttl_days=derived_ttl_days, keep_derived=keep_derived,
            verify_content=verify_content, projected_after=0, created_at=now,
            link_warnings=[warn], root_error=root_error)
    link_warnings: list[str] = []
    snap = scan(root, warnings=link_warnings)
    tmp = scan_tmp(root, age_hours=tmp_age_hours, now=now, warnings=link_warnings)
    mirrors = scan_mirrors(root, grace_seconds=mirror_grace_seconds,
                           verify_content=verify_content, warnings=link_warnings)
    prefix_reclaim = sum(r.size for r in tmp + mirrors.candidates + mirrors.meta)
    base_total = snap.total - prefix_reclaim
    target_bytes = max(0, int(target_mb * 1024 * 1024))
    derived_selected, derived_total, derived_files = plan_derived(
        root, base_total=base_total, target_bytes=target_bytes,
        ttl_days=derived_ttl_days, keep_derived=keep_derived, now=now,
        warnings=link_warnings)
    link_warnings = list(dict.fromkeys(link_warnings))
    projected = base_total - sum(r.size for r in derived_selected)
    return Plan(
        root=root, snapshot=snap, tmp=tmp, mirrors=mirrors,
        derived_selected=derived_selected,
        derived_total_bytes=derived_total, derived_total_files=derived_files,
        target_mb=target_mb, tmp_age_hours=tmp_age_hours,
        mirror_grace_seconds=mirror_grace_seconds,
        derived_ttl_days=derived_ttl_days, keep_derived=keep_derived,
        verify_content=verify_content,
        projected_after=projected, created_at=now, link_warnings=link_warnings)


# ---------------------------------------------------------------- 输出

def _layer_line(snap: CacheSnapshot, layer: str) -> str:
    size = snap.layer_bytes(layer)
    files = snap.layer_files(layer)
    return f"  {LAYER_LABELS[layer]:<22}{_mb(size):>12}  （{files} 个文件）"


def render_plan(plan: Plan) -> list[str]:
    """把计划渲染成人类可读的多行文本（便于测试断言/复用）。"""
    lines = [f"缓存根：{plan.root}",
             f"当前大小：{_mb(plan.snapshot.total)} / {plan.snapshot.files} 个文件"
             f"（不含 .gc 审计清单）",
             "分层："]
    for layer in LAYER_ORDER:
        lines.append(_layer_line(plan.snapshot, layer))

    lines.append("清扫计划：")
    if plan.tmp:
        lines.append(f"  [tmp]     回收 {len(plan.tmp)} 个 / {_mb(sum(r.size for r in plan.tmp))}"
                     f"（中断写入残留，>{plan.tmp_age_hours:g}h）")
    if plan.mirrors.candidates:
        lines.append(f"  [mirror]  回收 {len(plan.mirrors.candidates)} 个 / "
                     f"{_mb(sum(r.size for r in plan.mirrors.candidates))}"
                     f"（主缓存存在且不旧于镜像，grace {plan.mirror_grace_seconds:g}s）")
        if plan.mirrors.meta:
            lines.append(f"            附带元数据 {len(plan.mirrors.meta)} 个 / "
                         f"{_mb(sum(r.size for r in plan.mirrors.meta))}")
    kept_parts: list[str] = []
    if plan.mirrors.no_main:
        kept_parts.append(f"无主缓存 {len(plan.mirrors.no_main)}")
    if plan.mirrors.newer:
        kept_parts.append(f"镜像更新 {len(plan.mirrors.newer)}")
    if plan.mirrors.content_conflict:
        kept_parts.append(f"较新且内容不同 {len(plan.mirrors.content_conflict)}")
    if kept_parts:
        lines.append(f"  [mirror]  保留 {len(plan.mirrors.no_main) + len(plan.mirrors.newer) + len(plan.mirrors.content_conflict)} 个 / "
                     f"{_mb(plan.mirrors.kept_bytes)}（{'，'.join(kept_parts)}）")
    if plan.mirrors.candidates and not plan.verify_content:
        lines.append("            内容校验：dry-run 跳过（--apply 默认对「镜像更新」候选逐对校验）")
    if plan.mirrors.unexpected:
        lines.append(f"  [mirror]  结构异常 {len(plan.mirrors.unexpected)} 个（不处理）")
    if plan.keep_derived:
        lines.append(f"  [derived] 按 --keep-derived 跳过（共 {_mb(plan.derived_total_bytes)}，"
                     f"{plan.derived_total_files} 个文件）")
    elif plan.derived_selected:
        ttl_n = sum(1 for r in plan.derived_selected if "TTL" in r.reason)
        lru_n = len(plan.derived_selected) - ttl_n
        lines.append(f"  [derived] 回收 {len(plan.derived_selected)} 个 / "
                     f"{_mb(sum(r.size for r in plan.derived_selected))}"
                     f"（TTL 超期 {ttl_n}，LRU 至目标 {lru_n}；共 {plan.derived_total_files} 个）")
    else:
        lines.append(f"  [derived] 无需回收（共 {_mb(plan.derived_total_bytes)}）")

    for w in plan.link_warnings:
        lines.append(f"  [!] {w}")
    if not plan.reclaim_items:
        lines.append("  （没有可回收项）")
    lines.append(f"预计清扫后：{_mb(plan.projected_after)}"
                 + (f"（目标 <= {plan.target_mb:g} MB）：{'达标' if plan.ok else '仍超出目标'}"
                    if plan.target_mb > 0 else "（未设容量目标）"))
    return lines


# ---------------------------------------------------------------- 执行

@dataclass
class AppliedItem:
    path: Path
    size: int
    layer: str
    reason: str
    action: str                      # deleted / archived
    archive_path: Path | None = None


@dataclass
class ApplyReport:
    before: CacheSnapshot
    after: CacheSnapshot
    items: list[AppliedItem]
    warnings: list[str]
    manifest: Path | None
    target_mb: float
    fatal: str | None = None
    audit_error: str | None = None
    failed: int = 0

    @property
    def reclaimed(self) -> int:
        return sum(i.size for i in self.items)

    @property
    def ok(self) -> bool:
        if self.fatal is not None or self.audit_error is not None or self.failed > 0:
            return False
        return self.target_mb <= 0 or self.after.total <= int(self.target_mb * 1024 * 1024)


def _unique_path(dest: Path) -> Path:
    """归档目标已存在时加序号，绝不覆盖已有归档。"""
    if not dest.exists():
        return dest
    stem, suffix = dest.stem, dest.suffix
    for i in range(1, 10000):
        cand = dest.with_name(f"{stem}.{i}{suffix}")
        if not cand.exists():
            return cand
    raise OSError(f"归档目标重名过多：{dest}")


def _execute(items: Sequence[Reclaim], root: Path, archive_dir: Path | None,
             warnings: list[str], failed: list[str] | None = None) -> list[AppliedItem]:
    done: list[AppliedItem] = []
    for item in items:
        # 计划期与执行期之间可能被替换成链接；每一层删除前都重新验证父路径、
        # 解析后位置与普通文件类型，绝不沿 junction/symlink 删到缓存外。
        reason = _unsafe_reason(root, item.path)
        if reason == "不存在":
            continue
        if reason is not None:
            warnings.append(f"跳过回收（{reason}）：{item.path}")
            continue
        try:
            if archive_dir is not None:
                rel = item.path.relative_to(root)
                dest = _unique_path(archive_dir / rel)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(item.path), str(dest))
                done.append(AppliedItem(item.path, item.size, item.layer,
                                        item.reason, "archived", dest))
            else:
                st = os.lstat(item.path)
                if not stat.S_ISREG(st.st_mode):
                    warnings.append(f"跳过回收（不是普通文件）：{item.path}")
                    continue
                os.unlink(item.path)
                done.append(AppliedItem(item.path, item.size, item.layer,
                                        item.reason, "deleted"))
        except FileNotFoundError:
            continue
        except OSError as e:                       # noqa: BLE001 - 单个失败不拖垮整次清扫
            warnings.append(f"回收失败 {item.path}：{type(e).__name__} {e}")
            if failed is not None:
                failed.append(str(item.path))
    return done


def _prune_empty_dirs(root: Path) -> None:
    """删完文件后清掉空目录（镜像 code 目录 / 空 area / derived 子目录）。"""
    bases: list[Path] = [root / area for area in MIRROR_AREAS]
    bases.append(root / DERIVED_DIR)
    for base in bases:
        if not base.is_dir():
            continue
        if _is_link(base) or _unsafe_reason(root, base, kind="dir") is not None:
            continue
        dirs: list[Path] = []
        for dp, dns, _fns in os.walk(base, topdown=True, followlinks=False):
            cur = Path(dp)
            keep_dirs: list[str] = []
            for name in dns:
                child = cur / name
                if _is_link(child):
                    continue
                keep_dirs.append(name)
                dirs.append(child)
            dns[:] = keep_dirs
        dirs.sort(key=lambda p: len(p.parts), reverse=True)
        for d in dirs:
            if _is_link(d) or _unsafe_reason(root, d, kind="dir") is not None:
                continue
            try:
                os.rmdir(d)
            except OSError:
                pass
        try:
            if not _is_link(base) and _unsafe_reason(root, base, kind="dir") is None:
                os.rmdir(base)          # area / derived 整体空了就收掉
        except OSError:
            pass


def _fixed_file_unsafe_reason(path: Path) -> str | None:
    """M-11：固定路径文件必须是单链接普通文件，不能是 symlink/junction/hardlink。"""
    if not os.path.lexists(path):
        return None
    if _is_link(path):
        return "是链接/重解析点"
    try:
        st = os.lstat(path)
    except OSError:
        return "无法读取元数据"
    if not stat.S_ISREG(st.st_mode):
        return "不是普通文件"
    if getattr(st, "st_nlink", 1) != 1:
        return "存在多个硬链接（nlink != 1）"
    attrs = getattr(st, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if attrs & reparse:
        return "是重解析点"
    return None


def _write_manifest(root: Path, payload: dict) -> Path:
    # M-07：.gc 本身或祖先若是 junction/symlink，禁止 mkdir/写入/glob/删除。
    reason = _gc_dir_unsafe_reason(root)
    if reason is not None:
        raise OSError(f"拒绝写审计清单：{reason}")
    gc_dir = root / GC_DIR
    gc_dir.mkdir(parents=True, exist_ok=True)
    if _is_link(gc_dir) or _unsafe_reason(root, gc_dir, kind="dir") is not None:
        raise OSError("拒绝写审计清单：cache/.gc 在创建后变为不安全路径")
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = gc_dir / f"manifest-{stamp}.json"
    text = json.dumps(payload, ensure_ascii=False, indent=1)
    # M-11：旧实现使用可预测的 manifest-<stamp>.json.tmp，攻击者可预放硬链接让
    # write_text 截断外部 victim。改用 mkstemp 随机独占临时文件并验证 inode。
    legacy_tmp = out.with_name(out.name + ".tmp")
    legacy_reason = _fixed_file_unsafe_reason(legacy_tmp)
    if legacy_reason is not None:
        raise OSError(f"拒绝不安全的可预测临时路径 manifest-{stamp}.json.tmp：{legacy_reason}")
    # 若目标名已被占用：安全的普通旧 manifest 换唯一名字，不安全文件直接拒绝。
    if os.path.lexists(out):
        target_reason = _fixed_file_unsafe_reason(out)
        if target_reason is not None:
            raise OSError(f"拒绝不安全的审计目标 {out.name}：{target_reason}")
        for i in range(1, 10000):
            cand = gc_dir / f"manifest-{stamp}-{i}.json"
            if not os.path.lexists(cand):
                out = cand
                break
            reason_cand = _fixed_file_unsafe_reason(cand)
            if reason_cand is not None:
                raise OSError(f"拒绝不安全的审计目标 {cand.name}：{reason_cand}")
        else:
            raise OSError("无法分配唯一 manifest 文件名")
    fd = -1
    tmp_path: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix="manifest-", suffix=".json.tmp",
                                        dir=str(gc_dir))
        tmp_path = Path(tmp_name)
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or getattr(fst, "st_nlink", 1) != 1:
            raise OSError("新建审计临时文件不是单链接普通文件")
        attrs = getattr(fst, "st_file_attributes", 0)
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if attrs & reparse:
            raise OSError("新建审计临时文件是重解析点")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fd = -1
            fh.write(text)
        check_reason = _fixed_file_unsafe_reason(tmp_path)
        if check_reason is not None:
            raise OSError(f"审计临时文件写入后身份异常：{check_reason}")
        os.replace(tmp_path, out)
        tmp_path = None
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass
    manifests = sorted(gc_dir.glob("manifest-*.json"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    for old in manifests[KEEP_MANIFESTS:]:
        try:
            old.unlink()
        except OSError:
            pass
    return out


def apply_plan(plan: Plan, *, archive_dir: Path | None = None) -> ApplyReport:
    """执行计划。删除/归档失败只记 warning，不中断其余回收。"""
    root = plan.root
    warnings: list[str] = list(plan.link_warnings)
    root_now = _root_unsafe_reason(root)
    root_reason = plan.root_error or root_now
    if root_reason is not None:
        if root_now is not None or "根" in (plan.root_error or ""):
            msg = f"cache 根不安全：{root_reason}"
        else:
            msg = f"审计目录不安全：{root_reason}"
        if not any(root_reason in w for w in warnings):
            warnings.insert(0, msg + "（拒绝清理，未删除任何文件，未写审计清单）")
        return ApplyReport(before=plan.snapshot, after=CacheSnapshot(root=root),
                           items=[], warnings=warnings, manifest=None,
                           target_mb=plan.target_mb, fatal=msg)
    gc_reason = _gc_dir_unsafe_reason(root)
    if gc_reason is not None:
        msg = f"审计目录不安全：{gc_reason}"
        warnings.insert(0, msg + "（拒绝清理，未删除任何文件，未写审计清单）")
        return ApplyReport(before=plan.snapshot, after=CacheSnapshot(root=root),
                           items=[], warnings=warnings, manifest=None,
                           target_mb=plan.target_mb, fatal=msg)

    failed_ops: list[str] = []
    # 1) tmp + 镜像 + 镜像元数据
    items = _execute(plan.tmp + plan.mirrors.candidates + plan.mirrors.meta,
                     root, archive_dir, warnings, failed_ops)

    # 2) 重新扫描后再按「实际剩余大小」清派生缓存（计划期与执行期之间存在别的进程写入，
    #    所以派生阶段必须基于刚扫到的真实大小，而不是预测值）
    mid = scan(root)
    target_bytes = plan.target_bytes
    late_warnings: list[str] = []
    derived_selected, _total, _files = plan_derived(
        root, base_total=mid.total, target_bytes=target_bytes,
        ttl_days=plan.derived_ttl_days, keep_derived=plan.keep_derived,
        now=time.time(), warnings=late_warnings)
    for w in late_warnings:
        if w not in warnings:
            warnings.append(w)
    items += _execute(derived_selected, root, archive_dir, warnings, failed_ops)

    _prune_empty_dirs(root)
    after = scan(root)
    warnings = list(dict.fromkeys(warnings))

    record = {
        "created_at": dt.datetime.now().isoformat(timespec="seconds"),
        "cache_root": str(root),
        "target_mb": plan.target_mb,
        "before_bytes": plan.snapshot.total,
        "after_bytes": after.total,
        "reclaimed_bytes": plan.snapshot.total - after.total,
        "archive_dir": str(archive_dir) if archive_dir else None,
        "layers_before": plan.snapshot.by_layer,
        "layers_after": after.by_layer,
        "kept_mirror": {
            "no_main": [str(r.path.relative_to(root)) for r in plan.mirrors.no_main],
            "newer": [str(r.path.relative_to(root)) for r in plan.mirrors.newer],
        },
        "warnings": warnings,
        "items": [
            {"path": str(i.path.relative_to(root)), "bytes": i.size,
             "layer": i.layer, "reason": i.reason, "action": i.action,
             "archive_path": str(i.archive_path) if i.archive_path else None}
            for i in items
        ],
    }
    audit_error: str | None = None
    try:
        manifest: Path | None = _write_manifest(root, record)
    except OSError as e:                            # 审计写不了也不回滚已回收空间
        warnings.append(f"审计清单写入失败：{type(e).__name__} {e}")
        manifest = None
        audit_error = f"审计清单写入失败：{type(e).__name__} {e}"
    return ApplyReport(before=plan.snapshot, after=after, items=items,
                       warnings=warnings, manifest=manifest, target_mb=plan.target_mb,
                       audit_error=audit_error, failed=len(failed_ops))


def render_result(rep: ApplyReport, archive_dir: Path | None = None) -> list[str]:
    if rep.fatal is not None:
        lines = [f"清扫中止：{rep.fatal}（未删除任何文件，未写审计清单）"]
        for w in rep.warnings:
            lines.append(f"  [!] {w}")
        return list(dict.fromkeys(lines))
    if rep.failed > 0 or rep.audit_error is not None:
        detail = f"{rep.failed} 项删除/归档失败"
        if rep.audit_error is not None:
            detail += ("；" if rep.failed else "") + "审计清单写入失败"
        lines = [f"清扫未完成：{detail}（"
                 f"{_mb(rep.before.total)} -> {_mb(rep.after.total)}，"
                 f"回收 {_mb(rep.reclaimed)}）"]
    else:
        lines = [f"清扫完成：{_mb(rep.before.total)} -> {_mb(rep.after.total)}"
                 f"（回收 {_mb(rep.reclaimed)}）"]
    deleted = sum(1 for i in rep.items if i.action == "deleted")
    archived = len(rep.items) - deleted
    lines.append(f"  删除 {deleted} 个文件"
                 + (f"，归档 {archived} 个到 {archive_dir}" if archived else ""))
    if rep.target_mb > 0:
        if rep.ok:
            lines.append(f"  [OK] 已低于目标 {rep.target_mb:g} MB")
        else:
            lines.append(f"  [!] 仍高于目标 {rep.target_mb:g} MB（主缓存是数据真源，不自动删；"
                         f"可加 --keep-derived 之外的手段需人工确认）")
    for w in rep.warnings:
        lines.append(f"  [!] {w}")
    if rep.manifest is not None:
        lines.append(f"  审计清单：{rep.manifest}")
    if rep.audit_error is not None:
        lines.append(f"  [!] {rep.audit_error}")
    return lines


# ---------------------------------------------------------------- CLI

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="cache_gc.py",
        description="缓存分层巡检/清扫（默认只读；--apply 才动手）")
    ap.add_argument("--apply", action="store_true",
                    help="按安全规则执行清扫（不加则只读/dry-run）")
    ap.add_argument("--dry-run", action="store_true",
                    help="即使给了 --apply 也只报告、不改文件")
    ap.add_argument("--target-mb", type=float, default=DEFAULT_TARGET_MB,
                    help=f"目标缓存容量 MB，默认 {DEFAULT_TARGET_MB:g}；0=不按容量清派生")
    ap.add_argument("--tmp-age-hours", type=float, default=DEFAULT_TMP_AGE_HOURS,
                    help=f"只清超过该时长的 .tmp 残留，默认 {DEFAULT_TMP_AGE_HOURS:g} 小时")
    ap.add_argument("--mirror-grace-seconds", type=float,
                    default=DEFAULT_MIRROR_GRACE_SECONDS,
                    help="主缓存比镜像旧多少秒以内仍可回收（写入时差），默认 300")
    ap.add_argument("--derived-ttl-days", type=float, default=DEFAULT_DERIVED_TTL_DAYS,
                    help=f"派生缓存 TTL（天），默认 {DEFAULT_DERIVED_TTL_DAYS:g}")
    ap.add_argument("--keep-derived", action="store_true", help="不回收派生缓存")
    ap.add_argument("--verify-content", action="store_true",
                    help="dry-run 也做镜像/主缓存行内容比对（较慢；--apply 默认已做）")
    ap.add_argument("--no-verify-content", action="store_true",
                    help="--apply 时跳过「镜像更新」候选的内容比对（更快，但少一层保险）")
    ap.add_argument("--archive-dir", type=Path, default=None,
                    help="回收=移动到该目录（默认直接删除）；不能位于 cache 内")
    ap.add_argument("--cache-dir", type=Path, default=None,
                    help="缓存根（默认 config.CACHE_DIR，仅供测试/排查）")
    ap.add_argument("--prune-mirror", action="store_true",
                    help="兼容旧参数：等价于 --apply --keep-derived（仍清 .tmp 残留）")
    ap.add_argument("--json", action="store_true", help="额外输出一行机器可读汇总")
    return ap


def _json_summary(*, root: Path, apply: bool, target_mb: float, before_mb: float,
                  after_mb: float, reclaimed_mb: float, tmp_files: int,
                  mirror_files: int, derived_files: int, ok: bool) -> str:
    return json.dumps({
        "cache_root": str(root), "apply": apply, "target_mb": target_mb,
        "before_mb": round(before_mb, 1), "after_mb": round(after_mb, 1),
        "reclaimed_mb": round(reclaimed_mb, 1),
        "tmp_files": tmp_files, "mirror_files": mirror_files,
        "derived_files": derived_files, "ok": ok,
    }, ensure_ascii=False)


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)

    if args.target_mb < 0 or args.tmp_age_hours < 0 or args.mirror_grace_seconds < 0 \
            or args.derived_ttl_days < 0:
        print("参数错误：--target-mb / --tmp-age-hours / --mirror-grace-seconds / "
              "--derived-ttl-days 都不能为负")
        return 2

    # H-02：只做词法规范化（abspath），绝不 .resolve() 跟随 root 自身链接。
    root = Path(args.cache_dir).expanduser() if args.cache_dir else default_cache_dir()
    root = Path(os.path.abspath(os.fspath(root)))
    root_error = _root_unsafe_reason(root)
    if root_error is not None:
        print(f"✗ cache 根不安全：{root_error}；拒绝清理（未做派生规划/未删除/未写审计）：{root}")
        return 2
    if not root.is_dir():
        print(f"cache 目录不存在：{root}")
        return 2
    gc_reason = _gc_dir_unsafe_reason(root)
    if gc_reason is not None:
        print(f"✗ 审计目录不安全：{gc_reason}；拒绝清理（未删除任何文件、未写审计）：{root}")
        return 2

    archive_dir = Path(args.archive_dir).expanduser().resolve() if args.archive_dir else None
    if archive_dir is not None and _is_relative_to(archive_dir, root):
        print(f"参数错误：--archive-dir 不能位于 cache 内（{archive_dir}）")
        return 2

    do_apply = (args.apply or args.prune_mirror) and not args.dry_run
    keep_derived = args.keep_derived or args.prune_mirror
    # --apply 默认做内容校验（只校验「镜像比主缓存新」的候选，约占候选的六成）；
    # dry-run 为保持快速默认只按 mtime 预判，可用 --verify-content 强制比对。
    verify_content = args.verify_content or (do_apply and not args.no_verify_content)

    plan = build_plan(
        root, target_mb=args.target_mb, tmp_age_hours=args.tmp_age_hours,
        mirror_grace_seconds=args.mirror_grace_seconds,
        derived_ttl_days=args.derived_ttl_days, keep_derived=keep_derived,
        verify_content=verify_content)

    print("\n".join(render_plan(plan)))
    if not do_apply:
        target_note = ""
        if plan.target_mb > 0:
            target_note = "（预估达标）" if plan.ok else "（预估仍超目标）"
        print(f"\n只读巡检：未改动任何文件{target_note}。执行清扫请加 --apply。")
        if args.json:
            print(_json_summary(
                root=root, apply=False, target_mb=plan.target_mb,
                before_mb=plan.snapshot.total / 1024 / 1024,
                after_mb=plan.projected_after / 1024 / 1024,
                reclaimed_mb=plan.reclaim_bytes / 1024 / 1024,
                tmp_files=len(plan.tmp), mirror_files=plan.mirrors.candidate_files,
                derived_files=len(plan.derived_selected), ok=plan.ok))
        return 0

    rep = apply_plan(plan, archive_dir=archive_dir)
    print()
    print("\n".join(render_result(rep, archive_dir)))
    if args.json:
        print(_json_summary(
            root=root, apply=True, target_mb=rep.target_mb,
            before_mb=rep.before.total / 1024 / 1024,
            after_mb=rep.after.total / 1024 / 1024,
            reclaimed_mb=rep.reclaimed / 1024 / 1024,
            tmp_files=len(plan.tmp), mirror_files=plan.mirrors.candidate_files,
            derived_files=len(plan.derived_selected), ok=rep.ok))
    return 0 if rep.ok else 2


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
