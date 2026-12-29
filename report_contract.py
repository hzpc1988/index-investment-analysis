# -*- coding: utf-8 -*-
"""v3.0 交付协议共享的冻结 schema、路径/哈希与规范 JSON 常量。

本模块只放生产器与独立审计器都必须一致遵守的**冻结契约**（schema、角色、
路径规则、规范序列化），不包含任何计算、归一化或渲染逻辑。v446 起
``report_audit`` 才是 seal 的唯一签发者；``report_seal`` 只负责生产器侧账本
构建并委托验证。
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
from typing import Any, Iterable, Mapping

SCHEMA_SEAL = "iia-report-seal/3"
SCHEMA_SEAL_LEGACY = "iia-report-seal/2"
SCHEMA_AUDIT = "iia-audit-report/2"
SCHEMA_AUDIT_FAILURE = "iia-audit-failure/1"
SCHEMA_MANIFEST = "iia-generation-manifest/1"
SCHEMA_CLAIMS = "iia.claims/1"
SCHEMA_DELIVERY_STATE = "iia-delivery-state/1"

SEAL_NAME = "seal.json"
AUDIT_NAME = "audit_report.json"
AUDIT_FAILURE_NAME = "audit_failure.json"
MANIFEST_NAME = "generation_manifest.json"
CLAIMS_NAME = "claims.json"
KEY_VALUES_NAME = "key_values.json"
ANCHOR_RECEIPT_NAME = "anchor_receipt.json"
DELIVERY_STATE_NAME = "delivery_state.json"
BUILDING_NAME = ".building"

#: 独立审计器身份与"检查器"版本摘要覆盖的模块。审计器必须能在新进程只读运行。
AUDITOR_ID = "report_audit/v446-independent-readonly-issuer"
AUDIT_VERSION = "report_audit/v446"
#: v466 单指数交付 profile：与 atlas 共用同一族 manifest/seal/audit schema，
#: 但拥有独立受管路径、独立审计器身份与独立 checker 摘要（不动 atlas 的常量）。
SINGLE_PROFILE = "single"
SINGLE_REPORTS_DIR = "reports_single"
SINGLE_MANIFEST_ROLE = "single/generation_manifest.json"
CHECKER_FILES: tuple[str, ...] = (
    "report_audit.py",
    "report_contract.py",
    "calc_oracle.py",
    "claims.py",
    "source_rules.py",
    "audit_oracle.py",
    "report_oracle_checks.py",
    "source_receipts.py",
    "p1a_raw_receipts.py",
    "p1a_trace.py",
    "audit_oracle_ext.py",
    "distribution_oracle.py",
    "audit_oracle_returns.py",
  "calendar_provenance.py",
  "official_calendar_history.py",
  "hk_official_calendar.py",
  )
#: 单指数交付审计额外覆盖的独立模块；atlas 的 CHECKER_FILES / checker_sha256 保持不变。
SINGLE_CHECKER_FILES: tuple[str, ...] = CHECKER_FILES + (
    "single_delivery.py",
    "single_report_audit.py",
    "single_oracle_ext.py",
    "single_raw_receipts.py",
    "number_display.py",
    "birth_certificate.py",
    "facts.py",
)
PLAN_RELPATH = "指数投资分析口径规约：定义-判定-应用-验证.md"
# v471：旧协议原文退出独立文档，只保留逐字节归档供 v470 及更早报告复核。
LEGACY_PLAN_RELPATH = "docs/history/unified_plan_v3.0.frozen.txt"
LEGACY_PLAN_MAX_VERSION = 470

#: 当前已知的最新协议门禁版本（v464 raw 回执 / v465 归档清单+日历 provenance）。
#: 审计门禁遇到缺失/非法的 manifest.version 时按该上限执行（fail-closed，绝不降级）。
GATE_VERSION_MAX = 465


def parse_version(value: Any) -> int | None:
    """严格解析十进制版本号；非字符串/非纯数字/布尔一律返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    s = str(value).strip()
    if not s or not s.isdigit():
        return None
    try:
        return int(s)
    except ValueError:  # pragma: no cover - isdigit 后理论上不可达
        return None


def gate_version(manifest: Mapping[str, Any]) -> int:
    """审计门禁使用的版本：只信已进入 manifest（随后被 seal 哈希闭包）的 version。

    缺失/非法时返回 GATE_VERSION_MAX，按最严门禁执行；绝不因 VERSION 文件缺失/损坏
    把 ``_ver`` 降为 0 而跳过检查。``version.match`` 另行要求 VERSION 文件存在且
    与 manifest.version 一致。
    """
    v = parse_version(manifest.get("version")) if isinstance(manifest, Mapping) else None
    return GATE_VERSION_MAX if v is None else v


#: 正式签发必须具备的语义角色。生产器与审计器都按该清单逐项核对；未登记文件
#: 不作为交付依据。角色必须唯一。
REQUIRED_ROLES: tuple[str, ...] = (
    "atlas/build_info.json",
    "atlas/.atlas_meta.json",
    "atlas/README.txt",
    "atlas/key_values.json",
    "atlas/claims.json",
    "atlas/generation_manifest.json",
    "screen/results.json",
    "screen/selected.csv",
    "screen/rejected.csv",
    "screen/unjudged.csv",
    "screen/report.md",
    "screen/oracle_inputs.json.gz",
    "distribution/report.md",
    "distribution/history_manifest.json",
)
OPTIONAL_ROLES: tuple[str, ...] = (
    # v465：P1a raw 归档清单（VERSION>=465 时由 report_audit 强制并要求进入 seal）。
    "atlas/p1a_raw_archive_manifest.json",
    "screen/size_unknown.csv",
    "screen/build_info.json",
    "screen/birth_certificates.json",
    "screen/display_manifest.json",
    "screen/number_manifest.json",
    "screen/report.html",
    "distribution/build_info.json",
    "distribution/birth_certificates.json",
    "distribution/display_manifest.json",
    "distribution/number_manifest.json",
    "distribution/failures.json",
    "distribution/distribution_PE.csv",
    "distribution/distribution_PB.csv",
    "distribution/distribution_PS.csv",
    "distribution/distribution_PE_main.csv",
    "distribution/distribution_PB_main.csv",
    "distribution/distribution_PS_main.csv",
    "distribution/distribution_main_manifest.json",
)
EMBED_SCRIPTS: dict[str, str] = {"screen": "doc-scr", "distribution": "doc-dist"}
REQUIRED_DISTRIBUTION_FILES = ("report.md", "history_manifest.json")

#: 只读保护失败不改变逻辑正确性；验证仍以实际字节哈希为准。
READ_ONLY = True


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_json(value: Any) -> str:
    """键排序、UTF-8、紧凑分隔符、不接受 NaN 的规范 JSON 文本。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def canonical_bytes(value: Any) -> bytes:
    return (canonical_json(value) + "\n").encode("utf-8")


def is_link_like(path: pathlib.Path) -> bool:
    """symlink / junction 均拒绝（Windows 目录联接与符号链接一视同仁）。"""
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        if callable(is_junction):
            return bool(is_junction())
        # Python 3.11 无 Path.is_junction：Windows 用 reparse point 属性识别 junction。
        if os.name == "nt":
            st = os.lstat(path)
            attrs = getattr(st, "st_file_attributes", 0)
            return bool(attrs & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
        return False
    except OSError:
        return False


def safe_relpath(root: pathlib.Path, rel: Any) -> pathlib.Path | None:
    """把清单中的 POSIX 相对路径解析到 root 内；非法/绝对/``..``/链接返回 None。"""
    if not isinstance(rel, str) or not rel or "\\" in rel or "\x00" in rel:
        return None
    if rel.startswith("/") or rel.endswith("/"):
        return None
    pure = pathlib.PurePosixPath(rel)
    if pure.is_absolute() or ".." in pure.parts or "." in pure.parts or not pure.parts:
        return None
    try:
        root_res = root.resolve()
        candidate = root.joinpath(*pure.parts)
        # 逐级拒绝 symlink/junction，不以 resolve() 掩盖链接存在。
        cur = root
        for part in pure.parts:
            cur = cur / part
            if is_link_like(cur):
                return None
        full = candidate.resolve()
        full.relative_to(root_res)
    except (OSError, ValueError):
        return None
    return candidate


def mtime_ns(path: pathlib.Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def set_readonly(path: pathlib.Path, readonly: bool) -> None:
    """尽力设置/清除只读位；失败不影响哈希/snapshot 校验本身。"""
    if not READ_ONLY:
        return
    try:
        mode = path.stat().st_mode
        if readonly:
            os.chmod(path, mode & ~0o222)
        else:
            os.chmod(path, mode | 0o200)
    except OSError:
        pass


def checker_sha256(root: pathlib.Path) -> str:
    """当前接受的审计检查器版本摘要（独立模块文件哈希的规范 JSON 摘要）。"""
    entries: dict[str, str] = {}
    for name in CHECKER_FILES:
        p = root / name
        entries[name] = sha256_file(p) if p.is_file() else "missing"
    return sha256_bytes(canonical_json(entries).encode("utf-8"))


def single_checker_sha256(root: pathlib.Path) -> str:
    """单指数交付 profile 的检查器版本摘要（覆盖 atlas checker + 单指数专属模块）。"""
    entries: dict[str, str] = {}
    for name in SINGLE_CHECKER_FILES:
        p = root / name
        entries[name] = sha256_file(p) if p.is_file() else "missing"
    return sha256_bytes(canonical_json(entries).encode("utf-8"))


def plan_sha256(root: pathlib.Path, version: Any = None) -> str:
    if version is None:
        # 新签发时按仓库当前版本选择：v471+ 用新口径规约；旧版本夹具/旧代用冻结原文。
        try:
            version = int((root / "VERSION").read_text(encoding="utf-8").strip())
        except (OSError, TypeError, ValueError):
            version = None
    rel = PLAN_RELPATH
    if version is not None:
        try:
            if int(version) <= LEGACY_PLAN_MAX_VERSION:
                rel = LEGACY_PLAN_RELPATH
        except (TypeError, ValueError):
            pass
    p = root / rel
    if not p.is_file():
        return "missing"
    return sha256_file(p)


def snapshot_root_sha256(report: Mapping[str, Any],
                         embedded: Mapping[str, Any],
                         artifacts: Iterable[Mapping[str, Any]]) -> str:
    """输入/工件集合的根摘要：报告+内嵌解码哈希+全部（角色,路径,字节,哈希）。"""
    rows = [
        {"role": a.get("role"), "path": a.get("path"),
         "bytes": a.get("bytes"), "sha256": a.get("sha256")}
        for a in artifacts
    ]
    rows.sort(key=lambda x: (str(x["role"]), str(x["path"])))
    payload = {
        "report": {"path": report.get("path"), "bytes": report.get("bytes"),
                   "sha256": report.get("sha256")},
        "embedded": dict(sorted((str(k), v) for k, v in embedded.items())),
        "artifacts": rows,
    }
    return sha256_bytes(canonical_json(payload).encode("utf-8"))


def role_for(root: pathlib.Path, p: pathlib.Path, out_dir: pathlib.Path,
             day: str) -> str | None:
    """把实际工件映射为语义角色；只接受受管报告目录内的文件。"""
    try:
        rel = p.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None
    atlas_prefix = f"reports_atlas/{day}/"
    screen_prefix = f"reports_screen/{day}/"
    dist_prefix = f"reports_distribution/{day}/"
    if rel.startswith(atlas_prefix):
        return "atlas/" + rel[len(atlas_prefix):]
    if rel.startswith(screen_prefix):
        return "screen/" + rel[len(screen_prefix):]
    if rel.startswith(dist_prefix):
        return "distribution/" + rel[len(dist_prefix):]
    return None


def _tokens(value: Any) -> bool:
    if isinstance(value, Mapping):
        return all(_tokens(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return all(_tokens(v) for v in value)
    if isinstance(value, float):
        return value == value and value not in (float("inf"), float("-inf"))
    return True


def validate_artifact_entries(root: pathlib.Path,
                              entries: Iterable[Mapping[str, Any]],
                              required_roles: Iterable[str] | None = None) -> list[str]:
    """校验清单条目结构（不读内容）：role/path/bytes/sha256、重复角色与路径。"""
    errors: list[str] = []
    roles: set[str] = set()
    paths: set[str] = set()
    for i, a in enumerate(entries):
        if not isinstance(a, Mapping):
            errors.append(f"artifact[{i}] 不是对象")
            continue
        role = a.get("role")
        rel = a.get("path")
        size = a.get("bytes")
        digest = a.get("sha256")
        if not isinstance(role, str) or not role or role in roles:
            errors.append(f"artifact[{i}] role 缺失或重复：{role!r}")
        else:
            roles.add(role)
        if not isinstance(rel, str) or rel in paths:
            errors.append(f"artifact[{i}] path 缺失或重复：{rel!r}")
        else:
            paths.add(rel)
        if safe_relpath(root, rel) is None:
            errors.append(f"artifact[{i}] path 非法/越界/链接：{rel!r}")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            errors.append(f"artifact[{i}] bytes 非法")
        if not isinstance(digest, str) or len(digest) != 64 or any(
                c not in "0123456789abcdef" for c in digest):
            errors.append(f"artifact[{i}] sha256 非法")
    for role in (REQUIRED_ROLES if required_roles is None else tuple(required_roles)):
        if role not in roles:
            errors.append(f"缺少必需角色：{role}")
    return errors
